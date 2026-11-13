//! Owner-scoped isolated browser sessions and paired-desktop browser hosts (R20e).
//! The private Code runtime runs the sessions; this owner authorizes every call before and after it.
use std::{collections::BTreeMap, sync::LazyLock, time::Duration};

use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use sqlx::Row;
use uuid::Uuid;

use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};

const SETUP: &str = "/?app=settings&section=code-build";
const UNREACHABLE: &str =
    "Der Browserdienst ist nicht erreichbar. Laufende Aktionen nicht ungeprüft wiederholen.";
const BRIDGE_DOWN: &str = "Die Browserverbindung ist unterbrochen.";
const CAPABILITY: &str = "Diese Gerätefähigkeit ist nicht freigegeben.";
const APP_DENIED: &str = "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.";
const READER: &str = "Die Coding-Lesefreigabe oder Sitzung ist nicht mehr gültig.";

/// API rejections plus the runtime's own detail, which is not a static text.
pub(crate) enum Failure {
    Api(ApiError),
    Runtime(StatusCode, Value),
}
impl From<ApiError> for Failure {
    fn from(value: ApiError) -> Self {
        Self::Api(value)
    }
}
impl From<crate::access::Error> for Failure {
    fn from(value: crate::access::Error) -> Self {
        Self::Api(value.into())
    }
}
impl From<sqlx::Error> for Failure {
    fn from(value: sqlx::Error) -> Self {
        Self::Api(value.into())
    }
}
impl IntoResponse for Failure {
    fn into_response(self) -> Response {
        match self {
            Self::Api(error) => error.into_response(),
            Self::Runtime(status, detail) => (
                status,
                [("cache-control", "no-store")],
                Json(json!({ "detail": detail })),
            )
                .into_response(),
        }
    }
}
type Answer = Result<Json<Value>, Failure>;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Conversation,
    Code,
}
impl Kind {
    fn parse(value: &str) -> Result<Self, ApiError> {
        match value {
            "conversation" => Ok(Self::Conversation),
            "code" => Ok(Self::Code),
            _ => Err(invalid()),
        }
    }
    fn name(self) -> &'static str {
        match self {
            Self::Conversation => "conversation",
            Self::Code => "code",
        }
    }
    fn area(self) -> &'static str {
        match self {
            Self::Conversation => "tasks",
            Self::Code => "code",
        }
    }
}

fn id(value: &str) -> Result<Uuid, ApiError> {
    Uuid::parse_str(value).map_err(|_| invalid())
}

/// Stable per owner and context; the runtime never receives the conversation or entry ID.
fn context(actor: Uuid, kind: Kind, identity: Uuid) -> Uuid {
    Uuid::new_v5(
        &actor,
        format!("browser:{}:{}", kind.name(), identity).as_bytes(),
    )
}

// --- private Code runtime -------------------------------------------------

static CLIENT: LazyLock<reqwest::Client> = LazyLock::new(|| {
    reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .connect_timeout(Duration::from_secs(3))
        .build()
        .expect("static loopback client")
});

/// `Err(None)` is a transport failure; each caller states its own interruption text.
async fn call(
    method: Method,
    path: &str,
    body: Option<&Value>,
    seconds: u64,
) -> Result<(StatusCode, Value), Option<ApiError>> {
    let token = crate::code_preview::runtime_token();
    if token.len() < 32 {
        return Err(Some(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet.",
        )));
    }
    let mut request = CLIENT
        .request(method, crate::code_preview::runtime_url(path))
        .bearer_auth(token)
        .timeout(Duration::from_secs(seconds));
    if let Some(body) = body {
        request = request
            .header("content-type", "application/json")
            .body(serde_json::to_vec(body).map_err(|_| None)?);
    }
    let response = request.send().await.map_err(|_| None)?;
    let status = response.status();
    let bytes = response.bytes().await.map_err(|_| None)?;
    let value = if bytes.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(&bytes).map_err(|_| None)?
    };
    Ok((status, value))
}

/// Current paired desktops that offer a browser, keyed by device; the grant changes with
/// the device token or permission revision, so the runtime drops revoked hosts.
type Grants = BTreeMap<String, (String, String)>;

