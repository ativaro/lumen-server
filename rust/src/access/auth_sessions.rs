//! Browser session creation and revocation keep the existing token, hash and cookie formats.
use super::{
    Database, Device, Error, RequestTransaction, Scope, digest, session_hash, single_header,
};
use crate::api::{ApiError, invalid};
use axum::{
    Json,
    extract::{ConnectInfo, Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri, header},
    response::{IntoResponse, Response},
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use ring::rand::{SecureRandom, SystemRandom};
use serde_json::{Map, Value, json};
use sqlx::{Postgres, Row, Transaction};
use std::net::{IpAddr, SocketAddr};
use std::sync::OnceLock;
use subtle::ConstantTimeEq;
use uuid::Uuid;
use zeroize::Zeroizing;

const DUMMY: &str = "$argon2id$v=19$m=65536,t=3,p=4$mzMb/n0fv5+8WRsVtKn3ew$dqDIihM27K46jcUjryJ9mQ+EhLoIQ7osdd1nMpgq6Cc";
const LOGIN_FAILED: ApiError = ApiError(StatusCode::UNAUTHORIZED, "Anmeldung fehlgeschlagen.");
const ADMIN: ApiError = ApiError(StatusCode::FORBIDDEN, "Nur für die Serververwaltung.");
const OWN_ACCOUNT: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Du kannst dein eigenes Konto hier weder ändern noch sperren.",
);
const NO_ACCOUNT: ApiError = ApiError(StatusCode::NOT_FOUND, "Konto nicht gefunden.");
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Das Konto hat sich geändert. Bitte lade die Liste neu.",
);
const SHORT: &str = "Bitte eine Passphrase mit mindestens 14 Zeichen verwenden.";

/// Which paired-session kinds may use a lifecycle route; browser sessions always may.
#[derive(Clone, Copy)]
pub(super) enum Mobile {
    Any,
    Capability(&'static str),
    Deny,
}

pub(crate) fn token(bytes: usize) -> Result<String, ApiError> {
    let mut raw = Zeroizing::new(vec![0u8; bytes]);
    SystemRandom::new()
        .fill(&mut raw)
        .map_err(|_| ApiError::from(Error::Database))?;
    Ok(URL_SAFE_NO_PAD.encode(&*raw))
}

pub(super) fn hash(value: &str) -> String {
    digest(value)
}

/// The one gateway address whose `X-Forwarded-For` is believed, like uvicorn's `FORWARDED_ALLOW_IPS`.
static TRUSTED_PROXY: OnceLock<Option<IpAddr>> = OnceLock::new();

/// Read once at API startup. Anything but exactly one IP address trusts no proxy.
pub fn trust_forwarding_proxy() {
    let trusted = std::env::var("FORWARDED_ALLOW_IPS")
        .ok()
        .and_then(|value| value.trim().parse::<IpAddr>().ok())
        .map(|address| address.to_canonical());
    if trusted.is_none() {
        eprintln!(
            "lumen-backend warning: FORWARDED_ALLOW_IPS is not one proxy IP address; login budgets use the TCP peer"
        );
    }
    let _ = TRUSTED_PROXY.set(trusted);
}

/// Budget key source: the TCP peer, or the gateway's single client entry when the peer is the gateway.
pub(super) fn peer(request: &Request) -> String {
    let Some(tcp) = request
        .extensions()
        .get::<ConnectInfo<SocketAddr>>()
        .map(|info| info.0.ip().to_canonical())
    else {
        return "unknown".into();
    };
    if TRUSTED_PROXY.get().copied().flatten() != Some(tcp) {
        return tcp.to_string();
    }
    forwarded(request.headers()).unwrap_or(tcp).to_string()
}

/// Exactly one header whose entries are all IP addresses; the gateway's own entry is the rightmost.
fn forwarded(headers: &HeaderMap) -> Option<IpAddr> {
    let entries = single_header(headers, "x-forwarded-for")?
        .split(',')
        .map(|entry| entry.trim().parse::<IpAddr>().ok())
        .collect::<Option<Vec<_>>>()?;
    entries.last().map(|address| address.to_canonical())
}

/// Unauthenticated API writes keep the release origin boundary of the browser API.
pub(super) fn anonymous<'a>(
    db: &'a Database,
    request: &'a Request,
) -> impl Future<Output = Result<String, ApiError>> + 'a {
    let api = request.uri().path().starts_with("/api/");
    let headers = request.headers();
    let peer = peer(request);
    async move {
        if api {
            db.check_origin(headers).await?;
        }
        Ok(peer)
    }
}

fn account_key(peer: &str, subject: &str) -> String {
    format!("account:{peer}:{}", subject.to_lowercase())
}

/// Shared brute-force budget with the Python security routes: 100 per peer, 10 per peer+subject.
/// Every attempt is counted before its check, so concurrent tries cannot pass the budget; a complete
/// sign-in then takes its own count back (`forgive`), and so do an accepted invitation and a paired phone
/// (`give_back`), so only failures add up. Answers the ends of the two windows that counted this attempt:
/// the peer's and the subject's.
pub(super) async fn limit(
    db: &Database,
    peer: &str,
    subject: &str,
) -> Result<[String; 2], ApiError> {
    let mut tx = db.transaction().await?;
    sqlx::query("DELETE FROM login_limits WHERE until<now()-interval '1 day'")
        .execute(&mut *tx)
        .await?;
    let mut exceeded = false;
    let mut windows = [String::new(), String::new()];
    let budgets = [
        (format!("ip:{peer}"), 100),
        (account_key(peer, subject), 10),
    ];
    for ((value, budget), window) in budgets.into_iter().zip(&mut windows) {
        let (attempts, until): (i32, String) = sqlx::query_as("INSERT INTO login_limits VALUES ($1,1,now()+interval '10 minutes') ON CONFLICT(key) DO UPDATE SET attempts=CASE WHEN login_limits.until<now() THEN 1 ELSE login_limits.attempts+1 END, until=CASE WHEN login_limits.until<now() THEN now()+interval '10 minutes' ELSE login_limits.until END RETURNING attempts,until::text")
            .bind(digest(&value)).fetch_one(&mut *tx).await?;
        exceeded |= attempts > budget;
        *window = until;
    }
    tx.commit().await?;
    if exceeded {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Zu viele Versuche. Bitte in zehn Minuten erneut versuchen.",
        ));
    }
    Ok(windows)
}

