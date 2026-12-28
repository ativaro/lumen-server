//! Resumable transfer endpoints retain the same principal and advisory lock as Python.
use crate::file_upload::Owner;
use crate::{
    access::{Database, Device, RequestTransaction, Scope, Session},
    api::ApiError,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use rustix::fs::{AtFlags, Mode, OFlags, fsync, mkdirat, open, openat, unlinkat};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    io::{Seek, SeekFrom, Write},
    os::fd::OwnedFd,
    time::Duration,
};
use uuid::Uuid;
pub(super) mod authority;
const CHUNK: usize = 4 * 1024 * 1024;
const STAGE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Zwischenspeicher ist nicht verfügbar. Bitte erneut versuchen.",
);
const FULL: ApiError = ApiError(
    StatusCode::INSUFFICIENT_STORAGE,
    "Auf dem Server ist zu wenig Speicherplatz frei. Schaffe dort Platz oder bitte die Serververwaltung darum, dann lässt sich die Übertragung fortsetzen.",
);
const OFFSET: ApiError = ApiError(StatusCode::CONFLICT, "Übertragungsstand neu abfragen.");

pub(crate) struct Transfer {
    pub id: Uuid,
    pub user: Uuid,
    pub owner: Owner,
    pub metadata: Value,
    pub size: i64,
    pub received: i64,
    pub completed: bool,
}
impl Transfer {
    pub(crate) fn result(&self) -> Value {
        json!({"id":self.id,"offset":self.received,"size":self.size,"completed":self.completed,"chunk_size":CHUNK})
    }
}
pub(crate) fn principal(session: &Session) -> Uuid {
    match session.device {
        Device::Paired(id) | Device::Desktop { id, .. } => id,
        _ => session.id,
    }
}

async fn actor(
    database: &Database,
    headers: &HeaderMap,
    method: Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    if uri.path().starts_with("/bridge/") {
        return Ok(database.begin_device(headers, "drive").await?);
    }
    let mut tx = database.begin(headers, &method, Scope::Profile).await?;
    if let Device::Desktop { ref app, .. } = tx.session.device {
        if app != "code" && app != "chat" {
            return Err(crate::access::Error::Scope.into());
        }
        authority::lock_area(&mut tx, false).await?;
    } else if matches!(tx.session.device, Device::Mobile(_))
        && !tx.session.capabilities.iter().any(|v| v == "drive")
        && !authority::attaching(&tx.session)
    {
        return Err(crate::access::Error::Scope.into());
    }
    Ok(tx)
}

fn metadata(value: Value, request: Uuid) -> Result<Value, ApiError> {
    let invalid = || {
        ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Ungültige Übertragungsdaten.",
        )
    };
    let mut value = value.as_object().ok_or_else(invalid)?.clone();
    if value.keys().any(|k| {
        ![
            "name", "size", "sha256", "mime", "folder", "replaces", "revision", "numbered",
        ]
        .contains(&k.as_str())
    }) {
        return Err(invalid());
    }
    let name = value
        .get("name")
        .and_then(Value::as_str)
        .ok_or_else(invalid)?;
    if name.is_empty()
        || name.chars().any(|c| c < ' ' || c == '/' || c == '\\')
        || matches!(name.trim(), "" | "." | "..")
    {
        return Err(invalid());
    }
    if value.get("numbered") == Some(&Value::Bool(true)) {
        let name = crate::file_upload::filename(name)?;
        value.insert("name".into(), json!(name));
    } else if name.chars().count() > 200 {
        return Err(invalid());
    }
    let size = value
        .get("size")
        .and_then(Value::as_i64)
        .filter(|v| *v >= 0)
        .ok_or_else(invalid)?;
    let sha = value
        .get("sha256")
        .and_then(Value::as_str)
        .ok_or_else(invalid)?;
    if sha.len() != 64
        || !sha
            .bytes()
            .all(|v| v.is_ascii_digit() || (b'a'..=b'f').contains(&v))
    {
        return Err(invalid());
    }
    let mime = value
        .entry("mime")
        .or_insert(json!("application/octet-stream"))
        .as_str()
        .ok_or_else(invalid)?;
    let parts = mime.split('/').collect::<Vec<_>>();
    if mime.chars().count() > 200
        || parts.len() != 2
        || parts
            .iter()
            .any(|s| s.is_empty() || !s.chars().all(|c| c.is_alphanumeric() || "_.+-".contains(c)))
    {
        return Err(invalid());
    }
    for field in ["folder", "replaces"] {
        let entry = value.entry(field).or_insert(Value::Null);
        if !entry.is_null() {
            *entry =
                json!(Uuid::parse_str(entry.as_str().ok_or_else(invalid)?).map_err(|_| invalid())?);
        }
    }
    let revision = value.entry("revision").or_insert(Value::Null);
    if !revision.is_null() && revision.as_i64().is_none_or(|v| v < 1) {
        return Err(invalid());
    }
    if !value["replaces"].is_null() && value["revision"].is_null() {
        return Err(invalid());
    }
    // A taken name gets a number (`file_upload::free_name`). Only a yes is kept: a transfer begun without the field
    // reads as it was stored.
    if let Some(numbered) = value.remove("numbered")
        && numbered.as_bool().ok_or_else(invalid)?
    {
        value.insert("numbered".into(), numbered);
    }
    value.insert("size".into(), json!(size));
    value.insert("request_id".into(), json!(request));
    Ok(Value::Object(value))
}

