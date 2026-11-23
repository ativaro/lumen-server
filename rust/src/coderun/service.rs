//! The HTTP surface of the project runtime. Every request carries the private runtime capability.
use super::{
    Failure, Outcome,
    projects::{CONNECTING, Engine, Opening, Projects, job_failure},
    repository::Repository,
    ssh,
};
use axum::{
    body::{Body, Bytes},
    extract::State,
    http::{HeaderMap, HeaderValue, Method, StatusCode, Uri, header},
    response::Response,
};
use base64::{Engine as _, engine::general_purpose::STANDARD};
use futures_util::StreamExt;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    io::Read,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
};
use tokio::sync::mpsc;
use uuid::Uuid;

const PREVIEW_POLICY: &str = "sandbox allow-scripts; default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self' data:; connect-src 'none'; form-action 'none'; base-uri 'none'";
const EVENTS: [&str; 13] = [
    "message.updated",
    "message.removed",
    "message.part.updated",
    "message.part.removed",
    "message.part.delta",
    "permission.asked",
    "permission.replied",
    "question.asked",
    "question.replied",
    "question.rejected",
    "session.status",
    "session.idle",
    "session.error",
];

#[derive(Clone)]
pub(crate) struct App {
    pub(crate) projects: Arc<Projects>,
    pub(crate) token: String,
}

fn http(status: u16, detail: &str) -> Failure {
    Failure::http(status, detail)
}

fn reply(status: u16, value: &Value) -> Response {
    let mut response = Response::new(Body::from(value.to_string()));
    *response.status_mut() =
        StatusCode::from_u16(status).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR);
    response.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("application/json"),
    );
    response
}

fn refusal(failure: &Failure) -> Response {
    let (status, detail) = failure.response();
    reply(status, &json!({"detail":detail}))
}

/// A rejected value becomes this status with its own text.
fn worded(status: u16) -> impl Fn(Failure) -> Failure {
    move |failure| match failure {
        Failure::Value(detail) => Failure::Http(status, detail),
        other => other,
    }
}

async fn blocking<T: Send + 'static>(
    work: impl FnOnce() -> Outcome<T> + Send + 'static,
) -> Outcome<T> {
    tokio::task::spawn_blocking(work)
        .await
        .map_err(|_| Failure::value("Project operation aborted"))?
}

async fn bytes(body: Body) -> Outcome<Bytes> {
    axum::body::to_bytes(body, 16 * 1024 * 1024)
        .await
        .map_err(|_| http(400, "Die Dateiübertragung wurde unterbrochen."))
}

/// The JSON body of a request; `default` stands in for an empty one.
async fn payload(body: Body, default: Option<Value>) -> Outcome<Value> {
    let raw = bytes(body).await?;
    match default {
        Some(default) if raw.is_empty() => Ok(default),
        _ => serde_json::from_slice(&raw).map_err(|_| Failure::value("Invalid request body")),
    }
}

fn text<'a>(value: &'a Value, name: &str) -> Outcome<&'a str> {
    value[name]
        .as_str()
        .ok_or_else(|| Failure::value("Missing request field"))
}

fn keys(value: &Value, expected: &[&str]) -> bool {
    value.as_object().is_some_and(|fields| {
        fields.len() == expected.len() && expected.iter().all(|name| fields.contains_key(*name))
    })
}

/// A request body as a blocking reader; `interrupted` tells a cut upload from a complete one.
fn upload(body: Body) -> (impl Read + Send + 'static, Arc<AtomicBool>) {
    struct Reader {
        parts: mpsc::Receiver<Bytes>,
        pending: Bytes,
    }
    impl Read for Reader {
        fn read(&mut self, buffer: &mut [u8]) -> std::io::Result<usize> {
            while self.pending.is_empty() {
                match self.parts.blocking_recv() {
                    Some(part) => self.pending = part,
                    None => return Ok(0),
                }
            }
            let size = buffer.len().min(self.pending.len());
            buffer[..size].copy_from_slice(&self.pending.split_to(size));
            Ok(size)
        }
    }
    let (send, parts) = mpsc::channel(8);
    let interrupted = Arc::new(AtomicBool::new(false));
    let flag = interrupted.clone();
    tokio::spawn(async move {
        let mut stream = body.into_data_stream();
        while let Some(part) = stream.next().await {
            match part {
                Ok(part) => {
                    if send.send(part).await.is_err() {
                        return;
                    }
                }
                Err(_) => {
                    flag.store(true, Ordering::SeqCst);
                    return;
                }
            }
        }
    });
    (
        Reader {
            parts,
            pending: Bytes::new(),
        },
        interrupted,
    )
}

/// A blocking producer of chunks as a response body.
fn streamed(mut next: impl FnMut() -> Option<Vec<u8>> + Send + 'static) -> Body {
    let (send, receive) = mpsc::channel::<Result<Bytes, std::io::Error>>(8);
    tokio::task::spawn_blocking(move || {
        while let Some(chunk) = next() {
            if send.blocking_send(Ok(Bytes::from(chunk))).is_err() {
                break;
            }
        }
    });
    Body::from_stream(tokio_stream::wrappers::ReceiverStream::new(receive))
}

fn file_body(mut source: std::fs::File) -> Body {
    streamed(move || {
        let mut buffer = vec![0; 65536];
        match source.read(&mut buffer) {
            Ok(size @ 1..) => {
                buffer.truncate(size);
                Some(buffer)
            }
            _ => None,
        }
    })
}

fn with_headers(body: Body, headers: &[(header::HeaderName, String)]) -> Response {
    let mut response = Response::new(body);
    for (name, value) in headers {
        if let Ok(value) = HeaderValue::from_str(value) {
            response.headers_mut().insert(name.clone(), value);
        }
    }
    response
}

fn media_type(path: &str) -> &'static str {
    match path
        .rsplit('.')
        .next()
        .unwrap_or_default()
        .to_ascii_lowercase()
        .as_str()
    {
        "html" | "htm" => "text/html",
        "css" => "text/css",
        "js" | "mjs" => "text/javascript",
        "json" | "map" => "application/json",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "gif" => "image/gif",
        "webp" => "image/webp",
        "avif" => "image/avif",
        "ico" => "image/vnd.microsoft.icon",
        "txt" => "text/plain",
        "xml" => "application/xml",
        "wasm" => "application/wasm",
        "woff" => "font/woff",
        "woff2" => "font/woff2",
        "ttf" => "font/ttf",
        "mp3" => "audio/mpeg",
        "mp4" => "video/mp4",
        "webm" => "video/webm",
        "pdf" => "application/pdf",
        _ => "application/octet-stream",
    }
}

