//! Opaque KDBX versions. Clients authenticate and decrypt; the server stores ciphertext only.
use std::time::Duration;

use axum::{
    Json,
    body::{Body, Bytes},
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Row, types::Json as SqlJson};
use tokio::io::{AsyncReadExt, AsyncSeekExt, AsyncWriteExt};
use tokio_stream::StreamExt;
use uuid::Uuid;

use crate::{
    access::{Database, Device, Error, RequestTransaction, Scope, Session, vault::VaultSlot},
    api::{ApiError, invalid},
    file_storage::{DAMAGED, Object, UNAVAILABLE},
    file_write::io_error,
};

pub(crate) const MAX_FILE: u64 = 64 * 1024 * 1024;
pub(crate) const FIELDS: &str = "id,parent,current,sha256,size,created";
pub(crate) const MISSING: ApiError =
    ApiError(StatusCode::NOT_FOUND, "Tresorfassung nicht gefunden.");
pub(crate) const REUSED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Uploadkennung bereits anders verwendet.",
);
pub(crate) const TAKEN: ApiError = ApiError(StatusCode::CONFLICT, "Uploadkennung nicht verfügbar.");
pub(crate) const FULL: ApiError = ApiError(
    StatusCode::PAYLOAD_TOO_LARGE,
    "Tresorspeicher voll. Frühere Fassungen prüfen und gezielt entfernen.",
);
pub(crate) const CURRENT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Aktuellen Stand nicht als frühere Fassung löschen.",
);
const MOBILE_AREA: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
);
const ADMIN: ApiError = ApiError(StatusCode::FORBIDDEN, "Nur für die Serververwaltung.");

/// Which paired session kinds the existing route allowlists admit besides the plain browser.
#[derive(Clone, Copy)]
pub(crate) struct Clients {
    pub desktop: bool,
    pub mobile: bool,
}
pub(crate) const ALL: Clients = Clients {
    desktop: true,
    mobile: true,
};

pub(crate) fn admit(session: &Session, clients: Clients) -> Result<(), ApiError> {
    match session.device {
        Device::Desktop { .. } if !clients.desktop => Err(Error::FileScope.into()),
        Device::Mobile(_) if !clients.mobile => Err(MOBILE_AREA),
        _ => Ok(()),
    }
}

pub(crate) async fn browser(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    clients: Clients,
) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin(headers, method, Scope::Area("vault_sync")).await?;
    admit(&tx.session, clients)?;
    Ok(tx)
}

/// Re-authenticate after a long body transfer. Rights revoked meanwhile fail like the old commit fence.
pub(crate) async fn reauthorize(
    db: &Database,
    headers: &HeaderMap,
    bridge: bool,
    device: &Device,
) -> Result<RequestTransaction, ApiError> {
    if bridge {
        return db
            .begin_device(headers, "vault_sync")
            .await
            .map_err(|error| match error {
                Error::RevokedDeviceToken | Error::InvalidDeviceToken => {
                    Error::DeviceCapability.into()
                }
                other => other.into(),
            });
    }
    match (browser(db, headers, &Method::POST, ALL).await, device) {
        (Err(ApiError(StatusCode::UNAUTHORIZED, _)), Device::Mobile(_)) => {
            Err(Error::Device.into())
        }
        (Err(ApiError(StatusCode::UNAUTHORIZED, _)), Device::Desktop { .. }) => {
            Err(Error::Desktop.into())
        }
        (other, _) => other,
    }
}

pub(crate) fn uuid(value: &str) -> Result<Uuid, ApiError> {
    Uuid::parse_str(value).map_err(|_| invalid())
}

/// Last value wins, as in the previous query parser; malformed UUIDs are rejected.
pub(crate) fn query(uri: &Uri, name: &str) -> Option<String> {
    form_urlencoded::parse(uri.query().unwrap_or("").as_bytes())
        .filter(|(key, _)| key == name)
        .last()
        .map(|(_, value)| value.into_owned())
}

pub(crate) fn optional_uuid(uri: &Uri, name: &str) -> Result<Option<Uuid>, ApiError> {
    query(uri, name).map(|v| uuid(&v)).transpose()
}

