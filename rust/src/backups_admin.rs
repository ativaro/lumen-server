//! Device backups: owner catalogue, device-reported status, time-limited recovery delegation
//! and the authenticated restic REST endpoint. Clients never choose filesystem paths.
use std::{
    collections::HashMap,
    sync::{Arc, OnceLock, atomic::AtomicBool},
    time::Duration,
};

use axum::{
    Json,
    body::{Body, Bytes},
    extract::{Path, Query, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use base64::Engine;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::io::AsyncWriteExt;
use tokio_stream::StreamExt;
use uuid::Uuid;

use crate::{
    access::{BackupStore, CatalogueFilter, Database, Principal, Report, Scope, Snapshot, Target},
    api::{ApiError, invalid, reject_retired_scope},
    file_storage::{Location, Object, UNAVAILABLE, config, local_target, s3_target},
};

mod admin;
pub(crate) use admin::{admin, advance, installation, system};

const KINDS: [&str; 5] = ["data", "index", "keys", "locks", "snapshots"];
const LIMIT: ApiError = ApiError(
    StatusCode::PAYLOAD_TOO_LARGE,
    "Sicherungsblock überschreitet das Größenlimit.",
);
const DEVICE: ApiError = ApiError(StatusCode::NOT_FOUND, "Gerät nicht verfügbar.");

fn uuid(raw: &str) -> Result<Uuid, ApiError> {
    raw.parse().map_err(|_| invalid())
}

fn hex64(raw: &str) -> bool {
    raw.len() == 64 && raw.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn ok() -> Json<Value> {
    Json(json!({"ok": true, "source": "device-reported"}))
}

/// Pydantic `AwareDatetime`: the same parser as the existing input boundary, offset required.
fn aware(raw: &Value) -> Result<(String, speedate::DateTime), ApiError> {
    let value = crate::note_capture::local_time(raw)?;
    if value.time.tz_offset.is_none() {
        return Err(invalid());
    }
    Ok((value.to_string(), value))
}

fn integer(
    params: &HashMap<String, String>,
    key: &str,
    default: i64,
    range: (i64, i64),
) -> Result<i64, ApiError> {
    let value = match params.get(key) {
        Some(raw) => crate::project_collections::integer(raw)?,
        None => default,
    };
    if value < range.0 || value > range.1 {
        return Err(invalid());
    }
    Ok(value)
}

async fn owner(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<crate::access::RequestTransaction, ApiError> {
    reject_retired_scope(uri)?;
    Ok(db.begin(headers, method, Scope::Area("backup")).await?)
}

pub(crate) async fn devices(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::GET, &uri).await?;
    let rows = tx.backup_devices().await?;
    tx.commit().await?;
    Ok(Json(rows))
}

pub(crate) async fn catalogue(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
    Query(params): Query<HashMap<String, String>>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::GET, &uri).await?;
    let flag = |key: &str| crate::drive_listing::boolean(params.get(key));
    let time = |key: &str| match params.get(key) {
        Some(raw) => aware(&Value::String(raw.clone())).map(Some),
        None => Ok(None),
    };
    let query = params.get("query").cloned().unwrap_or_default();
    let (after, before) = (time("after")?, time("before")?);
    let filter = CatalogueFilter {
        device: params.get("device").map(|v| uuid(v)).transpose()?,
        pinned: flag("pinned")?,
        checked: params.get("checked").map(|_| flag("checked")).transpose()?,
        offset: integer(&params, "offset", 0, (0, 1_000_000))?,
        limit: integer(&params, "limit", 12, (1, 100))?,
        oldest: flag("oldest")?,
        after: after.as_ref().map(|v| v.0.clone()),
        before: before.as_ref().map(|v| v.0.clone()),
        query,
    };
    if filter.query.chars().count() > 150 {
        return Err(invalid());
    }
    let instant = |v: &speedate::DateTime| (v.timestamp_tz(), v.time.microsecond);
    if let (Some(after), Some(before)) = (&after, &before)
        && instant(&after.1) >= instant(&before.1)
    {
        return Err(ApiError(StatusCode::BAD_REQUEST, "Ungültiger Zeitraum."));
    }
    let value = tx.backup_catalogue(&filter).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
struct Mark {
    pinned: bool,
    #[serde(default)]
    label: String,
}

pub(crate) async fn mark(
    State(db): State<Database>,
    Path((device, snapshot)): Path<(String, String)>,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::POST, &uri).await?;
    let device = uuid(&device)?;
    let body: Mark = serde_json::from_slice(&body).map_err(|_| invalid())?;
    if !hex64(&snapshot)
        || body.label.chars().count() > 80
        || body
            .label
            .chars()
            .any(|c| (c as u32) < 32 || c as u32 == 127)
    {
        return Err(invalid());
    }
    let row = tx
        .backup_mark(device, &snapshot, body.pinned, body.label.trim())
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Sicherungsstand nicht verfügbar.",
        ))?;
    tx.commit().await?;
    Ok(Json(row))
}

