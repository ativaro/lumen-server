//! One bounded Streamable HTTP exchange. Authority and durable receipts belong to the caller.
use crate::held::Watched as _;
use crate::{api::ApiError, mcp_frames as frames, mcp_sessions as sessions};
use axum::{
    body::{Body, Bytes},
    http::{HeaderMap, HeaderName, HeaderValue, Method, Response, StatusCode},
};
use futures_util::{StreamExt, future::BoxFuture};
use serde_json::Value;
use std::{sync::Arc, time::Duration};
use tokio::time::Instant;

/// The longest one exchange through the relay may take, whatever it reaches.
pub(crate) const EXCHANGE: Duration = Duration::from_secs(120);

/// What the client gets of a message of the service.
pub(crate) enum Passed {
    /// The message as it came.
    On,
    /// Nothing: the message is not for the client.
    Withheld,
    /// Nothing, and this goes back to the service in the client's session (the answer to its request on the stream).
    Answer(Value),
    /// This `result` or `error` as the answer to the client's own request; the exchange is over. A request of the
    /// service that it replaces is left unanswered and the call is cancelled.
    End(Value),
}

pub(crate) trait Authority: Send + Sync + 'static {
    fn check(&self) -> BoxFuture<'_, Result<(), ApiError>>;
    /// Whatever the client sends that is no tool call (`resources/read`, `prompts/get`, a notification, an answer
    /// without a method, named ""): its parameters are text to the service too.
    fn message(&self, _method: &str) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async { Ok(()) })
    }
    fn start(&self, request: Value) -> BoxFuture<'_, Result<(), ApiError>>;
    /// True only if this exact answer is now on the call's receipt.
    fn accept(&self, response: Value) -> BoxFuture<'_, Result<bool, ApiError>>;
    /// What goes to the service in place of the client's message, if anything differs; asked after `start`.
    fn outgoing(&self, _payload: Value) -> BoxFuture<'_, Result<Option<Value>, ApiError>> {
        Box::pin(async { Ok(None) })
    }
    /// Records a message of the service and says what of it the client gets.
    fn pass(&self, response: Value) -> BoxFuture<'_, Result<Passed, ApiError>> {
        let accepted = self.accept(response);
        Box::pin(async move { accepted.await.map(|_| Passed::On) })
    }
    fn finish(&self) -> BoxFuture<'_, ()>;
    /// What the client hears if its call went out and the exchange then ends without an answer: the connection was
    /// changed or taken back meanwhile, or the line broke. `None` while nothing went out.
    fn unanswered(&self) -> Option<&'static str> {
        None
    }
    /// Only the person may read a refusal without a receipt.
    fn tells_why(&self) -> bool {
        false
    }
    /// The most one message may hold, either way.
    fn limit(&self) -> usize {
        frames::LIMIT
    }
    /// Whether the address is kept out of the answer like a credential. Not for an app's call to a signed-in
    /// service: the address opens nothing there, and what the person received may well name it.
    fn secret_address(&self) -> bool {
        true
    }
}

#[derive(Clone)]
pub(crate) struct Credential {
    pub url: String,
    pub origin: String,
    pub plaintext: bool,
    pub headers: HeaderMap,
    pub secrets: Vec<String>,
    pub scope: sessions::Scope,
    pub authority: Arc<dyn Authority>,
    /// A program on the person's own computer instead of an address: the last step goes to its
    /// mailbox, and the answer passes the same checks.
    pub program: Option<crate::mcp_desktop::Program>,
}

pub(crate) const UNAVAILABLE: &str =
    "Lumen MCP-Verbindung nicht verfügbar oder nicht mehr freigegeben.";
/// A service that is down, silent or too busy says nothing about the connection or anybody's permission.
pub(crate) const AWAY: &str = "Der Dienst antwortet gerade nicht.";
fn error(status: StatusCode) -> ApiError {
    let away = status == StatusCode::TOO_MANY_REQUESTS || status.is_server_error();
    ApiError(status, if away { AWAY } else { UNAVAILABLE })
}
/// It answered, but nothing that can be used: waiting does not help.
fn upstream() -> ApiError {
    ApiError(StatusCode::BAD_GATEWAY, UNAVAILABLE)
}
/// The exchange ended without an answer of the service.
fn broken(authority: &dyn Authority, status: StatusCode) -> ApiError {
    ApiError(status, authority.unanswered().unwrap_or(error(status).1))
}
fn invalid() -> ApiError {
    error(StatusCode::BAD_REQUEST)
}

