//! Immutable upload publication using the same version, quota and receipt contract as Files.
use crate::{
    access::{Database, Device, RequestTransaction, Room, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    body::Body,
    extract::{FromRequest, Multipart, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use futures_util::StreamExt;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Row, types::Json as SqlJson};
use std::{collections::HashMap, time::Duration};
use tokio::io::{AsyncSeekExt, AsyncWriteExt};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(StatusCode::CONFLICT, "Übertragungsprüfung fehlgeschlagen.");
const QUOTA: ApiError = ApiError(StatusCode::PAYLOAD_TOO_LARGE, "Speicherlimit erreicht.");
const WRITE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Inhalt ist nicht zum Bearbeiten freigegeben.",
);
const UNAVAILABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Übertragung konnte nicht abgeschlossen werden. Bitte erneut versuchen.",
);

#[derive(Clone, PartialEq, Eq)]
pub struct Owner(pub Uuid, pub Option<Uuid>);
impl Owner {
    pub fn sql(&self) -> String {
        format!(
            "({},{})",
            self.0,
            self.1.map(|v| v.to_string()).unwrap_or_default()
        )
    }
    pub fn key(&self) -> String {
        format!(
            "{}{}",
            self.0,
            self.1.map(|v| format!("/{v}")).unwrap_or_default()
        )
    }
    pub fn row(row: &sqlx::postgres::PgRow) -> Result<Self, ApiError> {
        Ok(Self(row.try_get("owner")?, row.try_get("project")?))
    }
}
struct Upload {
    name: String,
    mime: String,
    size: u64,
    sha: String,
    source: tokio::fs::File,
    folder: Option<Uuid>,
    replaces: Option<Uuid>,
    request: Option<Uuid>,
    revision: Option<i64>,
    photos: bool,
    /// The id the new row takes, where the caller knows it: what made the file is found by it (`outflow::her_file`).
    identity: Option<Uuid>,
    // audio: an Audio Studio recording keeps its app/task reader through publication.
    recording: bool,
}
fn io(error: std::io::Error) -> ApiError {
    if matches!(error.raw_os_error(), Some(28 | 122)) {
        ApiError(
            StatusCode::INSUFFICIENT_STORAGE,
            "Der Zielspeicher ist voll. Es wurde keine Datei ersetzt.",
        )
    } else {
        UNAVAILABLE
    }
}
/// A block of a body on its way in, within its share of the volume (`Room`). An IO error still covers a writer
/// without a share taking the last space.
pub async fn stage(file: &mut tokio::fs::File, bytes: &[u8], room: &Room) -> Result<(), ApiError> {
    room.check(file, bytes.len() as u64)?;
    file.write_all(bytes).await.map_err(io)?;
    room.wrote(bytes.len() as u64);
    Ok(())
}

/// The bytes a request says it will send; 0 where it does not say.
pub fn announced(headers: &HeaderMap) -> u64 {
    headers
        .get("content-length")
        .and_then(|value| value.to_str().ok()?.parse().ok())
        .unwrap_or(0)
}

pub(crate) const NO_QUOTA: u64 = u64::MAX;
pub fn quota() -> Result<u64, ApiError> {
    match std::env::var("LUMEN_USER_QUOTA_BYTES") {
        Ok(v) => v
            .parse::<u64>()
            .ok()
            .filter(|v| *v <= i64::MAX as u64)
            .ok_or(UNAVAILABLE),
        Err(std::env::VarError::NotPresent) => Ok(NO_QUOTA),
        Err(_) => Err(UNAVAILABLE),
    }
}
pub(crate) fn filename(value: &str) -> Result<String, ApiError> {
    let normalized = value.replace('\\', "/");
    let name: String = normalized
        .trim_end_matches('/')
        .rsplit('/')
        .next()
        .unwrap_or("Datei")
        .chars()
        .take(200)
        .collect();
    let name = name.trim();
    if name.is_empty()
        || matches!(name, "." | "..")
        || name.chars().any(|c| c < ' ' || c == '/' || c == '\\')
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Ungültiger Dateiname.",
        ));
    }
    Ok(name.into())
}
fn optional<T: std::str::FromStr>(
    fields: &HashMap<String, String>,
    name: &str,
) -> Result<Option<T>, ApiError> {
    fields
        .get(name)
        .filter(|v| !v.is_empty())
        .map(|v| v.parse().map_err(|_| invalid()))
        .transpose()
}