fn quota() -> Result<i64, ApiError> {
    match std::env::var("LUMEN_BACKUP_QUOTA_BYTES") {
        Ok(raw) => raw.trim().parse().map_err(|_| UNAVAILABLE),
        Err(_) => Ok(100 * 1024 * 1024 * 1024),
    }
}

pub(crate) async fn overview(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::GET, &uri).await?;
    let mut value = tx.backup_overview().await?;
    tx.commit().await?;
    value["quota_per_device"] = json!(quota()?);
    value["deletion_protected"] = json!(true);
    Ok(Json(value))
}

fn rest_url() -> String {
    std::env::var("LUMEN_REST_URL")
        .unwrap_or_else(|_| "http://127.0.0.1:18673".into())
        .trim_end_matches('/')
        .to_owned()
}

/// One bounded pool for the internal rest-server; redirects are never followed.
fn rest_client() -> Result<&'static reqwest::Client, ApiError> {
    static CLIENT: OnceLock<Option<reqwest::Client>> = OnceLock::new();
    CLIENT
        .get_or_init(|| {
            let _ = rustls::crypto::ring::default_provider().install_default();
            reqwest::Client::builder()
                .redirect(reqwest::redirect::Policy::none())
                .connect_timeout(Duration::from_secs(10))
                .read_timeout(Duration::from_secs(180))
                .no_gzip()
                .no_brotli()
                .no_deflate()
                .no_zstd()
                .build()
                .ok()
        })
        .as_ref()
        .ok_or(UNAVAILABLE)
}

async fn rest_usage(client: &reqwest::Client, prefix: &str) -> Result<i64, ()> {
    let config = client
        .head(format!("{prefix}config"))
        .send()
        .await
        .map_err(|_| ())?;
    if config.status() == StatusCode::NOT_FOUND {
        return Ok(0);
    }
    let config = config.error_for_status().map_err(|_| ())?;
    let mut total: i64 = config
        .headers()
        .get("content-length")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.parse().ok())
        .filter(|v| (0..=1024 * 1024).contains(v))
        .ok_or(())?;
    for kind in KINDS {
        let response = client
            .get(format!("{prefix}{kind}/"))
            .header("accept", "application/vnd.x.restic.rest.v2")
            .send()
            .await
            .and_then(|r| r.error_for_status())
            .map_err(|_| ())?;
        let mut content = Vec::new();
        let mut stream = response.bytes_stream();
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| ())?;
            if content.len() + chunk.len() > 8 * 1024 * 1024 {
                return Err(());
            }
            content.extend_from_slice(&chunk);
        }
        let entries: Vec<Value> = serde_json::from_slice(&content).map_err(|_| ())?;
        if entries.len() > 100_000 {
            return Err(());
        }
        for item in entries {
            let name = item.get("name").and_then(Value::as_str).unwrap_or("");
            let size = item
                .get("size")
                .and_then(Value::as_i64)
                .filter(|v| *v >= 0)
                .ok_or(())?;
            if !hex64(name) {
                return Err(());
            }
            total = total.checked_add(size).ok_or(())?;
        }
    }
    Ok(total)
}

pub(crate) async fn usage(
    State(db): State<Database>,
    Path(device): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    static SLOTS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    let mut tx = owner(&db, &headers, &Method::GET, &uri).await?;
    let device = uuid(&device)?;
    let (kind, size) = tx.device_backup_usage(device).await?.ok_or(DEVICE)?;
    let user = tx.session.id;
    tx.commit().await?;
    if kind != "rest" {
        return Ok(Json(
            json!({"device_id": device, "stored_bytes": size, "source": "object-catalogue"}),
        ));
    }
    let _slot = SLOTS.try_acquire().map_err(|_| {
        ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Speichererfassung ist gerade belegt. Bitte erneut versuchen.",
        )
    })?;
    let prefix = format!("{}/{user}/{device}/", rest_url());
    let total = tokio::time::timeout(Duration::from_secs(20), rest_usage(rest_client()?, &prefix))
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Speicherbelegung momentan nicht vollständig ermittelbar.",
        ))?;
    Ok(Json(
        json!({"device_id": device, "stored_bytes": total, "source": "rest-server"}),
    ))
}

