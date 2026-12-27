//! R21 Audio Studio drafts: account rows whose content is an immutable app-data JSON payload.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    audio_media::{authorize, begin},
    file_upload::Owner,
    task_sources::Source,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::{collections::HashMap, io::Write};
use uuid::Uuid;

/// The longest text of a record: as long as a note may be, so that a long recording's text fits both.
pub(crate) const TEXT: usize = 200_000;
/// A record as it is stored and as it is sent: that text in any script, and what stands beside it.
const MAX_PAYLOAD: usize = 1 << 20;
const AREAS: &[&str] = &["tasks", "media"];
const MISSING: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Der Audio-Inhalt wurde nicht gefunden.",
);
const INCOMPLETE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der gespeicherte Audio-Inhalt ist nicht vollständig.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die gespeicherte Audio-Fassung wurde verändert.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Body {
    title: String,
    mode: String,
    #[serde(default)]
    text: String,
    #[serde(default)]
    attachments: Vec<Source>,
    #[serde(default)]
    recording: Option<Uuid>,
    #[serde(default)]
    id: Option<Uuid>,
    #[serde(default)]
    revision: Option<Value>,
}

fn sha(data: &[u8]) -> String {
    Sha256::digest(data)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// The former `Create`/`Edit` models: forbidden extras, stripped title, bounded explicit sources.
fn content(value: Value, create: bool) -> Result<Body, ApiError> {
    let mut body: Body = serde_json::from_value(value).map_err(|_| invalid())?;
    if create && body.revision.is_some() || !create && body.id.is_some() {
        return Err(invalid());
    }
    if !(1..=200).contains(&body.title.chars().count())
        || !matches!(body.mode.as_str(), "meeting" | "radio")
        || body.text.chars().count() > TEXT
        || body.attachments.len() > 20
    {
        return Err(invalid());
    }
    body.title = body
        .title
        .trim_matches(lumen_memory::unicode::whitespace)
        .to_owned();
    if body.title.is_empty() {
        return Err(invalid());
    }
    for source in &mut body.attachments {
        source.normalize()?;
    }
    if !create {
        let revision =
            crate::project_collections::revision(body.revision.as_ref().ok_or_else(invalid)?)?;
        body.revision = Some(json!(revision));
    }
    Ok(body)
}

/// The original idempotency fingerprint: Pydantic's compact `Create` JSON in field order.
fn fingerprint(body: &Body, id: Uuid) -> String {
    let text = |v: &str| Value::from(v).to_string();
    let refs = body
        .attachments
        .iter()
        .map(|r| {
            format!(
                "{{\"id\":\"{}\",\"kind\":{},\"revision\":{},\"mode\":{}}}",
                r.id,
                text(&r.kind),
                r.revision,
                text(&r.mode)
            )
        })
        .collect::<Vec<_>>()
        .join(",");
    let recording = body
        .recording
        .map(|r| format!("\"{r}\""))
        .unwrap_or_else(|| "null".into());
    sha(format!(
        "{{\"title\":{},\"mode\":{},\"text\":{},\"attachments\":[{refs}],\"recording\":{recording},\"id\":\"{id}\"}}",
        text(&body.title),
        text(&body.mode),
        text(&body.text)
    )
    .as_bytes())
}

fn metadata(row: &Value) -> Value {
    let value = [
        "id", "title", "mode", "revision", "archived", "created", "updated",
    ]
    .iter()
    .map(|k| (k.to_string(), row[*k].clone()))
    .collect::<serde_json::Map<_, _>>();
    crate::drive::public_row(SqlJson(Value::Object(value)))
}

pub(crate) async fn row(
    tx: &mut RequestTransaction,
    id: Uuid,
    write: bool,
) -> Result<Value, ApiError> {
    let row: SqlJson<Value> = sqlx::query_scalar(if write {
        "SELECT to_jsonb(r) FROM audio_records r WHERE id=$1 FOR UPDATE"
    } else {
        "SELECT to_jsonb(r) FROM audio_records r WHERE id=$1 FOR SHARE"
    })
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(MISSING)?;
    Ok(row.0)
}

fn uuid(row: &Value, key: &str) -> Result<Uuid, ApiError> {
    crate::drive_edit::id(row, key)?.ok_or(INCOMPLETE)
}

/// Verify the immutable payload of this exact record revision before returning its content.
pub(crate) async fn load(
    tx: &mut RequestTransaction,
    value: &Value,
    origin: &str,
) -> Result<Value, ApiError> {
    let id = uuid(value, "id")?;
    let revision = value["payload_revision"].as_i64().ok_or(INCOMPLETE)?;
    let expected = Uuid::new_v5(&id, format!("audio-record:{revision}").as_bytes());
    let payload: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1 AND NOT trashed FOR SHARE")
            .bind(uuid(value, "payload_id")?)
            .fetch_optional(tx.connection())
            .await?;
    let payload = payload.ok_or(INCOMPLETE)?.0;
    let size = payload["size"].as_u64().unwrap_or(0);
    if payload["id"] != json!(expected)
        || payload["author_id"] != json!(tx.session.id)
        || payload["purpose"] != "context"
        || payload["mime"] != "application/json"
        || !(1..=MAX_PAYLOAD as u64).contains(&size)
    {
        return Err(INCOMPLETE);
    }
    let location = tx.file_storage(expected).await?;
    let mut source = crate::file_storage::Object::open(location).await?;
    let mut raw = Vec::new();
    while (raw.len() as u64) < source.size.min(MAX_PAYLOAD as u64 + 1) {
        let chunk = source.read(raw.len() as u64, 64 * 1024).await?;
        if chunk.is_empty() {
            break;
        }
        raw.extend_from_slice(&chunk);
    }
    if raw.len() as u64 != size || payload["sha256"] != sha(&raw) {
        return Err(CHANGED);
    }
    let content: Value = serde_json::from_slice(&raw).map_err(|_| CHANGED)?;
    if content["id"] != json!(id.to_string())
        || content["revision"] != json!(revision)
        || content["title"] != value["title"]
        || content["mode"] != value["mode"]
        || !content["text"].is_string()
        || !content["attachments"].is_array()
    {
        return Err(CHANGED);
    }
    authorize(tx, origin).await?;
    let mut result = metadata(value);
    result["text"] = content["text"].clone();
    result["attachments"] = content["attachments"].clone();
    result["recording"] = content["recording"].clone();
    Ok(result)
}

/// Check the explicit sources/recording and publish this revision's immutable payload.
async fn save(
    db: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    body: &Body,
) -> Result<Uuid, ApiError> {
    let origin = db.origin();
    match tx.session.device {
        Device::Desktop { id: device, .. } => {
            crate::audio_media::source_access(tx, device, &body.attachments).await?;
            if let Some(recording) = body.recording {
                let area: String = sqlx::query_scalar(crate::task_create::AUDIO_FILE_AREA)
                    .bind(vec![recording])
                    .fetch_optional(tx.connection())
                    .await?
                    .ok_or(ApiError(
                        StatusCode::NOT_FOUND,
                        "Die Aufnahme ist nicht mehr verfügbar.",
                    ))?;
                let trashed: bool = sqlx::query_scalar("SELECT trashed FROM files WHERE id=$1")
                    .bind(recording)
                    .fetch_one(tx.connection())
                    .await?;
                if trashed {
                    return Err(ApiError(
                        StatusCode::NOT_FOUND,
                        "Die Aufnahme ist nicht mehr verfügbar.",
                    ));
                }
                crate::audio_media::grant(tx, device, &area).await?;
            }
        }
        Device::Mobile(_) => {
            let task = json!({"kind":"speech","context_ids":[],"attachments":body.attachments,"media_file":body.recording});
            if !crate::mobile_events::task_sources(tx, &task).await? {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Kontext ist für dieses mobile Gerät nicht freigegeben.",
                ));
            }
        }
        _ => {}
    }
    let mut refs = Vec::new();
    for source in &body.attachments {
        let mut value = serde_json::to_value(source).map_err(|_| invalid())?;
        value["title"] = crate::audio_media::metadata(tx, source, false).await?["title"].clone();
        refs.push(value);
    }
    if let Some(recording) = body.recording {
        crate::audio_media::recording(tx, recording, origin, false).await?;
    }
    let raw = crate::file_upload::python_json(&json!({"id":id.to_string(),"revision":revision,
        "title":body.title,"mode":body.mode,"text":body.text,"attachments":refs,
        "recording":body.recording.map(|r| r.to_string())}));
    if raw.len() > MAX_PAYLOAD {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Dieser Audio-Inhalt ist zu groß.",
        ));
    }
    let file = Uuid::new_v5(&id, format!("audio-record:{revision}").as_bytes());
    let owner = Owner(tx.session.id, None);
    let name = format!("Lumen Audio-{id}-{revision}.json");
    let digest = sha(raw.as_bytes());
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| {
            crate::task_read::policy(e, "Keine Schreibberechtigung für diesen Bereich.")
        })?;
    let quota = crate::file_upload::quota()?;
    tx.upload_quota(&owner, 0, quota).await?;
    let previous: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(f) FROM files f WHERE id=$1 AND data_owner=$2::text::lumen_data_owner",
    )
    .bind(file)
    .bind(owner.sql())
    .fetch_optional(tx.connection())
    .await?;
    if let Some(SqlJson(previous)) = previous {
        // The same immutable receipt; `load` verifies its stored bytes.
        if previous["author_id"] != json!(owner.0)
            || previous["name"] != name
            || previous["mime"] != "application/json"
            || previous["size"] != json!(raw.len())
            || previous["sha256"] != digest
            || previous["family"] != json!(file)
            || previous["purpose"] != "context"
            || !previous["saved_from"].is_null()
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Dateikennung wurde bereits anders verwendet.",
            ));
        }
    } else {
        tx.upload_quota(&owner, raw.len() as u64, quota).await?;
        let target = tx.app_data_target().await?;
        let mut source = tempfile::tempfile().map_err(crate::file_write::io_error)?;
        source
            .write_all(raw.as_bytes())
            .map_err(crate::file_write::io_error)?;
        std::io::Seek::rewind(&mut source).map_err(crate::file_write::io_error)?;
        db.register_upload(&target, file).await?;
        tx.upload_publication_lock(&target, file).await?;
        db.write_upload(&target, file, source).await?;
        sqlx::query("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose) VALUES($1,$2::text::lumen_data_owner,$3,$4,'application/json',$5,$6,$1,$7,'context')")
            .bind(file).bind(owner.sql()).bind(owner.0).bind(&name).bind(raw.len() as i64).bind(&digest).bind(&target)
            .execute(tx.connection()).await?;
        tx.complete_upload(&target, file).await?;
    }
    authorize(tx, origin).await?;
    Ok(file)
}

