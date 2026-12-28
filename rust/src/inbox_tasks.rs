//! Personal tasks keep their immutable object receipts and revision-bound metadata.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_storage::{Location, Object},
    inbox_preferences::begin,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Row, types::Json as SqlJson};
use std::{
    io::{Seek, Write},
    time::Duration,
};
use uuid::Uuid;

const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Inbox-Aufgabe nicht gefunden.");
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Aufgabe inzwischen geändert. Bitte neu laden.",
);
const INCOMPLETE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Anlage ist unvollständig. Mit dem ursprünglichen Inhalt erneut versuchen.",
);
const DAMAGED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Der Aufgabeninhalt konnte nicht geprüft werden.",
);

fn digest(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect()
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Body {
    operation_id: Uuid,
    title: String,
    #[serde(default)]
    body: String,
    due: Option<String>,
    source_id: Option<Uuid>,
    #[serde(skip_serializing_if = "Option::is_none")]
    revision: Option<i32>,
}
impl Body {
    fn check(mut self, edit: bool) -> Result<Self, ApiError> {
        if self.title.chars().count() > 300
            || self.body.chars().count() > 12000
            || self.body.len() > 48000
            || self.title.contains('\0')
            || self.body.contains('\0')
            || (edit && self.revision.is_none_or(|v| v < 1))
            || (!edit && self.revision.is_some())
        {
            return Err(invalid());
        }
        self.title = self.title.trim().into();
        if self.title.is_empty() {
            return Err(invalid());
        }
        if let Some(value) = &self.due {
            let date = value.parse::<jiff::civil::Date>().map_err(|_| invalid())?;
            if date.year() < 1 {
                return Err(invalid());
            }
            self.due = Some(date.to_string());
        }
        Ok(self)
    }
    fn fingerprint(&self, edit: bool) -> Result<String, ApiError> {
        let mut value = serde_json::to_value(self).map_err(|_| invalid())?;
        if !edit {
            let fields = value.as_object_mut().ok_or_else(invalid)?;
            fields.remove("operation_id");
            if self.source_id.is_none() {
                fields.remove("source_id");
            }
        }
        Ok(crate::file_upload::python_digest(
            &crate::file_upload::python_json(&value),
        ))
    }
}

pub(crate) fn metadata(row: Value) -> Value {
    let row = crate::drive::public_row(SqlJson(row));
    let mut value = serde_json::Map::new();
    for key in [
        "id",
        "operation_id",
        "title",
        "due",
        "done",
        "trashed",
        "state",
        "revision",
        "source_id",
        "created",
        "updated",
    ] {
        value.insert(key.into(), row[key].clone());
    }
    value.into()
}
pub(crate) async fn row(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    Ok(sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(t) FROM inbox_tasks t WHERE id=$1 FOR UPDATE",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(MISSING)?
    .0)
}
async fn lock(tx: &mut RequestTransaction, name: String) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(name)
        .execute(tx.connection())
        .await?;
    Ok(())
}
/// A mail that is named anew must be there; one that stays (`stored`) may have been deleted or moved since.
async fn source(tx: &mut RequestTransaction, body: &Body, stored: &Value) -> Result<(), ApiError> {
    if let Some(id) = body.source_id
        && *stored != json!(id)
    {
        crate::inbox_messages::reference(tx, id, false).await?;
    }
    Ok(())
}
async fn location(
    tx: &mut RequestTransaction,
    target: &str,
    key: &str,
    stored: bool,
) -> Result<Location, ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let record = sqlx::query("SELECT t.kind,t.checked_at IS NOT NULL AS checked,t.config_cipher,o.header,o.size FROM storage_targets t LEFT JOIN storage_objects o ON o.target_id=t.id AND o.key=$2 WHERE t.id=$1")
        .bind(target).bind(key).fetch_optional(tx.connection()).await?.ok_or(DAMAGED)?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if stored && record.try_get::<Option<i64>, _>("size")?.is_none() {
        return Err(DAMAGED);
    }
    Ok(Location {
        target: target.into(),
        key: key.into(),
        kind: record.try_get("kind")?,
        checked: record.try_get("checked")?,
        config: record.try_get("config_cipher")?,
        header: record.try_get("header")?,
    })
}
async fn target(tx: &mut RequestTransaction) -> Result<Location, ApiError> {
    let target = tx.app_data_target().await?;
    let location = location(tx, &target, "inbox-preflight", false).await?;
    // Files of the apps may stay local (docs/storage.md), unless the server keeps all content elsewhere.
    let external = crate::storage_admin::external_only();
    if !location.checked
        || !matches!(location.kind.as_str(), "local" | "filesystem" | "s3")
        || external && location.kind == "local"
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Bitte zuerst zusätzlichen geprüften Speicher einrichten.",
        ));
    }
    Ok(location)
}

