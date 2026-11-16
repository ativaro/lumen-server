//! Operator-only HTTP entry, independent of Lumen's database, provider and app sessions.
use super::{Report, api_probe, client, now, server_origin};
use axum::{
    Json, Router,
    body::Body,
    extract::{DefaultBodyLimit, Path, Request, State},
    http::{HeaderMap, HeaderValue, StatusCode, header},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::get,
};
use ring::rand::{SecureRandom, SystemRandom};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    error::Error,
    fs::{self, OpenOptions},
    io::Write,
    net::SocketAddr,
    os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt},
    path::{Path as FilePath, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;
use zeroize::Zeroizing;

const SESSION_SECONDS: u64 = 900;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub format: u8,
    pub origin: String,
    pub lumen_origin: String,
    #[serde(default)]
    pub api_origin: Option<String>,
    #[serde(default)]
    pub kubernetes: Option<super::runtime::Kubernetes>,
    #[serde(default)]
    pub database_url_file: Option<PathBuf>,
    pub listen: SocketAddr,
    pub assets: PathBuf,
    pub operator_key_sha256: String,
}

impl Config {
    fn validate(&self) -> Result<(), &'static str> {
        let origin = server_origin(&self.origin)?;
        let lumen = server_origin(&self.lumen_origin)?;
        if let Some(api) = &self.api_origin {
            server_origin(api)?;
        }
        if let Some(runtime) = &self.kubernetes {
            runtime.validate()?;
        }
        if self
            .database_url_file
            .as_ref()
            .is_some_and(|path| !path.is_absolute())
        {
            return Err("absolute_database_configuration_required");
        }
        if self.format != 1
            || origin.origin() == lumen.origin()
            || (origin.scheme() != "https"
                && !origin.host_str().is_some_and(|host| {
                    host == "localhost"
                        || host
                            .parse::<std::net::IpAddr>()
                            .is_ok_and(|ip| ip.is_loopback())
                }))
            || !self.assets.is_absolute()
            || self.operator_key_sha256.len() != 64
            || !self
                .operator_key_sha256
                .bytes()
                .all(|b| b.is_ascii_hexdigit())
        {
            return Err("invalid_diagnostics_configuration");
        }
        Ok(())
    }
}

