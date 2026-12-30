//! Derived files use verified bytes and the existing immutable publication contract.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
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
pub(crate) const STORAGE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Der Verarbeitungsbereich ist nicht erreichbar oder hat zu wenig freien Speicher.",
);
pub(crate) const BUSY: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Dokumentverarbeitung ist beschäftigt. Bitte erneut versuchen.",
);

/// What a volume of `total` bytes keeps free: a hundredth, at least 256 MiB, but never more than a quarter of it. The
/// deployments give `/tmp` just 256 MiB, where the bare minimum refused every file.
pub(crate) fn kept_free(total: u64) -> u64 {
    (total / 100).max(256 * 1024 * 1024).min(total / 4)
}

/// How many bytes can still be written beside `file` while the volume keeps what it keeps free.
pub(crate) fn room(file: &impl std::os::fd::AsFd) -> Result<u64, ApiError> {
    let (total, free) = sizes(file)?;
    Ok(free.saturating_sub(kept_free(total)))
}

/// The size of the volume `file` lies on, and what is free there.
pub(crate) fn sizes(file: &impl std::os::fd::AsFd) -> Result<(u64, u64), ApiError> {
    let stat = rustix::fs::fstatvfs(file).map_err(|_| STORAGE)?;
    Ok((
        stat.f_blocks.saturating_mul(stat.f_frsize),
        stat.f_bavail.saturating_mul(stat.f_frsize),
    ))
}

pub(crate) fn reserve(file: &std::fs::File, size: u64) -> Result<(), ApiError> {
    let stat = rustix::fs::fstatvfs(file).map_err(|_| STORAGE)?;
    if stat
        .f_bavail
        .saturating_mul(stat.f_frsize)
        .saturating_sub(size)
        < kept_free(stat.f_blocks.saturating_mul(stat.f_frsize))
    {
        return Err(STORAGE);
    }
    Ok(())
}
pub async fn verified(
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
    // The time follows the file: two minutes and a second for each MiB of it.
    tokio::time::timeout(Duration::from_secs(120 + size / (1 << 20)), async {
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

pub async fn restore(
    State(database): State<Database>,
    Path(identity): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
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
    // Proven before it may stand in line, and again after: no transaction is held while it waits.
    tx.commit().await?;
    let slot = database.upload_slot().await?;
    let mut tx = database
        .begin(&headers, &Method::POST, Scope::File { inbox_copy: false })
        .await?;
    file_read::authorize(&mut tx, identity, false).await?;
    file_read::authorize(&mut tx, replaces, false).await?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        tokio::time::timeout(Duration::from_secs(240), async {
            let restored = restore_in(&database, &mut tx, identity, replaces).await?;
            tx.commit().await?;
            Ok(Json(restored))
        })
        .await
        .map_err(|_| STORAGE)?
    })
    .await
}

/// The version `identity` as the file again, a new version after `replaces`, which must be its current one
/// („Als neue Fassung“ in the app, and „Zurücknehmen“ of a new version Lumen saved). The caller says who may ask:
/// the app's route which sessions, the way back the rights of its step. The caller commits.
pub(crate) async fn restore_in(
    database: &Database,
    tx: &mut RequestTransaction,
    identity: Uuid,
    replaces: Uuid,
) -> Result<Value, ApiError> {
    let plan = prepare_restore(tx, identity, replaces, database.origin()).await?;
    publish_restore(database, tx, plan).await
}

pub(crate) struct Restore {
    identity: Uuid,
    replaces: Uuid,
    binding: Option<Uuid>,
    target_binding: Option<Uuid>,
    original: Value,
    current: Value,
}

pub(crate) async fn prepare_restore(
    tx: &mut RequestTransaction,
    identity: Uuid,
    replaces: Uuid,
    origin: &str,
) -> Result<Restore, ApiError> {
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
        .execute(tx.connection())
        .await?;
    let (owner, initial) = row(tx, identity, false, false).await?;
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
    file_upload::lock_project_owner(tx, &owner).await?;
    let binding = file_read::binding(tx, identity).await?;
    let (original, _) = file_read::file(tx, identity, binding, origin).await?;
    let target_binding = file_read::binding(tx, replaces).await?;
    let (current, _) = file_read::file(tx, replaces, target_binding, origin).await?;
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
    crate::drive_edit::mobile(tx, &owner, id(&current, "folder_id")?).await?;
    Ok(Restore {
        identity,
        replaces,
        binding,
        target_binding,
        original,
        current,
    })
}

pub(crate) async fn publish_restore(
    database: &Database,
    tx: &mut RequestTransaction,
    restore: Restore,
) -> Result<Value, ApiError> {
    let Restore {
        identity,
        replaces,
        binding,
        target_binding,
        original,
        current,
    } = restore;
    let stored = Object::open(tx.file_storage(identity).await?).await?;
    let temporary = tokio::task::spawn_blocking(tempfile::tempfile)
        .await
        .map_err(|_| STORAGE)?
        .map_err(|_| STORAGE)?;
    let pinned = verified(stored, &original, Some(temporary), true)
        .await?
        .ok_or(STORAGE)?;
    file_read::same_binding(tx, identity, binding).await?;
    file_read::same_binding(tx, replaces, target_binding).await?;
    file_upload::next_version(database, tx, pinned, &original, &current, None).await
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
pub async fn copy(
    State(database): State<Database>,
    Path(identity): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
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
    // The copy's place before the write place: a copy that waits for its turn holds up no upload.
    let place = database
        .copying_place(crate::waiting::WAIT)
        .await?
        .ok_or(BUSY)?;
    let slot = database.upload_slot().await?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        tokio::time::timeout(Duration::from_secs(240), async {
            let mut tx = copy_actor(&database, &headers).await?;
            let plan = prepare(&mut tx, identity, &body, database.origin()).await?;
            let saved = copy_file(&database, &mut tx, plan, place).await?;
            tx.commit().await?;
            Ok(Json(saved))
        })
        .await
        .map_err(|_| STORAGE)?
    })
    .await
}

