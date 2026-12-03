//! Task-scoped loopback MCP server. The worker owns domain decisions, never HTTP framing.
use crate::api::ApiError;
use axum::{
    Router,
    body::{Body, to_bytes},
    extract::{Request, State},
    http::{HeaderMap, StatusCode},
    response::Response,
    routing::any,
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    future::{Future, IntoFuture},
    io::{BufRead, Read, Write},
    pin::Pin,
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    time::Duration,
};
use subtle::ConstantTimeEq;
use tokio::sync::{Mutex, Notify, Semaphore, mpsc};

fn invalid() -> ApiError {
    ApiError(StatusCode::BAD_REQUEST, "Ungültige Werkzeuganfrage.")
}
const LIMIT: usize = 8 * 1024 * 1024;
const ENDED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Werkzeugverbindung ist beendet.",
);
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Relay {
    pub url: String,
    pub token: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Provider {
    pub base_url: String,
    pub api_key: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Input {
    parent: i32,
    token: String,
    #[serde(default)]
    pub remotes: BTreeMap<String, Relay>,
    #[serde(default)]
    stdio: Vec<String>,
    pub provider: Option<Provider>,
}
/// taskexec: domain callbacks of a listener the worker hosts in its own process.
pub(crate) type Local = Arc<
    dyn Fn(String, Value) -> Pin<Box<dyn Future<Output = Result<Value, ApiError>> + Send>>
        + Send
        + Sync,
>;
enum Dispatch {
    /// `lumen-backend tool-host`: the Python body answers one request line at a time.
    Pipe(mpsc::Receiver<Value>),
    Local(Local),
}
pub(crate) struct Host {
    pub input: Input,
    pub port: u16,
    pub client: reqwest::Client,
    dispatch: Mutex<Dispatch>,
    sequence: AtomicU64,
    active: AtomicBool,
    stopped: Notify,
    requests: Arc<Semaphore>,
    callbacks: Arc<Semaphore>,
}
fn emit(value: &Value) -> Result<(), ApiError> {
    let mut raw = serde_json::to_vec(value).map_err(|_| ENDED)?;
    if raw.len() > LIMIT {
        return Err(ENDED);
    }
    raw.push(b'\n');
    let mut output = std::io::stdout().lock();
    output
        .write_all(&raw)
        .and_then(|_| output.flush())
        .map_err(|_| ENDED)
}
impl Host {
    pub async fn call(self: &Arc<Self>, operation: &str, data: Value) -> Result<Value, ApiError> {
        let permit = self.callbacks.clone().try_acquire_owned().map_err(|_| {
            ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Werkzeugverbindung ausgelastet.",
            )
        })?;
        let host = self.clone();
        let operation = operation.to_owned();
        tokio::spawn(async move {
            let _permit = permit;
            match tokio::time::timeout(Duration::from_secs(180), host.exchange(&operation, data))
                .await
            {
                Ok(result) => result,
                Err(_) => {
                    host.stop();
                    Err(ENDED)
                }
            }
        })
        .await
        .map_err(|_| ENDED)?
    }
    async fn exchange(&self, operation: &str, data: Value) -> Result<Value, ApiError> {
        // One domain callback at a time, as the single reply pipe always enforced.
        let mut dispatch = self.dispatch.lock().await;
        if !self.active.load(Ordering::Acquire) {
            return Err(ENDED);
        }
        let replies = match &mut *dispatch {
            Dispatch::Local(call) => return call(operation.to_owned(), data).await,
            Dispatch::Pipe(replies) => replies,
        };
        let id = self.sequence.fetch_add(1, Ordering::Relaxed);
        emit(&json!({"request":{"id":id,"operation":operation,"data":data}}))?;
        let reply = tokio::time::timeout(Duration::from_secs(180), replies.recv()).await;
        match reply {
            Ok(Some(value)) if value["id"] == id && value.get("value").is_some() => {
                Ok(value["value"].clone())
            }
            _ => {
                self.stop();
                Err(ENDED)
            }
        }
    }
    pub fn is_active(&self) -> bool {
        self.active.load(Ordering::Acquire)
    }
    fn stop(&self) {
        self.active.store(false, Ordering::Release);
        self.stopped.notify_one();
    }
    pub async fn check(self: &Arc<Self>) -> Result<(), ApiError> {
        let value = self.call("check", Value::Null).await?;
        if value == true {
            return Ok(());
        }
        let status = value["status"]
            .as_u64()
            .filter(|v| matches!(*v, 400 | 401 | 403 | 404 | 409 | 413 | 422 | 429 | 503))
            .and_then(|v| StatusCode::from_u16(v as u16).ok())
            .unwrap_or(StatusCode::SERVICE_UNAVAILABLE);
        Err(ApiError(
            status,
            "Die Werkzeugfreigabe ist nicht mehr gültig.",
        ))
    }
    fn authorize(&self, headers: &HeaderMap, model: bool) -> Result<(), ApiError> {
        if !self.active.load(Ordering::Acquire) {
            return Err(ENDED);
        }
        let matches = |name: &str, expected: &str| {
            let values = headers.get_all(name).iter().collect::<Vec<_>>();
            values.len() == 1 && values[0].as_bytes().ct_eq(expected.as_bytes()).into()
        };
        if !matches("authorization", &format!("Bearer {}", self.input.token))
            && !(model
                && ["x-api-key", "api-key", "x-goog-api-key"]
                    .iter()
                    .any(|name| matches(name, &self.input.token)))
        {
            return Err(ApiError(
                StatusCode::UNAUTHORIZED,
                "Keine Werkzeugfreigabe.",
            ));
        }
        if headers.get_all("origin").iter().count() > 1 {
            return Err(invalid());
        }
        if let Some(origin) = headers.get("origin") {
            let allowed = format!("http://127.0.0.1:{}", self.port);
            if origin.as_bytes() != allowed.as_bytes() {
                return Err(ApiError(StatusCode::FORBIDDEN, "Unbekannter Ursprung."));
            }
        }
        Ok(())
    }
}
fn rpc(id: Value, result: Result<Value, (i32, &'static str)>) -> Value {
    match result {
        Ok(value) => json!({"jsonrpc":"2.0","id":id,"result":value}),
        Err((code, message)) => {
            json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":message}})
        }
    }
}
async fn mcp(host: Arc<Host>, path: &str, request: Request) -> Result<Response, ApiError> {
    if request.method() != "POST" {
        return Response::builder()
            .status(StatusCode::METHOD_NOT_ALLOWED)
            .header("allow", "POST")
            .body(Body::empty())
            .map_err(|_| invalid());
    }
    let accept = request
        .headers()
        .get("accept")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    if !accept.contains("application/json") || !accept.contains("text/event-stream") {
        return Err(ApiError(
            StatusCode::NOT_ACCEPTABLE,
            "JSON und Ereignisstrom werden benötigt.",
        ));
    }
    let version = request
        .headers()
        .get("mcp-protocol-version")
        .and_then(|v| v.to_str().ok());
    if version.is_some_and(|v| !matches!(v, "2024-11-05" | "2025-03-26" | "2025-06-18")) {
        return Err(invalid());
    }
    if !request
        .headers()
        .get("content-type")
        .and_then(|v| v.to_str().ok())
        .is_some_and(|v| v.split(';').next() == Some("application/json"))
    {
        return Err(ApiError(
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "JSON wird benötigt.",
        ));
    }
    const RPC_BYTES: usize = 64 * 1024;
    let bytes = tokio::time::timeout(
        Duration::from_secs(10),
        to_bytes(
            request.into_body(),
            RPC_BYTES + crate::project_output_data::MAX_DOCUMENT_BYTES,
        ),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| ApiError(StatusCode::PAYLOAD_TOO_LARGE, "Werkzeuganfrage zu groß."))?;
    let value: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    if !value.is_object() || value["jsonrpc"] != "2.0" {
        return Err(invalid());
    }
    let method = value["method"].as_str().ok_or_else(invalid)?;
    if bytes.len() > RPC_BYTES {
        let submission = method == "tools/call"
            && value["params"]["name"]
                .as_str()
                .and_then(|name| crate::tool_contract::get(name).ok())
                .is_some_and(|spec| spec["needs"] == "output");
        if !submission {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Werkzeuganfrage zu groß.",
            ));
        }
    }
    let id = value.get("id").cloned();
    if id.as_ref().is_some_and(|id| {
        !(id.is_i64() || id.is_u64() || id.as_str().is_some_and(|s| s.len() <= 512))
    }) {
        return Err(invalid());
    }
    let params = value.get("params").cloned().unwrap_or(json!({}));
    if !params.is_object() {
        return Err(invalid());
    }
    if id.is_none() {
        if !matches!(
            method,
            "notifications/initialized" | "notifications/cancelled" | "notifications/progress"
        ) {
            return Err(invalid());
        }
        host.check().await?;
        return Response::builder()
            .status(StatusCode::ACCEPTED)
            .body(Body::empty())
            .map_err(|_| invalid());
    }
    let name = path.strip_prefix("/stdio/");
    let result = match method {
        "initialize" => {
            host.check().await?;
            let version = params["protocolVersion"]
                .as_str()
                .filter(|v| matches!(*v, "2024-11-05" | "2025-03-26" | "2025-06-18"))
                .unwrap_or("2025-06-18");
            let capabilities = if name.is_some() {
                json!({"tools":{},"resources":{},"prompts":{}})
            } else {
                json!({"tools":{}})
            };
            Ok(
                json!({"protocolVersion":version,"capabilities":capabilities,"serverInfo":{"name":name.unwrap_or("Lumen task tools"),"version":"1.0"}}),
            )
        }
        "ping" => {
            host.check().await?;
            Ok(json!({}))
        }
        "tools/list"
        | "tools/call"
        | "resources/list"
        | "resources/templates/list"
        | "resources/read"
        | "prompts/list"
        | "prompts/get"
            if name.is_some() =>
        {
            host.call(
                "stdio",
                json!({"name":name,"method":method,"params":params}),
            )
            .await
            .map_err(|_| (-32603, "Werkzeugverbindung beendet."))
        }
        "tools/list" => host
            .call("list", json!({}))
            .await
            .map_err(|_| (-32603, "Werkzeugverbindung beendet.")),
        "tools/call" => {
            if !params["name"]
                .as_str()
                .is_some_and(|s| !s.is_empty() && s.len() <= 200)
            {
                Err((
                    -32602,
                    "Ungültige Werkzeugparameter: Feld „name“ fehlt oder ist kein Werkzeugname.",
                ))
            } else if params.get("arguments").is_some_and(|a| !a.is_object()) {
                Err((
                    -32602,
                    "Ungültige Werkzeugparameter: Feld „arguments“ hat den falschen Typ (erwartet: object).",
                ))
            } else {
                host.call("call",json!({"id":id,"name":params["name"],"arguments":params.get("arguments").cloned().unwrap_or(json!({}))})).await.map_err(|_|(-32603,"Werkzeugverbindung beendet."))
            }
        }
        _ => Err((-32601, "Methode nicht verfügbar.")),
    };
    Ok(axum::Json(rpc(id.unwrap_or(Value::Null), result)).into_response())
}
use axum::response::IntoResponse;
async fn serve(State(host): State<Arc<Host>>, request: Request) -> Result<Response, ApiError> {
    let path = request.uri().path().to_owned();
    let model = path.starts_with("/model/") && host.input.provider.is_some();
    host.authorize(request.headers(), model)?;
    let permit = host.requests.clone().try_acquire_owned().map_err(|_| {
        ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Werkzeugverbindung ausgelastet.",
        )
    })?;
    if path == "/mcp"
        || path
            .strip_prefix("/stdio/")
            .is_some_and(|name| host.input.stdio.iter().any(|s| s == name))
    {
        let result = mcp(host.clone(), &path, request).await;
        drop(permit);
        result
    } else {
        crate::tool_proxy::forward(host.clone(), request, permit).await
    }
}
async fn bind(
    input: Input,
    dispatch: Dispatch,
) -> Result<(Arc<Host>, tokio::net::TcpListener), ApiError> {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .map_err(|_| ENDED)?;
    let port = listener.local_addr().map_err(|_| ENDED)?.port();
    let host = Arc::new(Host {
        input,
        port,
        client: reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .connect_timeout(Duration::from_secs(3))
            .timeout(Duration::from_secs(180))
            .build()
            .map_err(|_| ENDED)?,
        dispatch: Mutex::new(dispatch),
        sequence: AtomicU64::new(1),
        active: AtomicBool::new(true),
        stopped: Notify::new(),
        requests: Arc::new(Semaphore::new(4)),
        callbacks: Arc::new(Semaphore::new(4)),
    });
    Ok((host, listener))
}