pub(crate) async fn begin(
    State(database): State<Database>,
    Path(intent): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let uri = request.uri().clone();
    actor(&database, &headers, Method::POST, &uri)
        .await?
        .commit()
        .await?;
    let slot = database.upload_slot().await?;
    let bytes = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| STAGE)?
    .map_err(|_| crate::api::invalid())?;
    let meta = metadata(
        serde_json::from_slice(&bytes).map_err(|_| crate::api::invalid())?,
        intent,
    )?;
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        database.reconcile_transfers().await?;
        let mut tx=actor(&database,&headers,Method::POST,&uri).await?;
        if let Some(id)=tx.previous_transfer(intent,true).await? {
            let row=tx.transfer(id).await?;
            if row.metadata!=meta { return Err(ApiError(StatusCode::CONFLICT,"Anfragekennung bereits anders verwendet.")); }
            authority::check(&mut tx,&row).await?;
            tx.commit().await?; return Ok(Json(row.result()));
        }
        let original_folder=authority::optional_uuid(&meta,"folder")?;
        let mut folder=original_folder;
        let replaces=authority::optional_uuid(&meta,"replaces")?;
        let owner=crate::file_upload::destination(&mut tx,&mut folder,replaces).await?;
        let id=Uuid::new_v5(&principal(&tx.session),format!("{}:{intent}",owner.key()).as_bytes());
        if let Some(folder)=folder && !tx.upload_folder_exists(&owner,folder,false).await? { return Err(ApiError(StatusCode::NOT_FOUND,"Ordner nicht gefunden.")); }
        if let Some(replaces)=replaces {
            use sqlx::Row;
            let previous=sqlx::query("SELECT revision,folder_id FROM files WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND current AND NOT trashed AND purpose='user' FOR SHARE")
                .bind(replaces).bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(OFFSET)?;
            if previous.try_get::<Option<Uuid>,_>("folder_id")?!=original_folder || meta["revision"]!=i64::from(previous.try_get::<i32,_>("revision")?) { return Err(OFFSET); }
        }
        let row=Transfer{id,user:tx.session.id,owner,size:meta["size"].as_i64().ok_or(OFFSET)?,received:0,completed:false,metadata:meta};
        let locked:bool=sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,1))").bind(id.to_string()).fetch_one(tx.connection()).await?;
        if !locked { return Err(OFFSET); }
        tx.insert_transfer(&row).await?;
        authority::check(&mut tx,&row).await?;
        tx.transfer_quota(&row,crate::file_upload::quota()?).await?;
        let directory=tokio::task::spawn_blocking(directory).await.map_err(|_|STAGE)??;
        check_staging(&mut tx,&directory,0).await?;
        tx.commit().await?;
        Ok(Json(row.result()))
    }).await
}

pub(crate) fn stage_keys() -> Result<Vec<Uuid>, ApiError> {
    let directory = directory()?;
    let entries = rustix::fs::Dir::read_from(&directory).map_err(|_| STAGE)?;
    let mut keys = Vec::new();
    for entry in entries {
        let entry = entry.map_err(|_| STAGE)?;
        if let Ok(name) = entry.file_name().to_str()
            && let Ok(id) = Uuid::parse_str(name)
        {
            keys.push(id);
        }
    }
    Ok(keys)
}

pub(crate) async fn status(
    State(database): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = actor(&database, &headers, Method::GET, &uri).await?;
    let row = tx.transfer(id).await?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
        .execute(tx.connection())
        .await?;
    tokio::time::timeout(Duration::from_secs(240), authority::check(&mut tx, &row))
        .await
        .map_err(|_| STAGE)??;
    tx.commit().await?;
    Ok(Json(row.result()))
}