// Only the real write can open the storage key or make a directory.
pub(crate) fn storage(location: Option<Location>) -> Result<(), ApiError> {
    let Some(location) = location else {
        return Ok(());
    };
    let config = crate::file_storage::config(location.config.as_deref())?;
    if location.kind == "s3" {
        crate::file_storage::s3_target(&location, &config)?;
    } else {
        crate::file_storage::local_target(
            &location,
            &config,
            crate::storage_admin::external_only(),
            true,
        )?;
    }
    Ok(())
}
async fn marker(
    tx: &mut RequestTransaction,
    target: &str,
    key: &str,
    acquire: bool,
) -> Result<(), ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    if acquire {
        sqlx::query("SELECT 1 FROM storage_gc WHERE target_id=$1 AND key=$2 FOR UPDATE")
            .bind(target)
            .bind(key)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(DAMAGED)?;
    } else {
        sqlx::query("INSERT INTO storage_gc(target_id,key) VALUES($1,$2) ON CONFLICT DO NOTHING")
            .bind(target)
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(())
}
/// `_slot`: the caller waited for its turn while it held no transaction.
async fn put(
    db: &Database,
    _slot: tokio::sync::OwnedSemaphorePermit,
    target: String,
    key: String,
    text: String,
) -> Result<(), ApiError> {
    let file = tokio::task::spawn_blocking(move || {
        let mut file = tempfile::tempfile().map_err(crate::file_write::io_error)?;
        file.write_all(text.as_bytes())
            .map_err(crate::file_write::io_error)?;
        file.rewind().map_err(crate::file_write::io_error)?;
        Ok::<_, ApiError>(file)
    })
    .await
    .map_err(|_| DAMAGED)??;
    tokio::time::timeout(
        Duration::from_secs(90),
        db.write_inbox_task(&target, &key, file),
    )
    .await
    .map_err(|_| crate::file_storage::UNAVAILABLE)?
}

pub(crate) fn tool_body(mut value: Value, operation: Uuid) -> Result<Body, ApiError> {
    crate::code_source::fields(&value, &["title", "body", "due", "source_id"])?;
    value
        .as_object_mut()
        .ok_or_else(invalid)?
        .insert("operation_id".into(), json!(operation));
    serde_json::from_value::<Body>(value)
        .map_err(|_| invalid())?
        .check(false)
}

