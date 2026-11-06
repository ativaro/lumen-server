//! Derived files use verified bytes and the existing immutable publication contract.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    drive_edit::{id, row},
    file_read,
    file_storage::Object,
    file_upload,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::{collections::HashMap, time::Duration};
use tokio::io::{AsyncSeekExt, AsyncWriteExt};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Quelldatei stimmt nicht mit dieser Fassung überein.",
);
const STORAGE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Der Verarbeitungsbereich ist nicht erreichbar oder hat zu wenig freien Speicher.",
);

fn reserve(file: &std::fs::File, size: u64) -> Result<(), ApiError> {
    let stat = rustix::fs::fstatvfs(file).map_err(|_| STORAGE)?;
    let reserve = (stat.f_blocks.saturating_mul(stat.f_frsize) / 100).max(256 * 1024 * 1024);
    if stat
        .f_bavail
        .saturating_mul(stat.f_frsize)
        .saturating_sub(size)
        < reserve
    {
        return Err(STORAGE);
    }
    Ok(())
}
pub(crate) async fn verified(
    mut original: Object,
    row: &Value,
    output: Option<std::fs::File>,
    reserve_space: bool,
) -> Result<Option<tokio::fs::File>, ApiError> {
    let size = row["size"].as_u64().ok_or(CHANGED)?;
    if size != original.size {
        return Err(CHANGED);
    }
    let reserve_file = output
        .as_ref()
        .filter(|_| reserve_space)
        .map(|f| {
            reserve(f, size)?;
            f.try_clone().map_err(|_| STORAGE)
        })
        .transpose()?;
    let mut output = output.map(tokio::fs::File::from_std);
    let mut digest = Sha256::new();
    let mut offset = 0;
    tokio::time::timeout(Duration::from_secs(120), async {
        while offset < size {
            let chunk = original.read(offset, 128 * 1024).await?;
            if chunk.is_empty() || offset + chunk.len() as u64 > size {
                return Err(CHANGED);
            }
            digest.update(&chunk);
            if let Some(output) = &mut output {
                output.write_all(&chunk).await.map_err(|_| STORAGE)?;
            }
            offset += chunk.len() as u64;
            if offset % (16 * 1024 * 1024) < chunk.len() as u64
                && let Some(file) = &reserve_file
            {
                reserve(file, 0)?;
            }
        }
        if let Some(output) = &mut output {
            output.flush().await.map_err(|_| STORAGE)?;
            output.rewind().await.map_err(|_| STORAGE)?;
        }
        Ok::<_, ApiError>(())
    })
    .await
    .map_err(|_| STORAGE)??;
    if row["sha256"]
        != digest
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>()
    {
        return Err(CHANGED);
    }
    Ok(output)
}

pub(crate) async fn restore(
    State(database): State<Database>,
    Path(identity): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let replaces = params
        .get("replaces")
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)?;
    let mut tx = database
        .begin(&headers, &Method::POST, Scope::File { inbox_copy: false })
        .await?;
    file_read::authorize(&mut tx, identity, false).await?;
    let slot = database.upload_slot()?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        tokio::time::timeout(Duration::from_secs(240), async {
            sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
                .execute(tx.connection())
                .await?;
            let (owner, initial) = row(&mut tx, identity, false, false).await?;
            if initial["purpose"] != "user" {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Diese Datei gehört zu einer App. Zuerst in Drive speichern.",
                ));
            }
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(owner.key())
                .execute(tx.connection())
                .await?;
            file_upload::lock_project_owner(&mut tx, &owner).await?;
            let binding = file_read::binding(&mut tx, identity).await?;
            let (original, _) =
                file_read::file(&mut tx, identity, binding, database.origin()).await?;
            file_read::authorize(&mut tx, replaces, false).await?;
            let target_binding = file_read::binding(&mut tx, replaces).await?;
            let (current, _) =
                file_read::file(&mut tx, replaces, target_binding, database.origin()).await?;
            if current["purpose"] != "user" || original["family"] != current["family"] {
                return Err(ApiError(StatusCode::CONFLICT, "Das ist eine andere Datei."));
            }
            if current["trashed"] == true {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Bitte zuerst die Datei aus dem Papierkorb wiederherstellen.",
                ));
            }
            let allowed: bool = sqlx::query_scalar(
                "SELECT lumen_drive_file_write(data_owner,family) FROM files WHERE id=$1",
            )
            .bind(replaces)
            .fetch_one(tx.connection())
            .await?;
            if !allowed {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieser Inhalt ist nicht zum Bearbeiten freigegeben.",
                ));
            }
            if current["current"] != true {
                return Err(ApiError(
                    StatusCode::NOT_FOUND,
                    "Die zu ersetzende Datei ist nicht verfügbar.",
                ));
            }
            tx.upload_quota(
                &owner,
                original["size"].as_u64().ok_or(CHANGED)?,
                file_upload::quota()?,
            )
            .await?;
            crate::drive_edit::mobile(&mut tx, &owner, id(&current, "folder_id")?).await?;
            let stored = Object::open(tx.file_storage(identity).await?, false).await?;
            let temporary = tokio::task::spawn_blocking(tempfile::tempfile)
                .await
                .map_err(|_| STORAGE)?
                .map_err(|_| STORAGE)?;
            let pinned = verified(stored, &original, Some(temporary), true)
                .await?
                .ok_or(STORAGE)?;
            file_read::same_binding(&mut tx, identity, binding).await?;
            file_read::same_binding(&mut tx, replaces, target_binding).await?;
            file_upload::restore_version(&database, tx, pinned, &original, &current)
                .await
                .map(Json)
        })
        .await
        .map_err(|_| STORAGE)?
    })
    .await
}