fn query(uri: &Uri) -> HashMap<String, String> {
    form_urlencoded::parse(uri.query().unwrap_or_default().as_bytes())
        .into_owned()
        .fold(HashMap::new(), |mut all, (name, value)| {
            all.entry(name).or_insert(value);
            all
        })
}

fn canonical(value: &str) -> Outcome<String> {
    Uuid::parse_str(value)
        .map(|id| id.to_string())
        .map_err(|_| Failure::value("Invalid identity"))
}

pub(crate) async fn route(
    State(app): State<App>,
    method: Method,
    uri: Uri,
    headers: HeaderMap,
    body: Body,
) -> Response {
    let expected = format!("Bearer {}", app.token);
    let given = headers
        .get(header::AUTHORIZATION)
        .map(|value| value.as_bytes())
        .unwrap_or_default();
    if !bool::from(subtle::ConstantTimeEq::ct_eq(given, expected.as_bytes())) {
        return reply(403, &json!({"detail":"Projektlaufzeit nicht freigegeben."}));
    }
    let mut response = match handle(&app, &method, &uri, &headers, body).await {
        Ok(response) => response,
        Err(failure) => {
            // Internal reasons stay out of the reply but not out of the log; no bodies or headers are logged.
            if let Failure::Value(detail) = &failure {
                eprintln!(
                    "lumen-backend code-runtime: {method} {}: {detail}",
                    uri.path()
                );
            } else if let Failure::Io(error) = &failure {
                eprintln!(
                    "lumen-backend code-runtime: {method} {}: {error}",
                    uri.path()
                );
            }
            refusal(&failure)
        }
    };
    response
        .headers_mut()
        .insert(header::CONNECTION, HeaderValue::from_static("close"));
    response
}

async fn handle(
    app: &App,
    method: &Method,
    uri: &Uri,
    headers: &HeaderMap,
    body: Body,
) -> Outcome<Response> {
    let projects = app.projects.clone();
    let path = uri.path().trim_matches('/').to_owned();
    let parts = path.split('/').map(str::to_owned).collect::<Vec<_>>();
    let part = |index: usize| parts.get(index).map(String::as_str).unwrap_or_default();
    match part(0) {
        "browser-desktops" => {
            return desktops(projects, method, &parts, body)
                .await
                .map_err(worded(409));
        }
        "browsers" => {
            return browsers(projects, method, &parts, body)
                .await
                .map_err(worded(409));
        }
        "ssh-targets" => {
            return targets(projects, method, &parts, body).await.map_err(
                |failure| match failure {
                    Failure::Missing => http(404, "Buildrechner nicht gefunden."),
                    Failure::Value(detail) => Failure::Http(422, detail),
                    other => other,
                },
            );
        }
        "system-access" => {
            // The Infrastructure app's SSH accesses: made, used and removed for their owner only.
            let request = payload(body, None).await?;
            let (parts, method) = (parts.clone(), method.clone());
            let value = blocking(move || {
                let part = |index: usize| parts.get(index).map(String::as_str).unwrap_or_default();
                let registry = &projects.registry;
                let owner = request["owner"].as_str().unwrap_or_default();
                match (method.as_str(), parts.len(), part(2)) {
                    ("POST", 1, _) => registry.access_create(&request),
                    ("POST", 3, "read") if keys(&request, &["owner"]) => {
                        registry.access_read(owner, part(1))
                    }
                    ("POST", 3, "run") if keys(&request, &["owner", "address", "command"]) => {
                        registry.access_run(
                            owner,
                            part(1),
                            &request["address"],
                            request["command"].as_str().unwrap_or_default(),
                        )
                    }
                    ("DELETE", 2, _) if keys(&request, &["owner"]) => registry
                        .access_remove(owner, part(1))
                        .map(|()| json!({"removed":true})),
                    _ => Err(http(422, "Ungültiger Verwaltungsauftrag.")),
                }
            })
            .await
            .map_err(|failure| match failure {
                Failure::Missing => http(404, "SSH-Zugang nicht gefunden."),
                Failure::Value(detail) => Failure::Http(422, detail),
                other => other,
            })?;
            return Ok(reply(200, &value));
        }
        "reconcile" if parts.len() == 1 && method == Method::POST => {
            let stop = payload(body, None).await?["stop"]
                .as_array()
                .ok_or_else(|| Failure::value("Missing request field"))?
                .iter()
                .map(|pair| Some((pair[0].as_str()?.to_owned(), pair[1].as_str()?.to_owned())))
                .collect::<Option<Vec<_>>>()
                .ok_or_else(|| Failure::value("Invalid project list"))?;
            blocking(move || projects.reconcile(&stop)).await?;
            return Ok(reply(200, &json!({"ready":true})));
        }
        "health" if parts.len() == 1 => {
            blocking(move || {
                projects.retention();
                Ok(())
            })
            .await?;
            return Ok(reply(200, &json!({"ready":true,"isolated_projects":true})));
        }
        _ => {}
    }
    if parts.len() < 4 || part(0) != "projects" {
        return Ok(reply(404, &json!({"detail":"Projekt nicht gefunden."})));
    }
    let head = headers
        .get("x-lumen-code-head")
        .and_then(|value| value.to_str().ok());
    let repo = Arc::new(projects.project(part(1), part(2), head)?);
    let action = part(3).to_owned();
    let arguments = query(uri);
    let argument = |name: &str| arguments.get(name).cloned();
    macro_rules! work {
        ($body:expr) => {{
            let (projects, repo) = (projects.clone(), repo.clone());
            #[allow(clippy::redundant_closure_call)]
            blocking(move || ($body)(&projects, &repo)).await
        }};
    }
    let get = method == Method::GET;
    let post = method == Method::POST;
    match action.as_str() {
        "parallel" if get => {
            let value = work!(|_: &Arc<Projects>, repo: &Arc<Repository>| {
                let (mut source, mut children) = (Value::Null, Vec::new());
                let name = repo
                    .root
                    .file_name()
                    .map(|name| name.to_string_lossy().into_owned());
                for entry in std::fs::read_dir(repo.root.parent().unwrap_or(&repo.root))?.flatten()
                {
                    let folder = entry.path();
                    if std::fs::symlink_metadata(&folder).is_ok_and(|info| info.is_symlink()) {
                        continue;
                    }
                    let Ok(raw) = std::fs::read(folder.join(".fork.json")) else {
                        continue;
                    };
                    let proof: Value = serde_json::from_slice(&raw)
                        .map_err(|_| Failure::value("Invalid fork record"))?;
                    if proof["ready"] != true {
                        continue;
                    }
                    if folder == repo.root {
                        source = proof["request"]["source"].clone();
                    }
                    if proof["request"]["source"] == json!(name) {
                        children.push(entry.file_name().to_string_lossy().into_owned());
                    }
                }
                Ok(json!({"source":source,"children":children}))
            })?;
            Ok(reply(200, &value))
        }
        "fork" | "merge-fork" if post => {
            let request = payload(body, None).await?;
            let fork = action == "fork";
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let other = projects.project(
                    &repo
                        .root
                        .parent()
                        .and_then(|owner| owner.file_name())
                        .map(|name| name.to_string_lossy().into_owned())
                        .unwrap_or_default(),
                    &canonical(text(&request, "other")?)?,
                    None,
                )?;
                if fork {
                    projects.fork(repo, &other, text(&request, "branch")?)
                } else {
                    projects.merge(repo, &other)
                }
            })?;
            Ok(reply(200, &value))
        }
        "git" if post => {
            let request = payload(body, None).await?;
            let title = match request["operation"].as_str() {
                Some("inspect") => "Git · Repository prüfen",
                Some("branch") => "Git · Arbeitsbranch erstellen",
                Some("review") => "Git · Änderungen prüfen",
                Some("commit") => "Git · Commit erstellen",
                Some("remote") => "Git · Push-Ziel festlegen",
                Some("prepare_push") => "Git · Push vorbereiten",
                Some("push") => "Git · Push ausführen",
                Some("pr_inspect") => "Git · Pull Request prüfen",
                Some("pr_create") => "Git · Pull Request erstellen",
                _ => "Git",
            };
            let identity = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                projects.run(repo, &ssh::git_action(&request)?, Some(title))
            })?;
            Ok(reply(200, &json!({"id":identity})))
        }
        "execution-check" if post => {
            let request = payload(body, None).await?;
            if !keys(&request, &["target"]) || !request["target"].is_string() {
                return Err(http(422, "Bitte ein freigegebenes SSH-Ziel auswählen."));
            }
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let owner = repo
                    .root
                    .parent()
                    .and_then(|owner| owner.file_name())
                    .map(|name| name.to_string_lossy().into_owned());
                projects
                    .registry
                    .probe(&owner.unwrap_or_default(), text(&request, "target")?)
            })?;
            Ok(reply(200, &value))
        }
        "execution" if get || post => {
            let request = if post {
                payload(body, Some(json!({}))).await?
            } else {
                json!({})
            };
            if !request.as_object().is_some_and(|fields| {
                fields
                    .keys()
                    .all(|name| matches!(name.as_str(), "target" | "mcp"))
            }) {
                return Err(http(422, "Ungültiges Ausführungsziel."));
            }
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                projects.execution(repo, request["target"].as_str(), request.get("mcp"))
            })?;
            Ok(reply(200, &value))
        }
        "stdio" => {
            let (binding, name) = (part(4).to_owned(), part(5).to_owned());
            let listing = parts.len() == 4 && get;
            let delete = method == Method::DELETE;
            let request = if listing || delete {
                Value::Null
            } else {
                payload(body, None).await?
            };
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let (config, _, _) = super::stdio::configuration(&projects.registry, &repo.root)?;
                if listing {
                    return Ok(config);
                }
                let binding = canonical(&binding)?;
                if delete {
                    projects.stdio.close(&repo.root, Some(&binding));
                    return Ok(json!({}));
                }
                let fingerprint = text(&request, "fingerprint")?;
                if name == "keepalive" {
                    projects
                        .stdio
                        .keepalive(&repo.root, &binding, fingerprint)?;
                    return Ok(config);
                }
                projects.stdio.call(
                    &repo.root,
                    &binding,
                    &name,
                    fingerprint,
                    text(&request, "method")?,
                    &request["params"],
                )
            })?;
            Ok(reply(200, &value))
        }
        "cancel-git" if post => {
            projects.git.cancel(&repo.root);
            Ok(reply(200, &json!({"cancelled":true})))
        }
        _ => {
            project(
                app, method, uri, headers, body, repo, &parts, &action, argument,
            )
            .await
        }
    }
}

