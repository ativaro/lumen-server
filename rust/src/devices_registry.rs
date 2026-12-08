//! Owner view of paired devices: grants, data areas and groups. Device ownership is never inferred.
use crate::{
    access::{Database, Device, Error, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    body::Bytes,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) const CAPABILITIES: &[&str] = &[
    "backup",
    "tasks",
    "artifacts",
    "memory",
    "memory_sync",
    "preferences_sync",
    "notifications",
    "desktop",
    "services",
    "inbox",
    "household",
    "notes",
    "projects",
    "code",
    "translate",
    "media",
    "drive",
    "drive_sharing",
    "photos",
    "vault_sync",
    "wake",
    "manage",
    "approvals",
    "system_read",
    "device_control",
];
/// Areas an owner grants on the data-access page; other capabilities stay untouched.
const AREAS: &[&str] = &[
    "projects",
    "notes",
    "drive",
    "drive_sharing",
    "vault_sync",
    "memory",
    "memory_sync",
    "backup",
    "device_control",
    "tasks",
    "artifacts",
    "preferences_sync",
    "inbox",
    "household",
    "services",
    "photos",
    "code",
    "notifications",
    "translate",
    "media",
];
const MOBILE_AREAS: &[&str] = &[
    "notes",
    "memory",
    "memory_sync",
    "drive",
    "drive_sharing",
    "photos",
    "vault_sync",
    "tasks",
    "artifacts",
    "projects",
    "code",
    "notifications",
    "translate",
    "media",
    "services",
    "inbox",
    "household",
    "backup",
    "device_control",
];
const NOT_FOUND: ApiError = ApiError(StatusCode::NOT_FOUND, "Gerät nicht gefunden.");
const PERSONAL: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Zusätzliche Gerätefreigaben bitte mit deinem persönlichen Browserkonto bestätigen.",
);

const MOBILE_DENIED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
);

/// Browser owners and phones holding `device_control`; Lumen app sessions never manage devices.
pub(crate) async fn owner(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    owner_for(db, headers, method, true).await
}

/// `mobile=false`: routes outside the mobile catalogue.
pub(crate) async fn owner_for(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    mobile: bool,
) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin(headers, method, Scope::Profile).await?;
    match tx.session.device {
        Device::Browser => {}
        Device::Mobile(_) if !mobile => return Err(MOBILE_DENIED),
        Device::Mobile(_)
            if tx
                .session
                .capabilities
                .iter()
                .any(|v| v == "device_control") => {}
        Device::Mobile(_) => return Err(Error::DeviceCapability.into()),
        _ => return Err(Error::FileScope.into()),
    }
    Ok(tx)
}

pub(crate) fn identity(value: &str) -> Result<Uuid, ApiError> {
    Uuid::parse_str(value).map_err(|_| invalid())
}

pub(crate) fn parse<T: serde::de::DeserializeOwned>(body: &Bytes) -> Result<T, ApiError> {
    serde_json::from_slice(body).map_err(|_| invalid())
}

/// FastAPI's boolean query parsing.
pub(crate) fn flag(uri: &Uri, name: &str) -> Result<bool, ApiError> {
    let pairs = form_urlencoded::parse(uri.query().unwrap_or("").as_bytes());
    let mut value = false;
    for (key, raw) in pairs {
        if key == name {
            value = match raw.to_ascii_lowercase().as_str() {
                "1" | "true" | "on" | "yes" => true,
                "0" | "false" | "off" | "no" => false,
                _ => return Err(invalid()),
            };
        }
    }
    Ok(value)
}

fn mobile_session(tx: &RequestTransaction) -> bool {
    matches!(tx.session.device, Device::Mobile(_))
}

pub(crate) async fn devices_of(
    tx: &mut RequestTransaction,
    include_removed: bool,
) -> Result<Vec<Value>, ApiError> {
    let user = tx.session.id;
    let db = tx.registry().await?;
    sqlx::query("UPDATE devices d SET revoked=true,permissions_revision=permissions_revision+1,disconnected_at=coalesce(disconnected_at,now()) WHERE d.user_id=$1 AND d.kind='mobile' AND NOT d.revoked AND NOT EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>now())")
        .bind(user).execute(&mut *db).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(q) FROM (SELECT d.id,d.name,d.kind,d.capabilities,d.protocol,d.revoked,d.disconnected_at,d.backup_disposition,d.wake_profile,d.inventory,d.inventory_seen,d.last_seen,d.last_backup,d.created,d.backup_operation,d.backup_error,d.last_check,d.last_restore,d.backup_seen,d.memory_synced_at,d.memory_synced_count,
            (d.seat_hash IS NOT NULL) AS conversation_key,
            CASE WHEN d.seat_hash IS NOT NULL THEN d.confirmed_until END AS confirmed_until,
            (d.seat_hash IS NOT NULL AND d.confirmed_until<=clock_timestamp()) AS confirmation_expired,
            (SELECT a.result FROM desktop_actions a WHERE a.device_id=d.id AND a.user_id=d.user_id
             AND a.app='system_snapshot' AND a.state='completed' ORDER BY a.updated DESC LIMIT 1) AS snapshot,
            CASE WHEN backup_state='running' AND backup_seen<now()-interval '15 minutes' THEN 'interrupted' ELSE backup_state END AS backup_state
            FROM devices d WHERE d.user_id=$1 AND (NOT d.removed OR $2) ORDER BY d.created) q",
    )
    .bind(user)
    .bind(include_removed)
    .fetch_all(&mut *db)
    .await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::GET).await?;
    let removed = flag(&uri, "include_removed")?;
    let rows = devices_of(&mut tx, removed).await?;
    tx.commit().await?;
    Ok(Json(Value::Array(rows)))
}

