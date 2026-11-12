//! Authenticated project runtime operations; the runtime never receives a user session.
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
use std::{collections::HashMap, sync::OnceLock};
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
    crate::api::reject_retired_scope(uri)?;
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

async fn saved_head(tx: &mut RequestTransaction, id: Uuid) -> Result<String> {
    sqlx::query_scalar("SELECT head FROM code_native_projects WHERE entry_id=$1")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(conflict(FOLDER))
}

async fn active(tx: &mut RequestTransaction, ids: &[Uuid]) -> Result<bool> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=ANY($1) AND t.state IN ('queued','running','waiting_approval'))")
        .bind(ids).fetch_one(tx.connection()).await?)
}

pub(crate) fn base() -> String {
    std::env::var("LUMEN_CODE_RUNTIME_URL").unwrap_or_else(|_| "http://127.0.0.1:8033".into())
}

/// A separate internal runtime capability, never the server's master key.
pub(crate) fn token() -> Result<String> {
    let value = std::env::var("LUMEN_CODE_RUNTIME_TOKEN")
        .ok()
        .filter(|v| !v.is_empty());
    let value = value.unwrap_or_else(|| {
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
    });
    if value.chars().count() < 32 {
        return Err(fail(StatusCode::SERVICE_UNAVAILABLE, UNCONFIGURED));
    }
    Ok(value)
}

pub(crate) fn client() -> &'static reqwest::Client {
    static CLIENT: OnceLock<reqwest::Client> = OnceLock::new();
    CLIENT.get_or_init(|| {
        reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .build()
            .expect("runtime client")
    })
}

pub(crate) fn endpoint(owner: Uuid, id: Uuid, path: &str) -> String {
    format!("{}/projects/{owner}/{id}/{path}", base())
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
    let unreachable = || fail(StatusCode::SERVICE_UNAVAILABLE, UNREACHABLE);
    let mut request = client()
        .request(method, endpoint(owner, id, path))
        .bearer_auth(token()?);
    if let Some(head) = head {
        request = request.header("x-lumen-code-head", head);
    }
    if let Some(value) = value {
        request = request
            .header("content-type", "application/json")
            .body(serde_json::to_vec(&value).map_err(|_| invalid())?);
    }
    let response = request.send().await.map_err(|_| unreachable())?;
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
    let (_, value, _slot) = crate::notes::body(request, 256 * 1024).await?;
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
    json!({"permission": serde_json::from_str::<Value>(PERMISSION).expect("constant permission")})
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
    }
    let id = identity(&id)?;
    let (headers, method, uri, value) = input(&db, request).await?;
    let body: Create = parse(value)?;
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
    let existing: Option<String> =
        sqlx::query_scalar("SELECT head FROM code_native_projects WHERE entry_id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let result = match existing {
        Some(head) => json!({"head":head}),
        None => {
            let result = runtime(
                tx.session.id,
                id,
                Method::POST,
                "create",
                Some(json!({"remote":body.remote})),
                None,
            )
            .await?;
            sqlx::query("INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES($1,lumen_uid(),$2)")
                .bind(id)
                .bind(result["head"].as_str())
                .execute(tx.connection())
                .await?;
            result
        }
    };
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
    let body = json!({"configuration":configuration(),"mode":mode});
    let result = runtime(
        tx.session.id,
        id,
        Method::POST,
        "open",
        Some(body),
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
    let result = runtime(owner, r.id, Method::GET, "execution", None, None).await?;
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
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('session_id',n.session_id,'mode',n.mode,'id',t.id,'state',t.state,'created',t.created,'prompt',t.prompt,'model',t.model) FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=$1 ORDER BY n.created DESC LIMIT 51 OFFSET $2")
        .bind(id).bind(offset).fetch_all(tx.connection()).await?;
    r.finish(tx).await?;
    let next = (rows.len() > 50).then_some(offset + 50);
    let items: Vec<Value> = rows.into_iter().take(50).map(|r| r.0).collect();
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

async fn head_not_allowed() -> impl IntoResponse {
    (
        StatusCode::METHOD_NOT_ALLOWED,
        [("allow", "GET")],
        Json(json!({"detail":"Method Not Allowed"})),
    )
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
            .route(&path("turns"), get(turns).head(head_not_allowed))
            .route(&path("apply"), post(apply))
            .route(&path("merge-fork"), post(merge_fork))
            .route(&path("parallel"), get(parallel).head(head_not_allowed));
    }
    router
}
