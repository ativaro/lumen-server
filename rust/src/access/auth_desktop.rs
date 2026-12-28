//! Paired desktop app sessions: native device proof issues a ticket, the app window exchanges it.
use super::auth_sessions::{
    anonymous, cookie, new_session, object, pattern, reply, secure_flag, text, token, urlsafe, uuid,
};
use super::{Database, Error, desktop_area, digest, single_header};
use crate::api::{ApiError, invalid};
use axum::{
    extract::{Request, State},
    http::{HeaderMap, StatusCode},
    response::Response,
};
use serde_json::{Map, Value, json};
use sqlx::{Postgres, Row, Transaction};
use subtle::ConstantTimeEq;
use uuid::Uuid;

const GONE_TICKET: ApiError = ApiError(
    StatusCode::GONE,
    "Die App-Anmeldung ist abgelaufen oder bereits verwendet.",
);

fn hex(byte: u8) -> bool {
    matches!(byte, b'0'..=b'9' | b'a'..=b'f')
}

/// Closed request objects like the previous `extra='forbid'` models.
fn only(body: &Map<String, Value>, keys: &[&str]) -> Result<(), ApiError> {
    if body.keys().all(|key| keys.contains(&key.as_str())) {
        Ok(())
    } else {
        Err(invalid())
    }
}

/// App name and its device area (`compose` → `translate`, …).
fn app(body: &Map<String, Value>, default: Option<&str>) -> Result<(String, String), ApiError> {
    let app = text(body, "app", 1, 16, default)?;
    let area = desktop_area(&app).ok_or_else(invalid)?.to_owned();
    Ok((app, area))
}

/// The bearer of a device proof, as its hash, with the previous `device_user` texts.
fn bearer_hash(headers: &HeaderMap) -> Result<String, ApiError> {
    let value = single_header(headers, "authorization").unwrap_or("");
    let (scheme, token) = value.split_once(' ').unwrap_or((value, ""));
    if !scheme.eq_ignore_ascii_case("bearer") {
        return Err(Error::MissingDeviceToken.into());
    }
    if token.is_empty() || token.chars().count() > 200 {
        return Err(Error::InvalidDeviceToken.into());
    }
    Ok(digest(token))
}

/// Proves the bearer in `tx`, holding the account and the device row until `tx` ends: user, device and whether
/// the proof was the person's own key of this desktop (`devices.seat_hash`). With `seat` false only the device
/// token proves.
async fn prove(
    tx: &mut Transaction<'static, Postgres>,
    hash: &str,
    seat: bool,
) -> Result<(Uuid, Uuid, bool), ApiError> {
    let user: Uuid = sqlx::query_scalar("SELECT u.id FROM users u WHERE u.active AND EXISTS(SELECT 1 FROM devices d WHERE d.user_id=u.id AND NOT d.revoked AND (d.token_hash=$1 OR ($2 AND d.kind='desktop' AND d.seat_hash=$1))) FOR SHARE OF u")
        .bind(hash).bind(seat).fetch_optional(&mut **tx).await?.ok_or(Error::RevokedDeviceToken)?;
    let (device, seated): (Uuid, Option<bool>) = sqlx::query_as(
        "SELECT id,($3 AND kind='desktop' AND seat_hash=$2 AND token_hash<>$2) FROM devices WHERE user_id=$1 AND NOT revoked AND (token_hash=$2 OR ($3 AND kind='desktop' AND seat_hash=$2)) FOR UPDATE",
    )
    .bind(user)
    .bind(hash)
    .bind(seat)
    .fetch_optional(&mut **tx)
    .await?
    .ok_or(Error::RevokedDeviceToken)?;
    Ok((user, device, seated.unwrap_or(false)))
}

/// Bearer device proof with the previous `device_user` texts; `last_seen` commits on its own. With `seat`
/// the proof may also be the person's own key of this desktop, and the third value says that it was: only a
/// ticket issues a session with it. A renewal takes the device token alone, so it can never upgrade a session.
async fn device_user(
    db: &Database,
    headers: &HeaderMap,
    seat: bool,
) -> Result<(Uuid, Uuid, bool), ApiError> {
    let hash = bearer_hash(headers)?;
    let mut tx = db.transaction().await?;
    let proved = prove(&mut tx, &hash, seat).await?;
    sqlx::query("UPDATE devices SET last_seen=now() WHERE id=$1")
        .bind(proved.1)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(proved)
}

