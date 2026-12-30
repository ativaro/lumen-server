//! MCP client for observed read-only tools, the house of „Lumen handelt“ and Lumen's apps (`service_client`).
//! Negotiation cannot retry or replay a tool call.
use crate::held::Watched as _;
use crate::{
    api::ApiError,
    mcp_frames as frames, mcp_sessions,
    mcp_transport::{self, Credential},
    tool_host::Relay,
};
use axum::{
    body::Body,
    http::{HeaderMap, HeaderValue, Method, StatusCode},
};
use futures_util::StreamExt;
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    time::{Duration, Instant},
};

const MODERN: &str = "2026-07-28";
const HANDSHAKE: [&str; 4] = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"];
pub(crate) fn unavailable() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Die ausgewählte MCP-Quelle konnte nicht vollständig gelesen werden.",
    )
}
/// A tool its service declares read-only: the MCP hint, and not destructive at the same time.
/// Without the hint a tool counts as changing.
pub(crate) fn read_only(tool: &Value) -> bool {
    tool["annotations"]["readOnlyHint"] == true && tool["annotations"]["destructiveHint"] != true
}
enum Failure {
    Transport(ApiError),
    Rpc(Value),
}
impl From<ApiError> for Failure {
    fn from(error: ApiError) -> Self {
        Self::Transport(error)
    }
}
impl Failure {
    fn public(self) -> ApiError {
        match self {
            Self::Transport(e) => e,
            Self::Rpc(_) => unavailable(),
        }
    }
}

/// How a message reaches the service.
enum Way {
    /// From this process, with the connection's own credential (`mcp_transport`).
    Direct(Box<Credential>, mcp_sessions::Shared),
    /// Through this server's relay with a run's ticket, which decides every exchange (`mcp_tasks::proxy`).
    Relay(Relay),
}