pub(crate) async fn retention(
    State(db): State<Database>,
    Path(device): Path<String>,
    uri: Uri,
    headers: HeaderMap,
    Query(params): Query<HashMap<String, String>>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::GET, &uri).await?;
    let device = uuid(&device)?;
    let days = integer(&params, "days", 30, (1, 365))? as i32;
    let weeks = integer(&params, "weeks", 12, (0, 156))? as i32;
    let months = integer(&params, "months", 12, (0, 120))? as i32;
    let value = tx
        .backup_retention(device, days, weeks, months)
        .await?
        .ok_or(DEVICE)?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
struct Grant {
    target_device: Uuid,
}

pub(crate) async fn grant(
    State(db): State<Database>,
    Path(source): Path<String>,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::POST, &uri).await?;
    let source = uuid(&source)?;
    let body: Grant = serde_json::from_slice(&body).map_err(|_| invalid())?;
    if source == body.target_device {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Ein anderes, neu verbundenes Gerät auswählen.",
        ));
    }
    let mut random = [0_u8; 48];
    ring::rand::SecureRandom::fill(&ring::rand::SystemRandom::new(), &mut random)
        .map_err(|_| UNAVAILABLE)?;
    let token =
        zeroize::Zeroizing::new(base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(random));
    let hash: String = Sha256::digest(token.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let cipher = crate::file_storage::encrypt_config(token.as_bytes())?;
    let row = tx
        .backup_grant(source, body.target_device, &hash, &cipher)
        .await?;
    tx.commit().await?;
    Ok(Json(row))
}

pub(crate) async fn grants(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::GET, &uri).await?;
    let rows = tx.backup_grants().await?;
    tx.commit().await?;
    Ok(Json(rows))
}

pub(crate) async fn revoke(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::DELETE, &uri).await?;
    let identity = uuid(&identity)?;
    tx.backup_revoke(identity).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

pub(crate) async fn targets(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db.begin_bridge_device(&headers).await?;
    let rows = tx.backup_targets().await?;
    tx.commit().await?;
    let mut result = Vec::with_capacity(rows.len());
    for (id, source, cipher, expires, name) in rows {
        let token = crate::file_storage::decrypt_secret(&cipher)?;
        let token = std::str::from_utf8(&token).map_err(|_| UNAVAILABLE)?;
        result.push(json!({"id": id, "device_id": source, "name": name, "expires": expires, "backup_token": token}));
    }
    Ok(Json(Value::Array(result)))
}

fn snapshots(body: &[u8]) -> Result<Vec<Snapshot>, ApiError> {
    let value: Value = serde_json::from_slice(body).map_err(|_| invalid())?;
    let object = value
        .as_object()
        .filter(|o| o.len() == 1)
        .ok_or_else(invalid)?;
    let items = object
        .get("snapshots")
        .and_then(Value::as_array)
        .ok_or_else(invalid)?;
    if items.len() > 500 {
        return Err(invalid());
    }
    let latest = jiff::Timestamp::now().as_second() + 300;
    let count = |item: &serde_json::Map<String, Value>, key: &str| match item.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Number(n)) => n.as_i64().filter(|v| *v >= 0).map(Some).ok_or_else(invalid),
        Some(_) => Err(invalid()),
    };
    items
        .iter()
        .map(|item| {
            let item = item.as_object().ok_or_else(invalid)?;
            if item.keys().any(|k| {
                !matches!(
                    k.as_str(),
                    "snapshot_id" | "captured_at" | "logical_bytes" | "files"
                )
            }) {
                return Err(invalid());
            }
            let id = item
                .get("snapshot_id")
                .and_then(Value::as_str)
                .filter(|v| hex64(v))
                .ok_or_else(invalid)?;
            let (captured_at, time) = aware(item.get("captured_at").ok_or_else(invalid)?)?;
            if time.date.year < 1970 || time.timestamp_tz() > latest {
                return Err(invalid());
            }
            Ok(Snapshot {
                id: id.to_owned(),
                captured_at,
                logical_bytes: count(item, "logical_bytes")?,
                files: count(item, "files")?,
            })
        })
        .collect()
}

