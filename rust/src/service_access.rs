//! Existing encrypted services and short-lived explicit unlocks, scoped to the current account.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    service_config,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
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
    if cfg["kind"] == "remote_mcp" {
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
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    crate::api::reject_retired_scope(uri)?;
    Ok(db.begin(headers, method, Scope::Area("services")).await?)
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(data_owner)) FROM service_access s WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created")
        .fetch_all(tx.connection()).await?;
    let mut values = Vec::new();
    for row in rows {
        let cfg = service_config::config(&row.0)?;
        if cfg["kind"] == "remote_mcp" {
            continue;
        }
        values.push(json!({"id":row.0["id"],"title":row.0["title"],"origin":row.0["origin"],"revision":row.0["revision"],"revoked":row.0["revoked"],"always_on":cfg["always_on"],"unlocked":unlocked(&row.0,&cfg)?,"operations":cfg["operations"]}));
    }
    tx.commit().await?;
    Ok(Json(json!(values)))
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
    let uri = request.uri().clone();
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
    let mut tx = begin(&db, &headers, &method, &uri).await?;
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
    let mut tx = begin(&db, &headers, &method, &uri).await?;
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
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::DELETE, &uri).await?;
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
