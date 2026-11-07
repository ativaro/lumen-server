//! The original transfer, current grant and historical approval must agree before I/O.
use super::{Transfer, principal};
use crate::{
    access::{Device, RequestTransaction},
    api::ApiError,
    drive::public_row,
    file_storage::Object,
    file_upload::{filename, fingerprint_fields, is_photo, mobile_lock, photo_mime, python_digest},
};
use axum::http::{HeaderMap, StatusCode};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Row, types::Json};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Das ursprüngliche Upload-Receipt wurde verändert.",
);
const APPROVAL: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese ältere Übertragung zuerst prüfen und ausdrücklich bestätigen.",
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
pub(crate) fn digest(value: &Value) -> String {
    python_digest(&value.to_string())
}

pub(super) async fn mobile_authority(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: Option<i32>,
    receipt: Option<(Uuid, Value)>,
) -> Result<i32, ApiError> {
    let csrf = tx.session.csrf.clone();
    let (receipt_id, result) = receipt
        .map(|(id, v)| (Some(id), Some(Json(v))))
        .unwrap_or_default();
    sqlx::query_scalar("SELECT lumen_lock_mobile_upload($1,$2,$3,$4,$5)")
        .bind(id)
        .bind(csrf)
        .bind(revision)
        .bind(receipt_id)
        .bind(result)
        .fetch_one(tx.connection())
        .await
        .map_err(|_| DENIED)
}