pub(crate) async fn report_catalogue(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db.begin_device(&headers, "backup").await?;
    let items = snapshots(&body)?;
    tx.backup_report_catalogue(&items).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"ok": true, "reported": items.len(), "source": "device-reported"}),
    ))
}

pub(crate) async fn recovery_catalogue(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let identity = uuid(&identity)?;
    let mut tx = db.begin_bridge_device(&headers).await?;
    let items = snapshots(&body)?;
    tx.recovery_catalogue(identity, &items).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"ok": true, "reported": items.len(), "source": "recovery-device-reported"}),
    ))
}

#[derive(Deserialize)]
struct RawReport {
    run: Uuid,
    operation: String,
    state: String,
    #[serde(default)]
    error: String,
    #[serde(default)]
    full_check: bool,
    #[serde(default)]
    phase: String,
}

fn report(body: &[u8], operations: &[&str]) -> Result<Report, ApiError> {
    let raw: RawReport = serde_json::from_slice(body).map_err(|_| invalid())?;
    if !operations.contains(&raw.operation.as_str())
        || !matches!(
            raw.state.as_str(),
            "running" | "completed" | "failed" | "cancelled"
        )
        || !matches!(
            raw.error.as_str(),
            "" | "unavailable" | "quota" | "storage" | "client"
        )
        || !matches!(raw.phase.as_str(), "" | "verify")
    {
        return Err(invalid());
    }
    if !raw.phase.is_empty()
        && !(raw.operation == "check" && raw.full_check && raw.state == "running")
    {
        return Err(ApiError(StatusCode::BAD_REQUEST, "Ungültige Prüfphase."));
    }
    Ok(Report {
        run: raw.run,
        verify: raw.phase == "verify",
        operation: raw.operation,
        state: raw.state,
        error: raw.error,
        full_check: raw.full_check,
    })
}

pub(crate) async fn status(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db.begin_device(&headers, "backup").await?;
    let report = report(&body, &["backup", "check", "restore"])?;
    tx.backup_status(&report).await?;
    tx.commit().await?;
    Ok(ok())
}

pub(crate) async fn recovery_status(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let identity = uuid(&identity)?;
    let mut tx = db.begin_bridge_device(&headers).await?;
    let report = report(&body, &["check", "restore"])?;
    tx.recovery_status(identity, &report).await?;
    tx.commit().await?;
    Ok(ok())
}

// ---- restic REST repository ------------------------------------------------------------

fn location(target: &Target, key: String, header: Option<Vec<u8>>) -> Location {
    Location {
        target: target.id.clone(),
        kind: target.kind.clone(),
        checked: target.checked,
        config: target.config.clone(),
        key,
        header,
    }
}

/// The existing separate-volume policy for backups, with its established messages.
pub(crate) async fn dedicated(target: &Target) -> Result<(), ApiError> {
    if !matches!(target.kind.as_str(), "filesystem" | "s3") || !target.checked {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Bitte zuerst zusätzlichen geprüften Speicher für Vault und Sicherungen einrichten.",
        ));
    }
    if target.kind == "filesystem" {
        let location = location(target, "probe".into(), None);
        let config = config(location.config.as_deref())?;
        tokio::task::spawn_blocking(move || {
            local_target(&location, &config, true, true).map(|_| ())
        })
        .await
        .map_err(|_| UNAVAILABLE)??;
    }
    Ok(())
}

fn object_path(path: &str) -> bool {
    match path.split_once('/') {
        None => path.is_empty() || path == "config" || KINDS.contains(&path),
        Some((kind, rest)) => {
            KINDS.contains(&kind)
                && (rest.is_empty() || hex64(rest.strip_suffix('/').unwrap_or(rest)))
        }
    }
}

/// `backups/{owner}/{device}/{config|kind/id}`, the only repository keys ever stored.
pub(crate) fn object_key(key: &str) -> bool {
    let mut parts = key.splitn(4, '/');
    let canonical = |v: Option<&str>| {
        v.and_then(|v| v.parse::<Uuid>().ok().filter(|id| id.to_string() == v))
            .is_some()
    };
    parts.next() == Some("backups")
        && canonical(parts.next())
        && canonical(parts.next())
        && parts.next().is_some_and(|path| {
            path == "config"
                || path
                    .split_once('/')
                    .is_some_and(|(k, id)| KINDS.contains(&k) && hex64(id))
        })
}