pub(crate) struct Watch {
    authority: Arc<dyn Authority>,
    deadline: Instant,
    next_check: Instant,
}
impl Watch {
    pub(crate) fn new(authority: Arc<dyn Authority>) -> Self {
        Self {
            authority,
            deadline: Instant::now() + EXCHANGE,
            next_check: Instant::now(),
        }
    }
    async fn verify(&mut self) -> Result<(), ApiError> {
        let now = Instant::now();
        let ended = |status| broken(&*self.authority, status);
        if now >= self.deadline {
            return Err(ended(StatusCode::GATEWAY_TIMEOUT));
        }
        if now >= self.next_check {
            let limit = self.deadline.min(now + Duration::from_secs(5));
            tokio::time::timeout_at(limit, self.authority.check())
                .await
                .map_err(|_| ended(StatusCode::GATEWAY_TIMEOUT))?
                .map_err(|e| {
                    ended(match e.0.as_u16() {
                        401 | 403 | 409 | 410 | 429 => e.0,
                        _ => StatusCode::FORBIDDEN,
                    })
                })?;
            self.next_check = Instant::now() + Duration::from_millis(500);
        }
        Ok(())
    }
    pub(crate) async fn wait<T>(
        &mut self,
        future: impl std::future::Future<Output = Result<T, ApiError>>,
    ) -> Result<T, ApiError> {
        tokio::pin!(future);
        loop {
            self.verify().await?;
            tokio::select! {
                value = &mut future => {
                    self.verify().await?;
                    return value;
                }
                _ = tokio::time::sleep_until(self.next_check.min(self.deadline)) => {}
            }
        }
    }
}

struct Resources {
    _active: sessions::Active,
    authority: Arc<dyn Authority>,
    finish: bool,
}
impl Resources {
    async fn finish(&mut self) {
        if self.finish {
            self.finish = false;
            let _ = tokio::time::timeout(Duration::from_secs(5), self.authority.finish()).await;
        }
    }
}
impl Drop for Resources {
    fn drop(&mut self) {
        if self.finish {
            let authority = self.authority.clone();
            tokio::spawn(async move {
                let _ = tokio::time::timeout(Duration::from_secs(5), authority.finish()).await;
            });
        }
    }
}

const ALLOWED: [&str; 7] = [
    "accept",
    "content-type",
    "mcp-protocol-version",
    "mcp-session-id",
    "last-event-id",
    "mcp-method",
    "mcp-name",
];
const RESERVED: [&str; 15] = [
    "host",
    "connection",
    "content-length",
    "transfer-encoding",
    "upgrade",
    "te",
    "trailer",
    "proxy-authorization",
    "proxy-authenticate",
    "keep-alive",
    "origin",
    "set-cookie",
    "content-encoding",
    "accept-encoding",
    "expect",
];

fn single<'a>(
    headers: &'a HeaderMap,
    name: &str,
    status: StatusCode,
) -> Result<Option<&'a str>, ApiError> {
    let mut values = headers.get_all(name).iter();
    let value = values.next();
    if values.next().is_some() {
        return Err(error(status));
    }
    value
        .map(|v| {
            v.to_str()
                .ok()
                .filter(|s| frames::text(s, 4096))
                .ok_or_else(|| error(status))
        })
        .transpose()
}

fn headers(
    incoming: &HeaderMap,
    credential: &Credential,
    state: &sessions::Shared,
) -> Result<HeaderMap, ApiError> {
    let mut result = HeaderMap::new();
    for name in ALLOWED {
        if let Some(value) = single(incoming, name, StatusCode::BAD_REQUEST)? {
            let restored = if name == "mcp-session-id" || name == "last-event-id" {
                sessions::resolve(state, &credential.scope, value, name == "last-event-id")?
            } else {
                value.to_owned()
            };
            result.insert(
                HeaderName::from_static(name),
                HeaderValue::from_str(&restored).map_err(|_| invalid())?,
            );
        }
    }
    if single(
        incoming,
        "content-encoding",
        StatusCode::UNSUPPORTED_MEDIA_TYPE,
    )?
    .is_some_and(|s| !s.eq_ignore_ascii_case("identity"))
    {
        return Err(error(StatusCode::UNSUPPORTED_MEDIA_TYPE));
    }
    if credential.headers.len() > 16 {
        return Err(invalid());
    }
    for name in credential.headers.keys() {
        if ALLOWED.contains(&name.as_str())
            || RESERVED.contains(&name.as_str())
            || name.as_str().len() > 64
        {
            return Err(invalid());
        }
        let value = single(&credential.headers, name.as_str(), StatusCode::BAD_REQUEST)?
            .ok_or_else(invalid)?;
        result.insert(name, HeaderValue::from_str(value).map_err(|_| invalid())?);
    }
    result.entry("accept").or_insert(HeaderValue::from_static(
        "application/json, text/event-stream",
    ));
    result.insert("accept-encoding", HeaderValue::from_static("identity"));
    Ok(result)
}