async fn copy_actor(
    database: &Database,
    headers: &HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    let tx = database
        .begin(headers, &Method::POST, Scope::Area("drive"))
        .await?;
    if matches!(
        tx.session.device,
        Device::Desktop { .. } | Device::Paired(_)
    ) {
        return Err(crate::access::Error::Scope.into());
    }
    Ok(tx)
}
pub(crate) async fn copy(
    State(database): State<Database>,
    Path(identity): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(request.uri())?;
    let headers = request.headers().clone();
    copy_actor(&database, &headers).await?.commit().await?;
    let bytes = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    if body.as_object().ok_or_else(invalid)?.keys().any(|k| {
        !matches!(
            k.as_str(),
            "name" | "operation_id" | "folder_id" | "revision"
        )
    }) {
        return Err(invalid());
    }
    let name = crate::drive_edit::name(&body)?.to_owned();
    let copy = id(&body, "operation_id")?.ok_or_else(invalid)?;
    let revision = crate::drive_edit::revision(&body)?;
    let folder = id(&body, "folder_id")?;
    let slot = database.upload_slot()?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        tokio::time::timeout(Duration::from_secs(240), async {
            let mut tx = copy_actor(&database, &headers).await?;
            sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
                .execute(tx.connection())
                .await?;
            let (owner, _) = row(&mut tx, identity, false, false).await?;
            let destination = file_upload::Owner(tx.session.id, None);
            let keys = std::collections::BTreeSet::from([owner.key(), destination.key()]);
            for key in keys {
                sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                    .bind(key)
                    .execute(tx.connection())
                    .await?;
            }
            let role: Option<String> =
                sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner)")
                    .bind(owner.sql())
                    .fetch_one(tx.connection())
                    .await?;
            if role.is_some() {
                sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner)")
                    .bind(owner.sql())
                    .execute(tx.connection())
                    .await
                    .map_err(|_| ApiError::from(crate::access::Error::Scope))?;
            }
            let binding = file_read::binding(&mut tx, identity).await?;
            let (original, _) =
                file_read::file(&mut tx, identity, binding, database.origin()).await?;
            if original["purpose"] != "user" {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Diese Datei gehört zu einer App. Zuerst in Drive speichern.",
                ));
            }
            if original["current"] != true
                || original["trashed"] != false
                || original["revision"] != revision
            {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Die Dateiauswahl wurde geändert. Bitte erneut auswählen.",
                ));
            }
            crate::drive_edit::mobile(&mut tx, &owner, id(&original, "folder_id")?).await?;
            if let Some(folder) = folder
                && !tx.upload_folder_exists(&destination, folder, false).await?
            {
                return Err(ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden."));
            }
            crate::drive_edit::mobile(&mut tx, &destination, folder).await?;
            if original["size"].as_u64().ok_or(CHANGED)? > 512 * 1024 * 1024 {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Bitte Dateien bis 512 MiB kopieren.",
                ));
            }
            let _processing = database.pdf_read_slot().await?.ok_or(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Dokumentverarbeitung ist beschäftigt. Bitte erneut versuchen.",
            ))?;
            let temporary = tokio::task::spawn_blocking(crate::file_content::scratch_file)
                .await
                .map_err(|_| STORAGE)?
                .map_err(|_| STORAGE)?;
            let stored = Object::open(tx.file_storage(identity).await?, false).await?;
            let pinned = verified(stored, &original, Some(temporary), true)
                .await?
                .ok_or(STORAGE)?;
            let saved =
                publish_copy(&database, &mut tx, copy, &name, folder, &original, pinned).await?;
            file_read::same_binding(&mut tx, identity, binding).await?;
            crate::drive_edit::mobile(&mut tx, &owner, id(&original, "folder_id")?).await?;
            tx.commit().await?;
            Ok(Json(saved))
        })
        .await
        .map_err(|_| STORAGE)?
    })
    .await
}

