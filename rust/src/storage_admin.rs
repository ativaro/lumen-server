//! vault2: pinned storage placement for administrators. External locations are
//! deployment-allowlisted; a check writes one probe object and never falls back locally.
use crate::held::Watched as _;
use std::{env, os::fd::OwnedFd, time::Duration};

use axum::{
    Json,
    body::Bytes,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use object_store::{ObjectStore, ObjectStoreExt, PutMode, PutOptions};
use ring::rand::{SecureRandom, SystemRandom};
use rustix::fs::{AtFlags, Mode, OFlags};
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{PgConnection, Row, types::Json as SqlJson};
use uuid::Uuid;

use crate::{
    access::Database,
    api::{ApiError, invalid},
    file_storage::{
        Location, NO_BUDGET, Object, UNAVAILABLE, config, encrypt_config, in_s3, local_target,
        s3_target,
    },
};

const MISSING: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Speicherziel nicht verfügbar.",
);
const NOT_DEDICATED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Bitte zuerst zusätzlichen geprüften Speicher einrichten.",
);
const NAME: ApiError = ApiError(StatusCode::BAD_REQUEST, "Ein Name ist erforderlich.");
const S3_ONLY: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Nur S3-Ziele verwenden diese Zugangsschlüssel.",
);
const ROOT: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Dieses Verzeichnis ist nicht für Lumen freigegeben.",
);
/// Python's `OSError` text; SDK and transport failures keep the longer `UNAVAILABLE` text.
const OS_UNAVAILABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Speicherziel nicht erreichbar oder nicht beschreibbar.",
);
const FILE_MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Datei nicht erreichbar.");

struct Target {
    id: String,
    kind: String,
    checked: bool,
    cipher: String,
    config: Value,
    budget: i64,
    reserve_bytes: i64,
    reserve_percent: i32,
}

impl Target {
    fn location(&self, key: &str) -> Location {
        Location {
            target: self.id.clone(),
            kind: self.kind.clone(),
            checked: self.checked,
            config: Some(self.cipher.clone()),
            key: key.to_owned(),
            header: None,
        }
    }
}

async fn admin(
    db: &Database,
    headers: &HeaderMap,
    method: Method,
) -> Result<sqlx::Transaction<'static, sqlx::Postgres>, ApiError> {
    let proof = crate::backups_admin::admin(db, headers, &method).await?;
    db.storage_admin(proof).await
}

fn body<T: DeserializeOwned>(raw: &Bytes) -> Result<T, ApiError> {
    serde_json::from_slice(raw).map_err(|_| invalid())
}

fn length(value: &str, min: usize, max: usize) -> Result<(), ApiError> {
    let count = value.chars().count();
    if count < min || count > max {
        return Err(invalid());
    }
    Ok(())
}

/// `LUMEN_STORAGE_ROOTS` in its configured order (Python keeps dict order).
pub(crate) fn roots() -> Result<Vec<(String, Value)>, ApiError> {
    struct Ordered(Vec<(String, Value)>);
    impl<'de> Deserialize<'de> for Ordered {
        fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
            struct Visit;
            impl<'de> serde::de::Visitor<'de> for Visit {
                type Value = Ordered;
                fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                    f.write_str("an object")
                }
                fn visit_map<A: serde::de::MapAccess<'de>>(
                    self,
                    mut map: A,
                ) -> Result<Ordered, A::Error> {
                    let mut rows: Vec<(String, Value)> = Vec::new();
                    while let Some((key, value)) = map.next_entry::<String, Value>()? {
                        rows.retain(|(k, _)| *k != key);
                        rows.push((key, value));
                    }
                    Ok(Ordered(rows))
                }
            }
            d.deserialize_map(Visit)
        }
    }
    let raw = env::var("LUMEN_STORAGE_ROOTS")
        .ok()
        .filter(|v| !v.is_empty())
        .unwrap_or_else(|| "{}".into());
    Ok(serde_json::from_str::<Ordered>(&raw)
        .map_err(|_| UNAVAILABLE)?
        .0)
}

pub(crate) fn origins() -> Vec<String> {
    env::var("LUMEN_STORAGE_S3_ORIGINS")
        .unwrap_or_default()
        .split(',')
        .map(|s| s.trim().trim_end_matches('/'))
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .collect()
}

pub(crate) fn external_only() -> bool {
    env::var("LUMEN_EXTERNAL_CONTENT_ONLY").as_deref() == Ok("true")
}