pub(crate) async fn append(
    State(database): State<Database>,
    Path(id): Path<Uuid>,
    Query(query): Query<HashMap<String, String>>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let uri = request.uri().clone();
    actor(&database, &headers, Method::PUT, &uri)
        .await?
        .commit()
        .await?;
    let offset = query
        .get("offset")
        .and_then(|v| v.parse::<i64>().ok())
        .filter(|v| *v >= 0)
        .ok_or_else(crate::api::invalid)?;
    let slot = database.upload_slot().await?;
    let data = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), CHUNK),
    )
    .await
    .map_err(|_| STAGE)?
    .map_err(|_| {
        ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Übertragungsabschnitt zu groß.",
        )
    })?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = actor(&database, &headers, Method::PUT, &uri).await?;
        let mut row = tx.transfer(id).await?;
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
            .execute(tx.connection())
            .await?;
        tokio::time::timeout(Duration::from_secs(240), authority::check(&mut tx, &row))
            .await
            .map_err(|_| STAGE)??;
        let next = offset.checked_add(data.len() as i64).ok_or(OFFSET)?;
        if row.completed || row.received != offset || data.is_empty() || next > row.size {
            return Err(OFFSET);
        }
        let directory = tokio::task::spawn_blocking(directory)
            .await
            .map_err(|_| STAGE)??;
        check_staging(&mut tx, &directory, 0).await?;
        // A slow fsync must retain the transfer fence; process shutdown still has its 10s bound.
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
            .execute(tx.connection())
            .await?;
        tokio::task::spawn_blocking(move || write_chunk(directory, id, offset as u64, &data))
            .await
            .map_err(|_| STAGE)??;
        tx.received_transfer(id, next).await?;
        tx.commit().await?;
        row.received = next;
        Ok(Json(row.result()))
    })
    .await
}

pub(crate) async fn finish(
    State(database): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    actor(&database, &headers, Method::POST, &uri)
        .await?
        .commit()
        .await?;
    let slot = database.upload_slot().await?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        tokio::time::timeout(Duration::from_secs(240), async {
            let mut tx = actor(&database, &headers, Method::POST, &uri).await?;
            sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
                .execute(tx.connection())
                .await?;
            let row = tx.transfer(id).await?;
            let saved = authority::check(&mut tx, &row).await?;
            if row.received != row.size {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Übertragung noch unvollständig.",
                ));
            }
            let result = if let Some(saved) = saved {
                tx.complete_transfer(id).await?;
                tx.commit().await?;
                crate::file_upload::public(saved)
            } else {
                let source = tokio::task::spawn_blocking(move || open_source(id, row.size))
                    .await
                    .map_err(|_| STAGE)??;
                crate::file_upload::publish_staged(&database, tx, &row, source).await?
            };
            tokio::task::spawn_blocking(move || discard(id))
                .await
                .map_err(|_| STAGE)??;
            Ok(Json(result))
        })
        .await
        .map_err(|_| STAGE)?
    })
    .await
}

fn open_source(id: Uuid, size: i64) -> Result<std::fs::File, ApiError> {
    let directory = directory()?;
    let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK;
    let fd = openat(
        &directory,
        id.to_string(),
        if size == 0 {
            flags | OFlags::CREATE
        } else {
            flags
        },
        Mode::from_raw_mode(0o600),
    )
    .map_err(|_| STAGE)?;
    let stat = rustix::fs::fstat(&fd).map_err(|_| STAGE)?;
    if rustix::fs::FileType::from_raw_mode(stat.st_mode) != rustix::fs::FileType::RegularFile
        || stat.st_nlink != 1
        || stat.st_size != size
    {
        return Err(STAGE);
    }
    Ok(fd.into())
}