async fn actor(
    database: &Database,
    headers: &HeaderMap,
    bridge: bool,
) -> Result<RequestTransaction, ApiError> {
    if bridge {
        return Ok(database.begin_device(headers, "drive").await?);
    }
    let tx = database
        .begin(headers, &Method::POST, Scope::Profile)
        .await?;
    // Photos uses the shared multipart uploader, fenced to a photo-library destination below.
    match &tx.session.device {
        Device::Desktop { app, .. } if app == "photos" => (),
        Device::Desktop { .. } | Device::Paired(_) => {
            return Err(crate::access::Error::FileScope.into());
        }
        Device::Mobile(_)
            if !tx
                .session
                .capabilities
                .iter()
                .any(|v| v == "drive" || v == "photos") =>
        {
            return Err(crate::access::Error::Scope.into());
        }
        _ => (),
    }
    Ok(tx)
}

/// multer (3.1.0) calls a whole body cut off when its first boundary is not there at the first look and all the rest,
/// with the end, is there at the second, as happens under load. The end of this one never comes together with its last
/// data.
fn apart(body: Body) -> Body {
    let later = futures_util::stream::once(tokio::task::yield_now())
        .filter_map(|()| std::future::ready(None));
    Body::from_stream(body.into_data_stream().chain(later))
}

pub async fn upload(
    State(database): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let bridge = request.uri().path() == "/bridge/drive/upload";
    let initial = actor(&database, &headers, bridge).await?;
    initial.commit().await?;
    let arriving = database.arriving_upload().await?;
    let announced = announced(&headers);
    let mut multipart = Multipart::from_request(request.map(apart), &database)
        .await
        .map_err(|_| invalid())?;
    let limit = quota()?;
    let mut fields = HashMap::new();
    let mut file = None;
    while let Some(mut field) =
        tokio::time::timeout(Duration::from_secs(60), multipart.next_field())
            .await
            .map_err(|_| UNAVAILABLE)?
            .map_err(|_| invalid())?
    {
        let key = field.name().unwrap_or("").to_owned();
        if key == "file" {
            if file.is_some() {
                return Err(invalid());
            }
            let name = filename(field.file_name().unwrap_or("Datei"))?;
            let mime = field
                .content_type()
                .unwrap_or("application/octet-stream")
                .to_owned();
            if mime.len() > 200 {
                return Err(invalid());
            }
            let mut source = tokio::fs::File::from_std(tempfile::tempfile().map_err(io)?);
            let room = arriving.room(&source, announced).await?;
            let mut size = 0_u64;
            let mut hash = Sha256::new();
            while let Some(chunk) = tokio::time::timeout(Duration::from_secs(60), field.chunk())
                .await
                .map_err(|_| UNAVAILABLE)?
                .map_err(|_| invalid())?
            {
                size = size.checked_add(chunk.len() as u64).ok_or(QUOTA)?;
                if size > limit {
                    return Err(QUOTA);
                }
                hash.update(&chunk);
                stage(&mut source, &chunk, &room).await?;
            }
            source.sync_all().await.map_err(io)?;
            source.rewind().await.map_err(io)?;
            let sha = hash
                .finalize()
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect::<String>();
            file = Some((name, mime, size, sha, source, room));
        } else {
            if fields.len() >= 32 || fields.contains_key(&key) {
                return Err(invalid());
            }
            let mut text = Vec::new();
            while let Some(chunk) = tokio::time::timeout(Duration::from_secs(60), field.chunk())
                .await
                .map_err(|_| UNAVAILABLE)?
                .map_err(|_| invalid())?
            {
                if text.len() + chunk.len() > 2048 {
                    return Err(invalid());
                }
                text.extend_from_slice(&chunk);
            }
            fields.insert(key, String::from_utf8(text).map_err(|_| invalid())?);
        }
    }
    let (name, mime, size, sha, source, room) = file.ok_or_else(invalid)?;
    if fields
        .get("sha256")
        .is_some_and(|v| !v.is_empty() && *v != sha)
    {
        return Err(CHANGED);
    }
    let photos = !bridge
        && match fields
            .get("photos")
            .map(|v| v.to_ascii_lowercase())
            .as_deref()
        {
            None | Some("" | "false" | "0" | "off" | "no" | "n" | "f") => false,
            Some("true" | "1" | "on" | "yes" | "y" | "t") => true,
            _ => return Err(invalid()),
        };
    let body = Upload {
        name,
        mime,
        size,
        sha,
        source,
        photos,
        identity: None,
        folder: optional(&fields, "folder")?,
        replaces: optional(&fields, "replaces")?,
        request: optional(&fields, "request_id")?,
        revision: optional(
            &fields,
            if bridge {
                "revision"
            } else {
                "expected_revision"
            },
        )?,
        recording: false,
    };
    if bridge
        && (body.request.is_none()
            || fields.get("sha256").is_none_or(|v| v.len() != 64)
            || (body.replaces.is_some() && body.revision.is_none())
            || body.revision.is_some_and(|v| v < 1))
    {
        return Err(invalid());
    }
    let slot = database.upload_slot().await?;
    // The task owns its descriptor and transaction even if the HTTP client disconnects.
    crate::telemetry::owned_request(async move {
        let (_slot, _room) = (slot, room);
        tokio::time::timeout(
            Duration::from_secs(240),
            publish(database, headers, body, bridge),
        )
        .await
        .map_err(|_| UNAVAILABLE)?
    })
    .await
    .map(Json)
}

