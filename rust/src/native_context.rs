//! Paired clients publish explicit text snapshots and inspect current Drive source metadata.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::io::{Seek, Write};
use uuid::Uuid;

fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Diese Dateikennung wurde bereits anders verwendet.",
    )
}
async fn begin(
    db: &Database,
    headers: &HeaderMap,
    drive: bool,
) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin_device(headers, "tasks").await?;
    if !tx.session.capabilities.iter().any(|c| c == "artifacts")
        || (drive && !tx.session.capabilities.iter().any(|c| c == "drive"))
    {
        return Err(crate::access::Error::Scope.into());
    }
    Ok(tx)
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Text {
    name: String,
    text: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reference {
    id: Uuid,
    kind: String,
    revision: Value,
    #[serde(default = "reference")]
    mode: String,
}
fn reference() -> String {
    "reference".into()
}

pub(crate) async fn capability(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) = crate::notes::input(&db, request, 65536, None, "tasks").await?;
    let body: Reference = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.kind != "file" || body.mode != "reference" {
        return Err(invalid());
    }
    let revision = crate::project_collections::revision(&body.revision)?;
    let mut tx = begin(&db, &headers, true).await?;
    tx.lock_project_material("file", body.id)
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::NOT_FOUND,
                "Die Kontextdatei ist nicht mehr freigegeben.",
            )
        })?;
    // The row is already share-locked above; FOR SHARE under lumen_app would apply the write policy and hide it from readers.
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1 AND NOT trashed AND current AND purpose='user'").bind(body.id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Die Kontextdatei ist nicht mehr freigegeben."))?;
    if row.0["version"].as_i64() != Some(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Dateiversion stimmt nicht überein.",
        ));
    }
    let mut value = crate::document_source::capability(&row.0).public();
    let fields = value.as_object_mut().ok_or_else(invalid)?;
    fields.extend(json!({"id":body.id,"kind":"file","mode":"reference","revision":revision,"title":row.0["name"]}).as_object().unwrap().clone());
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn create(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    // The write place is free again as soon as the body is read: the file store may take long.
    let (headers, value, _) =
        crate::notes::input(&db, request, crate::task_create::PROMPT_BODY, None, "tasks").await?;
    let body: Text = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.name.is_empty()
        || body.name.chars().count() > 180
        || body.name.chars().any(|c| c < ' ' || c == '/' || c == '\\')
    {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, false).await?;
    let owner = Owner(tx.session.id, None);
    let id = Uuid::new_v5(&owner.0, format!("context-file:{id}").as_bytes());
    let name = format!(
        "{} · {id}.txt",
        body.name.chars().take(140).collect::<String>()
    );
    let sha = Sha256::digest(body.text.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await?;
    let row: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let row = if let Some(row) = row {
        if row.0["data_owner"] != json!({"user_id":owner.0,"project_id":null})
            || row.0["author_id"] != json!(owner.0)
            || row.0["name"] != name
            || row.0["mime"] != "text/plain"
            || row.0["size"] != json!(body.text.len())
            || row.0["sha256"] != sha
            || row.0["family"] != json!(id)
            || row.0["purpose"] != "context"
        {
            return Err(conflict());
        }
        // A sent-again request reads the stored bytes with nothing held, then proves device and row again.
        let storage = tx.file_storage(id).await?;
        tx.commit().await?;
        let mut file = crate::file_storage::Object::open(storage).await?;
        if file.size != body.text.len() as u64 {
            return Err(conflict());
        }
        // One read hands out a part only.
        let mut at = 0;
        while at < body.text.len() {
            let part = file.read(at as u64, body.text.len() - at).await?;
            if part.is_empty() || !body.text.as_bytes()[at..].starts_with(&part) {
                return Err(conflict());
            }
            at += part.len();
        }
        tx = begin(&db, &headers, false).await?;
        let again: Option<SqlJson<Value>> =
            sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1")
                .bind(id)
                .fetch_optional(tx.connection())
                .await?;
        if again.map(|again| again.0).as_ref() != Some(&row.0) {
            return Err(conflict());
        }
        row.0
    } else {
        tx.upload_quota(&owner, body.text.len() as u64, crate::file_upload::quota()?)
            .await?;
        let target = tx.app_data_target().await?;
        let mut file = tempfile::tempfile().map_err(crate::file_write::io_error)?;
        file.write_all(body.text.as_bytes())
            .map_err(crate::file_write::io_error)?;
        file.rewind().map_err(crate::file_write::io_error)?;
        crate::photo_publish::store(&db, &mut tx, &target, id, &file, true).await?;
        let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose) VALUES($1,$2::text::lumen_data_owner,$3,$4,'text/plain',$5,$6,$1,$7,'context') RETURNING to_jsonb(files)").bind(id).bind(owner.sql()).bind(owner.0).bind(name).bind(body.text.len() as i64).bind(sha).bind(&target).fetch_one(tx.connection()).await?;
        tx.retire_photo_marker(&target, id, id).await?;
        row.0
    };
    tx.commit().await?;
    Ok(Json(crate::file_upload::public(row)))
}