pub(crate) async fn advisory(tx: &mut RequestTransaction, key: String) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(key)
        .execute(tx.connection())
        .await?;
    Ok(())
}

pub(crate) struct Upload {
    pub file: std::fs::File,
    pub size: u64,
    pub sha: String,
    _slot: VaultSlot,
}

/// Bounded temporary ciphertext; one transfer at a time, KDBX4 outer header required.
pub(crate) async fn receive(db: &Database, body: Body) -> Result<Upload, ApiError> {
    db.vault_destination().await?;
    let slot = db.vault_slot().await?;
    let file = tempfile::tempfile().map_err(io_error)?;
    let stats = rustix::fs::fstatvfs(&file).map_err(|_| UNAVAILABLE)?;
    if stats.f_bavail * stats.f_frsize < MAX_FILE * 2 + 8 * 1024 * 1024 {
        return Err(ApiError(
            StatusCode::INSUFFICIENT_STORAGE,
            "Nicht genügend temporärer Speicher für die Tresorübertragung.",
        ));
    }
    let mut output = tokio::fs::File::from_std(file);
    let mut stream = body.into_data_stream();
    let mut digest = Sha256::new();
    let mut size = 0;
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|_| UNAVAILABLE)?;
        size += chunk.len() as u64;
        if size > MAX_FILE {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Maximal 64 MiB pro Tresorfassung.",
            ));
        }
        output.write_all(&chunk).await.map_err(io_error)?;
        digest.update(&chunk);
    }
    output.flush().await.map_err(io_error)?;
    output.rewind().await.map_err(io_error)?;
    let mut prefix = [0; 12];
    if size < 12
        || output.read_exact(&mut prefix).await.is_err()
        || prefix[..8] != [0x03, 0xd9, 0xa2, 0x9a, 0x67, 0xfb, 0x4b, 0xb5]
        || !matches!(prefix[8..], [0, 0, 4, 0] | [1, 0, 4, 0])
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Eine verschlüsselte KDBX4-Datei wird benötigt.",
        ));
    }
    output.rewind().await.map_err(io_error)?;
    Ok(Upload {
        file: output.into_std().await,
        size,
        sha: hex(&digest.finalize()),
        _slot: slot,
    })
}

pub(crate) fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Writes the object under a committed GC marker held by this actor transaction.
/// The caller inserts the referencing row, then `tx.vault_publish` clears the marker.
pub(crate) async fn store(
    db: &Database,
    tx: &mut RequestTransaction,
    file: std::fs::File,
) -> Result<(String, String), ApiError> {
    let target = db.vault_destination().await?;
    let key = format!("vault-{}", Uuid::new_v4().simple());
    db.register_object_publication(&target.id, &key).await?;
    tx.vault_publication_lock(&target.id, &key).await?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
        .execute(tx.connection())
        .await?;
    tokio::time::timeout(
        Duration::from_secs(240),
        db.write_vault_object(&target.id, &key, file),
    )
    .await
    .map_err(|_| UNAVAILABLE)??;
    Ok((target.id, key))
}

/// Re-proves a browser session after object I/O; expiry or revocation meanwhile cannot publish.
pub(crate) async fn refence(
    db: &Database,
    tx: RequestTransaction,
    headers: &HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    let device = match tx.session.device {
        Device::Desktop { .. } => Some(Error::Desktop),
        Device::Mobile(_) => Some(Error::Device),
        Device::Paired(_) => return Ok(tx),
        _ => None,
    };
    db.refresh_browser(tx, headers)
        .await
        .map_err(|error| match (error, device) {
            (Error::Login, Some(device)) => device.into(),
            (error, _) => error.into(),
        })
}

pub(crate) async fn row(
    tx: &mut RequestTransaction,
    sql: String,
    binds: &[Uuid],
) -> Result<Option<Value>, ApiError> {
    let mut query = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql));
    for bind in binds {
        query = query.bind(bind);
    }
    Ok(query.fetch_optional(tx.connection()).await?.map(|v| v.0))
}

