//! Restricted Code previews: a one-time launch ticket opens a private random origin per window,
//! and every request, chunk and socket message rechecks the issuing session and project.
use crate::held::Watched as _;
use crate::{
    access::{Database, Device, Error, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    body::{Body, Bytes},
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, header},
    middleware::Next,
    response::{IntoResponse, Response},
};
use futures_util::{Stream, StreamExt};
use percent_encoding::{AsciiSet, NON_ALPHANUMERIC, percent_decode_str, utf8_percent_encode};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    sync::{Arc, LazyLock, Mutex},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;

pub(crate) const COOKIE: &str = "__Host-lumen_preview";
const EXPIRED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Diese Vorschau ist abgelaufen oder nicht mehr freigegeben. Öffne sie erneut in Lumen Code.",
);
pub(crate) const READER: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Die Coding-Lesefreigabe oder Sitzung ist nicht mehr gültig.",
);
pub(crate) const ORIGIN: ApiError =
    ApiError(StatusCode::FORBIDDEN, "Ungültiger Vorschau-Ursprung.");
const UNREACHABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Vorschau ist nicht erreichbar. Prüfe den gestarteten Projektserver.",
);
pub(crate) const UNCONFIGURED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet.",
);
pub(crate) const RUNTIME_DOWN: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die OpenCode-Projektlaufzeit ist nicht erreichbar.",
);
/// Python `quote(..., safe='/')` keeps only these unreserved bytes.
const PATH: &AsciiSet = &NON_ALPHANUMERIC
    .remove(b'_')
    .remove(b'.')
    .remove(b'-')
    .remove(b'~')
    .remove(b'/');
const PREVIEW_PATH: &AsciiSet = &PATH.remove(b'@');
const ID: &AsciiSet = &NON_ALPHANUMERIC
    .remove(b'_')
    .remove(b'.')
    .remove(b'-')
    .remove(b'~');

static TICKETS: LazyLock<Mutex<HashMap<String, (String, Instant)>>> =
    LazyLock::new(Default::default);

pub(crate) fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn random(size: usize) -> Result<Vec<u8>, ApiError> {
    use ring::rand::SecureRandom;
    let mut value = vec![0; size];
    ring::rand::SystemRandom::new()
        .fill(&mut value)
        .map_err(|_| Error::Database)?;
    Ok(value)
}

// ---- Code runtime (private runner on the API host) ----

pub(crate) fn runtime_token() -> String {
    if let Ok(value) = std::env::var("LUMEN_CODE_RUNTIME_TOKEN")
        && !value.is_empty()
    {
        return value;
    }
    let path = std::env::var_os("LUMEN_CODE_RUNTIME_TOKEN_FILE")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| {
            std::path::PathBuf::from(
                std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()),
            )
            .join("code-runtime/token")
        });
    std::fs::read_to_string(path)
        .map(|v| v.trim().to_owned())
        .unwrap_or_default()
}

/// The runner shares the API network namespace; tests may only point it at another loopback port.
pub(crate) fn runtime_base() -> String {
    std::env::var("LUMEN_CODE_RUNTIME_URL")
        .ok()
        .filter(|value| value.starts_with("http://127.0.0.1:"))
        .unwrap_or_else(|| "http://127.0.0.1:8033".into())
}

/// The one place that builds a runtime address. The URL parser folds `.` and `..` away, so a decoded path with such a
/// segment would name another project's address: it becomes one the runner does not have.
pub(crate) fn runtime_url(path: &str) -> String {
    let route = path.split(['?', '#']).next().unwrap_or_default();
    // It also drops tabs and line breaks before it reads the segments, so no control character passes, and spaces at the end.
    let folded = route.bytes().any(|byte| byte.is_ascii_control())
        || route.split(['/', '\\']).any(|part| {
            matches!(
                part.trim_end_matches(' ')
                    .to_ascii_lowercase()
                    .replace("%2e", ".")
                    .as_str(),
                "." | ".."
            )
        });
    runtime_base() + if folded { "/refused" } else { path }
}

pub(crate) fn endpoint(owner: Uuid, entry: Uuid, path: &str) -> String {
    format!(
        "/projects/{}/{}/{path}",
        utf8_percent_encode(&owner.to_string(), ID),
        utf8_percent_encode(&entry.to_string(), ID)
    )
}

fn runtime_builder() -> reqwest::ClientBuilder {
    reqwest::Client::builder()
        .no_proxy()
        .retry(reqwest::retry::never())
        .redirect(reqwest::redirect::Policy::none())
}

/// One pooled loopback client for the private runner; callers add per-request deadlines.
pub(crate) fn runtime_client() -> &'static reqwest::Client {
    static CLIENT: LazyLock<reqwest::Client> =
        LazyLock::new(|| runtime_builder().build().expect("runtime client"));
    &CLIENT
}

pub(crate) fn client(timeout: Option<Duration>) -> Result<reqwest::Client, ApiError> {
    let Some(timeout) = timeout else {
        return Ok(runtime_client().clone());
    };
    runtime_builder()
        .connect_timeout(timeout)
        .read_timeout(timeout)
        .build()
        .map_err(|_| RUNTIME_DOWN)
}

pub(crate) async fn head(tx: &mut RequestTransaction, entry: Uuid) -> Result<String, ApiError> {
    sqlx::query_scalar("SELECT head FROM code_native_projects WHERE entry_id=$1")
        .bind(entry)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Bitte zuerst einen Projektordner anlegen oder importieren.",
        ))
}