pub(crate) struct Client {
    way: Way,
    headers: HeaderMap,
    id: i64,
    modern: bool,
    protocol: String,
}
impl Client {
    pub fn new(credential: Credential, state: mcp_sessions::Shared) -> Self {
        Self::by(Way::Direct(Box::new(credential), state))
    }
    pub fn relayed(relay: Relay) -> Self {
        Self::by(Way::Relay(relay))
    }
    fn by(way: Way) -> Self {
        Self {
            way,
            headers: HeaderMap::new(),
            id: 0,
            modern: true,
            protocol: MODERN.into(),
        }
    }
    /// Whether a refusal says that the service or the relay no longer knows this session.
    pub fn session_gone(error: &ApiError) -> bool {
        error.0 == StatusCode::CONFLICT
            && [mcp_sessions::GONE, mcp_transport::UNAVAILABLE].contains(&error.1)
    }
    async fn exchange(
        &self,
        headers: HeaderMap,
        body: String,
    ) -> Result<axum::response::Response, ApiError> {
        let relay = match &self.way {
            Way::Direct(credential, state) => {
                return mcp_transport::relay(
                    Method::POST,
                    headers,
                    Body::from(body),
                    (**credential).clone(),
                    state.clone(),
                )
                .await;
            }
            Way::Relay(relay) => relay,
        };
        // Each exchange has its own time; the relay ends it first, with its own words.
        crate::tool_host::renew();
        let response = crate::code_preview::runtime_client()
            .post(&relay.url)
            .bearer_auth(&relay.token)
            .headers(headers)
            .header("accept", "application/json, text/event-stream")
            .timeout(mcp_transport::EXCHANGE + Duration::from_secs(10))
            .body(body)
            .watched()
            .send()
            .await
            .map_err(|_| unavailable())?;
        let status = response.status();
        if !status.is_success() {
            let told = response.bytes().await.map_err(|_| unavailable())?;
            let told: Value = serde_json::from_slice(&told).unwrap_or_default();
            return Err(crate::api::carried(
                status,
                told["detail"].as_str().unwrap_or_default(),
                unavailable().1,
            ));
        }
        Ok(axum::http::Response::from(response).map(Body::new))
    }
    async fn send(
        &mut self,
        method: &str,
        params: Value,
        notification: bool,
    ) -> Result<Value, Failure> {
        self.id += 1;
        let id = json!(self.id);
        self.send_as(id, method, params, notification).await
    }
    async fn send_as(
        &mut self,
        id: Value,
        method: &str,
        mut params: Value,
        notification: bool,
    ) -> Result<Value, Failure> {
        let mut headers = self.headers.clone();
        headers.insert("content-type", HeaderValue::from_static("application/json"));
        if !self.protocol.is_empty() {
            headers.insert(
                "mcp-protocol-version",
                HeaderValue::from_str(&self.protocol).map_err(|_| unavailable())?,
            );
        }
        if self.modern {
            params["_meta"] = json!({"io.modelcontextprotocol/protocolVersion":self.protocol,"io.modelcontextprotocol/clientInfo":{"name":"Lumen","version":"1.0"},"io.modelcontextprotocol/clientCapabilities":{}});
            headers.insert(
                "mcp-method",
                HeaderValue::from_str(method).map_err(|_| unavailable())?,
            );
            if let Some(name) = params["name"].as_str() {
                headers.insert(
                    "mcp-name",
                    HeaderValue::from_str(&frames::mirrored(name)).map_err(|_| unavailable())?,
                );
            }
        }
        let mut payload = json!({"jsonrpc":"2.0","method":method,"params":params});
        if !notification {
            payload["id"] = id.clone();
        }
        let response = self.exchange(headers, payload.to_string()).await?;
        if let Some(session) = response.headers().get("mcp-session-id")
            && !self.modern
        {
            self.headers.insert("mcp-session-id", session.clone());
        }
        let event = response
            .headers()
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .is_some_and(|v| v.starts_with("text/event-stream"));
        let limit = match &self.way {
            Way::Direct(credential, _) => credential.authority.limit(),
            Way::Relay(_) => frames::LIMIT,
        };
        let mut body = response.into_body().into_data_stream();
        let mut data = Vec::new();
        let mut events = frames::Events::within(limit);
        while let Some(chunk) = body.next().await {
            let chunk = chunk.map_err(|_| unavailable())?;
            if event {
                for lines in events.push(&chunk, false)? {
                    let (_, value) = frames::event(lines, &[], |id| Ok(id.to_owned()))?;
                    if let Some(value) = value {
                        if value.get("id") == Some(&id) {
                            return Self::result(value, &id);
                        }
                        if value.get("method").is_some() && value.get("id").is_some() {
                            return Err(unavailable().into());
                        }
                    }
                }
            } else {
                if data.len() + chunk.len() > limit {
                    return Err(unavailable().into());
                }
                data.extend_from_slice(&chunk);
            }
        }
        if notification && data.is_empty() {
            return Ok(Value::Null);
        }
        if event {
            return Err(unavailable().into());
        }
        Self::result(frames::json_within(&data, limit)?, &id)
    }
    fn result(value: Value, id: &Value) -> Result<Value, Failure> {
        if value["jsonrpc"] != "2.0"
            || value["id"] != *id
            || value.get("result").is_some() == value.get("error").is_some()
        {
            return Err(unavailable().into());
        }
        if let Some(error) = value.get("error") {
            if error["code"].as_i64().is_none() || !error["message"].is_string() {
                return Err(unavailable().into());
            }
            return Err(Failure::Rpc(error.clone()));
        }
        Ok(value["result"].clone())
    }
    /// Whether it speaks the newest protocol, which needs no handshake.
    pub fn modern(&self) -> bool {
        self.modern
    }
    pub async fn initialize(&mut self) -> Result<(), ApiError> {
        // Over the relay the handshake first. Only a service that fails it is asked whether it speaks the newer protocol
        // alone, so that one of the older kind hears nothing new; one that stayed silent is not waited for twice.
        if matches!(self.way, Way::Relay(_)) {
            let Err(refused) = self.handshake(HANDSHAKE[3]).await else {
                return Ok(());
            };
            if refused.0 == StatusCode::GATEWAY_TIMEOUT {
                return Err(refused);
            }
            (self.modern, self.protocol) = (true, MODERN.into());
            self.headers.clear();
            let modern = self
                .send("server/discover", json!({}), false)
                .await
                .is_ok_and(|value| {
                    value["capabilities"].is_object()
                        && value["supportedVersions"]
                            .as_array()
                            .is_some_and(|versions| versions.contains(&json!(MODERN)))
                });
            return if modern { Ok(()) } else { Err(refused) };
        }
        let discovered = self.send("server/discover", json!({}), false).await;
        let handshake = match discovered {
            Ok(value) => {
                let supported = value["supportedVersions"]
                    .as_array()
                    .ok_or_else(unavailable)?;
                if !value["capabilities"].is_object() {
                    return Err(unavailable());
                }
                if supported.contains(&json!(MODERN)) {
                    return Ok(());
                }
                HANDSHAKE
                    .iter()
                    .rev()
                    .find(|v| supported.contains(&json!(v)))
                    .copied()
                    .ok_or_else(unavailable)?
            }
            Err(Failure::Rpc(value)) if value["code"] == -32601 => HANDSHAKE[3],
            Err(Failure::Rpc(value)) if value["code"] == -32022 => {
                let supported = value["data"]["supported"]
                    .as_array()
                    .ok_or_else(unavailable)?;
                HANDSHAKE
                    .iter()
                    .rev()
                    .find(|v| supported.contains(&json!(v)))
                    .copied()
                    .ok_or_else(unavailable)?
            }
            Err(Failure::Transport(error)) if [400, 405].contains(&error.0.as_u16()) => {
                HANDSHAKE[3]
            }
            Err(error) => return Err(error.public()),
        };
        self.handshake(handshake).await
    }
    async fn handshake(&mut self, handshake: &str) -> Result<(), ApiError> {
        self.modern = false;
        self.protocol = String::new();
        let result=self.send("initialize",json!({"protocolVersion":handshake,"capabilities":{},"clientInfo":{"name":"Lumen","version":"1.0"}}),false).await.map_err(Failure::public)?;
        let version = result["protocolVersion"]
            .as_str()
            .filter(|v| HANDSHAKE.contains(v))
            .ok_or_else(unavailable)?;
        if !result["capabilities"].is_object() {
            return Err(unavailable());
        }
        self.protocol = version.to_owned();
        self.send("notifications/initialized", json!({}), true)
            .await
            .map_err(Failure::public)?;
        Ok(())
    }
    /// Every tool the service offers, with its annotations: the house of „Lumen handelt“ needs
    /// the changing ones too, and their hints.
    pub async fn catalogue(&mut self) -> Result<Vec<Value>, ApiError> {
        let mut tools = Vec::new();
        let mut names = HashSet::new();
        let mut cursors = HashSet::new();
        let mut params = json!({});
        for _ in 0..4 {
            let result = self
                .send("tools/list", params.clone(), false)
                .await
                .map_err(Failure::public)?;
            for tool in result["tools"].as_array().ok_or_else(unavailable)? {
                let name = tool["name"]
                    .as_str()
                    .filter(|n| !n.is_empty() && n.chars().count() <= 200)
                    .ok_or_else(unavailable)?;
                if !names.insert(name.to_owned()) || !tool["inputSchema"].is_object() {
                    return Err(unavailable());
                }
                tools.push(json!({"name":name,"description":tool.get("description"),"inputSchema":tool["inputSchema"],"annotations":tool.get("annotations")}));
                if names.len() > 200 {
                    return Err(ApiError(
                        StatusCode::UNPROCESSABLE_ENTITY,
                        "Der MCP-Werkzeugkatalog überschreitet das Lesebudget.",
                    ));
                }
            }
            match result.get("nextCursor") {
                Some(Value::String(cursor)) if !cursor.is_empty() => {
                    if cursor.len() > 4096 || !cursors.insert(cursor.clone()) {
                        return Err(unavailable());
                    }
                    params = json!({"cursor":cursor});
                }
                None | Some(Value::Null) => return Ok(tools),
                _ => return Err(unavailable()),
            }
        }
        Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Der MCP-Werkzeugkatalog überschreitet das Lesebudget.",
        ))
    }
    /// The names of every tool the service lists, as far as its pages go.
    pub async fn names(&mut self) -> Result<Vec<String>, ApiError> {
        let (mut names, mut cursors) = (Vec::new(), HashSet::new());
        let mut params = json!({});
        let until = Instant::now() + Duration::from_secs(30);
        loop {
            let result = self
                .send("tools/list", params, false)
                .await
                .map_err(Failure::public)?;
            let tools = result["tools"].as_array().ok_or_else(unavailable)?;
            names.extend(
                tools
                    .iter()
                    .filter_map(|tool| tool["name"].as_str())
                    .filter(|name| name.len() <= 800)
                    .map(str::to_owned),
            );
            match result.get("nextCursor").and_then(Value::as_str) {
                // A service that pages without end is left with what it named: after ten thousand tools, a hundred
                // pages or half a minute.
                Some(cursor)
                    if !cursor.is_empty()
                        && cursor.len() <= 4096
                        && names.len() < 10_000
                        && cursors.len() < 100
                        && Instant::now() < until
                        && cursors.insert(cursor.to_owned()) =>
                {
                    params = json!({"cursor":cursor});
                }
                _ => return Ok(names),
            }
        }
    }
    /// One `tools/call`: the `result` as the service sent it, or the JSON-RPC error object it answered with.
    pub async fn invoke(
        &mut self,
        name: &Value,
        arguments: Value,
    ) -> Result<Result<Value, Value>, ApiError> {
        self.id += 1;
        let id = json!(self.id);
        self.invoke_as(id, name, arguments).await
    }
    /// `invoke` under the JSON-RPC id the caller chose: the relay names the call's receipt by it.
    pub async fn invoke_as(
        &mut self,
        id: Value,
        name: &Value,
        arguments: Value,
    ) -> Result<Result<Value, Value>, ApiError> {
        let params = json!({"name":name,"arguments":arguments});
        match self.send_as(id, "tools/call", params, false).await {
            Ok(result) => Ok(Ok(result)),
            Err(Failure::Rpc(error)) => Ok(Err(error)),
            Err(Failure::Transport(error)) => Err(error),
        }
    }
    pub async fn call(&mut self, tool: &Value, arguments: Value) -> Result<String, ApiError> {
        crate::mcp_schema::validate(&tool["inputSchema"], &arguments)?;
        let value = self
            .invoke(&tool["name"], arguments)
            .await?
            .map_err(|_| unavailable())?;
        if value.get("isError").is_some_and(|v| v != false)
            || value.get("resultType").is_some_and(|v| v != "complete")
        {
            return Err(unavailable());
        }
        let mut parts = Vec::new();
        for content in value["content"].as_array().ok_or_else(unavailable)? {
            if content["type"] == "text" {
                parts.push(content["text"].as_str().ok_or_else(unavailable)?.to_owned());
            }
        }
        if let Some(structured) = value.get("structuredContent") {
            if !structured.is_object() {
                return Err(unavailable());
            }
            parts.push(serde_json::to_string(structured).map_err(|_| unavailable())?);
        }
        let text = parts.join("\n\n");
        if text.trim().is_empty() || text.chars().count() > 30000 {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Das MCP-Werkzeug lieferte keinen begrenzten lesbaren Inhalt.",
            ));
        }
        Ok(text)
    }
}
impl Drop for Client {
    fn drop(&mut self) {
        // A run's session at the relay stays: its DELETE would end the engine's sessions of the same run with it.
        let Way::Direct(credential, state) = &self.way else {
            return;
        };
        if !self.headers.contains_key("mcp-session-id") {
            return;
        }
        let headers = std::mem::take(&mut self.headers);
        let credential = (**credential).clone();
        let state = state.clone();
        if let Ok(runtime) = tokio::runtime::Handle::try_current() {
            runtime.spawn(async move {
                let _ = tokio::time::timeout(
                    Duration::from_secs(2),
                    mcp_transport::relay(Method::DELETE, headers, Body::empty(), credential, state),
                )
                .await;
            });
        }
    }
}