fn digest(value: &[u8]) -> String {
    Sha256::digest(value)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn random() -> Result<String, &'static str> {
    let mut bytes = [0; 32];
    SystemRandom::new()
        .fill(&mut bytes)
        .map_err(|_| "random_failed")?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

struct Session {
    expires: Instant,
    csrf: String,
}

struct Service {
    config: Config,
    http: reqwest::Client,
    sessions: Mutex<HashMap<String, Session>>,
    login_budget: Mutex<(Instant, usize)>,
    report: tokio::sync::Mutex<Option<(Instant, Report)>>,
}

type Failure = (StatusCode, Json<Value>);
fn fail(status: StatusCode, code: &'static str) -> Failure {
    (status, Json(json!({"code":code})))
}

impl Service {
    fn cookie_name(&self) -> &'static str {
        if server_origin(&self.config.origin).is_ok_and(|url| url.scheme() == "https") {
            "__Host-lumen_diagnostics"
        } else {
            "lumen_diagnostics_local"
        }
    }

    fn token<'a>(&self, headers: &'a HeaderMap) -> Option<&'a str> {
        headers
            .get(header::COOKIE)?
            .to_str()
            .ok()?
            .split(';')
            .find_map(|part| {
                let (name, value) = part.trim().split_once('=')?;
                (name == self.cookie_name()).then_some(value)
            })
    }

    fn same_origin(&self, headers: &HeaderMap) -> bool {
        let configured = server_origin(&self.config.origin)
            .ok()
            .map(|url| url.origin().ascii_serialization());
        headers.get(header::ORIGIN).and_then(|v| v.to_str().ok()) == configured.as_deref()
    }

    fn session(&self, headers: &HeaderMap, write: bool) -> Result<String, Failure> {
        if write && !self.same_origin(headers) {
            return Err(fail(StatusCode::FORBIDDEN, "origin_rejected"));
        }
        let cookie = self
            .token(headers)
            .filter(|token| token.len() == 64 && token.bytes().all(|b| b.is_ascii_hexdigit()))
            .ok_or_else(|| fail(StatusCode::UNAUTHORIZED, "operator_login_required"))?;
        let mut sessions = self
            .sessions
            .lock()
            .map_err(|_| fail(StatusCode::SERVICE_UNAVAILABLE, "busy"))?;
        sessions.retain(|_, s| s.expires > Instant::now());
        let found = sessions
            .get(&digest(cookie.as_bytes()))
            .ok_or_else(|| fail(StatusCode::UNAUTHORIZED, "operator_login_required"))?;
        if write
            && headers
                .get("x-lumen-diagnostics-csrf")
                .and_then(|h| h.to_str().ok())
                != Some(found.csrf.as_str())
        {
            return Err(fail(StatusCode::FORBIDDEN, "csrf_rejected"));
        }
        Ok(found.csrf.clone())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Login {
    key: String,
}

async fn login(
    State(service): State<Arc<Service>>,
    headers: HeaderMap,
    Json(login): Json<Login>,
) -> Result<Response, Failure> {
    if !service.same_origin(&headers) {
        return Err(fail(StatusCode::FORBIDDEN, "origin_rejected"));
    }
    let key = Zeroizing::new(login.key);
    {
        let mut budget = service
            .login_budget
            .lock()
            .map_err(|_| fail(StatusCode::SERVICE_UNAVAILABLE, "busy"))?;
        if budget.0.elapsed() >= Duration::from_secs(60) {
            *budget = (Instant::now(), 0);
        }
        if budget.1 >= 10 {
            return Err(fail(StatusCode::TOO_MANY_REQUESTS, "login_limited"));
        }
        budget.1 += 1;
    }
    if key.len() != 64
        || !key.bytes().all(|b| b.is_ascii_hexdigit())
        || !bool::from(
            digest(key.as_bytes())
                .as_bytes()
                .ct_eq(service.config.operator_key_sha256.as_bytes()),
        )
    {
        return Err(fail(StatusCode::UNAUTHORIZED, "invalid_operator_key"));
    }
    let token = random().map_err(|_| fail(StatusCode::SERVICE_UNAVAILABLE, "busy"))?;
    let csrf = random().map_err(|_| fail(StatusCode::SERVICE_UNAVAILABLE, "busy"))?;
    let mut sessions = service
        .sessions
        .lock()
        .map_err(|_| fail(StatusCode::SERVICE_UNAVAILABLE, "busy"))?;
    sessions.retain(|_, s| s.expires > Instant::now());
    if sessions.len() >= 32 {
        return Err(fail(StatusCode::TOO_MANY_REQUESTS, "session_limit"));
    }
    sessions.insert(
        digest(token.as_bytes()),
        Session {
            expires: Instant::now() + Duration::from_secs(SESSION_SECONDS),
            csrf: csrf.clone(),
        },
    );
    let secure = if server_origin(&service.config.origin).is_ok_and(|url| url.scheme() == "https") {
        "; Secure"
    } else {
        ""
    };
    let cookie = format!(
        "{}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}{secure}",
        service.cookie_name()
    );
    Ok(([(header::SET_COOKIE, cookie)], Json(json!({"csrf":csrf}))).into_response())
}

async fn session(
    State(service): State<Arc<Service>>,
    headers: HeaderMap,
) -> Result<Json<Value>, Failure> {
    match service.session(&headers, false) {
        Ok(csrf) => Ok(Json(json!({"csrf":csrf}))),
        Err((StatusCode::UNAUTHORIZED, _)) => Ok(Json(json!({"csrf":null}))),
        Err(error) => Err(error),
    }
}

async fn logout(
    State(service): State<Arc<Service>>,
    headers: HeaderMap,
) -> Result<Response, Failure> {
    service.session(&headers, true)?;
    if let Some(token) = service.token(&headers) {
        service
            .sessions
            .lock()
            .map_err(|_| fail(StatusCode::SERVICE_UNAVAILABLE, "busy"))?
            .remove(&digest(token.as_bytes()));
    }
    Ok((
        [(
            header::SET_COOKIE,
            format!(
                "{}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0{}",
                service.cookie_name(),
                if service.cookie_name().starts_with("__Host-") {
                    "; Secure"
                } else {
                    ""
                }
            ),
        )],
        Json(json!({"ok":true})),
    )
        .into_response())
}

async fn report(
    State(service): State<Arc<Service>>,
    headers: HeaderMap,
) -> Result<Json<Report>, Failure> {
    service.session(&headers, false)?;
    let mut cached = service.report.lock().await;
    if let Some((at, report)) = &*cached
        && at.elapsed() < Duration::from_secs(1)
    {
        return Ok(Json(report.clone()));
    }
    let api = async {
        if let Some(origin) = &service.config.api_origin {
            api_probe(
                &service.http,
                &server_origin(origin).expect("validated operator configuration"),
            )
            .await
        } else {
            super::public_api_probe(
                &service.http,
                &server_origin(&service.config.lumen_origin)
                    .expect("validated operator configuration"),
            )
            .await
        }
    };
    let runtime = async {
        match &service.config.kubernetes {
            Some(config) => config.checks().await,
            None => vec![],
        }
    };
    let database = async {
        let Some(path) = &service.config.database_url_file else {
            return None;
        };
        let url = super::read_file(path, 8192).await.map(Zeroizing::new);
        Some(
            if let Some(url) = url
                .as_ref()
                .and_then(|bytes| std::str::from_utf8(bytes).ok())
            {
                super::runtime::database(url.trim()).await
            } else {
                super::Check::new(
                    "database",
                    super::Status::Unavailable,
                    "database_unreachable",
                    "independent_sql_read",
                )
            },
        )
    };
    let (api, runtime, database) = tokio::join!(api, runtime, database);
    let mut report = Report::basic(api);
    for check in runtime {
        report.replace(check);
    }
    if let Some(database) = database {
        report.replace(database);
    }
    *cached = Some((Instant::now(), report.clone()));
    Ok(Json(report))
}

async fn index(State(service): State<Arc<Service>>) -> Result<Response, Failure> {
    asset_file(&service, "index.html").await
}

async fn asset(
    State(service): State<Arc<Service>>,
    Path(path): Path<String>,
) -> Result<Response, Failure> {
    if path.is_empty()
        || !path
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"/_-.".contains(&b))
        || path
            .split('/')
            .any(|part| part.is_empty() || part == "." || part == "..")
    {
        return Err(fail(StatusCode::NOT_FOUND, "not_found"));
    }
    asset_file(&service, &format!("assets/{path}")).await
}

