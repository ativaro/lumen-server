//! Inbox rules are views and creation requests for the shared Code collection.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::Value;
use uuid::Uuid;

fn fields(value: &Value, allowed: &[&str]) -> Result<(), ApiError> {
    if value
        .as_object()
        .is_none_or(|v| v.keys().any(|k| !allowed.contains(&k.as_str())))
    {
        return Err(invalid());
    }
    Ok(())
}
fn reference(v: &Value) -> Result<(), ApiError> {
    fields(v, &["id", "kind", "revision", "mode"])?;
    v["id"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    if !matches!(v["kind"].as_str(), Some("note" | "file" | "conversation"))
        || v["revision"].as_i64().is_none_or(|v| v < 1)
        || v.get("mode")
            .is_some_and(|v| !matches!(v.as_str(), Some("copy" | "reference")))
    {
        return Err(invalid());
    }
    Ok(())
}
fn project(v: &Value) -> Result<(), ApiError> {
    fields(v, &["project_id", "revision"])?;
    if let Some(id) = v.get("project_id") {
        let id = id.as_str().ok_or_else(invalid)?;
        if !id.is_empty() {
            id.parse::<Uuid>().map_err(|_| invalid())?;
        }
    }
    if v.get("revision")
        .is_some_and(|v| v.as_i64().is_none_or(|v| v < 0))
    {
        return Err(invalid());
    }
    Ok(())
}
pub(crate) fn plan(value: Value) -> Result<Value, ApiError> {
    let plan = crate::code_plan::parse(&value.to_string())?;
    if plan["version"] != 3 {
        return Err(invalid());
    }
    let source = crate::code_plan::config(&plan["nodes"][0])?;
    let kind = source["kind"].as_str().ok_or_else(invalid)?;
    let allowed = match kind {
        "message" => &[
            "kind",
            "text",
            "sender",
            "recipient",
            "subject",
            "attachment_names",
            "has_attachment",
            "trigger",
            "blocks",
        ][..],
        "calendar" => &["kind", "text", "subject", "trigger", "blocks"][..],
        _ => return Err(invalid()),
    };
    fields(&source, allowed)?;
    for (key, v) in source.as_object().ok_or_else(invalid)? {
        if matches!(key.as_str(), "kind" | "trigger" | "blocks") {
            continue;
        }
        if key == "has_attachment" {
            if !v.is_boolean() {
                return Err(invalid());
            }
        } else if v
            .as_str()
            .is_none_or(|v| v.chars().count() > 8000 || v.contains('\0'))
        {
            return Err(invalid());
        }
    }
    if let Some(blocks) = source.get("blocks") {
        crate::code_content::validate(blocks)?;
    }
    let trigger = &source["trigger"];
    if trigger["kind"] != kind {
        return Err(invalid());
    }
    fields(
        trigger,
        if kind == "message" {
            &["kind", "account_id", "mailbox", "sender", "sample"]
        } else {
            &[
                "kind",
                "account_id",
                "calendar",
                "calendar_id",
                "timezone",
                "event",
                "minutes",
                "sample",
            ]
        },
    )?;
    for key in ["account_id", "calendar_id"] {
        if let Some(v) = trigger.get(key) {
            let v = v.as_str().ok_or_else(invalid)?;
            if !v.is_empty() {
                v.parse::<Uuid>().map_err(|_| invalid())?;
            }
        }
    }
    for key in ["mailbox", "sender", "calendar", "event"] {
        if let Some(v) = trigger.get(key)
            && v.as_str()
                .is_none_or(|s| s.chars().count() > 2000 || s.chars().any(|c| c < ' '))
        {
            return Err(invalid());
        }
    }
    if kind == "calendar" {
        if trigger["calendar_id"]
            .as_str()
            .is_some_and(|s| !s.is_empty())
            && ["account_id", "calendar"]
                .iter()
                .any(|key| trigger[*key].as_str().is_some_and(|s| !s.is_empty()))
        {
            return Err(invalid());
        }
        if trigger
            .get("event")
            .is_some_and(|v| !matches!(v.as_str(), Some("created" | "changed" | "upcoming")))
            || trigger
                .get("minutes")
                .is_some_and(|v| v.as_i64().is_none_or(|n| !(0..=10080).contains(&n)))
        {
            return Err(invalid());
        }
        if let Some(zone) = trigger.get("timezone") {
            jiff::tz::TimeZone::get(zone.as_str().ok_or_else(invalid)?).map_err(|_| invalid())?;
        }
    }
    if let Some(sample) = trigger.get("sample").filter(|v| !v.is_null()) {
        let keys = if kind == "message" {
            &["uid", "validity"]
        } else {
            &["uid", "start"]
        };
        fields(sample, keys)?;
        if sample.as_object().is_none_or(|v| v.len() != 2) {
            return Err(invalid());
        }
        if kind == "message" {
            if sample["uid"]
                .as_u64()
                .is_none_or(|n| n == 0 || n > u32::MAX as u64)
                || sample["validity"]
                    .as_str()
                    .is_none_or(|s| s.is_empty() || !s.bytes().all(|c| c.is_ascii_digit()))
            {
                return Err(invalid());
            }
        } else if keys
            .iter()
            .any(|k| sample[*k].as_str().is_none_or(|s| s.chars().count() > 500))
        {
            return Err(invalid());
        }
    }
    for node in plan["nodes"].as_array().ok_or_else(invalid)?.iter().skip(1) {
        let raw = node["config"].as_str().ok_or_else(invalid)?;
        match node["kind"].as_str() {
            Some("mail_action") => {
                if kind != "message" {
                    return Err(invalid());
                }
                crate::code_mail::validate_draft(&crate::code_plan::config(node)?)?;
            }
            Some("tool") if !raw.is_empty() => {
                let v = crate::code_plan::config(node)?;
                fields(&v, &["id", "revision"])?;
                if v.as_object().is_none_or(|v| v.len() != 2)
                    || v["revision"].as_i64().is_none_or(|v| v < 1)
                {
                    return Err(invalid());
                }
                v["id"]
                    .as_str()
                    .ok_or_else(invalid)?
                    .parse::<Uuid>()
                    .map_err(|_| invalid())?;
            }
            Some("read_file") if !raw.is_empty() => {
                reference(&crate::code_plan::config(node)?)?;
            }
            Some("project_note") if !raw.is_empty() => {
                project(&crate::code_plan::config(node)?)?;
            }
            Some("save_file") if !raw.is_empty() => {
                if raw.chars().any(|c| c < ' ') || crate::file_upload::filename(raw)? != raw {
                    return Err(invalid());
                }
            }
            Some("delay")
                if raw.is_empty()
                    || !raw.bytes().all(|c| c.is_ascii_digit())
                    || raw.parse::<u64>().map_err(|_| invalid())? > 3600 =>
            {
                return Err(invalid());
            }
            _ => {}
        }
    }
    Ok(plan)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Rule {
    pub id: Uuid,
    pub name: String,
    pub plan: Value,
    #[serde(default)]
    pub policy: String,
}
pub(crate) async fn create_in(tx: &mut RequestTransaction, body: Rule) -> Result<Value, ApiError> {
    let plan = plan(body.plan)?;
    crate::code_library::insert_automation(tx, body.id, &body.name, "", &plan, &body.policy).await
}
pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("inbox")).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    crate::code_library::authority(&mut tx).await?;
    Ok(tx)
}
pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        512 * 1024,
        Some(Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    let body: Rule = serde_json::from_value(value).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = begin(&db, &headers, &Method::POST).await?;
        let value = create_in(&mut tx, body).await?;
        tx.commit().await?;
        Ok(value)
    })
    .await
    .map(Json)
}
#[derive(Default, Deserialize)]
pub(crate) struct List {
    #[serde(default)]
    offset: i64,
    #[serde(default)]
    archived: bool,
}
pub(crate) async fn list(
    State(db): State<Database>,
    Query(query): Query<List>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let value = crate::code_library::inbox_list(&mut tx, query.offset, query.archived).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn detail(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let value = crate::code_library::entry(&mut tx, id).await?;
    let flow = value["definition"]["flow"]
        .as_str()
        .and_then(|s| serde_json::from_str::<Value>(s).ok());
    if value["kind"] != "automation" || flow.and_then(|p| plan(p).ok()).is_none() {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Diese Automation ist keine Inbox-Regel.",
        ));
    }
    tx.commit().await?;
    Ok(Json(value))
}
