//! The original transfer and current grant must agree before I/O.
use super::{Transfer, principal};
use crate::{
    access::{Device, RequestTransaction, Session},
    api::ApiError,
    file_upload::{filename, fingerprint_fields, is_photo, mobile_lock, photo_mime},
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::{Row, types::Json};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Das ursprüngliche Upload-Receipt wurde verändert.",
);
const RETIRED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese ältere Übertragung kann nicht fortgesetzt werden. Bitte die Datei erneut hochladen.",
);
const DENIED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Die ursprüngliche Gerätefreigabe ist nicht mehr verfügbar.",
);

pub(super) fn string<'a>(value: &'a Value, name: &str) -> Result<&'a str, ApiError> {
    value[name].as_str().ok_or(CHANGED)
}
pub(super) fn optional_uuid(value: &Value, name: &str) -> Result<Option<Uuid>, ApiError> {
    if value[name].is_null() {
        return Ok(None);
    }
    string(value, name)?.parse().map(Some).map_err(|_| CHANGED)
}

/// A phone with the right "chat" but not "drive", or a chat window of a desktop, whatever its device holds: it may add
/// the attachment of a message, a new file in the person's own Drive, and nothing else. `check` holds that limit for
/// every part of a transfer.
pub(crate) fn attaching(session: &Session) -> bool {
    let has = |right: &str| session.capabilities.iter().any(|value| value == right);
    has("chat")
        && match &session.device {
            Device::Mobile(_) => !has("drive"),
            // The only transfer this window can carry out: the others belong to the Drive and Code apps.
            Device::Desktop { app, .. } => app == "chat",
            _ => false,
        }
}

async fn mobile_authority(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    let csrf = tx.session.csrf.clone();
    sqlx::query("SELECT lumen_lock_mobile_upload($1,$2)")
        .bind(id)
        .bind(csrf)
        .execute(tx.connection())
        .await
        .map_err(|_| DENIED)?;
    Ok(())
}

/// A phone that holds "photos" but not "drive", or the Photos window of a desktop: it adds pictures to a photo library
/// and nothing else, as `POST /files` admits them. `check` holds that limit for every part of a transfer.
pub(crate) fn picturing(session: &Session) -> bool {
    let has = |right: &str| session.capabilities.iter().any(|value| value == right);
    has("photos")
        && match &session.device {
            Device::Mobile(_) => !has("drive"),
            Device::Desktop { app, .. } => app == "photos",
            _ => false,
        }
}

pub(super) async fn lock_area(tx: &mut RequestTransaction, photo: bool) -> Result<(), ApiError> {
    // The grant of an attachment is locked with its transfer (`mobile_authority`, `lumen_drive_migration_upload`).
    if attaching(&tx.session) {
        return Ok(());
    }
    if let Device::Desktop { id, ref app } = tx.session.device {
        if app != "code" {
            return Err(DENIED);
        }
        sqlx::query("SELECT lumen_lock_code_workflow_device($1,NULL)")
            .bind(id)
            .execute(tx.connection())
            .await
            .map_err(|_| DENIED)?;
        for area in [if photo { "photos" } else { "drive" }, "artifacts"] {
            sqlx::query("SELECT lumen_lock_code_area($1,$2)")
                .bind(id)
                .bind(area)
                .execute(tx.connection())
                .await
                .map_err(|_| DENIED)?;
        }
    } else {
        mobile_lock(tx, photo).await?;
    }
    Ok(())
}