fn lock_path(path: &str) -> bool {
    path.strip_prefix("locks/").is_some_and(hex64)
}

fn denied() -> Response {
    let mut response =
        ApiError(StatusCode::UNAUTHORIZED, "Sicherungszugang fehlt.").into_response();
    response.headers_mut().insert(
        "www-authenticate",
        HeaderValue::from_static("Basic realm=\"Lumen Backup\""),
    );
    response
}

fn credentials(headers: &HeaderMap, device: Uuid) -> Option<String> {
    let value = headers.get("authorization")?.to_str().ok()?;
    let (scheme, encoded) = value.split_once(' ').unwrap_or((value, ""));
    if !scheme.eq_ignore_ascii_case("basic") {
        return None;
    }
    let decoded = String::from_utf8(
        base64::engine::general_purpose::STANDARD
            .decode(encoded)
            .ok()?,
    )
    .ok()?;
    let (user, token) = decoded.split_once(':')?;
    (user == device.to_string()).then(|| token.to_owned())
}

pub(crate) async fn repository_root(
    state: State<Database>,
    Path(device): Path<String>,
    method: Method,
    uri: Uri,
    headers: HeaderMap,
    body: Body,
) -> Response {
    repository(
        state,
        Path((device, String::new())),
        method,
        uri,
        headers,
        body,
    )
    .await
}

pub(crate) async fn repository(
    State(db): State<Database>,
    Path((device, path)): Path<(String, String)>,
    method: Method,
    uri: Uri,
    headers: HeaderMap,
    body: Body,
) -> Response {
    if !matches!(
        method,
        Method::GET | Method::HEAD | Method::POST | Method::DELETE
    ) {
        return (
            StatusCode::METHOD_NOT_ALLOWED,
            Json(json!({"detail": "Method Not Allowed"})),
        )
            .into_response();
    }
    let Ok(device) = uuid(&device) else {
        return invalid().into_response();
    };
    let Some(token) = credentials(&headers, device) else {
        return denied();
    };
    let principal = match db.backup_principal(&token, device).await {
        Ok(principal) => principal,
        Err(error) => return error.into_response(),
    };
    if method != Method::POST {
        return match serve(
            &db, &principal, device, &path, &method, &uri, &headers, body,
        )
        .await
        {
            Ok(response) => response,
            Err(error) => error.into_response(),
        };
    }
    // Same single cross-process upload slot and transfer deadline as the existing gateway.
    let fence = match db.upload_fence(lock_path(&path)).await {
        Ok(fence) => fence,
        Err(error) => return error.into_response(),
    };
    let result = tokio::time::timeout(
        Duration::from_secs(180),
        serve(
            &db, &principal, device, &path, &method, &uri, &headers, body,
        ),
    )
    .await;
    fence.release().await;
    match result {
        Ok(Ok(response)) => response,
        Ok(Err(error)) => error.into_response(),
        Err(_) => ApiError(
            StatusCode::REQUEST_TIMEOUT,
            "Übertragung hat zu lange gedauert. Bitte erneut versuchen.",
        )
        .into_response(),
    }
}