pub(crate) async fn prepare(
    tx: &mut RequestTransaction,
    body: &Body,
) -> Result<(Value, Option<Location>), ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    let signature = body.fingerprint(false)?;
    source(tx, body, &Value::Null).await?;
    let id = Uuid::new_v5(
        &tx.session.id,
        format!("inbox-task:{}", body.operation_id).as_bytes(),
    );
    let quota_key = format!("inbox-tasks:{}", tx.session.id);
    lock(tx, quota_key).await?;
    let existing = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(t) FROM inbox_tasks t WHERE id=$1 FOR UPDATE",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let mut store = None;
    let current = if let Some(existing) = existing {
        if existing.0["fingerprint"] != signature {
            return Err(CHANGED);
        }
        existing.0
    } else {
        let count: i64 = sqlx::query_scalar("SELECT count(*) FROM inbox_tasks")
            .fetch_one(tx.connection())
            .await?;
        if count >= 500 {
            return Err(ApiError(
                StatusCode::INSUFFICIENT_STORAGE,
                "Maximal 500 Inbox-Aufgaben einschließlich Papierkorb und begonnener Anlagen.",
            ));
        }
        let target = &store.insert(target(tx).await?).target;
        sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO inbox_tasks(id,owner_id,operation_id,fingerprint,title,due,body_target,body_key,body_size,body_sha256,source_id) VALUES($1,lumen_uid(),$2,$3,$4,$5::text::date,$6,$7,$8,$9,$10) RETURNING to_jsonb(inbox_tasks)")
            .bind(id).bind(body.operation_id).bind(signature).bind(&body.title).bind(&body.due).bind(target).bind(format!("inbox-{}",id.simple())).bind(body.body.len() as i32).bind(digest(body.body.as_bytes())).bind(body.source_id).fetch_one(tx.connection()).await?.0
    };
    Ok((current, store))
}

pub(crate) async fn write_pending(
    db: &Database,
    current: &Value,
    body: Body,
) -> Result<(), ApiError> {
    // The committed task pins its original target through a lost acknowledgement or retry.
    put(
        db,
        db.upload_slot().await?,
        current["body_target"].as_str().ok_or(DAMAGED)?.into(),
        current["body_key"].as_str().ok_or(DAMAGED)?.into(),
        body.body,
    )
    .await
}

pub(crate) async fn publish(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    let current = row(tx, id).await?;
    if current["state"] == "pending" {
        Ok(sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE inbox_tasks SET state='ready',updated=now() WHERE id=$1 RETURNING to_jsonb(inbox_tasks)")
            .bind(id).fetch_one(tx.connection()).await?.0)
    } else {
        Ok(current)
    }
}

async fn create_in(db: &Database, headers: &HeaderMap, body: Body) -> Result<Value, ApiError> {
    let mut tx = begin(db, headers, &Method::POST).await?;
    let (current, store) = prepare(&mut tx, &body).await?;
    storage(store)?;
    tx.commit().await?;
    if current["state"] == "ready" {
        return Ok(metadata(current));
    }
    let id = current["id"]
        .as_str()
        .ok_or(DAMAGED)?
        .parse()
        .map_err(|_| DAMAGED)?;
    write_pending(db, &current, body).await?;
    let mut tx = begin(db, headers, &Method::POST).await?;
    let current = publish(&mut tx, id).await?;
    tx.commit().await?;
    Ok(metadata(current))
}

