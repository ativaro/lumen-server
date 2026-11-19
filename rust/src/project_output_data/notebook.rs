use super::{Mindmap, count, refs, text, valid_map};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Detail {
    pub node: String,
    pub term: String,
    pub example: String,
    pub source: usize,
    pub quote: String,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Explanation {
    pub diagram: Mindmap,
    pub details: Vec<Detail>,
}
impl Explanation {
    pub fn valid(&self, total: usize) -> bool {
        valid_map(&self.diagram, total)
            && self.details.len() == self.diagram.nodes.len()
            && unique(self.details.iter().map(|d| d.node.as_str()))
            && self.details.iter().all(|d| {
                text(&d.term, 1000)
                    && text(&d.example, 1600)
                    && (d.quote.is_empty() || text(&d.quote, 360))
                    && self
                        .diagram
                        .nodes
                        .iter()
                        .any(|n| n.id == d.node && n.sources.contains(&d.source))
            })
    }
}

use crate::project_output::Format;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::HashSet;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Finding {
    pub kind: String,
    pub title: String,
    pub evidence: String,
    pub next: String,
    pub sources: Vec<usize>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Findings {
    pub findings: Vec<Finding>,
}
impl Findings {
    pub fn valid(&self, format: Format, total: usize) -> bool {
        let kinds: &[&str] = match format {
            Format::Living => &["finding", "new", "contradiction", "review"],
            Format::Gaps => &["question", "research"],
            Format::ActionPlan => &["task", "milestone", "reminder"],
            _ => return false,
        };
        count(self.findings.len(), 30)
            && self.findings.iter().all(|f| {
                kinds.contains(&f.kind.as_str())
                    && text(&f.title, 160)
                    && text(&f.evidence, 2400)
                    && text(&f.next, 1200)
                    && refs(&f.sources, total)
            })
    }
}
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Criterion {
    pub title: String,
    pub weight: u8,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct OptionScore {
    pub title: String,
    pub eligibility: String,
    pub benefit: String,
    pub drawback: String,
    pub reasons: Vec<String>,
    pub scores: Vec<Option<u8>>,
    pub sources: Vec<usize>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Decision {
    pub criteria: Vec<Criterion>,
    pub options: Vec<OptionScore>,
}
impl Decision {
    pub fn valid(&self, total: usize) -> bool {
        if self.options.is_empty() {
            return self.criteria.is_empty();
        }
        count(self.criteria.len(), 10)
            && (2..=12).contains(&self.options.len())
            && self.criteria.iter().any(|c| c.weight > 0)
            && unique(self.criteria.iter().map(|c| c.title.as_str()))
            && unique(self.options.iter().map(|o| o.title.as_str()))
            && self
                .criteria
                .iter()
                .all(|c| text(&c.title, 120) && c.weight <= 100)
            && self.options.iter().all(|o| {
                text(&o.title, 160)
                    && matches!(o.eligibility.as_str(), "met" | "unmet" | "unknown")
                    && text(&o.benefit, 1600)
                    && text(&o.drawback, 1600)
                    && refs(&o.sources, total)
                    && o.scores.len() == self.criteria.len()
                    && o.reasons.len() == self.criteria.len()
                    && o.reasons.iter().all(|r| text(r, 600))
                    && o.scores.iter().flatten().all(|s| *s <= 10)
            })
    }
    pub fn calculate(&self, weights: &[f64]) -> Option<Value> {
        if weights.len() != self.criteria.len()
            || weights
                .iter()
                .any(|v| !v.is_finite() || !(0.0..=100.0).contains(v))
        {
            return None;
        }
        let total = weights.iter().sum::<f64>();
        let scores = self
            .options
            .iter()
            .map(|o| {
                if total == 0.0 || o.eligibility != "met" {
                    return None;
                }
                o.scores
                    .iter()
                    .zip(weights)
                    .filter(|(_, w)| **w > 0.0)
                    .try_fold(0.0, |sum, (s, w)| Some(sum + f64::from((*s)?) * w))
                    .map(|s| s / total)
            })
            .collect::<Vec<_>>();
        Some(json!({"scores":scores}))
    }
}
fn unique<'a>(items: impl Iterator<Item = &'a str>) -> bool {
    let mut seen = HashSet::new();
    items.map(str::trim).all(|v| seen.insert(v.to_lowercase()))
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Parameter {
    pub title: String,
    pub unit: String,
    pub base: f64,
    pub min: f64,
    pub max: f64,
    pub assumption: String,
    pub sources: Vec<usize>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Term {
    pub coefficient: f64,
    pub factors: Vec<usize>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ScenarioEvidence {
    pub source: usize,
    pub quote: String,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Scenario {
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub basis: Vec<ScenarioEvidence>,
    pub parameters: Vec<Parameter>,
    pub terms: Vec<Term>,
    pub unit: String,
    pub explanation: String,
}
/// Match numeric baselines in their original scale. Locale-dependent separators may
/// denote decimals or groups of three; unsupported notation stays in the prose.
fn quotes_value(quote: &str, value: f64) -> bool {
    fn grouped(value: &str, grouping: char) -> Option<String> {
        let mut parts = value.split(grouping);
        let first = parts.next()?;
        if first.is_empty() || first.len() > 3 {
            return None;
        }
        let mut joined = first.to_owned();
        for part in parts {
            if part.len() != 3 || !part.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            joined.push_str(part);
        }
        Some(joined)
    }
    let quote = quote.replace(['’', '\''], "").replace('−', "-");
    quote
        .split(|c: char| !c.is_ascii_digit() && !matches!(c, '.' | ',' | '-' | '+'))
        .any(|part| {
            let token = part.trim_end_matches(['.', ',']);
            let unsigned = token.trim_start_matches(['-', '+']);
            if unsigned.is_empty() {
                return false;
            }
            let abs = if token.starts_with('-') {
                -value
            } else {
                value
            };
            if unsigned.parse::<f64>() == Ok(abs)
                || unsigned.replace(',', ".").parse::<f64>() == Ok(abs)
            {
                return true;
            }
            [('.', ','), (',', '.')]
                .into_iter()
                .any(|(decimal, separator)| {
                    let (whole, fraction) = unsigned.split_once(decimal).unwrap_or((unsigned, ""));
                    whole.contains(separator)
                        && grouped(whole, separator).is_some_and(|digits| {
                            format!("{digits}.{fraction}").parse::<f64>() == Ok(abs)
                        })
                })
        })
}

impl Scenario {
    pub fn valid(&self, total: usize) -> bool {
        if (!self.unit.is_empty() && !text(&self.unit, 40))
            || self.basis.len() > 24
            || self.basis.iter().any(|b| {
                !(1..=total).contains(&b.source) || (!b.quote.is_empty() && !text(&b.quote, 360))
            })
        {
            return false;
        }
        if self.parameters.is_empty() {
            return self.terms.is_empty() && text(&self.explanation, 2400);
        }
        !self.unit.is_empty()
            && !self.basis.is_empty()
            && self.explanation.is_empty()
            && count(self.parameters.len(), 12)
            && count(self.terms.len(), 24)
            && unique(self.parameters.iter().map(|p| p.title.as_str()))
            && self.parameters.iter().all(|p| {
                text(&p.title, 120)
                    && text(&p.unit, 40)
                    && text(&p.assumption, 1200)
                    && refs(&p.sources, total)
                    && self.basis.iter().any(|b| {
                        p.sources.contains(&b.source)
                            && (b.quote.is_empty() || quotes_value(&b.quote, p.base))
                    })
                    && p.min >= -1e12
                    && p.max <= 1e12
                    && p.min < p.max
                    && (p.min..=p.max).contains(&p.base)
            })
            && self.terms.iter().all(|t| {
                t.coefficient.abs() <= 1e12
                    && t.factors.len() <= 4
                    && t.factors
                        .iter()
                        .all(|i| (1..=self.parameters.len()).contains(i))
            })
            && (1..=self.parameters.len())
                .all(|i| self.terms.iter().any(|t| t.factors.contains(&i)))
    }
    pub fn calculate(&self, values: &[f64]) -> Option<Value> {
        if values.is_empty()
            || values.len() != self.parameters.len()
            || self
                .parameters
                .iter()
                .zip(values)
                .any(|(p, v)| !(p.min..=p.max).contains(v))
        {
            return None;
        }
        let mut sum = 0.;
        for term in &self.terms {
            let mut product = term.coefficient;
            for index in &term.factors {
                product *= values.get(index.checked_sub(1)?)?;
            }
            sum += product;
        }
        sum.is_finite().then(|| json!({"value":sum}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_quantity_needs_an_evidenced_baseline_on_its_own_scale() {
        assert!(!quotes_value("Es gibt keine Zeitmessung.", 20.0));
        assert!(!quotes_value(
            "In dieser Szene arbeiten 120 Personen.",
            20.0
        ));
        assert!(quotes_value("Messung: −2,75 Grad.", -2.75));
        assert!(quotes_value("1’250 Meter", 1250.0));
        assert!(quotes_value("1,250.5 metres", 1250.5));
    }

    #[test]
    fn a_qualitative_scenario_does_not_require_a_unit() {
        let s: Scenario = serde_json::from_value(serde_json::json!({
            "basis":[],"parameters":[],"terms":[],"unit":"",
            "explanation":"The rehearsal notes contain no measurements of the scene length."
        }))
        .unwrap();
        assert!(s.valid(1));
    }

    #[test]
    fn scenario_preserves_units_and_break_even_after_revision() {
        fn venue(base: f64, rate: f64) -> Scenario {
            serde_json::from_value(json!({"parameters":[
                {"title":"Personen","unit":"Personen","base":30,"min":1,"max":100,"assumption":"Projektbrief","sources":[1]},
                {"title":"Grundpreis","unit":"CHF","base":base,"min":0,"max":2000,"assumption":"Offerte","sources":[1]}],
                "terms":[{"coefficient":rate,"factors":[1]},{"coefficient":1,"factors":[2]}],"unit":"CHF","explanation":"","basis":[{"source":1,"quote":format!("30 Personen, Grundpreis {base}, Preis pro Person {rate}.")}]})).unwrap()
        }
        let a = venue(950., 15.);
        let b = venue(500., 25.);
        assert!(a.valid(1) && b.valid(1));
        assert_eq!(a.calculate(&[30., 950.]).unwrap()["value"], 1400.0);
        assert_eq!(b.calculate(&[30., 500.]).unwrap()["value"], 1250.0);
        assert_eq!(b.calculate(&[30., 700.]).unwrap()["value"], 1450.0);
        assert_eq!(a.calculate(&[25., 950.]), b.calculate(&[25., 700.]));
        assert!(b.calculate(&[f64::NAN, 700.]).is_none());
        let mut fixed = venue(700., 25.);
        fixed.parameters.pop();
        fixed.terms[1] = Term {
            coefficient: 700.,
            factors: vec![],
        };
        assert!(fixed.valid(1));
        assert_eq!(fixed.calculate(&[25.]).unwrap()["value"], 1325.);
        let mut bad = venue(500., 25.);
        bad.terms[0].factors = vec![0];
        assert!(!bad.valid(1));
        assert!(bad.calculate(&[10., 700.]).is_none());
    }

    #[test]
    fn decision_never_promotes_excluded_or_unknown_options() {
        let option = json!({"title":"Option","eligibility":"met","benefit":"Belegt","drawback":"Offen","reasons":["Preis","Zugang"],"scores":[5,5],"sources":[1]});
        let mut d:Decision=serde_json::from_value(json!({"criteria":[{"title":"Preis","weight":60},{"title":"Zugang","weight":40}],"options":[option,option,option,option]})).unwrap();
        for (i, o) in d.options.iter_mut().enumerate() {
            o.title = format!("Option {i}");
        }
        d.options[1].scores = vec![None, Some(7)];
        d.options[2].eligibility = "unmet".into();
        d.options[3].eligibility = "unknown".into();
        assert!(d.valid(1));
        assert_eq!(
            d.calculate(&[60., 40.]).unwrap()["scores"],
            json!([5.0, null, null, null])
        );
        assert_eq!(
            d.calculate(&[0., 1.]).unwrap()["scores"],
            json!([5.0, 7.0, null, null])
        );
        assert!(d.calculate(&[-1., 40.]).is_none());
    }
}
