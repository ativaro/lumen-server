//! Source-bound documents consumed by the real renderers; model JSON is never executable UI.
pub(crate) mod notebook;
use crate::project_output::Format;
use notebook::{Decision, Findings, Scenario};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

pub(crate) const MAX_DOCUMENT_BYTES: usize = 512 * 1024;

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Source {
    pub id: Uuid,
    pub revision: u32,
    pub title: String,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub(crate) enum Citation {
    File(Source),
    Note(Source),
    Conversation(Source),
    Web { url: String, title: String },
}
impl Citation {
    pub(crate) fn reference(&self) -> Value {
        let (kind, source) = match self {
            Self::File(source) => ("file", source),
            Self::Note(source) => ("note", source),
            Self::Conversation(source) => ("conversation", source),
            Self::Web { url, title } => {
                return serde_json::json!({"kind":"web","url":url,"title":title});
            }
        };
        serde_json::json!({"id":source.id,"kind":kind,"revision":source.revision,"title":source.title})
    }
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Payload<T> {
    pub title: String,
    pub summary: String,
    pub citations: Vec<Citation>,
    pub content: T,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Section {
    pub heading: String,
    pub text: String,
    pub sources: Vec<usize>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Document {
    pub sections: Vec<Section>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Report {
    pub sections: Vec<Section>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub facts: Vec<ReportFact>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ReportFact {
    pub label: String,
    pub source: usize,
    pub quote: String,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Table {
    pub columns: Vec<String>,
    pub rows: Vec<TableRow>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct TableRow {
    pub cells: Vec<String>,
    pub sources: Vec<usize>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Node {
    pub id: String,
    pub parent: Option<String>,
    pub title: String,
    pub text: String,
    pub sources: Vec<usize>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Mindmap {
    pub nodes: Vec<Node>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Card {
    pub question: String,
    pub answer: String,
    pub sources: Vec<usize>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Flashcards {
    pub cards: Vec<Card>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Question {
    pub question: String,
    pub options: Vec<String>,
    pub correct: usize,
    pub explanation: String,
    pub sources: Vec<usize>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Quiz {
    pub questions: Vec<Question>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Slide {
    pub title: String,
    pub bullets: Vec<String>,
    pub narration: String,
    pub sources: Vec<usize>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Slides {
    pub slides: Vec<Slide>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Infographic {
    pub blocks: Vec<Section>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Audio {
    pub language: String,
    pub sections: Vec<Section>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Video {
    pub language: String,
    pub scenes: Vec<Slide>,
}
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(tag = "format", rename_all = "snake_case", deny_unknown_fields)]
pub(crate) enum Output {
    Summary(Payload<Document>),
    Comparison(Payload<Table>),
    Research(Payload<Document>),
    Mindmap(Payload<Mindmap>),
    Report(Payload<Report>),
    Table(Payload<Table>),
    Flashcards(Payload<Flashcards>),
    Quiz(Payload<Quiz>),
    Slides(Payload<Slides>),
    Infographic(Payload<Infographic>),
    Audio(Payload<Audio>),
    Podcast(Payload<Audio>),
    Video(Payload<Video>),
    Living(Payload<Findings>),
    Decision(Payload<Decision>),
    Scenario(Payload<Scenario>),
    Gaps(Payload<Findings>),
    Explainer(Payload<notebook::Explanation>),
    Debate(Payload<Audio>),
    DebateAudio(Payload<Audio>),
    ActionPlan(Payload<Findings>),
}

const INVALID: &str =
    "Die Ausarbeitung hat kein gültiges, belegtes Ergebnis geliefert. Bitte erneut erstellen.";
fn text(value: &str, max: usize) -> bool {
    !value.trim().is_empty()
        && value.chars().count() <= max
        && !value
            .chars()
            .any(|c| c.is_control() && !matches!(c, '\n' | '\t' | '\r'))
}
fn count(size: usize, max: usize) -> bool {
    (1..=max).contains(&size)
}
fn refs(sources: &[usize], total: usize) -> bool {
    count(sources.len(), 12)
        && sources.iter().all(|i| (1..=total).contains(i))
        && sources.iter().collect::<HashSet<_>>().len() == sources.len()
}
fn sections(items: &[Section], max: usize, total: usize) -> bool {
    count(items.len(), max)
        && items
            .iter()
            .all(|s| text(&s.heading, 160) && text(&s.text, 8000) && refs(&s.sources, total))
}
fn slides(items: &[Slide], max: usize, total: usize) -> bool {
    count(items.len(), max)
        && items.iter().all(|s| {
            text(&s.title, 120)
                && count(s.bullets.len(), 6)
                && s.bullets.iter().all(|b| text(b, 240))
                && text(&s.narration, 1800)
                && refs(&s.sources, total)
        })
}
impl Output {
    pub(crate) fn format(&self) -> Format {
        match self {
            Self::Summary(_) => Format::Summary,
            Self::Comparison(_) => Format::Comparison,
            Self::Research(_) => Format::Research,
            Self::Mindmap(_) => Format::Mindmap,
            Self::Report(_) => Format::Report,
            Self::Table(_) => Format::Table,
            Self::Flashcards(_) => Format::Flashcards,
            Self::Quiz(_) => Format::Quiz,
            Self::Slides(_) => Format::Slides,
            Self::Infographic(_) => Format::Infographic,
            Self::Audio(_) => Format::Audio,
            Self::Podcast(_) => Format::Podcast,
            Self::Video(_) => Format::Video,
            Self::Living(_) => Format::Living,
            Self::Decision(_) => Format::Decision,
            Self::Scenario(_) => Format::Scenario,
            Self::Gaps(_) => Format::Gaps,
            Self::Explainer(_) => Format::Explainer,
            Self::Debate(_) => Format::Debate,
            Self::DebateAudio(_) => Format::DebateAudio,
            Self::ActionPlan(_) => Format::ActionPlan,
        }
    }
    pub(crate) fn header(&self) -> (&str, &str, &[Citation]) {
        macro_rules! header {
            ($value:expr) => {
                (&$value.title, &$value.summary, &$value.citations)
            };
        }
        match self {
            Self::Summary(v) | Self::Research(v) => header!(v),
            Self::Report(v) => header!(v),
            Self::Comparison(v) | Self::Table(v) => header!(v),
            Self::Mindmap(v) => header!(v),
            Self::Flashcards(v) => header!(v),
            Self::Quiz(v) => header!(v),
            Self::Slides(v) => header!(v),
            Self::Infographic(v) => header!(v),
            Self::Audio(v) | Self::Podcast(v) => header!(v),
            Self::Video(v) => header!(v),
            Self::Living(v) | Self::Gaps(v) | Self::ActionPlan(v) => header!(v),
            Self::Decision(v) => header!(v),
            Self::Scenario(v) => header!(v),
            Self::Explainer(v) => header!(v),
            Self::Debate(v) | Self::DebateAudio(v) => header!(v),
        }
    }
    pub(crate) fn parse(
        format: Format,
        raw: &str,
        scope: &Value,
        web: &HashSet<String>,
    ) -> Result<Self, &'static str> {
        if raw.len() > MAX_DOCUMENT_BYTES {
            return Err(INVALID);
        }
        let mut value: Self = serde_json::from_str(raw).map_err(|_| INVALID)?;
        if let Self::Scenario(v) = &mut value
            && !v.content.parameters.is_empty()
        {
            // Computed scenarios present the formula and checked passages; prose explains missing inputs only.
            v.content.explanation.clear();
        }
        let (title, summary, citations) = value.header();
        if value.format() != format
            || !text(title, 160)
            || !text(summary, 4000)
            || !count(citations.len(), 60)
        {
            return Err(INVALID);
        }
        let allowed = scope["sources"].as_array().ok_or(INVALID)?;
        let mut seen = HashSet::new();
        for cite in citations {
            let reference = cite.reference();
            let key = serde_json::to_string(&(
                &reference["kind"],
                &reference["id"],
                &reference["revision"],
                &reference["url"],
            ))
            .map_err(|_| INVALID)?;
            if !seen.insert(key) {
                return Err(INVALID);
            }
            match cite {
                Citation::Web { url, title } => {
                    let target = reqwest::Url::parse(url).map_err(|_| INVALID)?;
                    if (format != Format::Research
                        && crate::tool_contract::project_web(&scope["metadata"]).is_empty())
                        || !text(title, 200)
                        || target.scheme() != "https"
                        || target.host_str().is_none()
                        || !target.username().is_empty()
                        || target.password().is_some()
                        || !web.contains(url)
                    {
                        return Err(INVALID);
                    }
                }
                Citation::File(s) | Citation::Note(s) | Citation::Conversation(s) => {
                    if !text(&s.title, 200)
                        || !allowed.iter().any(|a| {
                            a["eligible"] == true
                                && a["request_only"] != true
                                && a["kind"] == reference["kind"]
                                && a["id"] == reference["id"]
                                && a["revision"] == reference["revision"]
                        })
                    {
                        return Err(INVALID);
                    }
                }
            }
        }
        let total = citations.len();
        let valid = match &value {
            Self::Summary(v) => sections(&v.content.sections, 24, total),
            Self::Research(v) => {
                sections(&v.content.sections, 24, total)
                    && v.content
                        .sections
                        .iter()
                        .flat_map(|s| &s.sources)
                        .any(|i| matches!(citations[i - 1], Citation::Web { .. }))
            }
            Self::Report(v) => {
                sections(&v.content.sections, 24, total)
                    && count(v.content.facts.len(), 60)
                    && v.content.facts.iter().all(|f| {
                        text(&f.label, 240)
                            && (1..=total).contains(&f.source)
                            && (f.quote.is_empty() || text(&f.quote, 360))
                    })
            }
            Self::Comparison(v) | Self::Table(v) => {
                count(v.content.columns.len(), 10)
                    && v.content.columns.iter().all(|s| text(s, 100))
                    && count(v.content.rows.len(), 100)
                    && v.content.rows.iter().all(|r| {
                        r.cells.len() == v.content.columns.len()
                            && r.cells.iter().all(|c| text(c, 1200))
                            && refs(&r.sources, total)
                    })
            }
            Self::Living(v) | Self::Gaps(v) | Self::ActionPlan(v) => v.content.valid(format, total),
            Self::Decision(v) => v.content.valid(total),
            Self::Scenario(v) => v.content.valid(total),
            Self::Explainer(v) => v.content.valid(total),
            Self::Mindmap(v) => valid_map(&v.content, total),
            Self::Flashcards(v) => {
                count(v.content.cards.len(), 60)
                    && v.content.cards.iter().all(|c| {
                        text(&c.question, 500) && text(&c.answer, 2000) && refs(&c.sources, total)
                    })
            }
            Self::Quiz(v) => {
                count(v.content.questions.len(), 30)
                    && v.content.questions.iter().all(|q| {
                        text(&q.question, 800)
                            && count(q.options.len(), 6)
                            && q.options.len() >= 2
                            && q.options.iter().all(|s| text(s, 500))
                            && q.correct < q.options.len()
                            && text(&q.explanation, 2000)
                            && refs(&q.sources, total)
                    })
            }
            Self::Slides(v) => slides(&v.content.slides, 24, total),
            Self::Infographic(v) => sections(&v.content.blocks, 12, total),
            Self::Debate(v) | Self::DebateAudio(v) | Self::Audio(v) | Self::Podcast(v) => {
                let parts = &v.content.sections;
                let dialogue = format == Format::Audio
                    || (parts.len() >= 2
                        && parts[0].heading.trim().to_lowercase()
                            != parts[1].heading.trim().to_lowercase()
                        && parts
                            .iter()
                            .enumerate()
                            .all(|(i, p)| p.heading == parts[i % 2].heading));
                dialogue
                    && crate::media_catalog::language(&v.content.language)
                    && sections(&v.content.sections, 16, total)
                    && v.content
                        .sections
                        .iter()
                        .map(|s| s.text.chars().count())
                        .sum::<usize>()
                        <= 12000
            }
            Self::Video(v) => {
                crate::media_catalog::language(&v.content.language)
                    && slides(&v.content.scenes, 12, total)
                    && v.content
                        .scenes
                        .iter()
                        .map(|s| s.narration.chars().count())
                        .sum::<usize>()
                        <= 12000
            }
        };
        if !valid {
            return Err(INVALID);
        }
        Ok(value)
    }
}
fn valid_map(map: &Mindmap, total: usize) -> bool {
    if !count(map.nodes.len(), 80) || map.nodes.iter().filter(|n| n.parent.is_none()).count() != 1 {
        return false;
    }
    let nodes = map
        .nodes
        .iter()
        .map(|n| (n.id.as_str(), n))
        .collect::<HashMap<_, _>>();
    if nodes.len() != map.nodes.len() {
        return false;
    }
    for node in &map.nodes {
        if !text(&node.id, 48)
            || !node
                .id
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
            || !text(&node.title, 120)
            || !text(&node.text, 2000)
            || !refs(&node.sources, total)
        {
            return false;
        }
        let mut at = node;
        let mut visited = HashSet::new();
        while let Some(parent) = &at.parent {
            if !visited.insert(at.id.as_str()) || visited.len() > 6 {
                return false;
            }
            let Some(next) = nodes.get(parent.as_str()) else {
                return false;
            };
            at = next;
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn fixture(format: &str, content: Value) -> (Value, Value) {
        let id = "10000000-0000-4000-8000-000000000001";
        (
            json!({"format":format,"title":"Belegtes Ergebnis","summary":"Aus den Quellen abgeleitet.",
          "citations":[{"kind":"note","id":id,"revision":2,"title":"Anforderungen"}],"content":content}),
            json!({"sources":[{"kind":"note","id":id,"revision":2,"eligible":true}]}),
        )
    }
    fn accepted(format: Format, value: &Value, scope: &Value) -> bool {
        Output::parse(format, &value.to_string(), scope, &HashSet::new()).is_ok()
    }
    #[test]
    fn graph_rejects_cycles_missing_parents_depth_and_outside_citations() {
        let root = json!({"id":"root","parent":null,"title":"Ziel","text":"Eine reale Anforderung.","sources":[1]});
        let child = json!({"id":"child","parent":"root","title":"Freigabe","text":"Noch offen.","sources":[1]});
        let (value, scope) = fixture("mindmap", json!({"nodes":[root,child]}));
        assert!(accepted(Format::Mindmap, &value, &scope));
        for bad in ["child", "missing"] {
            let mut v = value.clone();
            v["content"]["nodes"][1]["parent"] = json!(bad);
            assert!(!accepted(Format::Mindmap, &v, &scope));
        }
        let mut wrong = value.clone();
        wrong["citations"][0]["revision"] = json!(3);
        assert!(!accepted(Format::Mindmap, &wrong, &scope));
        let mut revoked = scope.clone();
        revoked["sources"][0]["eligible"] = json!(false);
        assert!(!accepted(Format::Mindmap, &value, &revoked));
        let mut external = value.clone();
        external["content"]["nodes"][1]["sources"] = json!([2]);
        assert!(!accepted(Format::Mindmap, &external, &scope));
    }
    #[test]
    fn quizzes_validate_answers_and_do_not_accept_model_extras() {
        let (value, scope) = fixture(
            "quiz",
            json!({"questions":[{"question":"Was ist belegt?","options":["Eine Freigabe fehlt.","Alles ist freigegeben."],"correct":0,"explanation":"Die Notiz hält die offene Freigabe fest.","sources":[1]}]}),
        );
        assert!(accepted(Format::Quiz, &value, &scope));
        let mut bad = value.clone();
        bad["content"]["questions"][0]["correct"] = json!(2);
        assert!(!accepted(Format::Quiz, &bad, &scope));
        let mut extra = value.clone();
        extra["content"]["questions"][0]["execute"] = json!("shell");
        assert!(!accepted(Format::Quiz, &extra, &scope));
        assert!(!accepted(Format::Flashcards, &value, &scope));
    }
    #[test]
    fn research_requires_a_used_external_finding() {
        let (mut doc, scope) = fixture(
            "research",
            json!({"sections":[{"heading":"Migration","text":"A field observation.","sources":[1]}]}),
        );
        assert!(!accepted(Format::Research, &doc, &scope));
        let url = "https://example.org/field-notes";
        doc["citations"]
            .as_array_mut()
            .unwrap()
            .push(json!({"kind":"web","url":url,"title":"Field notes"}));
        let web = HashSet::from([url.to_owned()]);
        assert!(Output::parse(Format::Research, &doc.to_string(), &scope, &web).is_err());
        doc["content"]["sections"][0]["sources"] = json!([1, 2]);
        assert!(Output::parse(Format::Research, &doc.to_string(), &scope, &web).is_ok());
    }

    #[test]
    fn a_project_web_link_is_citable_only_when_offered_and_actually_read() {
        let (mut doc, mut scope) = fixture(
            "summary",
            json!({"sections":[{"heading":"Zins","text":"Die Seite nennt den Zinssatz.","sources":[1,2]}]}),
        );
        let url = "https://example.org/hypothek";
        doc["citations"]
            .as_array_mut()
            .unwrap()
            .push(json!({"kind":"web","url":url,"title":"Hypothek"}));
        let read = HashSet::from([url.to_owned()]);
        let parse = |scope: &Value, web: &HashSet<String>| {
            Output::parse(Format::Summary, &doc.to_string(), scope, web).is_ok()
        };
        assert!(!parse(&scope, &read));
        scope["metadata"] = json!({"web_links":[{"id":"x","title":"Hypothek","url":url}]});
        assert!(!parse(&scope, &HashSet::new()));
        assert!(parse(&scope, &read));
    }

    #[test]
    fn new_reports_need_evidence_but_existing_reports_remain_readable() {
        let (mut doc, scope) = fixture(
            "report",
            json!({"sections":[{"heading":"Archive","text":"The author is unknown.","sources":[1]}]}),
        );
        assert!(serde_json::from_value::<Output>(doc.clone()).is_ok());
        assert!(!accepted(Format::Report, &doc, &scope));
        doc["content"]["facts"] =
            json!([{"label":"Authorship","quote":"The author is unknown.","source":1}]);
        assert!(accepted(Format::Report, &doc, &scope));
        doc["content"]["facts"][0]["source"] = json!(0);
        assert!(!accepted(Format::Report, &doc, &scope));
    }

    #[test]
    fn cited_links_must_be_observed_and_sources_cannot_be_counted_twice() {
        let (mut value, scope) = fixture(
            "research",
            json!({"sections":[{"heading":"Beobachtung","text":"Die Anforderung ist dokumentiert.","sources":[1]}]}),
        );
        value["citations"] =
            json!([{"kind":"web","url":"https://example.org/observed","title":"Gelesene Seite"}]);
        assert!(!accepted(Format::Research, &value, &scope));
        assert!(
            Output::parse(
                Format::Research,
                &value.to_string(),
                &scope,
                &HashSet::from(["https://example.org/observed".into()])
            )
            .is_ok()
        );
        let (mut duplicate, scope) = fixture(
            "report",
            json!({"sections":[{"heading":"Ergebnis","text":"Ein Beleg.","sources":[1]}]}),
        );
        let repeated = duplicate["citations"][0].clone();
        duplicate["citations"]
            .as_array_mut()
            .unwrap()
            .push(repeated);
        duplicate["citations"][1]["title"] = json!("Anderer Titel desselben Belegs");
        assert!(!accepted(Format::Report, &duplicate, &scope));
    }
}