fn known(
    credential: &Credential,
    url: &reqwest::Url,
    outgoing: &HeaderMap,
) -> Result<Vec<String>, ApiError> {
    let mut known = credential.secrets.clone();
    let address = credential.authority.secret_address();
    if address {
        known.push(credential.url.clone());
    }
    for value in credential.headers.values() {
        let value = value.to_str().map_err(|_| invalid())?;
        known.push(value.to_owned());
        if let Some((scheme, secret)) = value.split_once(char::is_whitespace)
            && (scheme.eq_ignore_ascii_case("bearer") || scheme.eq_ignore_ascii_case("basic"))
        {
            known.push(secret.trim().to_owned());
        }
    }
    for name in ["mcp-session-id", "last-event-id"] {
        if let Some(value) = outgoing.get(name) {
            known.push(value.to_str().map_err(|_| invalid())?.to_owned());
        }
    }
    if address && url.path() != "/" && !url.path().is_empty() {
        known.push(url.path().to_owned());
    }
    if let Some(value) = url.query().filter(|_| address) {
        known.push(value.to_owned());
    }
    if known.len() > 128 || known.iter().any(|s| s.len() > 16384) {
        return Err(invalid());
    }
    Ok(known)
}

async fn read(body: Body, watch: &mut Watch) -> Result<Vec<u8>, ApiError> {
    let mut result = Vec::new();
    let mut stream = body.into_data_stream();
    while let Some(chunk) = watch
        .wait(async { stream.next().await.transpose().map_err(|_| invalid()) })
        .await?
    {
        if result.len() + chunk.len() > watch.authority.limit() {
            return Err(error(StatusCode::PAYLOAD_TOO_LARGE));
        }
        result.extend_from_slice(&chunk);
    }
    Ok(result)
}

/// A call of a tool starts its receipt: the header only mirrors the body, so the tool that is
/// checked and recorded is the one that is sent.
async fn announce(
    payload: Value,
    incoming: &HeaderMap,
    known: &[String],
    watch: &mut Watch,
    resources: &mut Resources,
) -> Result<(), ApiError> {
    if !payload.is_object() {
        return Err(invalid());
    }
    if payload["method"] != "tools/call" {
        let method = payload["method"].as_str().unwrap_or_default();
        watch.wait(resources.authority.message(method)).await?;
        return Ok(());
    }
    let name = payload["params"]["name"].as_str().ok_or_else(invalid)?;
    if frames::reflected(name.as_bytes(), known)
        || single(incoming, "mcp-name", StatusCode::BAD_REQUEST)?
            .is_some_and(|value| value != frames::mirrored(name) && value != frames::sentinel(name))
    {
        return Err(invalid());
    }
    resources.finish = true;
    let authority = resources.authority.clone();
    watch.wait(authority.start(payload)).await
}

/// The exchange with a program on the person's computer: requests only, no stream and no session.
async fn deliver(
    program: &crate::mcp_desktop::Program,
    payload: Option<Value>,
    incoming: &HeaderMap,
    mut watch: Watch,
    mut resources: Resources,
) -> Result<Response<Body>, ApiError> {
    let payload = payload.ok_or_else(|| error(StatusCode::METHOD_NOT_ALLOWED))?;
    if !payload.is_object() {
        return Err(invalid());
    }
    // A notification or an answer of the client: nothing waits for it.
    if payload.get("id").is_none() || !payload["method"].is_string() {
        let mut result = Response::new(Body::empty());
        *result.status_mut() = StatusCode::ACCEPTED;
        return Ok(result);
    }
    let rpc = payload["id"].clone();
    let message = if program.connected() {
        announce(payload.clone(), incoming, &[], &mut watch, &mut resources).await?;
        let changed = watch
            .wait(resources.authority.outgoing(payload.clone()))
            .await?;
        let payload = changed.unwrap_or(payload);
        watch.wait(async { Ok(program.ask(payload).await) }).await?
    } else {
        // Nothing is sent and no receipt begins.
        program.absent(&payload)
    };
    let mut bytes = serde_json::to_vec(&message).map_err(|_| upstream())?;
    if bytes.len() > frames::LIMIT {
        return Err(upstream());
    }
    let value = frames::inspect(&bytes, &[])?;
    match watch.wait(resources.authority.pass(value)).await? {
        Passed::On => {}
        Passed::End(outcome) => bytes = framed(&rpc, outcome).to_string().into_bytes(),
        Passed::Withheld | Passed::Answer(_) => return Err(upstream()),
    }
    resources.finish().await;
    let mut result = Response::new(Body::from(bytes));
    let headers = result.headers_mut();
    headers.insert("cache-control", HeaderValue::from_static("no-store"));
    headers.insert("content-type", HeaderValue::from_static("application/json"));
    Ok(result)
}

/// The relay's own `result` or `error` for the client's request `rpc`.
fn framed(rpc: &Value, mut outcome: Value) -> Value {
    outcome["jsonrpc"] = "2.0".into();
    outcome["id"] = rpc.clone();
    outcome
}

/// The way back to the service within the client's session, and the id of the client's request.
struct Back {
    client: reqwest::Client,
    url: reqwest::Url,
    headers: HeaderMap,
    rpc: Option<Value>,
}
impl Back {
    /// A message of the relay itself; best effort, the exchange has its own end.
    async fn post(&self, message: &Value) {
        let mut headers = self.headers.clone();
        for mirrored in ["mcp-method", "mcp-name", "last-event-id"] {
            headers.remove(mirrored);
        }
        let request = self
            .client
            .post(self.url.clone())
            .headers(headers)
            .body(message.to_string());
        let _ = tokio::time::timeout(Duration::from_secs(10), request.watched().send()).await;
    }
}