async fn asset_file(service: &Service, path: &str) -> Result<Response, Failure> {
    let mime = match FilePath::new(path).extension().and_then(|v| v.to_str()) {
        Some("html") if path == "index.html" => "text/html; charset=utf-8",
        Some("js") => "text/javascript; charset=utf-8",
        Some("css") => "text/css; charset=utf-8",
        Some("woff2") => "font/woff2",
        Some("woff") => "font/woff",
        Some("txt") => "text/plain; charset=utf-8",
        _ => return Err(fail(StatusCode::NOT_FOUND, "not_found")),
    };
    let root = service
        .config
        .assets
        .canonicalize()
        .map_err(|_| fail(StatusCode::SERVICE_UNAVAILABLE, "assets_unavailable"))?;
    let file = root
        .join(path)
        .canonicalize()
        .map_err(|_| fail(StatusCode::NOT_FOUND, "not_found"))?;
    if !file.starts_with(&root)
        || file
            .metadata()
            .map_or(true, |m| !m.is_file() || m.len() > 2_097_152)
    {
        return Err(fail(StatusCode::NOT_FOUND, "not_found"));
    }
    let bytes = tokio::fs::read(file)
        .await
        .map_err(|_| fail(StatusCode::NOT_FOUND, "not_found"))?;
    Ok(([(header::CONTENT_TYPE, mime)], Body::from(bytes)).into_response())
}