#[allow(clippy::too_many_arguments)]
async fn serve(
    db: &Database,
    principal: &Principal,
    device: Uuid,
    path: &str,
    method: &Method,
    uri: &Uri,
    headers: &HeaderMap,
    body: Body,
) -> Result<Response, ApiError> {
    if principal.device != device {
        return Err(ApiError(StatusCode::FORBIDDEN, "Falsches Sicherungsziel."));
    }
    if !object_path(path) {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Ungültiger Repository-Pfad.",
        ));
    }
    let max = if path.starts_with("locks/") {
        4096
    } else {
        128 * 1024 * 1024
    };
    if *method == Method::DELETE && !lock_path(path) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Sicherungen sind gegen Löschen geschützt.",
        ));
    }
    if principal.recovery && !matches!(*method, Method::GET | Method::HEAD) && !lock_path(path) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Wiederherstellungszugang ist nur lesend.",
        ));
    }
    let params: HashMap<String, String> =
        form_urlencoded::parse(uri.query().unwrap_or("").as_bytes())
            .into_owned()
            .collect();
    let create = params.len() == 1 && params.get("create").map(String::as_str) == Some("true");
    if !params.is_empty() && !(create && path.is_empty() && *method == Method::POST) {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Ungültige Sicherungsanfrage.",
        ));
    }
    let mut store = db.backup_store().await?;
    let placement = store.placement(device).await?;
    let mut destination = store.target(&placement).await?;
    if destination.kind == "rest" && create {
        let candidate = store.backup_class().await?;
        dedicated(&candidate).await?;
        let response = rest_client()?
            .get(format!("{}/{}/{device}/config", rest_url(), principal.user))
            .timeout(Duration::from_secs(10))
            .send()
            .await
            .map_err(|_| {
                ApiError(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Bisheriges Sicherungsziel konnte nicht geprüft werden.",
                )
            })?;
        if response.status() != StatusCode::NOT_FOUND {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bisherige Sicherungen bleiben am alten Ziel. Eine Übertragung muss zuerst eingerichtet werden.",
            ));
        }
        let pinned = store.repin(device, &destination.id, &candidate.id).await?;
        store.commit().await?;
        store = db.backup_store().await?;
        destination = store.target(&pinned).await?;
    }
    if *method == Method::POST && !lock_path(path) {
        dedicated(&destination).await?;
    }
    if destination.kind == "rest" {
        store.commit().await?;
        return rest(
            db, principal, device, path, method, create, headers, body, max,
        )
        .await;
    }
    let result = objects(
        db,
        store,
        &destination,
        principal,
        device,
        path,
        method,
        create,
        headers,
        body,
        max,
    )
    .await;
    if !principal.recovery {
        match &result {
            Ok(_) => db.transfer_status(device, "").await,
            Err(ApiError(StatusCode::PAYLOAD_TOO_LARGE | StatusCode::INSUFFICIENT_STORAGE, _)) => {
                db.transfer_status(device, "quota").await
            }
            Err(ApiError(StatusCode::SERVICE_UNAVAILABLE, _)) => {
                db.transfer_status(device, "unavailable").await
            }
            Err(_) => (),
        }
    }
    result
}

#[allow(clippy::too_many_arguments)]
async fn rest(
    db: &Database,
    principal: &Principal,
    device: Uuid,
    path: &str,
    method: &Method,
    create: bool,
    headers: &HeaderMap,
    body: Body,
    max: u64,
) -> Result<Response, ApiError> {
    let exceeded = Arc::new(AtomicBool::new(false));
    let flag = exceeded.clone();
    let mut total = 0_u64;
    let stream = body.into_data_stream().map(move |chunk| {
        let chunk = chunk.map_err(std::io::Error::other)?;
        total += chunk.len() as u64;
        if total > max {
            flag.store(true, std::sync::atomic::Ordering::Relaxed);
            return Err(std::io::Error::other("limit"));
        }
        Ok::<_, std::io::Error>(chunk)
    });
    let mut url = format!("{}/{}/{device}/{path}", rest_url(), principal.user);
    if create {
        url.push_str("?create=true");
    }
    let mut request = rest_client()?.request(method.clone(), url);
    for name in ["content-type", "accept", "content-length", "range"] {
        if let Some(value) = headers.get(name) {
            request = request.header(name, value);
        }
    }
    if matches!(*method, Method::POST) {
        request = request.body(reqwest::Body::wrap_stream(stream));
    }
    let response = match request.send().await {
        Ok(response) => response,
        Err(_) if exceeded.load(std::sync::atomic::Ordering::Relaxed) => {
            if !principal.recovery {
                db.transfer_status(device, "quota").await;
            }
            return Err(LIMIT);
        }
        Err(_) => {
            if !principal.recovery {
                db.transfer_status(device, "unavailable").await;
            }
            return Err(ApiError(
                StatusCode::BAD_GATEWAY,
                "Sicherungsdienst nicht erreichbar.",
            ));
        }
    };
    let status = response.status();
    if !principal.recovery {
        let error = match status.as_u16() {
            413 | 507 => "quota",
            500.. => "storage",
            _ => "",
        };
        db.transfer_status(device, error).await;
    }
    let mut result = Response::builder().status(status);
    for name in [
        "content-type",
        "content-length",
        "content-range",
        "accept-ranges",
    ] {
        if let Some(value) = response.headers().get(name) {
            result = result.header(name, value);
        }
    }
    result
        .body(Body::from_stream(response.bytes_stream()))
        .map_err(|_| UNAVAILABLE)
}

