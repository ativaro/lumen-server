//! Task-scoped loopback MCP server. The worker owns domain decisions, never HTTP framing.
use crate::api::ApiError;
use axum::{
    Router,
    body::{Body, Bytes, to_bytes},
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
use tokio::{
    sync::{Mutex, Notify, OwnedMutexGuard, OwnedSemaphorePermit, Semaphore, broadcast, mpsc},
    time::Instant,
};

fn invalid() -> ApiError {
    ApiError(StatusCode::BAD_REQUEST, "Ungültige Werkzeuganfrage.")
}
mod delivery;
const LIMIT: usize = 8 * 1024 * 1024;
/// The most a request relayed to a connected service may take.
pub(crate) const RELAY: Duration = Duration::from_secs(if cfg!(test) { 2 } else { 180 });
/// A domain callback is answered within this. Waiting for a place or for its turn before that does not count: whoever
/// has the turn keeps to this time. A call of a tool that needs longer ends alone, with `SLOW`; what cannot be cut off
/// like that ends the listener. Short in this crate's own tests.
pub(crate) const CALL: Duration = Duration::from_secs(if cfg!(test) { 6 } else { 180 });
/// What the model reads of a call whose time ran out: that one call ends, the run goes on. `LATE` where the call
/// changes nothing.
pub(crate) const LATE: &str = "Der Aufruf hat zu lange gedauert.";
pub(crate) const SLOW: &str =
    "Der Aufruf hat zu lange gedauert. Ein möglicherweise begonnenes Ergebnis zuerst prüfen.";
/// What a call gets on top of its time to close its receipt, before its callback is dropped.
const CLOSING: Duration = Duration::from_secs(if cfg!(test) { 1 } else { 10 });
/// `CALL`; a debug build takes a shorter one for a test.
fn call_time() -> Duration {
    #[cfg(debug_assertions)]
    if let Some(seconds) = std::env::var("LUMEN_TEST_TOOL_CALL")
        .ok()
        .and_then(|value| value.parse().ok())
    {
        return Duration::from_secs(seconds);
    }
    CALL
}
/// How long a model may say nothing, before the first word of an answer and between two of them.
fn silence() -> Duration {
    #[cfg(debug_assertions)]
    if let Some(seconds) = std::env::var("LUMEN_TEST_MODEL_SILENCE")
        .ok()
        .and_then(|value| value.parse().ok())
    {
        return Duration::from_secs(seconds);
    }
    Duration::from_secs(if cfg!(test) { 4 } else { 300 })
}
/// The engine's own clock for one call to this listener, in milliseconds (`engine_process`, `tool_remote`,
/// `taskexec::code`). A call stays in line as long as its connection and the run live, and its `CALL` counts from its
/// turn: the engine's clock must not be what ends it.
pub(crate) const ENGINE_WAIT_MS: u64 = 24 * 60 * 60 * 1000;
/// The pauses before a save that failed is tried again, in milliseconds. Short in this crate's own tests.
const SAVE_AGAIN: [u64; 2] = if cfg!(test) { [1, 1] } else { [1000, 4000] };
tokio::task_local! {
    /// Until when the callback under way has to be answered (`Host::run`).
    static UNTIL: std::cell::Cell<Instant>;
    /// The listener whose callback is under way.
    static HOST: Arc<Host>;
}
/// For a command's call to a service (`tool_dispatch::service`): the relays of this run and the sessions over them.
pub(crate) fn current() -> Option<Arc<Host>> {
    HOST.try_with(Arc::clone).ok()
}
/// A call that a script makes while a call waits for its command (`tool_dispatch::script`) is a call of its own:
/// the time starts anew with it.
pub(crate) fn renew() {
    let _ = UNTIL.try_with(|until| until.set(Instant::now() + call_time()));
}
/// Until when the callback under way has to be answered; outside one: the whole time of a call from now.
pub(crate) fn until() -> Instant {
    UNTIL
        .try_with(std::cell::Cell::get)
        .unwrap_or_else(|_| Instant::now() + call_time())
}
/// Resolves once the time of the callback under way is up, and never outside one.
pub(crate) async fn late() {
    while let Ok(until) = UNTIL.try_with(std::cell::Cell::get) {
        tokio::time::sleep_until(until).await;
        if UNTIL
            .try_with(std::cell::Cell::get)
            .is_ok_and(|now| now <= until)
        {
            return;
        }
    }
    std::future::pending().await
}
pub(crate) const BUSY: ApiError = ApiError(
    StatusCode::TOO_MANY_REQUESTS,
    "Werkzeugverbindung ausgelastet.",
);
pub(crate) const ENDED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Werkzeugverbindung ist beendet.",
);
pub(crate) const REVOKED: &str = "Die Werkzeugfreigabe ist nicht mehr gültig.";
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Relay {
    pub url: String,
    pub token: String,
}
#[derive(Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub(crate) struct Provider {
    pub base_url: String,
    pub api_key: String,
    /// Neither the engine nor her provider names a window for the model (`tool_proxy::too_long`).
    #[serde(default)]
    pub unnamed: bool,
}
/// What the model provider of this listener answered, as far as a Code turn needs it to wait like every run
/// (`taskexec::code`): its engine runs in the project's runtime, so this process sees no more of its provider.
#[derive(Clone, Default)]
pub(crate) struct Answers {
    /// The refusal that stands, until an answer arrives.
    pub refused: Option<Refused>,
    /// A whole answer has arrived.
    pub answered: bool,
    /// The first refusal of this row. Only a whole answer ends the row: one that breaks off is a refusal too.
    stood: Option<std::time::Instant>,
}
#[derive(Clone)]
pub(crate) struct Refused {
    /// 429, or the provider's own failure (5xx; 502 where nobody was reached).
    pub status: u16,
    /// Since the first refusal of this row.
    pub since: std::time::Instant,
    /// The next attempt (ms since the epoch): what the provider named, else ten seconds on, as the engine's own pauses.
    pub at: i64,
    /// The provider's words.
    pub said: String,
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
    pub provider: std::sync::OnceLock<Provider>,
    pub port: u16,
    pub client: reqwest::Client,
    /// The sessions the run's commands opened at its relays, by connection.
    pub(crate) sessions: Mutex<BTreeMap<uuid::Uuid, Option<crate::tool_dispatch::Session>>>,
    deliveries: delivery::Deliveries,
    pub(crate) checkpoint: std::sync::OnceLock<Arc<crate::taskexec_engine::checkpoint::Journal>>,
    dispatch: Arc<Mutex<Dispatch>>,
    sequence: AtomicU64,
    active: AtomicBool,
    failure: std::sync::OnceLock<&'static str>,
    stopped: Notify,
    /// Model requests: four at once, one more is refused. A connection's standalone stream stays open for the whole run
    /// and counts as none: with four such services no model request would ever get through.
    requests: Arc<Semaphore>,
    /// Tool calls of the engine, Lumen's own and relayed ones: four at once, one more waits for a
    /// place (`place`). Apart from `requests`, so that a model request never stands behind waiting
    /// calls.
    places: Arc<Semaphore>,
    /// The calls the engine cancelled, told to those still waiting.
    cancelled: broadcast::Sender<String>,
    answers: std::sync::Mutex<Answers>,
}
/// A domain callback about to be made: the dispatcher and the place of a tool call (the grant check
/// of a forwarded request brings none: that request holds its own).
struct Turn {
    place: Option<OwnedSemaphorePermit>,
    dispatch: OwnedMutexGuard<Dispatch>,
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
    pub(crate) fn answers(&self) -> Answers {
        self.answers
            .lock()
            .map(|own| own.clone())
            .unwrap_or_default()
    }
    /// The model provider's answer arrived whole.
    pub(crate) fn whole(&self) {
        if let Ok(mut answers) = self.answers.lock() {
            answers.answered = true;
            answers.stood = None;
        }
    }
    /// The model provider answered with `status`; 502 also where it was not reached or its answer broke off.
    pub(crate) fn answered(&self, status: u16, retry: Option<&str>, body: &[u8]) {
        let Ok(mut answers) = self.answers.lock() else {
            return;
        };
        if status != 429 && status < 500 {
            answers.refused = None;
            // A refused key or model ends the row; an answer that only began does not (`whole`).
            if status >= 400 {
                answers.stood = None;
            }
            return;
        }
        let now = jiff::Timestamp::now().as_millisecond();
        let at = retry
            .and_then(|retry| match retry.trim().parse::<i64>() {
                Ok(seconds) => Some(now.saturating_add(seconds.saturating_mul(1000))),
                Err(_) => jiff::fmt::rfc2822::parse(retry)
                    .ok()
                    .map(|at| at.timestamp().as_millisecond()),
            })
            .unwrap_or(now + 10_000);
        let since = *answers.stood.get_or_insert_with(std::time::Instant::now);
        let said = serde_json::from_slice::<Value>(body)
            .ok()
            .and_then(|body| body["error"]["message"].as_str().map(str::to_owned))
            .unwrap_or_default();
        answers.refused = Some(Refused {
            status,
            since,
            at,
            said,
        });
    }
    /// Task sessions select their model after the listener starts. It can never
    /// be replaced by a later connection or an instruction from the engine.
    pub(crate) fn bind_provider(&self, target: Provider) -> Result<(), ApiError> {
        crate::tool_proxy::validate(&self.input.remotes, Some(&target)).map_err(|_| ENDED)?;
        if let Err(other) = self.provider.set(target)
            && self.provider.get() != Some(&other)
        {
            return Err(ENDED);
        }
        Ok(())
    }
    /// Waits for the dispatcher: domain callbacks run one at a time, as the single reply pipe
    /// always enforced. The caller waits in its own future, so whoever gives up meanwhile never
    /// runs.
    async fn turn(&self, place: Option<OwnedSemaphorePermit>) -> Turn {
        Turn {
            place,
            dispatch: self.dispatch.clone().lock_owned().await,
        }
    }
    /// One of the four places of tool calls. Who waits stays in line until one is free or the run ends (`stop`).
    async fn place(&self) -> Result<OwnedSemaphorePermit, ApiError> {
        self.places.clone().acquire_owned().await.map_err(|_| ENDED)
    }
    /// What a message of the engine waits for. The wait ends without it when the connection closes
    /// (this future is dropped) or the engine cancels the request (`notifications/cancelled`, which
    /// is told to the others here). A JSON-RPC id belongs to one client, and every path has its own.
    async fn unless_cancelled<T>(
        &self,
        path: &str,
        message: &Value,
        wait: impl Future<Output = Result<T, ApiError>>,
    ) -> Result<T, ApiError> {
        let name = |id: &Value| format!("{path} {id}");
        if message["method"] == "notifications/cancelled" {
            let _ = self.cancelled.send(name(&message["params"]["requestId"]));
        }
        let own = name(&message["id"]);
        let mut cancelled = self.cancelled.subscribe();
        tokio::select! {
            biased;
            _ = async { while !matches!(cancelled.recv().await, Ok(gone) if gone == own) {} } => Err(ENDED),
            waited = wait => waited,
        }
    }
    /// Once started, a callback is detached: a caller that goes away must not cut the reply pipe
    /// in half.
    async fn run(
        self: &Arc<Self>,
        turn: Turn,
        operation: &str,
        data: Value,
    ) -> Result<Value, ApiError> {
        let host = self.clone();
        let operation = operation.to_owned();
        tokio::spawn(async move {
            let Turn {
                place: _place,
                mut dispatch,
            } = turn;
            // The worker's own callback can be dropped. The pipe cannot: its late reply would answer the next request.
            let local = matches!(*dispatch, Dispatch::Local(_));
            let exchange = UNTIL.scope((Instant::now() + call_time()).into(), async {
                let exchange = host.exchange(&mut dispatch, &operation, data);
                tokio::pin!(exchange);
                loop {
                    // A call closes itself once its time is up (`late`); this ends one that does not.
                    let until = UNTIL.with(std::cell::Cell::get) + CLOSING;
                    tokio::select! {
                        biased;
                        result = &mut exchange => break Some(result),
                        () = tokio::time::sleep_until(until) => {
                            if UNTIL.with(std::cell::Cell::get) + CLOSING <= until {
                                break None;
                            }
                        }
                    }
                }
            });
            match HOST.scope(host.clone(), exchange).await {
                Some(Ok(reply)) if operation == "call" => host.deliveries.hold(reply),
                Some(result) => result,
                None if local && operation == "call" => {
                    Ok(json!({"content":[{"type":"text","text":SLOW}],"isError":true}))
                }
                None if local && operation == "stdio" => {
                    Err(ApiError(StatusCode::GATEWAY_TIMEOUT, SLOW))
                }
                None => {
                    host.stop();
                    Err(ENDED)
                }
            }
        })
        .await
        .map_err(|_| ENDED)?
    }
    async fn exchange(
        &self,
        dispatch: &mut Dispatch,
        operation: &str,
        data: Value,
    ) -> Result<Value, ApiError> {
        if !self.active.load(Ordering::Acquire) {
            return Err(ENDED);
        }
        if operation == "call" {
            self.before_action().await?;
        }
        let replies = match dispatch {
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
    // A failed checkpoint must end this attempt. Returning an HTTP error alone
    // lets the engine retry the request or ask the model to do something else.
    pub(super) async fn before_action(&self) -> Result<(), ApiError> {
        if let Some(journal) = self.checkpoint.get() {
            self.keeping(|| journal.save()).await?;
        }
        if !self.is_active() {
            return Err(ENDED);
        }
        Ok(())
    }
    /// A save can fail for a moment only, where the database is slow or busy: it is tried again before the run gives
    /// up. A run that has ended saves nothing more, and what fails then is no failure of the run: the engine's next
    /// attempt may arrive just as the run decided to wait for the provider or for her.
    async fn keeping<F: Future<Output = Result<(), ApiError>>>(
        &self,
        save: impl Fn() -> F,
    ) -> Result<(), ApiError> {
        let mut pauses = SAVE_AGAIN.into_iter();
        loop {
            if !self.is_active() {
                return Err(ENDED);
            }
            let Err(error) = save().await else {
                return Ok(());
            };
            if !self.is_active() {
                return Err(ENDED);
            }
            crate::worker::log("engine.checkpoint.failed", error.1);
            let Some(pause) = pauses.next() else {
                return Err(self.fail(ApiError(
                    StatusCode::CONFLICT,
                    "Lumen konnte den Arbeitsstand nicht sicher speichern. Der Auftrag wurde angehalten. Bitte prüfe die bisherigen Schritte.",
                )));
            };
            tokio::time::sleep(Duration::from_millis(pause)).await;
        }
    }
    pub(super) fn fail(&self, error: ApiError) -> ApiError {
        self.failure.get_or_init(|| error.1);
        self.stop();
        error
    }
    pub(super) fn failure(&self) -> Option<&'static str> {
        self.failure.get().copied()
    }
    pub fn is_active(&self) -> bool {
        self.active.load(Ordering::Acquire)
    }
    /// Nothing more is taken from the engine or saved for it.
    pub(crate) fn stop(&self) {
        self.active.store(false, Ordering::Release);
        self.places.close();
        self.stopped.notify_one();
    }
    /// The grant check of a forwarded request.
    pub async fn check(self: &Arc<Self>) -> Result<(), ApiError> {
        let turn = self.turn(None).await;
        self.granted(turn).await
    }
    async fn granted(self: &Arc<Self>, turn: Turn) -> Result<(), ApiError> {
        let value = self.run(turn, "check", Value::Null).await?;
        if value == true {
            return Ok(());
        }
        let status = value["status"]
            .as_u64()
            .filter(|v| matches!(*v, 400 | 401 | 403 | 404 | 409 | 413 | 422 | 429 | 503))
            .and_then(|v| StatusCode::from_u16(v as u16).ok())
            .unwrap_or(StatusCode::SERVICE_UNAVAILABLE);
        Err(ApiError(status, REVOKED))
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
async fn read(body: Body, limit: usize) -> Result<Bytes, ApiError> {
    tokio::time::timeout(Duration::from_secs(10), to_bytes(body, limit))
        .await
        .map_err(|_| invalid())?
        .map_err(|_| ApiError(StatusCode::PAYLOAD_TOO_LARGE, "Werkzeuganfrage zu groß."))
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
    let bytes = read(request.into_body(), crate::task_create::PROMPT_BODY).await?;
    let value: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    if !value.is_object() || value["jsonrpc"] != "2.0" {
        return Err(invalid());
    }
    let method = value["method"].as_str().ok_or_else(invalid)?;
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
    if id.is_none()
        && !matches!(
            method,
            "notifications/initialized" | "notifications/cancelled" | "notifications/progress"
        )
    {
        return Err(invalid());
    }
    // Each request makes at most one domain callback, on the place and turn it waited for.
    let turn = host
        .unless_cancelled(path, &value, async {
            let place = host.place().await?;
            Ok(host.turn(Some(place)).await)
        })
        .await?;
    if id.is_none() {
        host.granted(turn).await?;
        return Response::builder()
            .status(StatusCode::ACCEPTED)
            .body(Body::empty())
            .map_err(|_| invalid());
    }
    let name = path.strip_prefix("/stdio/");
    let result = match method {
        "initialize" => {
            host.granted(turn).await?;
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
            host.granted(turn).await?;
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
            host.run(
                turn,
                "stdio",
                json!({"name":name,"method":method,"params":params}),
            )
            .await
            .map_err(|error| {
                let ended = "Werkzeugverbindung beendet.";
                (-32603, if error.1 == SLOW { SLOW } else { ended })
            })
        }
        "tools/list" => host
            .run(turn, "list", json!({}))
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
                host.run(turn,"call",json!({"id":id,"name":params["name"],"arguments":params.get("arguments").cloned().unwrap_or(json!({}))})).await.map_err(|_|(-32603,"Werkzeugverbindung beendet."))
            }
        }
        _ => Err((-32601, "Methode nicht verfügbar.")),
    };
    Ok(axum::Json(rpc(id.unwrap_or(Value::Null), result)).into_response())
}
use axum::response::IntoResponse;
async fn serve(State(host): State<Arc<Host>>, request: Request) -> Result<Response, ApiError> {
    let path = request.uri().path().to_owned();
    let model = path.starts_with("/model/") && host.provider.get().is_some();
    host.authorize(request.headers(), model)?;
    if path == "/mcp"
        || path
            .strip_prefix("/stdio/")
            .is_some_and(|name| host.input.stdio.iter().any(|s| s == name))
    {
        // A tool call takes its place only after its body is read: while it waits, a closed
        // connection is noticed.
        return mcp(host, &path, request).await;
    }
    if !model && request.method() == "POST" {
        // A call to a connected service waits for a place like Lumen's own.
        let (head, body) = request.into_parts();
        let body = read(body, crate::tool_proxy::RELAY_BYTES).await?;
        let message = serde_json::from_slice(&body).unwrap_or(Value::Null);
        let place = host.unless_cancelled(&path, &message, host.place()).await?;
        let request = Request::from_parts(head, Body::from(body));
        return crate::tool_proxy::forward(host, request, Some(place)).await;
    }
    let permit = model
        .then(|| host.requests.clone().try_acquire_owned())
        .transpose()
        .map_err(|_| BUSY)?;
    crate::tool_proxy::forward(host, request, permit).await
}
async fn bind(
    mut input: Input,
    dispatch: Dispatch,
) -> Result<(Arc<Host>, tokio::net::TcpListener), ApiError> {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .map_err(|_| ENDED)?;
    let port = listener.local_addr().map_err(|_| ENDED)?.port();
    let host = Arc::new(Host {
        provider: input.provider.take().map(Into::into).unwrap_or_default(),
        checkpoint: Default::default(),
        input,
        sessions: Default::default(),
        port,
        client: reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .connect_timeout(Duration::from_secs(3))
            // A model may take as long as it likes, but not say nothing for longer than this: a server that
            // hangs is asked again, and then her replacement or a later try takes over (`hand_over`).
            .read_timeout(silence())
            .build()
            .map_err(|_| ENDED)?,
        dispatch: Arc::new(Mutex::new(dispatch)),
        deliveries: Default::default(),
        sequence: AtomicU64::new(1),
        active: AtomicBool::new(true),
        failure: Default::default(),
        stopped: Notify::new(),
        requests: Arc::new(Semaphore::new(4)),
        places: Arc::new(Semaphore::new(4)),
        // Every call in line listens for its own cancellation; one that fell behind would miss it and run.
        cancelled: broadcast::channel(1024).0,
        answers: Default::default(),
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

#[cfg(test)]
mod tests {
    use super::*;

    const TOKEN: &str = "synthetic-tool-host-capability-0123456789";

    /// A listener whose tool calls stay open until the test lets one end. `log` holds, in order, the
    /// id of every call that reached the dispatcher and a 0 for every grant check.
    struct Bench {
        host: Arc<Host>,
        port: u16,
        log: Arc<std::sync::Mutex<Vec<u64>>>,
        done: Arc<Semaphore>,
        server: tokio::task::JoinHandle<()>,
    }
    impl Drop for Bench {
        fn drop(&mut self) {
            self.server.abort();
        }
    }
    impl Bench {
        async fn start(provider: Option<Provider>, remotes: BTreeMap<String, Relay>) -> Self {
            let _ = rustls::crypto::ring::default_provider().install_default();
            let log = Arc::new(std::sync::Mutex::new(vec![]));
            let done = Arc::new(Semaphore::new(0));
            let (seen, gate) = (log.clone(), done.clone());
            let dispatch: Local = Arc::new(move |operation, data| {
                let (seen, gate) = (seen.clone(), gate.clone());
                Box::pin(async move {
                    if operation != "call" {
                        seen.lock().unwrap().push(0);
                        return Ok(json!(true));
                    }
                    seen.lock().unwrap().push(data["id"].as_u64().unwrap());
                    gate.acquire().await.unwrap().forget();
                    tokio::time::sleep(Duration::from_millis(20)).await;
                    Ok(json!({"content":[],"isError":false}))
                })
            });
            let input = Input {
                parent: 0,
                token: TOKEN.into(),
                remotes,
                stdio: vec![],
                provider,
            };
            let (host, listener) = bind(input, Dispatch::Local(dispatch)).await.ok().unwrap();
            let port = host.port;
            let router = Router::new().fallback(any(serve)).with_state(host.clone());
            let server = tokio::spawn(async move {
                let _ = axum::serve(listener, router).await;
            });
            Self {
                host,
                port,
                log,
                done,
                server,
            }
        }
        /// One request of the engine on its own connection; answers status and body.
        fn post(&self, path: &str, body: Value) -> tokio::task::JoinHandle<(u16, String)> {
            let request = reqwest::Client::builder()
                .no_proxy()
                .build()
                .unwrap()
                .post(format!("http://127.0.0.1:{}{path}", self.port))
                .bearer_auth(TOKEN)
                .header("accept", "application/json, text/event-stream")
                .header("content-type", "application/json")
                .body(body.to_string());
            tokio::spawn(async move {
                let reply = request.send().await.unwrap();
                let status = reply.status().as_u16();
                (status, reply.text().await.unwrap())
            })
        }
        fn call(&self, id: u64) -> tokio::task::JoinHandle<(u16, String)> {
            self.post(
                "/mcp",
                json!({"jsonrpc":"2.0","id":id,"method":"tools/call","params":{"name":"fixture","arguments":{}}}),
            )
        }
        fn calls(&self) -> Vec<u64> {
            let log = self.log.lock().unwrap();
            log.iter().copied().filter(|id| *id > 0).collect()
        }
    }
    async fn pause(millis: u64) {
        tokio::time::sleep(Duration::from_millis(millis)).await;
    }
    async fn soon<T>(what: tokio::task::JoinHandle<T>) -> T {
        tokio::time::timeout(Duration::from_secs(1), what)
            .await
            .expect("not answered in time")
            .unwrap()
    }
    fn ran(reply: &(u16, String)) -> bool {
        reply.0 == 200 && reply.1.contains("\"isError\":false")
    }

    /// A model of one's own may load for minutes before its first word: the relay sets no clock on a model request,
    /// the engine has its own and a run that stands still ends by its rule.
    #[tokio::test(flavor = "multi_thread")]
    async fn a_model_that_is_slow_to_answer_is_not_cut_off() {
        let upstream = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = upstream.local_addr().unwrap();
        let answering = tokio::spawn(async move {
            let router = Router::new().fallback(any(|| async {
                tokio::time::sleep(RELAY + Duration::from_millis(500)).await;
                "late"
            }));
            let _ = axum::serve(upstream, router).await;
        });
        let provider = Provider {
            base_url: format!("http://{address}"),
            api_key: String::new(),
            unnamed: false,
        };
        let service = uuid::Uuid::new_v4().to_string();
        let remote = Relay {
            url: format!("http://{address}"),
            token: String::new(),
        };
        let bench = Bench::start(Some(provider), BTreeMap::from([(service.clone(), remote)])).await;
        let answer = |path: String, body: Value| {
            let asked = bench.post(&path, body);
            async {
                tokio::time::timeout(RELAY * 3, asked)
                    .await
                    .expect("answered")
                    .unwrap()
            }
        };
        let model = answer("/model/chat/completions".into(), json!({"messages":[]}));
        assert_eq!(model.await, (200, "late".to_owned()));
        // A connected service keeps the relay's own clock.
        let request = json!({"jsonrpc":"2.0","id":1,"method":"tools/list"});
        let service = answer(format!("/remote/{service}"), request);
        assert_eq!(service.await.0, 502);
        answering.abort();
    }

    /// A server that hangs says nothing: the relay ends the request, and the run can ask again or elsewhere.
    #[tokio::test(flavor = "multi_thread")]
    async fn a_model_that_says_nothing_is_cut_off() {
        let upstream = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = upstream.local_addr().unwrap();
        let held = tokio::spawn(async move {
            let mut open = vec![];
            while let Ok((stream, _)) = upstream.accept().await {
                open.push(stream);
            }
        });
        let provider = Provider {
            base_url: format!("http://{address}"),
            api_key: String::new(),
            unnamed: false,
        };
        let bench = Bench::start(Some(provider), BTreeMap::new()).await;
        let asked = bench.post("/model/chat/completions", json!({"messages":[]}));
        let reply = tokio::time::timeout(silence() * 3, asked).await;
        assert_eq!(reply.expect("answered").unwrap().0, 502);
        held.abort();
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn eight_calls_at_once_get_eight_results() {
        let bench = Bench::start(None, BTreeMap::new()).await;
        bench.done.add_permits(8);
        let sent = (1..=8).map(|id| bench.call(id)).collect::<Vec<_>>();
        for call in sent {
            let reply = call.await.unwrap();
            assert!(ran(&reply), "{reply:?}");
        }
        let mut calls = bench.calls();
        calls.sort();
        assert_eq!(calls, (1..=8).collect::<Vec<_>>());
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn a_call_that_was_given_up_while_it_waited_never_runs() {
        let bench = Bench::start(None, BTreeMap::new()).await;
        // Four places: call 1 runs and stays open, 2 to 4 wait for the dispatcher.
        let mut held = vec![];
        for id in 1..=4 {
            held.push(bench.call(id));
            pause(100).await;
        }
        // The engine closes the connection of one that waits for a place.
        let abandoned = bench.call(6);
        pause(200).await;
        abandoned.abort();
        // The engine cancels one that waits for a place, and one that waits for the dispatcher.
        let cancel = |id: u64| {
            bench.post(
                "/mcp",
                json!({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":id}}),
            )
        };
        let waiting = bench.call(7);
        pause(200).await;
        cancel(7);
        assert!(!ran(&soon(waiting).await));
        let [one, two, three, four]: [_; 4] = held.try_into().unwrap();
        cancel(3);
        assert!(!ran(&soon(three).await));
        two.abort();
        pause(200).await;
        bench.done.add_permits(100);
        assert!(ran(&soon(one).await));
        assert!(ran(&soon(four).await));
        assert!(ran(&soon(bench.call(8)).await));
        pause(200).await;
        // What was refused, cancelled or abandoned never reached the dispatcher: no run, no receipt.
        assert_eq!(bench.calls(), [1, 4, 8]);
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn a_call_beyond_the_places_stays_in_line_until_it_has_one_or_the_run_ends() {
        let bench = Bench::start(None, BTreeMap::new()).await;
        let mut held = vec![];
        for id in 1..=4 {
            held.push(bench.call(id));
            pause(100).await;
        }
        let fifth = bench.call(5);
        // Longer than a call once waited for a place before it was refused.
        pause(4000).await;
        assert!(!fifth.is_finished(), "answered while it had no place");
        bench.done.add_permits(5);
        assert!(ran(&soon(fifth).await));
        for call in held {
            assert!(ran(&soon(call).await));
        }
        // The run ends: what still waits for a place never runs.
        for id in 6..=9 {
            bench.call(id);
            pause(100).await;
        }
        let waiting = bench.call(10);
        pause(200).await;
        bench.host.stop();
        assert!(!ran(&soon(waiting).await));
        assert!(!bench.calls().contains(&10));
    }

    #[tokio::test]
    async fn a_local_limit_stops_the_attempt_before_any_followup_tool_can_run() {
        let bench = Bench::start(
            Some(Provider {
                base_url: "http://127.0.0.1:1".into(),
                api_key: String::new(),
                unnamed: false,
            }),
            BTreeMap::new(),
        )
        .await;
        let request = axum::http::Request::post("/model/chat/completions")
            .header("authorization", format!("Bearer {TOKEN}"))
            .body(Body::from(vec![0u8; 16 * 1024 * 1024 + 1]))
            .unwrap();
        let failure = serve(State(bench.host.clone()), request).await.unwrap_err();
        assert_eq!(failure.0, StatusCode::PAYLOAD_TOO_LARGE);
        assert!(failure.1.contains("16 MiB"));
        assert!(!bench.host.is_active());
        assert!(bench.host.before_action().await.is_err());
        bench.host.fail(ENDED);
        assert_eq!(bench.host.failure(), Some(failure.1));
        bench.done.add_permits(1);
        assert!(!ran(&soon(bench.call(1)).await));
        assert!(bench.calls().is_empty());
    }

    #[tokio::test]
    async fn a_save_that_fails_after_the_run_ended_is_no_failure_of_the_run() {
        let lost = || async { Err(ENDED) };
        // The next attempt of the engine arrives when the run has just decided to stop.
        let bench = Bench::start(None, BTreeMap::new()).await;
        bench.host.stop();
        assert!(bench.host.keeping(lost).await.is_err());
        assert_eq!(bench.host.failure(), None);
        // The attempt was on its way already: the run ends while it saves.
        let bench = Bench::start(None, BTreeMap::new()).await;
        let ending = || async {
            bench.host.stop();
            Err(ENDED)
        };
        assert!(bench.host.keeping(ending).await.is_err());
        assert_eq!(bench.host.failure(), None);
    }

    #[tokio::test]
    async fn a_save_is_tried_again_before_the_run_gives_up() {
        // Failed once, as where the database is busy: the run goes on.
        let bench = Bench::start(None, BTreeMap::new()).await;
        let tries = AtomicU64::new(0);
        let once = || async {
            (tries.fetch_add(1, Ordering::Relaxed) > 0)
                .then_some(())
                .ok_or(ENDED)
        };
        assert!(bench.host.keeping(once).await.is_ok());
        assert_eq!(
            (tries.load(Ordering::Relaxed), bench.host.failure()),
            (2, None)
        );
        assert!(bench.host.is_active());
        // A run that cannot save executes nothing more and says so.
        let tries = AtomicU64::new(0);
        let lost = || async {
            tries.fetch_add(1, Ordering::Relaxed);
            Err(ENDED)
        };
        assert!(bench.host.keeping(lost).await.is_err());
        assert_eq!(tries.load(Ordering::Relaxed), 3);
        assert!(
            bench
                .host
                .failure()
                .is_some_and(|text| text.contains("Arbeitsstand"))
        );
        assert!(!bench.host.is_active());
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn a_long_wait_for_its_turn_ends_nothing() {
        let bench = Bench::start(None, BTreeMap::new()).await;
        // Two calls of one step, each as long as two thirds of `CALL`: the second one's time starts with its turn.
        let first = bench.call(1);
        pause(100).await;
        for call in [first, bench.call(2)] {
            tokio::time::sleep(CALL * 2 / 3).await;
            bench.done.add_permits(1);
            let reply = soon(call).await;
            assert!(ran(&reply) && bench.host.is_active(), "{reply:?}");
        }
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn a_call_that_takes_too_long_ends_alone() {
        let bench = Bench::start(None, BTreeMap::new()).await;
        // No permit: the first call never ends by itself. The model reads why, and the listener goes on.
        let reply = bench.call(1).await.unwrap();
        assert!(
            reply.1.contains("zu lange gedauert") && reply.1.contains("\"isError\":true"),
            "{reply:?}"
        );
        assert!(bench.host.is_active());
        bench.done.add_permits(1);
        let reply = soon(bench.call(2)).await;
        assert!(ran(&reply), "{reply:?}");
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn model_requests_do_not_stand_behind_waiting_tool_calls() {
        let model = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = format!("http://{}", model.local_addr().unwrap());
        let answers = tokio::spawn(async move {
            let _ = axum::serve(model, Router::new().fallback(any(|| async { "answered" }))).await;
        });
        let provider = Provider {
            base_url: address,
            api_key: String::new(),
            unnamed: false,
        };
        let bench = Bench::start(Some(provider), BTreeMap::new()).await;
        let mut sent = vec![];
        for id in 1..=8 {
            sent.push(bench.call(id));
            pause(50).await;
        }
        // Four calls hold the places, four wait: a model request is neither refused nor queued behind these.
        let asked = bench.post("/model/chat/completions", json!({}));
        pause(200).await;
        bench.done.add_permits(100);
        assert_eq!(soon(asked).await, (200, "answered".to_owned()));
        for call in sent {
            let reply = soon(call).await;
            assert!(ran(&reply), "{reply:?}");
        }
        let log = bench.log.lock().unwrap().clone();
        assert_eq!(log[..5], [1, 2, 3, 4, 0], "{log:?}");
        answers.abort();
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn calls_to_a_connected_service_wait_like_lumens_own() {
        // The service keeps what it was asked and answers each call when the test lets it.
        let seen = Arc::new(std::sync::Mutex::new(vec![]));
        let done = Arc::new(Semaphore::new(0));
        let (asked, gate) = (seen.clone(), done.clone());
        let service = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}", service.local_addr().unwrap());
        let handler = move |body: axum::Json<Value>| async move {
            if let Some(id) = body["id"].as_u64() {
                asked.lock().unwrap().push(id);
                gate.acquire().await.unwrap().forget();
            }
            "answered"
        };
        let served = tokio::spawn(async move {
            let _ = axum::serve(service, Router::new().fallback(any(handler))).await;
        });
        let id = "01234567-89ab-cdef-0123-456789abcdef";
        let relay = Relay {
            url,
            token: String::new(),
        };
        let bench = Bench::start(None, BTreeMap::from([(id.to_owned(), relay)])).await;
        let path = format!("/remote/{id}");
        let call =
            |n: u64| bench.post(&path, json!({"jsonrpc":"2.0","id":n,"method":"tools/call"}));
        let mut held = vec![];
        for n in 1..=4 {
            held.push(call(n));
            pause(100).await;
        }
        // Lumen's own call shares the four places and waits too.
        let own = bench.call(9);
        pause(100).await;
        let abandoned = call(5);
        let cancelled = call(6);
        pause(200).await;
        abandoned.abort();
        bench.post(
            &path,
            json!({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":6}}),
        );
        assert_ne!(soon(cancelled).await.0, 200);
        let waiting = call(7);
        pause(200).await;
        assert!(!own.is_finished() && !waiting.is_finished());
        bench.done.add_permits(1);
        done.add_permits(100);
        for reply in held.into_iter().chain([waiting]) {
            assert_eq!(soon(reply).await, (200, "answered".to_owned()));
        }
        assert!(ran(&soon(own).await));
        pause(200).await;
        let mut reached = seen.lock().unwrap().clone();
        reached.sort();
        assert_eq!(reached, [1, 2, 3, 4, 7]);
        served.abort();
    }
}

#[cfg(test)]
mod delivery_tests;