async fn grants(tx: &mut RequestTransaction, owner: Uuid) -> Result<Grants, ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let rows = sqlx::query("SELECT d.id,d.name,d.permissions_revision,d.token_hash FROM devices d JOIN users u ON u.id=d.user_id WHERE d.user_id=$1 AND d.kind='desktop' AND NOT d.revoked AND u.active AND ARRAY['desktop','browser']::text[] <@ d.capabilities")
        .bind(owner).fetch_all(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let mut result = Grants::new();
    for row in rows {
        let revision: i32 = row.try_get("permissions_revision")?;
        let hash: Option<String> = row.try_get("token_hash")?;
        // Same digest input as json.dumps([revision, token_hash]).
        let source = format!(
            "[{revision}, {}]",
            serde_json::to_string(&hash).map_err(|_| invalid())?
        );
        let grant: String = Sha256::digest(source.as_bytes())
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        result.insert(
            row.try_get::<Uuid, _>("id")?.to_string(),
            (row.try_get("name")?, grant),
        );
    }
    Ok(result)
}

async fn current_grants(db: &Database, owner: Uuid) -> Result<Grants, ApiError> {
    let mut tx = db.mcp_actor(owner).await?;
    let values = grants(&mut tx, owner).await?;
    tx.commit().await?;
    Ok(values)
}

async fn sync(owner: Uuid, values: &Grants) -> Result<(), Option<ApiError>> {
    let grants: Map<String, Value> = values
        .iter()
        .map(|(k, v)| (k.clone(), json!(v.1)))
        .collect();
    let (status, _) = call(
        Method::POST,
        &format!("/browser-desktops/{owner}"),
        Some(&json!({ "grants": grants })),
        70,
    )
    .await?;
    if status.is_success() {
        Ok(())
    } else {
        Err(None)
    }
}

fn down(detail: &'static str) -> impl Fn(Option<ApiError>) -> Failure {
    move |error| Failure::Api(error.unwrap_or(ApiError(StatusCode::SERVICE_UNAVAILABLE, detail)))
}

async fn runtime(
    db: &Database,
    owner: Uuid,
    context: Uuid,
    method: Method,
    suffix: &str,
    body: Option<Value>,
) -> Answer {
    let values = current_grants(db, owner).await?;
    sync(owner, &values).await.map_err(down(UNREACHABLE))?;
    let (status, value) = call(
        method,
        &format!("/browsers/{owner}/{context}{suffix}"),
        body.as_ref(),
        70,
    )
    .await
    .map_err(down(UNREACHABLE))?;
    let current = current_grants(db, owner).await?;
    if current != values {
        sync(owner, &current).await.map_err(down(UNREACHABLE))?;
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Desktop-Freigabe wurde geändert. Browserzustand vor weiteren Aktionen prüfen.",
        )
        .into());
    }
    if !status.is_success() {
        let detail = value
            .get("detail")
            .cloned()
            .unwrap_or_else(|| json!("Browseraktion nicht abgeschlossen."));
        return Err(Failure::Runtime(status, detail));
    }
    Ok(Json(value))
}

// --- authorization ----------------------------------------------------------

/// Device grant recheck on the request's own transaction, as `devices.require`.
async fn require(
    tx: &mut RequestTransaction,
    device: Uuid,
    areas: &[&str],
    detail: &'static str,
) -> Result<(), ApiError> {
    let actor = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let allowed: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=$1 AND d.user_id=$2 AND NOT d.revoked AND u.active AND $3::text[] <@ d.capabilities AND (d.kind!='mobile' OR EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>now())))")
        .bind(device).bind(actor).bind(areas).fetch_one(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if allowed {
        Ok(())
    } else {
        Err(ApiError(StatusCode::FORBIDDEN, detail))
    }
}

/// Session and device gate of every `/api/browsers` route. Only the Code app may open
/// Code browsers; Mobile needs Services plus the context's area.
async fn begin(
    db: &Database,
    request: &Head,
    kind: Kind,
    full: bool,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db
        .begin(&request.headers, &request.method, Scope::Profile)
        .await?;
    let (device, areas): (Uuid, &[&str]) = match &tx.session.device {
        Device::Browser => return Ok(tx),
        Device::Mobile(id) => (*id, &["services", kind.area()]),
        Device::Desktop { id, app } if app == "code" && kind == Kind::Code => (
            *id,
            if full {
                &["services", "code"]
            } else {
                &["services"]
            },
        ),
        _ => return Err(ApiError(StatusCode::FORBIDDEN, APP_DENIED)),
    };
    require(&mut tx, device, areas, CAPABILITY).await?;
    Ok(tx)
}

