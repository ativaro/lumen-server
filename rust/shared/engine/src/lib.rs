//! Lumen's control of the OpenCode engine (`opencode serve`): the loopback client, the reaping of
//! an engine process and the reply loop of one prompt. One implementation for the desktop's
//! `lumen-service` and the server, which keeps a pinned copy in `rust/shared/engine`.
//!
//! Profiles, sandboxing, session policy and tenancy stay with each side; this crate only speaks to
//! an engine that is already running.
use percent_encoding::{AsciiSet, NON_ALPHANUMERIC, utf8_percent_encode};
pub use reqwest::{Method, StatusCode};
use serde_json::{Value, json};
use std::time::Duration;
use tokio::process::Child;

pub mod frames;
pub mod python;
mod response;
mod v2;
pub use response::{Observer, answers, asked_at, provider_error, provider_words, response};
pub use v2::{SessionSnapshot, TRANSFER_LIMIT, V2_VERSION};

/// The OpenCode release this code is written against.
pub const VERSION: &str = "1.18.34";
/// The plugin both sides load into every engine: guidance for a compaction.
pub const PLUGIN: &str = include_str!("lumen-continuity.mjs");
pub const PLUGIN_V2: &str = include_str!("lumen-continuity-v2.mjs");

/// A failure with its HTTP status and a fixed user-facing text; never an engine or provider body.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Error(pub StatusCode, pub &'static str);

pub const FAILED: Error = Error(
    StatusCode::BAD_GATEWAY,
    "Modelle nicht verfügbar. Engine und Anbindung in Einstellungen prüfen.",
);
pub const TIMEOUT: Error = Error(
    StatusCode::GATEWAY_TIMEOUT,
    "Zeitlimit für die Modellantwort erreicht.",
);

/// One answer of the engine as it came, for callers that show the engine's own refusal or judge the
/// answer themselves.
#[derive(Debug, PartialEq, Eq)]
pub struct Answer {
    /// What was asked, without the engine's address and the `directory` parameter.
    pub path: String,
    pub status: StatusCode,
    pub content_type: String,
    pub body: Vec<u8>,
}

impl Answer {
    /// The JSON of a successful answer, `null` for an empty one; anything else is a failure.
    pub fn json(&self) -> Result<Value, Error> {
        if !self.status.is_success() {
            Err(FAILED)
        } else if self.body.is_empty() {
            Ok(Value::Null)
        } else {
            serde_json::from_slice(&self.body).map_err(|_| FAILED)
        }
    }
}

/// An id as one path segment; `_` and `-` stay as the engine writes them.
fn segment(id: &str) -> impl std::fmt::Display + '_ {
    const SEGMENT: &AsciiSet = &NON_ALPHANUMERIC.remove(b'_').remove(b'-');
    utf8_percent_encode(id, SEGMENT)
}

/// The connection to one running engine: loopback only, Basic authentication, no proxy, no
/// redirects and no automatic retries, so no request is ever sent twice.
pub struct Client {
    url: String,
    password: String,
    client: reqwest::Client,
    directory: Option<String>,
    limit: usize,
    history_limit: Option<usize>,
    page: Option<u32>,
    v2: bool,
}

impl Client {
    /// An engine at `http://127.0.0.1:<port>`; anything else is refused before a request is made.
    pub fn attached(url: &str, password: &str) -> Result<Self, Error> {
        let parsed = reqwest::Url::parse(url).map_err(|_| FAILED)?;
        if parsed.scheme() != "http"
            || parsed.host_str() != Some("127.0.0.1")
            || parsed.port().is_none()
            || !parsed.username().is_empty()
            || parsed.password().is_some()
            || parsed.query().is_some()
            || parsed.fragment().is_some()
            || parsed.path() != "/"
            || password.is_empty()
            || password.len() > 256
        {
            return Err(FAILED);
        }
        Ok(Self {
            url: url.trim_end_matches('/').into(),
            password: password.into(),
            client: reqwest::Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .retry(reqwest::retry::never())
                .connect_timeout(Duration::from_secs(2))
                .build()
                .map_err(|_| FAILED)?,
            directory: None,
            limit: 2 * 1024 * 1024,
            history_limit: None,
            page: None,
            v2: false,
        })
    }

    /// Every request names this project directory (`?directory=`), as one engine may serve several.
    pub fn directory(mut self, path: &str) -> Self {
        self.directory = Some(path.into());
        self
    }

    /// The largest response body accepted; 2 MiB unless set.
    pub fn limit(mut self, bytes: usize) -> Self {
        self.limit = bytes;
        self
    }