/// `Err` means unsatisfiable (416 with `bytes */size`).
fn range(raw: Option<&str>, size: u64) -> Result<Option<(u64, u64)>, ()> {
    let Some(raw) = raw else {
        return Ok(None);
    };
    let spec = raw.strip_prefix("bytes=").ok_or(())?;
    let (left, right) = spec.split_once('-').ok_or(())?;
    let digits = |v: &str| v.bytes().all(|b| b.is_ascii_digit());
    if !digits(left) || !digits(right) || (left.is_empty() && right.is_empty()) {
        return Err(());
    }
    let number = |v: &str| v.parse::<u64>().unwrap_or(u64::MAX);
    let start = if left.is_empty() {
        size.saturating_sub(number(right))
    } else {
        number(left)
    };
    let end = if !left.is_empty() && !right.is_empty() {
        number(right).min(size.saturating_sub(1))
    } else {
        size.saturating_sub(1)
    };
    if size == 0 || start > end || start >= size {
        return Err(());
    }
    Ok(Some((start, end)))
}

#[allow(clippy::too_many_arguments)]
async fn objects(
    db: &Database,
    mut store: BackupStore,
    target: &Target,
    principal: &Principal,
    device: Uuid,
    path: &str,
    method: &Method,
    create: bool,
    headers: &HeaderMap,
    body: Body,
    max: u64,
) -> Result<Response, ApiError> {
    let key = format!("backups/{}/{device}/{path}", principal.user);
    if matches!(*method, Method::POST | Method::DELETE) {
        store
            .fence(device, principal.user, principal.recovery)
            .await?;
    }
    if create {
        store.commit().await?;
        return Ok(StatusCode::OK.into_response());
    }
    let kind = path.trim_end_matches('/');
    if *method == Method::GET && KINDS.contains(&kind) {
        let rows = store.listing(device, kind).await?;
        store.commit().await?;
        let v2 = headers
            .get("accept")
            .and_then(|v| v.to_str().ok())
            .is_some_and(|v| v.contains("application/vnd.x.restic.rest.v2"));
        let (content, media) = if v2 {
            (
                json!(
                    rows.iter()
                        .map(|(name, size)| json!({"name": name, "size": size}))
                        .collect::<Vec<_>>()
                ),
                "application/vnd.x.restic.rest.v2",
            )
        } else {
            (
                json!(rows.iter().map(|(name, _)| name).collect::<Vec<_>>()),
                "application/vnd.x.restic.rest.v1",
            )
        };
        return Ok(([("content-type", media)], content.to_string()).into_response());
    }
    if path != "config"
        && !path
            .split_once('/')
            .is_some_and(|(k, id)| KINDS.contains(&k) && hex64(id))
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Ungültiger Sicherungsblock.",
        ));
    }
    let existing = store.existing(device, path).await?;
    if *method == Method::POST {
        if existing.is_some() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Sicherungsblöcke dürfen nicht überschrieben werden.",
            ));
        }
        let mut file =
            tokio::fs::File::from_std(tempfile::tempfile().map_err(crate::file_write::io_error)?);
        let mut hash = Sha256::new();
        let mut size = 0_u64;
        let mut stream = body.into_data_stream();
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| crate::api::invalid())?;
            size += chunk.len() as u64;
            if size > max {
                return Err(LIMIT);
            }
            hash.update(&chunk);
            file.write_all(&chunk)
                .await
                .map_err(crate::file_write::io_error)?;
        }
        file.flush().await.map_err(crate::file_write::io_error)?;
        let digest: String = hash.finalize().iter().map(|b| format!("{b:02x}")).collect();
        // sum under the repository lock; cache usage if large repositories make this costly.
        if (store.used(device).await? as u64).saturating_add(size) > quota()? as u64 {
            return Err(ApiError(
                StatusCode::INSUFFICIENT_STORAGE,
                "Speicherlimit der Sicherung erreicht.",
            ));
        }
        db.put_backup_object(&target.id, &key, file.into_std().await)
            .await?;
        store.record(device, path, size as i64, &digest).await?;
        store.commit().await?;
        return Ok(StatusCode::OK.into_response());
    }
    let Some((size, sha256)) = existing else {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Sicherungsblock nicht gefunden.",
        ));
    };
    if *method == Method::DELETE {
        if !path.starts_with("locks/") {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Sicherungen sind gegen Löschen geschützt.",
            ));
        }
        remove(target, &key).await?;
        store.forget(device, path, &target.id, &key).await?;
        store.commit().await?;
        return Ok(StatusCode::OK.into_response());
    }
    let header = store.header(&target.id, &key).await?;
    store.commit().await?;
    let size = size as u64;
    if *method == Method::HEAD {
        return Response::builder()
            .header("content-length", size)
            .header("accept-ranges", "bytes")
            .body(Body::empty())
            .map_err(|_| UNAVAILABLE);
    }
    let raw = headers
        .get("range")
        .and_then(|v| v.to_str().ok())
        .filter(|v| !v.is_empty());
    let requested = match range(raw, size) {
        Ok(requested) => requested,
        Err(()) => {
            let mut response = ApiError(
                StatusCode::RANGE_NOT_SATISFIABLE,
                "Ungültiger Byte-Bereich.",
            )
            .into_response();
            if let Ok(value) = HeaderValue::from_str(&format!("bytes */{size}")) {
                response.headers_mut().insert("content-range", value);
            }
            return Ok(response);
        }
    };
    let (start, end) = requested.unwrap_or((0, size.saturating_sub(1)));
    let length = if size == 0 { 0 } else { end - start + 1 };
    let mut response = Response::builder()
        .status(if requested.is_some() {
            StatusCode::PARTIAL_CONTENT
        } else {
            StatusCode::OK
        })
        .header("content-length", length)
        .header("accept-ranges", "bytes");
    if requested.is_some() {
        response = response.header("content-range", format!("bytes {start}-{end}/{size}"));
    }
    let object = Object::open(location(target, key, header), false).await?;
    if object.size != size {
        return Err(crate::file_storage::DAMAGED);
    }
    // A full read also proves the catalogued digest; damaged bytes abort the transfer.
    let verify = requested.is_none().then(Sha256::new);
    let stream = futures_util::stream::unfold(
        (object, start, length, verify, sha256),
        |(mut object, position, remaining, mut verify, expected)| async move {
            if remaining == 0 {
                return None;
            }
            let failed = |object| {
                Some((
                    Err(std::io::Error::other("damaged")),
                    (object, position, 0, None, String::new()),
                ))
            };
            let chunk = match object
                .read(position, remaining.min(128 * 1024) as usize)
                .await
            {
                Ok(chunk) if !chunk.is_empty() => chunk,
                _ => return failed(object),
            };
            let left = remaining - chunk.len() as u64;
            if let Some(hash) = verify.as_mut() {
                hash.update(&chunk);
            }
            // The final chunk is withheld unless the whole object matches its catalogued digest.
            if left == 0
                && let Some(hash) = verify.take()
                && hash
                    .finalize()
                    .iter()
                    .map(|b| format!("{b:02x}"))
                    .collect::<String>()
                    != expected
            {
                return failed(object);
            }
            Some((
                Ok(Bytes::from(chunk)),
                (
                    object,
                    position + (remaining - left),
                    left,
                    verify,
                    expected,
                ),
            ))
        },
    );
    response
        .header("content-type", "application/octet-stream")
        .body(Body::from_stream(stream))
        .map_err(|_| UNAVAILABLE)
}

/// Object deletion is reserved for restic lock files; data objects are append-only.
async fn remove(target: &Target, key: &str) -> Result<(), ApiError> {
    let location = location(target, key.to_owned(), None);
    let config = config(location.config.as_deref())?;
    if location.kind == "s3" {
        let (store, path) = s3_target(&location, &config)?;
        use object_store::ObjectStoreExt;
        return match store.delete(&path).await {
            Ok(()) | Err(object_store::Error::NotFound { .. }) => Ok(()),
            Err(_) => Err(UNAVAILABLE),
        };
    }
    tokio::task::spawn_blocking(move || {
        let (directory, name) = local_target(&location, &config, false, false)?;
        match rustix::fs::unlinkat(&directory, name.as_str(), rustix::fs::AtFlags::empty()) {
            Ok(()) | Err(rustix::io::Errno::NOENT) => Ok(()),
            Err(_) => Err(UNAVAILABLE),
        }
    })
    .await
    .map_err(|_| UNAVAILABLE)?
}