#[allow(clippy::too_many_arguments)]
async fn project(
    app: &App,
    method: &Method,
    uri: &Uri,
    headers: &HeaderMap,
    body: Body,
    repo: Arc<Repository>,
    parts: &[String],
    action: &str,
    argument: impl Fn(&str) -> Option<String>,
) -> Outcome<Response> {
    let projects = app.projects.clone();
    let part = |index: usize| parts.get(index).map(String::as_str).unwrap_or_default();
    let (get, post, put) = (
        method == Method::GET,
        method == Method::POST,
        method == Method::PUT,
    );
    macro_rules! work {
        ($body:expr) => {{
            let (projects, repo) = (projects.clone(), repo.clone());
            #[allow(clippy::redundant_closure_call)]
            blocking(move || ($body)(&projects, &repo)).await
        }};
    }
    if (action == "file" && put || matches!(action, "ports" | "apply") && post)
        && work!(|projects: &Arc<Projects>, repo: &Arc<Repository>| projects.scope(repo))?.mode
            == "plan"
    {
        return Err(http(
            403,
            "Zum Ändern von Projektdateien oder Verbindungen bitte Bauen wählen.",
        ));
    }
    let scope_ports =
        |scope: &super::projects::Scope| (json!(scope.ports), json!(scope.connect_ports));
    match action {
        "export" if get => {
            let archive = work!(|projects: &Arc<Projects>, repo: &Arc<Repository>| projects
                .archive(repo, ".", true))?;
            Ok(with_headers(
                file_body(archive),
                &[
                    (header::CONTENT_TYPE, "application/x-tar".into()),
                    (
                        header::CONTENT_DISPOSITION,
                        "attachment; filename=\"lumen-project.tar\"".into(),
                    ),
                ],
            ))
        }
        "ports" if get || post => {
            let request = if post {
                payload(body, None).await?
            } else {
                json!({})
            };
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let names = request.get("names").cloned().unwrap_or_else(|| json!([]));
                let ports = projects.ports(
                    repo,
                    &names,
                    request.get("connect").filter(|connect| !connect.is_null()),
                )?;
                Ok(json!({"ports":ports,"connect_ports":projects.scope(repo)?.connect_ports}))
            })?;
            Ok(reply(200, &value))
        }
        "launch" if post => {
            let request = payload(body, None).await?;
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                if let Some(command) = request["command"]
                    .as_str()
                    .filter(|command| !command.is_empty())
                {
                    return Ok(json!({"id":projects.run(repo, command, None)?}));
                }
                if repo.working.join("index.html").is_file() {
                    return Ok(json!({"ready":true}));
                }
                Err(http(
                    409,
                    "Die App benötigt einen Startbefehl und ein externes Ausführungsziel.",
                ))
            })?;
            Ok(reply(200, &value))
        }
        "snapshot" if post => {
            let request = payload(body, None).await?;
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let mut archive = projects.archive(repo, text(&request, "path")?, false)?;
                let size = archive.metadata()?.len();
                let mut hash = Sha256::new();
                super::hash_from(&mut archive, &mut hash)?;
                let scope = projects.scope(repo)?;
                Ok(
                    json!({"sha256":hash.finalize().iter().map(|b| format!("{b:02x}")).collect::<String>(),"size":size,
                    "ports":scope.ports.keys().collect::<Vec<_>>(),"connect_ports":scope.connect_ports}),
                )
            })?;
            Ok(reply(200, &value))
        }
        "publish" if post => {
            let request = payload(body, None).await?;
            let owner = part(1).to_owned();
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let target = projects.project(&owner, text(&request, "app_id")?, None)?;
                projects.publish(repo, &target, &request)
            })?;
            Ok(reply(200, &value))
        }
        "preview-live" | "preview-socket" if action == "preview-live" || get => {
            let local = work!(|projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let port = projects
                    .scope(repo)?
                    .ports
                    .get("PORT")
                    .copied()
                    .unwrap_or_default();
                projects.workload(repo)?.preview(port).map_err(|failure| match failure {
                    Failure::Value(_) => http(409, "Die Vorschau benötigt einen laufenden App-Server auf dem gewählten SSH-Ziel."),
                    other => other,
                })
            })?;
            if action == "preview-socket" {
                return Ok(reply(200, &json!({"port":local})));
            }
            let rest = uri.path().splitn(6, '/').nth(5).unwrap_or_default();
            let mut target = format!("http://127.0.0.1:{local}/{rest}");
            if let Some(query) = uri.query().filter(|query| !query.is_empty()) {
                target = format!("{target}?{query}");
            }
            let mut request = projects
                .client
                .request(method.clone(), target)
                .timeout(std::time::Duration::from_secs(30));
            for name in [
                "accept",
                "accept-language",
                "content-type",
                "range",
                "if-none-match",
                "if-modified-since",
                "cookie",
                "origin",
            ] {
                if let Some(value) = headers.get(name) {
                    request = request.header(name, value);
                }
            }
            request = request.header(
                "host",
                headers
                    .get("x-lumen-preview-host")
                    .and_then(|host| host.to_str().ok())
                    .unwrap_or("localhost"),
            );
            if !matches!(*method, Method::GET | Method::HEAD) {
                request = request.body(bytes(body).await?);
            }
            let upstream = request.send().await.map_err(|_| {
                http(
                    503,
                    "Der App-Server ist noch nicht erreichbar. Prüfe den laufenden Prozess.",
                )
            })?;
            let mut response = Response::new(Body::empty());
            *response.status_mut() = upstream.status();
            for name in [
                "content-type",
                "content-length",
                "content-range",
                "accept-ranges",
                "etag",
                "location",
                "set-cookie",
            ] {
                for value in upstream.headers().get_all(name) {
                    if let Ok(name) = header::HeaderName::from_bytes(name.as_bytes()) {
                        response.headers_mut().append(name, value.clone());
                    }
                }
            }
            *response.body_mut() = Body::from_stream(upstream.bytes_stream());
            Ok(response)
        }
        "preview" => {
            let rest = uri.path().splitn(6, '/').nth(5).unwrap_or_default();
            let name = percent_encoding::percent_decode_str(rest)
                .decode_utf8_lossy()
                .into_owned();
            let name = if name.is_empty() {
                "index.html".to_owned()
            } else {
                name
            };
            let kind = media_type(&name);
            let (source, size) = work!(move |_: &Arc<Projects>, repo: &Arc<Repository>| {
                let source = repo.source(&name)?;
                let size = source.metadata()?.len();
                Ok((source, size))
            })?;
            Ok(with_headers(
                file_body(source),
                &[
                    (header::CONTENT_TYPE, kind.into()),
                    (header::CONTENT_LENGTH, size.to_string()),
                    (header::CACHE_CONTROL, "no-store".into()),
                    (header::X_CONTENT_TYPE_OPTIONS, "nosniff".into()),
                    (header::CONTENT_SECURITY_POLICY, PREVIEW_POLICY.into()),
                ],
            ))
        }
        "import" if post => {
            let (mut archive, interrupted) = upload(body);
            let created = work!(move |_: &Arc<Projects>, repo: &Arc<Repository>| repo
                .create(None, Some(&mut archive)));
            if interrupted.load(Ordering::SeqCst) {
                return Err(http(400, "Die Dateiübertragung wurde unterbrochen."));
            }
            Ok(reply(200, &json!({"head":created?})))
        }
        "file" if put => {
            let name = argument("path").unwrap_or_default();
            let expected = headers
                .get(header::IF_MATCH)
                .and_then(|value| value.to_str().ok())
                .map(str::to_owned);
            let executable = match headers
                .get("x-executable")
                .and_then(|value| value.to_str().ok())
            {
                Some("true") => Some(true),
                Some("false") => Some(false),
                _ => None,
            };
            let (mut content, interrupted) = upload(body);
            let written = work!(move |_: &Arc<Projects>, repo: &Arc<Repository>| {
                // A cut upload must not replace the file: fail the stream instead of ending it.
                struct Whole<R>(R, Arc<AtomicBool>);
                impl<R: Read> Read for Whole<R> {
                    fn read(&mut self, buffer: &mut [u8]) -> std::io::Result<usize> {
                        match self.0.read(buffer)? {
                            0 if self.1.load(Ordering::SeqCst) => {
                                Err(std::io::Error::other("interrupted upload"))
                            }
                            size => Ok(size),
                        }
                    }
                }
                repo.write(
                    &name,
                    &mut Whole(&mut content, interrupted),
                    expected.as_deref(),
                    executable,
                )
            });
            match written {
                Ok(digest) => Ok(reply(200, &json!({"sha256":digest}))),
                Err(Failure::Io(error)) if error.to_string() == "interrupted upload" => {
                    Err(http(400, "Die Dateiübertragung wurde unterbrochen."))
                }
                Err(failure) => Err(failure),
            }
        }
        "file" if get => {
            let name = argument("path").unwrap_or_default();
            let (source, size, digest) =
                work!(move |_: &Arc<Projects>, repo: &Arc<Repository>| {
                    let mut source = repo.source(&name)?;
                    let mut hash = Sha256::new();
                    super::hash_from(&mut source, &mut hash)?;
                    std::io::Seek::rewind(&mut source)?;
                    let digest = hash
                        .finalize()
                        .iter()
                        .map(|b| format!("{b:02x}"))
                        .collect::<String>();
                    let size = source.metadata()?.len();
                    Ok((source, size, digest))
                })?;
            Ok(with_headers(
                file_body(source),
                &[
                    (header::CONTENT_TYPE, "application/octet-stream".into()),
                    (header::CONTENT_LENGTH, size.to_string()),
                    (header::ETAG, digest),
                ],
            ))
        }
        "create" if post => {
            let request = payload(body, Some(json!({}))).await?;
            let created = work!(move |_: &Arc<Projects>, repo: &Arc<Repository>| {
                repo.create(
                    request["remote"]
                        .as_str()
                        .filter(|remote| !remote.is_empty()),
                    None,
                )
            })?;
            Ok(reply(200, &json!({"head":created})))
        }
        "open" if post => {
            let request = payload(body, None).await?;
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let fields = request
                    .as_object()
                    .ok_or_else(|| Failure::value("Invalid request body"))?;
                let known = [
                    "configuration",
                    "mode",
                    "broker_port",
                    "model_port",
                    "passive",
                    "session_id",
                    "new_profile",
                ];
                if fields.keys().any(|name| !known.contains(&name.as_str())) {
                    return Err(Failure::value("Unknown open setting"));
                }
                let preview = if request["passive"] == true {
                    projects.scope(repo)?.preview_port
                } else {
                    let port = |name: &str| request[name].as_u64().unwrap_or(0) as u16;
                    projects
                        .start(
                            repo,
                            Opening {
                                configuration: fields
                                    .get("configuration")
                                    .cloned()
                                    .ok_or_else(|| Failure::value("Missing request field"))?,
                                mode: Some(request["mode"].as_str().unwrap_or("build").to_owned()),
                                broker_port: port("broker_port"),
                                model_port: port("model_port"),
                                passive: false,
                                session_id: request["session_id"].as_str().map(str::to_owned),
                                new_profile: request["new_profile"] == true,
                            },
                        )?
                        .preview_port
                };
                Ok(json!({"head":repo.head()?,"preview_port":preview}))
            })?;
            Ok(reply(200, &value))
        }
        "model-info" if post => {
            let request = payload(body, None).await?;
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let (model, provider) = (text(&request, "model")?, text(&request, "provider")?);
                let engine = projects.start(
                    repo,
                    Opening {
                        configuration: json!({"model":model,"provider":{provider:{"options":{"apiKey":"lumen-metadata-only"}}}}),
                        mode: Some(text(&request, "mode")?.to_owned()),
                        ..Opening::default()
                    },
                )?;
                let catalogue = projects.engine_json(
                    &engine,
                    reqwest::Method::GET,
                    "/config/providers",
                    None,
                    std::time::Duration::from_secs(30),
                )?;
                let short = model.strip_prefix(&format!("{provider}/")).unwrap_or(model);
                catalogue["providers"]
                    .as_array()
                    .and_then(|providers| providers.iter().find(|item| item["id"] == provider))
                    .and_then(|item| item["models"].get(short))
                    .map(|model| model["api"].clone())
                    .ok_or_else(|| {
                        http(
                            422,
                            "Dieses Modell ist für die Anbieteranbindung nicht bekannt.",
                        )
                    })
            })?;
            Ok(reply(200, &value))
        }
        "tree" if get => {
            let name = argument("path").unwrap_or_default();
            let items = work!(move |_: &Arc<Projects>, repo: &Arc<Repository>| repo.list(&name))?;
            Ok(reply(200, &json!({"items":items})))
        }
        "status" if get => {
            let value = work!(move |projects: &Arc<Projects>, repo: &Arc<Repository>| {
                let scope = projects.scope(repo)?;
                let (ports, connect) = scope_ports(&scope);
                Ok(
                    json!({"head":repo.head()?,"changes":repo.changes()?,"mode":scope.mode,"ports":ports,"connect_ports":connect,
                    "preview_port":scope.preview_port,"execution":projects.execution(repo, None, None)?}),
                )
            })?;
            Ok(reply(200, &value))
        }
        "diff" | "patch" if get => {
            let patch = action == "patch";
            let (tree, head, position) = (argument("tree"), argument("head"), argument("offset"));
            let (value, stream) = work!(move |_: &Arc<Projects>, repo: &Arc<Repository>| {
                let tree = match tree.filter(|tree| !tree.is_empty()) {
                    Some(tree) => tree,
                    None => repo.tree()?,
                };
                let current = repo.head()?;
                if head.is_some_and(|head| head != current) {
                    return Err(http(
                        409,
                        "Die gespeicherte Fassung wurde geändert. Bitte erneut prüfen.",
                    ));
                }
                if patch {
                    return Ok((Value::Null, Some(repo.diff_stream(&tree)?)));
                }
                let offset = position
                    .map_or(Ok(0), |offset| offset.parse::<u64>())
                    .map_err(|_| http(422, "Ungültige Diff-Position."))?;
                let mut page = repo.diff(&tree, offset)?;
                page["tree"] = json!(tree);
                page["head"] = json!(current);
                Ok((page, None))
            })?;
            match stream {
                Some(mut stream) => Ok(with_headers(
                    streamed(move || stream.chunk().ok().flatten()),
                    &[
                        (header::CONTENT_TYPE, "text/plain; charset=utf-8".into()),
                        (
                            header::CONTENT_DISPOSITION,
                            "attachment; filename=\"lumen-project.patch\"".into(),
                        ),
                    ],
                )),
                None => Ok(reply(200, &value)),
            }
        }
        "evidence" if get => {
            let current =
                work!(|projects: &Arc<Projects>, repo: &Arc<Repository>| projects.evidence(repo))?;
            Ok(reply(200, &json!({"current":current})))
        }
        "jobs" => jobs(projects, method, parts, body, repo, argument("offset")).await,
        "apply" if post => {
            let request = payload(body, None).await?;
            let head = work!(move |_: &Arc<Projects>, repo: &Arc<Repository>| {
                repo.apply(text(&request, "head")?, Some(text(&request, "tree")?))
            })?;
            Ok(reply(200, &json!({"head":head})))
        }
        "engine" => engine(projects, method, uri, body, repo, parts).await,
        _ => Ok(reply(
            404,
            &json!({"detail":"Projektfunktion nicht gefunden."}),
        )),
    }
}