async fn changed(tx: &mut RequestTransaction, id: Uuid, revision: &Value) -> Result<(), ApiError> {
    let owner = Owner(tx.session.id, None);
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    crate::drive_edit::event(
        tx,
        &owner,
        "media.changed",
        json!({"id":id.to_string(),"revision":revision}),
    )
    .await
}

async fn input(
    db: &Database,
    request: Request,
    create: bool,
) -> Result<(HeaderMap, Body), ApiError> {
    begin(db, request.headers(), request.method(), Some(AREAS))
        .await?
        .commit()
        .await?;
    let (headers, value, _slot) = crate::notes::body(request, MAX_PAYLOAD).await?;
    Ok((headers, content(value, create)?))
}

pub(crate) async fn listing(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, Some(AREAS)).await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let archived = match params.get("archived") {
        Some(v) => crate::drive_edit::boolean(&json!({"archived":v}), "archived", None)?,
        None => false,
    };
    let offset = crate::project_collections::integer(
        params.get("offset").map(String::as_str).unwrap_or("0"),
    )?;
    if !(0..=5000).contains(&offset) {
        return Err(invalid());
    }
    authorize(&mut tx, db.origin()).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(r) FROM audio_records r WHERE archived=$1 ORDER BY updated DESC,id LIMIT 100 OFFSET $2")
        .bind(archived)
        .bind(offset)
        .fetch_all(tx.connection())
        .await?;
    let result = rows.iter().map(|r| metadata(&r.0)).collect::<Vec<_>>();
    authorize(&mut tx, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(json!(result)))
}

