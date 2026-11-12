//! Paired desktop apps: one-time PKCE ticket, separate short app session, device-proof renewal.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid, reject_retired_scope},
    devices_registry::parse,
};
use axum::{
    Json,
    body::Bytes,
    extract::State,
    http::{HeaderMap, HeaderValue, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use base64::Engine;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{PgConnection, Row, types::Json as SqlJson};
use subtle::ConstantTimeEq;
use uuid::Uuid;

const UNAVAILABLE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Die App-Gerätefreigabe ist nicht verfügbar.",
);
const EXPIRED: ApiError = ApiError(
    StatusCode::GONE,
    "Die App-Anmeldung ist abgelaufen oder bereits verwendet.",
);

fn area(app: &str) -> Option<&'static str> {
    Some(match app {
        "notes" => "notes",
        "projects" => "projects",
        "code" => "code",
        "compose" => "translate",
        "audio" => "media",
        "vault" => "vault_sync",
        "inbox" => "inbox",
        _ => return None,
    })
}

fn digest(value: &str) -> String {
    Sha256::digest(value.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn token(bytes: usize) -> Result<String, ApiError> {
    use ring::rand::SecureRandom;
    let mut raw = vec![0; bytes];
    ring::rand::SystemRandom::new()
        .fill(&mut raw)
        .map_err(|_| crate::access::Error::Database)?;
    Ok(base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(raw))
}

fn matches(value: &str, length: usize, allowed: impl Fn(u8) -> bool) -> bool {
    value.len() == length && value.bytes().all(allowed)
}
fn hex64(value: &str) -> bool {
    matches(value, 64, |c| {
        c.is_ascii_digit() || (b'a'..=b'f').contains(&c)
    })
}
fn ticket_text(value: &str) -> bool {
    matches(value, 43, |c| {
        c.is_ascii_alphanumeric() || c == b'_' || c == b'-'
    })
}

async fn live_device(
    db: &mut PgConnection,
    user: Uuid,
    device: Uuid,
    app: &str,
) -> Result<i32, ApiError> {
    let area = area(app).ok_or_else(invalid)?;
    sqlx::query_scalar("SELECT d.permissions_revision FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=$1 AND d.user_id=$2 AND d.kind='desktop' AND NOT d.revoked AND u.active AND $3=ANY(d.capabilities) FOR UPDATE OF d FOR SHARE OF u")
        .bind(device).bind(user).bind(area).fetch_optional(db).await?.ok_or(UNAVAILABLE)
}

async fn paired(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
) -> Result<(RequestTransaction, Uuid), ApiError> {
    reject_retired_scope(uri)?;
    let tx = db.begin_paired(headers, None).await?;
    let Device::Paired(device) = tx.session.device else {
        return Err(crate::access::Error::Device.into());
    };
    Ok((tx, device))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Ticket {
    challenge: String,
    #[serde(default = "notes")]
    app: String,
}
fn notes() -> String {
    "notes".into()
}

pub(crate) async fn issue(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, &uri).await?;
    let body: Ticket = parse(&body)?;
    if !hex64(&body.challenge) || area(&body.app).is_none() {
        return Err(invalid());
    }
    let user = tx.session.id;
    let value = token(32)?;
    let conn = tx.registry().await?;
    let revision = live_device(conn, user, device, &body.app).await?;
    sqlx::query("DELETE FROM desktop_app_logins WHERE device_id=$1 AND expires<now() AND session_hash IS NULL")
        .bind(device).execute(&mut *conn).await?;
    sqlx::query("DELETE FROM desktop_app_logins WHERE device_id=$1 AND app=$2 AND NOT consumed")
        .bind(device)
        .bind(&body.app)
        .execute(&mut *conn)
        .await?;
    let expires: SqlJson<Value> = sqlx::query_scalar("INSERT INTO desktop_app_logins(token_hash,user_id,device_id,challenge,origin,permissions_revision,app) VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING to_jsonb(expires)")
        .bind(digest(&value)).bind(user).bind(device).bind(&body.challenge).bind(db.origin()).bind(revision).bind(&body.app)
        .fetch_one(&mut *conn).await?;
    tx.commit().await?;
    Ok(Json(json!({"ticket":value,"expires":expires.0})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Renewal {
    app: String,
    session_hash: String,
}

pub(crate) async fn renew(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, device) = paired(&db, &headers, &uri).await?;
    let body: Renewal = parse(&body)?;
    if !hex64(&body.session_hash) || area(&body.app).is_none() {
        return Err(invalid());
    }
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let revision = live_device(conn, user, device, &body.app).await?;
    let session: Option<String> = sqlx::query_scalar("SELECT s.token_hash FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash WHERE a.session_hash=$1 AND a.user_id=$2 AND a.device_id=$3 AND a.app=$4 AND a.origin=$5 AND a.permissions_revision=$6 AND a.consumed AND s.user_id=a.user_id AND s.device_id=a.device_id FOR UPDATE OF s FOR SHARE OF a")
        .bind(&body.session_hash).bind(user).bind(device).bind(&body.app).bind(db.origin()).bind(revision)
        .fetch_optional(&mut *conn).await?;
    let session = session.ok_or(ApiError(
        StatusCode::GONE,
        "Die App-Sitzung ist beendet oder nicht mehr freigegeben.",
    ))?;
    // Native device proof renews this existing app only; logout/rotation deletes that proof.
    let expires: SqlJson<Value> = sqlx::query_scalar("UPDATE sessions SET expires=clock_timestamp()+interval '15 minutes' WHERE token_hash=$1 RETURNING to_jsonb(expires)")
        .bind(&session).fetch_one(&mut *conn).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"user_id":user,"device_id":device,"app":body.app,"expires":expires.0}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Exchange {
    ticket: String,
    verifier: String,
    user_id: Uuid,
    device_id: Uuid,
    #[serde(default = "notes")]
    app: String,
}

fn has_session_cookie(headers: &HeaderMap) -> bool {
    headers
        .get_all("cookie")
        .iter()
        .filter_map(|v| v.to_str().ok())
        .flat_map(|v| v.split(';'))
        .any(|pair| {
            pair.trim()
                .split_once('=')
                .is_some_and(|(k, v)| k == "lumen_session" && !v.is_empty())
        })
}

pub(crate) async fn exchange(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    body: Bytes,
) -> Result<Response, ApiError> {
    let origin = headers.get("origin").and_then(|v| v.to_str().ok());
    if origin != Some(db.origin()) {
        return Err(crate::access::Error::Origin.into());
    }
    reject_retired_scope(&uri)?;
    let body: Exchange = parse(&body)?;
    if !ticket_text(&body.ticket) || !ticket_text(&body.verifier) || area(&body.app).is_none() {
        return Err(invalid());
    }
    if has_session_cookie(&headers) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Eine getrennte Lumen-App-Sitzung wird benötigt.",
        ));
    }
    let mut tx = db.registry_transaction().await?;
    let revision = live_device(&mut tx, body.user_id, body.device_id, &body.app).await?;
    let row = sqlx::query("SELECT user_id,device_id,origin,permissions_revision,app,challenge FROM desktop_app_logins WHERE token_hash=$1 AND expires>clock_timestamp() AND NOT consumed FOR UPDATE")
        .bind(digest(&body.ticket)).fetch_optional(&mut *tx).await?.ok_or(EXPIRED)?;
    let challenge: String = row.try_get("challenge")?;
    let proof = digest(&body.verifier);
    let bound = row.try_get::<Uuid, _>("user_id")? == body.user_id
        && row.try_get::<Uuid, _>("device_id")? == body.device_id
        && row.try_get::<&str, _>("origin")? == db.origin()
        && row.try_get::<i32, _>("permissions_revision")? == revision
        && row.try_get::<&str, _>("app")? == body.app;
    if !bound || !bool::from(challenge.as_bytes().ct_eq(proof.as_bytes())) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die App-Anmeldung gehört nicht zu dieser Geräteverbindung.",
        ));
    }
    // Renew only this app; the other app windows keep their cookies.
    sqlx::query("DELETE FROM sessions WHERE token_hash IN (SELECT session_hash FROM desktop_app_logins WHERE device_id=$1 AND app=$2)")
        .bind(body.device_id).bind(&body.app).execute(&mut *tx).await?;
    let (session, csrf) = (token(48)?, token(32)?);
    let hash = digest(&session);
    let expires: SqlJson<Value> = sqlx::query_scalar("INSERT INTO sessions(token_hash,user_id,csrf,expires,device_id) VALUES($1,$2,$3,now()+interval '15 minutes',$4) RETURNING to_jsonb(expires)")
        .bind(&hash).bind(body.user_id).bind(&csrf).bind(body.device_id).fetch_one(&mut *tx).await?;
    sqlx::query("UPDATE desktop_app_logins SET consumed=true,session_hash=$1 WHERE token_hash=$2")
        .bind(&hash)
        .bind(digest(&body.ticket))
        .execute(&mut *tx)
        .await?;
    // Session rotation can wait beyond the ticket deadline.
    let live: bool = sqlx::query_scalar("SELECT l.expires>clock_timestamp() AND s.expires>clock_timestamp() FROM desktop_app_logins l, sessions s WHERE l.token_hash=$1 AND s.token_hash=$2")
        .bind(digest(&body.ticket)).bind(&hash).fetch_one(&mut *tx).await?;
    if !live {
        return Err(EXPIRED);
    }
    tx.commit().await?;
    let access = if body.app == "compose" {
        "read"
    } else {
        "read_write"
    };
    let secure = std::env::var("LUMEN_COOKIE_SECURE").map_or(true, |v| v == "true");
    let cookie = format!(
        "lumen_session={session}; HttpOnly; Max-Age=900; Path=/; SameSite=strict{}",
        if secure { "; Secure" } else { "" }
    );
    let mut response = Json(json!({"csrf":csrf,"user_id":body.user_id,"device_id":body.device_id,"app":body.app,"access":access,"expires":expires.0})).into_response();
    response.headers_mut().insert(
        "set-cookie",
        HeaderValue::from_str(&cookie).map_err(|_| crate::access::Error::Database)?,
    );
    Ok(response)
}