pub async fn lock_project_owner(
    tx: &mut RequestTransaction,
    owner: &Owner,
) -> Result<(), ApiError> {
    if owner.1.is_some() {
        let writable:bool=sqlx::query_scalar("SELECT coalesce(lumen_data_role($1::text::lumen_data_owner) IN ('manager','editor'),false)")
            .bind(owner.sql()).fetch_one(tx.connection()).await?;
        if writable {
            sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
                .bind(owner.sql())
                .execute(tx.connection())
                .await
                .map_err(|_| WRITE)?;
        }
    }
    Ok(())
}
async fn access(tx: &mut RequestTransaction, owner: &Owner, body: &Upload) -> Result<(), ApiError> {
    lock_project_owner(tx, owner).await?;
    if let Some(id) = body.replaces {
        let previous = sqlx::query("SELECT folder_id,lumen_drive_file_write(data_owner,family) AS allowed FROM files WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND purpose='user' AND current AND NOT trashed")
            .bind(id).bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Die zu ersetzende Datei ist nicht verfügbar."))?;
        if !previous.try_get::<bool, _>("allowed")? {
            return Err(WRITE);
        }
        if previous.try_get::<Option<Uuid>, _>("folder_id")? == body.folder {
            return Ok(());
        }
    }
    let allowed: bool =
        sqlx::query_scalar("SELECT lumen_drive_folder_write($1::text::lumen_data_owner,$2)")
            .bind(owner.sql())
            .bind(body.folder)
            .fetch_one(tx.connection())
            .await?;
    if !allowed {
        return Err(WRITE);
    }
    Ok(())
}
pub(crate) async fn photo_folder(
    tx: &mut RequestTransaction,
    owner: &Owner,
    folder: Option<Uuid>,
) -> Result<Uuid, ApiError> {
    let root: Uuid = sqlx::query_scalar("SELECT folder_id FROM photo_libraries WHERE data_owner=$1::text::lumen_data_owner AND enabled")
        .bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Photos zuerst in den Einstellungen aktivieren und ein Verzeichnis auswählen."))?;
    let folder = folder.unwrap_or(root);
    if !is_photo(tx, owner, Some(folder)).await? {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Ordner gehört nicht mehr zur Fotobibliothek. Bitte Ziel neu auswählen.",
        ));
    }
    Ok(folder)
}
pub(crate) async fn is_photo(
    tx: &mut RequestTransaction,
    owner: &Owner,
    folder: Option<Uuid>,
) -> Result<bool, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT lumen_photo_contains($1::text::lumen_data_owner,$2)")
            .bind(owner.sql())
            .bind(folder)
            .fetch_one(tx.connection())
            .await?,
    )
}
pub(crate) async fn mobile_lock(tx: &mut RequestTransaction, photos: bool) -> Result<(), ApiError> {
    if matches!(&tx.session.device, Device::Desktop { app, .. } if app == "photos") && !photos {
        return Err(crate::access::Error::FileScope.into());
    }
    // Her phone and the chat window of her desktop reach Drive and Photos only with the device's right.
    let area = if photos { "photos" } else { "drive" };
    let held = tx.session.capabilities.iter().any(|v| v == area);
    if matches!(&tx.session.device, Device::Desktop { app, .. } if app == "chat") && !held {
        return Err(crate::access::Error::Device.into());
    }
    if let Device::Mobile(id) = tx.session.device {
        if !held {
            return Err(crate::access::Error::Device.into());
        }
        sqlx::query("SELECT lumen_lock_mobile($1,$2)")
            .bind(id)
            .bind(area)
            .execute(tx.connection())
            .await
            .map_err(|_| ApiError::from(crate::access::Error::Device))?;
    }
    Ok(())
}
fn fingerprint(owner: &Owner, body: &Upload) -> String {
    fingerprint_fields(
        &owner.key(),
        &body.name,
        body.folder,
        body.replaces,
        body.revision,
        &body.sha,
    )
}
pub(crate) fn fingerprint_fields(
    owner: &str,
    name: &str,
    folder: Option<Uuid>,
    replaces: Option<Uuid>,
    revision: Option<i64>,
    sha: &str,
) -> String {
    // Existing upload receipts use json.dumps defaults; approval proofs use compact sorted JSON.
    let values = [
        json!(owner),
        json!(name),
        json!(folder.map(|v| v.to_string()).unwrap_or("None".into())),
        json!(replaces.map(|v| v.to_string()).unwrap_or("None".into())),
        json!(revision),
        json!(sha),
    ];
    let text = format!(
        "[{}]",
        values
            .iter()
            .map(Value::to_string)
            .collect::<Vec<_>>()
            .join(", ")
    );
    python_digest(&text)
}
// Python's `json.dumps` text, shared with the desktop through the engine crate.
pub use lumen_engine::python::{python_ascii, python_compact, python_json};