/// The person's one click under Geräte: this desktop counts as her for another 30 days (the column's default).
/// Her browser only: neither the desktop itself nor a phone confirms. Nothing else changes, so every session stays.
pub(crate) async fn confirm(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::POST, false).await?;
    let id = identity(&id)?;
    let user = tx.session.id;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE devices SET confirmed_until=DEFAULT WHERE id=$1 AND user_id=$2 AND kind='desktop' AND NOT revoked AND seat_hash IS NOT NULL RETURNING jsonb_build_object('id',id,'confirmed_until',confirmed_until)")
        .bind(id).bind(user).fetch_optional(tx.registry().await?).await?;
    let row = row.ok_or(NOT_FOUND)?;
    tx.commit().await?;
    Ok(Json(row.0))
}

#[derive(Deserialize)]
struct Permissions {
    #[serde(default = "all_capabilities")]
    capabilities: Vec<String>,
    #[serde(default = "protocol")]
    protocol: i64,
}
fn all_capabilities() -> Vec<String> {
    CAPABILITIES.iter().map(|v| (*v).to_owned()).collect()
}
fn protocol() -> i64 {
    1
}

pub(crate) async fn permissions(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::PUT).await?;
    let id = identity(&id)?;
    let body: Permissions = parse(&body)?;
    if body.protocol != 1
        || body.capabilities.len() > CAPABILITIES.len()
        || body
            .capabilities
            .iter()
            .any(|v| !CAPABILITIES.contains(&v.as_str()))
    {
        return Err(invalid());
    }
    let mobile = mobile_session(&tx);
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let target: Option<(String, Vec<String>)> = sqlx::query_as(
        "SELECT kind,capabilities FROM devices WHERE id=$1 AND user_id=$2 FOR UPDATE",
    )
    .bind(id)
    .bind(user)
    .fetch_optional(&mut *conn)
    .await?;
    if let Some((kind, current)) = &target {
        if mobile && !body.capabilities.iter().all(|v| current.contains(v)) {
            return Err(PERSONAL);
        }
        if kind == "mobile"
            && !body
                .capabilities
                .iter()
                .all(|v| MOBILE_AREAS.contains(&v.as_str()))
        {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Mobile Geräte erhalten nur mobile Datenbereiche.",
            ));
        }
    }
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE devices SET capabilities=$1,permissions_revision=permissions_revision+1 WHERE id=$2 AND user_id=$3 AND NOT revoked RETURNING jsonb_build_object('id',id,'capabilities',capabilities,'protocol',protocol)")
        .bind(&body.capabilities).bind(id).bind(user).fetch_optional(&mut *conn).await?;
    let row = row.ok_or(NOT_FOUND)?;
    tx.commit().await?;
    Ok(Json(row.0))
}

fn view(row: &Value) -> Value {
    let capabilities = row["capabilities"].as_array().cloned().unwrap_or_default();
    let areas: Vec<&str> = AREAS
        .iter()
        .copied()
        .filter(|a| capabilities.iter().any(|v| v == a))
        .collect();
    json!({"areas":areas,"revision":row["permissions_revision"],"revoked":row["revoked"]})
}