/// A new text, first half: the edit and the object it goes to, which the collector takes unless the second half
/// comes. Answers the task and the edit, or no edit where this one is published already.
pub(crate) async fn stage(
    tx: &mut RequestTransaction,
    id: Uuid,
    body: &Body,
) -> Result<(Value, Option<Value>, Option<Location>), ApiError> {
    let mut store = None;
    let signature = body.fingerprint(true)?;
    lock(tx, format!("inbox-task-edit:{id}")).await?;
    let current = row(tx, id).await?;
    let prior = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(e) FROM inbox_task_edits e WHERE id=$1 FOR UPDATE",
    )
    .bind(body.operation_id)
    .fetch_optional(tx.connection())
    .await?;
    let prior = if let Some(prior) = prior {
        if prior.0["fingerprint"] != signature || prior.0["task_id"] != id.to_string() {
            return Err(CHANGED);
        }
        if prior.0["state"] == "published" {
            return Ok((current, None, None));
        }
        prior.0
    } else {
        if current["revision"].as_i64() != body.revision.map(i64::from)
            || current["state"] != "ready"
        {
            return Err(CHANGED);
        }
        source(tx, body, &current["source_id"]).await?;
        let target = &store.insert(target(tx).await?).target;
        sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO inbox_task_edits(id,owner_id,task_id,expected_revision,fingerprint,target_id,object_key,body_size,body_sha256) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8) ON CONFLICT DO NOTHING RETURNING to_jsonb(inbox_task_edits)")
            .bind(body.operation_id).bind(id).bind(body.revision).bind(signature).bind(target).bind(format!("inbox-edit-{}",body.operation_id.simple())).bind(body.body.len() as i64).bind(digest(body.body.as_bytes())).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?.0
    };
    if current["revision"].as_i64() != body.revision.map(i64::from) || current["state"] != "ready" {
        return Err(CHANGED);
    }
    source(tx, body, &current["source_id"]).await?;
    marker(
        tx,
        prior["target_id"].as_str().ok_or(DAMAGED)?,
        prior["object_key"].as_str().ok_or(DAMAGED)?,
        false,
    )
    .await?;
    Ok((current, Some(prior), store))
}

/// Second half, in a transaction of its own and with a write slot: the object is written and the task points to it,
/// with `done` when that is set too. `keep`: the replaced object is not handed to the collector, for the way back.
/// Answers the task as it was and as it is.
#[allow(clippy::too_many_arguments)]
pub(crate) async fn swap(
    db: &Database,
    tx: &mut RequestTransaction,
    slot: tokio::sync::OwnedSemaphorePermit,
    id: Uuid,
    body: Body,
    edit: &Value,
    done: Option<bool>,
    keep: bool,
) -> Result<(Value, Value), ApiError> {
    lock(tx, format!("inbox-task-edit:{id}")).await?;
    let current = row(tx, id).await?;
    let state: String =
        sqlx::query_scalar("SELECT state FROM inbox_task_edits WHERE id=$1 FOR UPDATE")
            .bind(body.operation_id)
            .fetch_one(tx.connection())
            .await?;
    if state == "published" {
        return Ok((current.clone(), current));
    }
    if current["revision"].as_i64() != body.revision.map(i64::from) {
        return Err(CHANGED);
    }
    source(tx, &body, &current["source_id"]).await?;
    let destination = edit["target_id"].as_str().ok_or(DAMAGED)?;
    let key = edit["object_key"].as_str().ok_or(DAMAGED)?;
    marker(tx, destination, key, true).await?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='100s'")
        .execute(tx.connection())
        .await?;
    put(db, slot, destination.into(), key.into(), body.body).await?;
    let saved=sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE inbox_tasks SET title=$2,due=$3::text::date,source_id=$4,body_target=$5,body_key=$6,body_size=$7,body_sha256=$8,done=coalesce($9,done),revision=revision+1,updated=now() WHERE id=$1 RETURNING to_jsonb(inbox_tasks)")
        .bind(id).bind(body.title).bind(body.due).bind(body.source_id).bind(destination).bind(key).bind(edit["body_size"].as_i64().ok_or(DAMAGED)? as i32).bind(edit["body_sha256"].as_str().ok_or(DAMAGED)?).bind(done).fetch_one(tx.connection()).await?.0;
    sqlx::query("UPDATE inbox_task_edits SET state='published' WHERE id=$1")
        .bind(body.operation_id)
        .execute(tx.connection())
        .await?;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    sqlx::query("DELETE FROM storage_gc WHERE target_id=$1 AND key=$2")
        .bind(destination)
        .bind(key)
        .execute(tx.connection())
        .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    // an object held for a way back nobody takes stays (at most 48 KB); the collector (`worker/storage.rs`)
    // only asks `files`, so keeping it unmarked is what keeps it.
    if !keep {
        marker(
            tx,
            current["body_target"].as_str().ok_or(DAMAGED)?,
            current["body_key"].as_str().ok_or(DAMAGED)?,
            false,
        )
        .await?;
    }
    Ok((current, saved))
}

