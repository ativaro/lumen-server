//! Authenticated project runtime operations; the runtime never receives a user session.
pub(crate) mod history;
pub(crate) mod transfer;
use crate::held::Watched as _;
use crate::{
    access::{Database, Device, Error, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json, Router,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

const READER: &str = "Die Coding-Lesefreigabe oder Sitzung ist nicht mehr gültig.";
const READER_BUSY: &str = "Die Coding-Lesefreigabe wird gerade geändert. Bitte erneut versuchen.";
const UNAVAILABLE: &str = "Das Code-Projekt ist nicht zur Bearbeitung verfügbar.";
const ACTIVE: &str = "Bitte den laufenden Code-Auftrag zuerst beenden.";
const FOLDER: &str = "Bitte zuerst einen Projektordner anlegen oder importieren.";
const UNCONFIGURED: &str = "Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet.";
const UNREACHABLE: &str = "Die OpenCode-Projektlaufzeit ist nicht erreichbar.";
const PERMISSION: &str = r#"{"*":"allow","external_directory":"deny","lumen_*":"ask"}"#;

/// An authority failure, or the runtime's own status and detail passed through unchanged.
pub(crate) enum Failure {
    Api(ApiError),
    Runtime(StatusCode, Value),
}
impl From<ApiError> for Failure {
    fn from(value: ApiError) -> Self {
        Self::Api(value)
    }
}
impl From<sqlx::Error> for Failure {
    fn from(value: sqlx::Error) -> Self {
        Self::Api(value.into())
    }
}
impl From<Error> for Failure {
    fn from(value: Error) -> Self {
        Self::Api(value.into())
    }
}
impl IntoResponse for Failure {
    fn into_response(self) -> Response {
        match self {
            Self::Api(error) => error.into_response(),
            Self::Runtime(status, detail) => {
                (status, Json(json!({"detail":detail}))).into_response()
            }
        }
    }
}
type Result<T> = std::result::Result<T, Failure>;

fn fail(status: StatusCode, detail: &'static str) -> Failure {
    Failure::Api(ApiError(status, detail))
}
fn conflict(detail: &'static str) -> Failure {
    fail(StatusCode::CONFLICT, detail)
}
fn denied() -> Failure {
    fail(StatusCode::FORBIDDEN, READER)
}

/// Paired desktop devices use /bridge; browser, Mobile and the Code app use their session.
async fn caller(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction> {
    let mut tx = if uri.path().starts_with("/bridge/") {
        db.begin_device(headers, "code").await.map_err(|e| {
            if e == Error::DeviceCapability {
                denied()
            } else {
                e.into()
            }
        })?
    } else {
        let tx = db.begin(headers, method, Scope::Profile).await?;
        match &tx.session.device {
            Device::Mobile(_) => {
                for area in ["code", "tasks", "artifacts"] {
                    if !tx.session.capabilities.iter().any(|v| v == area) {
                        return Err(Error::DeviceCapability.into());
                    }
                }
            }
            Device::Desktop { app, .. } if app != "code" => {
                return Err(fail(
                    StatusCode::FORBIDDEN,
                    "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
                ));
            }
            _ => {}
        }
        tx
    };
    reader(&mut tx, db.origin()).await?;
    Ok(tx)
}

fn reader_policy(error: sqlx::Error) -> Failure {
    match error.as_database_error().and_then(|e| e.code()).as_deref() {
        Some("42501") => denied(),
        Some("55P03") => fail(StatusCode::SERVICE_UNAVAILABLE, READER_BUSY),
        _ => error.into(),
    }
}

/// Recheck the current session, device and Code app grant on this transaction.
async fn reader(tx: &mut RequestTransaction, origin: &str) -> Result<()> {
    let actor = tx.session.id;
    let csrf = tx.session.csrf.clone();
    let (device, kind, app) = match &tx.session.device {
        Device::Browser => (None, "", false),
        Device::Mobile(id) => (Some(*id), "mobile", false),
        Device::Desktop { id, app } => (Some(*id), "desktop", app == "code"),
        Device::Paired(id) => (Some(*id), "desktop", false),
        Device::Worker => return Err(denied()),
    };
    let cookie = !matches!(tx.session.device, Device::Paired(_));
    sqlx::query("SAVEPOINT code_runtime_reader")
        .execute(tx.connection())
        .await?;
    let checked = async {
        let c = tx.connection();
        sqlx::query("RESET ROLE").execute(&mut *c).await?;
        let mut valid = sqlx::query("SELECT id FROM users WHERE id=$1 AND active FOR SHARE NOWAIT")
            .bind(actor)
            .fetch_optional(&mut *c)
            .await?
            .is_some();
        if let Some(device) = device {
            valid &= sqlx::query("SELECT id FROM devices WHERE id=$1 AND user_id=$2 AND kind=$3 AND NOT revoked AND ARRAY['code','artifacts']::text[] <@ capabilities FOR SHARE NOWAIT")
                .bind(device).bind(actor).bind(kind).fetch_optional(&mut *c).await?.is_some();
        }
        let mut live = true;
        if cookie {
            let sessions: Vec<bool> = sqlx::query_scalar("SELECT expires>clock_timestamp() FROM sessions WHERE user_id=$1 AND csrf=$2 AND device_id IS NOT DISTINCT FROM $3 LIMIT 2 FOR SHARE NOWAIT")
                .bind(actor).bind(&csrf).bind(device).fetch_all(&mut *c).await?;
            valid &= sessions.len() == 1;
            live = sessions.first() == Some(&true);
        }
        if app {
            valid &= sqlx::query("SELECT 1 FROM desktop_app_logins l JOIN sessions s ON s.token_hash=l.session_hash WHERE s.user_id=$1 AND s.csrf=$2 AND s.device_id=$3 AND l.user_id=$1 AND l.device_id=$3 AND l.app='code' FOR SHARE OF l NOWAIT")
                .bind(actor).bind(&csrf).bind(device).fetch_optional(&mut *c).await?.is_some();
        }
        sqlx::query("SET LOCAL ROLE lumen_app").execute(&mut *c).await?;
        if valid && app {
            sqlx::query("SELECT lumen_lock_desktop_session($1,$2,$3,'code')")
                .bind(device)
                .bind(&csrf)
                .bind(origin)
                .execute(&mut *c)
                .await?;
        }
        Ok::<_, sqlx::Error>(valid && live)
    }
    .await;
    match checked {
        Ok(valid) => {
            sqlx::query("RELEASE SAVEPOINT code_runtime_reader")
                .execute(tx.connection())
                .await?;
            if !valid {
                return Err(denied());
            }
            Ok(())
        }
        Err(error) => {
            sqlx::query("ROLLBACK TO SAVEPOINT code_runtime_reader")
                .execute(tx.connection())
                .await?;
            Err(reader_policy(error))
        }
    }
}

/// The caller's own unarchived Code project (or native App), with its project association held.
async fn entry(tx: &mut RequestTransaction, id: Uuid, lock: bool, apps: bool) -> Result<Value> {
    let item = if lock {
        crate::code_library::locked(tx, id).await?
    } else {
        sqlx::query_scalar::<_, SqlJson<Value>>(
            "SELECT to_jsonb(e) FROM code_library e WHERE id=$1",
        )
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(fail(
            StatusCode::NOT_FOUND,
            "Sammlungseintrag nicht gefunden.",
        ))?
        .0
    };
    let kind = item["kind"].as_str().unwrap_or_default();
    if !(kind == "code" || apps && kind == "app")
        || item["archived"] != json!(false)
        || item["owner_id"].as_str() != Some(tx.session.id.to_string().as_str())
    {
        return Err(conflict(UNAVAILABLE));
    }
    if let Some(project) = item["project_id"].as_str() {
        let project: Uuid = project.parse().map_err(|_| invalid())?;
        project_access(tx, project).await?;
    }
    if kind == "app"
        && !sqlx::query_scalar::<_, bool>(
            "SELECT EXISTS(SELECT 1 FROM code_native_apps WHERE entry_id=$1)",
        )
        .bind(id)
        .fetch_one(tx.connection())
        .await?
    {
        return Err(conflict(
            "Diese App verwendet keine native Projektlaufzeit.",
        ));
    }
    Ok(item)
}

/// Retain the visible project association through the actual Code transaction.
async fn project_access(tx: &mut RequestTransaction, project: Uuid) -> Result<()> {
    let visible = "SELECT EXISTS(SELECT 1 FROM project_collections WHERE id=$1)";
    let gone = fail(
        StatusCode::NOT_FOUND,
        "Projekt nicht gefunden oder nicht mehr freigegeben.",
    );
    if !sqlx::query_scalar::<_, bool>(visible)
        .bind(project)
        .fetch_one(tx.connection())
        .await?
    {
        return Err(gone);
    }
    if !tx.lock_project(project).await? {
        return Err(fail(
            StatusCode::NOT_FOUND,
            "Projekt nicht mehr freigegeben.",
        ));
    }
    if !sqlx::query_scalar::<_, bool>(visible)
        .bind(project)
        .fetch_one(tx.connection())
        .await?
    {
        return Err(gone);
    }
    Ok(())
}

/// Caller plus entry, as one transaction; `finish` rechecks the reader before commit.
struct Call<'a> {
    db: &'a Database,
    headers: &'a HeaderMap,
    method: &'a Method,
    uri: &'a Uri,
    id: Uuid,
}
impl Call<'_> {
    async fn authorized(&self, lock: bool, apps: bool) -> Result<(RequestTransaction, Value)> {
        let mut tx = caller(self.db, self.headers, self.method, self.uri).await?;
        let item = entry(&mut tx, self.id, lock, apps).await?;
        Ok((tx, item))
    }
    async fn finish(&self, mut tx: RequestTransaction) -> Result<()> {
        reader(&mut tx, self.db.origin()).await?;
        tx.commit().await?;
        Ok(())
    }
    /// A short check before and after a runtime call that must not hold the entry.
    async fn check(&self, apps: bool) -> Result<RequestTransaction> {
        let (tx, _) = self.authorized(false, apps).await?;
        Ok(tx)
    }
}

async fn folder(tx: &mut RequestTransaction, id: Uuid) -> Result<Option<String>> {
    Ok(
        sqlx::query_scalar("SELECT head FROM code_native_projects WHERE entry_id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?,
    )
}

async fn saved_head(tx: &mut RequestTransaction, id: Uuid) -> Result<String> {
    folder(tx, id).await?.ok_or(conflict(FOLDER))
}

async fn active(tx: &mut RequestTransaction, ids: &[Uuid]) -> Result<bool> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=ANY($1) AND t.state IN ('queued','running','waiting_approval'))")
        .bind(ids).fetch_one(tx.connection()).await?)
}