async fn owned(tx: &mut RequestTransaction, id: Uuid, lock: bool) -> Result<Value, ApiError> {
    let user = tx.session.id;
    let sql = if lock {
        "SELECT to_jsonb(d) FROM devices d WHERE id=$1 AND user_id=$2 FOR UPDATE"
    } else {
        "SELECT to_jsonb(d) FROM devices d WHERE id=$1 AND user_id=$2"
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(sql)
        .bind(id)
        .bind(user)
        .fetch_optional(tx.registry().await?)
        .await?;
    Ok(row.ok_or(NOT_FOUND)?.0)
}

pub(crate) async fn data_access(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::GET).await?;
    let row = owned(&mut tx, identity(&id)?, false).await?;
    tx.commit().await?;
    Ok(Json(view(&row)))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DataAccess {
    areas: Vec<String>,
    revision: i64,
}

pub(crate) async fn update_data_access(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner(&db, &headers, &Method::PUT).await?;
    let id = identity(&id)?;
    let body: DataAccess = parse(&body)?;
    if body.revision < 0
        || body.areas.len() > AREAS.len()
        || body.areas.iter().any(|v| !AREAS.contains(&v.as_str()))
    {
        return Err(invalid());
    }
    let row = owned(&mut tx, id, true).await?;
    if row["revoked"] == json!(true) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Ein getrenntes Gerät kann keine Datenfreigaben erhalten.",
        ));
    }
    if row["kind"] == json!("mobile")
        && !body
            .areas
            .iter()
            .all(|v| MOBILE_AREAS.contains(&v.as_str()))
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Dieser Bereich ist auf mobilen Geräten nicht verfügbar.",
        ));
    }
    let current = view(&row);
    let granted: Vec<&str> = current["areas"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    if mobile_session(&tx) && !body.areas.iter().all(|v| granted.contains(&v.as_str())) {
        return Err(PERSONAL);
    }
    // An already-applied request is safe to retry after a lost response.
    let same = granted.iter().all(|a| body.areas.iter().any(|v| v == a))
        && body.areas.iter().all(|v| granted.contains(&v.as_str()));
    if same {
        tx.commit().await?;
        return Ok(Json(current));
    }
    if Some(body.revision) != row["permissions_revision"].as_i64() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Gerätefreigaben wurden geändert. Bitte neu laden.",
        ));
    }
    let mut capabilities: Vec<String> = row["capabilities"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .filter(|v| !AREAS.contains(v))
        .map(str::to_owned)
        .collect();
    capabilities.extend(
        AREAS
            .iter()
            .filter(|a| body.areas.iter().any(|v| v == *a))
            .map(|a| (*a).to_owned()),
    );
    let row: SqlJson<Value> = sqlx::query_scalar("UPDATE devices d SET capabilities=$1,permissions_revision=permissions_revision+1 WHERE id=$2 RETURNING to_jsonb(d)")
        .bind(&capabilities).bind(id).fetch_one(tx.registry().await?).await?;
    tx.commit().await?;
    Ok(Json(view(&row.0)))
}

pub(crate) async fn groups(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::GET, false).await?;
    let user = tx.session.id;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'devices',devices,'updated',updated) FROM device_groups WHERE user_id=$1 ORDER BY name")
        .bind(user).fetch_all(tx.registry().await?).await?;
    tx.commit().await?;
    Ok(Json(Value::Array(rows.into_iter().map(|r| r.0).collect())))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Group {
    name: String,
    devices: Vec<Uuid>,
}

pub(crate) async fn save_group(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::PUT, false).await?;
    let id = identity(&id)?;
    let body: Group = parse(&body)?;
    let length = body.name.chars().count();
    if !(1..=90).contains(&length)
        || !body.name.chars().any(|c| !c.is_whitespace())
        || !(1..=20).contains(&body.devices.len())
    {
        return Err(invalid());
    }
    let mut targets = body.devices.clone();
    targets.sort();
    targets.dedup();
    if targets.len() != body.devices.len() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Jeden Desktop nur einmal auswählen.",
        ));
    }
    let user = tx.session.id;
    let name = body.name.trim();
    let conn = tx.registry().await?;
    sqlx::query("SELECT id FROM users WHERE id=$1 FOR UPDATE")
        .bind(user)
        .execute(&mut *conn)
        .await?;
    let previous: Option<Uuid> =
        sqlx::query_scalar("SELECT user_id FROM device_groups WHERE id=$1")
            .bind(id)
            .fetch_optional(&mut *conn)
            .await?;
    if previous.is_some_and(|owner| owner != user) {
        return Err(ApiError(StatusCode::NOT_FOUND, "Gruppe nicht gefunden."));
    }
    if previous.is_none() {
        let count: i64 = sqlx::query_scalar("SELECT count(*) FROM device_groups WHERE user_id=$1")
            .bind(user)
            .fetch_one(&mut *conn)
            .await?;
        if count >= 50 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Maximal 50 Gerätegruppen pro Konto.",
            ));
        }
    }
    let rows: Vec<Uuid> = sqlx::query_scalar(
        "SELECT id FROM devices WHERE id=ANY($1) AND user_id=$2 AND NOT revoked ORDER BY id FOR UPDATE",
    )
    .bind(&targets)
    .bind(user)
    .fetch_all(&mut *conn)
    .await?;
    if rows != targets {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Geräteauswahl ist nicht freigegeben.",
        ));
    }
    let taken: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM device_groups WHERE user_id=$1 AND name=$2 AND id<>$3)",
    )
    .bind(user)
    .bind(name)
    .bind(id)
    .fetch_one(&mut *conn)
    .await?;
    if taken {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Gruppenname ist bereits vergeben.",
        ));
    }
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO device_groups(id,user_id,name,devices) VALUES($1,$2,$3,$4) ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name,devices=EXCLUDED.devices,updated=now() RETURNING jsonb_build_object('id',id,'name',name,'devices',devices,'updated',updated)")
        .bind(id).bind(user).bind(name).bind(&targets).fetch_one(&mut *conn).await?;
    tx.commit().await?;
    Ok(Json(row.0))
}

pub(crate) async fn delete_group(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = owner_for(&db, &headers, &Method::DELETE, false).await?;
    let id = identity(&id)?;
    let user = tx.session.id;
    sqlx::query("DELETE FROM device_groups WHERE id=$1 AND user_id=$2")
        .bind(id)
        .bind(user)
        .execute(tx.registry().await?)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