pub(crate) async fn detail(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, Some(AREAS)).await?;
    let id = Uuid::parse_str(&id).map_err(|_| invalid())?;
    authorize(&mut tx, db.origin()).await?;
    let value = row(&mut tx, id, false).await?;
    let result = load(&mut tx, &value, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body) = input(&db, request, true).await?;
    let id = body.id.unwrap_or_else(Uuid::new_v4);
    let hash = fingerprint(&body, id);
    let mut tx = begin(&db, &headers, &Method::POST, Some(AREAS)).await?;
    let origin = db.origin();
    authorize(&mut tx, origin).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("audio-records:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    let previous: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(r) FROM audio_records r WHERE id=$1 FOR SHARE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(SqlJson(previous)) = previous {
        if previous["creation_hash"] != hash {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Audio-Kennung wurde bereits anders verwendet.",
            ));
        }
        let result = load(&mut tx, &previous, origin).await?;
        tx.commit().await?;
        return Ok(Json(result));
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM audio_records")
        .fetch_one(tx.connection())
        .await?;
    if count >= 1000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Die Audio-Sammlung hat ihr Eintragslimit erreicht.",
        ));
    }
    let saved = save(&db, &mut tx, id, 1, &body).await?;
    let value: Option<SqlJson<Value>> = sqlx::query_scalar("INSERT INTO audio_records(id,user_id,title,mode,payload_revision,payload_id,creation_hash) VALUES($1,$2,$3,$4,1,$5,$6) ON CONFLICT(id) DO NOTHING RETURNING to_jsonb(audio_records)")
        .bind(id).bind(tx.session.id).bind(&body.title).bind(&body.mode).bind(saved).bind(&hash)
        .fetch_optional(tx.connection()).await?;
    let value = value
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Diese Audio-Kennung ist nicht verfügbar.",
        ))?
        .0;
    changed(&mut tx, id, &json!(1)).await?;
    let result = load(&mut tx, &value, origin).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn edit(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body) = input(&db, request, false).await?;
    let id = Uuid::parse_str(&id).map_err(|_| invalid())?;
    let revision = body
        .revision
        .as_ref()
        .and_then(Value::as_i64)
        .ok_or_else(invalid)?;
    let mut tx = begin(&db, &headers, &Method::PUT, Some(AREAS)).await?;
    let origin = db.origin();
    authorize(&mut tx, origin).await?;
    let old = row(&mut tx, id, true).await?;
    if old["revision"] != json!(revision) || old["archived"] != false {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Audio-Inhalt wurde geändert oder liegt im Papierkorb.",
        ));
    }
    let saved = save(&db, &mut tx, id, revision + 1, &body).await?;
    let SqlJson(value): SqlJson<Value> = sqlx::query_scalar("UPDATE audio_records SET title=$1,mode=$2,revision=revision+1,payload_revision=revision+1,payload_id=$3,updated=now() WHERE id=$4 RETURNING to_jsonb(audio_records)")
        .bind(&body.title).bind(&body.mode).bind(saved).bind(id)
        .fetch_one(tx.connection()).await?;
    changed(&mut tx, id, &value["revision"]).await?;
    let result = load(&mut tx, &value, origin).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn archive(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    begin(&db, request.headers(), request.method(), Some(AREAS))
        .await?
        .commit()
        .await?;
    let (headers, value, _slot) = crate::notes::body(request, 16 * 1024).await?;
    let id = Uuid::parse_str(&id).map_err(|_| invalid())?;
    if value
        .as_object()
        .is_none_or(|o| o.keys().any(|k| k != "revision" && k != "archived"))
    {
        return Err(invalid());
    }
    let revision =
        crate::project_collections::revision(value.get("revision").ok_or_else(invalid)?)?;
    let archived = crate::drive_edit::boolean(&value, "archived", None)?;
    let mut tx = begin(&db, &headers, &Method::PATCH, Some(AREAS)).await?;
    let origin = db.origin();
    let value = archive_in(&mut tx, id, revision, archived, origin).await?;
    tx.commit().await?;
    Ok(Json(metadata(&value)))
}

/// A recording into its bin or out of it, at the revision the caller saw.
pub(crate) async fn archive_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    archived: bool,
    origin: &str,
) -> Result<Value, ApiError> {
    authorize(tx, origin).await?;
    let old = row(tx, id, true).await?;
    if old["revision"] != json!(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Audio-Inhalt wurde inzwischen geändert.",
        ));
    }
    let SqlJson(value): SqlJson<Value> = sqlx::query_scalar("UPDATE audio_records SET archived=$1,revision=revision+1,updated=now() WHERE id=$2 RETURNING to_jsonb(audio_records)")
        .bind(archived).bind(id)
        .fetch_one(tx.connection()).await?;
    changed(tx, id, &value["revision"]).await?;
    authorize(tx, origin).await?;
    Ok(value)
}