// A previous binary must never publish a private delivery as an ordinary Drive upload.
pub(super) fn transfer_id(
    session: &Session,
    owner: &crate::file_upload::Owner,
    request: Uuid,
    meta: &Value,
) -> Result<Uuid, ApiError> {
    let mut key = format!("{}:{request}", owner.key());
    if let Some(import) = optional_uuid(meta, "import_id")? {
        key.push_str(&format!(":import:{import}"));
    }
    Ok(Uuid::new_v5(&principal(session), key.as_bytes()))
}
pub(crate) async fn check(
    tx: &mut RequestTransaction,
    transfer: &Transfer,
) -> Result<Option<Value>, ApiError> {
    let meta = &transfer.metadata;
    let folder = optional_uuid(meta, "folder")?;
    let replaces = optional_uuid(meta, "replaces")?;
    let request = Uuid::parse_str(string(meta, "request_id")?).map_err(|_| CHANGED)?;
    let pictures = picturing(&tx.session);
    // An attachment of a message names no folder: a phone with "chat" and "photos" that names one adds a picture.
    let attaching = attaching(&tx.session) && !(pictures && folder.is_some());
    if attaching && (folder.is_some() || replaces.is_some()) {
        return Err(DENIED);
    }
    let picture = pictures && !attaching;
    if picture
        && (replaces.is_some()
            || photo_mime(string(meta, "name")?, string(meta, "mime")?).is_none()
            || !is_photo(tx, &transfer.owner, folder).await?)
    {
        return Err(DENIED);
    }
    let expected = transfer_id(&tx.session, &transfer.owner, request, meta)?;
    // Transfers keyed to an owner from before the ownership cutover are not resumed.
    if transfer.id != expected {
        return Err(RETIRED);
    }
    // For a picture, the "photos" right is held below (`mobile_lock`), and nothing of "drive" is asked for.
    if let Device::Mobile(id) = tx.session.device
        && !picture
    {
        mobile_authority(tx, id).await?;
    }
    if let Device::Paired(device) | Device::Desktop { id: device, .. } = tx.session.device
        && !picture
    {
        let current: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM lumen_drive_migration_upload($1,$2) WHERE data_owner=$3::text::lumen_data_owner AND metadata=$4)")
            .bind(transfer.id).bind(device).bind(transfer.owner.sql()).bind(Json(meta)).fetch_one(tx.connection()).await?;
        if !current {
            return Err(DENIED);
        }
    }
    let photo = matches!(tx.session.device, Device::Mobile(_))
        && is_photo(tx, &transfer.owner, folder).await?;
    if picture {
        mobile_lock(tx, true).await?;
    } else {
        lock_area(tx, photo).await?;
    }
    // Share mutations use this same owner lock; retain it through chunk fsync/publication.
    tx.transfer_turn(&transfer.owner.key()).await?;
    crate::file_upload::lock_project_owner(tx, &transfer.owner).await?;
    if let Some(import) = optional_uuid(meta, "import_id")? {
        if tx.session.device != Device::Browser || folder.is_none() || replaces.is_some() {
            return Err(DENIED);
        }
        let allowed:bool=sqlx::query_scalar("SELECT EXISTS(SELECT FROM photo_imports WHERE id=$1 AND uploader=lumen_uid() AND NOT abandoned AND folder_id=$2 AND data_owner=$3::text::lumen_data_owner AND lumen_data_role(data_owner) IN ('manager','editor') AND lumen_drive_folder_write(data_owner,folder_id))")
            .bind(import).bind(folder).bind(transfer.owner.sql()).fetch_one(tx.connection()).await?;
        if !allowed || !is_photo(tx, &transfer.owner, folder).await? {
            return Err(DENIED);
        }
        return Ok(None);
    }
    let saved: Option<Json<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1 FOR SHARE")
            .bind(transfer.id)
            .fetch_optional(tx.connection())
            .await?;
    let Some(Json(saved)) = saved else {
        if transfer.completed {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Die hochgeladene Datei ist nicht mehr verfügbar.",
            ));
        }
        if let Some(folder) = folder
            && !tx
                .upload_folder_exists(&transfer.owner, folder, replaces.is_some())
                .await?
        {
            return Err(ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden."));
        }
        let allowed: bool = if let Some(replaces) = replaces {
            let row = sqlx::query("SELECT folder_id,lumen_drive_file_write(data_owner,family) AS allowed FROM files WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND current AND NOT trashed AND purpose='user'")
                .bind(replaces).bind(transfer.owner.sql()).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Die zu ersetzende Datei ist nicht verfügbar."))?;
            if !row.try_get::<bool, _>("allowed")? {
                return Err(DENIED);
            }
            row.try_get::<Option<Uuid>, _>("folder_id")? == folder
        } else {
            false
        };
        if !allowed {
            let allowed: bool = sqlx::query_scalar(
                "SELECT lumen_drive_folder_write($1::text::lumen_data_owner,$2)",
            )
            .bind(transfer.owner.sql())
            .bind(folder)
            .fetch_one(tx.connection())
            .await?;
            if !allowed {
                return Err(DENIED);
            }
        }
        return Ok(None);
    };
    let name = filename(string(meta, "name")?)?;
    let mime = if is_photo(tx, &transfer.owner, folder).await? {
        photo_mime(string(meta, "name")?, string(meta, "mime")?).unwrap_or(string(meta, "mime")?)
    } else {
        string(meta, "mime")?
    };
    if saved["data_owner"] != json!({"user_id":transfer.owner.0,"project_id":transfer.owner.1})
        || saved["author_id"] != json!(transfer.user)
        || saved["purpose"] != "user"
        || saved["current"] != true
        || saved["trashed"] != false
        // A numbered one may stand under another name; the fingerprint below holds the one asked for.
        || (meta["numbered"] != true && saved["name"] != name)
        || saved["size"] != meta["size"]
        || saved["size"] != transfer.size
        || saved["sha256"] != meta["sha256"]
        || saved["mime"] != mime
    {
        return Err(CHANGED);
    }
    let fingerprint = fingerprint_fields(
        &transfer.owner.key(),
        &name,
        folder,
        replaces,
        meta["revision"].as_i64(),
        string(meta, "sha256")?,
    );
    if saved["upload_fingerprint"] != fingerprint {
        return Err(CHANGED);
    }
    let saved_folder = optional_uuid(&saved, "folder_id")?;
    if saved_folder != folder {
        return Err(CHANGED);
    }
    if let Some(replaces) = replaces {
        let parent: Option<Json<Value>> =
            sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1 FOR SHARE")
                .bind(replaces)
                .fetch_optional(tx.connection())
                .await?;
        let Json(parent) = parent.ok_or(CHANGED)?;
        if parent["data_owner"] != saved["data_owner"]
            || parent["purpose"] != "user"
            || parent["current"] != false
            || parent["trashed"] != false
            || parent["family"] != saved["family"]
            || parent["version"].as_i64().and_then(|v| v.checked_add(1))
                != saved["version"].as_i64()
            || parent["name"] != name
            || parent["folder_id"] != saved["folder_id"]
            || meta["revision"]
                .as_i64()
                .is_some_and(|v| parent["revision"] != v)
        {
            return Err(CHANGED);
        }
    } else if saved["family"] != saved["id"] || saved["version"] != 1 {
        return Err(CHANGED);
    }
    if let Some(folder) = saved_folder
        && !tx
            .upload_folder_exists(&transfer.owner, folder, true)
            .await?
    {
        return Err(ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden."));
    }
    if matches!(tx.session.device, Device::Mobile(_)) && !attaching {
        let photo = is_photo(tx, &transfer.owner, saved_folder).await?;
        mobile_lock(tx, photo).await?;
    }
    let allowed: bool = sqlx::query_scalar(
        "SELECT lumen_drive_file_write(data_owner,family) FROM files WHERE id=$1",
    )
    .bind(transfer.id)
    .fetch_one(tx.connection())
    .await?;
    if !allowed {
        return Err(DENIED);
    }
    Ok(Some(saved))
}