/// The caller's own active Code project or native app.
async fn code_entry(
    tx: &mut RequestTransaction,
    identity: Uuid,
    origin: &str,
) -> Result<(), ApiError> {
    if let Some(device) = crate::task_read::device(tx) {
        require(tx, device, &["code", "artifacts"], READER).await?;
    }
    if let Device::Desktop { id, .. } = tx.session.device {
        let csrf = tx.session.csrf.clone();
        sqlx::query("SELECT lumen_lock_desktop_session($1,$2,$3,'code')")
            .bind(id)
            .bind(csrf)
            .bind(origin)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, READER))?;
    }
    let row = sqlx::query("SELECT e.kind,e.archived,e.owner_id,e.project_id,EXISTS(SELECT 1 FROM code_native_apps a WHERE a.entry_id=e.id) AS native FROM code_library e WHERE e.id=$1")
        .bind(identity).fetch_optional(tx.connection()).await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Sammlungseintrag nicht gefunden."))?;
    let kind: String = row.try_get("kind")?;
    if !["code", "app"].contains(&kind.as_str())
        || row.try_get::<bool, _>("archived")?
        || row.try_get::<Uuid, _>("owner_id")? != tx.session.id
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das Code-Projekt ist nicht zur Bearbeitung verfügbar.",
        ));
    }
    if let Some(project) = row.try_get::<Option<Uuid>, _>("project_id")? {
        let available: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collections WHERE id=$1 AND lumen_collection_role(id) IS NOT NULL)")
            .bind(project).fetch_one(tx.connection()).await?;
        if !available {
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
    if kind == "app" && !row.try_get::<bool, _>("native")? {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese App verwendet keine native Projektlaufzeit.",
        ));
    }
    Ok(())
}

/// The caller's own personal, visible assistant conversation root.
async fn conversation(
    tx: &mut RequestTransaction,
    identity: Uuid,
    origin: &str,
) -> Result<(), ApiError> {
    let actor = tx.session.id;
    let row = sqlx::query("SELECT actor_id,data_owner=ROW($2,NULL)::lumen_data_owner AS personal,conversation_id,kind,dismissed FROM tasks WHERE id=$1")
        .bind(identity).bind(actor).fetch_optional(tx.connection()).await?;
    let valid = match row {
        Some(row) => {
            row.try_get::<Option<Uuid>, _>("actor_id")? == Some(actor)
                && row.try_get::<Option<bool>, _>("personal")? == Some(true)
                && row.try_get::<Option<Uuid>, _>("conversation_id")? == Some(identity)
                && row.try_get::<String, _>("kind")? == "assistant"
                && !row.try_get::<bool, _>("dismissed")?
        }
        None => false,
    };
    if !valid {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Dieses persönliche Gespräch ist nicht verfügbar.",
        ));
    }
    crate::task_read::result_area(tx, identity, origin, "tasks").await?;
    Ok(())
}

async fn check(
    db: &Database,
    tx: &mut RequestTransaction,
    kind: Kind,
    identity: Uuid,
) -> Result<(), ApiError> {
    match kind {
        Kind::Code => code_entry(tx, identity, db.origin()).await,
        Kind::Conversation => conversation(tx, identity, db.origin()).await,
    }
}

/// Owner and runtime context after the full current-context check; no transaction stays open.
async fn authorize(
    db: &Database,
    request: &Head,
    kind: Kind,
    identity: Uuid,
) -> Result<(Uuid, Uuid), ApiError> {
    let mut tx = begin(db, request, kind, true).await?;
    check(db, &mut tx, kind, identity).await?;
    let actor = tx.session.id;
    tx.commit().await?;
    Ok((actor, context(actor, kind, identity)))
}

/// Request head; a borrowed `Request` body is not `Sync` across awaits.
struct Head {
    method: Method,
    headers: HeaderMap,
}
fn head(request: &Request) -> Head {
    Head {
        method: request.method().clone(),
        headers: request.headers().clone(),
    }
}

