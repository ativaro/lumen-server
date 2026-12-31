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
use futures_util::StreamExt;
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
const TOO_LARGE: ApiError = ApiError(
    StatusCode::INSUFFICIENT_STORAGE,
    "Diese Datei ist größer, als dieser Server für eine Übertragung annimmt. Die Serververwaltung kann die Grenze LUMEN_DRIVE_STAGE_BUDGET_BYTES anheben.",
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
        let mut value = json!({"id":self.id,"offset":self.received,"size":self.size,"completed":self.completed,"chunk_size":CHUNK});
        if self.metadata.get("import_id").is_some() {
            value["space_checked"] = json!(true);
        }
        value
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
    let pictures = authority::picturing(&tx.session);
    if let Device::Desktop { ref app, .. } = tx.session.device {
        // The Photos window has no area to hold here: its picture is held with the transfer (`authority::check`).
        if !pictures {
            if app != "code" && app != "chat" {
                return Err(crate::access::Error::Scope.into());
            }
            authority::lock_area(&mut tx, false).await?;
        }
    } else if matches!(tx.session.device, Device::Mobile(_))
        && !tx.session.capabilities.iter().any(|v| v == "drive")
        && !authority::attaching(&tx.session)
        && !pictures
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
            "name",
            "size",
            "sha256",
            "mime",
            "folder",
            "replaces",
            "revision",
            "numbered",
            "import_id",
            "import_path",
        ]
        .contains(&k.as_str())
    }) {
        return Err(invalid());
    }
    if let Some(id) = value.get("import_id")
        && (id.as_str().and_then(|v| Uuid::parse_str(v).ok()).is_none()
            || value.get("replaces").is_some_and(|v| !v.is_null()))
    {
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
    if let Some(path) = value.get("import_path") {
        let path = path.as_str().ok_or_else(invalid)?;
        if !value.contains_key("import_id")
            || path.contains('\\')
            || path.chars().any(char::is_control)
            || path.rsplit('/').next() != Some(name)
            || path.split('/').any(|s| matches!(s, "" | "." | ".."))
        {
            return Err(invalid());
        }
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

pub async fn begin(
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
    let bytes = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| STAGE)?
    .map_err(|_| crate::api::invalid())?;
    let slot = database.part_slot().await?;
    let mut body: Value = serde_json::from_slice(&bytes).map_err(|_| crate::api::invalid())?;
    // A wish about the answer, no part of the transfer: the same request reads the same with or without it.
    let unless_there = match body.as_object_mut().and_then(|v| v.remove("unless_there")) {
        None => false,
        Some(value) => value.as_bool().ok_or_else(crate::api::invalid)?,
    };
    let meta = metadata(body, intent)?;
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
        let id=authority::transfer_id(&tx.session,&owner,intent,&meta)?;
        if let Some(folder)=folder && !tx.upload_folder_exists(&owner,folder,false).await? { return Err(ApiError(StatusCode::NOT_FOUND,"Ordner nicht gefunden.")); }
        if let Some(replaces)=replaces {
            use sqlx::Row;
            let previous=sqlx::query("SELECT revision,folder_id FROM files WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND current AND NOT trashed AND purpose='user' FOR SHARE")
                .bind(replaces).bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(OFFSET)?;
            if previous.try_get::<Option<Uuid>,_>("folder_id")?!=original_folder || meta["revision"]!=i64::from(previous.try_get::<i32,_>("revision")?) { return Err(OFFSET); }
        }
        let row=Transfer{id,user:tx.session.id,owner,size:meta["size"].as_i64().ok_or(OFFSET)?,received:0,completed:false,metadata:meta};
        // Waiting does not help a file that is larger than a set limit on its own.
        if row.size as u64 > staging("LUMEN_DRIVE_STAGE_BUDGET_BYTES", u64::MAX)? { return Err(TOO_LARGE); }
        let locked:bool=sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,1))").bind(id.to_string()).fetch_one(tx.connection()).await?;
        if !locked { return Err(OFFSET); }
        tx.insert_transfer(&row).await?;
        authority::check(&mut tx,&row).await?;
        // Asked after the same checks as the transfer itself, and answered before room is claimed: leaving here takes
        // the row just written with it.
        if unless_there && row.metadata.get("import_id").is_none() && let Some(found) = in_library(&mut tx, &row).await? { return Ok(Json(json!({"existing":found}))); }
        tx.transfer_quota(&row,crate::file_upload::quota()?).await?;
        let directory=tokio::task::spawn_blocking(directory).await.map_err(|_|STAGE)??;
        // Looked at before the server-wide turn of the transfers, so a share that hangs is not waited for under it.
        let destination=destination_of(&mut tx,&row,folder).await?;
        let staged=check_staging(&mut tx,&directory,0).await?;
        if let Some(destination)=destination { check_copy(&directory,row.size,staged,destination)?; }
        tx.commit().await?;
        Ok(Json(row.result()))
    }).await
}