async fn target(tx: &mut PgConnection, id: &str) -> Result<Target, ApiError> {
    let row = sqlx::query("SELECT id,kind,checked_at IS NOT NULL AS checked,config_cipher,budget_bytes,reserve_bytes,reserve_percent FROM storage_targets WHERE id=$1")
        .bind(id)
        .fetch_optional(tx)
        .await?
        .ok_or(MISSING)?;
    let cipher: String = row.try_get("config_cipher")?;
    Ok(Target {
        config: config(Some(&cipher))?,
        cipher,
        id: row.try_get("id")?,
        kind: row.try_get("kind")?,
        checked: row.try_get("checked")?,
        budget: row.try_get("budget_bytes")?,
        reserve_bytes: row.try_get("reserve_bytes")?,
        reserve_percent: row.try_get("reserve_percent")?,
    })
}

async fn blocking<T: Send + 'static>(
    work: impl FnOnce() -> Result<T, ApiError> + Send + 'static,
) -> Result<T, ApiError> {
    tokio::task::spawn_blocking(work)
        .await
        .map_err(|_| UNAVAILABLE)?
}

/// A checked filesystem or S3 destination on a different volume than the server data.
async fn dedicated(row: &Target) -> Result<(), ApiError> {
    if !matches!(row.kind.as_str(), "filesystem" | "s3")
        || !row.checked
        || row.config["held"] == true
    {
        return Err(NOT_DEDICATED);
    }
    if row.kind == "filesystem" {
        let (location, cfg) = (row.location("probe"), row.config.clone());
        blocking(move || local_target(&location, &cfg, true, true).map(|_| ())).await?;
    }
    Ok(())
}

async fn capacity(tx: &mut PgConnection, row: &Target) -> Result<Value, ApiError> {
    let used: i64 = sqlx::query_scalar("SELECT coalesce(sum(size + CASE WHEN header IS NULL THEN 0 ELSE 48+16*greatest(1,(size+65535)/65536) END),0)::bigint FROM storage_objects WHERE target_id=$1")
        .bind(&row.id)
        .fetch_one(tx)
        .await?;
    let mut state = "ok";
    let mut result = json!({"used": used, "budget": row.budget, "free": null, "total": null,
        "reserve": null, "dedicated": dedicated(row).await.is_ok()});
    if row.kind != "rest" && !in_s3(&row.kind, &row.config) {
        let (location, cfg) = (row.location("probe"), row.config.clone());
        let (free, total) = blocking(move || {
            let (dir, _) = local_target(&location, &cfg, false, true).map_err(os_text)?;
            let stats = rustix::fs::fstatvfs(&dir).map_err(|_| OS_UNAVAILABLE)?;
            Ok((
                stats.f_bavail * stats.f_frsize,
                stats.f_blocks * stats.f_frsize,
            ))
        })
        .await?;
        let reserve = crate::file_storage::free_floor(
            total,
            row.reserve_bytes.max(0) as u64,
            row.reserve_percent.max(0) as u64,
        );
        result["free"] = json!(free);
        result["total"] = json!(total);
        result["reserve"] = json!(reserve);
        if free <= reserve {
            state = "full";
        } else if free < total / 5 {
            state = "warning";
        }
    }
    if used >= row.budget {
        state = "full";
    } else if used as f64 >= row.budget as f64 * 0.8 && state != "full" {
        state = "warning";
    }
    if row.kind == "rest" {
        state = "legacy";
    }
    result["state"] = json!(state);
    Ok(result)
}

fn os_text(error: ApiError) -> ApiError {
    if error.1 == UNAVAILABLE.1 {
        OS_UNAVAILABLE
    } else {
        error
    }
}

fn os_error(error: rustix::io::Errno) -> ApiError {
    if matches!(error, rustix::io::Errno::NOSPC | rustix::io::Errno::DQUOT) {
        ApiError(
            StatusCode::INSUFFICIENT_STORAGE,
            "Der Zielspeicher ist voll. Es wurde keine Datei ersetzt.",
        )
    } else {
        OS_UNAVAILABLE
    }
}

/// Create-once like the object writer: temporary file, fsync, hard link. `false` = name existed.
fn create_once(dir: &OwnedFd, name: &str, content: &[u8]) -> Result<bool, ApiError> {
    use std::io::Write;
    let temporary = format!(".upload-{}", Uuid::new_v4().simple());
    let fd = rustix::fs::openat(
        dir,
        temporary.as_str(),
        OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )
    .map_err(os_error)?;
    let result = (|| {
        let mut file = std::fs::File::from(fd);
        file.write_all(content)
            .and_then(|_| file.sync_all())
            .map_err(|e| {
                os_error(rustix::io::Errno::from_io_error(&e).unwrap_or(rustix::io::Errno::IO))
            })?;
        match rustix::fs::linkat(dir, temporary.as_str(), dir, name, AtFlags::empty()) {
            Ok(()) => {
                rustix::fs::fsync(dir).map_err(os_error)?;
                Ok(true)
            }
            Err(rustix::io::Errno::EXIST) => Ok(false),
            Err(error) => Err(os_error(error)),
        }
    })();
    let _ = rustix::fs::unlinkat(dir, temporary.as_str(), AtFlags::empty());
    result
}