pub(crate) async fn relay(
    method: Method,
    incoming: HeaderMap,
    body: Body,
    credential: Credential,
    state: sessions::Shared,
) -> Result<Response<Body>, ApiError> {
    if ![Method::POST, Method::GET, Method::DELETE].contains(&method) {
        return Err(error(StatusCode::METHOD_NOT_ALLOWED));
    }
    let mut resources = Resources {
        _active: sessions::enter(&state, &credential.scope)?,
        authority: credential.authority.clone(),
        finish: false,
    };
    let mut watch = Watch::new(credential.authority.clone());
    watch.verify().await?;
    let outgoing = headers(&incoming, &credential, &state)?;
    if method == Method::POST
        && outgoing
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .is_none_or(|s| {
                !s.split(';')
                    .next()
                    .unwrap_or("")
                    .trim()
                    .eq_ignore_ascii_case("application/json")
            })
    {
        return Err(error(StatusCode::UNSUPPORTED_MEDIA_TYPE));
    }
    let body = read(body, &mut watch).await?;
    let payload = if method == Method::POST {
        let limit = credential.authority.limit();
        Some(frames::json_within(&body, limit).map_err(|_| invalid())?)
    } else {
        if !body.is_empty() {
            return Err(invalid());
        }
        None
    };
    if let Some(program) = &credential.program {
        return deliver(program, payload, &incoming, watch, resources).await;
    }
    let (url, addresses) = watch
        .wait(crate::service_config::target(
            &credential.url,
            &credential.origin,
            credential.plaintext,
        ))
        .await?;
    let known = known(&credential, &url, &outgoing)?;
    let mut body = body;
    let mut rpc = None;
    if let Some(payload) = payload {
        if payload["method"].is_string() {
            rpc = payload.get("id").cloned();
        }
        announce(
            payload.clone(),
            &incoming,
            &known,
            &mut watch,
            &mut resources,
        )
        .await?;
        if let Some(changed) = watch.wait(resources.authority.outgoing(payload)).await? {
            body = serde_json::to_vec(&changed).map_err(|_| invalid())?;
        }
    }
    let host = url.host_str().ok_or_else(invalid)?;
    let client = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .http1_only()
        .connect_timeout(Duration::from_secs(10))
        .timeout(EXCHANGE)
        .resolve_to_addrs(host, &addresses)
        .build()
        .map_err(|_| upstream())?;
    let back = Back {
        client: client.clone(),
        url: url.clone(),
        headers: outgoing.clone(),
        rpc,
    };
    let request = client
        .request(method.clone(), url)
        .headers(outgoing)
        .body(body);
    let authority = credential.authority.clone();
    let result = watch
        .wait(async {
            request.watched().send().await.map_err(|failed| {
                // Nobody there: nothing went out.
                if failed.is_connect() {
                    error(StatusCode::BAD_GATEWAY)
                } else {
                    broken(&*authority, StatusCode::BAD_GATEWAY)
                }
            })
        })
        .await?;
    response(
        method,
        result,
        watch,
        resources,
        known,
        state,
        credential.scope,
        back,
    )
    .await
}

/// Why the service refused, in its own words: a JSON-RPC error, an error of its HTTP side or a tool's answer.
async fn refusal(
    response: &mut reqwest::Response,
    watch: &mut Watch,
    known: &[String],
) -> Option<String> {
    let mut bytes = Vec::new();
    while let Some(chunk) = watch
        .wait(async { response.chunk().await.map_err(|_| upstream()) })
        .await
        .ok()?
    {
        bytes.extend_from_slice(&chunk);
        if bytes.len() > 64 * 1024 {
            return None;
        }
    }
    let value = frames::inspect(&bytes, known).ok()?;
    let text = value["error"]["message"]
        .as_str()
        .or_else(|| value["result"]["content"][0]["text"].as_str())?
        .trim();
    (!text.is_empty()).then(|| text.chars().take(600).collect())
}

