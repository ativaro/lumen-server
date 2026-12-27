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

use crate::code_source::{fields, project, reference};

fn checked_plan(value: Value) -> Result<Value, ApiError> {
    let plan = crate::code_plan::parse(&value.to_string())?;
    if plan["version"] != 3 {
        return Err(invalid());
    }
    let source = crate::code_plan::config(&plan["nodes"][0])?;
    crate::code_source::validate(&source)?;
    for node in plan["nodes"].as_array().ok_or_else(invalid)?.iter().skip(1) {
        let raw = node["config"].as_str().ok_or_else(invalid)?;
        match node["kind"].as_str() {
            Some("mail_action") => {
                if source["trigger"]["kind"] != "message" {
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

pub(crate) fn plan(value: Value) -> Result<Value, ApiError> {
    let result = checked_plan(value)?;
    let source = crate::code_plan::config(&result["nodes"][0])?;
    if !matches!(source["kind"].as_str(), Some("message" | "calendar"))
        || source["trigger"]["kind"] != source["kind"]
    {
        return Err(invalid());
    }
    Ok(result)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Rule {
    pub id: Uuid,
    pub name: String,
    pub plan: Value,
    #[serde(default)]
    pub policy: String,
    /// Set by `prepare`: the run that writes it has read what others wrote (`code_writes::mark_foreign`).
    #[serde(skip)]
    pub foreign: bool,
}
pub(crate) async fn create_in(tx: &mut RequestTransaction, body: Rule) -> Result<Value, ApiError> {
    let plan = plan(body.plan)?;
    crate::code_library::insert_automation(
        tx,
        body.id,
        &body.name,
        "",
        &plan,
        &body.policy,
        body.foreign,
    )
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct TaskAutomation {
    id: Uuid,
    revision: i64,
    name: String,
    plan: Value,
    #[serde(default)]
    policy: String,
    #[serde(skip)]
    foreign: bool,
}

async fn task_in(
    tx: &mut RequestTransaction,
    body: TaskAutomation,
    task: Option<Uuid>,
) -> Result<Value, ApiError> {
    if body.revision < 1 {
        return Err(invalid());
    }
    let plan = checked_plan(body.plan)?;
    if crate::code_plan::config(&plan["nodes"][0])?
        .get("trigger")
        .is_none()
    {
        return Err(invalid());
    }
    let description = if let Some(id) = task {
        let row = crate::inbox_tasks::row(tx, id).await?;
        if row["revision"] != body.revision || row["trashed"] == true || row["state"] != "ready" {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Aufgabe inzwischen geändert oder nicht mehr verfügbar. Bitte neu laden.",
            ));
        }
        format!(
            "Erstellt aus Inbox-Aufgabe „{}“ (Fassung {}).",
            row["title"].as_str().ok_or_else(invalid)?,
            body.revision
        )
    } else {
        String::new()
    };
    crate::code_library::insert_automation(
        tx,
        body.id,
        &body.name,
        &description,
        &plan,
        &body.policy,
        body.foreign,
    )
    .await
}

pub(crate) async fn task_plan(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    task_write(db, request, None).await
}

pub(crate) async fn task_automation(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    task_write(db, request, Some(id)).await
}

async fn task_write(
    db: Database,
    request: Request,
    task: Option<Uuid>,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        512 * 1024,
        Some(Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    let body: TaskAutomation = serde_json::from_value(value).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = begin(&db, &headers, &Method::POST).await?;
        let value = task_in(&mut tx, body, task).await?;
        tx.commit().await?;
        Ok(value)
    })
    .await
    .map(Json)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Preparation {
    name: String,
    plan: Value,
    #[serde(default)]
    policy: String,
}

pub(crate) async fn prepare(
    tx: &mut RequestTransaction,
    id: Uuid,
    arguments: Value,
    foreign: bool,
) -> Result<Value, ApiError> {
    let body: Preparation = serde_json::from_value(arguments).map_err(|_| invalid())?;
    let plan = checked_plan(body.plan)?;
    let source = crate::code_plan::config(&plan["nodes"][0])?;
    if source["blocks"]
        .as_array()
        .is_some_and(|v| v.iter().any(|b| b["kind"] == "inbox_tasks"))
    {
        task_in(
            tx,
            TaskAutomation {
                id,
                revision: 1,
                name: body.name,
                plan,
                policy: body.policy,
                foreign,
            },
            None,
        )
        .await
    } else {
        create_in(
            tx,
            Rule {
                id,
                name: body.name,
                plan,
                policy: body.policy,
                foreign,
            },
        )
        .await
    }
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
    let value = detail_in(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn detail_in(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let value = crate::code_library::entry(tx, id).await?;
    let flow = value["definition"]["flow"]
        .as_str()
        .and_then(|s| serde_json::from_str::<Value>(s).ok());
    if value["kind"] != "automation" || flow.and_then(|p| plan(p).ok()).is_none() {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Diese Automation ist keine Inbox-Regel.",
        ));
    }
    Ok(value)
}