/// A success that is no sign-in takes only its own attempt back: from the peer, and with `shared` from
/// the counter that everybody behind that address uses for this subject. Nothing is cleared, so what
/// others failed with stays counted. Only within the windows that counted it.
/// attempts still being checked count against the shared ten, so more than ten successes at
/// the very same moment from one address are refused; a budget of its own for them if that ever happens.
pub(super) async fn give_back(
    db: &Database,
    peer: &str,
    shared: Option<&str>,
    [address, subject]: &[String; 2],
) -> Result<(), ApiError> {
    sqlx::query("UPDATE login_limits SET attempts=attempts-1 WHERE (key=$1 AND until=$2::text::timestamptz) OR (key=$3 AND until=$4::text::timestamptz)")
        .bind(digest(&format!("ip:{peer}")))
        .bind(address)
        .bind(shared.map(|shared| digest(&account_key(peer, shared))))
        .bind(subject)
        .execute(&db.pool)
        .await?;
    Ok(())
}

/// A complete sign-in (password and second factor) or a recovery clears the failed sign-ins of this peer and
/// account, and takes its own attempt back from the peer: what an address may try is used up by failures only.
/// Only within the window that counted it, so that it never gives back a failure of a later one.
/// A locked account never signs in: `limit` refuses it before the password is checked. A recovery has a
/// count of its own and so lifts that lock.
pub(super) async fn forgive(
    db: &Database,
    peer: &str,
    subject: &str,
    window: &str,
) -> Result<(), ApiError> {
    sqlx::query("WITH cleared AS (DELETE FROM login_limits WHERE key=$1) UPDATE login_limits SET attempts=attempts-1 WHERE key=$2 AND until=$3::text::timestamptz")
        .bind(digest(&account_key(peer, subject)))
        .bind(digest(&format!("ip:{peer}")))
        .bind(window)
        .execute(&db.pool)
        .await?;
    Ok(())
}

/// Authenticate, then apply the Mobile/Desktop route grants the Python dependency enforced.
pub(super) async fn user(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    mobile: Mobile,
    desktop: bool,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Profile).await?;
    match (&tx.session.device, mobile) {
        (Device::Browser, _) | (Device::Mobile(_), Mobile::Any) => {}
        (Device::Mobile(_), Mobile::Capability(area))
            if tx.session.capabilities.iter().any(|value| value == area) => {}
        (Device::Mobile(_), Mobile::Capability(_)) => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ));
        }
        (Device::Mobile(_), Mobile::Deny) => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
            ));
        }
        (Device::Desktop { .. }, _) if desktop => {}
        _ => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
            ));
        }
    }
    // Lifecycle tables are server-owned; the authenticated fences stay held in this transaction.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    Ok(tx)
}

pub(super) fn mobile_device(tx: &RequestTransaction) -> Option<Uuid> {
    match tx.session.device {
        Device::Mobile(id) => Some(id),
        _ => None,
    }
}

/// A bounded JSON object; validation failures never echo submitted values.
pub(super) async fn object(
    request: Request,
    optional: bool,
) -> Result<Map<String, Value>, ApiError> {
    let bytes = tokio::time::timeout(
        std::time::Duration::from_secs(30),
        axum::body::to_bytes(request.into_body(), 64 * 1024),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    if optional && bytes.iter().all(u8::is_ascii_whitespace) {
        return Ok(Map::new());
    }
    match serde_json::from_slice(&bytes).map_err(|_| invalid())? {
        Value::Object(map) => Ok(map),
        Value::Null if optional => Ok(Map::new()),
        _ => Err(invalid()),
    }
}

pub(super) fn text(
    body: &Map<String, Value>,
    key: &str,
    min: usize,
    max: usize,
    default: Option<&str>,
) -> Result<String, ApiError> {
    let value = match (body.get(key), default) {
        (None, Some(value)) => value,
        (Some(Value::String(value)), _) => value.as_str(),
        _ => return Err(invalid()),
    };
    if !(min..=max).contains(&value.chars().count()) {
        return Err(invalid());
    }
    Ok(value.to_owned())
}

pub(super) fn uuid(body: &Map<String, Value>, key: &str) -> Result<Option<Uuid>, ApiError> {
    match body.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(value)) => value.parse().map(Some).map_err(|_| invalid()),
        _ => Err(invalid()),
    }
}

pub(super) fn pattern(value: &str, len: usize, allowed: fn(u8) -> bool) -> Result<(), ApiError> {
    if value.len() == len && value.bytes().all(allowed) {
        Ok(())
    } else {
        Err(invalid())
    }
}

pub(super) fn urlsafe(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-'
}

pub(super) fn path_id(value: &str) -> Result<Uuid, ApiError> {
    value.parse().map_err(|_| invalid())
}

// Session writes require a checked Origin. A proxy can only add Secure, never remove it.
pub(super) fn secure_flag(headers: &HeaderMap) -> &'static str {
    if single_header(headers, "origin").is_some_and(|origin| origin.starts_with("https://"))
        || single_header(headers, "x-forwarded-proto") == Some("https")
        || std::env::var("LUMEN_COOKIE_SECURE").map_or(true, |value| value == "true")
    {
        "; Secure"
    } else {
        ""
    }
}