pub fn python_digest(text: &str) -> String {
    Sha256::digest(python_ascii(text).as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

pub(crate) async fn named(
    tx: &mut RequestTransaction,
    owner: &Owner,
    folder: Option<Uuid>,
    name: &str,
) -> Result<Option<Uuid>, ApiError> {
    Ok(sqlx::query_scalar("SELECT id FROM files WHERE data_owner=$1::text::lumen_data_owner AND folder_id IS NOT DISTINCT FROM $2 AND name=$3 AND purpose='user' AND current AND NOT trashed")
            .bind(owner.sql())
            .bind(folder)
            .bind(name)
            .fetch_optional(tx.connection()).await?)
}

/// The name asked for, or with the next free number, "plan (2).txt", if that folder of the Drive has one of that name.
pub async fn free_name(
    tx: &mut RequestTransaction,
    owner: &Owner,
    folder: Option<Uuid>,
    name: &str,
) -> Result<String, ApiError> {
    let path = std::path::Path::new(name);
    let stem: String = path
        .file_stem()
        .and_then(|v| v.to_str())
        .unwrap_or(name)
        .chars()
        .take(145)
        .collect();
    let suffix: String = path
        .extension()
        .and_then(|v| v.to_str())
        .map(|v| format!(".{v}").chars().take(15).collect())
        .unwrap_or_default();
    let mut candidate = name.to_owned();
    for number in 2.. {
        if named(tx, owner, folder, &candidate).await?.is_none() {
            break;
        }
        candidate = format!("{stem} ({number}){suffix}");
    }
    Ok(candidate)
}

async fn publish(
    database: Database,
    headers: HeaderMap,
    body: Upload,
    bridge: bool,
) -> Result<Value, ApiError> {
    let tx = actor(&database, &headers, bridge).await?;
    publish_in_tx(&database, tx, body, None).await
}

pub async fn destination(
    tx: &mut RequestTransaction,
    folder: &mut Option<Uuid>,
    replaces: Option<Uuid>,
) -> Result<Owner, ApiError> {
    let mut owner = Owner(tx.session.id, None);
    if let Some(id) = replaces {
        let previous = sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,folder_id FROM files WHERE id=$1 AND current AND NOT trashed AND purpose='user'")
            .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Die zu ersetzende Datei ist nicht verfügbar."))?;
        owner = Owner::row(&previous)?;
        if folder.is_none() {
            *folder = previous.try_get("folder_id")?;
        }
    }
    if let Some(selected) = *folder {
        // A file-level share can grant replacement without exposing its parent directory.
        let same_parent: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE id=$1 AND folder_id=$2 AND data_owner=$3::text::lumen_data_owner)")
            .bind(replaces).bind(selected).bind(owner.sql()).fetch_one(tx.connection()).await?;
        if !same_parent {
            let row = sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM file_folders WHERE id=$1 AND NOT trashed")
                .bind(selected).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Zielordner nicht gefunden."))?;
            let scope = Owner::row(&row)?;
            if replaces.is_some() && scope != owner {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Die Datei und der Zielordner sind unterschiedlich freigegeben.",
                ));
            }
            owner = scope;
        }
    }
    Ok(owner)
}

