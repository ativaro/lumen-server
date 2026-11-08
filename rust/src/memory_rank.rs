//! Rank current authorized rows; model scores never grant access to a source.
use crate::note_unicode as unicode;
use sha2::{Digest, Sha256};
use std::collections::{BTreeSet, HashMap, HashSet};
use uuid::Uuid;

fn terms(value: &str) -> Vec<String> {
    let normalized = unicode::search_fold(value);
    let chars: Vec<_> = normalized.char_indices().collect();
    let word = |c: char| unicode::word(c) && c != '_';
    let mut result = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        if !word(chars[i].1) {
            i += 1;
            continue;
        }
        let start = i;
        loop {
            while i < chars.len() && word(chars[i].1) {
                i += 1;
            }
            if i + 1 < chars.len() && matches!(chars[i].1, '-' | '.' | '/') && word(chars[i + 1].1)
            {
                i += 1;
            } else {
                break;
            }
        }
        let token = &normalized[chars[start].0..chars.get(i).map_or(normalized.len(), |v| v.0)];
        result.push(token.to_owned());
        if i - start > 1 && chars[start..i].iter().all(|(_, c)| unicode::wide(*c)) {
            for pair in chars[start..i].windows(2) {
                result.push(pair.iter().map(|(_, c)| c).collect());
            }
        }
    }
    result
}

pub(crate) struct Candidate {
    pub id: Uuid,
    pub revision: i64,
    updated: f64,
    counts: Vec<u32>,
    title_terms: Vec<bool>,
    exact_title: bool,
    literal: bool,
    text_digest: [u8; 32],
    correction: bool,
    pub literal_body: bool,
}
pub(crate) struct Ranking {
    query: String,
    needle: Vec<String>,
    pub rows: Vec<Candidate>,
}
impl Ranking {
    pub fn new(query: &str) -> Self {
        let needle = BTreeSet::from_iter(terms(&query.chars().take(6000).collect::<String>()))
            .into_iter()
            .collect();
        Self {
            query: query.trim_matches(unicode::whitespace).to_owned(),
            needle,
            rows: Vec::new(),
        }
    }
    pub fn push(
        &mut self,
        id: Uuid,
        revision: i64,
        title: &str,
        text: &str,
        updated: f64,
        correction: bool,
    ) {
        let mut counts = HashMap::<String, u32>::new();
        for term in terms(&format!("{title} {text}")) {
            *counts.entry(term).or_default() += 1;
        }
        let title_terms: BTreeSet<_> = terms(title).into_iter().collect();
        let literal = unicode::search_fold(&self.query);
        let body = unicode::search_fold(text);
        use caseless::Caseless;
        let literal_body = text
            .chars()
            .default_case_fold()
            .collect::<String>()
            .contains(&self.query.chars().default_case_fold().collect::<String>());
        self.rows.push(Candidate {
            id,
            revision,
            updated,
            correction,
            counts: self
                .needle
                .iter()
                .map(|t| counts.get(t).copied().unwrap_or(0))
                .collect(),
            title_terms: self
                .needle
                .iter()
                .map(|t| title_terms.contains(t))
                .collect(),
            exact_title: !self.query.is_empty() && unicode::search_fold(title).contains(&literal),
            literal: unicode::search_fold(&format!("{title}\n{text}")).contains(&literal),
            text_digest: Sha256::digest(body.trim_matches(unicode::whitespace).as_bytes()).into(),
            literal_body,
        });
    }
    pub fn ordered(&self, semantic: &HashMap<(Uuid, i64), f64>) -> Vec<usize> {
        let mut order: Vec<_> = (0..self.rows.len()).collect();
        let recent = |a: usize, b: usize| {
            self.rows[b]
                .updated
                .total_cmp(&self.rows[a].updated)
                .then_with(|| self.rows[a].id.cmp(&self.rows[b].id))
        };
        if self.query.is_empty() {
            order.sort_by(|a, b| recent(*a, *b));
            return order;
        }
        let frequencies: Vec<_> = (0..self.needle.len())
            .map(|i| self.rows.iter().filter(|r| r.counts[i] > 0).count())
            .collect();
        let mut scores = Vec::new();
        for (i, row) in self.rows.iter().enumerate() {
            let matches = row.counts.iter().filter(|v| **v > 0).count();
            if matches == 0 {
                continue;
            }
            let score = row
                .counts
                .iter()
                .enumerate()
                .filter(|(_, n)| **n > 0)
                .map(|(j, n)| {
                    (1.0 + (self.rows.len() + 1) as f64 / (frequencies[j] + 1) as f64).ln()
                        * if row.title_terms[j] { 3.0 } else { 1.0 }
                        * (1.0 + f64::from(*n).ln())
                })
                .sum::<f64>()
                * matches as f64
                / self.needle.len().max(1) as f64
                + if row.exact_title { 4.0 } else { 0.0 };
            scores.push((i, score));
        }
        scores.sort_by(|(a, x), (b, y)| {
            y.total_cmp(x)
                .then_with(|| self.rows[*b].correction.cmp(&self.rows[*a].correction))
                .then_with(|| recent(*a, *b))
        });
        if !semantic.is_empty() && !self.needle.is_empty() {
            let mut combined: HashMap<usize, f64> = scores
                .iter()
                .enumerate()
                .map(|(rank, (i, _))| (*i, 1.0 / (61 + rank) as f64))
                .collect();
            let mut vectors: Vec<_> = self
                .rows
                .iter()
                .enumerate()
                .filter_map(|(i, r)| {
                    semantic
                        .get(&(r.id, r.revision))
                        .filter(|s| s.is_finite() && **s >= 0.35 && **s <= 1.00001)
                        .map(|s| (i, *s))
                })
                .collect();
            vectors.sort_by(|(a, x), (b, y)| {
                y.total_cmp(x)
                    .then_with(|| self.rows[*a].id.cmp(&self.rows[*b].id))
            });
            for (rank, (i, _)) in vectors.into_iter().enumerate() {
                *combined.entry(i).or_default() += 1.0 / (61 + rank) as f64;
            }
            scores = combined.into_iter().collect();
            scores.sort_by(|(a, x), (b, y)| {
                self.rows[*b]
                    .literal
                    .cmp(&self.rows[*a].literal)
                    .then_with(|| y.total_cmp(x))
                    .then_with(|| self.rows[*b].correction.cmp(&self.rows[*a].correction))
                    .then_with(|| recent(*a, *b))
            });
        }
        let mut seen = HashSet::new();
        scores
            .into_iter()
            .filter_map(|(i, _)| seen.insert(self.rows[i].text_digest).then_some(i))
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn current_unicode_terms_and_ordered_dedup() {
        assert_eq!(
            terms("ＣＡＦÉ Straße_2 日本語"),
            ["café", "strasse", "2", "日本語", "日本", "本語"]
        );
        let mut ranking = Ranking::new("strasse");
        ranking.push(Uuid::from_u128(1), 1, "Straße", "Older text", 1.0, false);
        ranking.push(Uuid::from_u128(2), 1, "strasse", "Newer text", 2.0, false);
        ranking.push(Uuid::from_u128(3), 1, "Other", "Newer text", 3.0, false);
        assert_eq!(ranking.ordered(&HashMap::new()), [1, 0]);
        let scores = HashMap::from([((Uuid::from_u128(3), 1), 0.9)]);
        assert_eq!(ranking.ordered(&scores), [1, 0]);
    }
}