/// The desktop's current grant revision for this app's area, locked for the request.
async fn live_device(
    tx: &mut Transaction<'static, Postgres>,
    user: Uuid,
    device: Uuid,
    area: &str,
) -> Result<i32, ApiError> {
    sqlx::query_scalar("SELECT d.permissions_revision FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=$1 AND d.user_id=$2 AND d.kind='desktop' AND NOT d.revoked AND u.active AND $3=ANY(d.capabilities) FOR UPDATE OF d FOR SHARE OF u")
        .bind(device).bind(user).bind(area).fetch_optional(&mut **tx).await?
        .ok_or(ApiError(StatusCode::FORBIDDEN, "Die App-Gerätefreigabe ist nicht verfügbar."))
}

pub(crate) async fn ticket(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    // The device token, or the person's own key of this desktop: the key marks the session as hers. A first proof
    // turns a stranger away before the body is read; the one the ticket rests on is made in the transaction that
    // writes it, so that a new pairing in between cannot leave a ticket marked by a key that is no longer valid.
    let hash = bearer_hash(request.headers())?;
    device_user(&db, request.headers(), true).await?;
    let body = object(request, false).await?;
    only(&body, &["challenge", "app"])?;
    let challenge = text(&body, "challenge", 64, 64, None)?;
    pattern(&challenge, 64, hex)?;
    let (app, area) = app(&body, Some("notes"))?;
    let ticket = token(32)?;
    let mut tx = db.transaction().await?;
    let (user, device, seated) = prove(&mut tx, &hash, true).await?;
    let revision = live_device(&mut tx, user, device, &area).await?;
    sqlx::query("DELETE FROM desktop_app_logins WHERE device_id=$1 AND expires<now() AND session_hash IS NULL")
        .bind(device).execute(&mut *tx).await?;
    sqlx::query("DELETE FROM desktop_app_logins WHERE device_id=$1 AND app=$2 AND NOT consumed")
        .bind(device)
        .bind(&app)
        .execute(&mut *tx)
        .await?;
    let expires: Value = sqlx::query_scalar("INSERT INTO desktop_app_logins(token_hash,user_id,device_id,challenge,origin,permissions_revision,app,seated) VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING to_jsonb(expires)")
        .bind(digest(&ticket)).bind(user).bind(device).bind(&challenge).bind(&db.origin)
        .bind(revision).bind(&app).bind(seated).fetch_one(&mut *tx).await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"ticket":ticket,"expires":expires}),
        None,
    ))
}

fn has_session_cookie(headers: &HeaderMap) -> bool {
    headers
        .get_all("cookie")
        .iter()
        .filter_map(|header| header.to_str().ok())
        .flat_map(|header| header.split(';'))
        .filter_map(|pair| pair.split_once('='))
        .any(|(key, value)| key.trim() == "lumen_session" && !matches!(value.trim(), "" | "\"\""))
}

/// A one-time ticket becomes a session that only its caller receives: with no caller it stays unused
/// (`telemetry::with_the_page`).
pub(crate) async fn exchange(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    crate::telemetry::with_the_page(exchange_run(db, request)).await
}