async fn publish_copy(
    database: &Database,
    tx: &mut RequestTransaction,
    identity: Uuid,
    name: &str,
    folder: Option<Uuid>,
    original: &Value,
    pinned: tokio::fs::File,
) -> Result<Value, ApiError> {
    let user = tx.session.id;
    let owner = file_upload::Owner(user, None);
    let size = original["size"].as_i64().ok_or(CHANGED)?;
    let sha = original["sha256"].as_str().ok_or(CHANGED)?;
    let source = id(original, "id")?.ok_or(CHANGED)?;
    let mime = original["mime"].as_str().ok_or(CHANGED)?;
    tx.upload_quota(&owner, 0, file_upload::quota()?).await?;
    if let Some(old) =
        sqlx::query_scalar::<_, SqlJson<Value>>("SELECT to_jsonb(f) FROM files f WHERE id=$1")
            .bind(identity)
            .fetch_optional(tx.connection())
            .await?
    {
        let old = old.0;
        if old["data_owner"] != json!({"user_id":user,"project_id":null})
            || old["author_id"] != user.to_string()
            || old["name"] != name
            || old["mime"] != mime
            || old["size"] != size
            || old["sha256"] != sha
            || old["family"] != identity.to_string()
            || old["purpose"] != "user"
            || old["saved_from"] != source.to_string()
            || id(&old, "folder_id")? != folder
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Kopierkennung wurde bereits anders verwendet.",
            ));
        }
        if !tx.copy_reservation(identity, size, sha).await? {
            return Err(CHANGED);
        }
        let stored = Object::open(tx.file_storage(identity).await?, true).await?;
        verified(stored, &old, None, false).await?;
        return Ok(file_upload::public(old));
    }
    tx.upload_quota(&owner, size as u64, file_upload::quota()?)
        .await?;
    let target = tx.upload_target(false).await?;
    database.register_upload(&target, identity).await?;
    tx.upload_publication_lock(&target, identity).await?;
    database
        .write_upload(&target, identity, pinned.into_std().await, true)
        .await?;
    // Keep the existing immutable-file insert contract; the folder is set in the same transaction.
    let saved = insert(tx, identity, name, original, &target)
        .await
        .map_err(copy_conflict)?;
    sqlx::query("UPDATE files SET folder_id=$1 WHERE id=$2")
        .bind(folder)
        .bind(identity)
        .execute(tx.connection())
        .await
        .map_err(copy_conflict)?;
    crate::drive_edit::event(tx, &owner, "file.created", json!({"id":identity})).await?;
    tx.complete_upload(&target, identity).await?;
    let mut saved = saved;
    saved["folder_id"] = json!(folder);
    Ok(file_upload::public(saved))
}
pub(crate) async fn insert(
    tx: &mut RequestTransaction,
    identity: Uuid,
    name: &str,
    original: &Value,
    target: &str,
) -> Result<Value, sqlx::Error> {
    let user = tx.session.id;
    let owner = file_upload::Owner(user, None);
    Ok(sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7,$1,$8,'user',$9::text::uuid) RETURNING to_jsonb(files)")
        .bind(identity).bind(owner.sql()).bind(user).bind(name).bind(original["mime"].as_str()).bind(original["size"].as_i64()).bind(original["sha256"].as_str()).bind(target).bind(original["id"].as_str()).fetch_one(tx.connection()).await?.0)
}
fn copy_conflict(error: sqlx::Error) -> ApiError {
    if error
        .as_database_error()
        .is_some_and(|e| e.code().as_deref() == Some("23505"))
    {
        ApiError(
            StatusCode::CONFLICT,
            "Im Zielordner existiert bereits eine Datei mit diesem Namen.",
        )
    } else {
        error.into()
    }
}