pub(super) async fn publish_staged(
    database: &Database,
    tx: RequestTransaction,
    row: &crate::drive_upload::Transfer,
    source: std::fs::File,
) -> Result<Value, ApiError> {
    let mut source = tokio::fs::File::from_std(source);
    use tokio::io::AsyncReadExt;
    let mut hash = Sha256::new();
    let mut size = 0_u64;
    let mut buffer = vec![0; 128 * 1024];
    loop {
        let n = source.read(&mut buffer).await.map_err(io)?;
        if n == 0 {
            break;
        }
        size += n as u64;
        if size > row.size as u64 {
            return Err(CHANGED);
        }
        hash.update(&buffer[..n]);
    }
    let sha = hash
        .finalize()
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect::<String>();
    if size != row.size as u64 || row.metadata["sha256"] != sha {
        return Err(CHANGED);
    }
    source.rewind().await.map_err(io)?;
    let meta = &row.metadata;
    let uuid = |key| {
        meta[key]
            .as_str()
            .map(|v| Uuid::parse_str(v).map_err(|_| CHANGED))
            .transpose()
    };
    let body = Upload {
        name: filename(meta["name"].as_str().ok_or(CHANGED)?)?,
        mime: meta["mime"].as_str().ok_or(CHANGED)?.into(),
        size,
        sha,
        source,
        folder: uuid("folder")?,
        replaces: uuid("replaces")?,
        request: uuid("request_id")?,
        revision: meta["revision"].as_i64(),
        photos: false,
        identity: None,
        recording: false,
    };
    publish_in_tx(database, tx, body, Some(row)).await
}

async fn publish_in_tx(
    database: &Database,
    mut tx: RequestTransaction,
    body: Upload,
    staged: Option<&crate::drive_upload::Transfer>,
) -> Result<Value, ApiError> {
    let saved = publish_into(database, &mut tx, body, staged).await?;
    tx.commit().await?;
    Ok(saved)
}