fn probe_local(location: Location, cfg: Value, content: [u8; 32]) -> Result<(), ApiError> {
    use std::io::Read;
    let (dir, name) = local_target(&location, &cfg, false, true).map_err(os_text)?;
    create_once(&dir, &name, &content)?;
    let result = (|| {
        let fd = rustix::fs::openat(
            &dir,
            name.as_str(),
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .map_err(|e| {
            if matches!(e, rustix::io::Errno::NOENT | rustix::io::Errno::LOOP) {
                FILE_MISSING
            } else {
                os_error(e)
            }
        })?;
        let mut read = Vec::new();
        std::fs::File::from(fd)
            .take(33)
            .read_to_end(&mut read)
            .map_err(|_| OS_UNAVAILABLE)?;
        if read != content {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Speicherprüfung hat abweichende Daten gelesen.",
            ));
        }
        if create_once(&dir, &name, b"different")? {
            return Err(OVERWRITE);
        }
        Ok(())
    })();
    match rustix::fs::unlinkat(&dir, name.as_str(), AtFlags::empty()) {
        Ok(()) | Err(rustix::io::Errno::NOENT) => result,
        Err(error) => result.and(Err(os_error(error))),
    }
}

const OVERWRITE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Das Ziel unterstützt keinen sicheren Schutz vor Überschreiben.",
);

async fn probe_s3(location: &Location, cfg: &Value, content: [u8; 32]) -> Result<(), ApiError> {
    let (store, path) = s3_target(location, cfg)?;
    probe_object(store, path, content, true)
        .await
        .map_err(|(error, _)| error)
}

/// What a failed request says for sure about a store; empty where it says nothing certain.
fn cause(error: &object_store::Error) -> &'static str {
    use object_store::client::{HttpError, HttpErrorKind};
    if matches!(
        error,
        object_store::Error::PermissionDenied { .. } | object_store::Error::Unauthenticated { .. }
    ) {
        return "denied";
    }
    let mut source = std::error::Error::source(error);
    while let Some(below) = source {
        if let Some(http) = below.downcast_ref::<HttpError>()
            && matches!(http.kind(), HttpErrorKind::Connect | HttpErrorKind::Timeout)
        {
            return "unreachable";
        }
        source = below.source();
    }
    ""
}

/// Tries a backup target as restic will use it. A failure comes with its `cause`.
pub(crate) async fn probe_backup(target: &Value) -> Result<(), &'static str> {
    let name = format!("lumen-check-{}", Uuid::new_v4().simple());
    let cfg = json!({"endpoint":target["endpoint"],"region":target["region"],"bucket":target["bucket"],
        "access_key":target["access"],"secret_key":target["secret"]});
    let (store, path) =
        crate::file_storage::s3_object(&cfg, &[target["prefix"].as_str().ok_or("")?, &name])
            .map_err(|_| "")?;
    let mut content = [0; 32];
    SystemRandom::new().fill(&mut content).map_err(|_| "")?;
    // restic writes without conditions: a backup target need not refuse an overwrite.
    probe_object(store, path, content, false)
        .await
        .map_err(|(_, cause)| cause)
}

async fn probe_object(
    store: object_store::aws::AmazonS3,
    path: object_store::path::Path,
    content: [u8; 32],
    guarded: bool,
) -> Result<(), (ApiError, &'static str)> {
    let failed = |error: object_store::Error| (UNAVAILABLE, cause(&error));
    let create = PutOptions {
        mode: if guarded {
            PutMode::Create
        } else {
            PutMode::Overwrite
        },
        ..Default::default()
    };
    store
        .put_opts(&path, content.to_vec().into(), create.clone())
        .await
        .map_err(failed)?;
    let result = async {
        let read = store
            .get(&path)
            .await
            .map_err(|e| {
                if matches!(e, object_store::Error::NotFound { .. }) {
                    (FILE_MISSING, "")
                } else {
                    failed(e)
                }
            })?
            .bytes()
            .await
            .map_err(failed)?;
        if read.len() > 33 || read.as_ref() != content {
            let other = ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Speicherprüfung hat abweichende Daten gelesen.",
            );
            return Err((other, ""));
        }
        if !guarded {
            return Ok(());
        }
        match store
            .put_opts(&path, b"different".to_vec().into(), create)
            .await
        {
            Err(
                object_store::Error::AlreadyExists { .. }
                | object_store::Error::Precondition { .. },
            ) => Ok(()),
            Err(e) => Err(failed(e)),
            Ok(_) => Err((OVERWRITE, "")),
        }
    }
    .await;
    let deleted = store.delete(&path).await.map_err(failed);
    let tried = result.and(deleted);
    if guarded || tried.is_err() {
        return tried;
    }
    // restic's clean-up strikes only what the storage says it has no more. Without that answer space is never freed.
    match store.get(&path).await {
        Err(object_store::Error::NotFound { .. }) => Ok(()),
        // Still there, or denied where it should be gone. Anything else says nothing about deleted files.
        Ok(_) | Err(object_store::Error::PermissionDenied { .. }) => {
            Err((UNAVAILABLE, "unconfirmed"))
        }
        Err(error) => Err(failed(error)),
    }
}

