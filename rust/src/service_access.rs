//! Existing encrypted services and short-lived explicit unlocks, scoped to the current account.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    service_config,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::{
    collections::HashMap,
    sync::{Mutex, OnceLock},
    time::{Duration, Instant},
};
use uuid::Uuid;
use zeroize::Zeroizing;

fn grants() -> &'static Mutex<HashMap<(Uuid, i32), Instant>> {
    static VALUE: OnceLock<Mutex<HashMap<(Uuid, i32), Instant>>> = OnceLock::new();
    VALUE.get_or_init(|| Mutex::new(HashMap::new()))
}
fn key(row: &Value) -> Result<(Uuid, i32), ApiError> {
    Ok((
        row["id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
        row["revision"]
            .as_i64()
            .and_then(|v| i32::try_from(v).ok())
            .ok_or_else(invalid)?,
    ))
}
pub(crate) fn unlocked(row: &Value, cfg: &Value) -> Result<bool, ApiError> {
    if cfg["always_on"] == true {
        return Ok(true);
    }
    let mut values = grants().lock().unwrap_or_else(|e| e.into_inner());
    values.retain(|_, until| *until > Instant::now());
    Ok(values.contains_key(&key(row)?))
}
fn grant(row: &Value) -> Result<(), ApiError> {
    let (id, revision) = key(row)?;
    let mut values = grants().lock().unwrap_or_else(|e| e.into_inner());
    values.retain(|(value, _), until| *value != id && *until > Instant::now());
    values.insert((id, revision), Instant::now() + Duration::from_secs(900));
    Ok(())
}
pub(crate) async fn owned(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<(Value, Value), ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)) FROM service_access s WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Dienstzugang nicht gefunden.",
        ))?
        .0;
    let cfg = service_config::config(&row)?;
    if service_config::mcp(&cfg) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Verbindung verwendet Remote-MCP-Werkzeuge.",
        ));
    }
    Ok((row, cfg))
}
pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("services")).await?)
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let values = list_values(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(values))
}

pub(crate) async fn list_values(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)) FROM service_access s WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created")
        .fetch_all(tx.connection()).await?;
    let mut values = Vec::new();
    for row in rows {
        let cfg = service_config::config(&row.0)?;
        if service_config::mcp(&cfg) {
            continue;
        }
        values.push(metadata(&row.0, &cfg)?);
    }
    Ok(json!(values))
}

/// The caller's own service accesses by name and kind only (`lumen_about`); no address, operation,
/// lock state (it lives in the API process) or secret.
pub(crate) async fn names(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)) FROM service_access s WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created")
        .fetch_all(tx.connection()).await?;
    let mut values = Vec::new();
    for row in rows {
        let cfg = service_config::config(&row.0)?;
        let mcp = service_config::mcp(&cfg);
        values.push(
            json!({"name":row.0["title"],"kind":if mcp {"MCP-Verbindung"} else {"Dienstzugang"}}),
        );
    }
    Ok(json!(values))
}

pub(crate) fn metadata(row: &Value, cfg: &Value) -> Result<Value, ApiError> {
    Ok(
        json!({"id":row["id"],"title":row["title"],"origin":row["origin"],"revision":row["revision"],"revoked":row["revoked"],"always_on":cfg["always_on"],"unlocked":row["revoked"]!=true && unlocked(row,cfg)?,"operations":cfg["operations"]}),
    )
}