/// A JSON runtime call bound to the project's current head.
pub(crate) async fn runtime(
    tx: &mut RequestTransaction,
    entry: Uuid,
    method: Method,
    path: &str,
) -> Result<Value, ApiError> {
    let token = runtime_token();
    if token.len() < 32 {
        return Err(UNCONFIGURED);
    }
    let head = head(tx, entry).await?;
    let response = client(None)?
        .request(method, runtime_url(&endpoint(tx.session.id, entry, path)))
        .bearer_auth(token)
        .header("x-lumen-code-head", head)
        .watched()
        .send()
        .await
        .map_err(|_| RUNTIME_DOWN)?;
    let status = response.status();
    let body = response.bytes().await.map_err(|_| RUNTIME_DOWN)?;
    if !status.is_success() {
        // Callers act on the runner's status; its detail text stays inside the runtime.
        return Err(ApiError(
            status,
            "Der Projektvorgang wurde nicht abgeschlossen.",
        ));
    }
    let value = if body.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(&body).map_err(|_| RUNTIME_DOWN)?
    };
    Ok(value)
}

// ---- Current Code reader and project entry ----

fn busy(error: sqlx::Error) -> ApiError {
    match error.as_database_error().and_then(|e| e.code()).as_deref() {
        Some("55P03") => ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die Coding-Lesefreigabe wird gerade geändert. Bitte erneut versuchen.",
        ),
        Some("42501") => READER,
        _ => error.into(),
    }
}

/// Devices read Code results only with both Code and artifact grants; desktop apps only as Code.
pub(crate) async fn reader(tx: &mut RequestTransaction, origin: &str) -> Result<(), ApiError> {
    let (device, kind, app) = match &tx.session.device {
        Device::Browser => return Ok(()),
        Device::Mobile(id) => (*id, "mobile", false),
        Device::Desktop { id, app } if app == "code" => (*id, "desktop", true),
        Device::Paired(id) => (*id, "desktop", false),
        Device::Desktop { .. } | Device::Worker => return Err(READER),
    };
    let user = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let granted = sqlx::query("SELECT id FROM devices WHERE id=$1 AND user_id=$2 AND kind=$3 AND NOT revoked AND ARRAY['code','artifacts']<@capabilities FOR SHARE NOWAIT")
        .bind(device).bind(user).bind(kind)
        .fetch_optional(tx.connection()).await.map_err(busy)?
        .is_some();
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if !granted {
        return Err(READER);
    }
    if app {
        let csrf = tx.session.csrf.clone();
        sqlx::query("SELECT lumen_lock_desktop_session($1,$2,$3,'code')")
            .bind(device)
            .bind(csrf)
            .bind(origin)
            .execute(tx.connection())
            .await
            .map_err(busy)?;
    }
    Ok(())
}

/// The caller's own, unarchived Code project (or native app) with its project association.
pub(crate) async fn authorize(
    tx: &mut RequestTransaction,
    id: Uuid,
    kinds: &[&str],
    lock: bool,
    origin: &str,
) -> Result<Value, ApiError> {
    reader(tx, origin).await?;
    let item = if lock {
        crate::code_library::locked(tx, id).await?
    } else {
        crate::code_block_runs::record(tx, id).await?
    };
    let owner = tx.session.id.to_string();
    if !item["kind"].as_str().is_some_and(|k| kinds.contains(&k))
        || item["archived"] == true
        || item["owner_id"].as_str() != Some(owner.as_str())
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das Code-Projekt ist nicht zur Bearbeitung verfügbar.",
        ));
    }
    if let Some(project) = item["project_id"].as_str() {
        let project: Uuid = project.parse().map_err(|_| invalid())?;
        let visible: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collections WHERE id=$1)")
                .bind(project)
                .fetch_one(tx.connection())
                .await?;
        if !visible {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Projekt nicht gefunden oder nicht mehr freigegeben.",
            ));
        }
        if !tx.lock_project(project).await? {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Projekt nicht mehr freigegeben.",
            ));
        }
    }
    if item["kind"] == "app" {
        let native: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_native_apps WHERE entry_id=$1)")
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
        if !native {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese App verwendet keine native Projektlaufzeit.",
            ));
        }
    }
    Ok(item)
}

/// Bridge callers act as their paired desktop; a missing Code grant keeps the reader text.
pub(crate) async fn device(
    db: &Database,
    headers: &HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    db.begin_device(headers, "code").await.map_err(|e| match e {
        Error::DeviceCapability => READER,
        other => other.into(),
    })
}

// ---- Preview origin ----

/// A host name as it is compared here: in lower case, without the dot that may close a full name.
fn named(name: &str) -> String {
    name.trim_end_matches('.').to_ascii_lowercase()
}

fn host(value: &str) -> Option<(String, Option<u16>)> {
    let url = reqwest::Url::parse(&format!("https://{value}")).ok()?;
    if url.path() != "/" || !url.username().is_empty() || url.password().is_some() {
        return None;
    }
    Some((named(url.host_str()?), url.port()))
}

/// The account host, the server's own name.
fn own(db: &Database) -> Option<String> {
    let url = reqwest::Url::parse(db.origin()).ok()?;
    url.host_str().map(named)
}

/// The operator's separate HTTPS preview origin; never the account host.
pub(crate) fn configured(db: &Database) -> Option<(String, String, Option<u16>)> {
    let value = std::env::var("LUMEN_CODE_PREVIEW_ORIGIN").unwrap_or_default();
    let value = value.trim_end_matches('/');
    let netloc = value.strip_prefix("https://")?;
    if netloc.is_empty() || netloc.contains(['/', '?', '#', '@']) {
        return None;
    }
    let (name, port) = host(netloc)?;
    (own(db).as_deref() != Some(name.as_str())).then(|| (value.to_owned(), name, port))
}