pub(crate) async fn check_staging(
    tx: &mut RequestTransaction,
    directory: &OwnedFd,
    additional: u64,
) -> Result<(), ApiError> {
    let dev = rustix::fs::fstat(directory).map_err(|_| STAGE)?.st_dev;
    let (reserved, remaining) = tx.staging_reservations(dev).await?;
    let stats = rustix::fs::fstatvfs(directory).map_err(|_| STAGE)?;
    let env = |key, default| -> Result<u64, ApiError> {
        match std::env::var(key) {
            Ok(v) => v.parse().map_err(|_| STAGE),
            Err(std::env::VarError::NotPresent) => Ok(default),
            Err(_) => Err(STAGE),
        }
    };
    let budget = env("LUMEN_DRIVE_STAGE_BUDGET_BYTES", 10 * 1024 * 1024 * 1024)?;
    let reserve = env("LUMEN_DRIVE_STAGE_RESERVE_BYTES", 10 * 1024 * 1024 * 1024)?;
    let percent = env("LUMEN_DRIVE_STAGE_RESERVE_PERCENT", 10)?;
    if percent > 90 || reserved < 0 || remaining < 0 {
        return Err(STAGE);
    }
    let total = stats.f_blocks.saturating_mul(stats.f_frsize);
    let free = stats.f_bavail.saturating_mul(stats.f_frsize);
    let needed = (remaining as u64)
        .saturating_add(additional)
        .saturating_add(crate::file_storage::free_floor(total, reserve, percent));
    if free < needed {
        return Err(FULL);
    }
    if (reserved as u64).saturating_add(additional) > budget {
        return Err(ApiError(
            StatusCode::INSUFFICIENT_STORAGE,
            "Es sind zu viele oder zu große Übertragungen zugleich offen. Warte, bis eine fertig ist, brich eine ab oder bitte die Serververwaltung um Hilfe.",
        ));
    }
    Ok(())
}

pub(crate) fn write_chunk(
    directory: OwnedFd,
    id: Uuid,
    offset: u64,
    data: &[u8],
) -> Result<(), ApiError> {
    let io = |error: std::io::Error| {
        if matches!(error.raw_os_error(), Some(28 | 122)) {
            FULL
        } else {
            STAGE
        }
    };
    let fd = openat(
        &directory,
        id.to_string(),
        OFlags::RDWR | OFlags::CREATE | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK,
        Mode::from_raw_mode(0o600),
    )
    .map_err(|e| io(e.into()))?;
    let stat = rustix::fs::fstat(&fd).map_err(|_| STAGE)?;
    if rustix::fs::FileType::from_raw_mode(stat.st_mode) != rustix::fs::FileType::RegularFile
        || stat.st_nlink != 1
    {
        return Err(STAGE);
    }
    if stat.st_size < 0 || (stat.st_size as u64) < offset {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Zwischenspeicher unvollständig. Übertragung neu starten.",
        ));
    }
    let mut file = std::fs::File::from(fd);
    file.seek(SeekFrom::Start(offset)).map_err(io)?;
    file.write_all(data).map_err(io)?;
    file.set_len(offset + data.len() as u64).map_err(io)?;
    file.sync_all().map_err(io)?;
    fsync(&directory).map_err(|e| io(e.into()))?;
    Ok(())
}

pub(crate) async fn cancel(
    State(database): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = if uri.path().starts_with("/bridge/") {
        database.begin_device(&headers, "drive").await?
    } else {
        actor(&database, &headers, Method::DELETE, &uri).await?
    };
    // A disconnected HTTP request must not release its transfer lock halfway through unlink/fsync.
    crate::telemetry::owned_request(async move {
        let completed = tx.cancel_transfer(id).await?;
        tx.commit().await?;
        Ok(Json(json!({"cancelled":true,"completed":completed})))
    })
    .await
}

pub(crate) fn discard(id: Uuid) -> Result<(), ApiError> {
    let directory = directory()?;
    if let Err(error) = unlinkat(&directory, id.to_string(), AtFlags::empty())
        && error != rustix::io::Errno::NOENT
    {
        return Err(STAGE);
    }
    fsync(&directory).map_err(|_| STAGE)?;
    Ok(())
}
fn directory() -> Result<OwnedFd, ApiError> {
    let data = std::path::PathBuf::from(
        std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()),
    );
    let flags = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    let parent = match open(&data, flags, Mode::empty()) {
        Ok(fd) => fd,
        Err(rustix::io::Errno::NOENT) => {
            use std::os::unix::fs::DirBuilderExt;
            std::fs::DirBuilder::new()
                .recursive(true)
                .mode(0o700)
                .create(&data)
                .map_err(|_| STAGE)?;
            open(&data, flags, Mode::empty()).map_err(|_| STAGE)?
        }
        Err(_) => return Err(STAGE),
    };
    if let Err(error) = mkdirat(&parent, "drive-uploads", Mode::from_raw_mode(0o700))
        && error != rustix::io::Errno::EXIST
    {
        return Err(STAGE);
    }
    fsync(&parent).map_err(|_| STAGE)?;
    let directory = openat(&parent, "drive-uploads", flags, Mode::empty()).map_err(|_| STAGE)?;
    Ok(directory)
}