async fn edit_in(
    db: &Database,
    headers: &HeaderMap,
    id: Uuid,
    body: Body,
) -> Result<Value, ApiError> {
    let mut tx = begin(db, headers, &Method::PUT).await?;
    let (current, edit, store) = stage(&mut tx, id, &body).await?;
    storage(store)?;
    tx.commit().await?;
    let Some(edit) = edit else {
        return Ok(metadata(current));
    };
    let slot = db.upload_slot().await?;
    let mut tx = begin(db, headers, &Method::PUT).await?;
    let (_, saved) = swap(db, &mut tx, slot, id, body, &edit, None, false).await?;
    tx.commit().await?;
    Ok(metadata(saved))
}

async fn write(db: Database, request: Request, id: Option<Uuid>) -> Result<Json<Value>, ApiError> {
    let (headers, value, _) = crate::notes::input(
        &db,
        request,
        256 * 1024,
        Some(Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    if id.is_none() && value.get("revision").is_some() {
        return Err(invalid());
    }
    let body = serde_json::from_value::<Body>(value)
        .map_err(|_| invalid())?
        .check(id.is_some())?;
    crate::telemetry::owned_request(async move {
        if let Some(id) = id {
            edit_in(&db, &headers, id, body).await
        } else {
            create_in(&db, &headers, body).await
        }
    })
    .await
    .map(Json)
}
pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    write(db, request, None).await
}
pub(crate) async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    write(db, request, Some(id)).await
}
pub(crate) async fn read(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let value = metadata(row(&mut tx, id).await?);
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn content(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let (current, location) = body_snapshot(&mut tx, id).await?;
    tx.commit().await?;
    let text = read_body(&current, location).await?;
    let tx = begin(&db, &headers, &Method::GET).await?;
    tx.commit().await?;
    Ok(Json(json!({"body":text})))
}

pub(crate) async fn body_snapshot(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(Value, Location), ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    let current = row(tx, id).await?;
    if current["state"] != "ready" {
        return Err(INCOMPLETE);
    }
    let location = location(
        tx,
        current["body_target"].as_str().ok_or(DAMAGED)?,
        current["body_key"].as_str().ok_or(DAMAGED)?,
        true,
    )
    .await?;
    Ok((current, location))
}

pub(crate) async fn read_body(current: &Value, location: Location) -> Result<String, ApiError> {
    let mut object = Object::open(location).await.map_err(|_| DAMAGED)?;
    let size = current["body_size"]
        .as_u64()
        .filter(|v| *v <= 48000)
        .ok_or(DAMAGED)?;
    if object.size != size {
        return Err(DAMAGED);
    }
    let bytes = object.read(0, size as usize).await.map_err(|_| DAMAGED)?;
    if bytes.len() != size as usize || digest(&bytes) != current["body_sha256"] {
        return Err(DAMAGED);
    }
    String::from_utf8(bytes).map_err(|_| DAMAGED)
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Status {
    revision: i32,
    done: bool,
    trashed: bool,
}
pub(crate) async fn status(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("inbox")), "inbox").await?;
    let input: Status = serde_json::from_value(value).map_err(|_| invalid())?;
    if input.revision < 1 {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = begin(&db, &headers, &Method::PATCH).await?;
        let row = set_in(
            &mut tx,
            id,
            input.revision.into(),
            input.done,
            input.trashed,
        )
        .await?;
        tx.commit().await?;
        Ok(metadata(row))
    })
    .await
    .map(Json)
}
/// The task as it would read with these fields changed, judged like a saved one; what is not named stays.
pub(crate) fn patched(
    current: &Value,
    fields: &serde_json::Map<String, Value>,
    revision: i64,
    operation: Uuid,
) -> Result<(Body, bool), ApiError> {
    let mut value = json!({"operation_id":operation,"title":current["title"],"due":current["due"],"source_id":current["source_id"],"revision":revision});
    let mut done = current["done"].clone();
    for (key, field) in fields {
        match key.as_str() {
            "done" => done = field.clone(),
            _ => value[key] = field.clone(),
        }
    }
    let body = serde_json::from_value::<Body>(value)
        .map_err(|_| invalid())?
        .check(true)?;
    Ok((body, done.as_bool().ok_or_else(invalid)?))
}