/// What an app with a server of its own is missing where no preview address is set up. A domain of its own is asked
/// for: a page below the sign-in address could set cookies that reach the sign-in.
const NO_ADDRESS: &str = "Für Apps mit eigenem Server fehlt hier die Vorschau-Adresse: Die Serververwaltung richtet dafür eine eigene Domain mit DNS-Eintrag und Zertifikat ein.";

/// The request's Host when it is one random 32-hex window below the preview origin.
fn window(db: &Database, headers: &HeaderMap) -> Option<String> {
    let (_, base, port) = configured(db)?;
    let netloc = headers.get(header::HOST)?.to_str().ok()?;
    let (name, requested) = host(netloc)?;
    let prefix = name.strip_suffix(&format!(".{base}"))?;
    (prefix.len() == 32
        && prefix
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        && requested == port)
        .then(|| netloc.to_owned())
}

/// A name of the preview zone, its base or anything below it: without a window there is nothing there. The server's
/// own name is none of it, wherever it lies.
fn zone(db: &Database, headers: &HeaderMap) -> bool {
    headers
        .get(header::HOST)
        .and_then(|v| v.to_str().ok())
        .is_some_and(|v| in_zone(db, v))
}

pub(crate) fn in_zone(db: &Database, value: &str) -> bool {
    let (Some((_, base, _)), Some((name, _))) = (configured(db), host(value)) else {
        return false;
    };
    (name == base || name.ends_with(&format!(".{base}"))) && own(db).as_ref() != Some(&name)
}

#[derive(Clone)]
pub(crate) struct Grant {
    opener: String,
    pub(crate) user: Uuid,
    pub(crate) entry: Uuid,
    pub(crate) server: bool,
}

/// Decrypts a preview credential and rechecks its session, account and Code project. `window` names the address of a
/// preview window; without it the credential must be one for a framed page, and neither opens the other.
pub(crate) async fn grant(
    db: &Database,
    token: &str,
    window: Option<&str>,
) -> Result<Grant, ApiError> {
    let value = crate::service_config::ticket(token, 900).map_err(|_| EXPIRED)?;
    let here = match window {
        Some(window) => {
            let base = configured(db).ok_or(EXPIRED)?.0;
            value["base"].as_str() == Some(base.as_str())
                && value["origin"].as_str() == Some(window)
        }
        None => value["frame"] == true,
    };
    if !here || !value["expires"].as_f64().is_some_and(|e| e > now()) {
        return Err(EXPIRED);
    }
    let user: Uuid = value["user"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or(EXPIRED)?;
    let entry: Uuid = value["entry"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or(EXPIRED)?;
    let session = value["session"].as_str().ok_or(EXPIRED)?;
    let mut tx = db.preview_session(session).await.map_err(|_| EXPIRED)?;
    if tx.session.id != user {
        return Err(EXPIRED);
    }
    authorize(&mut tx, entry, &["code", "app"], false, db.origin())
        .await
        .map_err(|_| EXPIRED)?;
    tx.commit().await.map_err(|_| EXPIRED)?;
    Ok(Grant {
        opener: value["opener"].as_str().unwrap_or(db.origin()).to_owned(),
        user,
        entry,
        server: value["server"] == true,
    })
}

/// POST /api/code-library/{id}/runtime/preview
pub(crate) async fn issue(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let opener = db.request_address(&headers).await?;
    let mut tx = db.begin(&headers, &Method::POST, Scope::Profile).await?;
    let id = crate::code_library::identity(&id)?;
    let body: Value = serde_json::from_slice(&body).map_err(|_| invalid())?;
    let server = match body.as_object() {
        Some(o) if o.keys().all(|k| k == "server") => match o.get("server") {
            None => false,
            Some(Value::Bool(v)) => *v,
            Some(_) => return Err(invalid()),
        },
        _ => return Err(invalid()),
    };
    let own = configured(&db);
    if own.is_none() && server {
        return Err(ApiError(StatusCode::CONFLICT, NO_ADDRESS));
    }
    authorize(&mut tx, id, &["code", "app"], true, db.origin()).await?;
    if tx.session.csrf.is_empty() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die Vorschau benötigt eine aktuelle App-Sitzung.",
        ));
    }
    // A project without a start page would open as the runner's bare refusal: say what is missing instead.
    if !server {
        let start = client(Some(Duration::from_secs(30)))?
            .head(runtime_url(&endpoint(tx.session.id, id, "preview/")))
            .bearer_auth(runtime_token())
            .watched()
            .send()
            .await;
        if start.is_ok_and(|answer| answer.status() == StatusCode::NOT_FOUND) {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Im Hauptordner des Projekts fehlt index.html.",
            ));
        }
    }
    let session = crate::access::session_hash(&headers)?;
    let expires = now() + 900.0;
    let Some((base, _, _)) = own else {
        let token = crate::service_config::encrypt(&json!({
            "opener": opener, "session": session, "user": tx.session.id.to_string(), "entry": id.to_string(),
            "frame": true, "expires": expires,
        }))?;
        tx.commit().await?;
        return Ok(Json(
            json!({"url": format!("{FRAMED}{token}/"), "expires": expires}),
        ));
    };
    let window: String = random(16)?.iter().map(|b| format!("{b:02x}")).collect();
    let address = format!("https://{window}.{}", &base["https://".len()..]);
    let token = crate::service_config::encrypt(&json!({
        "opener": opener, "session": session, "user": tx.session.id.to_string(), "entry": id.to_string(),
        "server": server, "expires": expires, "origin": address, "base": base,
    }))?;
    tx.commit().await?;
    use base64::Engine;
    let ticket = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(random(32)?);
    {
        let mut tickets = TICKETS.lock().map_err(|_| Error::Database)?;
        let current = Instant::now();
        tickets.retain(|_, (_, until)| *until >= current);
        if tickets.len() >= 128 {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Zu viele offene Vorschau-Anfragen.",
            ));
        }
        tickets.insert(ticket.clone(), (token, current + Duration::from_secs(60)));
    }
    Ok(Json(
        json!({"url": format!("{address}/_lumen/open/{ticket}"), "expires": expires}),
    ))
}