/// A separate internal runtime capability, never the server's master key.
fn token() -> Result<String> {
    let value = crate::code_preview::runtime_token();
    if value.chars().count() < 32 {
        return Err(fail(StatusCode::SERVICE_UNAVAILABLE, UNCONFIGURED));
    }
    Ok(value)
}

fn client() -> &'static reqwest::Client {
    crate::code_preview::runtime_client()
}

fn endpoint(owner: Uuid, id: Uuid, path: &str) -> String {
    crate::code_preview::runtime_url(&crate::code_preview::endpoint(owner, id, path))
}

/// One JSON runtime call; `head` binds a project operation to its saved head.
async fn runtime(
    owner: Uuid,
    id: Uuid,
    method: Method,
    path: &str,
    value: Option<Value>,
    head: Option<&str>,
) -> Result<Value> {
    exchange(owner, id, method, path, value, head, None).await
}

async fn exchange(
    owner: Uuid,
    id: Uuid,
    method: Method,
    path: &str,
    value: Option<Value>,
    head: Option<&str>,
    snapshot: Option<Vec<u8>>,
) -> Result<Value> {
    let unreachable = || fail(StatusCode::SERVICE_UNAVAILABLE, UNREACHABLE);
    let mut request = client()
        .request(method, endpoint(owner, id, path))
        .bearer_auth(token()?);
    if let Some(head) = head {
        request = request.header("x-lumen-code-head", head);
    }
    if let Some(data) = snapshot {
        if path != "open" {
            return Err(invalid().into());
        }
        let control = serde_json::to_vec(&value.ok_or_else(invalid)?).map_err(|_| invalid())?;
        request = request
            .header("content-type", transfer::MIME)
            .body(reqwest::Body::wrap_stream(
                transfer::send(control, data).map_err(|_| invalid())?,
            ));
    } else if let Some(value) = value {
        request = request
            .header("content-type", "application/json")
            .body(serde_json::to_vec(&value).map_err(|_| invalid())?);
    }
    let response = request.watched().send().await.map_err(|_| unreachable())?;
    let status = response.status();
    let bytes = response.bytes().await.map_err(|_| unreachable())?;
    if !status.is_success() {
        let detail = serde_json::from_slice::<Value>(&bytes)
            .ok()
            .and_then(|v| v.get("detail").cloned())
            .unwrap_or_else(|| json!("Der Projektvorgang wurde nicht abgeschlossen."));
        return Err(Failure::Runtime(
            StatusCode::from_u16(status.as_u16()).unwrap_or(StatusCode::BAD_GATEWAY),
            detail,
        ));
    }
    if bytes.is_empty() {
        return Ok(Value::Null);
    }
    serde_json::from_slice(&bytes).map_err(|_| unreachable())
}

fn identity(value: &str) -> Result<Uuid> {
    Ok(crate::code_library::identity(value)?)
}

/// Authenticate before reading a bounded JSON body; FastAPI resolved the caller first.
async fn input(db: &Database, request: Request) -> Result<(HeaderMap, Method, Uri, Value)> {
    let (headers, method, uri) = (
        request.headers().clone(),
        request.method().clone(),
        request.uri().clone(),
    );
    caller(db, &headers, &method, &uri).await?.commit().await?;
    let (_, value, _slot) = crate::notes::body(request, crate::task_create::PROMPT_BODY).await?;
    Ok((headers, method, uri, value))
}

fn parse<T: for<'de> Deserialize<'de>>(value: Value) -> Result<T> {
    serde_json::from_value(value).map_err(|_| invalid().into())
}