async fn probe_rest() -> Result<(), ApiError> {
    // A missing repository config is the read-only REST probe. GET / is unsupported.
    let base = env::var("LUMEN_REST_URL").unwrap_or_else(|_| "http://127.0.0.1:18673".into());
    let url = format!(
        "{}/lumen-check-{}/config",
        base.trim_end_matches('/'),
        Uuid::new_v4().simple()
    );
    let response = crate::file_storage::connector()?
        .0
        .get(url)
        .timeout(Duration::from_secs(5))
        .watched()
        .send()
        .await
        .map_err(|_| UNAVAILABLE)?;
    if response.status() != StatusCode::NOT_FOUND {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Der Sicherungsdienst hat keine gültige Antwort geliefert.",
        ));
    }
    Ok(())
}

/// Write, read back, refuse an overwrite and delete one random probe object.
async fn probe(id: &str, kind: &str, cfg: &Value) -> Result<(), ApiError> {
    if kind == "rest" {
        return probe_rest().await;
    }
    let mut content = [0_u8; 32];
    SystemRandom::new()
        .fill(&mut content)
        .map_err(|_| UNAVAILABLE)?;
    let location = Location {
        target: id.to_owned(),
        kind: kind.to_owned(),
        checked: false,
        config: None,
        key: format!("probe-{}", Uuid::new_v4().simple()),
        header: None,
    };
    if in_s3(kind, cfg) {
        return probe_s3(&location, cfg, content).await;
    }
    let cfg = cfg.clone();
    blocking(move || probe_local(location, cfg, content)).await
}

pub async fn settings(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = admin(&db, &headers, Method::GET).await?;
    let SqlJson(mut targets): SqlJson<Value> = sqlx::query_scalar("SELECT coalesce(jsonb_agg(to_jsonb(q)-'created' ORDER BY q.created,q.id),'[]') FROM (SELECT t.id,t.name,t.kind,t.checked_at,t.budget_bytes,t.reserve_bytes,t.reserve_percent,t.encryption_enabled,t.created,t.config_cipher LIKE 'held:%' AS held,(SELECT count(*) FROM files f WHERE f.storage_target=t.id) AS files,(SELECT count(*) FROM devices d WHERE d.backup_target=t.id AND (t.kind<>'rest' OR d.last_backup IS NOT NULL OR EXISTS(SELECT 1 FROM backup_snapshots s WHERE s.device_id=d.id))) AS devices FROM storage_targets t) q")
        .fetch_one(&mut *tx)
        .await?;
    let SqlJson(classes): SqlJson<Value> = sqlx::query_scalar(
        "SELECT coalesce(jsonb_object_agg(name,target_id),'{}') FROM storage_classes",
    )
    .fetch_one(&mut *tx)
    .await?;
    for row in targets.as_array_mut().into_iter().flatten() {
        let id = row["id"].as_str().unwrap_or_default().to_owned();
        let measured = match target(&mut tx, &id).await {
            Ok(found) => capacity(&mut tx, &found).await,
            Err(error) => Err(error),
        };
        row["capacity"] =
            measured.unwrap_or_else(|_| json!({"state": "unavailable", "dedicated": false}));
    }
    tx.rollback().await?;
    let roots: Vec<Value> = roots()?
        .into_iter()
        .map(
            |(id, root)| json!({"name": root.get("title").cloned().unwrap_or(json!(id)), "id": id}),
        )
        .collect();
    Ok(Json(json!({
        "targets": targets,
        "classes": classes,
        "roots": roots,
        "origins": origins(),
        "external_only": external_only(),
    })))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct NewTarget {
    name: String,
    kind: String,
    #[serde(default)]
    root: String,
    #[serde(default)]
    endpoint: String,
    #[serde(default)]
    bucket: String,
    #[serde(default)]
    prefix: String,
    #[serde(default = "region")]
    region: String,
    #[serde(default)]
    access_key: String,
    #[serde(default)]
    secret_key: String,
}

fn region() -> String {
    "us-east-1".into()
}

fn bucket(value: &str) -> bool {
    let bytes = value.as_bytes();
    let edge = |b: &u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    (3..=63).contains(&bytes.len())
        && edge(&bytes[0])
        && edge(&bytes[bytes.len() - 1])
        && bytes.iter().all(|b| edge(b) || matches!(b, b'.' | b'-'))
}

/// `urlsplit` gives no path, query, fragment or user info and a non-empty host.
fn bare_origin(value: &str) -> bool {
    let Some((scheme, rest)) = value.split_once("://") else {
        return false;
    };
    let host = match rest.strip_prefix('[') {
        Some(inner) => inner.split(']').next().unwrap_or(""),
        None => rest.split(':').next().unwrap_or(""),
    };
    matches!(scheme, "http" | "https") && !rest.contains(['/', '?', '#', '@']) && !host.is_empty()
}

fn encrypted(cfg: &Value) -> Result<String, ApiError> {
    let raw = zeroize::Zeroizing::new(serde_json::to_vec(cfg).map_err(|_| invalid())?);
    encrypt_config(&raw)
}

pub async fn create(
    State(db): State<Database>,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>, ApiError> {
    drop(admin(&db, &headers, Method::POST).await?);
    let body: NewTarget = self::body(&raw)?;
    length(&body.name, 1, 80)?;
    length(&body.root, 0, 80)?;
    length(&body.endpoint, 0, 500)?;
    length(&body.bucket, 0, 63)?;
    length(&body.prefix, 0, 120)?;
    length(&body.region, 1, 80)?;
    length(&body.access_key, 0, 256)?;
    length(&body.secret_key, 0, 512)?;
    if !matches!(body.kind.as_str(), "filesystem" | "s3")
        || !body
            .prefix
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'/' | b'_' | b'-'))
    {
        return Err(invalid());
    }
    let cfg = if body.kind == "filesystem" {
        if !roots()?.iter().any(|(id, _)| *id == body.root) {
            return Err(ROOT);
        }
        json!({"root": body.root})
    } else {
        if !origins().contains(&body.endpoint) || !bare_origin(&body.endpoint) {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Eine freigegebene S3-Adresse ohne Pfad ist erforderlich.",
            ));
        }
        if !bucket(&body.bucket) || body.access_key.is_empty() || body.secret_key.is_empty() {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Bucket und beide Zugangsschlüssel sind erforderlich.",
            ));
        }
        json!({"root": body.root, "endpoint": body.endpoint, "bucket": body.bucket,
            "prefix": body.prefix, "region": body.region,
            "access_key": body.access_key.as_str(), "secret_key": body.secret_key.as_str()})
    };
    let name = body.name.trim();
    if name.is_empty() {
        return Err(NAME);
    }
    let id = Uuid::new_v4().to_string();
    probe(&id, &body.kind, &cfg).await?;
    let mut tx = admin(&db, &headers, Method::POST).await?;
    sqlx::query("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,budget_bytes) VALUES ($1,$2,$3,$4,now(),$5)")
        .bind(&id)
        .bind(name)
        .bind(&body.kind)
        .bind(encrypted(&cfg)?)
        // Foreign storage can cost money: it starts with 100 GiB. A mounted folder starts without a budget.
        .bind(if body.kind == "s3" { 100 << 30 } else { NO_BUDGET })
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"id": id})))
}