// ---- Cookies ----

const RESERVED: [&str; 10] = [
    "expires",
    "path",
    "comment",
    "domain",
    "max-age",
    "secure",
    "httponly",
    "version",
    "samesite",
    "partitioned",
];

fn token_name(name: &str) -> bool {
    !name.is_empty()
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~:".contains(&b))
}

pub(crate) fn cookie<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    headers
        .get_all(header::COOKIE)
        .iter()
        .filter_map(|v| v.to_str().ok())
        .flat_map(|v| v.split(';'))
        .filter_map(|p| p.trim().split_once('='))
        .find(|(k, _)| *k == name)
        .map(|(_, v)| v)
}

/// Application cookies only; neither the preview credential nor an account session leaves Lumen.
pub(crate) fn forwarded_cookies(raw: &str) -> String {
    raw.split(';')
        .filter_map(|p| p.trim().split_once('='))
        .filter(|(k, _)| {
            token_name(k)
                && *k != COOKIE
                && *k != "lumen_session"
                && !RESERVED.contains(&k.to_ascii_lowercase().as_str())
        })
        .map(|(k, v)| format!("{k}={v}"))
        .collect::<Vec<_>>()
        .join("; ")
}

/// Host-only, Secure, SameSite=Strict application cookies in Python's attribute order.
fn rewritten_cookie(raw: &str) -> Option<String> {
    let mut parts = raw.split(';');
    let (name, value) = parts.next()?.trim().split_once('=')?;
    let name = name.trim();
    if !token_name(name) || name == COOKIE || name == "lumen_session" {
        return None;
    }
    let mut attributes: HashMap<&str, Option<String>> = HashMap::new();
    for part in parts {
        let (key, value) = match part.trim().split_once('=') {
            Some((k, v)) => (k.trim().to_ascii_lowercase(), Some(v.trim().to_owned())),
            None => (part.trim().to_ascii_lowercase(), None),
        };
        for (known, label) in [
            ("comment", "Comment"),
            ("expires", "expires"),
            ("httponly", "HttpOnly"),
            ("max-age", "Max-Age"),
            ("path", "Path"),
            ("version", "Version"),
        ] {
            if key == known {
                attributes.insert(label, value.clone());
            }
        }
    }
    let mut output = format!("{name}={}", value.trim());
    for label in ["Comment", "expires", "HttpOnly", "Max-Age", "Path"] {
        match attributes.get(label) {
            Some(Some(v)) if label != "HttpOnly" => output += &format!("; {label}={v}"),
            Some(_) if label == "HttpOnly" => output += "; HttpOnly",
            _ => {}
        }
    }
    output += "; SameSite=Strict; Secure";
    if let Some(Some(v)) = attributes.get("Version") {
        output += &format!("; Version={v}");
    }
    Some(output)
}

// ---- Rechecked streams ----

#[derive(Clone)]
pub(crate) enum Check {
    Frame {
        db: Database,
        token: String,
    },
    Window {
        db: Database,
        token: String,
        expected: String,
    },
    Device {
        db: Database,
        headers: HeaderMap,
        entry: Uuid,
        lock: bool,
    },
}

impl Check {
    pub(crate) async fn run(&self) -> Result<(), ApiError> {
        match self {
            Check::Window {
                db,
                token,
                expected,
            } => grant(db, token, Some(expected)).await.map(|_| ()),
            Check::Frame { db, token } => grant(db, token, None).await.map(|_| ()),
            Check::Device {
                db,
                headers,
                entry,
                lock,
            } => {
                let mut tx = device(db, headers).await?;
                authorize(&mut tx, *entry, &["code", "app"], *lock, db.origin()).await?;
                tx.commit().await?;
                Ok(())
            }
        }
    }
    /// Device writes keep their authority from the end of the upload until the runner answers.
    async fn retain(&self) -> Result<RequestTransaction, ApiError> {
        let Check::Device {
            db, headers, entry, ..
        } = self
        else {
            return Err(READER);
        };
        let mut tx = device(db, headers).await?;
        authorize(&mut tx, *entry, &["code", "app"], true, db.origin()).await?;
        Ok(tx)
    }
}

type Failure = Arc<Mutex<Option<ApiError>>>;
type Retained = Arc<tokio::sync::Mutex<Option<RequestTransaction>>>;

fn fail(failure: &Failure, error: ApiError) -> std::io::Error {
    if let Ok(mut slot) = failure.lock() {
        slot.get_or_insert(error);
    }
    std::io::Error::other("preview authority ended")
}