async fn security(request: Request, next: Next) -> Response {
    let mut response = next.run(request).await;
    for (key, value) in [
        ("cache-control", "no-store"),
        ("x-content-type-options", "nosniff"),
        ("x-frame-options", "DENY"),
        ("referrer-policy", "no-referrer"),
        (
            "content-security-policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        ),
    ] {
        response
            .headers_mut()
            .insert(key, HeaderValue::from_static(value));
    }
    response
}

async fn readiness(State(service): State<Arc<Service>>) -> StatusCode {
    if asset_file(&service, "index.html").await.is_ok() {
        StatusCode::NO_CONTENT
    } else {
        StatusCode::SERVICE_UNAVAILABLE
    }
}

fn router(service: Arc<Service>) -> Router {
    Router::new()
        .route("/", get(index))
        .route("/assets/{*path}", get(asset))
        .route("/readyz", get(readiness))
        .route("/api/session", get(session).post(login).delete(logout))
        .route("/api/report", get(report))
        .layer(DefaultBodyLimit::max(4096))
        .layer(middleware::from_fn(security))
        .with_state(service)
}

fn private_json(path: &FilePath) -> Result<Config, Box<dyn Error>> {
    let info = fs::metadata(path)?;
    if !info.is_file() || info.len() > 65_536 || info.permissions().mode() & 0o027 != 0 {
        return Err("diagnostics_configuration_must_be_private".into());
    }
    let config: Config = serde_json::from_slice(&fs::read(path)?)?;
    config.validate()?;
    Ok(config)
}

pub async fn run(arguments: &[String]) -> Result<(), Box<dyn Error>> {
    match arguments {
        [mode, directory, origin, lumen_origin] if mode == "init" => {
            let directory = FilePath::new(directory);
            if !directory.is_absolute() { return Err("absolute_configuration_directory_required".into()); }
            fs::DirBuilder::new().recursive(true).mode(0o700).create(directory)?;
            let info = fs::symlink_metadata(directory)?;
            if !info.is_dir() || info.permissions().mode() & 0o077 != 0 {
                return Err("diagnostics_directory_must_have_mode_0700".into());
            }
            let key = Zeroizing::new(random()?);
            if directory.join("operator.key").exists() || directory.join("config.json").exists() {
                return Err("diagnostics_configuration_already_exists".into());
            }
            let config = Config { format:1, origin:origin.clone(), lumen_origin:lumen_origin.clone(), api_origin:None, kubernetes:None, database_url_file:None, listen:"127.0.0.1:8095".parse()?, assets:directory.join("web"), operator_key_sha256:digest(key.as_bytes()) };
            config.validate()?;
            let mut credentials = OpenOptions::new().write(true).create_new(true).mode(0o600).open(directory.join("operator.key"))?;
            credentials.write_all(key.as_bytes())?;
            credentials.sync_all()?;
            let mut file = OpenOptions::new().write(true).create_new(true).mode(0o600).open(directory.join("config.json"))?;
            file.write_all(&serde_json::to_vec_pretty(&config)?)?;
            file.sync_all()?;
            println!("Diagnose eingerichtet. Der Betreiberschlüssel steht ausschließlich in operator.key im geschützten Konfigurationsordner.");
            Ok(())
        }
        [mode, directory] if mode == "serve" => {
            let config = private_json(&FilePath::new(directory).join("config.json"))?;
            let address = config.listen;
            let service = Arc::new(Service { config, http:client(Duration::from_secs(3))?, sessions:Mutex::new(HashMap::new()), login_budget:Mutex::new((Instant::now(),0)), report:tokio::sync::Mutex::new(None) });
            let listener = tokio::net::TcpListener::bind(address).await?;
            eprintln!("lumen diagnostics ready at={}", now());
            let mut terminate = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
            axum::serve(listener, router(service)).with_graceful_shutdown(async move {
                tokio::select! { _ = tokio::signal::ctrl_c() => {}, _ = terminate.recv() => {} }
            }).await?;
            Ok(())
        }
        _ => Err("Usage: lumen-backend diagnostics init PRIVATE_DIR HTTPS_ORIGIN LUMEN_ORIGIN | diagnostics serve PRIVATE_DIR".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config() -> Config {
        Config {
            format: 1,
            origin: "https://recovery.example".into(),
            lumen_origin: "https://lumen.example".into(),
            api_origin: None,
            kubernetes: None,
            database_url_file: None,
            listen: "127.0.0.1:8095".parse().unwrap(),
            assets: "/usr/share/lumen-diagnostics".into(),
            operator_key_sha256: "a".repeat(64),
        }
    }

    #[test]
    fn privileged_origin_is_not_the_application_origin() {
        let mut c = config();
        assert!(c.validate().is_ok());
        c.origin = c.lumen_origin.clone();
        assert!(c.validate().is_err());
        c.origin = "http://recovery.example".into();
        assert!(c.validate().is_err());
        c.origin = "http://127.0.0.1:8095".into();
        assert!(c.validate().is_ok());
    }

    #[test]
    fn keys_are_generated_not_human_password_hashes() {
        let a = random().unwrap();
        let b = random().unwrap();
        assert_eq!(a.len(), 64);
        assert_ne!(a, b);
        assert_eq!(digest(a.as_bytes()).len(), 64);
    }

    #[tokio::test]
    async fn operator_sessions_are_independent_and_origin_csrf_bound() {
        let directory = tempfile::tempdir().unwrap();
        fs::write(
            directory.path().join("index.html"),
            "<div id=\"root\"></div>",
        )
        .unwrap();
        fs::create_dir(directory.path().join("assets")).unwrap();
        let private = tempfile::NamedTempFile::new().unwrap();
        std::os::unix::fs::symlink(private.path(), directory.path().join("assets/escape.js"))
            .unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let origin = format!("http://{}", listener.local_addr().unwrap());
        let key = random().unwrap();
        let mut config = config();
        config.origin = origin.clone();
        config.lumen_origin = "http://127.0.0.1:1".into();
        config.assets = directory.path().to_owned();
        config.operator_key_sha256 = digest(key.as_bytes());
        let service = Arc::new(Service {
            config,
            http: client(Duration::from_millis(100)).unwrap(),
            sessions: Mutex::new(HashMap::new()),
            login_budget: Mutex::new((Instant::now(), 0)),
            report: tokio::sync::Mutex::new(None),
        });
        let task =
            tokio::spawn(async move { axum::serve(listener, router(service)).await.unwrap() });
        let http = client(Duration::from_secs(2)).unwrap();
        let request = |path: &str| format!("{origin}{path}");
        let response = http.get(request("/readyz")).send().await.unwrap();
        assert_eq!(response.status(), StatusCode::NO_CONTENT);
        assert_eq!(response.headers()["x-frame-options"], "DENY");
        assert_eq!(
            http.get(request("/api/report"))
                .send()
                .await
                .unwrap()
                .status(),
            StatusCode::UNAUTHORIZED
        );
        assert_eq!(
            http.get(request("/assets/escape.js"))
                .send()
                .await
                .unwrap()
                .status(),
            StatusCode::NOT_FOUND
        );
        let body = serde_json::to_vec(&json!({"key":key})).unwrap();
        let response = http
            .post(request("/api/session"))
            .header("origin", "https://untrusted.example")
            .header("content-type", "application/json")
            .body(body.clone())
            .send()
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::FORBIDDEN);
        let response = http
            .post(request("/api/session"))
            .header("origin", &origin)
            .header("content-type", "application/json")
            .body(body)
            .send()
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        let raw_cookie = response.headers()[header::SET_COOKIE]
            .to_str()
            .unwrap()
            .to_owned();
        assert!(raw_cookie.contains("HttpOnly") && raw_cookie.contains("SameSite=Strict"));
        let cookie = raw_cookie.split(';').next().unwrap();
        let login: Value = serde_json::from_slice(&response.bytes().await.unwrap()).unwrap();
        let response = http
            .get(request("/api/report"))
            .header("cookie", cookie)
            .send()
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        let report: Report = serde_json::from_slice(&response.bytes().await.unwrap()).unwrap();
        assert_eq!(report.checks[1].status, super::super::Status::Unavailable);
        assert_eq!(
            report.checks.last().unwrap().status,
            super::super::Status::Skipped
        );
        assert_eq!(
            http.delete(request("/api/session"))
                .header("origin", &origin)
                .header("cookie", cookie)
                .send()
                .await
                .unwrap()
                .status(),
            StatusCode::FORBIDDEN
        );
        let csrf = login["csrf"].as_str().unwrap();
        let response = http
            .delete(request("/api/session"))
            .header("origin", &origin)
            .header("cookie", cookie)
            .header("x-lumen-diagnostics-csrf", csrf)
            .send()
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK);
        assert_eq!(
            http.get(request("/api/report"))
                .header("cookie", cookie)
                .send()
                .await
                .unwrap()
                .status(),
            StatusCode::UNAUTHORIZED
        );
        fs::remove_file(directory.path().join("index.html")).unwrap();
        assert_eq!(
            http.get(request("/readyz")).send().await.unwrap().status(),
            StatusCode::SERVICE_UNAVAILABLE
        );
        task.abort();
    }
}