fn kdbx(size: i64, body: Body) -> Response {
    (
        [
            ("content-type", "application/octet-stream".to_owned()),
            ("cache-control", "no-store".to_owned()),
            (
                "content-disposition",
                "attachment; filename=\"vault.kdbx\"".to_owned(),
            ),
            ("content-length", size.to_string()),
        ],
        body,
    )
        .into_response()
}

fn object_body(object: Object) -> Body {
    Body::from_stream(futures_util::stream::unfold(
        (object, 0_u64),
        |(mut object, offset)| async move {
            if offset >= object.size {
                return None;
            }
            match object.read(offset, 65536).await {
                Ok(bytes) if !bytes.is_empty() => {
                    let next = offset + bytes.len() as u64;
                    Some((Ok(Bytes::from(bytes)), (object, next)))
                }
                _ => Some((
                    Err(std::io::Error::other("vault object read failed")),
                    (object, u64::MAX),
                )),
            }
        },
    ))
}

/// Streams a version visible to `tx`; `table` and `vault` come from the router, never the client.
pub(crate) async fn download(
    mut tx: RequestTransaction,
    table: &'static str,
    id: Uuid,
    vault: Option<Uuid>,
) -> Result<Response, ApiError> {
    let filter = if vault.is_some() {
        " WHERE id=$1 AND vault_id=$2"
    } else {
        " WHERE id=$1"
    };
    let mut select = sqlx::query(sqlx::AssertSqlSafe(format!(
        "SELECT storage_target,object_key,size FROM {table}{filter}"
    )))
    .bind(id);
    if let Some(vault) = vault {
        select = select.bind(vault);
    }
    let found = select
        .fetch_optional(tx.connection())
        .await?
        .ok_or(MISSING)?;
    let size: i64 = found.try_get("size")?;
    let mut locator: Option<(String, String)> =
        match found.try_get::<Option<String>, _>("storage_target")? {
            Some(target) => Some((target, found.try_get("object_key")?)),
            None => None,
        };
    if locator.is_none() {
        // Keep the legacy row locked while exporting so a concurrent migration cannot clear it.
        let current = sqlx::query(sqlx::AssertSqlSafe(format!(
            "SELECT storage_target,object_key FROM {table} WHERE id=$1 FOR SHARE"
        )))
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
        if let Some(current) = current
            && let Some(target) = current.try_get::<Option<String>, _>("storage_target")?
        {
            locator = Some((target, current.try_get("object_key")?));
        }
    }
    if let Some((target, key)) = locator {
        let location = tx.vault_object(&target, &key).await?;
        tx.commit().await?;
        let object = Object::open(location).await?;
        if object.size != size as u64 {
            return Err(DAMAGED);
        }
        return Ok(kdbx(size, object_body(object)));
    }
    let sql = format!("SELECT substring(data from $1 for 65536) FROM {table} WHERE id=$2");
    let stream = futures_util::stream::unfold((tx, 0_i64), move |(mut tx, offset)| {
        let sql = sqlx::AssertSqlSafe(sql.clone());
        async move {
            if offset >= size {
                return None;
            }
            let chunk: Result<Option<Option<Vec<u8>>>, _> = sqlx::query_scalar(sql)
                .bind(offset as i32 + 1)
                .bind(id)
                .fetch_optional(tx.connection())
                .await;
            match chunk {
                Ok(Some(Some(bytes))) if !bytes.is_empty() => {
                    let next = offset + bytes.len() as i64;
                    Some((Ok(Bytes::from(bytes)), (tx, next)))
                }
                _ => Some((
                    Err(std::io::Error::other("legacy version changed")),
                    (tx, i64::MAX),
                )),
            }
        }
    });
    Ok(kdbx(size, Body::from_stream(stream)))
}