fn chars(value: &str, max: usize) -> bool {
    value.chars().count() <= max
}
fn hash(value: &str) -> bool {
    value.is_empty()
        || matches!(value.len(), 40 | 64)
            && value
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields, default)]
struct GitAction {
    operation: String,
    branch: String,
    base: String,
    expected_head: String,
    tree: String,
    message: String,
    remote: String,
    remote_head: String,
    provider: String,
    title: String,
    body: String,
}
impl Default for GitAction {
    fn default() -> Self {
        Self {
            operation: "inspect".into(),
            provider: "forgejo".into(),
            branch: String::new(),
            base: String::new(),
            expected_head: String::new(),
            tree: String::new(),
            message: String::new(),
            remote: String::new(),
            remote_head: String::new(),
            title: String::new(),
            body: String::new(),
        }
    }
}
impl GitAction {
    fn valid(&self) -> bool {
        matches!(
            self.operation.as_str(),
            "inspect"
                | "branch"
                | "review"
                | "commit"
                | "remote"
                | "prepare_push"
                | "push"
                | "pr_inspect"
                | "pr_create"
        ) && matches!(self.provider.as_str(), "forgejo" | "github")
            && chars(&self.branch, 200)
            && chars(&self.base, 200)
            && chars(&self.message, 4000)
            && chars(&self.remote, 2048)
            && chars(&self.title, 300)
            && chars(&self.body, 30000)
            && [&self.expected_head, &self.tree, &self.remote_head]
                .iter()
                .all(|v| hash(v))
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Execution {
    target: String,
    #[serde(default)]
    mcp: Vec<String>,
}
impl Execution {
    fn from(value: Value) -> Result<Self> {
        let body: Self = parse(value)?;
        let mut chars = body.target.chars();
        let target = body.target.is_empty()
            || chars.next().is_some_and(|c| c.is_ascii_lowercase())
                && body.target.len() <= 40
                && chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-');
        if !target || body.mcp.len() > 16 {
            return Err(invalid().into());
        }
        Ok(body)
    }
}

/// `mode` absent is distinct from a chosen mode; null or any other text is rejected.
fn mode(value: Value, default: bool) -> Result<Option<&'static str>> {
    let object = value.as_object().ok_or_else(invalid)?;
    if object.keys().any(|k| k != "mode") {
        return Err(invalid().into());
    }
    match object.get("mode") {
        None => Ok(default.then_some("build")),
        Some(v) if v == "build" => Ok(Some("build")),
        Some(v) if v == "plan" => Ok(Some("plan")),
        Some(_) => Err(invalid().into()),
    }
}

fn configuration() -> Value {
    json!({"enabled_providers": [], "permission": serde_json::from_str::<Value>(PERMISSION).expect("constant permission")})
}

pub(crate) async fn info(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>> {
    let r = Call {
        db: &db,
        headers: &headers,
        method: &Method::GET,
        uri: &uri,
        id: identity(&id)?,
    };
    let (tx, item) = r.authorized(true, true).await?;
    r.finish(tx).await?;
    Ok(Json(
        json!({"id":item["id"],"revision":item["revision"],"title":item["title"],"kind":item["kind"]}),
    ))
}

pub(crate) async fn create(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Create {
        entry_revision: i64,
        #[serde(default)]
        remote: Option<String>,
        /// The access to a private repository, saved once the clone worked.
        #[serde(default)]
        access: Option<crate::code_git_access::Access>,
    }
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: Create = parse(value)?;
    let host = body
        .remote
        .as_deref()
        .and_then(crate::code_git_access::origin);
    if let Some(access) = &body.access {
        access.check()?;
    }
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, item) = r.authorized(true, false).await?;
    if item["revision"] != json!(body.entry_revision) {
        return Err(conflict(
            "Code-Projekt inzwischen geändert. Bitte neu laden.",
        ));
    }
    if let Some(head) = folder(&mut tx, id).await? {
        r.finish(tx).await?;
        return Ok(Json(json!({"head":head})));
    }
    let owner = tx.session.id;
    let saved = match (&body.access, &host) {
        (None, Some(host)) => crate::code_git_access::saved(&mut tx, host).await?,
        _ => None,
    };
    r.finish(tx).await?;
    // With a Git address the runtime clones from a foreign server: the entry is free meanwhile. Asking twice is
    // harmless, the runtime keeps the folder it already made.
    let body_remote =
        json!({"remote":body.remote, "access": body.access.as_ref().or(saved.as_ref())});
    let result = runtime(owner, id, Method::POST, "create", Some(body_remote), None).await?;
    let (mut tx, item) = r.authorized(true, false).await?;
    if item["revision"] != json!(body.entry_revision) {
        return Err(conflict(
            "Code-Projekt inzwischen geändert. Bitte neu laden.",
        ));
    }
    if let Some(head) = folder(&mut tx, id).await? {
        r.finish(tx).await?;
        return Ok(Json(json!({"head":head})));
    }
    sqlx::query(
        "INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES($1,lumen_uid(),$2)",
    )
    .bind(id)
    .bind(result["head"].as_str())
    .execute(tx.connection())
    .await?;
    if let (Some(access), Some(host)) = (&body.access, &host) {
        crate::code_git_access::save(&mut tx, host, access).await?;
    }
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn cancel_git(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>> {
    let r = Call {
        db: &db,
        headers: &headers,
        method: &Method::POST,
        uri: &uri,
        id: identity(&id)?,
    };
    let tx = r.check(false).await?;
    let result = runtime(
        tx.session.id,
        r.id,
        Method::POST,
        "cancel-git",
        Some(json!({})),
        None,
    )
    .await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn open(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let mode = mode(value, false)?;
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, _) = r.authorized(true, false).await?;
    let (owner, head) = (tx.session.id, saved_head(&mut tx, id).await?);
    r.finish(tx).await?;
    // OpenCode startup callbacks need the same entry; retain no writer across the runtime call.
    let body = json!({"configuration":configuration(),"mode":mode,"passive":true});
    let result = runtime(owner, id, Method::POST, "open", Some(body), Some(&head)).await?;
    let (tx, _) = r.authorized(true, false).await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn change_mode(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let mode = mode(value, true)?;
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, _) = r.authorized(true, false).await?;
    if active(&mut tx, &[id]).await? {
        return Err(conflict(ACTIVE));
    }
    let head = saved_head(&mut tx, id).await?;
    // The next turn opens its engine with this mode; choosing it starts none, so it needs no program.
    let result = runtime(
        tx.session.id,
        id,
        Method::POST,
        "mode",
        Some(json!({"mode":mode})),
        Some(&head),
    )
    .await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn git(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: GitAction = parse(value)?;
    if !body.valid() {
        return Err(invalid().into());
    }
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, _) = r.authorized(true, false).await?;
    if active(&mut tx, &[id]).await? {
        return Err(conflict(ACTIVE));
    }
    let head = saved_head(&mut tx, id).await?;
    let value = serde_json::to_value(body).map_err(|_| invalid())?;
    let result = runtime(
        tx.session.id,
        id,
        Method::POST,
        "git",
        Some(value),
        Some(&head),
    )
    .await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn execution_targets(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>> {
    let r = Call {
        db: &db,
        headers: &headers,
        method: &Method::GET,
        uri: &uri,
        id: identity(&id)?,
    };
    let tx = r.check(true).await?;
    let owner = tx.session.id;
    r.finish(tx).await?;
    let mut result = runtime(owner, r.id, Method::GET, "execution", None, None).await?;
    // The server knows this, not the runner: whether previews open in a window of their own.
    result["preview_window"] = crate::code_preview::configured(&db).is_some().into();
    let tx = r.check(true).await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn execution(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body = Execution::from(value)?;
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, _) = r.authorized(true, true).await?;
    if active(&mut tx, &[id]).await? {
        return Err(conflict(ACTIVE));
    }
    let value = serde_json::to_value(body).map_err(|_| invalid())?;
    let result = runtime(
        tx.session.id,
        id,
        Method::POST,
        "execution",
        Some(value),
        None,
    )
    .await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn check_execution(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body = Execution::from(value)?;
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let tx = r.check(true).await?;
    let owner = tx.session.id;
    r.finish(tx).await?;
    let result = runtime(
        owner,
        id,
        Method::POST,
        "execution-check",
        Some(json!({"target":body.target})),
        None,
    )
    .await?;
    let tx = r.check(true).await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn turns(
    State(db): State<Database>,
    Path(id): Path<String>,
    Query(params): Query<HashMap<String, String>>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>> {
    let id = identity(&id)?;
    let offset = params
        .get("offset")
        .map_or(Ok(0), |v| v.trim().parse::<i64>())
        .map_err(|_| invalid())?;
    if offset < 0 {
        return Err(fail(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Ungültige Verlaufsposition.",
        ));
    }
    let r = Call {
        db: &db,
        headers: &headers,
        method: &Method::GET,
        uri: &uri,
        id,
    };
    let (mut tx, _) = r.authorized(true, false).await?;
    // Her words only where the conversation shows them from this list: waiting, or ended without an answer the engine
    // kept. The list is read every few seconds, and an order can be long.
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('session_id',n.session_id,'mode',n.mode,'id',t.id,'state',t.state,'created',t.created,'prompt',CASE WHEN t.state IN ('queued','failed','interrupted') THEN t.prompt ELSE '' END,'model',t.model,'error',t.error,'shortened',t.engine_trace->'shortened') FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=$1 ORDER BY n.created DESC LIMIT 51 OFFSET $2")
        .bind(id).bind(offset).fetch_all(tx.connection()).await?;
    let next = (rows.len() > 50).then_some(offset + 50);
    let mut items: Vec<Value> = rows.into_iter().take(50).map(|r| r.0).collect();
    history::present_turns(&mut tx, items.iter_mut().collect()).await?;
    r.finish(tx).await?;
    Ok(Json(json!({"items":items,"next":next})))
}

pub(crate) async fn apply(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    #[derive(Deserialize, Serialize)]
    #[serde(deny_unknown_fields)]
    struct Apply {
        head: String,
        tree: String,
    }
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: Apply = parse(value)?;
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, _) = r.authorized(true, false).await?;
    let head: Option<String> =
        sqlx::query_scalar("SELECT head FROM code_native_projects WHERE entry_id=$1 FOR UPDATE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let Some(head) = head.filter(|h| *h == body.head) else {
        return Err(conflict(
            "Die gespeicherte Fassung wurde inzwischen geändert. Bitte neu laden.",
        ));
    };
    if active(&mut tx, &[id]).await? {
        return Err(conflict(ACTIVE));
    }
    let value = serde_json::to_value(&body).map_err(|_| invalid())?;
    let result = runtime(
        tx.session.id,
        id,
        Method::POST,
        "apply",
        Some(value),
        Some(&head),
    )
    .await?;
    sqlx::query("UPDATE code_native_projects SET head=$1,applied_through=(SELECT max(created) FROM code_native_turns WHERE entry_id=$2) WHERE entry_id=$2")
        .bind(result["head"].as_str()).bind(id).execute(tx.connection()).await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn merge_fork(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct MergeFork {
        other: Uuid,
    }
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: MergeFork = parse(value)?;
    if id == body.other {
        return Err(conflict("Bitte eine andere Arbeitskopie wählen."));
    }
    let (first, second) = if id < body.other {
        (id, body.other)
    } else {
        (body.other, id)
    };
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id: first,
    };
    let (mut tx, _) = r.authorized(true, false).await?;
    entry(&mut tx, second, true, false).await?;
    if active(&mut tx, &[id, body.other]).await? {
        return Err(conflict(
            "Bitte laufende Aufträge in beiden Kopien zuerst beenden.",
        ));
    }
    let head = saved_head(&mut tx, id).await?;
    let result = runtime(
        tx.session.id,
        id,
        Method::POST,
        "merge-fork",
        Some(json!({"other":body.other})),
        Some(&head),
    )
    .await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

/// The caller of a Code project again, to read the materials of a turn. A paired bridge has
/// proven its source areas already and reads them as its account.
pub(crate) async fn source_reader(
    db: &Database,
    headers: &HeaderMap,
    bridge: bool,
) -> std::result::Result<RequestTransaction, ApiError> {
    let uri = Uri::from_static(if bridge { "/bridge/" } else { "/api/" });
    let mut tx = caller(db, headers, &Method::POST, &uri)
        .await
        .map_err(plain)?;
    if bridge {
        tx.session.device = Device::Worker;
    }
    Ok(tx)
}

/// The turn's own earlier submission (mode and conversation), if this is its repeat.
async fn known_turn(tx: &mut RequestTransaction, key: &str) -> Result<Option<(String, String)>> {
    Ok(sqlx::query_as("SELECT n.mode,n.session_id FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE t.actor_id=lumen_uid() AND t.idempotency_key=$1")
        .bind(key).fetch_optional(tx.connection()).await?)
}

/// The principal of a Code turn: a phone keeps its code and tasks areas, and every device its
/// current Code grant revision.
async fn turn_principal(tx: &mut RequestTransaction) -> Result<(Option<Uuid>, Option<i32>)> {
    if let Device::Mobile(device) = tx.session.device {
        for area in ["code", "tasks"] {
            sqlx::query("SELECT lumen_lock_mobile($1,$2)")
                .bind(device)
                .bind(area)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        }
    }
    let Some(device) = crate::task_read::device(tx) else {
        return Ok((None, None));
    };
    let revision: i32 = sqlx::query_scalar("SELECT lumen_lock_code_workflow_device($1,NULL)")
        .bind(device)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| {
            crate::task_read::policy(
                e,
                "Die ursprüngliche Code-Gerätefreigabe ist nicht mehr gültig.",
            )
        })?;
    Ok((Some(device), Some(revision)))
}

const TURN_DENIED: &str = "Die Code-Auftragsfreigabe wurde geändert oder entzogen.";

/// One contribution to a Code project's conversation becomes a durable task.
/// The turn's conversation exists in this project and is a main conversation.
/// Asks the project runtime, so no transaction is open meanwhile.
async fn main_session(owner: Uuid, id: Uuid, head: &str, session: &str) -> Result<()> {
    let info = runtime(
        owner,
        id,
        Method::GET,
        &format!("engine/session/{session}"),
        None,
        Some(head),
    )
    .await?;
    if info["version"]
        .as_str()
        .is_some_and(|v| v.starts_with("1."))
    {
        return Err(conflict(
            "Dieses frühere Gespräch bleibt lesbar. Bitte ein neues Gespräch beginnen.",
        ));
    }
    if info["parentID"]
        .as_str()
        .is_some_and(|parent| !parent.is_empty())
    {
        return Err(fail(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Bitte das Hauptgespräch fortsetzen.",
        ));
    }
    Ok(())
}

pub(crate) async fn start_turn(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Response> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Turn {
        entry_revision: i64,
        prompt: String,
        #[serde(default)]
        mode: Option<String>,
        session_id: String,
        idempotency_key: Uuid,
        #[serde(default)]
        model: Option<String>,
        #[serde(default)]
        attachments: Vec<Value>,
    }
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: Turn = parse(value)?;
    let mode = body.mode.as_deref().unwrap_or("build");
    let session = body.session_id.strip_prefix("ses_").unwrap_or("");
    let model_shape = |model: &String| {
        model.chars().count() <= 200
            && model.split_once('/').is_some_and(|(provider, name)| {
                (1..=80).contains(&provider.len())
                    && provider
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
                    && (1..=160).contains(&name.chars().count())
                    && !name.chars().any(lumen_memory::unicode::whitespace)
            })
    };
    if body.entry_revision < 1
        || body.prompt.is_empty()
        || !matches!(mode, "plan" | "build")
        || session.is_empty()
        || !session.bytes().all(|b| b.is_ascii_alphanumeric())
        || body.attachments.len() > 20
        || !body.model.as_ref().is_none_or(model_shape)
    {
        return Err(invalid().into());
    }
    let sources: Vec<crate::task_sources::Source> =
        serde_json::from_value(json!(body.attachments)).map_err(|_| invalid())?;
    let bridge = uri.path().starts_with("/bridge/");
    let key = format!("code-native:{id}:{}", body.idempotency_key);
    let changed = || conflict("Code-Projekt inzwischen geändert. Bitte neu laden.");
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, item) = r.authorized(false, false).await?;
    if item["revision"].as_i64() != Some(body.entry_revision) {
        return Err(changed());
    }
    turn_principal(&mut tx).await?;
    let (owner, head) = (tx.session.id, saved_head(&mut tx, id).await?);
    r.finish(tx).await?;
    // An unknown or child conversation is refused before any selected source is looked at.
    main_session(owner, id, &head, &body.session_id).await?;
    // Materials are read before the writer order is entered: reading a document may take long.
    let (mut tx, item) = r.authorized(false, false).await?;
    if item["revision"].as_i64() != Some(body.entry_revision) {
        return Err(changed());
    }
    let (device, _) = turn_principal(&mut tx).await?;
    if let Some(device) = device {
        crate::code_authoring::source_access(&mut tx, device, &[], &body.attachments).await?;
    }
    let existing = known_turn(&mut tx, &key).await?;
    let snapshots = if existing.is_some() || sources.is_empty() {
        tx.commit().await?;
        json!([])
    } else {
        if bridge {
            tx.session.device = Device::Worker;
        }
        let destination = crate::file_upload::Owner(tx.session.id, None);
        let reopen = crate::task_sources::Reopen::Code(&headers, bridge);
        match crate::task_sources::prepare(&db, tx, reopen, &sources, &destination).await {
            Ok((prepared, snapshots)) => {
                prepared.commit().await?;
                snapshots
            }
            Err(error) => {
                return Ok(crate::project_source::decoder(error)?);
            }
        }
    };
    // Asked again after the read, still before the entry is locked.
    main_session(owner, id, &head, &body.session_id).await?;
    let (mut tx, item) = r.authorized(true, false).await?;
    if item["revision"].as_i64() != Some(body.entry_revision) {
        return Err(changed());
    }
    let (device, revision) = turn_principal(&mut tx).await?;
    // A main conversation is its own whole lineage.
    let lineage = vec![body.session_id.clone()];
    materials(&mut tx, db.origin(), id, None, Some(lineage)).await?;
    if let Some(device) = device {
        crate::code_authoring::source_access(&mut tx, device, &[], &body.attachments).await?;
    }
    let existing = known_turn(&mut tx, &key).await?;
    match &existing {
        Some((known_mode, known_session))
            if known_mode != mode || *known_session != body.session_id =>
        {
            return Err(conflict(
                "Dieser Sendevorgang wurde bereits anders verwendet.",
            ));
        }
        Some(_) => {}
        None => {
            if !sources.is_empty() && snapshots == json!([]) {
                // The earlier submission vanished between the two steps; send again.
                return Err(changed());
            }
            capacity(&mut tx, id).await?;
            let active: Vec<(String, String)> = sqlx::query_as("SELECT n.session_id,n.mode FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=$1 AND t.state IN ('queued','running','waiting_approval')")
                .bind(id).fetch_all(tx.connection()).await?;
            if active
                .iter()
                .any(|(open, kind)| *open != body.session_id || kind != mode)
            {
                return Err(conflict(
                    "Ergänze das laufende Gespräch im selben Modus oder beende es zuerst.",
                ));
            }
            if active.len() >= 8 {
                return Err(conflict(
                    "Es warten bereits acht Beiträge. Bitte zuerst abarbeiten lassen.",
                ));
            }
        }
    }
    let (_, cfg) = crate::provider::config(&mut tx, false).await?;
    let text = |key| crate::provider::text(&cfg, key);
    let selected = match body.model.as_deref().filter(|model| !model.is_empty()) {
        Some(model) => model,
        None => text("model"),
    };
    if selected.is_empty() {
        return Err(conflict(
            "Bitte zuerst eine Modellanbindung einrichten und ein Modell auswählen.",
        ));
    }
    if crate::taskexec_engine::anonymous(&cfg, selected) {
        return Err(conflict(
            "Der anonyme OpenCode-Zugang ist derzeit deaktiviert. Bitte eine eigene KI-Anbindung mit Schlüssel oder freigegebener Anbieteradresse einrichten.",
        ));
    }
    let provider = if text("provider").is_empty() {
        let model = if text("model").is_empty() {
            "opencode/"
        } else {
            text("model")
        };
        model.split('/').next().unwrap_or("")
    } else {
        text("provider")
    };
    if selected.split('/').next() != Some(provider) {
        return Err(fail(
            StatusCode::BAD_REQUEST,
            "Bitte die passende Anbieteranbindung für dieses Modell auswählen.",
        ));
    }
    let intent =
        json!({"prompt":body.prompt,"model":selected,"attachments":sources,"idempotency_key":key});
    let task = crate::task_create::code_turn(&mut tx, intent, &snapshots, db.origin()).await?;
    if existing.is_none() {
        let csrf = (!bridge).then(|| tx.session.csrf.clone());
        sqlx::query("SELECT lumen_bind_code_native_turn($1,$2,$3,$4,$5,$6,$7)")
            .bind(task)
            .bind(id)
            .bind(mode)
            .bind(&body.session_id)
            .bind(device)
            .bind(revision)
            .bind(csrf)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, TURN_DENIED))?;
        sqlx::query("UPDATE code_library SET last_task=$1,last_used=now() WHERE id=$2")
            .bind(task)
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    let held: bool = sqlx::query_scalar("SELECT lumen_lock_code_native_turn($1,true)")
        .bind(task)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, TURN_DENIED))?;
    if held {
        entry(&mut tx, id, false, false).await?;
    }
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    r.finish(tx).await?;
    Ok(Json(crate::task_api::public(row.0)).into_response())
}

/// The reader of one Code project, for its model catalogue.
pub(crate) async fn model_reader(
    db: &Database,
    headers: &HeaderMap,
    bridge: bool,
    id: Uuid,
) -> std::result::Result<RequestTransaction, ApiError> {
    let uri = Uri::from_static(if bridge { "/bridge/" } else { "/api/" });
    let read = async {
        let mut tx = caller(db, headers, &Method::GET, &uri).await?;
        entry(&mut tx, id, false, false).await?;
        Ok(tx)
    };
    read.await.map_err(plain)
}

pub(crate) async fn models(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>> {
    let id = identity(&id)?;
    let bridge = uri.path().starts_with("/bridge/");
    Ok(Json(
        crate::provider_models::code(&db, &headers, bridge, id).await?,
    ))
}

/// A reviewed, independent copy: the runtime forks first, then the entry and its head are saved.
pub(crate) async fn fork(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Fork {
        title: String,
        branch: String,
        operation_id: Uuid,
    }
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: Fork = parse(value)?;
    if body.title.is_empty()
        || !chars(&body.title, 160)
        || body.branch.is_empty()
        || !chars(&body.branch, 200)
        || body.branch.starts_with('-')
        || body.branch.chars().any(char::is_whitespace)
    {
        return Err(invalid().into());
    }
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, source) = r.authorized(false, false).await?;
    let target = Uuid::new_v5(
        &tx.session.id,
        format!("code-fork:{}", body.operation_id).as_bytes(),
    );
    if target == id {
        return Err(conflict("Die Zielkopie muss unabhängig sein."));
    }
    if let Device::Mobile(device) = tx.session.device {
        sqlx::query("SELECT lumen_lock_mobile($1,'code')")
            .bind(device)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    let running: i64 = sqlx::query_scalar("SELECT count(*) FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE t.actor_id=lumen_uid() AND t.state IN ('queued','running','waiting_approval')")
        .fetch_one(tx.connection()).await?;
    if running >= 4 {
        return Err(conflict(
            "Es laufen bereits vier Code-Aufträge. Bitte einen davon beenden.",
        ));
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("code-fork:{target}"))
        .execute(tx.connection())
        .await?;
    let head = saved_head(&mut tx, id).await?;
    let result = runtime(
        tx.session.id,
        id,
        Method::POST,
        "fork",
        Some(json!({"other":target,"branch":body.branch})),
        Some(&head),
    )
    .await?;
    // Only a finished runtime copy is saved: entry and head in one unit.
    let entry = json!({"kind":"code","title":body.title,"project_id":source["project_id"]});
    let row = crate::code_writes::saved(
        &db,
        &mut tx,
        entry.as_object().ok_or_else(invalid)?,
        target,
        result["head"].as_str().ok_or_else(invalid)?,
        None,
    )
    .await?;
    r.finish(tx).await?;
    Ok(Json(row))
}

/// The startup command of a saved app; the removed automatic static server starts nothing.
fn startup(command: &str) -> &str {
    if command == "python -m http.server \"$PORT\" --bind 127.0.0.1" {
        ""
    } else {
        command
    }
}

pub(crate) async fn app_snapshot(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Snapshot {
        path: String,
    }
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: Snapshot = parse(value)?;
    if body.path.is_empty() {
        return Err(invalid().into());
    }
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, _) = r.authorized(true, false).await?;
    let head = saved_head(&mut tx, id).await?;
    let result = runtime(
        tx.session.id,
        id,
        Method::POST,
        "snapshot",
        Some(json!({"path":body.path})),
        Some(&head),
    )
    .await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

/// A reviewed complete app receives its own private files and runtime.
pub(crate) async fn publish(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Publish {
        path: String,
        operation_id: Uuid,
        sha256: String,
        title: String,
        #[serde(default)]
        command: String,
        #[serde(default)]
        ports: Vec<String>,
        #[serde(default)]
        connect_ports: Vec<u16>,
    }
    let port = |name: &String| {
        let stem = name.strip_suffix("_PORT");
        name == "PORT"
            || stem.is_some_and(|stem| {
                stem.starts_with(|c: char| c.is_ascii_uppercase())
                    && stem
                        .chars()
                        .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_')
            })
    };
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: Publish = parse(value)?;
    if body.path.is_empty()
        || body.sha256.len() != 64
        || !body
            .sha256
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        || body.title.is_empty()
        || !chars(&body.title, 160)
        || !body.ports.iter().all(port)
        || body.connect_ports.contains(&0)
    {
        return Err(invalid().into());
    }
    let app_id = Uuid::new_v5(&id, format!("native-app:{}", body.operation_id).as_bytes());
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, source) = r.authorized(false, false).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("code-publish:{id}"))
        .execute(tx.connection())
        .await?;
    // FOR SHARE keeps the reviewed revision and still lets the new entry reference its source.
    let current: Option<i32> =
        sqlx::query_scalar("SELECT revision FROM code_library WHERE id=$1 FOR SHARE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    if current.map(i64::from) != source["revision"].as_i64() {
        return Err(conflict(
            "Code-Projekt inzwischen geändert. Bitte neu laden.",
        ));
    }
    let previous: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('app',to_jsonb(a),'entry',to_jsonb(e)-'owner_id') FROM code_native_apps a JOIN code_library e ON e.id=a.entry_id WHERE a.entry_id=$1")
        .bind(app_id).fetch_optional(tx.connection()).await?;
    if let Some(SqlJson(previous)) = previous {
        let app = &previous["app"];
        if app["sha256"] != json!(body.sha256)
            || app["source_path"] != json!(body.path)
            || startup(app["command"].as_str().unwrap_or("")) != startup(&body.command)
            || app["ports"] != json!(body.ports)
            || app["connect_ports"] != json!(body.connect_ports)
            || previous["entry"]["title"] != json!(body.title)
        {
            return Err(conflict(
                "Dieser App-Speichervorgang wurde bereits anders verwendet.",
            ));
        }
        r.finish(tx).await?;
        return Ok(Json(crate::drive::public_row(SqlJson(
            previous["entry"].clone(),
        ))));
    }
    let head = saved_head(&mut tx, id).await?;
    let result = runtime(
        tx.session.id,
        id,
        Method::POST,
        "publish",
        Some(json!({"app_id":app_id,"path":body.path,"sha256":body.sha256})),
        Some(&head),
    )
    .await?;
    // The reviewed app and its runtime rows are saved in one unit.
    let entry = json!({"kind":"app","title":body.title,"project_id":source["project_id"],
        "definition":{"runtime":"native","code_entry":id.to_string(),
            "code_revision":source["revision"].to_string(),"code_sha256":body.sha256}});
    let row = crate::code_writes::saved(
        &db,
        &mut tx,
        entry.as_object().ok_or_else(invalid)?,
        app_id,
        result["head"].as_str().ok_or_else(invalid)?,
        Some(crate::code_writes::App {
            source: id,
            path: &body.path,
            sha256: &body.sha256,
            command: &body.command,
            ports: &body.ports,
            connect_ports: &body.connect_ports,
        }),
    )
    .await?;
    r.finish(tx).await?;
    Ok(Json(row))
}

/// Start a Code project or a saved app in its own runtime.
pub(crate) async fn launch(
    State(db): State<Database>,
    Path(id): Path<String>,
    method: Method,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>> {
    let id = identity(&id)?;
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let (mut tx, _) = r.authorized(true, true).await?;
    let app: Option<(String, SqlJson<Value>, SqlJson<Value>)> = sqlx::query_as(
        "SELECT command,ports,connect_ports FROM code_native_apps WHERE entry_id=$1",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let head = saved_head(&mut tx, id).await?;
    let owner = tx.session.id;
    if let Some((_, ports, connect)) = &app {
        runtime(
            owner,
            id,
            Method::POST,
            "ports",
            Some(json!({"names":ports.0,"connect":connect.0})),
            Some(&head),
        )
        .await?;
    }
    let command = app.as_ref().map(|(command, ..)| startup(command));
    let result = runtime(
        owner,
        id,
        Method::POST,
        "launch",
        Some(json!({"command":command})),
        Some(&head),
    )
    .await?;
    r.finish(tx).await?;
    Ok(Json(result))
}

pub(crate) async fn parallel(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>> {
    let r = Call {
        db: &db,
        headers: &headers,
        method: &Method::GET,
        uri: &uri,
        id: identity(&id)?,
    };
    let mut tx = r.check(false).await?;
    let (owner, head) = (tx.session.id, saved_head(&mut tx, r.id).await?);
    r.finish(tx).await?;
    let value = runtime(owner, r.id, Method::GET, "parallel", None, Some(&head)).await?;
    let mut tx = r.check(false).await?;
    let source = value["source"].as_str().unwrap_or_default().to_owned();
    let children: Vec<String> = value["children"]
        .as_array()
        .map(|v| {
            v.iter()
                .filter_map(|c| c.as_str().map(str::to_owned))
                .collect()
        })
        .unwrap_or_default();
    let mut visible = HashMap::new();
    for key in std::iter::once(&source).chain(&children) {
        let Ok(other) = key.parse::<Uuid>() else {
            continue;
        };
        if visible.contains_key(key) {
            continue;
        }
        sqlx::query("SAVEPOINT code_runtime_parallel")
            .execute(tx.connection())
            .await?;
        match entry(&mut tx, other, false, false).await {
            Ok(row) => {
                sqlx::query("RELEASE SAVEPOINT code_runtime_parallel")
                    .execute(tx.connection())
                    .await?;
                visible.insert(key.clone(), json!({"id":key,"title":row["title"]}));
            }
            Err(Failure::Api(ApiError(status, _))) if status != StatusCode::SERVICE_UNAVAILABLE => {
                sqlx::query("ROLLBACK TO SAVEPOINT code_runtime_parallel")
                    .execute(tx.connection())
                    .await?;
            }
            Err(error) => return Err(error),
        }
    }
    r.finish(tx).await?;
    let children: Vec<Value> = children
        .iter()
        .filter_map(|k| visible.get(k).cloned())
        .collect();
    Ok(Json(
        json!({"source":visible.get(&source),"children":children}),
    ))
}

const MATERIAL: &str = "Die ursprüngliche Code-Materialfreigabe ist nicht mehr gültig.";

fn conversation(value: &str) -> bool {
    value.len() > 4
        && value.starts_with("ses_")
        && value[4..].bytes().all(|b| b.is_ascii_alphanumeric())
}

/// The conversation and the ones it grew from, as the project runtime tells them.
async fn walk(owner: Uuid, id: Uuid, head: &str, session: Option<&str>) -> Result<Vec<String>> {
    let (mut lineage, mut next) = (Vec::<String>::new(), session.map(str::to_owned));
    while let Some(current) = next.filter(|v| !v.is_empty()) {
        if lineage.contains(&current) {
            return Err(conflict("Die Gesprächszuordnung ist widersprüchlich."));
        }
        let path = format!("engine/session/{current}");
        lineage.push(current);
        let info = runtime(owner, id, Method::GET, &path, None, Some(head)).await?;
        next = info["parentID"].as_str().map(str::to_owned);
    }
    Ok(lineage)
}

/// A replay rechecks the sources in its native session and parent sessions.
async fn materials(
    tx: &mut RequestTransaction,
    origin: &str,
    id: Uuid,
    session: Option<&str>,
    lineage: Option<Vec<String>>,
) -> Result<Vec<String>> {
    let lineage = match lineage {
        Some(lineage) => lineage,
        None => {
            let (owner, head) = (tx.session.id, saved_head(tx, id).await?);
            walk(owner, id, &head, session).await?
        }
    };
    let device = crate::task_read::device(tx);
    for session in &lineage {
        let rows: Vec<(Uuid, SqlJson<Value>, SqlJson<Value>)> = sqlx::query_as("SELECT n.task_id,t.attachments,to_jsonb(t.data_owner) FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=$1 AND n.session_id=$2")
            .bind(id).bind(session).fetch_all(tx.connection()).await?;
        for (task, attachments, owner) in rows {
            let valid: bool = sqlx::query_scalar("SELECT lumen_lock_code_native_turn($1,false)")
                .bind(task)
                .fetch_one(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, MATERIAL))?;
            if !valid {
                return Err(fail(StatusCode::FORBIDDEN, MATERIAL));
            }
            let references: Vec<Value> = attachments
                .0
                .as_array()
                .into_iter()
                .flatten()
                .filter(|r| r["mode"] == "reference")
                .cloned()
                .collect();
            let sources: Vec<crate::task_sources::Source> =
                serde_json::from_value(json!(references)).map_err(|_| invalid())?;
            let user = owner.0["user_id"].as_str().and_then(|v| v.parse().ok());
            let project = owner.0["project_id"].as_str().and_then(|v| v.parse().ok());
            let destination = crate::file_upload::Owner(user.ok_or_else(invalid)?, project);
            crate::task_sources::validate(tx, &sources, &[], &destination, origin).await?;
            if let Some(device) = device {
                sqlx::query("SELECT lumen_lock_code_workflow_device($1,NULL)")
                    .bind(device)
                    .execute(tx.connection())
                    .await
                    .map_err(|e| crate::task_read::policy(e, crate::code_library::DEVICE_DENIED))?;
                crate::code_authoring::source_access(tx, device, &[], &references).await?;
            }
        }
    }
    Ok(lineage)
}

pub(crate) async fn stop_turns(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Conversation {
        session_id: String,
    }
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: Conversation = parse(value)?;
    if !conversation(&body.session_id) {
        return Err(invalid().into());
    }
    let r = Call {
        db: &db,
        headers: &headers,
        method: &method,
        uri: &uri,
        id,
    };
    let mut tx = r.check(false).await?;
    let (owner, head) = (tx.session.id, saved_head(&mut tx, id).await?);
    r.finish(tx).await?;
    let lineage = walk(owner, id, &head, Some(&body.session_id)).await?;
    let (mut tx, _) = r.authorized(true, false).await?;
    materials(&mut tx, db.origin(), id, None, Some(lineage)).await?;
    let tasks: Vec<Uuid> = sqlx::query_scalar("SELECT t.id FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=$1 AND n.session_id=$2 AND t.state IN ('queued','running','waiting_approval')")
        .bind(id).bind(&body.session_id).fetch_all(tx.connection()).await?;
    let origin = db.origin().to_owned();
    for task in &tasks {
        // As the task cancel route: current reader and originating workflow locks throughout.
        let row: SqlJson<Value> =
            sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 FOR UPDATE")
                .bind(task)
                .fetch_one(tx.connection())
                .await?;
        crate::task_api::result(&mut tx, *task, &origin, crate::task_read::Columns::Full).await?;
        let owner = &row.0["data_owner"];
        let owner = crate::file_upload::Owner(
            owner["user_id"]
                .as_str()
                .and_then(|v| v.parse().ok())
                .ok_or_else(invalid)?,
            owner["project_id"].as_str().and_then(|v| v.parse().ok()),
        );
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        crate::task_control::original(&db, &mut tx, *task, &row.0, &origin, true).await?;
        crate::task_control::reader(&mut tx, &origin, "cancel").await?;
        let changed = sqlx::query("UPDATE tasks SET state='cancelled',revision=revision+1,updated=now() WHERE id=$1 AND state NOT IN ('completed','cancelled','failed','interrupted')")
            .bind(task).execute(tx.connection()).await?.rows_affected() > 0;
        if changed {
            crate::notification_delivery::settle_approval(&mut tx, *task).await?;
            crate::acts::stopped(&mut tx, *task).await?;
            crate::drive_edit::event(
                &mut tx,
                &owner,
                "task.changed",
                json!({"id":task,"state":"cancelled"}),
            )
            .await?;
        }
        crate::task_api::result(&mut tx, *task, &origin, crate::task_read::Columns::Full).await?;
        crate::task_control::reader(&mut tx, &origin, "cancel").await?;
        crate::task_control::original(&db, &mut tx, *task, &row.0, &origin, true).await?;
    }
    r.finish(tx).await?;
    Ok(Json(json!({"cancelled":tasks.len()})))
}

const FUNCTIONS: [&str; 11] = [
    "tree",
    "file",
    "status",
    "diff",
    "patch",
    "engine",
    "jobs",
    "ports",
    "export",
    "execution",
    "evidence",
];
/// Path text sent on, as `quote(path, safe='/')`.
const PATH: &percent_encoding::AsciiSet = &percent_encoding::NON_ALPHANUMERIC
    .remove(b'/')
    .remove(b'-')
    .remove(b'.')
    .remove(b'_')
    .remove(b'~');

fn io(detail: &'static str) -> std::io::Error {
    std::io::Error::other(detail)
}

fn lumen_session(headers: &HeaderMap) -> bool {
    headers.get_all("cookie").iter().any(|v| {
        v.to_str()
            .unwrap_or_default()
            .split(';')
            .any(|pair| pair.trim().split('=').next() == Some("lumen_session"))
    })
}

/// Owned authority for the rechecks a stream performs after its handler returned.
#[derive(Clone)]
struct Guard {
    db: Database,
    headers: HeaderMap,
    method: Method,
    uri: Uri,
    id: Uuid,
    apps: bool,
    lineage: Option<Vec<String>>,
    publication: Option<(String, i64)>,
    /// The folder import is bound to the entry revision it was started for.
    revision: Option<i64>,
}
impl Guard {
    async fn entry(&self, lock: bool) -> Result<RequestTransaction> {
        let (tx, item) = self.call().authorized(lock, self.apps).await?;
        if self.revision.is_some_and(|r| item["revision"] != json!(r)) {
            return Err(conflict(
                "Code-Projekt inzwischen geändert. Bitte neu laden.",
            ));
        }
        Ok(tx)
    }
    fn call(&self) -> Call<'_> {
        Call {
            db: &self.db,
            headers: &self.headers,
            method: &self.method,
            uri: &self.uri,
            id: self.id,
        }
    }
    async fn check(&self) -> Result<()> {
        self.current().await.map(|_| ())
    }
    async fn current(&self) -> Result<bool> {
        let call = self.call();
        let mut tx = self.entry(self.method != Method::GET).await?;
        if let Some(lineage) = &self.lineage {
            materials(
                &mut tx,
                self.db.origin(),
                self.id,
                None,
                Some(lineage.clone()),
            )
            .await?;
        }
        let same = match &self.publication {
            Some((session, n)) => history::count(&mut tx, self.id, session).await? == *n,
            None => true,
        };
        call.finish(tx).await?;
        Ok(same)
    }
}

type Held = std::sync::Arc<tokio::sync::Mutex<(Option<RequestTransaction>, Option<Failure>)>>;

/// The request body, rechecked at most every second; a write ends holding the entry.
fn upload(
    body: axum::body::Body,
    guard: Guard,
    held: Held,
) -> impl futures_util::Stream<Item = std::io::Result<axum::body::Bytes>> + Send {
    use futures_util::StreamExt;
    let start = (body.into_data_stream(), std::time::Instant::now(), false);
    futures_util::stream::unfold(start, move |(mut body, mut checked, done)| {
        let (guard, held) = (guard.clone(), held.clone());
        async move {
            if done {
                return None;
            }
            loop {
                match body.next().await {
                    Some(Ok(chunk)) if chunk.is_empty() => continue,
                    Some(Ok(chunk)) => {
                        if checked.elapsed() >= std::time::Duration::from_secs(1) {
                            if let Err(error) = guard.check().await {
                                held.lock().await.1 = Some(error);
                                return Some((Err(io("revoked")), (body, checked, true)));
                            }
                            checked = std::time::Instant::now();
                        }
                        return Some((Ok(chunk), (body, checked, false)));
                    }
                    Some(Err(_)) => return Some((Err(io("upload")), (body, checked, true))),
                    None => {
                        // Retain authority only across the atomic replacement, not the whole transfer.
                        match guard.entry(true).await {
                            Ok(tx) => held.lock().await.0 = Some(tx),
                            Err(error) => {
                                held.lock().await.1 = Some(error);
                                return Some((Err(io("revoked")), (body, checked, true)));
                            }
                        }
                        return None;
                    }
                }
            }
        }
    })
}

/// The runtime's response; event streams are rechecked every second even while silent.
fn download(
    upstream: reqwest::Response,
    guard: Guard,
    events: bool,
) -> impl futures_util::Stream<Item = std::io::Result<axum::body::Bytes>> + Send {
    use futures_util::StreamExt;
    let second = std::time::Duration::from_secs(1);
    let start = (
        upstream.bytes_stream().boxed(),
        std::time::Instant::now(),
        false,
    );
    futures_util::stream::unfold(start, move |(mut stream, mut checked, done)| {
        let guard = guard.clone();
        async move {
            if done {
                return None;
            }
            loop {
                let next = if events {
                    let next = tokio::time::timeout(second, stream.next()).await;
                    match guard.current().await {
                        Ok(true) => {}
                        // The standard reconnect fetches the new committed page.
                        Ok(false) => return None,
                        Err(_) => return Some((Err(io("revoked")), (stream, checked, true))),
                    }
                    match next {
                        Err(_) => continue,
                        Ok(next) => next,
                    }
                } else {
                    stream.next().await
                };
                return match next {
                    Some(Ok(chunk)) => {
                        if !events && checked.elapsed() >= second {
                            if guard.check().await.is_err() {
                                return Some((Err(io("revoked")), (stream, checked, true)));
                            }
                            checked = std::time::Instant::now();
                        }
                        Some((Ok(chunk), (stream, checked, false)))
                    }
                    Some(Err(_)) => Some((Err(io("runtime")), (stream, checked, true))),
                    None => None,
                };
            }
        }
    })
}

/// Project files, Git state, jobs, exports and conversation events of the private runtime.
async fn forward(db: Database, id: Uuid, path: String, request: Request) -> Result<Response> {
    let (parts, body) = request.into_parts();
    let (headers, method, uri) = (parts.headers, parts.method, parts.uri);
    // FastAPI resolved the caller before the path rules.
    caller(&db, &headers, &method, &uri).await?.commit().await?;
    let pieces: Vec<&str> = path.split('/').collect();
    let root = pieces[0];
    let preview =
        root == "preview" && uri.path().starts_with("/bridge/") && !lumen_session(&headers);
    if !FUNCTIONS.contains(&root) && !preview {
        return Err(fail(
            StatusCode::NOT_FOUND,
            "Projektfunktion nicht gefunden.",
        ));
    }
    if root == "execution" && method != Method::GET {
        return Err(fail(
            StatusCode::METHOD_NOT_ALLOWED,
            "Ausführungsziel über die Projekteinstellung ändern.",
        ));
    }
    let query: HashMap<String, String> =
        form_urlencoded::parse(uri.query().unwrap_or_default().as_bytes())
            .into_owned()
            .collect();
    let mut session = None;
    if root == "engine" && pieces[1..] != ["session"] {
        if pieces.len() < 2 || !matches!(pieces[1], "session" | "question" | "permission") {
            return Err(fail(
                StatusCode::NOT_FOUND,
                "Diese OpenCode-Funktion gehört nicht zum Gespräch.",
            ));
        }
        let value = if pieces[1] == "session" && pieces.len() > 2 {
            pieces[2].to_owned()
        } else {
            query.get("session").cloned().unwrap_or_default()
        };
        if !conversation(&value) {
            return Err(fail(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Bitte ein konkretes OpenCode-Gespräch auswählen.",
            ));
        }
        session = Some(value);
    }
    // A model turn always comes from the durable producer and worker, never this proxy.
    if root == "engine" && method != Method::GET {
        let four = pieces.len() == 4;
        let permitted = path == "engine/session" && method == Method::POST
            || four
                && matches!(pieces[1], "permission" | "question")
                && matches!(pieces[3], "reply" | "reject")
            || four && pieces[1] == "session" && pieces[3] == "abort";
        if !permitted {
            return Err(fail(
                StatusCode::FORBIDDEN,
                "Diese Änderung gehört zum bestätigten Code-Auftrag.",
            ));
        }
    }
    let token = token()?;
    let mut forwarded = HeaderMap::new();
    let mut names = vec!["content-type", "content-length", "if-match", "x-executable"];
    if preview {
        names.extend([
            "accept",
            "range",
            "cookie",
            "origin",
            "x-lumen-preview-host",
            "x-lumen-app-authorization",
        ]);
    }
    for name in names {
        if let Some(value) = headers.get(name) {
            forwarded.insert(name, value.clone());
        }
    }
    if preview && let Some(value) = headers.get("x-lumen-app-cookie").filter(|v| !v.is_empty()) {
        forwarded.append("cookie", value.clone());
    }
    let write = method != Method::GET;
    let mut guard = Guard {
        db: db.clone(),
        headers,
        method: method.clone(),
        uri: uri.clone(),
        id,
        apps: preview,
        lineage: None,
        publication: None,
        revision: None,
    };
    let call = guard.call();
    let mut sessions = None;
    if path == "engine/session" && method == Method::GET {
        let (mut tx, _) = call.authorized(true, false).await?;
        let (owner, head) = (tx.session.id, saved_head(&mut tx, id).await?);
        call.finish(tx).await?;
        sessions =
            Some(runtime(owner, id, Method::GET, "engine/session", None, Some(&head)).await?);
    }
    let (mut tx, _) = call.authorized(write, preview).await?;
    let owner = tx.session.id;
    if path == "engine/session" && method == Method::POST && active(&mut tx, &[id]).await? {
        return Err(conflict(ACTIVE));
    }
    if let Some(sessions) = sessions {
        let mut visible = Vec::new();
        for info in sessions.as_array().into_iter().flatten() {
            let session = info["id"].as_str().ok_or_else(invalid)?;
            sqlx::query("SAVEPOINT code_runtime_session")
                .execute(tx.connection())
                .await?;
            match materials(&mut tx, db.origin(), id, Some(session), None).await {
                Ok(_) => {
                    sqlx::query("RELEASE SAVEPOINT code_runtime_session")
                        .execute(tx.connection())
                        .await?;
                    visible.push(info.clone());
                }
                Err(Failure::Api(ApiError(status, _)) | Failure::Runtime(status, _))
                    if matches!(status.as_u16(), 403 | 404 | 409) =>
                {
                    sqlx::query("ROLLBACK TO SAVEPOINT code_runtime_session")
                        .execute(tx.connection())
                        .await?;
                }
                Err(error) => return Err(error),
            }
        }
        let position = || {
            fail(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Ungültige Verlaufsposition.",
            )
        };
        let limit = match query.get("limit") {
            None => visible.len(),
            Some(v) => usize::try_from(v.trim().parse::<i64>().map_err(|_| position())?)
                .map_err(|_| position())?,
        };
        call.finish(tx).await?;
        visible.truncate(limit);
        return Ok(([("cache-control", "no-store")], Json(json!(visible))).into_response());
    }
    let lineage = match &session {
        Some(session) => Some(materials(&mut tx, db.origin(), id, Some(session), None).await?),
        None => None,
    };
    let head = saved_head(&mut tx, id).await?;
    let mut publication = None;
    if let Some(sid) = &session
        && !write
        && matches!(
            pieces.as_slice(),
            ["engine", "session", _, "message"]
                | ["engine", "session", _, "message", _]
                | ["engine", "session", _, "events"]
        )
    {
        let info = runtime(
            owner,
            id,
            Method::GET,
            &format!("engine/session/{sid}"),
            None,
            Some(&head),
        )
        .await?;
        if info["version"] == crate::coderun::projects::CONVERSATION_FORMAT {
            if pieces[3] == "events" {
                publication = Some((sid.clone(), history::count(&mut tx, id, sid).await?));
            } else {
                let history = history::History::load(&mut tx, id, sid, None).await?;
                let wakes = history.wake_messages(&mut tx).await?;
                let one = pieces.get(4).map(|s| s.to_string());
                let limit = query
                    .get("limit")
                    .map(|s| s.parse::<usize>())
                    .transpose()
                    .map_err(|_| invalid())?
                    .unwrap_or(50);
                let before = query.get("before").cloned();
                call.finish(tx).await?;
                let page = tokio::task::spawn_blocking(move || {
                    history.page(one.as_deref(), before.as_deref(), limit, wakes)
                })
                .await
                .map_err(|_| history::INVALID)??;
                guard.lineage = lineage;
                guard.check().await?;
                return Ok(([("cache-control", "no-store")], Json(page)).into_response());
            }
        }
    }
    call.finish(tx).await?;
    guard.publication = publication;
    guard.lineage = lineage;
    forwarded.insert("x-lumen-code-head", head.parse().map_err(|_| invalid())?);
    forwarded.insert(
        "authorization",
        format!("Bearer {token}").parse().map_err(|_| invalid())?,
    );
    let encoded = percent_encoding::utf8_percent_encode(&path, PATH).to_string();
    let url =
        endpoint(owner, id, &encoded) + &uri.query().map(|q| format!("?{q}")).unwrap_or_default();
    let held: Held = Default::default();
    let mut request = client().request(method.clone(), url).headers(forwarded);
    if !matches!(method, Method::GET | Method::HEAD) {
        request = request.body(reqwest::Body::wrap_stream(upload(
            body,
            guard.clone(),
            held.clone(),
        )));
    }
    let sent = request.watched().send().await;
    let (authority, failure) = std::mem::take(&mut *held.lock().await);
    if let Some(failure) = failure {
        return Err(failure);
    }
    let upstream = sent.map_err(|_| fail(StatusCode::SERVICE_UNAVAILABLE, UNREACHABLE))?;
    // Release the acquired writer before the response streams.
    if let Some(tx) = authority {
        guard.call().finish(tx).await?;
    }
    guard.check().await?;
    let mut allowed = vec![
        "content-type",
        "content-length",
        "etag",
        "link",
        "content-disposition",
        "x-accel-buffering",
    ];
    if preview {
        allowed.extend([
            "location",
            "content-security-policy",
            "content-range",
            "accept-ranges",
        ]);
    }
    let mut output = HeaderMap::new();
    for name in allowed {
        if let Some(value) = upstream.headers().get(name) {
            output.insert(name, value.clone());
        }
    }
    if preview {
        for value in upstream.headers().get_all("set-cookie") {
            output.append("set-cookie", value.clone());
        }
    }
    output.insert(
        "cache-control",
        "no-store".parse().expect("constant header"),
    );
    output.insert(
        "x-content-type-options",
        "nosniff".parse().expect("constant header"),
    );
    if root == "file" && method == Method::GET {
        output.insert(
            "content-disposition",
            "attachment".parse().expect("constant header"),
        );
    }
    let status = upstream.status();
    let events = path.ends_with("/events");
    let mut response = Response::new(axum::body::Body::from_stream(download(
        upstream, guard, events,
    )));
    *response.status_mut() = status;
    *response.headers_mut() = output;
    Ok(response)
}

pub(crate) async fn project(
    State(db): State<Database>,
    Path((id, path)): Path<(String, String)>,
    request: Request,
) -> Result<Response> {
    forward(db, identity(&id)?, path, request).await
}

/// A complete folder from a paired device becomes the project's first saved state.
pub(crate) async fn import_folder(
    State(db): State<Database>,
    Path(id): Path<String>,
    Query(params): Query<HashMap<String, String>>,
    request: Request,
) -> Result<Json<Value>> {
    let id = identity(&id)?;
    let (parts, body) = request.into_parts();
    caller(&db, &parts.headers, &parts.method, &parts.uri)
        .await?
        .commit()
        .await?;
    let revision = params
        .get("revision")
        .ok_or_else(invalid)?
        .trim()
        .parse::<i64>()
        .map_err(|_| invalid())?;
    let guard = Guard {
        db: db.clone(),
        headers: parts.headers,
        method: parts.method,
        uri: parts.uri,
        id,
        apps: false,
        lineage: None,
        publication: None,
        revision: Some(revision),
    };
    let mut tx = guard.entry(true).await?;
    let owner = tx.session.id;
    let exists: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_native_projects WHERE entry_id=$1)")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if exists {
        return Err(conflict(
            "Dieser Projektordner wurde bereits angelegt. Vorhandene Dateien werden nicht ersetzt.",
        ));
    }
    guard.call().finish(tx).await?;
    let token = token()?;
    let held: Held = Default::default();
    let sent = client()
        .post(endpoint(owner, id, "import"))
        .bearer_auth(token)
        .body(reqwest::Body::wrap_stream(upload(
            body,
            guard.clone(),
            held.clone(),
        )))
        .watched()
        .send()
        .await;
    let (authority, failure) = std::mem::take(&mut *held.lock().await);
    if let Some(failure) = failure {
        return Err(failure);
    }
    let unreachable = || fail(StatusCode::SERVICE_UNAVAILABLE, UNREACHABLE);
    let response = sent.map_err(|_| unreachable())?;
    let status = response.status();
    let value: Value = serde_json::from_slice(&response.bytes().await.map_err(|_| unreachable())?)
        .map_err(|_| unreachable())?;
    // Complete or release the writer acquired at the end of the transfer.
    if !status.is_success() {
        if let Some(tx) = authority {
            guard.call().finish(tx).await?;
        }
        let detail = value
            .get("detail")
            .cloned()
            .unwrap_or_else(|| json!("Ordnerimport fehlgeschlagen."));
        return Err(Failure::Runtime(status, detail));
    }
    let Some(mut tx) = authority else {
        return Err(unreachable());
    };
    sqlx::query(
        "INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES($1,lumen_uid(),$2)",
    )
    .bind(id)
    .bind(value["head"].as_str())
    .execute(tx.connection())
    .await?;
    guard.call().finish(tx).await?;
    Ok(Json(value))
}

async fn head_not_allowed() -> impl IntoResponse {
    (
        StatusCode::METHOD_NOT_ALLOWED,
        [("allow", "GET")],
        Json(json!({"detail":"Method Not Allowed"})),
    )
}

/// `router` for the routes in the program above the library; tests read the declaration of `router` as it is.
pub fn routes() -> Router<Database> {
    router()
}

/// The same handlers serve Lumen sessions (/api) and paired desktop devices (/bridge).
pub(crate) fn router() -> Router<Database> {
    let mut router = Router::new();
    for prefix in ["/api", "/bridge"] {
        let path = |tail: &str| format!("{prefix}/code-library/{{id}}/runtime/{tail}");
        router = router
            .route(&path("info"), get(info).head(head_not_allowed))
            .route(&path("create"), post(create))
            .route(&path("cancel-git"), post(cancel_git))
            .route(&path("open"), post(open))
            .route(&path("mode"), post(change_mode))
            .route(&path("git"), post(git))
            .route(
                &path("execution"),
                get(execution_targets)
                    .post(execution)
                    .head(head_not_allowed),
            )
            .route(&path("execution/check"), post(check_execution))
            .route(
                &path("turns"),
                get(turns).post(start_turn).head(head_not_allowed),
            )
            .route(&path("turns/stop"), post(stop_turns))
            .route(&path("apply"), post(apply))
            .route(&path("merge-fork"), post(merge_fork))
            .route(&path("fork"), post(fork))
            .route(&path("models"), get(models).head(head_not_allowed))
            .route(&path("launch"), post(launch))
            .route(&path("parallel"), get(parallel).head(head_not_allowed))
            .route(
                &path("{*path}"),
                get(project)
                    .post(project)
                    .put(project)
                    .patch(project)
                    .delete(project)
                    .head(head_not_allowed)
                    .layer(axum::extract::DefaultBodyLimit::disable()),
            );
    }
    // The paired `/bridge/code-library/{id}/preview/` window is served by `code_preview::boundary`.
    router
        .route(
            "/api/code-library/{id}/runtime/app-snapshot",
            post(app_snapshot),
        )
        .route("/api/code-library/{id}/runtime/publish", post(publish))
        .route(
            "/bridge/code-library/{id}/runtime/import",
            post(import_folder).layer(axum::extract::DefaultBodyLimit::disable()),
        )
}

/// r24: one runtime call of a Code turn's own tools, bound to the project's saved head.
fn plain(failure: Failure) -> ApiError {
    match failure {
        Failure::Api(error) => error,
        Failure::Runtime(status, detail) => crate::api::carried(
            status,
            detail.as_str().unwrap_or(""),
            "Der Projektvorgang wurde nicht abgeschlossen.",
        ),
    }
}

/// User submissions and the clock compete under the same account lock.
pub(crate) async fn capacity(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> std::result::Result<(), ApiError> {
    let owner = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("code-turn-user:{owner}"))
        .execute(tx.connection())
        .await?;
    let parallel: i64 = sqlx::query_scalar("SELECT count(DISTINCT n.entry_id) FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.owner_id=$1 AND n.entry_id<>$2 AND t.state IN ('queued','running','waiting_approval')")
                .bind(owner).bind(id).fetch_one(tx.connection()).await?;
    if parallel >= 4 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Es laufen bereits vier unabhängige Code-Projekte.",
        ));
    }
    Ok(())
}