async fn jobs(
    projects: Arc<Projects>,
    method: &Method,
    parts: &[String],
    body: Body,
    repo: Arc<Repository>,
    offset: Option<String>,
) -> Outcome<Response> {
    let part = |index: usize| parts.get(index).cloned().unwrap_or_default();
    if parts.len() == 4 {
        let request = if *method == Method::POST {
            Some(payload(body, None).await?)
        } else {
            None
        };
        let value = blocking(move || match request {
            Some(request) => {
                Ok(json!({"id":projects.run(&repo, text(&request, "command")?, None)?}))
            }
            None => Ok(projects.workload(&repo)?.jobs.listing()),
        })
        .await?;
        return Ok(reply(200, &value));
    }
    let (identity, delete) = (part(4), *method == Method::DELETE);
    let log = parts.len() == 6 && part(5) == "log" && *method == Method::GET;
    let (value, source) = blocking(move || {
        let broker = projects.job(&repo, &identity)?;
        if delete {
            broker.jobs.stop(&identity).map_err(job_failure)?;
        }
        if log {
            let path = repo.root.join("jobs/build").join(format!("{identity}.log"));
            return Ok((Value::Null, Some(std::fs::File::open(path)?)));
        }
        let offset = offset
            .map_or(Ok(0), |offset| offset.parse::<u64>())
            .map_err(|_| http(422, "Ungültige Ausgabeposition."))?;
        let mut value = broker
            .jobs
            .status(&identity, offset, false)
            .map_err(job_failure)?;
        let raw = STANDARD
            .decode(value["output"].as_str().unwrap_or_default())
            .unwrap_or_default();
        let mut output = String::from_utf8_lossy(&raw).into_owned();
        if value["skipped"].as_u64().is_some_and(|skipped| skipped > 0) {
            output = format!(
                "[Ältere Prozessausgabe wurde nach dem Speicherbudget verworfen.]\n{output}"
            );
        }
        value["output"] = json!(output);
        Ok((value, None))
    })
    .await?;
    match source {
        Some(source) => Ok(with_headers(
            file_body(source),
            &[(header::CONTENT_TYPE, "application/octet-stream".into())],
        )),
        None => Ok(reply(200, &value)),
    }
}