/// taskexec: a listener owned by the worker process; it ends with its handle.
pub(crate) struct Listener {
    pub host: Arc<Host>,
    server: tokio::task::JoinHandle<()>,
}
impl Listener {
    /// `token` authorizes the engine of exactly one bound task run.
    /// `remotes` are this run's relays by connection id.
    pub(crate) async fn start(
        token: String,
        remotes: BTreeMap<String, Relay>,
        dispatch: Local,
    ) -> Result<Self, ApiError> {
        Self::start_with(token, remotes, vec![], None, dispatch).await
    }

    /// A Code turn also gets its model provider behind this listener and the MCP commands
    /// of its execution target.
    pub(crate) async fn start_with(
        token: String,
        remotes: BTreeMap<String, Relay>,
        stdio: Vec<String>,
        provider: Option<Provider>,
        dispatch: Local,
    ) -> Result<Self, ApiError> {
        crate::tool_proxy::validate(&remotes, provider.as_ref()).map_err(|_| ENDED)?;
        let input = Input {
            parent: 0,
            token,
            remotes,
            stdio,
            provider,
        };
        let (host, listener) = bind(input, Dispatch::Local(dispatch)).await?;
        let router = Router::new().fallback(any(serve)).with_state(host.clone());
        let server = tokio::spawn(async move {
            let _ = axum::serve(listener, router).await;
        });
        Ok(Self { host, server })
    }
}
impl Drop for Listener {
    fn drop(&mut self) {
        self.host.stop();
        self.server.abort();
    }
}

pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut raw = vec![];
    std::io::stdin()
        .lock()
        .take(LIMIT as u64 + 1)
        .read_until(b'\n', &mut raw)?;
    if raw.len() > LIMIT {
        return Err("Invalid tool configuration".into());
    }
    let input: Input = serde_json::from_slice(&raw).map_err(|_| "Invalid tool configuration")?;
    if rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(input.parent)
        || !(32..=128).contains(&input.token.len())
        || input.remotes.len() > 32
        || input.stdio.len() > 32
    {
        return Err("Invalid tool authority".into());
    }
    crate::tool_proxy::validate(&input.remotes, input.provider.as_ref())?;
    if input.stdio.iter().any(|s| {
        s.is_empty()
            || s.len() > 80
            || !s
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    }) {
        return Err("Invalid MCP name".into());
    }
    let (send, recv) = mpsc::channel(1);
    let (host, listener) = bind(input, Dispatch::Pipe(recv))
        .await
        .map_err(|_| "Tool listener failed")?;
    let port = host.port;
    let worker = host.clone();
    std::thread::spawn(move || {
        loop {
            let mut raw = vec![];
            let size = std::io::stdin()
                .lock()
                .take(LIMIT as u64 + 1)
                .read_until(b'\n', &mut raw);
            if !matches!(size,Ok(n) if n>0&&n<=LIMIT) {
                break;
            }
            let Ok(value) = serde_json::from_slice(&raw) else {
                break;
            };
            if send.blocking_send(value).is_err() {
                break;
            }
        }
        worker.stop();
    });
    emit(&json!({"ready":{"port":port}})).map_err(|_| "Tool ready output failed")?;
    let mut stop = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let mut interrupt = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::interrupt())?;
    let router = Router::new().fallback(any(serve)).with_state(host.clone());
    let (stop_server, stopped) = tokio::sync::oneshot::channel();
    let future = axum::serve(listener, router)
        .with_graceful_shutdown(async {
            let _ = stopped.await;
        })
        .into_future();
    tokio::pin!(future);
    tokio::select! {
        result = &mut future => return result.map_err(Into::into),
        _ = host.stopped.notified() => {},
        _ = stop.recv() => {},
        _ = interrupt.recv() => {},
    }
    host.stop();
    let _ = stop_server.send(());
    let _ = tokio::time::timeout(Duration::from_secs(5), &mut future).await;
    Ok(())
}