/// Request body: bounded, rechecked per chunk (window) or each second (device).
#[allow(clippy::too_many_arguments)]
fn upload(
    body: Body,
    check: Check,
    every: Option<Duration>,
    limit: Option<usize>,
    failure: Failure,
    retained: Option<Retained>,
) -> impl Stream<Item = Result<Bytes, std::io::Error>> + Send + 'static {
    let state = (
        body.into_data_stream(),
        check,
        Instant::now(),
        0usize,
        failure,
        retained,
        false,
    );
    futures_util::stream::unfold(
        state,
        move |(mut stream, check, mut checked, mut size, failure, retained, done)| async move {
            if done {
                return None;
            }
            match stream.next().await {
                Some(Ok(chunk)) => {
                    size += chunk.len();
                    if limit.is_some_and(|limit| size > limit) {
                        let error = fail(
                            &failure,
                            ApiError(StatusCode::PAYLOAD_TOO_LARGE, "Vorschau-Anfrage zu groß."),
                        );
                        return Some((
                            Err(error),
                            (stream, check, checked, size, failure, retained, true),
                        ));
                    }
                    if every.is_none_or(|e| checked.elapsed() >= e) {
                        if let Err(e) = check.run().await {
                            let error = fail(&failure, e);
                            return Some((
                                Err(error),
                                (stream, check, checked, size, failure, retained, true),
                            ));
                        }
                        checked = Instant::now();
                    }
                    Some((
                        Ok(chunk),
                        (stream, check, checked, size, failure, retained, false),
                    ))
                }
                Some(Err(_)) => {
                    let error = std::io::Error::other("preview upload interrupted");
                    Some((
                        Err(error),
                        (stream, check, checked, size, failure, retained, true),
                    ))
                }
                None => {
                    if let Some(slot) = &retained {
                        match check.retain().await {
                            Ok(tx) => *slot.lock().await = Some(tx),
                            Err(e) => {
                                let error = fail(&failure, e);
                                return Some((
                                    Err(error),
                                    (stream, check, checked, size, failure, retained, true),
                                ));
                            }
                        }
                    }
                    None
                }
            }
        },
    )
}

/// Response body: rechecked at most once per second; event streams also while idle.
fn download(
    response: reqwest::Response,
    check: Check,
    idle: bool,
) -> impl Stream<Item = Result<Bytes, std::io::Error>> + Send + 'static {
    let state = (
        response.bytes_stream().boxed(),
        check,
        None::<Instant>,
        false,
    );
    futures_util::stream::unfold(
        state,
        move |(mut stream, check, mut checked, done)| async move {
            if done {
                return None;
            }
            loop {
                let next = if idle {
                    tokio::time::timeout(Duration::from_secs(1), stream.next())
                        .await
                        .ok()
                } else {
                    Some(stream.next().await)
                };
                let due = idle || checked.is_none_or(|c| c.elapsed() >= Duration::from_secs(1));
                if due {
                    if check.run().await.is_err() {
                        let error = std::io::Error::other("preview authority ended");
                        return Some((Err(error), (stream, check, checked, true)));
                    }
                    checked = Some(Instant::now());
                }
                match next {
                    None => continue,
                    Some(Some(Ok(chunk))) => {
                        return Some((Ok(chunk), (stream, check, checked, false)));
                    }
                    Some(Some(Err(_))) => {
                        let error = std::io::Error::other("preview response interrupted");
                        return Some((Err(error), (stream, check, checked, true)));
                    }
                    Some(None) => return None,
                }
            }
        },
    )
}

fn copy(from: &HeaderMap, to: &mut reqwest::header::HeaderMap, names: &[&str]) {
    for name in names {
        for value in from.get_all(*name) {
            if let Ok(name) = reqwest::header::HeaderName::from_bytes(name.as_bytes()) {
                to.append(name, value.clone());
            }
        }
    }
}

fn decoded(path: &str, set: &'static AsciiSet) -> String {
    utf8_percent_encode(&percent_decode_str(path).decode_utf8_lossy(), set).to_string()
}

fn methods(method: &Method) -> bool {
    matches!(*method, Method::GET | Method::HEAD | Method::OPTIONS)
}

// ---- Preview window (HTTP) ----

async fn open(db: &Database, ticket: &str, expected: &str) -> Result<Response, ApiError> {
    let candidate = TICKETS.lock().map_err(|_| Error::Database)?.remove(ticket);
    let token = match candidate {
        Some((token, until)) if until >= Instant::now() => token,
        _ => {
            return Err(ApiError(
                StatusCode::GONE,
                "Diese Vorschau-Anfrage ist abgelaufen. Öffne sie erneut in Lumen Code.",
            ));
        }
    };
    grant(db, &token, Some(expected)).await?;
    let value = crate::service_config::ticket(&token, 900).map_err(|_| EXPIRED)?;
    let age = ((value["expires"].as_f64().unwrap_or(0.0) - now()) as i64).max(1);
    let cookie =
        format!("{COOKIE}={token}; HttpOnly; Max-Age={age}; Path=/; SameSite=strict; Secure");
    Ok((
        StatusCode::SEE_OTHER,
        [
            (header::LOCATION, "/".to_owned()),
            (header::SET_COOKIE, cookie),
            (header::CACHE_CONTROL, "no-store".to_owned()),
            (header::REFERRER_POLICY, "no-referrer".to_owned()),
        ],
    )
        .into_response())
}