fn get_method() -> String {
    "GET".into()
}
fn auth_default() -> String {
    "bearer".into()
}
fn header_default() -> String {
    "Authorization".into()
}
fn prefix_default() -> String {
    "Token".into()
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Operation {
    id: String,
    title: String,
    #[serde(default = "get_method")]
    method: String,
    path: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Service {
    id: Uuid,
    #[serde(default)]
    revision: i32,
    title: String,
    origin: String,
    #[serde(default = "auth_default")]
    auth: String,
    #[serde(default = "header_default")]
    header: String,
    #[serde(default = "prefix_default")]
    prefix: String,
    #[serde(default)]
    token_id: String,
    #[serde(default)]
    token_secret: String,
    #[serde(default)]
    always_on: bool,
    operations: Vec<Operation>,
}
fn bounded(value: &str, max: usize) -> bool {
    !value.is_empty() && value.chars().count() <= max
}
fn name(value: &str, max: usize) -> bool {
    bounded(value, max)
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}
pub(crate) fn valid_path(value: &str) -> bool {
    let Ok(decoded) = percent_encoding::percent_decode_str(value).decode_utf8() else {
        return false;
    };
    bounded(value, 500)
        && decoded.starts_with('/')
        && !decoded.starts_with("//")
        && !decoded.contains(['\\', '#'])
        && !decoded.chars().any(|c| c.is_whitespace() || c.is_control())
        && !decoded.split('/').any(|s| matches!(s, "." | ".."))
}
impl Service {
    fn validate(&self) -> Result<(), ApiError> {
        service_config::url(&self.origin, &self.origin, false)?;
        if self.revision < 0
            || self.revision == i32::MAX
            || !bounded(&self.title, 100)
            || self.origin.len() > 300
            || !matches!(self.auth.as_str(), "bearer" | "api_key" | "token_pair")
            || !(self.header == "Authorization"
                || self.header.strip_prefix("X-").is_some_and(|v| {
                    bounded(v, 60) && v.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
                }))
            || !name(&self.prefix, 30)
            || self.token_id.chars().count() > 4000
            || self.token_secret.chars().count() > 4000
            || self.operations.is_empty()
            || self.operations.len() > 20
            || self.operations.iter().any(|op| {
                !name(&op.id, 60)
                    || !bounded(&op.title, 100)
                    || !matches!(
                        op.method.as_str(),
                        "GET" | "POST" | "PUT" | "PATCH" | "DELETE"
                    )
                    || !valid_path(&op.path)
            })
            || self
                .operations
                .iter()
                .map(|op| &op.id)
                .collect::<std::collections::HashSet<_>>()
                .len()
                != self.operations.len()
        {
            return Err(invalid());
        }
        Ok(())
    }
}

pub(crate) async fn save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        65536,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Service = serde_json::from_value(value).map_err(|_| invalid())?;
    body.validate()?;
    let mut tx = begin(&db, &headers, &method).await?;
    let user = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(user.to_string())
        .execute(tx.connection())
        .await?;
    service_config::approved(&mut tx, &body.origin).await?;
    let old:Option<(SqlJson<Value>,String)>=sqlx::query_as("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)),data_owner::text FROM service_access s WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(body.id).fetch_optional(tx.connection()).await?;
    let previous = old
        .as_ref()
        .map(|(row, _)| service_config::config(&row.0))
        .transpose()?;
    let changed = || ApiError(StatusCode::CONFLICT, "Dienstzugang inzwischen geändert.");
    if previous.as_ref().is_some_and(service_config::mcp)
        || old.as_ref().map_or(body.revision != 0, |(row, _)| {
            row.0["revision"] != body.revision
        })
    {
        return Err(changed());
    }
    let owner = crate::file_upload::Owner(user, None);
    let storage = old.as_ref().map_or_else(|| owner.sql(), |(_, s)| s.clone());
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(&storage)
        .execute(tx.connection())
        .await?;
    let mut value = json!({"id":body.id,"user_id":user,"data_owner":old.as_ref().map_or_else(||json!(owner.key()),|(row,_)|row.0["data_owner"].clone()),"revision":body.revision+1,
        "title":body.title,"origin":body.origin,"auth":body.auth,"header":body.header,"prefix":body.prefix,"token_id":body.token_id,"token_secret":body.token_secret,"always_on":body.always_on,"operations":body.operations});
    if value["token_secret"] == ""
        && let Some(previous) = previous
    {
        if ["origin", "auth", "header", "prefix"]
            .iter()
            .any(|k| previous[k] != value[k])
        {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Bei geändertem Authentifizierungsziel bitte einen neuen Token eingeben.",
            ));
        }
        value["token_secret"] = previous["token_secret"].clone();
        if value["token_id"] == "" {
            value["token_id"] = previous["token_id"].clone();
        }
    }
    let secret = value["token_secret"].as_str().ok_or_else(invalid)?;
    let token_id = value["token_id"].as_str().ok_or_else(invalid)?;
    if secret.len() < 8
        || (value["auth"] == "token_pair" && token_id.is_empty())
        || secret
            .bytes()
            .chain(token_id.bytes())
            .any(|b| !(32..=126).contains(&b))
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte gültige Zugangswerte eingeben; sie werden nicht zurückgegeben.",
        ));
    }
    if old.as_ref().is_none_or(|(row, _)| row.0["revoked"] == true) {
        let count: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM service_access WHERE user_id=lumen_uid() AND NOT revoked",
        )
        .fetch_one(tx.connection())
        .await?;
        if count >= 50 {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Maximal 50 aktive Dienstzugänge.",
            ));
        }
    }
    service_config::prepare(&mut tx).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO service_access(id,user_id,data_owner,title,origin,config_cipher,revision) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,$3,$4,$5,$6) ON CONFLICT(id) DO UPDATE SET title=excluded.title,origin=excluded.origin,config_cipher=excluded.config_cipher,revision=excluded.revision,revoked=false WHERE service_access.user_id=lumen_uid() AND service_access.revision=$6-1 RETURNING to_jsonb(service_access)")
        .bind(body.id).bind(storage).bind(&body.title).bind(&body.origin).bind(service_config::encrypt(&value)?).bind(body.revision+1).fetch_optional(tx.connection()).await
        .map_err(|error| crate::task_read::policy(error, "Keine Berechtigung für diesen Dienstzugang."))?
        .ok_or_else(changed)?;
    tx.commit().await?;
    grant(&row.0)?;
    Ok(Json(metadata(&row.0, &value)?))
}