#[allow(clippy::too_many_arguments)]
async fn response(
    method: Method,
    mut upstream_response: reqwest::Response,
    mut watch: Watch,
    mut resources: Resources,
    mut known: Vec<String>,
    state: sessions::Shared,
    scope: sessions::Scope,
    back: Back,
) -> Result<Response<Body>, ApiError> {
    let status = upstream_response.status();
    if status.is_redirection() {
        return Err(upstream());
    }
    if [StatusCode::BAD_REQUEST, StatusCode::FORBIDDEN].contains(&status) {
        let told = if resources.authority.tells_why() {
            refusal(&mut upstream_response, &mut watch, &known)
                .await
                .map(|words| format!("Der Dienst hat abgelehnt: {words}"))
        } else if resources.authority.unanswered().is_some()
            && let Some(rpc) = &back.rpc
            && let Some(words) = refusal(&mut upstream_response, &mut watch, &known).await
        {
            let answer = framed(
                rpc,
                serde_json::json!({"result":{"isError":true,"content":[{"type":"text","text":words}]}}),
            );
            // A run reads the words only after the same receipt as for an isError answer.
            let saved = watch.wait(resources.authority.accept(answer)).await;
            matches!(saved, Ok(true)).then_some(words)
        } else {
            None
        };
        return Err(crate::api::carried(
            status,
            &told.unwrap_or_default(),
            UNAVAILABLE,
        ));
    }
    if status.is_client_error() || status.is_server_error() {
        return Err(error(match status {
            StatusCode::UNAUTHORIZED => StatusCode::FORBIDDEN,
            StatusCode::NOT_FOUND => StatusCode::CONFLICT,
            _ => status,
        }));
    }
    let incoming = upstream_response.headers();
    if single(incoming, "content-encoding", StatusCode::BAD_GATEWAY)?
        .is_some_and(|s| !s.eq_ignore_ascii_case("identity"))
    {
        return Err(upstream());
    }
    let mut outgoing = HeaderMap::new();
    outgoing.insert("cache-control", HeaderValue::from_static("no-store"));
    for name in ["mcp-protocol-version", "mcp-session-id"] {
        if let Some(value) = single(incoming, name, StatusCode::BAD_GATEWAY)? {
            if frames::reflected(value.as_bytes(), &known) {
                return Err(upstream());
            }
            let public = if name == "mcp-session-id" {
                let alias = sessions::bind(&state, &scope, value, false)?;
                known.push(value.to_owned());
                alias
            } else {
                value.to_owned()
            };
            outgoing.insert(
                HeaderName::from_static(name),
                HeaderValue::from_str(&public).map_err(|_| upstream())?,
            );
        }
    }
    if method == Method::DELETE && status.is_success() {
        sessions::remove_scope(&state, &scope);
        outgoing.remove("mcp-session-id");
    }
    let media = single(incoming, "content-type", StatusCode::BAD_GATEWAY)?
        .unwrap_or("")
        .split(';')
        .next()
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    let empty = [StatusCode::ACCEPTED, StatusCode::NO_CONTENT].contains(&status)
        || method == Method::DELETE && media.is_empty();
    let limit = resources.authority.limit();
    let body = if !empty && media == "text/event-stream" {
        outgoing.insert(
            "content-type",
            HeaderValue::from_static("text/event-stream"),
        );
        let (send, receive) = tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(1);
        tokio::spawn(async move {
            let mut answered = false;
            // Receiver closure cancels socket I/O even when the upstream is silent.
            let ran = async {
                let mut events = frames::Events::within(limit);
                loop {
                    let chunk = tokio::select! {
                        _ = send.closed() => return Ok::<(), ApiError>(()),
                        value = watch.wait(async { upstream_response.chunk().await.map_err(|_| upstream()) }) => value?,
                    };
                    let ended = chunk.is_none();
                    for lines in events.push(chunk.as_deref().unwrap_or_default(), ended)? {
                        let (mut event, value) = frames::event(lines, &known, |id| sessions::bind(&state, &scope, id, true))?;
                        let mut over = false;
                        let mut last = false;
                        if let Some(value) = value {
                            let request = value["method"].is_string() && value.get("id").is_some();
                            last = !request && back.rpc.is_some() && value.get("id") == back.rpc.as_ref();
                            match watch.wait(resources.authority.pass(value)).await? {
                                Passed::On => {}
                                Passed::Withheld => continue,
                                Passed::Answer(message) => {
                                    back.post(&message).await;
                                    continue;
                                }
                                Passed::End(outcome) => {
                                    // A stream without a request of the client has nothing to answer.
                                    let Some(rpc) = &back.rpc else { continue };
                                    event = format!("event: message\ndata: {}\n\n", framed(rpc, outcome)).into_bytes();
                                    if request {
                                        back.post(&serde_json::json!({"jsonrpc":"2.0","method":"notifications/cancelled",
                                            "params":{"requestId":rpc,"reason":"not answered"}})).await;
                                    }
                                    over = true;
                                }
                            }
                        }
                        watch.wait(async { send.send(Ok(Bytes::from(event))).await.map_err(|_| invalid()) }).await?;
                        answered |= last;
                        if over { return Ok(()); }
                    }
                    if ended { return Ok(()); }
                }
            }.await;
            // A broken line (502) the client may take up again. Where Lumen ended the exchange no answer can come any
            // more, and the client would wait for it until its own time is over.
            if let Err(ended) = ran
                && ended.0 != StatusCode::BAD_GATEWAY
                && !answered
                && let (Some(rpc), Some(text)) = (&back.rpc, resources.authority.unanswered())
            {
                let outcome = serde_json::json!({"result":{"content":[{"type":"text","text":text}],"isError":true}});
                let event = format!("event: message\ndata: {}\n\n", framed(rpc, outcome));
                let _ = send.send(Ok(Bytes::from(event))).await;
            }
            resources.finish().await;
        });
        Body::from_stream(tokio_stream::wrappers::ReceiverStream::new(receive))
    } else {
        if !empty && media != "application/json" {
            return Err(upstream());
        }
        let mut bytes = Vec::new();
        let authority = resources.authority.clone();
        while let Some(chunk) = watch
            .wait(async {
                let chunk = upstream_response.chunk().await;
                chunk.map_err(|_| broken(&*authority, StatusCode::BAD_GATEWAY))
            })
            .await?
        {
            if bytes.len() + chunk.len() > limit {
                return Err(upstream());
            }
            bytes.extend_from_slice(&chunk);
        }
        if empty {
            if !bytes.is_empty() {
                return Err(upstream());
            }
        } else {
            let value = frames::inspect_within(&bytes, &known, limit)?;
            match watch.wait(resources.authority.pass(value)).await? {
                Passed::On => {}
                Passed::End(outcome) => {
                    let rpc = back.rpc.as_ref().ok_or_else(upstream)?;
                    bytes = framed(rpc, outcome).to_string().into_bytes();
                }
                Passed::Withheld | Passed::Answer(_) => return Err(upstream()),
            }
            outgoing.insert("content-type", HeaderValue::from_static("application/json"));
        }
        resources.finish().await;
        Body::from(bytes)
    };
    let mut result = Response::new(body);
    *result.status_mut() = status;
    *result.headers_mut() = outgoing;
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    #[derive(Default)]
    struct Check {
        revoked: AtomicBool,
        accepted: AtomicUsize,
        finished: AtomicUsize,
        sent: bool,
    }
    impl Authority for Check {
        fn check(&self) -> BoxFuture<'_, Result<(), ApiError>> {
            Box::pin(async {
                if self.revoked.load(Ordering::SeqCst) {
                    Err(error(StatusCode::FORBIDDEN))
                } else {
                    Ok(())
                }
            })
        }
        fn start(&self, _: Value) -> BoxFuture<'_, Result<(), ApiError>> {
            Box::pin(async { Ok(()) })
        }
        fn accept(&self, _: Value) -> BoxFuture<'_, Result<bool, ApiError>> {
            Box::pin(async {
                self.accepted.fetch_add(1, Ordering::SeqCst);
                Ok(false)
            })
        }
        fn finish(&self) -> BoxFuture<'_, ()> {
            Box::pin(async {
                self.finished.fetch_add(1, Ordering::SeqCst);
            })
        }
        fn unanswered(&self) -> Option<&'static str> {
            self.sent.then_some("unclear")
        }
    }
    fn back() -> Back {
        Back {
            client: reqwest::Client::new(),
            url: "http://127.0.0.1:9/".parse().unwrap(),
            headers: HeaderMap::new(),
            rpc: None,
        }
    }
    fn scope() -> sessions::Scope {
        sessions::Scope {
            grant: "grant".into(),
            task: "task".into(),
        }
    }
    fn resources(state: &sessions::Shared, check: Arc<Check>) -> Resources {
        Resources {
            _active: sessions::enter(state, &scope()).unwrap_or_else(|_| panic!("active")),
            authority: check,
            finish: true,
        }
    }
    fn credential() -> Credential {
        Credential {
            url: "https://test.example/mcp".into(),
            origin: "https://test.example".into(),
            plaintext: false,
            headers: HeaderMap::from_iter([(
                HeaderName::from_static("authorization"),
                HeaderValue::from_static("Bearer secret-token"),
            )]),
            secrets: vec!["secret-token".into()],
            scope: scope(),
            authority: Arc::new(Check::default()),
            program: None,
        }
    }
    async fn upstream_response(
        raw: Vec<u8>,
        keep_open: bool,
    ) -> (reqwest::Response, tokio::task::JoinHandle<()>) {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let task = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut request = [0; 4096];
            let mut received = Vec::new();
            while !received.windows(4).any(|v| v == b"\r\n\r\n") {
                let count = stream.read(&mut request).await.unwrap();
                assert!(count > 0 && received.len() + count <= 4096);
                received.extend_from_slice(&request[..count]);
            }
            stream.write_all(&raw).await.unwrap();
            if keep_open {
                let _ = stream.read(&mut request).await;
            }
        });
        let result = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .resolve("mcp-unit.test", addr)
            .build()
            .unwrap()
            .get(format!("http://mcp-unit.test:{}", addr.port()))
            .send()
            .await
            .unwrap();
        (result, task)
    }
    fn wire(status: &str, headers: &str, body: &str) -> Vec<u8> {
        format!(
            "HTTP/1.1 {status}\r\nContent-Length: {}\r\n{headers}\r\n{body}",
            body.len()
        )
        .into_bytes()
    }
    async fn bytes(response: Response<Body>) -> Vec<u8> {
        axum::body::to_bytes(response.into_body(), frames::LIMIT * 2)
            .await
            .unwrap()
            .to_vec()
    }
    #[test]
    fn incoming_headers_are_unique_scoped_and_cannot_override_transport() {
        let credential = credential();
        let state = sessions::Shared::default();
        let alias = sessions::bind(&state, &scope(), "upstream-session", false)
            .unwrap_or_else(|_| panic!("session"));
        let mut input = HeaderMap::new();
        input.insert("authorization", HeaderValue::from_static("stolen"));
        input.insert("cookie", HeaderValue::from_static("private"));
        input.insert("host", HeaderValue::from_static("attacker"));
        input.insert("mcp-session-id", HeaderValue::from_str(&alias).unwrap());
        let filtered = headers(&input, &credential, &state).unwrap_or_else(|_| panic!("headers"));
        assert_eq!(filtered["authorization"], "Bearer secret-token");
        assert_eq!(filtered["mcp-session-id"], "upstream-session");
        assert!(!filtered.contains_key("cookie") && !filtered.contains_key("host"));
        input.append("mcp-session-id", HeaderValue::from_str(&alias).unwrap());
        assert!(headers(&input, &credential, &state).is_err());
        input.remove("mcp-session-id");
        input.insert("content-encoding", HeaderValue::from_static("gzip"));
        assert!(headers(&input, &credential, &state).is_err());
        let mut credential = credential;
        credential
            .headers
            .insert("cookie", HeaderValue::from_static("configured=secret"));
        assert_eq!(
            headers(&HeaderMap::new(), &credential, &state)
                .unwrap_or_else(|_| panic!("configured cookie"))["cookie"],
            "configured=secret"
        );
        credential
            .headers
            .insert("origin", HeaderValue::from_static("no"));
        assert!(headers(&HeaderMap::new(), &credential, &state).is_err());
    }
    #[tokio::test]
    async fn read_bounds_json_session_masking_and_hidden_diagnostics() {
        let state = sessions::Shared::default();
        let check = Arc::new(Check::default());
        let (result, task) = upstream_response(
            wire(
                "200 OK",
                "Content-Type: application/json\r\nMcp-Session-Id: upstream-secret\r\n",
                "{\"result\":1}",
            ),
            false,
        )
        .await;
        let result = response(
            Method::POST,
            result,
            Watch::new(check.clone()),
            resources(&state, check.clone()),
            vec![],
            state.clone(),
            scope(),
            back(),
        )
        .await
        .unwrap_or_else(|_| panic!("response"));
        let alias = result.headers()["mcp-session-id"]
            .to_str()
            .unwrap()
            .to_owned();
        assert_ne!(alias, "upstream-secret");
        assert_eq!(
            sessions::resolve(&state, &scope(), &alias, false).unwrap_or_default(),
            "upstream-secret"
        );
        assert_eq!(bytes(result).await, br#"{"result":1}"#);
        assert_eq!(check.accepted.load(Ordering::SeqCst), 1);
        assert_eq!(check.finished.load(Ordering::SeqCst), 1);
        task.await.unwrap();
        for (status, headers, body, expected) in [
            (
                "302 Found",
                "Location: https://secret-token.example/\r\n",
                "",
                StatusCode::BAD_GATEWAY,
            ),
            (
                "401 Unauthorized",
                "Content-Type: text/plain\r\n",
                "secret-token",
                StatusCode::FORBIDDEN,
            ),
            (
                "404 Not Found",
                "Content-Type: text/plain\r\n",
                "secret-token",
                StatusCode::CONFLICT,
            ),
            (
                "200 OK",
                "Content-Type: application/json\r\n",
                "{\"token\":\"secret-token\"}",
                StatusCode::BAD_GATEWAY,
            ),
            (
                "200 OK",
                "Content-Type: application/json\r\n",
                "{\"x\":1,\"x\":2}",
                StatusCode::BAD_GATEWAY,
            ),
            (
                "200 OK",
                "Content-Type: application/json\r\nContent-Type: application/json\r\n",
                "{}",
                StatusCode::BAD_GATEWAY,
            ),
            (
                "200 OK",
                "Content-Encoding: gzip\r\nContent-Type: application/json\r\n",
                "{}",
                StatusCode::BAD_GATEWAY,
            ),
            ("202 Accepted", "", "not empty", StatusCode::BAD_GATEWAY),
            (
                "200 OK",
                "Mcp-Session-Id: secret-token\r\nContent-Type: application/json\r\n",
                "{}",
                StatusCode::BAD_GATEWAY,
            ),
            (
                "200 OK",
                "Mcp-Session-Id: secret\r\nContent-Type: application/json\r\n",
                "{\"x\":\"secret\"}",
                StatusCode::BAD_GATEWAY,
            ),
        ] {
            let (result, task) = upstream_response(wire(status, headers, body), false).await;
            let result = response(
                Method::POST,
                result,
                Watch::new(check.clone()),
                resources(&state, check.clone()),
                vec!["secret-token".into()],
                state.clone(),
                scope(),
                back(),
            )
            .await;
            assert_eq!(
                result.err().map(|e| e.0),
                Some(expected),
                "{status} {headers}"
            );
            task.await.unwrap();
        }
        let mut watch = Watch::new(check);
        assert_eq!(
            read(Body::from(vec![0; frames::LIMIT + 1]), &mut watch)
                .await
                .err()
                .map(|e| e.0),
            Some(StatusCode::PAYLOAD_TOO_LARGE)
        );
    }
    #[tokio::test]
    async fn sse_suppresses_unsafe_frames_and_closes_idle_socket_on_disconnect() {
        let state = sessions::Shared::default();
        let check = Arc::new(Check::default());
        let body =
            "id: resume\r\ndata: {\"ok\":true}\r\n\r\ndata: {\"token\":\"secret-token\"}\n\n";
        let (result, task) = upstream_response(
            wire("200 OK", "Content-Type: text/event-stream\r\n", body),
            false,
        )
        .await;
        let result = response(
            Method::GET,
            result,
            Watch::new(check.clone()),
            resources(&state, check.clone()),
            vec!["secret-token".into()],
            state.clone(),
            scope(),
            back(),
        )
        .await
        .unwrap_or_else(|_| panic!("sse"));
        let result = String::from_utf8(bytes(result).await).unwrap();
        assert!(
            result.contains("data: {\"ok\":true}")
                && !result.contains("secret-token")
                && !result.contains("resume")
        );
        assert_eq!(check.accepted.load(Ordering::SeqCst), 1);
        task.await.unwrap();
        let (result, task) = upstream_response(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n".to_vec(), true).await;
        let result = response(
            Method::GET,
            result,
            Watch::new(check.clone()),
            resources(&state, check.clone()),
            vec![],
            state.clone(),
            scope(),
            back(),
        )
        .await
        .unwrap_or_else(|_| panic!("sse"));
        drop(result);
        tokio::time::timeout(Duration::from_secs(2), task)
            .await
            .unwrap()
            .unwrap();
    }
    #[tokio::test]
    async fn a_call_that_went_out_hears_at_once_that_no_answer_comes() {
        let state = sessions::Shared::default();
        for (sent, answer) in [(true, ""), (false, ""), (true, "{\"id\":7,\"result\":{}}")] {
            let check = Arc::new(Check {
                sent,
                ..Default::default()
            });
            let mut raw = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n".to_vec();
            if !answer.is_empty() {
                let event = format!("data: {answer}\n\n");
                raw.extend_from_slice(format!("{:x}\r\n{event}\r\n", event.len()).as_bytes());
            }
            let (result, task) = upstream_response(raw, true).await;
            let result = response(
                Method::POST,
                result,
                Watch::new(check.clone()),
                resources(&state, check.clone()),
                vec![],
                state.clone(),
                scope(),
                Back {
                    rpc: Some(7.into()),
                    ..back()
                },
            )
            .await
            .unwrap_or_else(|_| panic!("sse"));
            let mut stream = result.into_body().into_data_stream();
            let mut text = String::new();
            if !answer.is_empty() {
                // The answer is through before the connection goes.
                text += std::str::from_utf8(&stream.next().await.unwrap().unwrap()).unwrap();
            }
            check.revoked.store(true, Ordering::SeqCst);
            while let Some(part) = stream.next().await {
                text += std::str::from_utf8(&part.unwrap()).unwrap();
            }
            assert_eq!(
                text.contains("unclear"),
                sent && answer.is_empty(),
                "{text}"
            );
            assert_eq!(
                text.matches("\"id\":7").count(),
                usize::from(sent),
                "{text}"
            );
            task.await.unwrap();
        }
    }
    #[tokio::test]
    async fn revocation_deadline_and_backpressure_finish_receipts() {
        let state = sessions::Shared::default();
        let check = Arc::new(Check::default());
        let (result, task) = upstream_response(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n".to_vec(), true).await;
        let result = response(
            Method::GET,
            result,
            Watch::new(check.clone()),
            resources(&state, check.clone()),
            vec![],
            state.clone(),
            scope(),
            back(),
        )
        .await
        .unwrap_or_else(|_| panic!("sse"));
        check.revoked.store(true, Ordering::SeqCst);
        assert!(bytes(result).await.is_empty());
        tokio::time::timeout(Duration::from_secs(2), task)
            .await
            .unwrap()
            .unwrap();
        assert_eq!(check.finished.load(Ordering::SeqCst), 1);
        check.revoked.store(false, Ordering::SeqCst);
        let mut watch = Watch::new(check.clone());
        watch.deadline = Instant::now() + Duration::from_millis(20);
        assert_eq!(
            watch
                .wait(std::future::pending::<Result<(), ApiError>>())
                .await
                .err()
                .map(|e| e.0),
            Some(StatusCode::GATEWAY_TIMEOUT)
        );
        let mut watch = Watch::new(check.clone());
        watch.next_check = Instant::now() + Duration::from_millis(20);
        let (send, _receive) = tokio::sync::mpsc::channel(1);
        send.send(1).await.unwrap();
        check.revoked.store(true, Ordering::SeqCst);
        assert_eq!(
            watch
                .wait(async { send.send(2).await.map_err(|_| invalid()) })
                .await
                .err()
                .map(|e| e.0),
            Some(StatusCode::FORBIDDEN)
        );
    }
}