pub(crate) struct CopyPlan {
    identity: Uuid,
    copy: Uuid,
    name: String,
    folder: Option<Uuid>,
    original: Value,
    binding: Option<Uuid>,
    owner: file_upload::Owner,
}

pub(crate) async fn prepare(
    tx: &mut RequestTransaction,
    identity: Uuid,
    body: &Value,
    origin: &str,
) -> Result<CopyPlan, ApiError> {
    let name = crate::drive_edit::name(body)?.to_owned();
    let copy = id(body, "operation_id")?.ok_or_else(invalid)?;
    let revision = crate::drive_edit::revision(body)?;
    let folder = id(body, "folder_id")?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
        .execute(tx.connection())
        .await?;
    let (owner, _) = row(tx, identity, false, false).await?;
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
    let binding = file_read::binding(tx, identity).await?;
    let (original, _) = file_read::file(tx, identity, binding, origin).await?;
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
    crate::drive_edit::mobile(tx, &owner, id(&original, "folder_id")?).await?;
    if let Some(folder) = folder
        && !tx.upload_folder_exists(&destination, folder, false).await?
    {
        return Err(ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden."));
    }
    crate::drive_edit::mobile(tx, &destination, folder).await?;
    if original["size"].as_u64().ok_or(CHANGED)? > 512 * 1024 * 1024 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Bitte Dateien bis 512 MiB kopieren.",
        ));
    }
    // A retry can find the copy it just made. Publication verifies the receipt and still catches races.
    if file_upload::named(tx, &destination, folder, &name)
        .await?
        .is_some_and(|found| found != copy)
    {
        return Err(NAME_TAKEN);
    }
    Ok(CopyPlan {
        identity,
        copy,
        name,
        folder,
        original,
        binding,
        owner,
    })
}

pub(crate) async fn copy_file(
    database: &Database,
    tx: &mut RequestTransaction,
    plan: CopyPlan,
    // Taken before `tx` began, so that waiting for it holds no connection.
    _place: crate::access::DocumentPlace,
) -> Result<Value, ApiError> {
    let CopyPlan {
        identity,
        copy,
        name,
        folder,
        original,
        binding,
        owner,
    } = plan;
    let temporary = tokio::task::spawn_blocking(crate::file_content::scratch_file)
        .await
        .map_err(|_| STORAGE)?
        .map_err(|_| STORAGE)?;
    let stored = Object::open(tx.file_storage(identity).await?).await?;
    let pinned = verified(stored, &original, Some(temporary), true)
        .await?
        .ok_or(STORAGE)?;
    let saved = publish_copy(database, tx, copy, &name, folder, &original, pinned).await?;
    file_read::same_binding(tx, identity, binding).await?;
    crate::drive_edit::mobile(tx, &owner, id(&original, "folder_id")?).await?;
    Ok(saved)
}

pub(crate) async fn publish_copy(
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
    let source = id(original, "id")?;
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
            || old["saved_from"] != json!(source)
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
        let stored = Object::open(tx.file_storage(identity).await?).await?;
        verified(stored, &old, None, false).await?;
        return Ok(file_upload::public(old));
    }
    tx.upload_quota(&owner, size as u64, file_upload::quota()?)
        .await?;
    let target = tx.upload_target(false).await?;
    database.register_upload(&target, identity).await?;
    tx.upload_publication_lock(&target, identity).await?;
    database
        .write_upload(&target, identity, pinned.into_std().await)
        .await?;
    // Into its folder at once: a name is taken per folder, so the file never passes through another one.
    let saved = insert(tx, identity, name, folder, original, &target)
        .await
        .map_err(copy_conflict)?;
    crate::drive_edit::event(tx, &owner, "file.created", json!({"id":identity})).await?;
    tx.complete_upload(&target, identity).await?;
    Ok(file_upload::public(saved))
}
pub async fn insert(
    tx: &mut RequestTransaction,
    identity: Uuid,
    name: &str,
    folder: Option<Uuid>,
    original: &Value,
    target: &str,
) -> Result<Value, sqlx::Error> {
    let user = tx.session.id;
    let owner = file_upload::Owner(user, None);
    Ok(sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from,folder_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7,$1,$8,'user',$9::text::uuid,$10) RETURNING to_jsonb(files)")
        .bind(identity).bind(owner.sql()).bind(user).bind(name).bind(original["mime"].as_str()).bind(original["size"].as_i64()).bind(original["sha256"].as_str()).bind(target).bind(original["id"].as_str()).bind(folder).fetch_one(tx.connection()).await?.0)
}
const NAME_TAKEN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Im Zielordner existiert bereits eine Datei mit diesem Namen.",
);

fn copy_conflict(error: sqlx::Error) -> ApiError {
    if error
        .as_database_error()
        .is_some_and(|e| e.code().as_deref() == Some("23505"))
    {
        NAME_TAKEN
    } else {
        error.into()
    }
}

#[cfg(test)]
mod tests {
    use super::kept_free;

    #[test]
    fn a_small_volume_keeps_a_quarter_free_and_a_large_one_a_hundredth() {
        const MIB: u64 = 1024 * 1024;
        assert_eq!(kept_free(256 * MIB), 64 * MIB); // the deployments' /tmp
        assert_eq!(kept_free(1024 * MIB), 256 * MIB);
        assert_eq!(kept_free(1024 * 1024 * MIB), 1024 * 1024 * MIB / 100);
    }
}