/// The request an engine receives: no caller-selected origin, directory header or upstream authentication.
fn upstream(
    projects: &Projects,
    engine: &Engine,
    method: &Method,
    path: &str,
    body: Option<Bytes>,
) -> reqwest::RequestBuilder {
    let mut request = projects
        .client
        .request(method.clone(), engine.url(path))
        .header("authorization", engine.authorization())
        .header("content-type", "application/json");
    if let Some(body) = body {
        request = request.body(body);
    }
    request
}

async fn engine(
    projects: Arc<Projects>,
    method: &Method,
    uri: &Uri,
    body: Body,
    repo: Arc<Repository>,
    parts: &[String],
) -> Outcome<Response> {
    let part = |index: usize| parts.get(index).map(String::as_str).unwrap_or_default();
    let arguments = query(uri);
    let mut path = format!("/{}", parts[4.min(parts.len())..].join("/"));
    if let Some(query) = uri.query().filter(|query| !query.is_empty()) {
        path = format!("{path}?{query}");
    }
    if ["directory", "workspace", "workspaceID"]
        .iter()
        .any(|name| arguments.contains_key(*name))
        || parts.len() < 5
    {
        return Err(http(
            422,
            "OpenCode verwendet nur dieses Projektverzeichnis.",
        ));
    }
    if !matches!(part(4), "session" | "permission" | "question") {
        return Err(http(
            404,
            "Diese OpenCode-Funktion gehört nicht zum Projekt.",
        ));
    }
    let (get, post) = (*method == Method::GET, *method == Method::POST);
    let raw = bytes(body).await?;
    let last = parts.last().map(String::as_str).unwrap_or_default();
    if !get {
        let value: Value = if raw.is_empty() {
            json!({})
        } else {
            serde_json::from_slice(&raw).map_err(|_| Failure::value("Invalid request body"))?
        };
        if part(4) == "session"
            && ["permission", "directory", "tools", "system", "command"]
                .iter()
                .any(|key| value.get(*key).is_some())
        {
            return Err(http(
                422,
                "Diese Projekteinstellung wird von Lumen verwaltet.",
            ));
        }
        if matches!(last, "share" | "init") {
            return Err(http(403, "Dieses Projekt bleibt privat."));
        }
    }
    let send = |engine: Arc<Engine>, method: Method, path: String, body: Option<Bytes>| {
        let projects = projects.clone();
        async move {
            upstream(&projects, &engine, &method, &path, body)
                .send()
                .await
                .map_err(|_| http(503, CONNECTING))
        }
    };
    if parts.len() == 5 && part(4) == "session" {
        if get {
            let limit = arguments
                .get("limit")
                .map(|limit| limit.parse::<usize>())
                .transpose()
                .map_err(|_| http(422, "Ungültige Verlaufsposition."))?;
            let (projects, repo) = (projects.clone(), repo.clone());
            let sessions = blocking(move || {
                let mut sessions = projects
                    .sessions(&repo)?
                    .into_iter()
                    .map(|(_, value)| value["info"].clone())
                    .collect::<Vec<_>>();
                sessions.sort_by(|a, b| {
                    let updated = |value: &Value| value["time"]["updated"].as_f64().unwrap_or(0.0);
                    updated(b).total_cmp(&updated(a))
                });
                sessions.truncate(limit.unwrap_or(usize::MAX));
                Ok(json!(sessions))
            })
            .await?;
            return Ok(reply(200, &sessions));
        }
        if post {
            let request: Value = if raw.is_empty() {
                json!({})
            } else {
                serde_json::from_slice(&raw).map_err(|_| Failure::value("Invalid request body"))?
            };
            if request
                .as_object()
                .is_none_or(|fields| fields.keys().any(|name| name != "title"))
            {
                return Err(http(
                    422,
                    "Ein neues Gespräch beginnt in einem eigenen privaten Profil.",
                ));
            }
            let (projects2, repo2) = (projects.clone(), repo.clone());
            let engine = blocking(move || {
                projects2.start(
                    &repo2,
                    Opening {
                        new_profile: true,
                        ..Opening::default()
                    },
                )
            })
            .await?;
            let body = if raw.is_empty() {
                Bytes::from_static(b"{}")
            } else {
                raw.clone()
            };
            let response =
                send(engine.clone(), Method::POST, "/session".into(), Some(body)).await?;
            if !response.status().is_success() {
                return Err(job_failure(http(response.status().as_u16(), "")));
            }
            let session: Value =
                serde_json::from_slice(&response.bytes().await.map_err(|_| http(503, CONNECTING))?)
                    .map_err(|_| http(503, CONNECTING))?;
            let created = session.clone();
            blocking(move || projects.remember(&repo, &engine, Some(&created))).await?;
            return Ok(reply(200, &session));
        }
    }
    let session = if part(4) == "session" && parts.len() > 5 {
        part(5).to_owned()
    } else {
        arguments.get("session").cloned().unwrap_or_default()
    };
    let single = part(4) == "session" && parts.len() == 6 && get;
    let events = parts.len() == 7 && part(4) == "session" && part(6) == "events" && get;
    let (projects2, repo2, identity) = (projects.clone(), repo.clone(), session.clone());
    let (info, engine) = blocking(move || {
        let info = projects2.session(&repo2, &identity)?;
        if single {
            return Ok((info, None));
        }
        if let Some(active) = projects2.active(&repo2)
            && active.profile.file_name().and_then(|name| name.to_str()) != info["profile"].as_str()
            && active.busy.load(Ordering::SeqCst)
        {
            return Err(http(
                409,
                "OpenCode arbeitet noch in einem anderen Gespräch.",
            ));
        }
        let engine = projects2.start(
            &repo2,
            Opening {
                passive: true,
                session_id: Some(identity),
                ..Opening::default()
            },
        )?;
        Ok((info, Some(engine)))
    })
    .await?;
    let Some(engine) = engine else {
        return Ok(reply(200, &info["info"]));
    };
    if events {
        let response = send(engine, Method::GET, "/event".into(), None).await?;
        return Ok(with_headers(
            event_stream(response, session),
            &[
                (header::CONTENT_TYPE, "text/event-stream".into()),
                (header::CACHE_CONTROL, "no-store".into()),
                (
                    header::HeaderName::from_static("x-accel-buffering"),
                    "no".into(),
                ),
            ],
        ));
    }
    if matches!(part(4), "permission" | "question") {
        let response = send(engine.clone(), Method::GET, format!("/{}", part(4)), None).await?;
        let pending: Value =
            serde_json::from_slice(&response.bytes().await.map_err(|_| http(503, CONNECTING))?)
                .map_err(|_| http(503, CONNECTING))?;
        if get {
            return Ok(reply(200, &pending));
        }
        let asked = pending
            .as_array()
            .is_some_and(|all| all.iter().any(|item| item["id"] == part(5)));
        if parts.len() != 7 || !asked {
            return Err(http(
                404,
                "Diese Rückfrage gehört nicht zu diesem Gespräch.",
            ));
        }
    }
    let conversation = part(4) == "session" && post;
    if conversation && matches!(last, "message" | "prompt_async") {
        engine.busy.store(true, Ordering::SeqCst);
    }
    let response = send(
        engine.clone(),
        method.clone(),
        path,
        (!raw.is_empty()).then_some(raw),
    )
    .await?;
    let kind = response
        .headers()
        .get("content-type")
        .and_then(|value| value.to_str().ok())
        .unwrap_or("application/json")
        .to_owned();
    let status = response.status();
    let finished = conversation && matches!(last, "message" | "abort");
    let mut stream = response.bytes_stream();
    let (parts_out, receive) = mpsc::channel::<Result<Bytes, std::io::Error>>(8);
    tokio::spawn(async move {
        while let Some(Ok(chunk)) = stream.next().await {
            if parts_out.send(Ok(chunk)).await.is_err() {
                break;
            }
        }
        if finished {
            engine.busy.store(false, Ordering::SeqCst);
            let _ = blocking(move || projects.remember(&repo, &engine, None)).await;
        }
    });
    let mut reply = with_headers(
        Body::from_stream(tokio_stream::wrappers::ReceiverStream::new(receive)),
        &[(header::CONTENT_TYPE, kind)],
    );
    *reply.status_mut() = status;
    Ok(reply)
}