async fn window_request(
    db: Database,
    request: Request,
    netloc: String,
) -> Result<Response, ApiError> {
    let expected = format!("https://{netloc}");
    let (parts, body) = request.into_parts();
    if let Some(ticket) = parts.uri.path().strip_prefix("/_lumen/open/") {
        return open(&db, ticket, &expected).await;
    }
    let token = cookie(&parts.headers, COOKIE).unwrap_or("").to_owned();
    let grant = grant(&db, &token, Some(&expected)).await?;
    if !methods(&parts.method)
        && parts
            .headers
            .get(header::ORIGIN)
            .and_then(|v| v.to_str().ok())
            != Some(expected.as_str())
    {
        return Err(ORIGIN);
    }
    let prefix = if grant.server {
        "preview-live/"
    } else {
        "preview/"
    };
    let mut path = endpoint(
        grant.user,
        grant.entry,
        &(prefix.to_owned() + &decoded(parts.uri.path().trim_start_matches('/'), PREVIEW_PATH)),
    );
    if let Some(query) = parts.uri.query().filter(|q| !q.is_empty()) {
        path += &format!("?{query}");
    }
    let mut headers = reqwest::header::HeaderMap::new();
    let bearer = format!("Bearer {}", runtime_token());
    headers.insert(
        header::AUTHORIZATION,
        bearer.parse().map_err(|_| UNREACHABLE)?,
    );
    headers.insert(
        "x-lumen-preview-host",
        netloc.parse().map_err(|_| UNREACHABLE)?,
    );
    copy(
        &parts.headers,
        &mut headers,
        &[
            "accept",
            "accept-language",
            "content-type",
            "range",
            "if-none-match",
            "if-modified-since",
            "origin",
        ],
    );
    let raw = parts
        .headers
        .get_all(header::COOKIE)
        .iter()
        .filter_map(|v| v.to_str().ok())
        .collect::<Vec<_>>()
        .join("; ");
    if !raw.is_empty() {
        headers.insert(
            header::COOKIE,
            forwarded_cookies(&raw).parse().map_err(|_| UNREACHABLE)?,
        );
    }
    let check = Check::Window {
        db: db.clone(),
        token,
        expected: expected.clone(),
    };
    let failure: Failure = Default::default();
    let mut outgoing = client(Some(Duration::from_secs(30)))?
        .request(parts.method.clone(), runtime_url(&path))
        .headers(headers);
    if !matches!(parts.method, Method::GET | Method::HEAD) {
        outgoing = outgoing.body(reqwest::Body::wrap_stream(upload(
            body,
            check.clone(),
            None,
            Some(32 * 1024 * 1024),
            failure.clone(),
            None,
        )));
    }
    let upstream = match outgoing.watched().send().await {
        Ok(response) => response,
        Err(_) => {
            return Err(failure
                .lock()
                .ok()
                .and_then(|mut f| f.take())
                .unwrap_or(UNREACHABLE));
        }
    };
    check.run().await?;
    let status = upstream.status();
    let mut response = Response::builder().status(status.as_u16());
    let source = upstream.headers().clone();
    let page = opened(&parts.headers, &upstream);
    for name in [
        "content-type",
        "content-length",
        "content-range",
        "accept-ranges",
        "etag",
        "location",
    ] {
        if let Some(value) = source.get(name)
            && !(page && name == "content-length")
        {
            let text = value.to_str().unwrap_or("");
            if name == "location"
                && (text.starts_with("http:")
                    || text.starts_with("https:")
                    || text.starts_with("//"))
                && !text.starts_with(&format!("{expected}/"))
            {
                continue;
            }
            response = response.header(name, value.as_bytes());
        }
    }
    let csp = format!(
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self' wss://{netloc}; object-src 'none'; frame-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    );
    response = response
        .header(header::CACHE_CONTROL, "no-store")
        .header(header::X_CONTENT_TYPE_OPTIONS, "nosniff")
        .header(header::REFERRER_POLICY, "no-referrer")
        .header(header::CONTENT_SECURITY_POLICY, csp);
    for raw in source.get_all(header::SET_COOKIE) {
        if let Some(value) = raw.to_str().ok().and_then(rewritten_cookie) {
            response = response.header(header::SET_COOKIE, value);
        }
    }
    response
        .body(bridged(
            upstream,
            check,
            page.then_some(grant.opener.as_str()),
        ))
        .map_err(|_| UNREACHABLE)
}

// ---- Static pages without a preview address ----

/// A static page shown inside Lumen when the server has no preview address of its own: the policy below puts it into an
/// origin of its own, whatever opens it, without cookies and without requests to anywhere else. WebRTC is the one way
/// out no policy closes in today's browsers. The credential is in the address.
const FRAMED: &str = "/api/code-preview/";

fn frame_policy() -> String {
    format!(
        "{}; frame-ancestors 'self'",
        crate::coderun::service::PREVIEW_POLICY
    )
}

async fn framed(db: Database, request: Request) -> Result<Response, ApiError> {
    let (parts, _) = request.into_parts();
    if !matches!(parts.method, Method::GET | Method::HEAD) {
        return Err(ApiError(
            StatusCode::METHOD_NOT_ALLOWED,
            "Diese Vorschau zeigt nur Dateien.",
        ));
    }
    let (token, rest) = parts
        .uri
        .path()
        .strip_prefix(FRAMED)
        .and_then(|rest| rest.split_once('/'))
        .ok_or(EXPIRED)?;
    let grant = grant(&db, token, None).await?;
    let mut path = endpoint(
        grant.user,
        grant.entry,
        &("preview/".to_owned() + &decoded(rest, PATH)),
    );
    if let Some(query) = parts.uri.query().filter(|q| !q.is_empty()) {
        path += &format!("?{query}");
    }
    let upstream = client(Some(Duration::from_secs(30)))?
        .request(parts.method.clone(), runtime_url(&path))
        .bearer_auth(runtime_token())
        .watched()
        .send()
        .await
        .map_err(|_| UNREACHABLE)?;
    let check = Check::Frame {
        db: db.clone(),
        token: token.to_owned(),
    };
    check.run().await?;
    let page = opened(&parts.headers, &upstream);
    let mut response = Response::builder().status(upstream.status().as_u16());
    for name in ["content-type", "content-length"] {
        if let Some(value) = upstream.headers().get(name)
            && !(page && name == "content-length")
        {
            response = response.header(name, value.as_bytes());
        }
    }
    response
        .body(bridged(
            upstream,
            check,
            page.then_some(grant.opener.as_str()),
        ))
        .map_err(|_| UNREACHABLE)
}

/// Every answer below `FRAMED`, refusals included. Module scripts and fonts of a sandboxed page ask across origins, and
/// the credential in the address is what lets them read.
fn sealed(mut response: Response) -> Response {
    let headers = response.headers_mut();
    for (name, value) in [
        (header::CACHE_CONTROL, "no-store".to_owned()),
        (header::X_CONTENT_TYPE_OPTIONS, "nosniff".to_owned()),
        (header::REFERRER_POLICY, "no-referrer".to_owned()),
        (header::ACCESS_CONTROL_ALLOW_ORIGIN, "*".to_owned()),
        (header::CONTENT_SECURITY_POLICY, frame_policy()),
    ] {
        if let Ok(value) = value.parse() {
            headers.insert(name, value);
        }
    }
    response
}

// ---- What an opened app may hand to Lumen ----

/// A document the browser opens, as against anything the app fetches for itself.
fn opened(request: &HeaderMap, upstream: &reqwest::Response) -> bool {
    let holds = |headers: &HeaderMap, name| {
        headers
            .get(name)
            .and_then(|v: &axum::http::HeaderValue| v.to_str().ok())
            .is_some_and(|v| v.contains("text/html"))
    };
    upstream.status() == 200
        && holds(request, header::ACCEPT)
        && upstream
            .headers()
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .is_some_and(|v| v.starts_with("text/html"))
}

/// `window.lumen.proposeNote` and `proposeTask` as Lumen Desktop gives them. The Lumen page hands over a port
/// (`web/src/code-result-review.tsx`); the person confirms every offer there.
fn bridge_script(origin: &str) -> String {
    const SCRIPT: &str = "<script>window.lumen||(()=>{let port;const queued=[],offer=kind=>value=>{const message={kind,title:String(value?.title??''),body:String(value?.body??'')};port?port.postMessage(message):queued.push(message)};addEventListener('message',event=>{if(event.data?.lumen!=='connect'||!(event.origin===LUMEN||parent!==window&&event.source===parent))return;event.stopImmediatePropagation();port=event.ports[0];queued.splice(0).forEach(message=>port.postMessage(message))},true);Object.defineProperty(window,'lumen',{value:Object.freeze({proposeNote:offer('note'),proposeTask:offer('task')})});addEventListener('DOMContentLoaded',()=>setTimeout(()=>document.dispatchEvent(new Event('lumen-ready',{bubbles:true}))))})()</script>";
    SCRIPT.replace("LUMEN", &Value::from(origin).to_string())
}

/// The script goes behind a leading doctype: in front of it the page would be shown in quirks mode.
fn inject(chunk: &[u8], script: &str) -> Vec<u8> {
    let start = chunk
        .iter()
        .position(|b| b.is_ascii() && !b.is_ascii_whitespace())
        .unwrap_or(0);
    let doctype = chunk[start..]
        .get(..9)
        .is_some_and(|head| head.eq_ignore_ascii_case(b"<!doctype"));
    let at = match chunk[start..].iter().position(|b| *b == b'>') {
        Some(end) if doctype => start + end + 1,
        _ => start,
    };
    [&chunk[..at], script.as_bytes(), &chunk[at..]].concat()
}

/// The response body, with the bridge in front of a page the browser opens.
fn bridged(upstream: reqwest::Response, check: Check, origin: Option<&str>) -> Body {
    let mut script = origin.map(bridge_script);
    Body::from_stream(download(upstream, check, false).map(move |chunk| {
        chunk.map(|chunk| match script.take() {
            Some(script) => Bytes::from(inject(&chunk, &script)),
            None => chunk,
        })
    }))
}

// ---- Bridge preview for paired desktop clients ----

fn bridge_target(path: &str) -> Option<(&str, &str)> {
    let rest = path.strip_prefix("/bridge/code-library/")?;
    let (id, rest) = rest.split_once('/')?;
    Some((id, rest.strip_prefix("preview/")?))
}

async fn bridge(db: Database, request: Request) -> Result<Response, ApiError> {
    let (parts, body) = request.into_parts();
    let (id, rest) = bridge_target(parts.uri.path()).ok_or(invalid())?;
    let mut tx = device(&db, &parts.headers).await?;
    if cookie(&parts.headers, "lumen_session").is_some() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die Vorschau benötigt einen eigenen Browserbereich.",
        ));
    }
    let id = crate::code_library::identity(id)?;
    let path = "preview/".to_owned() + &decoded(rest, PATH);
    let token = runtime_token();
    if token.len() < 32 {
        return Err(UNCONFIGURED);
    }
    let lock = parts.method != Method::GET;
    authorize(&mut tx, id, &["code", "app"], lock, db.origin()).await?;
    let head = head(&mut tx, id).await?;
    let user = tx.session.id;
    tx.commit().await?;
    let mut headers = reqwest::header::HeaderMap::new();
    headers.insert(
        header::AUTHORIZATION,
        format!("Bearer {token}")
            .parse()
            .map_err(|_| UNCONFIGURED)?,
    );
    headers.insert("x-lumen-code-head", head.parse().map_err(|_| RUNTIME_DOWN)?);
    copy(
        &parts.headers,
        &mut headers,
        &[
            "content-type",
            "content-length",
            "if-match",
            "x-executable",
            "accept",
            "range",
            "cookie",
            "origin",
            "x-lumen-preview-host",
            "x-lumen-app-authorization",
        ],
    );
    if let Some(value) = parts
        .headers
        .get("x-lumen-app-cookie")
        .filter(|v| !v.is_empty())
    {
        headers.insert(header::COOKIE, value.clone());
    }
    let mut target = runtime_url(&endpoint(user, id, &path));
    if let Some(query) = parts.uri.query().filter(|q| !q.is_empty()) {
        target += &format!("?{query}");
    }
    let check = Check::Device {
        db: db.clone(),
        headers: parts.headers.clone(),
        entry: id,
        lock,
    };
    let failure: Failure = Default::default();
    let retained: Retained = Default::default();
    let mut outgoing = client(None)?
        .request(parts.method.clone(), target)
        .headers(headers);
    if !matches!(parts.method, Method::GET | Method::HEAD) {
        outgoing = outgoing.body(reqwest::Body::wrap_stream(upload(
            body,
            check.clone(),
            Some(Duration::from_secs(1)),
            None,
            failure.clone(),
            Some(retained.clone()),
        )));
    }
    let sent = outgoing.watched().send().await;
    // Release the writer as soon as the runner answered.
    if let Some(tx) = retained.lock().await.take() {
        tx.commit().await?;
    }
    let upstream = match sent {
        Ok(response) => response,
        Err(_) => {
            return Err(failure
                .lock()
                .ok()
                .and_then(|mut f| f.take())
                .unwrap_or(RUNTIME_DOWN));
        }
    };
    check.run().await?;
    let mut response = Response::builder().status(upstream.status().as_u16());
    let source = upstream.headers().clone();
    for name in [
        "content-type",
        "content-length",
        "etag",
        "link",
        "content-disposition",
        "x-accel-buffering",
        "location",
        "content-security-policy",
        "content-range",
        "accept-ranges",
    ] {
        if let Some(value) = source.get(name) {
            response = response.header(name, value.as_bytes());
        }
    }
    for value in source.get_all(header::SET_COOKIE) {
        response = response.header(header::SET_COOKIE, value.as_bytes());
    }
    response = response
        .header(header::CACHE_CONTROL, "no-store")
        .header(header::X_CONTENT_TYPE_OPTIONS, "nosniff");
    response
        .body(Body::from_stream(download(
            upstream,
            check,
            path.ends_with("/events"),
        )))
        .map_err(|_| RUNTIME_DOWN)
}