async fn loaded(
    db: &Database,
    headers: &HeaderMap,
    method: Method,
    id: &str,
) -> Result<Target, ApiError> {
    let mut tx = admin(db, headers, method).await?;
    let row = target(&mut tx, id).await?;
    tx.rollback().await?;
    Ok(row)
}

async fn update(
    db: &Database,
    headers: &HeaderMap,
    method: Method,
    statement: sqlx::query::Query<'_, sqlx::Postgres, sqlx::postgres::PgArguments>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = admin(db, headers, method).await?;
    statement.execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

pub async fn check(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let row = loaded(&db, &headers, Method::POST, &id).await?;
    probe(&row.id, &row.kind, &row.config).await?;
    let statement =
        sqlx::query("UPDATE storage_targets SET checked_at=now() WHERE id=$1").bind(&id);
    update(&db, &headers, Method::POST, statement).await
}

#[derive(Deserialize)]
struct Selection {
    target_id: String,
}

pub async fn assign(
    State(db): State<Database>,
    Path(category): Path<String>,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>, ApiError> {
    drop(admin(&db, &headers, Method::PUT).await?);
    let body: Selection = self::body(&raw)?;
    length(&body.target_id, 1, 80)?;
    if !matches!(
        category.as_str(),
        "data" | "photos" | "app_data" | "backup" | "vault"
    ) {
        return Err(invalid());
    }
    let row = loaded(&db, &headers, Method::PUT, &body.target_id).await?;
    if row.kind
        == if category != "backup" {
            "rest"
        } else {
            "local"
        }
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Dieses lokale Ziel gehört zur anderen Speicherklasse.",
        ));
    }
    if category == "backup" || external_only() {
        dedicated(&row).await?;
    }
    probe(&row.id, &row.kind, &row.config).await?;
    let statement = sqlx::query("INSERT INTO storage_classes(name,target_id) VALUES($1,$2) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id")
        .bind(category)
        .bind(row.id);
    update(&db, &headers, Method::PUT, statement).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Credentials {
    access_key: String,
    secret_key: String,
}