/// Only one authorized conversation's events may leave its profile; heartbeats let the caller recheck its grant.
fn event_stream(response: reqwest::Response, session: String) -> Body {
    let visible = move |value: &Value| {
        value["type"]
            .as_str()
            .is_some_and(|kind| EVENTS.contains(&kind))
            && value.get("properties").is_none_or(Value::is_object)
            && value["properties"]["sessionID"] == session.as_str()
    };
    let (send, receive) = mpsc::channel::<Result<Bytes, std::io::Error>>(8);
    tokio::spawn(async move {
        if send
            .send(Ok(Bytes::from_static(b"data: {\"type\":\"ready\"}\n\n")))
            .await
            .is_err()
        {
            return;
        }
        let mut stream = response.bytes_stream();
        let (mut buffer, mut data, mut size) = (Vec::new(), Vec::<Vec<u8>>::new(), 0usize);
        while let Some(Ok(chunk)) = stream.next().await {
            buffer.extend_from_slice(&chunk);
            while let Some(end) = buffer.iter().position(|byte| *byte == b'\n') {
                let line = buffer.drain(..=end).collect::<Vec<_>>();
                size += line.len();
                if size > 1024 * 1024 {
                    return;
                }
                if let Some(rest) = line.strip_prefix(b"data:") {
                    data.push(rest.trim_ascii().to_vec());
                }
                if !line.trim_ascii().is_empty() {
                    continue;
                }
                let mut out = Vec::new();
                if !data.is_empty()
                    && let Ok(value) = serde_json::from_slice::<Value>(&data.join(&b'\n'))
                    && visible(&value)
                {
                    out.extend_from_slice(format!("data: {value}\n\n").as_bytes());
                }
                out.extend_from_slice(b": heartbeat\n\n");
                if send.send(Ok(Bytes::from(out))).await.is_err() {
                    return;
                }
                data.clear();
                size = 0;
            }
            if buffer.len() > 1024 * 1024 {
                return;
            }
        }
    });
    Body::from_stream(tokio_stream::wrappers::ReceiverStream::new(receive))
}