fn upgrade(headers: &HeaderMap) -> bool {
    headers
        .get(header::UPGRADE)
        .and_then(|v| v.to_str().ok())
        .is_some_and(|v| v.eq_ignore_ascii_case("websocket"))
}

/// Preview windows and the bridge preview carry their own CSP/frame rules, so they bypass the
/// app's default response boundary.
pub(crate) async fn boundary(State(db): State<Database>, request: Request, next: Next) -> Response {
    if request.uri().path().starts_with(FRAMED) {
        return sealed(
            framed(db, request)
                .await
                .unwrap_or_else(IntoResponse::into_response),
        );
    }
    if let Some(netloc) = window(&db, request.headers()) {
        let result = if upgrade(request.headers()) {
            crate::code_preview_socket::handle(db, request, netloc).await
        } else {
            window_request(db, request, netloc).await
        };
        return result.unwrap_or_else(IntoResponse::into_response);
    }
    if zone(&db, request.headers()) {
        return StatusCode::NOT_FOUND.into_response();
    }
    if bridge_target(request.uri().path()).is_some() {
        return bridge(db, request)
            .await
            .unwrap_or_else(IntoResponse::into_response);
    }
    next.run(request).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cookies_never_forward_credentials() {
        assert_eq!(
            forwarded_cookies(
                "__Host-lumen_preview=x; lumen_session=private; application=kept; Path=/"
            ),
            "application=kept"
        );
        assert_eq!(
            rewritten_cookie("app=yes; Domain=testserver; Path=/; HttpOnly; SameSite=None")
                .as_deref(),
            Some("app=yes; HttpOnly; Path=/; SameSite=Strict; Secure")
        );
        assert_eq!(rewritten_cookie("lumen_session=x; Path=/"), None);
        assert_eq!(rewritten_cookie("__Host-lumen_preview=x"), None);
    }

    #[test]
    fn the_bridge_keeps_the_page_in_standards_mode() {
        assert_eq!(inject(b"<!DocType html><p>", "S"), b"<!DocType html>S<p>");
        assert_eq!(
            inject(b"\xef\xbb\xbf\n <!doctype html>x", "S"),
            b"\xef\xbb\xbf\n <!doctype html>Sx"
        );
        assert_eq!(inject(b"<h1>x</h1>", "S"), b"S<h1>x</h1>");
        assert_eq!(inject(b"", "S"), b"S");
    }

    #[test]
    fn paths_keep_python_quoting() {
        assert_eq!(decoded("@vite/client", PREVIEW_PATH), "@vite/client");
        assert_eq!(decoded("a%20b/@x", PATH), "a%20b/%40x");
        assert_eq!(
            bridge_target("/bridge/code-library/x/preview/"),
            Some(("x", ""))
        );
        assert_eq!(
            bridge_target("/bridge/code-library/x/runtime/preview/"),
            None
        );
    }

    #[test]
    fn no_path_is_folded_into_another_project() {
        for path in [
            "/projects/a/b/preview/../file",
            "/x/%2E%2e/y",
            "/x/.\\/y",
            "/x/./y",
            "/x/.\t./y",
            "/x/.\n%2e/y",
            "/x/y/..#z",
            "/x/y/.. ",
        ] {
            assert!(runtime_url(path).ends_with("/refused"), "{path}");
        }
        for path in [
            "/projects/a/b/preview/.vite/x..y",
            "/projects/a/b/file?path=../x",
        ] {
            assert!(runtime_url(path).ends_with(path), "{path}");
        }
    }
}
