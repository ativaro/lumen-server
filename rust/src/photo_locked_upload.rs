//! Ciphertext-only uploads share Drive's quota, immutable object store and committed GC journal.
use crate::{
    access::{Database, Error, Scope},
    api::{ApiError, invalid},
    file_upload::{self, Owner},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::Row;
use std::time::Duration;
use tokio::io::{AsyncSeekExt, AsyncWriteExt};
use tokio_stream::StreamExt;
use uuid::Uuid;

const TRANSFER: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Übertragung konnte nicht abgeschlossen werden. Bitte erneut versuchen.",
);
const DAMAGED: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Die verschlüsselte Fotodatei ist unvollständig.",
);
const FOLDER: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Gesperrter Ordner noch nicht eingerichtet.",
);

pub(crate) async fn upload(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let id = request
        .uri()
        .path()
        .strip_prefix("/api/photos/locked/assets/")
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)?;
    let mut tx = db
        .begin(&headers, &Method::PUT, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    if headers
        .get("content-type")
        .and_then(|h| h.to_str().ok())
        .and_then(|s| s.split(';').next())
        != Some("application/octet-stream")
    {
        return Err(ApiError(
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "Eine verschlüsselte Fotodatei wird benötigt.",
        ));
    }
    let vault = sqlx::query("SELECT id,deposit IS NOT NULL AS deposit FROM photo_locks")
        .fetch_optional(tx.connection())
        .await?
        .ok_or(FOLDER)?;
    let lock: Uuid = vault.try_get("id")?;
    let deposit: bool = vault.try_get("deposit")?;
    tx.commit().await?;
    tokio::time::timeout(
        Duration::from_secs(180),
        receive(&db, request, headers, id, lock, deposit),
    )
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::REQUEST_TIMEOUT,
            "Übertragung hat zu lange gedauert. Bitte erneut versuchen.",
        )
    })?
    .map(Json)
}

async fn receive(
    db: &Database,
    request: Request,
    headers: HeaderMap,
    id: Uuid,
    lock: Uuid,
    deposit: bool,
) -> Result<Value, ApiError> {
    let arriving = db.arriving_upload().await?;
    let mut file = tokio::fs::File::from_std(tempfile::tempfile().map_err(|_| TRANSFER)?);
    let room = arriving
        .room(&file, file_upload::announced(&headers))
        .await?;
    let mut body = request.into_body().into_data_stream();
    let mut prefix = Vec::with_capacity(24);
    let mut expected = None;
    let mut header_size = 0_u64;
    let mut size = 0_u64;
    let mut hash = Sha256::new();
    while let Some(chunk) = body.next().await {
        let chunk = chunk.map_err(|_| DAMAGED)?;
        size = size.checked_add(chunk.len() as u64).ok_or(DAMAGED)?;
        let needed = (24 - prefix.len()).min(chunk.len());
        prefix.extend_from_slice(&chunk[..needed]);
        if expected.is_none() && prefix.len() == 24 {
            let magic = &prefix[..8];
            let meta = u32::from_be_bytes(prefix[8..12].try_into().expect("fixed prefix")) as u64;
            let preview =
                u32::from_be_bytes(prefix[12..16].try_into().expect("fixed prefix")) as u64;
            let plain = u64::from_be_bytes(prefix[16..24].try_into().expect("fixed prefix"));
            if !matches!(magic, b"LMPHOT01" | b"LMPHOT02")
                || !(if magic == b"LMPHOT02" { 400 } else { 16 }..=16384).contains(&meta)
                || !(16..=262144).contains(&preview)
                || !(1..=(1_u64 << 53) - 1).contains(&plain)
                || plain.div_ceil(1024 * 1024) > 0xffff_fffe
            {
                return Err(DAMAGED);
            }
            if magic == b"LMPHOT02" && !deposit {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Einwurfschlüssel fehlt.",
                ));
            }
            header_size = 24 + meta + preview;
            let total = header_size + plain + plain.div_ceil(1024 * 1024) * 16;
            expected = Some(total);
            let mut tx = db
                .begin(&headers, &Method::PUT, Scope::Area("photos"))
                .await?;
            let owner = Owner(tx.session.id, None);
            let exists: bool =
                sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_locked_assets WHERE id=$1)")
                    .bind(id)
                    .fetch_one(tx.connection())
                    .await?;
            tx.upload_quota(
                &owner,
                if exists { 0 } else { total },
                file_upload::quota()?,
            )
            .await?;
            tx.commit().await?;
        }
        if expected.is_some_and(|v| size > v) {
            return Err(DAMAGED);
        }
        file_upload::stage(&mut file, &chunk, &room).await?;
        hash.update(&chunk);
    }
    if expected != Some(size) {
        return Err(DAMAGED);
    }
    file.flush().await.map_err(|_| TRANSFER)?;
    file.rewind().await.map_err(|_| TRANSFER)?;
    let _slot = db.upload_slot().await?;
    let checksum = hash
        .finalize()
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect::<String>();
    let mut tx = db
        .begin(&headers, &Method::PUT, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let actor = tx.session.id;
    let owner = Owner(actor, None);
    tx.upload_quota(&owner, 0, file_upload::quota()?).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("photo-asset:{id}"))
        .execute(tx.connection())
        .await?;
    if let Some(old) = sqlx::query_scalar::<_, String>(
        "SELECT f.sha256 FROM photo_locked_assets a JOIN files f ON f.id=a.id WHERE a.id=$1",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    {
        if old != checksum {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Foto-Kennung ist bereits belegt.",
            ));
        }
        tx.commit().await?;
        return Ok(json!({"id":id}));
    }
    let folder: Option<Uuid> = sqlx::query_scalar("SELECT id FROM photo_locks WHERE id=$1")
        .bind(lock)
        .fetch_optional(tx.connection())
        .await?;
    if folder.is_none() {
        return Err(FOLDER);
    }
    tx.upload_quota(&owner, size, file_upload::quota()?).await?;
    let target = tx.upload_target(true).await?;
    db.register_upload(&target, id).await?;
    tx.upload_publication_lock(&target, id).await?;
    db.write_upload(&target, id, file.into_std().await).await?;
    sqlx::query("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,storage_key,purpose) VALUES($1,$2::text::lumen_data_owner,$3,$4,'application/octet-stream',$5,$6,$1,$7,$8,'photo_locked')")
        .bind(id).bind(owner.sql()).bind(actor).bind(format!("{id}.lumen-photo")).bind(size as i64).bind(checksum).bind(&target).bind(id.to_string()).execute(tx.connection()).await?;
    sqlx::query(
        "INSERT INTO photo_locked_assets(id,lock_id,user_id,header_size) VALUES($1,$2,$3,$4)",
    )
    .bind(id)
    .bind(lock)
    .bind(actor)
    .bind(header_size as i32)
    .execute(tx.connection())
    .await?;
    tx.complete_upload(&target, id).await?;
    tx.commit().await?;
    Ok(json!({"id":id}))
}