async fn object<T: for<'a> Deserialize<'a>>(request: Request, limit: usize) -> Result<T, ApiError> {
    let (_, value, slot) = crate::notes::body(request, limit).await?;
    drop(slot);
    serde_json::from_value(value).map_err(|_| invalid())
}

// --- /api/browsers ----------------------------------------------------------

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Start {
    id: Uuid,
    target: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Control {
    revision: i64,
    paused: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Call {
    id: Uuid,
    name: String,
    #[serde(default)]
    arguments: Map<String, Value>,
}

fn target(value: &str) -> bool {
    let mut chars = value.chars();
    value.len() <= 40
        && chars.next().is_some_and(|c| c.is_ascii_lowercase())
        && chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
}

pub(crate) async fn listing(
    State(db): State<Database>,
    Path((kind, context_id)): Path<(String, String)>,
    request: Request,
) -> Answer {
    let (kind, identity) = (Kind::parse(&kind)?, id(&context_id)?);
    let h = head(&request);
    let (actor, context) = authorize(&db, &h, kind, identity).await?;
    let Json(mut result) = runtime(&db, actor, context, Method::GET, "", None).await?;
    authorize(&db, &h, kind, identity).await?;
    result["setup_url"] = json!(SETUP);
    Ok(Json(result))
}

pub(crate) async fn start(
    State(db): State<Database>,
    Path((kind, context_id)): Path<(String, String)>,
    request: Request,
) -> Answer {
    let (kind, identity) = (Kind::parse(&kind)?, id(&context_id)?);
    let h = head(&request);
    let (actor, context) = authorize(&db, &h, kind, identity).await?;
    let body: Start = object(request, 4096).await?;
    if !target(&body.target) {
        return Err(invalid().into());
    }
    let session = format!("/{}", body.id);
    let result = runtime(
        &db,
        actor,
        context,
        Method::POST,
        &session,
        Some(json!({"target": body.target})),
    )
    .await?;
    if let Err(error) = authorize(&db, &h, kind, identity).await {
        // A context revoked during startup must not keep the fresh browser.
        let _ = runtime(&db, actor, context, Method::DELETE, &session, None).await;
        return Err(error.into());
    }
    Ok(result)
}

pub(crate) async fn control(
    State(db): State<Database>,
    Path((kind, context_id, session)): Path<(String, String, String)>,
    request: Request,
) -> Answer {
    let (kind, identity, session) = (Kind::parse(&kind)?, id(&context_id)?, id(&session)?);
    let h = head(&request);
    let (actor, context) = authorize(&db, &h, kind, identity).await?;
    let body: Control = object(request, 1024).await?;
    if body.revision < 1 {
        return Err(invalid().into());
    }
    let result = runtime(
        &db,
        actor,
        context,
        Method::PATCH,
        &format!("/{session}"),
        Some(json!({"revision": body.revision, "paused": body.paused})),
    )
    .await?;
    authorize(&db, &h, kind, identity).await?;
    Ok(result)
}

pub(crate) async fn close(
    State(db): State<Database>,
    Path((kind, context_id, session)): Path<(String, String, String)>,
    request: Request,
) -> Answer {
    let (kind, identity, session) = (Kind::parse(&kind)?, id(&context_id)?, id(&session)?);
    let h = head(&request);
    // Closing carries no content and remains possible after the context was archived.
    let tx = begin(&db, &h, kind, false).await?;
    let actor = tx.session.id;
    tx.commit().await?;
    runtime(
        &db,
        actor,
        context(actor, kind, identity),
        Method::DELETE,
        &format!("/{session}"),
        None,
    )
    .await
}

pub(crate) async fn manual_call(
    State(db): State<Database>,
    Path((kind, context_id, session)): Path<(String, String, String)>,
    request: Request,
) -> Answer {
    let (kind, identity, session) = (Kind::parse(&kind)?, id(&context_id)?, id(&session)?);
    let h = head(&request);
    let (actor, context) = authorize(&db, &h, kind, identity).await?;
    let body: Call = object(request, 1024 * 1024).await?;
    if !(1..=100).contains(&body.name.chars().count()) {
        return Err(invalid().into());
    }
    let call = json!({"method":"tools/call","params":{"name":body.name,"arguments":body.arguments},"human":true,"call_id":body.id.to_string()});
    let result = runtime(
        &db,
        actor,
        context,
        Method::POST,
        &format!("/{session}/call"),
        Some(call),
    )
    .await?;
    authorize(&db, &h, kind, identity).await?;
    Ok(result)
}

pub(crate) async fn view(
    State(db): State<Database>,
    Path((kind, context_id, session)): Path<(String, String, String)>,
    request: Request,
) -> Answer {
    let (kind, identity, session) = (Kind::parse(&kind)?, id(&context_id)?, id(&session)?);
    let h = head(&request);
    let (actor, context) = authorize(&db, &h, kind, identity).await?;
    let path = format!("/{session}/call");
    let read = |name: &str, arguments: Value| {
        Some(
            json!({"method":"tools/call","params":{"name":name,"arguments":arguments},"human":true}),
        )
    };
    let Json(tabs) = runtime(
        &db,
        actor,
        context,
        Method::POST,
        &path,
        read("browser_tabs", json!({"action":"list"})),
    )
    .await?;
    let Json(picture) = runtime(
        &db,
        actor,
        context,
        Method::POST,
        &path,
        read(
            "browser_take_screenshot",
            json!({"type":"jpeg","scale":"css"}),
        ),
    )
    .await?;
    authorize(&db, &h, kind, identity).await?;
    let image = picture["content"]
        .as_array()
        .and_then(|parts| parts.iter().find(|p| p["type"] == "image"))
        .cloned()
        .unwrap_or(Value::Null);
    Ok(Json(json!({"tabs": tabs, "image": image})))
}

// --- model tools ----------------------------------------------------------------

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ModelCall {
    #[serde(default)]
    session_id: Option<Uuid>,
    #[serde(default)]
    target: Option<String>,
    #[serde(default)]
    name: Option<String>,
    #[serde(default)]
    arguments: Option<Map<String, Value>>,
}

/// The browser context a running task may use: its Code project or its own conversation.
async fn task_context(
    db: &Database,
    call: &mut crate::access::ToolCall,
) -> Result<(Uuid, Kind, Uuid), ApiError> {
    let task = call.task_id().ok_or_else(invalid)?;
    let (generation, routine, conversation): (i32, Option<Uuid>, Uuid) = sqlx::query_as(
        "SELECT generation,routine_id,conversation_id FROM tasks WHERE id=$1 AND actor_id=lumen_uid()",
    )
    .bind(task)
    .fetch_one(call.request.connection())
    .await?;
    if routine.is_some() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Hintergrundroutinen besitzen keine interaktive Browsersitzung.",
        ));
    }
    let scope = crate::mcp_tasks::authority(db, &mut call.request, task, generation, false).await?;
    let actor = call.request.session.id;
    Ok(match scope.code {
        // A running Code task carries a durable task grant; conversations are rechecked below.
        Some(entry) => (actor, Kind::Code, entry),
        None => (actor, Kind::Conversation, conversation),
    })
}

