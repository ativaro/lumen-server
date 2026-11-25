//! Recall@5, MRR@5 and wrong entries of the memory search over an invented set, per category. The
//! word measurement (`tests/retrieval.rs`) and the server's measurement with the model
//! (`rust/src/worker/encoder.rs`, which includes this file from its pinned copy) share it.
use lumen_memory::{Entry, Ranking, eligible};
use serde::Deserialize;
use std::collections::{BTreeMap, HashMap};

/// The two halves: floors are measured on both, the search is tuned only on the first; the second,
/// held out, shows whether a change holds beyond the queries it was tuned on.
pub const SETS: [(&str, &str); 2] = [
    ("eingestellt", include_str!("tuned.json")),
    ("zurückgehalten", include_str!("held-out.json")),
];

#[derive(Deserialize)]
pub struct Query {
    pub query: String,
    /// Every entry that answers the query; empty for a question no entry answers ("no-match").
    pub expected: Vec<String>,
    pub category: String,
}

#[derive(Deserialize)]
pub struct Set {
    pub entries: Vec<Entry>,
    pub queries: Vec<Query>,
}

impl Set {
    /// A set whose entries are all valid and current (one boundary, no project).
    pub fn load(json: &str) -> Set {
        let mut set: Set = serde_json::from_str(json).unwrap();
        let count = set.entries.len();
        assert!(set.entries.iter().all(Entry::valid));
        set.entries = eligible(set.entries, "alice", "");
        assert_eq!(set.entries.len(), count, "every entry current");
        set
    }

    pub fn ranking(&self, query: &Query) -> Ranking<String> {
        let mut ranking = Ranking::new(&query.query);
        for e in &self.entries {
            ranking.push(e.id.clone(), &e.title, &e.text, e.updated, e.correction);
        }
        ranking
    }
}

#[derive(Default)]
pub struct Sum {
    pub n: usize,
    pub hit: usize,
    pub reciprocal: f64,
    /// Entries in the first five that answer nothing asked.
    pub wrong: usize,
    pub empty: usize,
}

impl Sum {
    pub fn recall(&self) -> f64 {
        self.hit as f64 / self.n as f64
    }
    pub fn mrr(&self) -> f64 {
        self.reciprocal / self.n as f64
    }
    pub fn wrong(&self) -> f64 {
        self.wrong as f64 / self.n as f64
    }
}

/// Sums per category and "all" (every query with an expected entry) of the first five ids `order`
/// gives for each query (by its index in `set.queries`).
pub fn measure(
    set: &Set,
    mut order: impl FnMut(usize, &Ranking<String>) -> Vec<usize>,
) -> BTreeMap<String, Sum> {
    let mut sums: BTreeMap<String, Sum> = BTreeMap::new();
    for (index, q) in set.queries.iter().enumerate() {
        let ranking = set.ranking(q);
        let ids: Vec<_> = order(index, &ranking)
            .into_iter()
            .take(5)
            .map(|i| &ranking.rows[i].key)
            .collect();
        let rank = ids.iter().position(|id| q.expected.contains(id));
        let groups = [
            Some(q.category.as_str()),
            (!q.expected.is_empty()).then_some("all"),
        ];
        for group in groups.into_iter().flatten() {
            let s = sums.entry(group.to_owned()).or_default();
            s.n += 1;
            s.empty += usize::from(ids.is_empty());
            s.wrong += ids.iter().filter(|id| !q.expected.contains(id)).count();
            if let Some(rank) = rank {
                s.hit += 1;
                s.reciprocal += 1.0 / (rank + 1) as f64;
            }
        }
    }
    sums
}

/// The meaning-only order: scores of at least 0.35 (the worker's cut), best first.
#[allow(dead_code, reason = "used by the server's measurement with the model")]
pub fn by_score(ranking: &Ranking<String>, scores: &HashMap<String, f64>) -> Vec<usize> {
    let mut order: Vec<_> = (0..ranking.rows.len())
        .filter(|i| {
            scores
                .get(&ranking.rows[*i].key)
                .is_some_and(|s| *s >= 0.35)
        })
        .collect();
    let score = |i: &usize| scores[&ranking.rows[*i].key];
    order.sort_by(|a, b| {
        score(b)
            .total_cmp(&score(a))
            .then_with(|| ranking.rows[*a].key.cmp(&ranking.rows[*b].key))
    });
    order
}

pub fn report(title: &str, sums: &BTreeMap<String, Sum>) -> String {
    let mut out = format!(
        "{title}\n{:15} {:>4} {:>9} {:>7} {:>8} {:>5}\n",
        "", "n", "Recall@5", "MRR@5", "falsche", "leer"
    );
    for (category, s) in sums {
        out += &format!(
            "{category:15} {:>4} {:>9.3} {:>7.3} {:>8.2} {:>5}\n",
            s.n,
            s.recall(),
            s.mrr(),
            s.wrong(),
            s.empty
        );
    }
    out
}