/// A new credential for one of the caller's service accesses, taken as `save` takes it: everything
/// else of the access stays, and neither the old nor the new value is returned.
pub(crate) async fn replace_secret(
    tx: &mut RequestTransaction,
    id: Uuid,
    secret: &str,
    token_id: Option<&str>,
) -> Result<(), ApiError> {
    let old:Option<(SqlJson<Value>,String)>=sqlx::query_as("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)),data_owner::text FROM service_access s WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let (SqlJson(row), storage) = old.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Dienstzugang nicht gefunden.",
    ))?;
    let mut value = service_config::config(&row)?;
    if service_config::mcp(&value) {
        return Err(invalid());
    }
    value["token_secret"] = json!(secret);
    if let Some(token) = token_id {
        value["token_id"] = json!(token);
    }
    let token = value["token_id"].as_str().unwrap_or_default();
    if !(8..=4000).contains(&secret.chars().count())
        || token.chars().count() > 4000
        || (value["auth"] == "token_pair" && token.is_empty())
        || secret
            .bytes()
            .chain(token.bytes())
            .any(|b| !(32..=126).contains(&b))
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte gültige Zugangswerte eingeben; sie werden nicht zurückgegeben.",
        ));
    }
    let revision = row["revision"]
        .as_i64()
        .and_then(|v| i32::try_from(v).ok())
        .filter(|v| *v < i32::MAX)
        .ok_or_else(invalid)?
        + 1;
    value["revision"] = json!(revision);
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(&storage)
        .execute(tx.connection())
        .await?;
    service_config::prepare(tx).await?;
    let saved:Option<SqlJson<Value>>=sqlx::query_scalar("UPDATE service_access SET config_cipher=$2,revision=$3 WHERE id=$1 AND user_id=lumen_uid() AND revision=$3-1 RETURNING to_jsonb(service_access)")
        .bind(id).bind(service_config::encrypt(&value)?).bind(revision).fetch_optional(tx.connection()).await?;
    // Not unlocked by this: an access that needs its owner's unlock still does.
    saved.ok_or(ApiError(
        StatusCode::CONFLICT,
        "Dienstzugang inzwischen geändert.",
    ))?;
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Unlock {
    password: String,
}

pub(crate) async fn unlock(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        8192,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Unlock = serde_json::from_value(value).map_err(|_| invalid())?;
    let password = Zeroizing::new(body.password);
    if password.chars().count() > 512 {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &method).await?;
    let (initial, _) = owned(&mut tx, id).await?;
    let user = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let digest = Sha256::digest(format!("service-unlock:{user}").as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    let attempts:i32=sqlx::query_scalar("INSERT INTO login_limits VALUES($1,1,now()+interval '10 minutes') ON CONFLICT(key) DO UPDATE SET attempts=CASE WHEN login_limits.until<now() THEN 1 ELSE login_limits.attempts+1 END,until=CASE WHEN login_limits.until<now() THEN now()+interval '10 minutes' ELSE login_limits.until END RETURNING attempts")
        .bind(digest).fetch_one(tx.connection()).await?;
    let encoded: Option<String> =
        sqlx::query_scalar("SELECT password_hash FROM users WHERE id=$1 AND active")
            .bind(user)
            .fetch_optional(tx.connection())
            .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    if attempts > 10 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Zu viele Versuche. Bitte in zehn Minuten erneut versuchen.",
        ));
    }
    if !crate::passwords::verify(
        crate::passwords::turn().await?,
        encoded.ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Passphrase nicht bestätigt.",
        ))?,
        password,
    )
    .await?
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Passphrase nicht bestätigt.",
        ));
    }
    let mut tx = begin(&db, &headers, &method).await?;
    let (row, _) = owned(&mut tx, id).await?;
    if row["revision"] != initial["revision"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dienstzugang inzwischen geändert.",
        ));
    }
    tx.commit().await?;
    grant(&row)?;
    Ok(Json(json!({"ok":true})))
}

pub(crate) async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::DELETE).await?;
    let changed =
        sqlx::query("UPDATE service_access SET revoked=true WHERE id=$1 AND user_id=lumen_uid()")
            .bind(id)
            .execute(tx.connection())
            .await?
            .rows_affected();
    tx.commit().await?;
    if changed > 0 {
        grants()
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .retain(|(value, _), _| *value != id);
    }
    Ok(Json(json!({"ok":true})))
}
