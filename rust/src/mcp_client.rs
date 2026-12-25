//! MCP client for observed read-only tools, the house of „Lumen handelt“ and Lumen's apps (`service_client`).
//! Negotiation cannot retry or replay a tool call.
use crate::{
    api::ApiError,
    mcp_frames as frames, mcp_sessions,
    mcp_transport::{self, Credential},
};
use axum::{
    body::Body,
    http::{HeaderMap, HeaderValue, Method, StatusCode},
};
use futures_util::StreamExt;
use serde_json::{Value, json};
use std::{collections::HashSet, time::Duration};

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

pub(crate) struct Client {
    credential: Credential,
    state: mcp_sessions::Shared,
    headers: HeaderMap,
    id: i64,
    modern: bool,
    protocol: String,
}
impl Client {
    pub fn new(credential: Credential, state: mcp_sessions::Shared) -> Self {
        Self {
            credential,
            state,
            headers: HeaderMap::new(),
            id: 0,
            modern: true,
            protocol: MODERN.into(),
        }
    }
    async fn send(
        &mut self,
        method: &str,
        mut params: Value,
        notification: bool,
    ) -> Result<Value, Failure> {
        self.id += 1;
        let id = self.id;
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
                    HeaderValue::from_str(
                        &percent_encoding::utf8_percent_encode(
                            name,
                            percent_encoding::NON_ALPHANUMERIC,
                        )
                        .to_string(),
                    )
                    .map_err(|_| unavailable())?,
                );
            }
        }
        let mut payload = json!({"jsonrpc":"2.0","method":method,"params":params});
        if !notification {
            payload["id"] = json!(id);
        }
        let response = mcp_transport::relay(
            Method::POST,
            headers,
            Body::from(payload.to_string()),
            self.credential.clone(),
            self.state.clone(),
        )
        .await?;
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
        let limit = self.credential.authority.limit();
        let mut body = response.into_body().into_data_stream();
        let mut data = Vec::new();
        let mut events = frames::Events::within(limit);
        while let Some(chunk) = body.next().await {
            let chunk = chunk.map_err(|_| unavailable())?;
            if event {
                for lines in events.push(&chunk, false)? {
                    let (_, value) = frames::event(lines, &[], |id| Ok(id.to_owned()))?;
                    if let Some(value) = value {
                        if value.get("id") == Some(&json!(id)) {
                            return Self::result(value, id);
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
        Self::result(frames::json_within(&data, limit)?, id)
    }
    fn result(value: Value, id: i64) -> Result<Value, Failure> {
        if value["jsonrpc"] != "2.0"
            || value["id"] != id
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
    pub async fn initialize(&mut self) -> Result<(), ApiError> {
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
    /// One `tools/call`: the `result` as the service sent it, or the JSON-RPC error object it answered with.
    pub async fn invoke(
        &mut self,
        name: &Value,
        arguments: Value,
    ) -> Result<Result<Value, Value>, ApiError> {
        let params = json!({"name":name,"arguments":arguments});
        match self.send("tools/call", params, false).await {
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
        if !self.headers.contains_key("mcp-session-id") {
            return;
        }
        let headers = std::mem::take(&mut self.headers);
        let credential = self.credential.clone();
        let state = self.state.clone();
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