pub(super) fn cookie(token: &str, max_age: u32, secure: &str) -> String {
    format!("lumen_session={token}; HttpOnly; Max-Age={max_age}; Path=/; SameSite=strict{secure}")
}

pub(super) fn reply(status: StatusCode, value: Value, cookie: Option<String>) -> Response {
    let mut response = (status, [("cache-control", "no-store")], Json(value)).into_response();
    if let Some(cookie) = cookie.and_then(|value| value.parse().ok()) {
        response.headers_mut().insert(header::SET_COOKIE, cookie);
    }
    response
}

pub(super) async fn new_session(
    tx: &mut Transaction<'static, Postgres>,
    user: Uuid,
) -> Result<(String, String), ApiError> {
    let (token, csrf) = (token(48)?, token(32)?);
    sqlx::query("INSERT INTO sessions(token_hash,user_id,csrf,expires) VALUES ($1,$2,$3,clock_timestamp()+interval '7 days')")
        .bind(digest(&token)).bind(user).bind(&csrf).execute(&mut **tx).await?;
    Ok((token, csrf))
}

fn email(value: &str) -> bool {
    let Some((local, domain)) = value.split_once('@') else {
        return false;
    };
    let domain: Vec<char> = domain.chars().collect();
    !local.is_empty()
        && !value.chars().any(char::is_whitespace)
        && !domain.contains(&'@')
        && domain.len() >= 3
        && domain[1..domain.len() - 1].contains(&'.')
}

struct Credentials {
    email: String,
    password: Zeroizing<String>,
    code: String,
}

fn credentials(body: &Map<String, Value>) -> Result<Credentials, ApiError> {
    let email = text(body, "email", 3, 254, None)?;
    if !self::email(&email) {
        return Err(invalid());
    }
    Ok(Credentials {
        email,
        password: Zeroizing::new(text(body, "password", 1, 512, None)?),
        code: text(body, "code", 0, 80, Some(""))?,
    })
}

async fn create_user(
    tx: &mut Transaction<'static, Postgres>,
    turn: crate::passwords::Turn,
    email: &str,
    name: &str,
    password: Zeroizing<String>,
    admin: bool,
) -> Result<Result<Uuid, &'static str>, ApiError> {
    if !(14..=512).contains(&password.chars().count()) {
        return Ok(Err(SHORT));
    }
    let id = Uuid::new_v4();
    let encoded = crate::passwords::hash(turn, password).await?;
    let saved =
        sqlx::query("INSERT INTO users(id,email,name,password_hash,admin) VALUES ($1,$2,$3,$4,$5)")
            .bind(id)
            .bind(email.to_lowercase().trim())
            .bind(name.trim())
            .bind(encoded)
            .bind(admin)
            .execute(&mut **tx)
            .await;
    match saved {
        Ok(_) => Ok(Ok(id)),
        Err(sqlx::Error::Database(error)) if error.code().as_deref() == Some("23505") => Ok(Err(
            "Konto konnte nicht angelegt werden. Passphrase und E-Mail prüfen.",
        )),
        Err(error) => Err(error.into()),
    }
}

pub(super) fn base32(secret: &str) -> Option<Vec<u8>> {
    let (mut bits, mut value, mut out) = (0u32, 0u32, Vec::new());
    for byte in secret.trim_end_matches('=').bytes() {
        let digit = match byte.to_ascii_uppercase() {
            c @ b'A'..=b'Z' => c - b'A',
            c @ b'2'..=b'7' => c - b'2' + 26,
            _ => return None,
        };
        value = (value << 5) | u32::from(digit);
        bits += 5;
        if bits >= 8 {
            bits -= 8;
            out.push((value >> bits) as u8);
            value &= (1 << bits) - 1;
        }
    }
    Some(out)
}

/// RFC 6238 SHA-1/6 digits/30 s, identical to the pyotp defaults stored secrets use.
pub(super) fn totp(key: &[u8], counter: i64) -> String {
    let key = ring::hmac::Key::new(ring::hmac::HMAC_SHA1_FOR_LEGACY_USE_ONLY, key);
    let mac = ring::hmac::sign(&key, &counter.to_be_bytes());
    let mac = mac.as_ref();
    let offset = usize::from(mac[19] & 0x0f);
    let code = (u32::from(mac[offset] & 0x7f) << 24)
        | (u32::from(mac[offset + 1]) << 16)
        | (u32::from(mac[offset + 2]) << 8)
        | u32::from(mac[offset + 3]);
    format!("{:06}", code % 1_000_000)
}

/// The step of the window `now-1, now, now+1` above `used` whose code this is, in that order.
pub(super) fn matched(key: &[u8], code: &str, now: i64, used: i64) -> Option<i64> {
    [now - 1, now, now + 1]
        .into_iter()
        .find(|step| *step > used && bool::from(totp(key, *step).as_bytes().ct_eq(code.as_bytes())))
}

/// One row of the second factor log (migration 236): account, event, result and, for an accepted one-time
/// code, the matched step relative to the server's. Never the code or the secret.
pub(super) async fn note(
    tx: &mut Transaction<'static, Postgres>,
    user: Uuid,
    event: &str,
    accepted: bool,
    window: Option<i64>,
) -> Result<(), ApiError> {
    sqlx::query("WITH old AS (DELETE FROM second_factor_log WHERE created<now()-interval '90 days') INSERT INTO second_factor_log(user_id,event,accepted,matched_window) VALUES ($1,$2,$3,$4)")
        .bind(user)
        .bind(event)
        .bind(accepted)
        .bind(window.map(|offset| offset as i16))
        .execute(&mut **tx)
        .await?;
    Ok(())
}