impl Credentials {
    fn valid(&self) -> Result<(), ApiError> {
        length(&self.access_key, 1, 256)?;
        length(&self.secret_key, 1, 512)
    }
}

/// Probe the destination with the new keys; the stored configuration changes only after success.
async fn rotated(row: &mut Target, keys: &Credentials) -> Result<String, ApiError> {
    // The stored keys belong to the storage the files came from; nothing is written there any more.
    if row.config["held"] == true {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Die Dateien dieses Speicherorts liegen seit dem Zurückholen auf diesem Server.",
        ));
    }
    if row.kind != "s3" {
        return Err(S3_ONLY);
    }
    row.config["access_key"] = json!(keys.access_key.as_str());
    row.config["secret_key"] = json!(keys.secret_key.as_str());
    probe(&row.id, &row.kind, &row.config).await?;
    encrypted(&row.config)
}

pub async fn credentials(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>, ApiError> {
    drop(admin(&db, &headers, Method::PUT).await?);
    let body: Credentials = self::body(&raw)?;
    body.valid()?;
    let mut row = loaded(&db, &headers, Method::PUT, &id).await?;
    let cipher = rotated(&mut row, &body).await?;
    let statement =
        sqlx::query("UPDATE storage_targets SET config_cipher=$1,checked_at=now() WHERE id=$2")
            .bind(cipher)
            .bind(id);
    update(&db, &headers, Method::PUT, statement).await
}

pub async fn details(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let row = loaded(&db, &headers, Method::GET, &id).await?;
    // Explicit allowlist: never return credentials or the encrypted configuration.
    let mut result = serde_json::Map::new();
    for key in ["endpoint", "bucket", "prefix", "region", "root"] {
        result.insert(
            key.into(),
            row.config.get(key).cloned().unwrap_or(json!("")),
        );
    }
    Ok(Json(Value::Object(result)))
}

#[derive(Deserialize)]
struct Limits {
    budget_bytes: i64,
    reserve_bytes: i64,
    reserve_percent: i32,
}

impl Limits {
    fn valid(&self) -> Result<(), ApiError> {
        const MAX: i64 = (1 << 53) - 1;
        if !(1048576..=MAX).contains(&self.budget_bytes)
            || !(0..=MAX).contains(&self.reserve_bytes)
            || !(0..=90).contains(&self.reserve_percent)
        {
            return Err(invalid());
        }
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct TargetEdit {
    budget_bytes: i64,
    reserve_bytes: i64,
    reserve_percent: i32,
    name: String,
    encryption_enabled: bool,
    #[serde(default)]
    credentials: Option<Credentials>,
}

pub async fn edit(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>, ApiError> {
    drop(admin(&db, &headers, Method::PUT).await?);
    let body: TargetEdit = self::body(&raw)?;
    Limits {
        budget_bytes: body.budget_bytes,
        reserve_bytes: body.reserve_bytes,
        reserve_percent: body.reserve_percent,
    }
    .valid()?;
    length(&body.name, 1, 80)?;
    if let Some(keys) = &body.credentials {
        keys.valid()?;
    }
    let mut row = loaded(&db, &headers, Method::PUT, &id).await?;
    let name = body.name.trim();
    if name.is_empty() {
        return Err(NAME);
    }
    if row.kind == "rest" {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Dieses frühere Sicherungsziel ist nur für Wiederherstellungen verfügbar.",
        ));
    }
    let cipher = match &body.credentials {
        Some(keys) => Some(rotated(&mut row, keys).await?),
        None => None,
    };
    let statement = sqlx::query("UPDATE storage_targets SET name=$1,budget_bytes=$2,reserve_bytes=$3,reserve_percent=$4,encryption_enabled=$5,config_cipher=COALESCE($6,config_cipher),checked_at=CASE WHEN $7 THEN now() ELSE checked_at END WHERE id=$8")
        .bind(name)
        .bind(body.budget_bytes)
        .bind(body.reserve_bytes)
        .bind(body.reserve_percent)
        .bind(body.encryption_enabled)
        .bind(&cipher)
        .bind(cipher.is_some())
        .bind(id);
    update(&db, &headers, Method::PUT, statement).await
}

pub async fn limits(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>, ApiError> {
    drop(admin(&db, &headers, Method::PUT).await?);
    let body: Limits = self::body(&raw)?;
    body.valid()?;
    loaded(&db, &headers, Method::PUT, &id).await?;
    let statement = sqlx::query(
        "UPDATE storage_targets SET budget_bytes=$1,reserve_bytes=$2,reserve_percent=$3 WHERE id=$4",
    )
    .bind(body.budget_bytes)
    .bind(body.reserve_bytes)
    .bind(body.reserve_percent)
    .bind(id);
    update(&db, &headers, Method::PUT, statement).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct EncryptionChoice {
    enabled: bool,
}

pub async fn encryption(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>, ApiError> {
    drop(admin(&db, &headers, Method::PUT).await?);
    let body: EncryptionChoice = self::body(&raw)?;
    let row = loaded(&db, &headers, Method::PUT, &id).await?;
    if row.kind == "rest" {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Restic verwaltet die Verschlüsselung dieses Ziels selbst.",
        ));
    }
    let statement = sqlx::query("UPDATE storage_targets SET encryption_enabled=$1 WHERE id=$2")
        .bind(body.enabled)
        .bind(id);
    update(&db, &headers, Method::PUT, statement).await
}

pub async fn encryption_pending(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = admin(&db, &headers, Method::GET).await?;
    let SqlJson(rows): SqlJson<Value> = sqlx::query_scalar("SELECT coalesce(jsonb_agg(jsonb_build_object('id',q.id,'name',q.name,'size',q.size) ORDER BY q.created),'[]') FROM (SELECT f.id,f.name,f.size,f.created FROM files f JOIN storage_objects o ON o.target_id=f.storage_target AND o.key=coalesce(f.storage_key,f.id::text) WHERE o.header IS NULL ORDER BY f.created LIMIT 200) q")
        .fetch_one(&mut *tx)
        .await?;
    tx.rollback().await?;
    Ok(Json(rows))
}

async fn header(
    tx: &mut PgConnection,
    target: &str,
    key: &str,
) -> Result<Option<Option<Vec<u8>>>, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT header FROM storage_objects WHERE target_id=$1 AND key=$2")
            .bind(target)
            .bind(key)
            .fetch_optional(tx)
            .await?,
    )
}

/// SHA-256 of the decoded object, optionally kept in an anonymous temporary file.
async fn digest(
    location: Location,
    copy: bool,
) -> Result<(String, Option<std::fs::File>), ApiError> {
    use std::io::{Seek, Write};
    let mut object = Object::open(location).await?;
    let mut file = if copy {
        Some(tempfile::tempfile().map_err(|_| OS_UNAVAILABLE)?)
    } else {
        None
    };
    let (mut hash, mut offset) = (Sha256::new(), 0);
    while offset < object.size {
        let bytes = object.read(offset, 128 * 1024).await?;
        if bytes.is_empty() {
            return Err(crate::file_storage::DAMAGED);
        }
        offset += bytes.len() as u64;
        hash.update(&bytes);
        if let Some(file) = &mut file {
            file.write_all(&bytes).map_err(|_| OS_UNAVAILABLE)?;
        }
    }
    if let Some(file) = &mut file {
        file.rewind().map_err(|_| OS_UNAVAILABLE)?;
    }
    let text = hash.finalize().iter().map(|b| format!("{b:02x}")).collect();
    Ok((text, file))
}

/// Re-encode one plaintext file object; the verified source stays until the GC marker removes it.
pub async fn encrypt_existing(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = admin(&db, &headers, Method::POST).await?;
    let id: Uuid = id.parse().map_err(|_| invalid())?;
    // The file row stays locked across the bounded copy, as before.
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
        .execute(&mut *tx)
        .await?;
    let row = sqlx::query("SELECT storage_target,coalesce(storage_key,id::text) AS object_key,sha256 FROM files WHERE id=$1 FOR UPDATE")
        .bind(id)
        .fetch_optional(&mut *tx)
        .await?
        .ok_or(FILE_MISSING)?;
    let (storage, key, sha): (String, String, String) = (
        row.try_get("storage_target")?,
        row.try_get("object_key")?,
        row.try_get("sha256")?,
    );
    let header_row = header(&mut tx, &storage, &key).await?;
    if header_row.as_ref().is_some_and(Option::is_some) {
        return Ok(Json(json!({"ok": true, "already": true})));
    }
    let store = target(&mut tx, &storage).await?;
    let mut source = store.location(&key);
    source.header = header_row.flatten();
    let (found, file) = digest(source, true).await?;
    if found != sha {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Quellfassung beschädigt. Keine Daten entfernt.",
        ));
    }
    let next = format!("encrypted-{id}");
    db.storage_admin_write(&storage, &next, file.ok_or(OS_UNAVAILABLE)?, true)
        .await?;
    let mut written = store.location(&next);
    written.header = header(&mut tx, &storage, &next).await?.flatten();
    if digest(written, false).await?.0 != sha {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Übertragung nicht bestätigt. Quellfassung bleibt erhalten.",
        ));
    }
    sqlx::query("UPDATE files SET storage_key=$1 WHERE id=$2")
        .bind(&next)
        .bind(id)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO storage_gc(target_id,key) VALUES($1,$2) ON CONFLICT DO NOTHING")
        .bind(&storage)
        .bind(&key)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok": true})))
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::{
        Router,
        body::Bytes,
        http::{Method, Uri},
        response::IntoResponse,
    };
    use std::{
        collections::HashMap,
        sync::{Arc, Mutex},
    };

    /// A store that knows no conditional writes. `keeps`: it says it deleted and keeps the file all the same;
    /// `missing`: what it answers for a file it does not have. Returns where it listens.
    async fn store(keeps: bool, missing: StatusCode) -> String {
        let objects: Arc<Mutex<HashMap<String, Bytes>>> = Default::default();
        let router = Router::new().fallback(move |method: Method, uri: Uri, body: Bytes| {
            let objects = objects.clone();
            async move {
                let mut objects = objects.lock().unwrap();
                let key = uri.path().to_owned();
                let about = [
                    ("etag", "\"1\""),
                    ("last-modified", "Thu, 01 Jan 1970 00:00:00 GMT"),
                ];
                match method {
                    Method::PUT => {
                        objects.insert(key, body);
                        about.into_response()
                    }
                    // The one deletion the client sends is a list of keys.
                    Method::POST => {
                        let asked = String::from_utf8_lossy(&body);
                        let name = asked
                            .split("<Key>")
                            .nth(1)
                            .and_then(|v| v.split('<').next());
                        let name = name.unwrap_or_default();
                        objects.retain(|key, _| keeps || !key.ends_with(name));
                        format!("<DeleteResult><Deleted><Key>{name}</Key></Deleted></DeleteResult>")
                            .into_response()
                    }
                    Method::DELETE => {
                        objects.retain(|held, _| keeps || *held != key);
                        StatusCode::NO_CONTENT.into_response()
                    }
                    _ => match objects.get(&key) {
                        Some(value) => (about, value.clone()).into_response(),
                        None => missing.into_response(),
                    },
                }
            }
        });
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint = format!("http://{}", listener.local_addr().unwrap());
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        endpoint
    }

    // Clean-up strikes a file only where the storage says it has it no more; without that no space is ever freed.
    #[tokio::test]
    async fn a_backup_target_has_to_say_that_a_deleted_file_is_gone() {
        for (keeps, missing, expected) in [
            (false, StatusCode::NOT_FOUND, Ok(())),
            (false, StatusCode::FORBIDDEN, Err("unconfirmed")),
            (true, StatusCode::NOT_FOUND, Err("unconfirmed")),
            // Any other failure of that last look says nothing about deleted files.
            (false, StatusCode::BAD_REQUEST, Err("")),
        ] {
            let endpoint = store(keeps, missing).await;
            let target = json!({"endpoint":endpoint,"region":"us-east-1","bucket":"b","prefix":"p",
                "access":"a","secret":"s"});
            assert_eq!(probe_backup(&target).await, expected, "{keeps} {missing}");
        }
    }

    // restic writes without conditions: a store that ignores If-None-Match holds backups, but not the file store.
    #[tokio::test]
    async fn a_backup_target_needs_no_conditional_writes() {
        let endpoint = store(false, StatusCode::NOT_FOUND).await;
        probe_backup(
            &json!({"endpoint":endpoint,"region":"us-east-1","bucket":"b","prefix":"p",
            "access":"a","secret":"s"}),
        )
        .await
        .unwrap();
        let cfg = json!({"endpoint":endpoint,"region":"us-east-1","bucket":"b","access_key":"a","secret_key":"s"});
        let (store, path) = crate::file_storage::s3_object(&cfg, &["p", "files"])
            .map_err(|e| e.1)
            .unwrap();
        let refused = probe_object(store, path, [7; 32], true)
            .await
            .map_err(|e| e.0.1);
        assert_eq!(refused, Err(OVERWRITE.1));
    }

    #[tokio::test]
    async fn a_backup_check_names_the_cause_only_where_it_is_certain() {
        let target = |endpoint: String| json!({"endpoint":endpoint,"region":"us-east-1","bucket":"b","prefix":"p","access":"a","secret":"s"});
        for (status, cause) in [
            (StatusCode::FORBIDDEN, "denied"),
            (StatusCode::UNAUTHORIZED, "denied"),
            (StatusCode::NOT_FOUND, ""),
        ] {
            let router = Router::new().fallback(move || async move { status });
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let endpoint = format!("http://{}", listener.local_addr().unwrap());
            tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
            assert_eq!(
                probe_backup(&target(endpoint)).await,
                Err(cause),
                "{status}"
            );
        }
        // A TLS handshake that fails, as with a certificate nobody trusts, counts as no answer.
        let router = Router::new();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint = format!("https://{}", listener.local_addr().unwrap());
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        assert_eq!(probe_backup(&target(endpoint)).await, Err("unreachable"));
        // Nobody listens there any more.
        let gone = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let endpoint = format!("http://{}", gone.local_addr().unwrap());
        drop(gone);
        assert_eq!(probe_backup(&target(endpoint)).await, Err("unreachable"));
    }
}