    /// Message polls of the reply loop read only the newest `messages` of a session.
    pub fn page(mut self, messages: u32) -> Self {
        self.page = Some(messages);
        self
    }

    pub fn url(&self) -> &str {
        &self.url
    }

    pub fn password(&self) -> &str {
        &self.password
    }

    fn address(&self, path: &str) -> String {
        let mut address = format!("{}{path}", self.url);
        if let Some(directory) = &self.directory {
            address.push(if path.contains('?') { '&' } else { '?' });
            address.push_str("directory=");
            address.extend(utf8_percent_encode(directory, NON_ALPHANUMERIC));
        }
        address
    }

    /// Every call below goes through here; no method and path of a caller's own reach it from
    /// outside the crate (`setup_call` is the one exception).
    pub(crate) async fn wire(
        &self,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> Result<Answer, Error> {
        let bytes = body
            .as_ref()
            .map(serde_json::to_vec)
            .transpose()
            .map_err(|_| FAILED)?;
        self.exchange_bytes(method, path, bytes, self.limit).await
    }

    async fn exchange_bytes(
        &self,
        method: Method,
        path: &str,
        body: Option<Vec<u8>>,
        limit: usize,
    ) -> Result<Answer, Error> {
        let mut request = self
            .client
            .request(method, self.address(path))
            .basic_auth("opencode", Some(&self.password))
            .timeout(Duration::from_secs(20));
        if let Some(body) = body {
            request = request
                .header("Content-Type", "application/json")
                .body(body);
        }
        let mut response = request.send().await.map_err(|_| FAILED)?;
        let status = response.status();
        let content_type = response
            .headers()
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .unwrap_or_default()
            .to_owned();
        let mut data = Vec::new();
        while let Some(chunk) = response.chunk().await.map_err(|_| FAILED)? {
            if data.len() + chunk.len() > limit {
                return Err(FAILED);
            }
            data.extend_from_slice(&chunk);
        }
        Ok(Answer {
            path: path.into(),
            status,
            content_type,
            body: data,
        })
    }

    /// A route the caller names itself. The one exception until the desktop's setup and settings
    /// views have calls of their own: they send theirs through `lumen-service`'s allow list.
    pub async fn setup_call(
        &self,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> Result<Answer, Error> {
        self.request(method, path, body).await
    }

    pub(crate) async fn request(
        &self,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> Result<Answer, Error> {
        if self.v2 {
            self.v2_request(method, path, body).await
        } else {
            self.wire(method, path, body).await
        }
    }

    async fn get(&self, path: &str) -> Result<Answer, Error> {
        self.request(Method::GET, path, None).await
    }

    async fn post(&self, path: &str, body: Value) -> Result<Answer, Error> {
        self.request(Method::POST, path, Some(body)).await
    }

    /// The newest `limit` conversations.
    pub async fn sessions(&self, limit: u32) -> Result<Answer, Error> {
        self.get(&format!("/session?limit={limit}")).await
    }

    pub async fn create_session(&self, row: Value) -> Result<Answer, Error> {
        self.post("/session", row).await
    }

    pub async fn session(&self, id: &str) -> Result<Answer, Error> {
        self.get(&format!("/session/{}", segment(id))).await
    }

    /// The session as the engine's newer interface tells it, with its token counters.
    pub async fn session_usage(&self, id: &str) -> Result<Answer, Error> {
        self.get(&format!("/api/session/{}", segment(id))).await
    }

    pub async fn abort_session(&self, id: &str) -> Result<Answer, Error> {
        self.post(&format!("/session/{}/abort", segment(id)), json!({}))
            .await
    }

    pub async fn delete_session(&self, id: &str) -> Result<Answer, Error> {
        let path = format!("/session/{}", segment(id));
        self.request(Method::DELETE, &path, None).await
    }

    /// What every session that is not idle is doing.
    pub async fn session_status(&self) -> Result<Answer, Error> {
        self.get("/session/status").await
    }

    /// One prompt: the engine accepts it and works on its own. `response` sends its prompt with
    /// it; a further one to a busy session joins its run and is read before the next model step.
    pub async fn prompt(&self, session: &str, payload: Value) -> Result<Answer, Error> {
        self.post(
            &format!("/session/{}/prompt_async", segment(session)),
            payload,
        )
        .await
    }

    /// The messages of a session, only the newest `limit` of them if given.
    pub async fn messages(&self, session: &str, limit: Option<u32>) -> Result<Answer, Error> {
        let mut path = format!("/session/{}/message", segment(session));
        if let Some(limit) = limit {
            path += &format!("?limit={limit}");
        }
        self.get(&path).await
    }

    /// Writes one part of a stored message anew.
    pub async fn replace_part(
        &self,
        session: &str,
        message: &str,
        part: &str,
        body: Value,
    ) -> Result<Answer, Error> {
        let path = format!(
            "/session/{}/message/{}/part/{}",
            segment(session),
            segment(message),
            segment(part)
        );
        self.request(Method::PATCH, &path, Some(body)).await
    }

    /// The open permission requests.
    pub async fn permissions(&self) -> Result<Answer, Error> {
        self.get("/permission").await
    }

    /// Allows the one request, or rejects it.
    pub async fn reply_permission(&self, id: &str, allow: bool) -> Result<Answer, Error> {
        let reply = if allow { "once" } else { "reject" };
        let path = format!("/permission/{}/reply", segment(id));
        self.post(&path, json!({"reply": reply})).await
    }

    /// The open questions to the user.
    pub async fn questions(&self) -> Result<Answer, Error> {
        self.get("/question").await
    }

    pub async fn answer_question(&self, id: &str, answers: Value) -> Result<Answer, Error> {
        let path = format!("/question/{}/reply", segment(id));
        self.post(&path, json!({"answers": answers})).await
    }

    pub async fn reject_question(&self, id: &str) -> Result<Answer, Error> {
        let path = format!("/question/{}/reject", segment(id));
        self.post(&path, json!({})).await
    }

    /// The state of the MCP connections.
    pub async fn mcp(&self) -> Result<Answer, Error> {
        self.get("/mcp").await
    }

    pub async fn skills(&self) -> Result<Answer, Error> {
        self.get("/skill").await
    }

    /// Every provider the engine knows, and which are connected.
    pub async fn providers(&self) -> Result<Answer, Error> {
        self.get("/provider").await
    }

    /// The effective configuration.
    pub async fn config(&self) -> Result<Answer, Error> {
        self.get("/config").await
    }

    /// The providers in use, with their models.
    pub async fn config_providers(&self) -> Result<Answer, Error> {
        self.get("/config/providers").await
    }

    /// Whether the engine answers its health check within `limit`.
    pub async fn health(&self, limit: Duration) -> bool {
        let path = if self.v2 {
            "/api/info"
        } else {
            "/global/health"
        };
        tokio::time::timeout(limit, async {
            let Ok(value) = self
                .wire(Method::GET, path, None)
                .await
                .and_then(|a| a.json())
            else {
                return false;
            };
            if self.v2 {
                value["version"] == V2_VERSION
            } else {
                value["healthy"] == true
            }
        })
        .await
        .unwrap_or(false)
    }

    /// The engine's event stream, or `None` for an engine without one. It ends after 190 s; the
    /// reply loop reopens it, so this bounds one connection and never a reply.
    pub async fn events(&self) -> Result<Option<reqwest::Response>, Error> {
        let response = self
            .client
            .get(self.address(if self.v2 { "/api/event" } else { "/event" }))
            .basic_auth("opencode", Some(&self.password))
            .timeout(Duration::from_secs(190))
            .send()
            .await
            .map_err(|_| FAILED)?;
        if response.status() == StatusCode::NOT_FOUND {
            return Ok(None);
        }
        if !response.status().is_success()
            || !response
                .headers()
                .get("content-type")
                .and_then(|v| v.to_str().ok())
                .is_some_and(|v| v.split(';').next() == Some("text/event-stream"))
        {
            return Err(FAILED);
        }
        Ok(Some(response))
    }
}

/// Ends an engine process: TERM, five seconds to exit, then KILL. With `group` the signals go to
/// the process group the engine leads, so the tools and servers it started end with it.
pub async fn reap(child: &mut Child, group: bool) {
    let id = child
        .id()
        .and_then(|id| i32::try_from(id).ok())
        .and_then(rustix::process::Pid::from_raw);
    let signal = |signal| {
        if let Some(id) = id {
            let _ = if group {
                rustix::process::kill_process_group(id, signal)
            } else {
                rustix::process::kill_process(id, signal)
            };
        }
    };
    signal(rustix::process::Signal::TERM);
    let exited = matches!(
        tokio::time::timeout(Duration::from_secs(5), child.wait()).await,
        Ok(Ok(_))
    );
    // the group is signalled once more after its leader was reaped; a reused group ID
    // within that instant would be hit too. Waiting without reaping would close that gap.
    if group {
        signal(rustix::process::Signal::KILL);
    }
    if !exited {
        let _ = child.kill().await;
    }
}