pub(super) async fn second_factor(
    tx: &mut Transaction<'static, Postgres>,
    user: Uuid,
    cipher: Option<String>,
    used: i64,
    code: &str,
) -> Result<bool, ApiError> {
    let Some(cipher) = cipher else {
        return Ok(true);
    };
    let otp = code.len() == 6 && code.bytes().all(|b| b.is_ascii_digit());
    if otp {
        let secret = crate::file_storage::decrypt_secret(&cipher)?;
        let key = std::str::from_utf8(&secret)
            .ok()
            .and_then(base32)
            .map(Zeroizing::new)
            .ok_or_else(|| ApiError::from(Error::Database))?;
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0, |value| value.as_secs() as i64)
            / 30;
        if let Some(candidate) = matched(&key, code, now, used) {
            let updated = sqlx::query(
                "UPDATE users SET totp_counter=$1 WHERE id=$2 AND totp_counter<$1 RETURNING id",
            )
            .bind(candidate)
            .bind(user)
            .fetch_optional(&mut **tx)
            .await?;
            let accepted = updated.is_some();
            note(
                tx,
                user,
                "sign_in",
                accepted,
                accepted.then_some(candidate - now),
            )
            .await?;
            return Ok(accepted);
        }
    }
    // Only a code she keeps: the one inside a password link sets a password and is no second factor.
    let row = sqlx::query(
        "DELETE FROM recovery_codes WHERE user_id=$1 AND code_hash=$2 AND expires IS NULL RETURNING user_id",
    )
    .bind(user)
    .bind(digest(&code.trim().to_uppercase()))
    .fetch_optional(&mut **tx)
    .await?;
    // An empty code is the first step of a sign-in that then asks for the second factor: not a check.
    if !code.is_empty() {
        let event = if otp && row.is_none() {
            "sign_in"
        } else {
            "recovery_code"
        };
        note(tx, user, event, row.is_some(), None).await?;
    }
    Ok(row.is_some())
}

/// Password and second factor; on success the session is committed before any device binding. The session
/// is only in the answer and a recovery code is used up with it: with no caller to receive it nothing is used
/// (`telemetry::with_the_page`).
pub(super) async fn sign_in(
    db: &Database,
    request: Request,
) -> Result<(Uuid, String, String), ApiError> {
    crate::telemetry::with_the_page(sign_in_run(db, request)).await
}

async fn sign_in_run(db: &Database, request: Request) -> Result<(Uuid, String, String), ApiError> {
    let peer = anonymous(db, &request).await?;
    let body = credentials(&object(request, false).await?)?;
    let [window, _] = limit(db, &peer, &body.email).await?;
    // Waited for before the account is read: the check meets the password as it stands then.
    let turn = crate::passwords::turn().await?;
    let user = sqlx::query(
        "SELECT id,password_hash,active,totp_cipher,totp_counter FROM users WHERE email=$1",
    )
    .bind(body.email.to_lowercase())
    .fetch_optional(&db.pool)
    .await?;
    let encoded = match &user {
        Some(row) => row.try_get::<String, _>("password_hash")?,
        None => DUMMY.to_owned(),
    };
    let valid = crate::passwords::verify(turn, encoded.clone(), body.password).await?;
    let Some(user) = user.filter(|row| valid && row.get::<bool, _>("active")) else {
        return Err(LOGIN_FAILED);
    };
    let id: Uuid = user.try_get("id")?;
    let cipher: Option<String> = user.try_get("totp_cipher")?;
    let mut tx = db.transaction().await?;
    if !second_factor(
        &mut tx,
        id,
        cipher.clone(),
        user.try_get("totp_counter")?,
        &body.code,
    )
    .await?
    {
        // Keeps only the log row: a refused check changed nothing else.
        tx.commit().await?;
        return Err(ApiError(
            StatusCode::UNAUTHORIZED,
            "Zweiten Faktor oder Wiederherstellungscode prüfen.",
        ));
    }
    // The check above held nothing. A new password, a recovery and a lock of the account end her sign-ins: one that
    // ran since is seen here, one that runs now waits for this session and ends it with the others. Shared, so what
    // her running requests hold on the account does not stand in the way.
    if sqlx::query("SELECT 1 FROM users WHERE id=$1 AND password_hash=$2 AND totp_cipher IS NOT DISTINCT FROM $3 AND active FOR SHARE")
        .bind(id)
        .bind(encoded)
        .bind(cipher)
        .fetch_optional(&mut *tx)
        .await?
        .is_none()
    {
        return Err(LOGIN_FAILED);
    }
    let (token, csrf) = new_session(&mut tx, id).await?;
    tx.commit().await?;
    forgive(db, &peer, &body.email, &window).await?;
    Ok((id, token, csrf))
}

pub async fn login(State(db): State<Database>, request: Request) -> Result<Response, ApiError> {
    let secure = secure_flag(request.headers());
    let (_, token, csrf) = sign_in(&db, request).await?;
    Ok(reply(
        StatusCode::OK,
        json!({"csrf":csrf}),
        Some(cookie(&token, 604800, secure)),
    ))
}

struct Registration {
    credentials: Credentials,
    name: String,
    token: Zeroizing<String>,
}

fn registration(body: &Map<String, Value>) -> Result<Registration, ApiError> {
    Ok(Registration {
        credentials: credentials(body)?,
        name: text(body, "name", 1, 80, None)?,
        token: Zeroizing::new(text(body, "token", 1, 256, None)?),
    })
}