async fn desktops(
    projects: Arc<Projects>,
    method: &Method,
    parts: &[String],
    body: Body,
) -> Outcome<Response> {
    let request = payload(body, Some(json!({}))).await?;
    let (parts, post) = (parts.to_vec(), *method == Method::POST);
    let value = blocking(move || {
        let part = |index: usize| parts.get(index).map(String::as_str).unwrap_or_default();
        let relay = &projects.browsers.relay;
        let owner = canonical(part(1))?;
        if parts.len() == 2 && post {
            relay.grants(&owner, &request["grants"]);
            return Ok(json!({}));
        }
        let (device, instance) = (canonical(part(2))?, canonical(text(&request, "instance")?)?);
        match (parts.len(), part(3), post) {
            (4, "poll", true) => relay.poll(
                &owner,
                &device,
                &instance,
                &request["grant"],
                &request["title"],
            ),
            (4, "reply", true) => {
                relay.reply(
                    &owner,
                    &device,
                    &instance,
                    &canonical(text(&request, "id")?)?,
                    &request["result"],
                )?;
                Ok(json!({}))
            }
            _ => Err(http(404, "Desktop-Browseranfrage nicht gefunden.")),
        }
    })
    .await?;
    Ok(reply(200, &value))
}

async fn browsers(
    projects: Arc<Projects>,
    method: &Method,
    parts: &[String],
    body: Body,
) -> Outcome<Response> {
    if parts.len() < 3 {
        return Err(http(404, "Browsersitzung nicht gefunden."));
    }
    let missing = || http(404, "Browseraktion nicht gefunden.");
    let (parts, method) = (parts.to_vec(), method.clone());
    let listing = parts.len() == 3 && method == Method::GET;
    if !listing && parts.len() < 4 {
        return Err(missing());
    }
    let request = if listing {
        Value::Null
    } else {
        payload(body, Some(json!({}))).await?
    };
    let value = blocking(move || {
        let part = |index: usize| parts.get(index).map(String::as_str).unwrap_or_default();
        let (owner, context) = (canonical(part(1))?, canonical(part(2))?);
        let manager = &projects.browsers;
        if listing {
            return manager.listing(&owner, &context);
        }
        let identity = canonical(part(3))?;
        if parts.len() == 4 {
            if method == Method::POST {
                return manager.start(&owner, &identity, &context, text(&request, "target")?);
            }
            manager.check(&owner, &identity, &context)?;
            if method == Method::DELETE {
                manager.close(&owner, &identity)?;
                return Ok(json!({}));
            }
            if method == Method::PATCH {
                return manager.change(
                    &owner,
                    &identity,
                    &context,
                    &request["revision"],
                    &request["paused"],
                );
            }
        }
        if parts.len() == 5 && part(4) == "call" && method == Method::POST {
            let empty = json!({});
            return manager.call(
                &owner,
                &identity,
                &context,
                text(&request, "method")?,
                request.get("params").unwrap_or(&empty),
                request["human"] == true,
                request["call_id"].as_str(),
            );
        }
        Err(missing())
    })
    .await?;
    Ok(reply(200, &value))
}