pub(crate) async fn gc(
    tx: &mut RequestTransaction,
    target: Option<String>,
    key: Option<String>,
) -> Result<(), ApiError> {
    if let (Some(target), Some(key)) = (target, key) {
        sqlx::query("INSERT INTO storage_gc(target_id,key) VALUES($1,$2) ON CONFLICT DO NOTHING")
            .bind(target)
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

// Personal versions: `/bridge/vault` (paired device token) and `/api/vault/personal/versions`.

async fn personal(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    bridge: bool,
) -> Result<RequestTransaction, ApiError> {
    if bridge {
        Ok(db.begin_device(headers, "vault_sync").await?)
    } else {
        browser(db, headers, method, ALL).await
    }
}

async fn locked(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    // serialize one personal vault per user; split by vault ID if multi-vault is added.
    let user = tx.session.id;
    advisory(tx, format!("vault:{user}")).await
}

async fn list(db: Database, headers: HeaderMap, bridge: bool) -> Result<Json<Value>, ApiError> {
    let mut tx = personal(&db, &headers, &Method::GET, bridge).await?;
    let values: Vec<SqlJson<Value>> = sqlx::query_scalar(
        sqlx::AssertSqlSafe(format!("SELECT to_jsonb(v) FROM (SELECT {FIELDS} FROM vault_versions ORDER BY created DESC,id LIMIT 200) v")),
    )
    .fetch_all(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(Json(json!(
        values.into_iter().map(|v| v.0).collect::<Vec<_>>()
    )))
}

async fn content(
    db: Database,
    headers: HeaderMap,
    id: String,
    bridge: bool,
) -> Result<Response, ApiError> {
    let tx = personal(&db, &headers, &Method::GET, bridge).await?;
    download(tx, "vault_versions", uuid(&id)?, None).await
}

async fn upload(
    db: Database,
    request: Request,
    id: String,
    bridge: bool,
) -> Result<Json<Value>, ApiError> {
    let (parts, body) = request.into_parts();
    let (headers, uri) = (parts.headers, parts.uri);
    let mut tx = personal(&db, &headers, &Method::POST, bridge).await?;
    let device = std::mem::replace(&mut tx.session.device, Device::Browser);
    drop(tx);
    let id = uuid(&id)?;
    let expected = optional_uuid(&uri, "expected")?;
    let source = match (
        optional_uuid(&uri, "from_message")?,
        optional_uuid(&uri, "entry")?,
    ) {
        (None, None) => None,
        (Some(message), Some(entry)) if !bridge && device == Device::Browser => {
            Some((message, entry))
        }
        _ => return Err(invalid()),
    };
    let upload = receive(&db, body).await?;
    let mut tx = reauthorize(&db, &headers, bridge, &device).await?;
    locked(&mut tx).await?;
    let select = format!("SELECT to_jsonb(v) FROM (SELECT {FIELDS} FROM vault_versions WHERE ");
    let head = row(&mut tx, format!("{select}current) v"), &[]).await?;
    if let Some(old) = row(&mut tx, format!("{select}id=$1) v"), &[id]).await? {
        if old["sha256"] != json!(upload.sha) || old["parent"] != json!(expected) {
            return Err(REUSED);
        }
        tx.commit().await?;
        return Ok(Json(
            json!({"applied": old["current"], "version": old, "head": head}),
        ));
    }
    let quota =
        sqlx::query("SELECT count(*) n,coalesce(sum(size),0)::bigint size FROM vault_versions")
            .fetch_one(tx.connection())
            .await?;
    if quota.try_get::<i64, _>("n")? >= 200
        || quota.try_get::<i64, _>("size")? as u64 + upload.size > 512 * 1024 * 1024
    {
        return Err(FULL);
    }
    let applied = expected.map(|v| json!(v)).unwrap_or(Value::Null)
        == head.as_ref().map_or(Value::Null, |h| h["id"].clone());
    let (target, key) = store(&db, &mut tx, upload.file).await?;
    let mut tx = refence(&db, tx, &headers).await?;
    if applied {
        sqlx::query("UPDATE vault_versions SET current=false WHERE current")
            .execute(tx.connection())
            .await?;
    }
    let inserted: Option<SqlJson<Value>> = sqlx::query_scalar(
        sqlx::AssertSqlSafe(format!("WITH v AS (INSERT INTO vault_versions(id,user_id,parent,current,sha256,storage_target,object_key,size) VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT(id) DO NOTHING RETURNING {FIELDS}) SELECT to_jsonb(v) FROM v")),
    )
    .bind(id).bind(tx.session.id).bind(expected).bind(applied).bind(&upload.sha)
    .bind(&target).bind(&key).bind(upload.size as i64)
    .fetch_optional(tx.connection()).await?;
    let version = inserted.ok_or(TAKEN)?.0;
    if let Some((message, entry)) = source.filter(|_| applied) {
        crate::chat_links::record(&mut tx, message, "vault_entry", entry).await?;
    }
    tx.vault_publish(&target, &key).await?;
    tx.commit().await?;
    let head = if applied {
        version.clone()
    } else {
        head.unwrap_or(Value::Null)
    };
    Ok(Json(
        json!({"version": version, "head": head, "applied": applied}),
    ))
}

async fn remove(
    db: Database,
    headers: HeaderMap,
    id: String,
    bridge: bool,
) -> Result<Json<Value>, ApiError> {
    let mut tx = personal(&db, &headers, &Method::DELETE, bridge).await?;
    let id = uuid(&id)?;
    locked(&mut tx).await?;
    let found =
        sqlx::query("SELECT current,storage_target,object_key FROM vault_versions WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(MISSING)?;
    if found.try_get::<bool, _>("current")? {
        return Err(CURRENT);
    }
    gc(
        &mut tx,
        found.try_get("storage_target")?,
        found.try_get("object_key")?,
    )
    .await?;
    sqlx::query("DELETE FROM vault_versions WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

pub(crate) async fn bridge_list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    list(db, headers, true).await
}
pub(crate) async fn browser_list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    list(db, headers, false).await
}
pub(crate) async fn bridge_content(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    content(db, headers, id, true).await
}
pub(crate) async fn browser_content(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    content(db, headers, id, false).await
}
pub(crate) async fn bridge_upload(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    upload(db, request, id, true).await
}
pub(crate) async fn browser_upload(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    upload(db, request, id, false).await
}
pub(crate) async fn bridge_remove(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    remove(db, headers, id, true).await
}
pub(crate) async fn browser_remove(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    remove(db, headers, id, false).await
}

// `/api/vault/storage`: destination readiness and the explicit, verified legacy migration.

pub(crate) async fn status(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = browser(&db, &headers, &Method::GET, ALL).await?;
    let legacy: i64 = sqlx::query_scalar("SELECT (SELECT count(*) FROM vault_versions WHERE data IS NOT NULL)+(SELECT count(*) FROM shared_vault_versions WHERE data IS NOT NULL)")
        .fetch_one(tx.connection()).await?;
    let admin = tx.session.admin;
    tx.commit().await?;
    let ready = async {
        let target = db.vault_destination().await?;
        let state = db.vault_capacity(&target).await?;
        let one = db.vault_beside_files(&target).await?;
        Ok::<_, ApiError>((target.name, state, one))
    };
    Ok(Json(match ready.await {
        Ok((name, state, one_storage)) => {
            json!({"ready": state != "full", "configured": true, "state": state, "name": name, "legacy": legacy, "admin": admin, "one_storage": one_storage})
        }
        Err(ApiError(_, message)) => {
            json!({"ready": false, "configured": false, "state": "setup", "message": message, "legacy": legacy, "admin": admin})
        }
    }))
}

async fn administrator(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<(), ApiError> {
    let tx = browser(
        db,
        headers,
        method,
        Clients {
            desktop: false,
            mobile: false,
        },
    )
    .await?;
    if !tx.session.admin {
        return Err(ADMIN);
    }
    tx.commit().await?;
    Ok(())
}

pub(crate) async fn migrate(
    State(db): State<Database>,
    Path((kind, id)): Path<(String, String)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    administrator(&db, &headers, &Method::POST).await?;
    let id = uuid(&id)?;
    let table = match kind.as_str() {
        "personal" => "vault_versions",
        "shared" => "shared_vault_versions",
        _ => return Err(MISSING),
    };
    let target = db.vault_destination().await?;
    let mut admin = db.vault_admin().await?;
    let locked: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(86249061)")
        .fetch_one(&mut *admin)
        .await?;
    if !locked {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Eine Tresorübertragung läuft bereits. Bitte erneut versuchen.",
        ));
    }
    let record = sqlx::query(sqlx::AssertSqlSafe(format!(
        "SELECT size,sha256,storage_target FROM {table} WHERE id=$1 FOR UPDATE"
    )))
    .bind(id)
    .fetch_optional(&mut *admin)
    .await?
    .ok_or(MISSING)?;
    if record
        .try_get::<Option<String>, _>("storage_target")?
        .is_some()
    {
        return Ok(Json(json!({"ok": true, "already": true})));
    }
    let size: i64 = record.try_get("size")?;
    let sha: String = record.try_get("sha256")?;
    let file = tempfile::tempfile().map_err(io_error)?;
    let stats = rustix::fs::fstatvfs(&file).map_err(|_| UNAVAILABLE)?;
    if stats.f_bavail * stats.f_frsize < size as u64 * 2 + 8 * 1024 * 1024 {
        return Err(ApiError(
            StatusCode::INSUFFICIENT_STORAGE,
            "Nicht genügend temporärer Speicher für die Tresorübertragung.",
        ));
    }
    let mut output = tokio::fs::File::from_std(file);
    let mut digest = Sha256::new();
    let sql = format!("SELECT substring(data from $1 for 65536) FROM {table} WHERE id=$2");
    let mut offset = 0;
    while offset < size {
        let piece: Option<Vec<u8>> = sqlx::query_scalar(sqlx::AssertSqlSafe(sql.clone()))
            .bind(offset as i32 + 1)
            .bind(id)
            .fetch_one(&mut *admin)
            .await?;
        let piece = piece.filter(|p| !p.is_empty()).ok_or(DAMAGED)?;
        output.write_all(&piece).await.map_err(io_error)?;
        digest.update(&piece);
        offset += piece.len() as i64;
    }
    output.flush().await.map_err(io_error)?;
    if hex(&digest.finalize()) != sha {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Quellfassung beschädigt. Keine Daten entfernt.",
        ));
    }
    let key = format!("vault-migrate-{id}");
    db.write_vault_object(&target.id, &key, output.into_std().await)
        .await?;
    let location = crate::access::vault::vault_location(&mut admin, &target.id, &key).await?;
    if object_digest(Object::open(location).await?).await? != sha {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Übertragung nicht bestätigt. Quellfassung bleibt erhalten.",
        ));
    }
    sqlx::query(sqlx::AssertSqlSafe(format!(
        "UPDATE {table} SET storage_target=$1,object_key=$2,data=NULL WHERE id=$3"
    )))
    .bind(&target.id)
    .bind(&key)
    .bind(id)
    .execute(&mut *admin)
    .await?;
    admin.commit().await?;
    Ok(Json(json!({"ok": true})))
}

pub(crate) async fn object_digest(mut object: Object) -> Result<String, ApiError> {
    let mut digest = Sha256::new();
    let mut offset = 0;
    while offset < object.size {
        let bytes = object.read(offset, 65536).await?;
        if bytes.is_empty() {
            return Err(DAMAGED);
        }
        offset += bytes.len() as u64;
        digest.update(&bytes);
    }
    Ok(hex(&digest.finalize()))
}

pub(crate) async fn migration(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    administrator(&db, &headers, &Method::GET).await?;
    let mut admin = db.vault_admin().await?;
    let mut result = Vec::new();
    for (kind, table) in [
        ("personal", "vault_versions"),
        ("shared", "shared_vault_versions"),
    ] {
        let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
            sqlx::AssertSqlSafe(format!("SELECT jsonb_build_object('kind',$1::text,'id',id,'size',size,'created',created) FROM {table} WHERE data IS NOT NULL ORDER BY created LIMIT 200")),
        )
        .bind(kind)
        .fetch_all(&mut *admin)
        .await?;
        result.extend(rows.into_iter().map(|v| v.0));
    }
    admin.rollback().await?;
    Ok(Json(json!(result)))
}