/// taskexec: the running Code turn still owns its unarchived project.
pub(crate) async fn turn_origin(
    tx: &mut RequestTransaction,
    task: Uuid,
    project: Uuid,
) -> std::result::Result<(), ApiError> {
    let valid: bool = sqlx::query_scalar("SELECT lumen_lock_code_native_turn($1,true)")
        .bind(task)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let bound:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_native_turns n JOIN code_native_projects p ON p.entry_id=n.entry_id
        WHERE n.task_id=$1 AND n.entry_id=$2 AND (n.wake_origin IS NULL OR n.wake_origin->>'head'=p.head))")
        .bind(task).bind(project).fetch_one(tx.connection()).await?;
    if !valid || !bound {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Kein aktiver Code-Auftrag.",
        ));
    }
    entry(tx, project, false, false)
        .await
        .map(drop)
        .map_err(plain)
}

/// taskexec: the materials of a turn's session and its parent sessions are still released.
pub(crate) async fn turn_materials(
    tx: &mut RequestTransaction,
    origin: &str,
    project: Uuid,
    session: Option<&str>,
    lineage: Option<Vec<String>>,
) -> std::result::Result<Vec<String>, ApiError> {
    materials(tx, origin, project, session, lineage)
        .await
        .map_err(plain)
}

/// taskexec: one runtime call of the turn's project without a pinned head.
pub(crate) async fn turn_call(
    owner: Uuid,
    project: Uuid,
    method: Method,
    path: &str,
    value: Option<Value>,
    head: Option<&str>,
    snapshot: Option<Vec<u8>>,
) -> std::result::Result<Value, ApiError> {
    exchange(owner, project, method, path, value, head, snapshot)
        .await
        .map_err(plain)
}

pub(crate) async fn tool(
    owner: Uuid,
    entry: Uuid,
    head: &str,
    method: Method,
    path: &str,
    value: Option<Value>,
) -> std::result::Result<Value, ApiError> {
    match runtime(owner, entry, method, path, value, Some(head)).await {
        Ok(value) => Ok(value),
        Err(Failure::Api(error)) => Err(error),
        Err(Failure::Runtime(status, detail)) => Err(crate::api::carried(
            status,
            detail.as_str().unwrap_or(""),
            "Der Projektvorgang wurde nicht abgeschlossen.",
        )),
    }
}