/// The same bytes, already in sight in the photo library this transfer goes to, in any folder of it: of a type
/// Photos lists, like the list itself.
async fn in_library(
    tx: &mut RequestTransaction,
    row: &Transfer,
) -> Result<Option<Value>, ApiError> {
    // Row security knows the person, not the rights of a device.
    if tx.session.device != Device::Browser
        && !tx.session.capabilities.iter().any(|v| v == "photos")
    {
        return Ok(None);
    }
    let folder = authority::optional_uuid(&row.metadata, "folder")?;
    if !crate::file_upload::is_photo(tx, &row.owner, folder).await? {
        return Ok(None);
    }
    // The plain owner columns: `data_owner=` would not reach the index under row security.
    let found: Option<(Uuid, String)> = sqlx::query_as("SELECT id,name FROM files WHERE owner_user_id=$1 AND sha256=$2 AND owner_project_id IS NOT DISTINCT FROM $3 AND size=$4 AND mime=ANY($5) AND current AND NOT trashed AND purpose='user' AND folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) LIMIT 1")
        .bind(row.owner.0)
        .bind(row.metadata["sha256"].as_str())
        .bind(row.owner.1)
        .bind(row.size)
        .bind(crate::photo_catalog::mimes())
        .fetch_optional(tx.connection())
        .await?;
    Ok(found.map(|(id, name)| json!({"id":id,"name":name})))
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

pub async fn status(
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

/// The bytes of one part, however slow the line is: only `silence` without any of them ends the wait.
async fn part(body: axum::body::Body, silence: Duration) -> Result<Vec<u8>, ApiError> {
    let mut stream = body.into_data_stream();
    let mut data = Vec::new();
    while let Some(bytes) = tokio::time::timeout(silence, stream.next())
        .await
        .map_err(|_| STAGE)?
    {
        let bytes = bytes.map_err(|_| STAGE)?;
        if data.len() + bytes.len() > CHUNK {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Übertragungsabschnitt zu groß.",
            ));
        }
        data.extend_from_slice(&bytes);
    }
    Ok(data)
}