async fn verify_setup(db: &Database, peer: &str, value: &str) -> Result<(), ApiError> {
    let windows = limit(db, peer, "setup").await?;
    let expected = Zeroizing::new(std::env::var("LUMEN_SETUP_TOKEN").unwrap_or_default());
    if expected.is_empty() || !bool::from(value.as_bytes().ct_eq(expected.as_bytes())) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Der Einrichtungscode stimmt nicht.",
        ));
    }
    give_back(db, peer, Some("setup"), &windows).await
}

async fn setup_lock(db: &Database) -> Result<Transaction<'static, Postgres>, ApiError> {
    let mut tx = db.transaction().await?;
    sqlx::query("SELECT pg_advisory_xact_lock(86249002)")
        .execute(&mut *tx)
        .await?;
    if sqlx::query("SELECT 1 FROM users WHERE admin")
        .fetch_optional(&mut *tx)
        .await?
        .is_some()
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Einrichtung ist bereits abgeschlossen.",
        ));
    }
    Ok(tx)
}

pub async fn restore(State(db): State<Database>, request: Request) -> Result<Response, ApiError> {
    let peer = anonymous(&db, &request).await?;
    if request.headers().contains_key(header::AUTHORIZATION)
        || session_hash(request.headers()).is_ok()
    {
        return Err(Error::Scope.into());
    }
    let mut body = object(request, false).await?;
    let token = body.remove("token").ok_or_else(invalid)?;
    verify_setup(&db, &peer, token.as_str().ok_or_else(invalid)?).await?;
    let action = body
        .get("action")
        .and_then(Value::as_str)
        .ok_or_else(invalid)?;
    // `host_key` reads what a device offers, without a login, for a sheet whose device has a new key. The
    // shared request refuses the other actions in a cluster; this one the administration needs there.
    if !matches!(
        action,
        "availability" | "host_key" | "list" | "details" | "restore"
    ) || action == "host_key" && !crate::server_updates::local_installation()
    {
        return Err(invalid());
    }
    // Serialize acceptance with first account creation. The updater writes
    // the running marker before it acknowledges the selection.
    let accepting = action == "restore";
    let mut tx = if accepting {
        let mut lock = setup_lock(&db).await?;
        // The local handover can outlast the regular 15-second idle limit.
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout = '125s'")
            .execute(&mut *lock)
            .await?;
        lock
    } else {
        db.transaction().await?
    };
    if sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT FROM users)")
        .fetch_one(&mut *tx)
        .await?
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Einrichtung ist bereits abgeschlossen.",
        ));
    }
    // Only local acceptance needs the lock. Listing can take several
    // minutes and acceptance independently checks the empty installation.
    let lock = if accepting {
        Some(tx)
    } else {
        tx.commit().await?;
        None
    };
    let result = crate::server_backup::request(Value::Object(body)).await?;
    if let Some(lock) = lock {
        lock.commit().await?;
    }
    Ok(reply(StatusCode::OK, result, None))
}

pub async fn setup(State(db): State<Database>, request: Request) -> Result<Response, ApiError> {
    let secure = secure_flag(request.headers());
    let peer = anonymous(&db, &request).await?;
    let body = registration(&object(request, false).await?)?;
    verify_setup(&db, &peer, &body.token).await?;
    let turn = crate::passwords::turn().await?;
    let mut tx = setup_lock(&db).await?;
    if crate::server_updates::restoring() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Lumen holt die Sicherung gerade zurück.",
        ));
    }
    let id = match create_user(
        &mut tx,
        turn,
        &body.credentials.email,
        &body.name,
        body.credentials.password,
        true,
    )
    .await?
    {
        Ok(id) => id,
        Err(SHORT) => return Err(ApiError(StatusCode::BAD_REQUEST, SHORT)),
        Err(_) => return Err(Error::Database.into()),
    };
    if std::env::var("LUMEN_GUIDED_SETUP").as_deref() == Ok("1") {
        sqlx::query("INSERT INTO installation_setup(user_id) VALUES($1)")
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    let (token, csrf) = new_session(&mut tx, id).await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"csrf":csrf}),
        Some(cookie(&token, 604800, secure)),
    ))
}

pub async fn accept(State(db): State<Database>, request: Request) -> Result<Response, ApiError> {
    let secure = secure_flag(request.headers());
    let peer = anonymous(&db, &request).await?;
    let body = registration(&object(request, false).await?)?;
    let windows = limit(&db, &peer, "invite").await?;
    let turn = crate::passwords::turn().await?;
    let mut tx = db.transaction().await?;
    let invitation = digest(&body.token);
    if sqlx::query("SELECT i.token_hash FROM invitations i JOIN users u ON u.id=i.created_by WHERE i.token_hash=$1 AND NOT i.used AND i.expires>now() AND u.active AND u.admin FOR UPDATE OF i FOR SHARE OF u")
        .bind(&invitation).fetch_optional(&mut *tx).await?.is_none()
    {
        return Err(ApiError(StatusCode::BAD_REQUEST, "Einladung ungültig oder abgelaufen."));
    }
    let Ok(id) = create_user(
        &mut tx,
        turn,
        &body.credentials.email,
        &body.name,
        body.credentials.password,
        false,
    )
    .await?
    else {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Konto konnte nicht angelegt werden. Passphrase und E-Mail prüfen.",
        ));
    };
    sqlx::query("UPDATE invitations SET used=true WHERE token_hash=$1")
        .bind(&invitation)
        .execute(&mut *tx)
        .await?;
    let (token, csrf) = new_session(&mut tx, id).await?;
    tx.commit().await?;
    // An invitation works once: the accepted one costs the address nothing.
    give_back(&db, &peer, Some("invite"), &windows).await?;
    Ok(reply(
        StatusCode::OK,
        json!({"csrf":csrf}),
        Some(cookie(&token, 604800, secure)),
    ))
}

