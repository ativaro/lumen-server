//! Task tools reuse the HTTP transaction and immutable object publication contract.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    inbox_tasks,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Map, Value, json};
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

/// The task a change names and what it says of it: a field that is not named stays; a date or a mail goes with null or
/// an empty text, the text itself is emptied by an empty one.
fn named(arguments: &Value) -> Result<(Uuid, i64, Map<String, Value>), ApiError> {
    crate::code_source::fields(
        arguments,
        &[
            "id",
            "revision",
            "title",
            "body",
            "due",
            "done",
            "source_id",
        ],
    )?;
    let mut fields = arguments.as_object().ok_or_else(invalid)?.clone();
    let id = fields
        .remove("id")
        .and_then(|id| id.as_str()?.parse().ok())
        .ok_or_else(invalid)?;
    let revision = fields
        .remove("revision")
        .and_then(|revision| revision.as_i64())
        .filter(|revision| *revision >= 1)
        .ok_or_else(invalid)?;
    for key in ["due", "source_id"] {
        if fields.get(key).is_some_and(|value| value == "") {
            fields.insert(key.into(), Value::Null);
        }
    }
    if fields.is_empty() {
        return Err(invalid());
    }
    Ok((id, revision, fields))
}

/// A new task as its call names it: a model may fill every field the tool offers, and an `id` or `revision` of null
/// or „not done“ say the same as not named.
fn new_task(arguments: &Value) -> Value {
    let mut fields = arguments.clone();
    if let Some(fields) = fields.as_object_mut() {
        fields.retain(|key, value| match key.as_str() {
            "id" | "revision" => !value.is_null(),
            "done" => *value != false,
            _ => true,
        });
    }
    fields
}

enum Change {
    Saved(Value),
    Write(Box<Write>),
}

struct Write {
    id: Uuid,
    at: i64,
    body: inbox_tasks::Body,
    edit: Value,
    done: Option<bool>,
    store: Option<crate::file_storage::Location>,
}

async fn change(db: &Database, call: &mut ToolCall, operation: Uuid) -> Result<Change, ApiError> {
    call.workflow(db).await?;
    let allowed = call.allowed();
    // The saved permission of an automation's step covers new tasks, and such a step is not asked (`acts::hold`).
    if !allowed
        && let Some(task) = call.task_id()
        && crate::acts::saved(&mut call.request, task).await?
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die gespeicherte Erlaubnis dieses Schritts gilt nur für neue Aufgaben. Nichts wurde geändert.",
        ));
    }
    let (id, revision, mut fields) = named(&call.arguments)?;
    crate::inbox_metadata::lock(&mut call.request).await?;
    // On her yes: the task as the steps before it on the card left it, and what it did not set out to change stays as it
    // stands now.
    let (at, base) = crate::acts::chain(call, id, revision).await?;
    if let Some(base) = &base {
        crate::acts::meant(&mut fields, |key, value| match value.as_str() {
            Some(text) if key == "body" => inbox_tasks::says(&base["text"], text),
            _ => base.get(key) == Some(value),
        });
    }
    let current = inbox_tasks::row(&mut call.request, id).await?;
    // A text that says what the task says already is not written again.
    if current["revision"] == at
        && fields
            .get("body")
            .and_then(Value::as_str)
            .is_some_and(|text| inbox_tasks::says(&current, text))
    {
        fields.remove("body");
    }
    if !fields.contains_key("body") {
        let (before, saved) = inbox_tasks::change_in(&mut call.request, id, at, &fields).await?;
        return Ok(Change::Saved(changed(allowed, id, at, before, saved)));
    }
    // A new text is written like a new task's: the object between two transactions.
    let (body, done) = inbox_tasks::patched(&current, &fields, at, operation)?;
    let (now, edit, store) = inbox_tasks::stage(&mut call.request, id, &body).await?;
    let Some(edit) = edit else {
        return Ok(Change::Saved(changed(false, id, at, Value::Null, now)));
    };
    let done = fields.contains_key("done").then_some(done);
    Ok(Change::Write(Box::new(Write {
        id,
        at,
        body,
        edit,
        done,
        store,
    })))
}

async fn finish_change(
    db: &Database,
    call: ToolCall,
    proof: &[u8],
    change: Change,
) -> Result<Value, ApiError> {
    let allowed = call.allowed();
    let Write {
        id,
        at,
        body,
        edit,
        done,
        store,
    } = match change {
        Change::Saved(value) => {
            call.finish().await?;
            return Ok(value);
        }
        Change::Write(write) => *write,
    };
    inbox_tasks::storage(store)?;
    call.release().await?;
    let slot = db.upload_slot().await?;
    let (mut fresh, _) = crate::tool::authorize(db, proof).await?;
    fresh.workflow(db).await?;
    crate::inbox_metadata::lock(&mut fresh.request).await?;
    let (was, saved) =
        inbox_tasks::swap(db, &mut fresh.request, slot, id, body, &edit, done, allowed).await?;
    fresh.finish().await?;
    Ok(changed(allowed, id, at, inbox_tasks::said(&was), saved))
}

/// The answer of a change, with its way back: `before` put back at the revision the change left.
fn changed(allowed: bool, id: Uuid, from: i64, before: Value, saved: Value) -> Value {
    let mut value = inbox_tasks::metadata(saved);
    value["url"] = json!("/?app=inbox&area=tasks");
    crate::acts::way_back(
        allowed,
        &mut value,
        |task| json!({"op":"task_change","task":id,"revision":task["revision"],"before":before,"target":id,"from":from,"to":task["revision"]}),
    );
    value
}

pub(crate) async fn create(
    db: &Database,
    call: ToolCall,
    operation: Uuid,
    proof: &[u8],
) -> Result<Value, ApiError> {
    if !call.arguments["id"].is_null() {
        return crate::acts::staged(
            db,
            call,
            Some(operation),
            |db, call| Box::pin(change(db, call, operation)),
            |call, plan| finish_change(db, call, proof, plan),
        )
        .await;
    }
    crate::acts::staged(
        db,
        call,
        Some(operation),
        |db, call| {
            Box::pin(async move {
                call.workflow(db).await?;
                let body = inbox_tasks::tool_body(new_task(&call.arguments), operation)?;
                let (current, store) = inbox_tasks::prepare(&mut call.request, &body).await?;
                Ok((body, current, store))
            })
        },
        |call, (body, current, store)| async move {
            inbox_tasks::storage(store)?;
            finish_new(db, call, proof, body, current).await
        },
    )
    .await
}

async fn finish_new(
    db: &Database,
    call: ToolCall,
    proof: &[u8],
    body: inbox_tasks::Body,
    mut current: Value,
) -> Result<Value, ApiError> {
    let allowed = call.allowed();
    call.release().await?;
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
        |task| json!({"op":"task","task":task["id"],"revision":task["revision"],"made":{"kind":"inbox_task","id":task["id"]},"target":task["id"],"to":task["revision"]}),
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