pub(super) async fn lock_area(tx: &mut RequestTransaction, photo: bool) -> Result<(), ApiError> {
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

pub(crate) async fn check(
    tx: &mut RequestTransaction,
    transfer: &Transfer,
    headers: &HeaderMap,
) -> Result<Option<Value>, ApiError> {
    check_inner(tx, transfer, headers, Mode::Current).await
}
pub(super) async fn review_mobile(
    tx: &mut RequestTransaction,
    transfer: &Transfer,
) -> Result<Option<Value>, ApiError> {
    if !matches!(tx.session.device, Device::Mobile(_)) {
        return Err(DENIED);
    }
    check_inner(tx, transfer, &HeaderMap::new(), Mode::MobileReview).await
}
enum Mode {
    Current,
    MobileReview,
    MobileApproval,
}
pub(super) async fn approved_mobile(
    tx: &mut RequestTransaction,
    row: &Transfer,
    headers: &HeaderMap,
) -> Result<(), ApiError> {
    if !matches!(tx.session.device, Device::Mobile(_)) {
        return Err(DENIED);
    }
    check_inner(tx, row, headers, Mode::MobileApproval).await?;
    Ok(())
}
async fn check_inner(
    tx: &mut RequestTransaction,
    transfer: &Transfer,
    headers: &HeaderMap,
    mode: Mode,
) -> Result<Option<Value>, ApiError> {
    let review = matches!(mode, Mode::MobileReview);
    let meta = &transfer.metadata;
    let folder = optional_uuid(meta, "folder")?;
    let replaces = optional_uuid(meta, "replaces")?;
    let request = Uuid::parse_str(string(meta, "request_id")?).map_err(|_| CHANGED)?;
    let expected = Uuid::new_v5(
        &principal(&tx.session),
        format!("{}:{request}", transfer.owner.key()).as_bytes(),
    );
    let legacy = meta.get("workspace").is_some()
        || meta.get("workspace_id").is_some()
        || transfer.id != expected
        || matches!(mode, Mode::MobileApproval);
    let mobile_revision = if let Device::Mobile(id) = tx.session.device {
        Some(mobile_authority(tx, id, None, None).await?)
    } else {
        None
    };
    if let Device::Paired(device) | Device::Desktop { id: device, .. } = tx.session.device {
        let current: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM lumen_drive_migration_upload($1,$2) WHERE data_owner=$3::text::lumen_data_owner AND metadata=$4)")
            .bind(transfer.id).bind(device).bind(transfer.owner.sql()).bind(Json(meta)).fetch_one(tx.connection()).await?;
        if !current {
            return Err(DENIED);
        }
    }
    let photo = matches!(tx.session.device, Device::Mobile(_))
        && is_photo(tx, &transfer.owner, folder).await?;
    lock_area(tx, photo).await?;
    // Share mutations use this same owner lock; retain it through chunk fsync/publication.
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(transfer.owner.key())
        .execute(tx.connection())
        .await?;
    crate::file_upload::lock_project_owner(tx, &transfer.owner).await?;
    let mut approval_snapshot = None;
    if legacy && !review {
        let proof = resume_proof(tx, transfer).await?;
        let user = tx.session.id;
        match tx.session.device {
            Device::Mobile(id) => {
                let approval = headers
                    .get("x-lumen-upload-approval")
                    .and_then(|v| v.to_str().ok())
                    .ok_or(APPROVAL)?;
                if approval.len() != 64
                    || !approval
                        .bytes()
                        .all(|v| v.is_ascii_digit() || (b'a'..=b'f').contains(&v))
                {
                    return Err(APPROVAL);
                }
                let proof =
                    mobile_proof(&proof, id, mobile_revision.ok_or(DENIED)?, &tx.session.csrf);
                let receipt = sqlx::query("SELECT id,result FROM drive_binding_receipts WHERE user_id=$1 AND device_id=$2 AND fingerprint=$3 AND result->'mobile_resume'->>'id'=$4 AND result->'mobile_resume'->>'proof'=$5")
                    .bind(user).bind(id).bind(approval).bind(transfer.id.to_string()).bind(proof).fetch_optional(tx.connection()).await?.ok_or(APPROVAL)?;
                let Json(result): Json<Value> = receipt.try_get("result")?;
                approval_snapshot = result["mobile_resume"]["completed_file"]
                    .as_str()
                    .map(str::to_owned);
                mobile_authority(
                    tx,
                    id,
                    mobile_revision,
                    Some((receipt.try_get("id")?, result)),
                )
                .await?;
                let role: Option<String> =
                    sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner)")
                        .bind(transfer.owner.sql())
                        .fetch_one(tx.connection())
                        .await?;
                if role
                    .as_deref()
                    .is_some_and(|v| matches!(v, "manager" | "editor"))
                {
                    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
                        .bind(transfer.owner.sql())
                        .execute(tx.connection())
                        .await
                        .map_err(|_| DENIED)?;
                }
            }
            Device::Paired(id) | Device::Desktop { id, .. } => {
                sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
                    .bind(transfer.owner.sql())
                    .execute(tx.connection())
                    .await
                    .map_err(|_| DENIED)?;
                let approved: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM drive_binding_receipts WHERE user_id=$1 AND device_id=$2 AND result->'resume_upload'->>'id'=$3 AND result->'resume_upload'->>'proof'=$4)")
                    .bind(user).bind(id).bind(transfer.id.to_string()).bind(proof).fetch_one(tx.connection()).await?;
                if !approved {
                    return Err(APPROVAL);
                }
            }
            Device::Browser | Device::Worker => return Err(DENIED),
        }
    }
    let saved: Option<Json<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1 FOR SHARE")
            .bind(transfer.id)
            .fetch_optional(tx.connection())
            .await?;
    let Some(Json(saved)) = saved else {
        if approval_snapshot.is_some() {
            return Err(CHANGED);
        }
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
        || saved["name"] != name
        || saved["size"] != meta["size"]
        || saved["size"] != transfer.size
        || saved["sha256"] != meta["sha256"]
        || saved["mime"] != mime
    {
        return Err(CHANGED);
    }
    let mut fingerprints = vec![fingerprint_fields(
        &transfer.owner.key(),
        &name,
        folder,
        replaces,
        meta["revision"].as_i64(),
        string(meta, "sha256")?,
    )];
    for field in ["workspace", "workspace_id"] {
        if let Some(old) = meta[field].as_str() {
            fingerprints.push(fingerprint_fields(
                old,
                &name,
                folder,
                replaces,
                meta["revision"].as_i64(),
                string(meta, "sha256")?,
            ));
        }
    }
    if (legacy || review) && mobile_revision.is_some() {
        if saved["folder_id"] != json!(folder) {
            return Err(CHANGED);
        }
        let fingerprint = string(&saved, "upload_fingerprint")?;
        if fingerprint.len() != 64
            || !fingerprint
                .bytes()
                .all(|v| v.is_ascii_digit() || (b'a'..=b'f').contains(&v))
        {
            return Err(CHANGED);
        }
        let mut object = Object::open(tx.file_storage(transfer.id).await?, false).await?;
        if object.size != transfer.size as u64 {
            return Err(CHANGED);
        }
        let mut hash = Sha256::new();
        let mut offset = 0;
        while offset < object.size {
            let chunk = object
                .read(offset, (object.size - offset).min(128 * 1024) as usize)
                .await?;
            if chunk.is_empty() {
                return Err(CHANGED);
            }
            offset += chunk.len() as u64;
            hash.update(&chunk);
        }
        let hash = hash
            .finalize()
            .iter()
            .map(|v| format!("{v:02x}"))
            .collect::<String>();
        if hash != string(meta, "sha256")? {
            return Err(CHANGED);
        }
        if approval_snapshot
            .as_ref()
            .is_some_and(|expected| snapshot(transfer, &saved) != *expected)
        {
            return Err(CHANGED);
        }
        if (review || approval_snapshot.is_some())
            && meta["workspace"].is_null()
            && meta["workspace_id"].is_null()
        {
            fingerprints.push(fingerprint.into());
        }
    }
    if !fingerprints
        .iter()
        .any(|v| saved["upload_fingerprint"] == *v)
    {
        return Err(CHANGED);
    }
    let saved_folder = optional_uuid(&saved, "folder_id")?;
    let moved = saved_folder != folder;
    if moved {
        let mut public = public_row(Json(saved.clone()));
        for field in ["data_owner", "owner_user_id", "owner_project_id"] {
            public.as_object_mut().ok_or(CHANGED)?.remove(field);
        }
        let user = tx.session.id;
        let approved: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM drive_binding_receipts WHERE user_id=$1 AND result->>'applied'='true' AND result->'files' @> $2)")
            .bind(user).bind(Json(json!([public]))).fetch_one(tx.connection()).await?;
        if !approved {
            return Err(CHANGED);
        }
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
                .is_some_and(|v| parent["revision"] != v + i64::from(moved))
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
    if matches!(tx.session.device, Device::Mobile(_)) {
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

pub(crate) async fn resume_proof(
    tx: &mut RequestTransaction,
    row: &Transfer,
) -> Result<String, ApiError> {
    let members:Json<Value>=sqlx::query_scalar("SELECT coalesce(jsonb_agg(to_jsonb(m) ORDER BY user_id),'[]'::jsonb) FROM lumen_data_members($1::text::lumen_data_owner) m")
        .bind(row.owner.sql()).fetch_one(tx.connection()).await?;
    Ok(digest(&json!([
        row.owner.key(),
        row.metadata,
        row.size,
        members.0
    ])))
}
pub(super) fn mobile_proof(proof: &str, id: Uuid, revision: i32, csrf: &str) -> String {
    let csrf_hash = Sha256::digest(csrf.as_bytes())
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect::<String>();
    digest(&json!([proof, id, revision, csrf_hash]))
}
pub(super) fn snapshot(row: &Transfer, saved: &Value) -> String {
    let mut value = public_row(Json(saved.clone()));
    value["data_owner"] = json!([row.owner.0, row.owner.1]);
    digest(&value)
}