async fn targets(
    projects: Arc<Projects>,
    method: &Method,
    parts: &[String],
    body: Body,
) -> Outcome<Response> {
    if *method == Method::GET && parts.len() == 1 {
        let items = blocking(move || projects.registry.listing()).await?;
        return Ok(reply(200, &json!({"items":items})));
    }
    let request = payload(body, None).await?;
    let (parts, method) = (parts.to_vec(), method.clone());
    let (status, value) = blocking(move || {
        let part = |index: usize| parts.get(index).map(String::as_str).unwrap_or_default();
        let registry = &projects.registry;
        let revision = request["revision"]
            .as_i64()
            .ok_or_else(|| http(422, "Ungültiger Verwaltungsauftrag."));
        if method == Method::POST && parts.len() == 1 {
            return Ok((201, registry.create(&request)?));
        }
        if parts.len() == 3
            && part(2) == "browser"
            && method == Method::POST
            && keys(&request, &["revision", "program"])
        {
            return Ok((
                200,
                registry.browser(part(1), revision?, &request["program"])?,
            ));
        }
        if parts.len() == 3
            && matches!(part(2), "check" | "activate")
            && method == Method::POST
            && keys(&request, &["revision"])
        {
            return Ok((
                200,
                registry.check(part(1), revision?, part(2) == "activate")?,
            ));
        }
        if parts.len() == 2 && method == Method::DELETE && keys(&request, &["revision"]) {
            let owner = registry.remove(part(1), revision?)?;
            let mut stop = Vec::new();
            for entry in std::fs::read_dir(projects.root.join(&owner))
                .into_iter()
                .flatten()
                .flatten()
            {
                let selected = std::fs::read(entry.path().join(".execution.json"))
                    .ok()
                    .and_then(|raw| serde_json::from_slice::<Value>(&raw).ok())
                    .is_some_and(|saved| saved["target"] == part(1));
                if selected {
                    stop.push((
                        owner.clone(),
                        entry.file_name().to_string_lossy().into_owned(),
                    ));
                }
            }
            projects.reconcile(&stop)?;
            return Ok((200, json!({"removed":true})));
        }
        Err(http(422, "Ungültiger Verwaltungsauftrag."))
    })
    .await?;
    Ok(reply(status, &value))
}

fn port() -> u16 {
    std::env::var("LUMEN_CODE_RUNTIME_PORT")
        .ok()
        .and_then(|port| port.parse().ok())
        .unwrap_or(8033)
}

pub async fn health() -> Result<(), Box<dyn std::error::Error>> {
    let reply = reqwest::Client::builder()
        .no_proxy()
        .timeout(std::time::Duration::from_secs(4))
        .build()?
        .get(format!("http://127.0.0.1:{}/health", port()))
        .bearer_auth(super::targets::runtime_token())
        .send()
        .await?;
    if !reply.status().is_success() {
        return Err(format!("project runtime answered {}", reply.status()).into());
    }
    Ok(())
}

/// `lumen-backend code-runtime`: serve the project runtime on its loopback port until SIGTERM.
pub async fn serve() -> Result<(), Box<dyn std::error::Error>> {
    use rustix::fs::{FlockOperation, Mode, OFlags, flock, open};
    use std::os::unix::fs::DirBuilderExt;
    rustix::process::umask(Mode::from_raw_mode(0o077));
    let root = std::path::PathBuf::from(
        std::env::var_os("LUMEN_CODE_ROOT").ok_or("LUMEN_CODE_ROOT is required")?,
    );
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&root)?;
    // One controller per project root.
    let lock = open(
        root.join(".controller.lock"),
        OFlags::CREATE | OFlags::RDWR | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )?;
    flock(&lock, FlockOperation::NonBlockingLockExclusive)?;
    let token = super::targets::runtime_token();
    if token.len() < 32 {
        return Err("A private runtime token is required".into());
    }
    let port = port();
    let projects = Projects::new(&root, &token, tokio::runtime::Handle::current());
    let app = App {
        projects: projects.clone(),
        token,
    };
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", port)).await?;
    let mut terminate = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let router = axum::Router::new().fallback(route).with_state(app);
    tokio::select! {
        served = axum::serve(listener, router) => served?,
        _ = terminate.recv() => {}
    }
    tokio::task::spawn_blocking(move || projects.shutdown()).await?;
    drop(lock);
    Ok(())
}