pub async fn logout(State(db): State<Database>, headers: HeaderMap) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::POST, Mobile::Any, true).await?;
    if let Some(device) = mobile_device(&tx) {
        let owner = tx.session.id;
        sqlx::query("UPDATE devices SET revoked=true,disconnected_at=coalesce(disconnected_at,now()) WHERE id=$1 AND user_id=$2")
            .bind(device).bind(owner).execute(tx.connection()).await?;
    }
    sqlx::query("DELETE FROM sessions WHERE token_hash=$1")
        .bind(session_hash(&headers)?)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"ok":true}),
        Some(format!(
            "lumen_session=\"\"; expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; Path=/; SameSite=lax{}",
            secure_flag(&headers)
        )),
    ))
}

// Take the setup/administration lock BEFORE session_transaction locks the actor.
// Otherwise two administrators could each hold the other's target FOR SHARE.
pub(super) async fn admin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let tx = if method == Method::POST {
        db.check_origin(headers).await?;
        let hash = session_hash(headers)?;
        let mut tx = db.transaction().await?;
        sqlx::query("SELECT pg_advisory_xact_lock(86249002)")
            .execute(&mut *tx)
            .await?;
        let mut request = db
            .session_transaction(tx, &hash, Some((headers, true)), Scope::Profile, true)
            .await?;
        sqlx::query("RESET ROLE")
            .execute(request.connection())
            .await?;
        request
    } else {
        user(db, headers, method, Mobile::Deny, false).await?
    };
    if !tx.session.admin || !matches!(tx.session.device, Device::Browser) {
        return Err(ADMIN);
    }
    Ok(tx)
}

#[derive(serde::Deserialize)]
struct Page {
    after: Option<Uuid>,
    before: Option<i64>,
}

pub async fn people(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    let mut tx = admin(&db, &headers, &Method::GET).await?;
    let after = Query::<Page>::try_from_uri(&uri)
        .map_err(|_| invalid())?
        .after;
    let rows: Value = sqlx::query_scalar(
        "SELECT coalesce(jsonb_agg(to_jsonb(p) ORDER BY name,id),'[]') FROM (
            SELECT id,name,email,admin,active,created,
              coalesce((SELECT max(h.id) FROM people_history h WHERE h.target_id=u.id AND h.kind<>'password_link'),0) AS version,
              CASE WHEN id=$1 THEN ARRAY[]::text[] WHEN active THEN ARRAY['role','disable','password'] ELSE ARRAY['enable'] END AS actions
            FROM users u WHERE $2::uuid IS NULL OR (name,id) > (SELECT name,id FROM users WHERE id=$2)
            ORDER BY name,id LIMIT 200
        ) p")
        .bind(tx.session.id).bind(after).fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, rows, None))
}

pub async fn history(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    let mut tx = admin(&db, &headers, &Method::GET).await?;
    let before = Query::<Page>::try_from_uri(&uri)
        .map_err(|_| invalid())?
        .before;
    let mut items: Vec<Value> = sqlx::query_scalar(
        "SELECT to_jsonb(h) FROM people_history h WHERE $1::bigint IS NULL OR id<$1 ORDER BY id DESC LIMIT 9")
        .bind(before).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    let next = if items.len() > 8 {
        items.pop();
        items.last().and_then(|row| row["id"].as_i64())
    } else {
        None
    };
    Ok(reply(
        StatusCode::OK,
        json!({"items":items,"next":next}),
        None,
    ))
}

pub async fn invite(State(db): State<Database>, headers: HeaderMap) -> Result<Response, ApiError> {
    let mut tx = admin(&db, &headers, &Method::POST).await?;
    let main = Database::main_on(tx.connection(), db.origin()).await?;
    let token = token(32)?;
    let owner = tx.session.id;
    sqlx::query("INSERT INTO invitations VALUES ($1,$2,clock_timestamp()+interval '2 days',false)")
        .bind(digest(&token))
        .bind(owner)
        .execute(tx.connection())
        .await?;
    sqlx::query("INSERT INTO people_history(actor_id,kind) VALUES ($1,'invite')")
        .bind(owner)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(reply(
        StatusCode::OK,
        json!({"token":token,"expires_hours":48,"main_address":main}),
        None,
    ))
}

/// „Link für neues Passwort“: the link of `password-link`, made by the administration for another person. It is only
/// in this answer; with no caller to receive it none is made (`telemetry::with_the_page`). The person is told, and her
/// sign-in protocol and the change log name who made it.
pub async fn password_link_for(
    State(db): State<Database>,
    Path(person): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    crate::telemetry::with_the_page(password_link_run(db, person, headers)).await
}

async fn password_link_run(
    db: Database,
    person: String,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let mut tx = admin(&db, &headers, &Method::POST).await?;
    let person = path_id(&person)?;
    let (owner, name) = (tx.session.id, tx.session.name.clone());
    if person == owner {
        return Err(OWN_ACCOUNT);
    }
    let active: bool = sqlx::query_scalar("SELECT active FROM users WHERE id=$1 FOR UPDATE")
        .bind(person)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(NO_ACCOUNT)?;
    if !active {
        return Err(CHANGED);
    }
    let main = Database::main_on(tx.connection(), db.origin()).await?;
    let link = super::auth_security::new_link(tx.connection(), person, &main).await?;
    let made: i64 = sqlx::query_scalar("INSERT INTO people_history(actor_id,target_id,kind) VALUES ($1,$2,'password_link') RETURNING id")
        .bind(owner)
        .bind(person)
        .fetch_one(tx.connection())
        .await?;
    // Last: it leaves the transaction in the app role.
    let notice = crate::notification_delivery::Each {
        user: person,
        title: "Link für ein neues Passwort erstellt",
        body: &format!(
            "{name} aus der Serververwaltung hat einen Link erstellt, mit dem man für dein Konto ein neues Passwort setzen kann. Er gilt eine Stunde und nur einmal. Hast du nicht darum gebeten, ändere dein Passwort unter „Anmeldung und Sicherheit“: Damit verfällt der Link."
        ),
        key: &format!("password-link:{made}"),
    };
    crate::notification_delivery::publish_each(&mut tx, "message", json!({}), &[notice]).await?;
    tx.commit().await?;
    Ok(reply(StatusCode::OK, json!({"link":link}), None))
}

