//! Task tools reuse the HTTP transaction and immutable object publication contract.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    inbox_tasks,
};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

pub(crate) async fn list(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    crate::code_source::fields(&call.arguments, &["status", "search", "offset", "on"])?;
    let mut args = call.arguments.clone();
    args.as_object_mut()
        .ok_or_else(invalid)?
        .entry("status")
        .or_insert(json!("open"));
    let mut result = crate::inbox_metadata::task_values(
        &mut call.request,
        serde_json::from_value(args).map_err(|_| invalid())?,
    )
    .await?;
    linked(&mut result);
    Ok(result)
}

/// The address that opens a task in the app, for the sources of an answer.
fn address(id: impl std::fmt::Display) -> String {
    format!("/?app=inbox&inbox_task={id}")
}

fn linked(result: &mut Value) {
    for item in result["items"].as_array_mut().into_iter().flatten() {
        if let Some(link) = item["id"].as_str().map(address) {
            item["link"] = link.into();
        }
    }
}

pub(crate) async fn create(
    db: &Database,
    mut call: ToolCall,
    operation: Uuid,
    proof: &[u8],
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    let allowed = call.allowed();
    let body = inbox_tasks::tool_body(call.arguments.clone(), operation)?;
    let mut current = inbox_tasks::prepare(&mut call.request, &body).await?;
    call.finish().await?;
    if current["state"] != "ready" {
        let id = current["id"]
            .as_str()
            .ok_or_else(invalid)?
            .parse()
            .map_err(|_| invalid())?;
        inbox_tasks::write_pending(db, &current, body).await?;
        let (mut fresh, _) = crate::tool::authorize(db, proof).await?;
        fresh.workflow(db).await?;
        current = inbox_tasks::publish(&mut fresh.request, id).await?;
        fresh.finish().await?;
    }
    let mut value = inbox_tasks::metadata(current);
    value["url"] = json!("/?app=inbox&area=tasks");
    crate::acts::way_back(
        allowed,
        &mut value,
        |task| json!({"op":"task","task":task["id"],"revision":task["revision"],"made":{"kind":"inbox_task","id":task["id"]}}),
    );
    Ok(value)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Read {
    area: String,
    resource: Option<Uuid>,
    calendar: Option<Uuid>,
    occurrence: Option<String>,
    #[serde(default)]
    offset: usize,
}

pub(crate) async fn source(
    db: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let args: Read = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if args.area != "tasks"
        || args.offset > 2_000_000
        || args
            .occurrence
            .as_ref()
            .is_some_and(|v| v.chars().count() > 100)
    {
        return Err(invalid());
    }
    let _ = args.calendar;
    call.workflow(db).await?;
    let (title, value) = if let Some(id) = args.resource {
        let (current, location) = inbox_tasks::body_snapshot(&mut call.request, id).await?;
        call.finish().await?;
        let body = inbox_tasks::read_body(&current, location).await?;
        let (mut fresh, _) = crate::tool::authorize(db, proof).await?;
        fresh.workflow(db).await?;
        let latest = inbox_tasks::row(&mut fresh.request, id).await?;
        if latest["revision"] != current["revision"]
            || latest["body_sha256"] != current["body_sha256"]
        {
            return Err(ApiError(
                axum::http::StatusCode::CONFLICT,
                "Die Aufgabe wurde während des Lesens geändert. Bitte erneut lesen.",
            ));
        }
        fresh.finish().await?;
        let mut value = inbox_tasks::metadata(current);
        value["body"] = json!(body);
        (
            value["title"].as_str().ok_or_else(invalid)?.to_owned(),
            value,
        )
    } else {
        let mut value =
            crate::inbox_metadata::task_values(&mut call.request, Default::default()).await?;
        call.finish().await?;
        linked(&mut value);
        ("Aufgaben".into(), value)
    };
    let text = crate::file_upload::python_json(&value);
    let length = text.chars().count();
    let next = args.offset + 24000;
    Ok(
        json!({"title":title,"link":args.resource.map(address),"text":text.chars().skip(args.offset).take(24000).collect::<String>(),"next_offset":(length>next).then_some(next)}),
    )
}