/// `lumen_browser_*`: the task's authority is proven before and after the runtime call, and no
/// task or source lock is held while the browser works.
pub(crate) async fn model(
    db: &Database,
    mut call: crate::access::ToolCall,
    operation: Option<Uuid>,
    proof: &[u8],
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    let args: ModelCall = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let receipt = operation.ok_or_else(invalid)?;
    let session = || args.session_id.ok_or_else(invalid);
    let (method, identity, suffix, body) = match call.name.as_str() {
        "lumen_browser_sessions" => (Method::GET, None, String::new(), None),
        "lumen_browser_start" => {
            let identity = Uuid::new_v5(&receipt, b"browser");
            let target = args.target.clone().ok_or_else(invalid)?;
            (
                Method::POST,
                Some(identity),
                format!("/{identity}"),
                Some(json!({ "target": target })),
            )
        }
        "lumen_browser_tools" => (
            Method::POST,
            Some(session()?),
            format!("/{}/call", session()?),
            Some(json!({"method":"tools/list"})),
        ),
        "lumen_browser_call" => (
            Method::POST,
            Some(session()?),
            format!("/{}/call", session()?),
            Some(
                json!({"method":"tools/call","params":{"name":args.name.clone().ok_or_else(invalid)?,
                "arguments":args.arguments.clone().unwrap_or_default()},"call_id":receipt.to_string()}),
            ),
        ),
        "lumen_browser_close" => (
            Method::DELETE,
            Some(session()?),
            format!("/{}", session()?),
            None,
        ),
        _ => return Err(invalid()),
    };
    let (actor, kind, source) = task_context(db, &mut call).await?;
    call.finish().await?;
    let closing = method == Method::DELETE;
    let starting = call_starts(&method, &suffix);
    let recheck = async |task: bool| -> Result<(), ApiError> {
        // Closing carries no content, as on the HTTP route; it stays possible after revocation.
        if kind == Kind::Conversation && !closing {
            let mut tx = db.mcp_actor(actor).await?;
            check(db, &mut tx, kind, source).await?;
            tx.commit().await?;
        }
        if task {
            let (mut again, _) = crate::tool::authorize(db, proof).await?;
            if task_context(db, &mut again).await? != (actor, kind, source) {
                return Err(crate::access::Error::Scope.into());
            }
            again.finish().await?;
        }
        Ok(())
    };
    recheck(false).await?;
    let context = context(actor, kind, source);
    let stop = async || {
        if starting {
            let _ = runtime(db, actor, context, Method::DELETE, &suffix, None).await;
        }
    };
    let mut result = match runtime(db, actor, context, method, &suffix, body).await {
        Ok(Json(value)) => value,
        Err(Failure::Api(error)) => return Err(error),
        Err(Failure::Runtime(status, detail)) => {
            // ApiError carries a static text; the runtime's own bounded detail is
            // leaked once per failed call. Give ApiError an owned text if this ever runs hot.
            let text = detail.as_str().unwrap_or(UNREACHABLE);
            let text: String = text.chars().take(2000).collect();
            return Err(ApiError(status, Box::leak(text.into_boxed_str())));
        }
    };
    if let Err(error) = recheck(true).await {
        stop().await;
        return Err(error);
    }
    match identity {
        None => result["setup_url"] = json!(SETUP),
        Some(identity) => {
            result["panel_url"] = json!(match kind {
                Kind::Code => format!("/?app=code&entry={source}&browser={identity}"),
                Kind::Conversation => {
                    format!("/?app=conversations&task={source}&browser={identity}")
                }
            })
        }
    }
    Ok(result)
}