fn require_active_admin(count: i64) -> Result<(), ApiError> {
    if count < 1 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Mindestens ein Verwalter muss aktiv bleiben.",
        ));
    }
    Ok(())
}

#[derive(Clone, Copy, PartialEq)]
enum Change {
    Role,
    Disable,
    Enable,
}

pub async fn change_role(
    State(db): State<Database>,
    Path(person): Path<String>,
    request: Request,
) -> Result<Response, ApiError> {
    change(db, person, request, Change::Role).await
}

pub async fn disable(
    State(db): State<Database>,
    Path(person): Path<String>,
    request: Request,
) -> Result<Response, ApiError> {
    change(db, person, request, Change::Disable).await
}

pub async fn enable(
    State(db): State<Database>,
    Path(person): Path<String>,
    request: Request,
) -> Result<Response, ApiError> {
    change(db, person, request, Change::Enable).await
}

/// What a lock ends and an unlock must not bring back: sessions, devices with their push registrations, computers
/// asked for and not confirmed, and an open link for a new password. Her own kept codes stay. Ended when she is let
/// in again, so that this holds for a lock of any age.
const END_BEFORE_ENABLE: [&str; 5] = [
    "DELETE FROM sessions WHERE user_id=$1",
    "DELETE FROM mobile_push_tokens WHERE user_id=$1",
    "UPDATE devices SET revoked=true,permissions_revision=permissions_revision+1,disconnected_at=coalesce(disconnected_at,now()) WHERE user_id=$1 AND NOT revoked",
    "UPDATE device_pairings SET state='declined' WHERE user_id=$1 AND state='pending'",
    "DELETE FROM recovery_codes WHERE user_id=$1 AND expires IS NOT NULL",
];

async fn change(
    db: Database,
    person: String,
    request: Request,
    change: Change,
) -> Result<Response, ApiError> {
    let headers = request.headers().clone();
    // Read the bounded body before holding any locks. Existing disable clients send no version.
    let body = object(request, change == Change::Disable).await?;
    let mut tx = admin(&db, &headers, &Method::POST).await?;
    let person = path_id(&person)?;
    let owner = tx.session.id;
    if person == owner {
        return Err(OWN_ACCOUNT);
    }
    // A password link changes nothing about the account: the version an open list holds stays.
    let (active, was_admin, version): (bool, bool, i64) = sqlx::query_as(
        "SELECT active,admin,coalesce((SELECT max(id) FROM people_history WHERE target_id=$1 AND kind<>'password_link'),0)
         FROM users WHERE id=$1 FOR UPDATE",
    )
    .bind(person)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(NO_ACCOUNT)?;
    let expected = match body.get("version") {
        None if change == Change::Disable => version,
        Some(value) => value.as_i64().filter(|v| *v >= 0).ok_or_else(invalid)?,
        None => return Err(invalid()),
    };
    if active == (change == Change::Enable) || version != expected {
        return Err(CHANGED);
    }
    if change == Change::Enable {
        for statement in END_BEFORE_ENABLE {
            sqlx::query(statement)
                .bind(person)
                .execute(tx.connection())
                .await?;
        }
        sqlx::query("UPDATE users SET active=true WHERE id=$1")
            .bind(person)
            .execute(tx.connection())
            .await?;
        sqlx::query("INSERT INTO people_history(actor_id,target_id,kind) VALUES ($1,$2,'enable')")
            .bind(owner)
            .bind(person)
            .execute(tx.connection())
            .await?;
    } else if change == Change::Disable {
        sqlx::query("UPDATE users SET active=false WHERE id=$1")
            .bind(person)
            .execute(tx.connection())
            .await?;
        sqlx::query("DELETE FROM sessions WHERE user_id=$1")
            .bind(person)
            .execute(tx.connection())
            .await?;
        sqlx::query("INSERT INTO people_history(actor_id,target_id,kind) VALUES ($1,$2,'disable')")
            .bind(owner)
            .bind(person)
            .execute(tx.connection())
            .await?;
    } else {
        let promote = match body.get("role").and_then(Value::as_str) {
            Some("admin") => true,
            Some("member") => false,
            _ => return Err(invalid()),
        };
        if promote == was_admin {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieses Konto hat die gewählte Rolle bereits.",
            ));
        }
        sqlx::query("UPDATE users SET admin=$2 WHERE id=$1")
            .bind(person)
            .bind(promote)
            .execute(tx.connection())
            .await?;
        sqlx::query("INSERT INTO people_history(actor_id,target_id,kind,old_admin,new_admin) VALUES ($1,$2,'role',$3,$4)")
            .bind(owner).bind(person).bind(was_admin).bind(promote).execute(tx.connection()).await?;
    }
    // Who loses the administration takes the links she made and that are still open with her: for a new password
    // and to invite somebody. Also when she is let in again, for a lock of an earlier version.
    if was_admin {
        for statement in [
            super::auth_security::END_HER_LINKS,
            "DELETE FROM invitations WHERE created_by=$1 AND NOT used",
        ] {
            sqlx::query(statement)
                .bind(person)
                .execute(tx.connection())
                .await?;
        }
    }
    require_active_admin(
        sqlx::query_scalar("SELECT count(*) FROM users WHERE active AND admin")
            .fetch_one(tx.connection())
            .await?,
    )?;
    tx.commit().await?;
    if change == Change::Disable {
        crate::chat_meetings::host_gone(&db, person).await;
    }
    Ok(reply(StatusCode::OK, json!({"ok":true}), None))
}

