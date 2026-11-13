//! Pure observation-output validation. It neither opens sources nor grants publication rights.
use jiff::{SignedDuration, Timestamp};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    io::{Read, Write},
};
use uuid::Uuid;

const LIMIT: usize = 1024 * 1024;
const INVALID: &str = "Die Projektprüfung enthält keine gültigen Quellenbelege. Es wurde kein Vorschlag veröffentlicht.";

pub(crate) fn verify(
    raw: &str,
    sources: &Value,
    now: Timestamp,
) -> Result<Value, crate::api::ApiError> {
    let invalid = || crate::api::ApiError(axum::http::StatusCode::UNPROCESSABLE_ENTITY, INVALID);
    let sources = sources.as_array().ok_or_else(invalid)?.iter().map(|s| json!({
        "id":s["id"],"kind":s.get("kind").cloned().unwrap_or(json!("note")),
        "revision":s["revision"],"body":s["body"],"anchor_id":s["anchor_id"],"connection_id":s["connection_id"]
    })).collect::<Vec<_>>();
    let input = serde_json::from_value(json!({"operation":"evaluate","raw":raw,"sources":sources}))
        .map_err(|_| invalid())?;
    evaluate(input, now).map_err(|_| invalid())
}

#[derive(Clone, Copy, Default, Deserialize, Serialize, Eq, PartialEq, Hash)]
#[serde(rename_all = "snake_case")]
enum Kind {
    #[default]
    Note,
    ProjectTask,
    File,
    Inbox,
    Calendar,
    Mcp,
    InboxTask,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Source {
    id: Uuid,
    #[serde(default)]
    kind: Kind,
    revision: i64,
    body: String,
    anchor_id: Option<Uuid>,
    connection_id: Option<Uuid>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Evidence {
    id: Uuid,
    #[serde(default)]
    kind: Kind,
    revision: i64,
    quote: String,
    connection_id: Option<Uuid>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Finding {
    key: String,
    title: String,
    detail: String,
    due: Option<String>,
    next_step: String,
    evidence: Vec<Evidence>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Evaluation {
    summary: String,
    findings: Vec<Finding>,
    next_review_at: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Review {
    summary: String,
    findings: Vec<Finding>,
    next_review_at: Option<String>,
    new_attention_reason: Value,
    new_preparation_reason: Value,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Feedback {
    key: String,
    active: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    operation: String,
    raw: String,
    sources: Vec<Source>,
    #[serde(default)]
    feedback: Vec<Feedback>,
}
fn length(text: &str, min: usize, max: usize) -> Result<(), ()> {
    if (min..=max).contains(&text.chars().count()) {
        Ok(())
    } else {
        Err(())
    }
}
fn time(value: &str) -> Result<Timestamp, ()> {
    value.parse().map_err(|_| ())
}
fn reason(value: &Value) -> Result<Option<&str>, ()> {
    if value.is_null() {
        return Ok(None);
    }
    let text = value.as_str().ok_or(())?;
    length(text, 0, 1000)?;
    Ok(Some(text.trim()))
}
fn shape(value: &Evaluation, now: Timestamp) -> Result<(), ()> {
    length(&value.summary, 0, 16000)?;
    if value.findings.len() > 5 {
        return Err(());
    }
    if let Some(review) = &value.next_review_at {
        let review = time(review)?;
        if review < now + SignedDuration::from_secs(60)
            || review > now + SignedDuration::from_secs(366 * 86400)
        {
            return Err(());
        }
    }
    for finding in &value.findings {
        length(&finding.key, 1, 160)?;
        length(&finding.title, 1, 160)?;
        length(&finding.detail, 0, 2000)?;
        length(&finding.next_step, 1, 2000)?;
        if let Some(due) = &finding.due {
            time(due)?;
        }
        if !(1..=5).contains(&finding.evidence.len()) {
            return Err(());
        }
        for evidence in &finding.evidence {
            length(&evidence.quote, 8, 1000)?;
            if evidence.revision < 1 {
                return Err(());
            }
        }
    }
    Ok(())
}
fn evidence(value: &mut Evaluation, sources: &[Source]) -> Result<(), ()> {
    let sources: HashMap<_, _> = sources.iter().map(|s| ((s.kind, s.id), s)).collect();
    let mut keys = HashSet::new();
    for finding in &mut value.findings {
        if !keys.insert(finding.key.clone()) {
            return Err(());
        }
        let mut anchored = false;
        for reference in &mut finding.evidence {
            let source = sources.get(&(reference.kind, reference.id)).ok_or(())?;
            if source.revision != reference.revision || !source.body.contains(&reference.quote) {
                return Err(());
            }
            anchored |= finding
                .key
                .starts_with(&format!("{}:", source.anchor_id.unwrap_or(source.id)));
            if reference.kind == Kind::Mcp {
                reference.connection_id = Some(source.connection_id.ok_or(())?);
            } else if reference.connection_id.is_some() {
                return Err(());
            }
        }
        if !anchored {
            return Err(());
        }
    }
    Ok(())
}
fn evaluate(input: Input, now: Timestamp) -> Result<Value, ()> {
    if input.sources.len() > 1000 || input.feedback.len() > 100 {
        return Err(());
    }
    let (mut value, preparation) = match input.operation.as_str() {
        "evaluate" if input.feedback.is_empty() => (
            serde_json::from_str::<Evaluation>(&input.raw).map_err(|_| ())?,
            None,
        ),
        "review" => {
            let review: Review = serde_json::from_str(&input.raw).map_err(|_| ())?;
            let attention = reason(&review.new_attention_reason)?;
            let preparation = reason(&review.new_preparation_reason)?
                .filter(|s| !s.is_empty())
                .map(str::to_owned);
            let mut value = Evaluation {
                summary: review.summary,
                findings: review.findings,
                next_review_at: review.next_review_at,
            };
            shape(&value, now)?;
            if attention.is_none_or(str::is_empty) {
                let active: HashSet<_> = input
                    .feedback
                    .iter()
                    .filter(|f| f.active)
                    .map(|f| f.key.as_str())
                    .collect();
                value.findings.retain(|f| active.contains(f.key.as_str()));
            }
            (value, preparation)
        }
        _ => return Err(()),
    };
    shape(&value, now)?;
    evidence(&mut value, &input.sources)?;
    if input.operation == "review" {
        Ok(
            json!({"new_preparation_reason":if value.findings.is_empty(){None}else{preparation},"evaluation":value}),
        )
    } else {
        Ok(json!(value))
    }
}

/// taskexec: check one model result (`evaluate` or `review`) against the supplied sources.
/// Any defect is the one fixed refusal; nothing of the model's text is repeated.
pub(crate) fn checked(input: Value) -> Result<Value, crate::api::ApiError> {
    serde_json::from_value::<Input>(input)
        .map_err(|_| ())
        .and_then(|input| evaluate(input, Timestamp::now()))
        .map_err(|_| crate::api::ApiError(axum::http::StatusCode::UNPROCESSABLE_ENTITY, INVALID))
}

/// taskexec: the shape of an evaluation alone; its evidence is checked against the sources later.
pub(crate) fn shaped(value: Value) -> Option<String> {
    let value: Evaluation = serde_json::from_value(value).ok()?;
    shape(&value, Timestamp::now()).ok()?;
    serde_json::to_string(&value).ok()
}

pub fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut raw = Vec::new();
    std::io::stdin()
        .take((LIMIT + 1) as u64)
        .read_to_end(&mut raw)?;
    let result = if raw.len() <= LIMIT {
        serde_json::from_slice::<Input>(&raw)
            .map_err(|_| ())
            .and_then(|input| evaluate(input, Timestamp::now()))
    } else {
        Err(())
    };
    let reply = match result {
        Ok(value) => json!({"result":value}),
        Err(()) => json!({"status":422,"detail":INVALID}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&reply)?)?;
    Ok(())
}