pub async fn append(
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
    let arriving = database.arriving_upload().await?;
    let data = part(request.into_body(), Duration::from_secs(60)).await?;
    let slot = database.part_slot().await?;
    crate::telemetry::owned_request(async move {
        let _places = (arriving, slot);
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

pub async fn finish(
    State(database): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    actor(&database, &headers, Method::POST, &uri)
        .await?
        .commit()
        .await?;
    let slot = database.finish_slot().await?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = actor(&database, &headers, Method::POST, &uri).await?;
        // A large file is read and written several times while this transaction waits: no timer ends that, neither
        // the database's nor one of the whole request.
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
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
        if let Some(import)=authority::optional_uuid(&row.metadata,"import_id")? {
            if !row.completed {
                let source=tokio::task::spawn_blocking(move || open_source(id,row.size)).await.map_err(|_| STAGE)??;
                let stamp=crate::photo_import_copy::stamp(&source)?;
                let mut file=tokio::fs::File::from_std(source);
                let (size,sha)=crate::file_write::digest(&mut file).await?;
                if size!=row.size as u64 || row.metadata["sha256"]!=sha {return Err(ApiError(StatusCode::CONFLICT,"Die Prüfsumme stimmt nicht."));}
                // The first choice does not close a delivery: a forgotten or repeated part is taken at any time.
                sqlx::query("SELECT 1 FROM photo_imports WHERE id=$1 FOR UPDATE").bind(import).execute(tx.connection()).await?;
                sqlx::query("INSERT INTO photo_import_parts(id,import_id,name,size,sha256,stamp) VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING")
                    .bind(id).bind(import).bind(row.metadata["import_path"].as_str().or_else(||row.metadata["name"].as_str())).bind(row.size).bind(sha).bind(sqlx::types::Json(stamp)).execute(tx.connection()).await?;
            }
            tx.commit().await?;
            return Ok(Json(json!({"id":id,"import_id":import})));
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
}

pub(crate) fn open_source(id: Uuid, size: i64) -> Result<std::fs::File, ApiError> {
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

/// A setting of the staging folder; the deployment passes each along, empty while nobody set it.
fn staging(key: &str, default: u64) -> Result<u64, ApiError> {
    match std::env::var(key) {
        Ok(v) if !v.is_empty() => v.parse().map_err(|_| STAGE),
        Ok(_) | Err(std::env::VarError::NotPresent) => Ok(default),
        Err(_) => Err(STAGE),
    }
}

pub(crate) async fn check_staging(
    tx: &mut RequestTransaction,
    directory: &OwnedFd,
    additional: u64,
) -> Result<(u64, u64), ApiError> {
    let dev = rustix::fs::fstat(directory).map_err(|_| STAGE)?.st_dev;
    let (reserved, remaining) = tx.staging_reservations(dev).await?;
    let stats = rustix::fs::fstatvfs(directory).map_err(|_| STAGE)?;
    // Without a set limit only the free space counts.
    let budget = staging("LUMEN_DRIVE_STAGE_BUDGET_BYTES", u64::MAX)?;
    let reserve = staging("LUMEN_DRIVE_STAGE_RESERVE_BYTES", 10 * 1024 * 1024 * 1024)?;
    let percent = staging("LUMEN_DRIVE_STAGE_RESERVE_PERCENT", 10)?;
    if percent > 90 || reserved < 0 || remaining < 0 {
        return Err(STAGE);
    }
    let total = stats.f_blocks.saturating_mul(stats.f_frsize);
    let free = stats.f_bavail.saturating_mul(stats.f_frsize);
    let coming = (remaining as u64).saturating_add(additional);
    let floor = crate::file_storage::free_floor(total, reserve, percent);
    if free < coming.saturating_add(floor) {
        return Err(FULL);
    }
    if (reserved as u64).saturating_add(additional) > budget {
        return Err(ApiError(
            StatusCode::INSUFFICIENT_STORAGE,
            "Es sind zu viele oder zu große Übertragungen zugleich offen. Warte, bis eine fertig ist, brich eine ab oder bitte die Serververwaltung um Hilfe.",
        ));
    }
    Ok((coming, floor))
}

/// The disk a transfer's file goes to (`destination_disk`): Photos where it is a picture or a film in her Photos.
async fn destination_of(
    tx: &mut RequestTransaction,
    row: &Transfer,
    folder: Option<Uuid>,
) -> Result<Option<(u64, u64, u64)>, ApiError> {
    let text = |key| row.metadata[key].as_str().unwrap_or_default();
    let photos = row.metadata.get("import_id").is_some()
        || crate::file_upload::photo_mime(text("name"), text("mime")).is_some()
            && crate::file_upload::is_photo(tx, &row.owner, folder).await?;
    tx.destination_disk(photos).await
}

/// Finishing writes the file a second time, into its destination. A transfer that leaves no room for that would be
/// taken in whole, refused at the end and left lying: it is refused before its first byte.
// only its own copy. Counting the other open ones too refused everybody while one large file was finished; on a
// nearly full disk a larger one that was there first can still be refused at its end.
fn check_copy(
    directory: &OwnedFd,
    size: i64,
    (coming, floor): (u64, u64),
    (device, free, keep): (u64, u64, u64),
) -> Result<(), ApiError> {
    let copy = crate::object_format::stored(size as u64);
    let needed = if rustix::fs::fstat(directory).map_err(|_| STAGE)?.st_dev == device {
        copy.saturating_add(coming).saturating_add(keep.max(floor))
    } else {
        copy.saturating_add(keep)
    };
    if free < needed {
        return Err(FULL);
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

pub async fn cancel(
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

#[cfg(test)]
mod tests {
    use super::*;

    /// A sender of five bytes, one every 300 ms.
    fn slow() -> axum::body::Body {
        axum::body::Body::from_stream(futures_util::stream::unfold(0, |sent| async move {
            tokio::time::sleep(Duration::from_millis(300)).await;
            (sent < 5).then_some((Ok::<_, std::io::Error>(vec![b'x']), sent + 1))
        }))
    }

    #[tokio::test]
    async fn a_part_may_take_as_long_as_its_line_but_not_fall_silent() {
        // In all longer than the wait, and never silent for as long.
        let part = super::part(slow(), Duration::from_secs(1)).await;
        assert_eq!(part.ok().as_deref(), Some(b"xxxxx".as_slice()));
        let silent = super::part(slow(), Duration::from_millis(100)).await;
        assert_eq!(
            silent.err().map(|e| e.0),
            Some(StatusCode::SERVICE_UNAVAILABLE)
        );
        let large = super::part(vec![0; CHUNK + 1].into(), Duration::from_secs(1)).await;
        assert_eq!(
            large.err().map(|e| e.0),
            Some(StatusCode::PAYLOAD_TOO_LARGE)
        );
    }
}