pub async fn status(State(db): State<Database>) -> Result<Response, ApiError> {
    // A locked administrator cannot administer, but must never reopen first setup.
    let (ready,configured): (bool,bool) = sqlx::query_as(
        "SELECT EXISTS(SELECT FROM users WHERE admin AND active), EXISTS(SELECT FROM users WHERE admin)")
        .fetch_one(&db.pool).await?;
    Ok(reply(
        StatusCode::OK,
        json!({"ready":ready,"configured":configured,"version":"0.1.0","service":"Lumen Server"}),
        None,
    ))
}

pub async fn health(State(db): State<Database>, headers: HeaderMap) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::GET, Mobile::Deny, false).await?;
    let healthy: Option<bool> = sqlx::query_scalar(
        "SELECT seen>now()-interval '30 seconds' FROM service_health WHERE name='worker'",
    )
    .fetch_optional(tx.connection())
    .await?;
    tx.commit().await?;
    let mut value = json!({"worker":healthy == Some(true)});
    // Only while the engine's program is still being fetched: how far, or why not.
    if let Some(engine) = crate::engine_program::status() {
        value["engine"] = engine;
    }
    Ok(reply(StatusCode::OK, value, None))
}

const APPS: &[(&str, &str)] = &[
    ("drive", "drive"),
    ("notes", "notes"),
    ("photos", "photos"),
    ("vault", "vault_sync"),
    ("memory", "memory_sync"),
    ("projects", "projects"),
    ("code", "code"),
    ("translate", "translate"),
    ("media", "media"),
    ("routines", "code"),
    ("backups", "backup"),
    ("devices", "device_control"),
    ("inbox", "inbox"),
    ("calendar", "inbox"),
    ("household", "household"),
    // Last: clients that know only the first nine take that slice.
    ("chat", "chat"),
];

/// Navigation hints never widen grants; each app route still checks its own area.
pub async fn catalog(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    let mut tx = user(&db, &headers, &Method::GET, Mobile::Any, false).await?;
    let query = Query::<Vec<(String, String)>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let client = match query.0.iter().rev().find(|(k, _)| k == "client") {
        None => 1,
        Some((_, value)) => match value.trim().parse::<i64>() {
            Ok(value @ 1..=3) => value,
            _ => return Err(invalid()),
        },
    };
    let supported = if client >= 3 { APPS } else { &APPS[..9] };
    let device = tx.session.device != Device::Browser;
    let scopes = std::mem::take(&mut tx.session.capabilities);
    tx.commit().await?;
    let granted = |area: &str| !device || scopes.iter().any(|value| value == area);
    let apps: Vec<&str> = supported
        .iter()
        .filter(|(name, area)| {
            granted(area)
                && (*name != "media" || client >= 2)
                && (*name != "translate" || granted("tasks"))
        })
        .map(|(name, _)| *name)
        .collect();
    Ok(reply(
        StatusCode::OK,
        json!({"version":if client >= 3 {3} else {2},"supported_apps":supported.iter().map(|(name, _)| *name).collect::<Vec<_>>(),"apps":apps}),
        None,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn removing_the_last_active_administrator_must_roll_back() {
        assert!(matches!(
            require_active_admin(0),
            Err(ApiError(StatusCode::CONFLICT, _))
        ));
        assert!(require_active_admin(1).is_ok());
    }

    #[test]
    fn totp_matches_rfc_6238_sha1_vectors() {
        let key = b"12345678901234567890";
        assert_eq!(totp(key, 59 / 30), "287082");
        assert_eq!(totp(key, 1111111109 / 30), "081804");
        assert_eq!(base32("GEZDGNBVGY3TQOJQ").unwrap(), b"1234567890");
        assert_eq!(base32("gezdgnbvgy3tqojq").unwrap(), b"1234567890");
        assert!(base32("1").is_none());
    }

    #[test]
    fn a_wrong_code_matches_no_window_and_a_used_step_never_again() {
        // 400 fresh secrets: a code wrong for all three steps is refused, each step's own code
        // matches that step, and no step at or below the used one matches again (replay).
        let mut key = [0u8; 20];
        for round in 0..400 {
            SystemRandom::new().fill(&mut key).unwrap();
            let now = 59_000_000 + round;
            let near: Vec<String> = (-1..=1).map(|offset| totp(&key, now + offset)).collect();
            if near[0] == near[1] || near[1] == near[2] || near[0] == near[2] {
                continue; // one in about 330,000: two steps share a code
            }
            let wrong = ["000000", "111111", "222222", "333333"]
                .into_iter()
                .find(|code| !near.iter().any(|value| value == code))
                .unwrap();
            assert_eq!(matched(&key, wrong, now, i64::MIN), None);
            for (offset, code) in (-1..=1).zip(&near) {
                assert_eq!(matched(&key, code, now, i64::MIN), Some(now + offset));
                assert_eq!(matched(&key, code, now, now + offset), None);
            }
        }
    }

    #[test]
    fn email_shape_matches_the_previous_validator() {
        for valid in ["a@b.c", "x.y@example.org", "ä@b.de"] {
            assert!(email(valid), "{valid}");
        }
        for wrong in ["a@b", "a@.c", "a@b.", "@b.c", "a b@c.d", "a@b@c.d", "a@bc"] {
            assert!(!email(wrong), "{wrong}");
        }
    }
}