/// The publication itself; the caller commits.
async fn publish_into(
    database: &Database,
    tx: &mut RequestTransaction,
    mut body: Upload,
    staged: Option<&crate::drive_upload::Transfer>,
) -> Result<Value, ApiError> {
    let owner = if let Some(row) = staged {
        row.owner.clone()
    } else {
        destination(tx, &mut body.folder, body.replaces).await?
    };
    // All version/quota/share mutations already serialize on this owner key in Python.
    tx.transfer_turn(&owner.key()).await?;
    access(tx, &owner, &body).await?;
    let photo_mime = photo_mime(&body.name, &body.mime);
    let mut photo_area = body.photos;
    if body.photos {
        body.mime = photo_mime
            .ok_or(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Dieses Dateiformat wird von Photos nicht unterstützt.",
            ))?
            .into();
        body.folder = Some(photo_folder(tx, &owner, body.folder).await?);
    }
    let inside = is_photo(tx, &owner, body.folder).await?;
    if matches!(
        tx.session.device,
        Device::Mobile(_) | Device::Desktop { .. }
    ) {
        photo_area = inside;
    }
    if !body.photos
        && inside
        && let Some(mime) = photo_mime
    {
        body.photos = true;
        body.mime = mime.into();
    }
    // The attachment of a chat message is judged by its transfer (`drive_upload::authority::check`).
    let attaching = staged.is_some_and(|row| row.metadata["folder"].is_null())
        && crate::drive_upload::authority::attaching(&tx.session);
    if !attaching {
        mobile_lock(tx, photo_area).await?;
    }
    let principal = match tx.session.device {
        Device::Paired(id) => id,
        Device::Desktop { id, .. } if body.recording => id,
        _ => tx.session.id,
    };
    let id = staged
        .map(|row| row.id)
        .or(body.identity)
        .or_else(|| {
            body.request
                .map(|r| Uuid::new_v5(&principal, format!("{}:{r}", owner.key()).as_bytes()))
        })
        .unwrap_or_else(Uuid::new_v4);
    if let Some(request) = body.request {
        let (key, seed) = if matches!(tx.session.device, Device::Mobile(_)) {
            (
                format!("mobile-upload:{}:{}:{request}", tx.session.id, owner.key()),
                0_i64,
            )
        } else {
            (format!("file-upload:{id}"), 1_i64)
        };
        let locked: bool =
            sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,$2))")
                .bind(key)
                .bind(seed)
                .fetch_one(tx.connection())
                .await?;
        if !locked {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Dateiübertragung wird gerade verarbeitet. Erneut versuchen.",
            ));
        }
    }
    let fingerprint = fingerprint(&owner, &body);
    if body.recording {
        crate::audio_media::upload_reader(tx, database.origin()).await?;
    }
    if let Some(SqlJson(old)) =
        sqlx::query_scalar::<_, SqlJson<Value>>("SELECT to_jsonb(f) FROM files f WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
    {
        if old["upload_fingerprint"] != fingerprint {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Anfragekennung bereits anders verwendet.",
            ));
        }
        return Ok(public(old));
    }
    tx.upload_quota(&owner, body.size, quota()?).await?;
    let target = tx.upload_target(body.photos).await?;
    database.register_upload(&target, id).await?;
    tx.upload_publication_lock(&target, id).await?;
    database
        .write_upload(
            &target,
            id,
            body.source.try_clone().await.map_err(io)?.into_std().await,
        )
        .await?;
    if !attaching {
        mobile_lock(tx, photo_area).await?;
    }
    if body.recording {
        crate::audio_media::upload_reader(tx, database.origin()).await?;
    }
    if let Some(row) = staged {
        crate::drive_upload::authority::check(tx, row).await?;
    }
    if body.photos {
        photo_folder(tx, &owner, body.folder).await?;
    }
    tx.upload_quota(&owner, body.size, quota()?).await?;
    access(tx, &owner, &body).await?;
    if let Some(folder) = body.folder
        && !tx
            .upload_folder_exists(&owner, folder, body.replaces.is_some())
            .await?
    {
        return Err(ApiError(StatusCode::NOT_FOUND, "Ordner nicht gefunden."));
    }
    // Chosen here, under the owner's turn, so nobody else takes it before this one stands. The fingerprint above stays
    // over the name asked for: the same request finds its file again.
    if staged.is_some_and(|row| row.metadata["numbered"] == true) && body.replaces.is_none() {
        body.name = free_name(tx, &owner, body.folder, &body.name).await?;
    }
    let previous=sqlx::query("SELECT id,family,version,revision FROM files WHERE data_owner=$1::text::lumen_data_owner AND name=$2 AND folder_id IS NOT DISTINCT FROM $3 AND purpose='user' AND current AND NOT trashed FOR UPDATE")
        .bind(owner.sql()).bind(&body.name).bind(body.folder).fetch_optional(tx.connection()).await?;
    let (family, version) = if let Some(previous) = previous {
        let old: Uuid = previous.try_get("id")?;
        if body.replaces != Some(old) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Datei existiert bereits. Bitte eine neue Version ausdrücklich bestätigen.",
            ));
        }
        if body
            .revision
            .is_some_and(|v| v != i64::from(previous.get::<i32, _>("revision")))
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dateimetadaten inzwischen geändert.",
            ));
        }
        sqlx::query("UPDATE files SET current=false WHERE id=$1")
            .bind(old)
            .execute(tx.connection())
            .await?;
        (
            previous.try_get::<Uuid, _>("family")?,
            previous.try_get::<i32, _>("version")? + 1,
        )
    } else {
        if body.replaces.is_some() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Datei wurde inzwischen geändert. Bitte neu laden.",
            ));
        }
        (id, 1)
    };
    let author = tx.session.id;
    let SqlJson(row)=sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,version,folder_id,storage_target,upload_fingerprint) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) RETURNING to_jsonb(files)")
        .bind(id).bind(owner.sql()).bind(author).bind(&body.name).bind(&body.mime).bind(body.size as i64).bind(&body.sha).bind(family).bind(version).bind(body.folder).bind(&target).bind(fingerprint).fetch_one(tx.connection()).await?;
    // Delivered again by hand, a photo that was once deleted for good is wanted again: an import may bring it too.
    if body.photos && owner.1.is_none() {
        sqlx::query(
            "DELETE FROM photo_import_exclusions WHERE owner_user_id=$1 AND sha256=$2 AND size=$3",
        )
        .bind(owner.0)
        .bind(&body.sha)
        .bind(body.size as i64)
        .execute(tx.connection())
        .await?;
    }
    sqlx::query("INSERT INTO events(data_owner,kind,payload) VALUES($1::text::lumen_data_owner,'file.created',$2)")
        .bind(owner.sql()).bind(SqlJson(json!({"id":id,"family":family}))).execute(tx.connection()).await?;
    if body.recording {
        crate::audio_media::upload_reader(tx, database.origin()).await?;
    }
    tx.complete_upload(&target, id).await?;
    if staged.is_some() {
        tx.complete_transfer(id).await?;
    }
    Ok(public(row))
}
// audio: `POST /api/media/recordings` publishes its fully received body as a personal file; so does the recording of a
// meeting (`meeting_recording.rs`), which is none of Audio Studio's (`audio`).
pub(crate) async fn recording(
    database: &Database,
    tx: RequestTransaction,
    name: String,
    mime: String,
    source: std::fs::File,
    request: Uuid,
    audio: bool,
) -> Result<Value, ApiError> {
    let mut source = tokio::fs::File::from_std(source);
    let (size, sha) = crate::file_write::digest(&mut source).await?;
    let body = Upload {
        name,
        mime,
        size,
        sha,
        source,
        folder: None,
        replaces: None,
        request: Some(request),
        revision: None,
        photos: false,
        identity: None,
        recording: audio,
    };
    publish_in_tx(database, tx, body, None).await
}
// audio: end.