async fn exchange_run(db: Database, request: Request) -> Result<Response, ApiError> {
    let secure = secure_flag(request.headers());
    anonymous(&db, &request).await?;
    let signed_in = has_session_cookie(request.headers());
    let body = object(request, false).await?;
    only(
        &body,
        &["ticket", "verifier", "user_id", "device_id", "app"],
    )?;
    let ticket = text(&body, "ticket", 43, 43, None)?;
    pattern(&ticket, 43, urlsafe)?;
    let verifier = text(&body, "verifier", 43, 43, None)?;
    pattern(&verifier, 43, urlsafe)?;
    let user = uuid(&body, "user_id")?.ok_or_else(invalid)?;
    let device = uuid(&body, "device_id")?.ok_or_else(invalid)?;
    let (app, area) = app(&body, Some("notes"))?;
    if signed_in {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Eine getrennte Lumen-App-Sitzung wird benötigt.",
        ));
    }
    let mut tx = db.transaction().await?;
    let revision = live_device(&mut tx, user, device, &area).await?;
    let ticket_hash = digest(&ticket);
    let row = sqlx::query("SELECT user_id,device_id,origin,permissions_revision,app,challenge FROM desktop_app_logins WHERE token_hash=$1 AND expires>clock_timestamp() AND NOT consumed FOR UPDATE")
        .bind(&ticket_hash).fetch_optional(&mut *tx).await?.ok_or(GONE_TICKET)?;
    let challenge: String = row.try_get("challenge")?;
    if row.try_get::<Uuid, _>("user_id")? != user
        || row.try_get::<Uuid, _>("device_id")? != device
        || row.try_get::<String, _>("origin")? != db.origin
        || row.try_get::<i32, _>("permissions_revision")? != revision
        || row.try_get::<String, _>("app")? != app
        || !bool::from(challenge.as_bytes().ct_eq(digest(&verifier).as_bytes()))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die App-Anmeldung gehört nicht zu dieser Geräteverbindung.",
        ));
    }
    // Renew only this app; the other app windows keep their cookies.
    sqlx::query("DELETE FROM sessions WHERE token_hash IN (SELECT session_hash FROM desktop_app_logins WHERE device_id=$1 AND app=$2)")
        .bind(device).bind(&app).execute(&mut *tx).await?;
    let (session, csrf) = new_session(&mut tx, user).await?;
    let session_hash = digest(&session);
    let expires: Value = sqlx::query_scalar("UPDATE sessions SET device_id=$1,expires=now()+interval '15 minutes' WHERE token_hash=$2 RETURNING to_jsonb(expires)")
        .bind(device).bind(&session_hash).fetch_one(&mut *tx).await?;
    sqlx::query("UPDATE desktop_app_logins SET consumed=true,session_hash=$1 WHERE token_hash=$2")
        .bind(&session_hash)
        .bind(&ticket_hash)
        .execute(&mut *tx)
        .await?;
    // Session rotation can wait beyond the ticket deadline; recheck both clocks before commit.
    let live: bool = sqlx::query_scalar("SELECT a.expires>clock_timestamp() AND s.expires>clock_timestamp() FROM desktop_app_logins a, sessions s WHERE a.token_hash=$1 AND s.token_hash=$2")
        .bind(&ticket_hash).bind(&session_hash).fetch_one(&mut *tx).await?;
    if !live {
        return Err(GONE_TICKET);
    }
    tx.commit().await?;
    let access = if app == "compose" {
        "read"
    } else {
        "read_write"
    };
    Ok(reply(
        StatusCode::OK,
        json!({"csrf":csrf,"user_id":user,"device_id":device,"app":app,"access":access,"expires":expires}),
        Some(cookie(&session, 900, secure)),
    ))
}

pub(crate) async fn renew(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    // The device token alone: a renewal keeps the session as it was issued, seated or not.
    let (user, device, _) = device_user(&db, request.headers(), false).await?;
    let body = object(request, false).await?;
    only(&body, &["app", "session_hash"])?;
    let (app, area) = app(&body, None)?;
    let session_hash = text(&body, "session_hash", 64, 64, None)?;
    pattern(&session_hash, 64, hex)?;
    let mut tx = db.transaction().await?;
    let revision = live_device(&mut tx, user, device, &area).await?;
    let found: Option<String> = sqlx::query_scalar("SELECT s.token_hash FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash WHERE a.session_hash=$1 AND a.user_id=$2 AND a.device_id=$3 AND a.app=$4 AND a.origin=$5 AND a.permissions_revision=$6 AND a.consumed AND s.user_id=a.user_id AND s.device_id=a.device_id FOR UPDATE OF s FOR SHARE OF a")
        .bind(&session_hash).bind(user).bind(device).bind(&app).bind(&db.origin).bind(revision)
        .fetch_optional(&mut *tx).await?;
    let Some(found) = found else {
        return Err(ApiError(
            StatusCode::GONE,
            "Die App-Sitzung ist beendet oder nicht mehr freigegeben.",
        ));
    };
    // Native device proof renews this existing app only; logout/rotation deletes that proof.
    let expires: Value = sqlx::query_scalar("UPDATE sessions SET expires=clock_timestamp()+interval '15 minutes' WHERE token_hash=$1 RETURNING to_jsonb(expires)")
        .bind(found).fetch_one(&mut *tx).await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"user_id":user,"device_id":device,"app":app,"expires":expires}),
        None,
    ))
}