/// Title, date, tick and mail of a task at the revision the caller saw, in one step; its text stays where it is.
/// Answers what the task said before (`said`) and the task as it stands now.
pub(crate) async fn change_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    fields: &serde_json::Map<String, Value>,
) -> Result<(Value, Value), ApiError> {
    let current = row(tx, id).await?;
    if current["revision"] != revision {
        return Err(CHANGED);
    }
    if current["state"] != "ready" {
        return Err(INCOMPLETE);
    }
    let (new, done) = patched(&current, fields, revision, Uuid::nil())?;
    source(tx, &new, &current["source_id"]).await?;
    let saved = sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE inbox_tasks SET title=$2,due=$3::text::date,done=$4,source_id=$5,revision=revision+1,updated=now() WHERE id=$1 RETURNING to_jsonb(inbox_tasks)")
        .bind(id).bind(new.title).bind(new.due).bind(done).bind(new.source_id).fetch_one(tx.connection()).await?.0;
    Ok((said(&current), saved))
}

/// What a change may set, as a task says it now; the text by the object that holds it.
pub(crate) fn said(row: &Value) -> Value {
    json!({"title":row["title"],"due":row["due"],"done":row["done"],"source_id":row["source_id"],"text":text_object(row)})
}
/// The object that holds a task's text.
pub(crate) fn text_object(row: &Value) -> Value {
    json!({"body_target":row["body_target"],"body_key":row["body_key"],"body_size":row["body_size"],"body_sha256":row["body_sha256"]})
}
pub(crate) fn says(row: &Value, text: &str) -> bool {
    row["body_sha256"] == digest(text.as_bytes())
}
/// Points a task back at the text a step replaced and held from the collector, which gets the one the step wrote.
pub(crate) async fn restore_text(
    tx: &mut RequestTransaction,
    id: Uuid,
    text: &Value,
) -> Result<(), ApiError> {
    let current = row(tx, id).await?;
    sqlx::query(
        "UPDATE inbox_tasks SET body_target=$2,body_key=$3,body_size=$4,body_sha256=$5 WHERE id=$1",
    )
    .bind(id)
    .bind(text["body_target"].as_str())
    .bind(text["body_key"].as_str())
    .bind(text["body_size"].as_i64().ok_or(DAMAGED)? as i32)
    .bind(text["body_sha256"].as_str())
    .execute(tx.connection())
    .await?;
    // The collector takes a marked object at once: never the one the task now points to.
    if current["body_key"] == text["body_key"] {
        return Ok(());
    }
    marker(
        tx,
        current["body_target"].as_str().ok_or(DAMAGED)?,
        current["body_key"].as_str().ok_or(DAMAGED)?,
        false,
    )
    .await
}

/// Done and in the bin or not, at the revision the caller saw.
pub(crate) async fn set_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    done: bool,
    trashed: bool,
) -> Result<Value, ApiError> {
    let current = row(tx, id).await?;
    if current["revision"] != revision {
        return Err(CHANGED);
    }
    if current["state"] != "ready" && done {
        return Err(INCOMPLETE);
    }
    let row=sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE inbox_tasks SET done=$2,trashed=$3,revision=revision+1,updated=now() WHERE id=$1 RETURNING to_jsonb(inbox_tasks)")
        .bind(id).bind(done).bind(trashed).fetch_one(tx.connection()).await?;
    Ok(row.0)
}