/// `source`, described by `original` (its type, size and sum), as the next version of the file `current`, which keeps
/// its name and place; refused where `current` is no longer the file. The caller commits.
pub(crate) async fn next_version(
    database: &Database,
    tx: &mut RequestTransaction,
    source: tokio::fs::File,
    original: &Value,
    current: &Value,
    identity: Option<Uuid>,
) -> Result<Value, ApiError> {
    let body = Upload {
        name: current["name"].as_str().ok_or(CHANGED)?.into(),
        mime: original["mime"].as_str().ok_or(CHANGED)?.into(),
        size: original["size"].as_u64().ok_or(CHANGED)?,
        sha: original["sha256"].as_str().ok_or(CHANGED)?.into(),
        source,
        folder: crate::drive_edit::id(current, "folder_id")?,
        replaces: crate::drive_edit::id(current, "id")?,
        revision: current["revision"].as_i64(),
        request: None,
        photos: false,
        identity,
        recording: false,
    };
    publish_into(database, tx, body, None).await
}
pub fn public(mut row: Value) -> Value {
    row["can_write"] = json!(true);
    crate::file_read::public(row)
}
pub(crate) fn photo_mime(name: &str, declared: &str) -> Option<&'static str> {
    let ext = name.rsplit_once('.')?.1.to_ascii_lowercase();
    let expected = crate::photo_catalog::FORMATS
        .iter()
        .find(|(suffix, _)| suffix[1..] == ext)?
        .1;
    let actual = crate::photo_catalog::ALIASES
        .iter()
        .find(|(alias, _)| *alias == declared)
        .map_or(declared, |pair| pair.1);
    (matches!(actual, "" | "application/octet-stream")
        || actual == expected
        || (matches!(actual, "image/heic" | "image/heif")
            && matches!(expected, "image/heic" | "image/heif")))
    .then_some(expected)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The body in these pieces, one at each look; `None`: nothing there yet. The end comes right after the last.
    async fn first_field<const N: usize>(
        pieces: [Option<&'static str>; N],
        kept: bool,
    ) -> Option<String> {
        let mut pieces = pieces.into_iter();
        let body = Body::from_stream(futures_util::stream::poll_fn(move |context| {
            match pieces.next() {
                Some(None) => {
                    context.waker().wake_by_ref();
                    std::task::Poll::Pending
                }
                piece => std::task::Poll::Ready(piece.flatten().map(Ok::<_, std::io::Error>)),
            }
        }));
        let request = Request::builder()
            .header("content-type", "multipart/form-data; boundary=x")
            .body(if kept { apart(body) } else { body })
            .unwrap();
        let mut multipart = Multipart::from_request(request, &()).await.unwrap();
        multipart.next_field().await.ok()??.text().await.ok()
    }

    #[tokio::test]
    async fn a_whole_body_that_comes_late_with_its_end_is_read() {
        const BODY: &str = "--x\r\nContent-Disposition: form-data; name=\"file\"; filename=\"Plan.txt\"\r\n\r\nHausgarten\r\n--x--\r\n";
        let read = Some("Hausgarten".to_owned());
        assert_eq!(first_field([Some(BODY)], true).await, read);
        assert_eq!(first_field([None, Some(BODY)], true).await, read);
        assert_eq!(first_field([None, Some(&BODY[..40])], true).await, None);
        // The fault itself: once multer reads this, `apart` can go.
        assert_eq!(first_field([None, Some(BODY)], false).await, None);
    }

    #[test]
    fn fingerprints_match_python_receipts() {
        for (name, expected) in [
            (
                "Grüezi 🪶.txt",
                "37ea4751862715353b10ca302a1ddbe5098d2526c24c5d88071e3cca66e5b426",
            ),
            (
                "DEL\x7f.txt",
                "cecd9ae80c117ec86bd08d6f7d9cdeb35de054d46b58ace5cc9445afe782e734",
            ),
        ] {
            let body = Upload {
                name: name.into(),
                mime: "text/plain".into(),
                size: 0,
                sha: "0".repeat(64),
                source: tokio::fs::File::from_std(tempfile::tempfile().unwrap()),
                folder: None,
                replaces: None,
                request: None,
                revision: None,
                photos: false,
                identity: None,
                recording: false,
            };
            assert_eq!(
                fingerprint(&Owner(Uuid::from_u128(1), None), &body),
                expected
            );
        }
    }
}
