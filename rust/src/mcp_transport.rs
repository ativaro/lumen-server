//! One bounded Streamable HTTP exchange. Authority and durable receipts belong to the caller.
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

pub(crate) trait Authority: Send + Sync + 'static {
    fn check(&self) -> BoxFuture<'_, Result<(), ApiError>>;
    /// Whatever the client sends that is no tool call (`resources/read`, `prompts/get`, a notification, an answer
    /// without a method, named ""): its parameters are text to the service too.
    fn message(&self, _method: &str) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async { Ok(()) })
    }
    fn start(&self, request: Value) -> BoxFuture<'_, Result<(), ApiError>>;
    fn accept(&self, response: Value) -> BoxFuture<'_, Result<(), ApiError>>;
    fn finish(&self) -> BoxFuture<'_, ()>;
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

fn error(status: StatusCode) -> ApiError {
    ApiError(
        status,
        "Lumen MCP-Verbindung nicht verfügbar oder nicht mehr freigegeben.",
    )
}
fn upstream() -> ApiError {
    error(StatusCode::BAD_GATEWAY)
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
        if now >= self.deadline {
            return Err(error(StatusCode::GATEWAY_TIMEOUT));
        }
        if now >= self.next_check {
            let limit = self.deadline.min(now + Duration::from_secs(5));
            tokio::time::timeout_at(limit, self.authority.check())
                .await
                .map_err(|_| error(StatusCode::GATEWAY_TIMEOUT))?
                .map_err(|e| {
                    error(match e.0.as_u16() {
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
    known.push(credential.url.clone());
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
    if url.path() != "/" && !url.path().is_empty() {
        known.push(url.path().to_owned());
    }
    if let Some(value) = url.query() {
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
        if result.len() + chunk.len() > frames::LIMIT {
            return Err(error(StatusCode::PAYLOAD_TOO_LARGE));
        }
        result.extend_from_slice(&chunk);
    }
    Ok(result)
}

/// A call of a tool starts its receipt: the (percent-encoded) header only mirrors the body, so the
/// tool that is checked and recorded is the one that is sent.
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
        || single(incoming, "mcp-name", StatusCode::BAD_REQUEST)?.is_some_and(|mirrored| {
            percent_encoding::percent_decode_str(mirrored)
                .decode_utf8()
                .map_or(true, |mirrored| mirrored != name)
        })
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
    let message = if program.connected() {
        announce(payload.clone(), incoming, &[], &mut watch, &mut resources).await?;
        watch.wait(async { Ok(program.ask(payload).await) }).await?
    } else {
        // Nothing is sent and no receipt begins.
        program.absent(&payload)
    };
    let bytes = serde_json::to_vec(&message).map_err(|_| upstream())?;
    if bytes.len() > frames::LIMIT {
        return Err(upstream());
    }
    let value = frames::inspect(&bytes, &[])?;
    watch.wait(resources.authority.accept(value)).await?;
    resources.finish().await;
    let mut result = Response::new(Body::from(bytes));
    let headers = result.headers_mut();
    headers.insert("cache-control", HeaderValue::from_static("no-store"));
    headers.insert("content-type", HeaderValue::from_static("application/json"));
    Ok(result)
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
        Some(frames::json(&body).map_err(|_| invalid())?)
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
    if let Some(payload) = payload {
        announce(payload, &incoming, &known, &mut watch, &mut resources).await?;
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
    let request = client
        .request(method.clone(), url)
        .headers(outgoing)
        .body(body);
    let result = watch
        .wait(async { request.send().await.map_err(|_| upstream()) })
        .await?;
    response(
        method,
        result,
        watch,
        resources,
        known,
        state,
        credential.scope,
    )
    .await
}

async fn response(
    method: Method,
    mut upstream_response: reqwest::Response,
    mut watch: Watch,
    mut resources: Resources,
    mut known: Vec<String>,
    state: sessions::Shared,
    scope: sessions::Scope,
) -> Result<Response<Body>, ApiError> {
    let status = upstream_response.status();
    if status.is_redirection() {
        return Err(upstream());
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
    let body = if !empty && media == "text/event-stream" {
        outgoing.insert(
            "content-type",
            HeaderValue::from_static("text/event-stream"),
        );
        let (send, receive) = tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(1);
        tokio::spawn(async move {
            // Receiver closure cancels socket I/O even when the upstream is silent.
            let _ = async {
                let mut events = frames::Events::default();
                loop {
                    let chunk = tokio::select! {
                        _ = send.closed() => return Ok::<(), ApiError>(()),
                        value = watch.wait(async { upstream_response.chunk().await.map_err(|_| upstream()) }) => value?,
                    };
                    let ended = chunk.is_none();
                    for lines in events.push(chunk.as_deref().unwrap_or_default(), ended)? {
                        let (event, value) = frames::event(lines, &known, |id| sessions::bind(&state, &scope, id, true))?;
                        if let Some(value) = value { watch.wait(resources.authority.accept(value)).await?; }
                        watch.wait(async { send.send(Ok(Bytes::from(event))).await.map_err(|_| invalid()) }).await?;
                    }
                    if ended { return Ok(()); }
                }
            }.await;
            resources.finish().await;
        });
        Body::from_stream(tokio_stream::wrappers::ReceiverStream::new(receive))
    } else {
        if !empty && media != "application/json" {
            return Err(upstream());
        }
        let mut bytes = Vec::new();
        while let Some(chunk) = watch
            .wait(async { upstream_response.chunk().await.map_err(|_| upstream()) })
            .await?
        {
            if bytes.len() + chunk.len() > frames::LIMIT {
                return Err(upstream());
            }
            bytes.extend_from_slice(&chunk);
        }
        if empty {
            if !bytes.is_empty() {
                return Err(upstream());
            }
        } else {
            let value = frames::inspect(&bytes, &known)?;
            watch.wait(resources.authority.accept(value)).await?;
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
        fn accept(&self, _: Value) -> BoxFuture<'_, Result<(), ApiError>> {
            Box::pin(async {
                self.accepted.fetch_add(1, Ordering::SeqCst);
                Ok(())
            })
        }
        fn finish(&self) -> BoxFuture<'_, ()> {
            Box::pin(async {
                self.finished.fetch_add(1, Ordering::SeqCst);
            })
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