fn call_starts(method: &Method, suffix: &str) -> bool {
    method == Method::POST && suffix.split('/').count() == 2
}

// --- /bridge/browser: paired desktop as browser host ---------------------------

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Access {
    enabled: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Poll {
    instance: Uuid,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reply {
    instance: Uuid,
    id: Uuid,
    result: Map<String, Value>,
}

fn paired(tx: &RequestTransaction) -> Result<Uuid, ApiError> {
    match tx.session.device {
        Device::Paired(id) => Ok(id),
        _ => Err(ApiError(StatusCode::FORBIDDEN, CAPABILITY)),
    }
}

pub(crate) async fn access(State(db): State<Database>, request: Request) -> Answer {
    let h = head(&request);
    let tx = db.begin_device(&h.headers, "desktop").await?;
    let (device, actor) = (paired(&tx)?, tx.session.id);
    tx.commit().await?;
    let body: Access = object(request, 1024).await?;
    let mut tx = db.mcp_actor(actor).await?;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let rights: Vec<String> = sqlx::query_scalar("SELECT capabilities FROM devices WHERE id=$1 AND user_id=$2 AND kind='desktop' AND NOT revoked FOR UPDATE")
        .bind(device).bind(actor).fetch_optional(tx.connection()).await?
        .ok_or(ApiError(StatusCode::FORBIDDEN, "Kein verbundener Desktop."))?;
    let mut rights: Vec<String> = rights.into_iter().filter(|v| v != "browser").collect();
    if body.enabled {
        rights.push("browser".into());
    }
    sqlx::query("UPDATE devices SET capabilities=$1,permissions_revision=permissions_revision+1 WHERE id=$2")
        .bind(&rights).bind(device).execute(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    let values = current_grants(&db, actor).await?;
    sync(actor, &values).await.map_err(down(BRIDGE_DOWN))?;
    Ok(Json(json!({"enabled": body.enabled})))
}

/// Byte length of Python's default `json.dumps`, which bounds a desktop reply.
fn python_size(value: &Value) -> usize {
    fn text(value: &str) -> usize {
        2 + value
            .chars()
            .map(|c| match c {
                '"' | '\\' | '\n' | '\r' | '\t' | '\u{8}' | '\u{c}' => 2,
                c if (c as u32) < 0x20 || (0x7f..0x10000).contains(&(c as u32)) => 6,
                c if (c as u32) >= 0x10000 => 12,
                _ => 1,
            })
            .sum::<usize>()
    }
    match value {
        Value::String(v) => text(v),
        Value::Array(items) => {
            2 + items.iter().map(python_size).sum::<usize>() + items.len().saturating_sub(1) * 2
        }
        Value::Object(map) => {
            2 + map
                .iter()
                .map(|(k, v)| text(k) + 2 + python_size(v))
                .sum::<usize>()
                + map.len().saturating_sub(1) * 2
        }
        Value::Bool(true) => 4,
        Value::Bool(false) => 5,
        Value::Null => 4,
        Value::Number(n) => n.to_string().len(),
    }
}

async fn forward(db: &Database, request: Request, operation: &str) -> Answer {
    let h = head(&request);
    let mut tx = db.begin_device(&h.headers, "desktop").await?;
    let (device, actor) = (paired(&tx)?, tx.session.id);
    if !tx.session.capabilities.iter().any(|v| v == "browser") {
        return Err(ApiError(StatusCode::FORBIDDEN, CAPABILITY).into());
    }
    let values = grants(&mut tx, actor).await?;
    tx.commit().await?;
    let mut payload = if operation == "poll" {
        let body: Poll = object(request, 1024).await?;
        json!({"instance": body.instance.to_string()})
    } else {
        let body: Reply = object(request, 16 * 1024 * 1024).await?;
        let result = Value::Object(body.result);
        if python_size(&result) > 4 * 1024 * 1024 {
            return Err(ApiError(StatusCode::PAYLOAD_TOO_LARGE, "Browserantwort zu groß.").into());
        }
        json!({"instance": body.instance.to_string(), "id": body.id.to_string(), "result": result})
    };
    let Some((title, grant)) = values.get(&device.to_string()) else {
        return Err(ApiError(StatusCode::FORBIDDEN, "Browserfreigabe beendet.").into());
    };
    if operation == "poll" {
        payload["grant"] = json!(grant);
        payload["title"] = json!(title);
    }
    sync(actor, &values).await.map_err(down(BRIDGE_DOWN))?;
    let (status, value) = call(
        Method::POST,
        &format!("/browser-desktops/{actor}/{device}/{operation}"),
        Some(&payload),
        20,
    )
    .await
    .map_err(down(BRIDGE_DOWN))?;
    let mut tx = db.mcp_actor(actor).await?;
    require(&mut tx, device, &["browser"], CAPABILITY).await?;
    tx.commit().await?;
    if !status.is_success() {
        return Err(Failure::Runtime(
            status,
            json!("Die Browserverbindung wurde beendet."),
        ));
    }
    Ok(Json(value))
}

pub(crate) async fn poll(State(db): State<Database>, request: Request) -> Answer {
    forward(&db, request, "poll").await
}

pub(crate) async fn reply(State(db): State<Database>, request: Request) -> Answer {
    forward(&db, request, "reply").await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn context_matches_python_uuid5_and_targets_are_bounded() {
        // uuid5(UUID('12345678-1234-5678-1234-567812345678'),'browser:code:'+...) in Python.
        let actor = Uuid::parse_str("12345678-1234-5678-1234-567812345678").unwrap();
        let entry = Uuid::parse_str("00000000-0000-0000-0000-000000000001").unwrap();
        assert_eq!(
            context(actor, Kind::Code, entry),
            Uuid::parse_str("9b23d252-ff54-5ad6-bdd8-485deef9a173").unwrap()
        );
        assert!(
            target("desktop-ab12") && target("a") && !target("") && !target("1a") && !target("A")
        );
        assert!(!target(&"a".repeat(41)));
        assert_eq!(
            python_size(&json!({"a": [1, "ä"], "b": null})),
            31 // len(json.dumps({"a": [1, "ä"], "b": None}))
        );
    }
}
