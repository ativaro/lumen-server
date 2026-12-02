//! Paired-desktop MCP endpoint (`/mcp/`): stateless JSON-RPC with JSON responses.
//! The bearer device is the caller; tool arguments never carry identity or credentials.
//! Wire format, catalogue, argument coercion and result blocks follow the former SDK server.
use crate::{
    access::Database,
    api::{ApiError, invalid},
};
use axum::{
    body::Body,
    extract::State,
    http::{HeaderMap, Method, StatusCode, header},
    response::{IntoResponse, Response},
};
use serde_json::{Map, Value, json};
use std::{sync::LazyLock, time::Duration};
use uuid::Uuid;

const CATALOGUE: &str = include_str!("mcp_paired_catalogue.json");
static TOOLS: LazyLock<Vec<Value>> =
    LazyLock::new(|| serde_json::from_str(CATALOGUE).expect("valid MCP catalogue"));
const INSTRUCTIONS: &str = "Use your Lumen account for durable tasks and confirmed memories. Never ask for credentials in tool arguments.";
const HANDSHAKE: [&str; 4] = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"];
// fixed request bound; the largest tool input bound is 1 MiB.
const BODY_LIMIT: usize = 4 * 1024 * 1024;
const ENVELOPE: &str = "params._meta must be an object carrying the required 'io.modelcontextprotocol/protocolVersion' and 'io.modelcontextprotocol/clientCapabilities' envelope keys";

pub(crate) struct Caller {
    status: Value,
    bearer: String,
    user: Uuid,
    device: Uuid,
}

fn text(status: StatusCode, message: &'static str) -> Response {
    (status, message).into_response()
}

fn rpc_error(status: StatusCode, id: Value, code: i64, message: &str) -> Response {
    (
        status,
        [(header::CONTENT_TYPE, "application/json")],
        json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":message}}).to_string(),
    )
        .into_response()
}

fn reply(id: Value, body: Value) -> Response {
    let mut message = json!({"jsonrpc":"2.0","id":id});
    if let (Some(target), Value::Object(fields)) = (message.as_object_mut(), body) {
        target.extend(fields);
    }
    (
        StatusCode::OK,
        [(header::CONTENT_TYPE, "application/json")],
        message.to_string(),
    )
        .into_response()
}

async fn authenticate(db: &Database, headers: &HeaderMap) -> Result<Caller, Box<Response>> {
    let value = headers
        .get_all(header::AUTHORIZATION)
        .iter()
        .next_back()
        .map(|v| v.as_bytes().iter().map(|b| *b as char).collect::<String>())
        .unwrap_or_default();
    let (scheme, token) = value.split_once(' ').unwrap_or((&value, ""));
    let result = if scheme.eq_ignore_ascii_case("bearer") {
        db.paired_mcp_caller(token).await.map_err(ApiError::from)
    } else {
        Err(crate::access::Error::MissingDeviceToken.into())
    };
    let status = result.map_err(|e| Box::new(e.into_response()))?;
    let capabilities = status["capabilities"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    if capabilities.iter().all(|c| c == "backup") {
        return Err(Box::new(
            ApiError(
                StatusCode::FORBIDDEN,
                "Dieses Gerät ist nur für Sicherungen freigegeben.",
            )
            .into_response(),
        ));
    }
    let id = |key: &str| status[key].as_str().and_then(|v| Uuid::parse_str(v).ok());
    match (id("id"), id("device_id")) {
        (Some(user), Some(device)) => Ok(Caller {
            user,
            device,
            bearer: token.to_owned(),
            status,
        }),
        _ => Err(Box::new(invalid().into_response())),
    }
}

fn allowed(value: &str, allowed: &[String]) -> bool {
    allowed.iter().any(|a| {
        a == value
            || a.strip_suffix(":*")
                .is_some_and(|base| value.starts_with(&format!("{base}:")))
    })
}

fn security(db: &Database, headers: &HeaderMap, post: bool) -> Option<Response> {
    let get = |name| headers.get(name).and_then(|v| v.to_str().ok());
    if post
        && !get(header::CONTENT_TYPE)
            .is_some_and(|v| v.to_lowercase().starts_with("application/json"))
    {
        return Some(text(StatusCode::BAD_REQUEST, "Invalid Content-Type header"));
    }
    let origin = db.origin().trim_end_matches('/').to_owned();
    let host = origin.split_once("://").map_or("", |(_, rest)| rest);
    let host = host.split('/').next().unwrap_or("").to_owned();
    let hosts = [
        host,
        "testserver".into(),
        "127.0.0.1:*".into(),
        "localhost:*".into(),
    ];
    if !get(header::HOST).is_some_and(|h| !h.is_empty() && allowed(h, &hosts)) {
        return Some(text(StatusCode::MISDIRECTED_REQUEST, "Invalid Host header"));
    }
    if get(header::ORIGIN).is_some_and(|o| !o.is_empty() && !allowed(o, &[origin])) {
        return Some(text(StatusCode::FORBIDDEN, "Invalid Origin header"));
    }
    None
}

fn accepts(headers: &HeaderMap, wanted: &str, family: &str) -> bool {
    let value = headers
        .get(header::ACCEPT)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    value.split(',').any(|part| {
        let kind = part
            .trim()
            .split(';')
            .next()
            .unwrap_or("")
            .trim()
            .to_lowercase();
        kind == "*/*" || kind == wanted || kind == family
    })
}

/// `POST|GET|DELETE /mcp/`; authentication precedes all transport checks, as before.
pub(crate) async fn endpoint(
    State(db): State<Database>,
    method: Method,
    headers: HeaderMap,
    body: Body,
) -> Response {
    let caller = match authenticate(&db, &headers).await {
        Ok(caller) => caller,
        Err(response) => return *response,
    };
    let version = headers
        .get("mcp-protocol-version")
        .map(|v| v.to_str().unwrap_or("").to_owned());
    if let Some(error) = security(&db, &headers, method == Method::POST) {
        return error;
    }
    if method == Method::GET {
        if !accepts(&headers, "text/event-stream", "text/*") {
            return rpc_error(
                StatusCode::NOT_ACCEPTABLE,
                Value::Null,
                -32600,
                "Not Acceptable: Client must accept text/event-stream",
            );
        }
        // Stateless mode never sends server-initiated messages; the stream stays idle.
        return (
            [
                (header::CONTENT_TYPE, "text/event-stream"),
                (header::CACHE_CONTROL, "no-cache, no-transform"),
            ],
            Body::from_stream(futures_util::stream::pending::<
                Result<Vec<u8>, std::io::Error>,
            >()),
        )
            .into_response();
    }
    if method == Method::DELETE {
        return rpc_error(
            StatusCode::METHOD_NOT_ALLOWED,
            Value::Null,
            -32600,
            "Method Not Allowed: Session termination not supported",
        );
    }
    if method != Method::POST {
        let mut response = rpc_error(
            StatusCode::METHOD_NOT_ALLOWED,
            Value::Null,
            -32600,
            "Method Not Allowed",
        );
        response.headers_mut().insert(
            header::ALLOW,
            "GET, POST, DELETE".parse().expect("constant"),
        );
        return response;
    }
    if !accepts(&headers, "application/json", "application/*") {
        return rpc_error(
            StatusCode::NOT_ACCEPTABLE,
            Value::Null,
            -32600,
            "Not Acceptable: Client must accept application/json",
        );
    }
    let content = headers
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    if !content
        .split(';')
        .next()
        .unwrap_or("")
        .split(',')
        .any(|part| part.trim() == "application/json")
    {
        return rpc_error(
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            Value::Null,
            -32600,
            "Unsupported Media Type: Content-Type must be application/json",
        );
    }
    let Ok(raw) = axum::body::to_bytes(body, BODY_LIMIT).await else {
        return text(StatusCode::PAYLOAD_TOO_LARGE, "Request body too large");
    };
    let message: Value = match serde_json::from_slice(&raw) {
        Ok(value) => value,
        Err(error) => {
            return rpc_error(
                StatusCode::BAD_REQUEST,
                Value::Null,
                -32700,
                &format!("Parse error: {error}"),
            );
        }
    };
    let Some(object) = message
        .as_object()
        .filter(|o| o.get("jsonrpc") == Some(&json!("2.0")))
    else {
        return rpc_error(
            StatusCode::BAD_REQUEST,
            Value::Null,
            -32602,
            "Validation error: invalid JSON-RPC message",
        );
    };
    let id = object
        .get("id")
        .filter(|id| id.is_string() || id.is_i64() || id.is_u64())
        .cloned();
    let request = match (object.get("method").and_then(Value::as_str), id) {
        (Some(name), Some(id)) => Some((name.to_owned(), id)),
        (Some(_), None) => None,
        (None, Some(_)) if object.contains_key("result") || object.contains_key("error") => None,
        _ => {
            return rpc_error(
                StatusCode::BAD_REQUEST,
                Value::Null,
                -32602,
                "Validation error: invalid JSON-RPC message",
            );
        }
    };
    if version.as_deref().is_some_and(|v| !HANDSHAKE.contains(&v)) {
        let id = request.as_ref().map_or(Value::Null, |(_, id)| id.clone());
        return rpc_error(StatusCode::BAD_REQUEST, id, -32602, ENVELOPE);
    }
    let Some((name, id)) = request else {
        // Notifications and client responses are acknowledged without a body.
        return (
            StatusCode::ACCEPTED,
            [(header::CONTENT_TYPE, "application/json")],
        )
            .into_response();
    };
    let params = object.get("params").cloned().unwrap_or(Value::Null);
    match rpc(&db, &caller, &name, params).await {
        Ok(result) => reply(id, json!({ "result": result })),
        Err(Rpc::Params) => reply(
            id,
            json!({"error":{"code":-32602,"message":"Invalid request parameters","data":""}}),
        ),
        Err(Rpc::Method) => reply(
            id,
            json!({"error":{"code":-32601,"message":"Method not found","data":name}}),
        ),
    }
}

/// `/mcp` and `/mcp/{rest}`: authenticate first, like the former mount.
pub(crate) async fn other(
    State(db): State<Database>,
    uri: axum::http::Uri,
    headers: HeaderMap,
) -> Response {
    if let Err(response) = authenticate(&db, &headers).await {
        return *response;
    }
    if uri.path() == "/mcp" {
        let target = match uri.query() {
            Some(query) => format!("/mcp/?{query}"),
            None => "/mcp/".to_owned(),
        };
        return (StatusCode::TEMPORARY_REDIRECT, [(header::LOCATION, target)]).into_response();
    }
    (
        StatusCode::NOT_FOUND,
        [(header::CONTENT_TYPE, "text/plain; charset=utf-8")],
        "Not Found",
    )
        .into_response()
}

enum Rpc {
    Params,
    Method,
}

async fn rpc(db: &Database, caller: &Caller, method: &str, params: Value) -> Result<Value, Rpc> {
    let params = match params {
        Value::Null => Map::new(),
        Value::Object(map) => map,
        _ => return Err(Rpc::Params),
    };
    match method {
        "initialize" => {
            let client = params.get("clientInfo").and_then(Value::as_object);
            let requested = params.get("protocolVersion").and_then(Value::as_str);
            if requested.is_none()
                || !params.get("capabilities").is_some_and(Value::is_object)
                || !client.is_some_and(|c| {
                    c.get("name").is_some_and(Value::is_string)
                        && c.get("version").is_some_and(Value::is_string)
                })
            {
                return Err(Rpc::Params);
            }
            let version = requested
                .filter(|v| HANDSHAKE.contains(v))
                .unwrap_or(HANDSHAKE[3]);
            Ok(json!({
                "capabilities":{"prompts":{"listChanged":false},"resources":{"listChanged":false,"subscribe":false},"tools":{"listChanged":false}},
                "instructions":INSTRUCTIONS,
                "protocolVersion":version,
                "serverInfo":{"name":"Lumen Server","version":"0.1.0"},
            }))
        }
        "ping" => Ok(json!({})),
        "tools/list" => Ok(json!({ "tools": *TOOLS })),
        "resources/list" => Ok(json!({"resources":[]})),
        "resources/templates/list" => Ok(json!({"resourceTemplates":[]})),
        "prompts/list" => Ok(json!({"prompts":[]})),
        "tools/call" => {
            let name = params
                .get("name")
                .and_then(Value::as_str)
                .ok_or(Rpc::Params)?;
            let arguments = match params.get("arguments") {
                None | Some(Value::Null) => Map::new(),
                Some(Value::Object(map)) => map.clone(),
                Some(_) => return Err(Rpc::Params),
            };
            Ok(call(db, caller, name, arguments).await)
        }
        _ => Err(Rpc::Method),
    }
}

fn failure(message: String) -> Value {
    json!({"content":[{"type":"text","text":message}],"isError":true})
}

async fn call(db: &Database, caller: &Caller, name: &str, arguments: Map<String, Value>) -> Value {
    let Some(tool) = TOOLS.iter().find(|t| t["name"] == name) else {
        return failure(format!("Unknown tool: {name}"));
    };
    let arguments = match validate(&tool["inputSchema"], arguments) {
        Ok(arguments) => arguments,
        Err(field) => {
            return failure(format!(
                "Error executing tool {name}: 1 validation error for {name}Arguments\n{field}"
            ));
        }
    };
    // Boxed: the native tool futures are too large for a worker stack in debug builds.
    match Box::pin(dispatch(db, caller, name, Args(arguments))).await {
        Ok(value) => {
            let mut blocks = Vec::new();
            content(&value, &mut blocks);
            json!({"content":blocks,"isError":false})
        }
        // What the one rule of a run nobody watches refuses is told, with its way out; the model needs it.
        Err(error) if crate::acts::refusal(&error) => {
            failure(format!("Error executing tool {name}: {}", error.1))
        }
        // Deliberately opaque: native error details stay on the server.
        Err(error) => {
            eprintln!(
                "{}",
                json!({"event":"mcp.tool_failed","tool":name,"status":error.0.as_u16(),"detail":error.1})
            );
            failure(format!("Error executing tool {name}"))
        }
    }
}

/// Former SDK conversion: lists flatten into one block per item; strings stay raw.
fn content(value: &Value, blocks: &mut Vec<Value>) {
    match value {
        Value::Null => {}
        Value::Array(items) => items.iter().for_each(|item| content(item, blocks)),
        Value::String(s) => blocks.push(json!({"type":"text","text":s})),
        other => blocks.push(json!({
            "type":"text",
            "text":serde_json::to_string_pretty(other).unwrap_or_default(),
        })),
    }
}

// ---- Arguments: lax coercion of the published inputSchema, as pydantic did. ----

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Str,
    Int,
    Bool,
    Object,
    Strings,
    Objects,
}

fn kind(schema: &Value) -> Option<(Kind, bool)> {
    let one = |s: &Value| match (s["type"].as_str(), s["items"]["type"].as_str()) {
        (Some("string"), _) => Some(Kind::Str),
        (Some("integer"), _) => Some(Kind::Int),
        (Some("boolean"), _) => Some(Kind::Bool),
        (Some("object"), _) => Some(Kind::Object),
        (Some("array"), Some("string")) => Some(Kind::Strings),
        (Some("array"), Some("object")) => Some(Kind::Objects),
        _ => None,
    };
    match schema["anyOf"].as_array() {
        Some(options) => {
            let inner = options.iter().find(|o| o["type"] != "null")?;
            Some((one(inner)?, true))
        }
        None => Some((one(schema)?, false)),
    }
}

fn coerce(kind: Kind, value: Value) -> Result<Value, &'static str> {
    match (kind, value) {
        (Kind::Str, v @ Value::String(_)) => Ok(v),
        (Kind::Str, _) => Err("Input should be a valid string"),
        (Kind::Int, Value::Bool(b)) => Ok(json!(i64::from(b))),
        (Kind::Int, Value::Number(n)) => match (n.as_i64(), n.as_f64()) {
            (Some(i), _) => Ok(json!(i)),
            (None, Some(f)) if f.fract() == 0.0 && f.abs() < 9.2e18 => Ok(json!(f as i64)),
            _ => Err("Input should be a valid integer"),
        },
        (Kind::Int, Value::String(s)) => {
            s.trim().parse::<i64>().map(|i| json!(i)).map_err(
                |_| "Input should be a valid integer, unable to parse string as an integer",
            )
        }
        (Kind::Int, _) => Err("Input should be a valid integer"),
        (Kind::Bool, v @ Value::Bool(_)) => Ok(v),
        (Kind::Bool, Value::Number(n)) if n.as_f64() == Some(0.0) => Ok(json!(false)),
        (Kind::Bool, Value::Number(n)) if n.as_f64() == Some(1.0) => Ok(json!(true)),
        (Kind::Bool, Value::String(s)) => match s.to_lowercase().as_str() {
            "0" | "off" | "f" | "false" | "n" | "no" => Ok(json!(false)),
            "1" | "on" | "t" | "true" | "y" | "yes" => Ok(json!(true)),
            _ => Err("Input should be a valid boolean, unable to interpret input"),
        },
        (Kind::Bool, _) => Err("Input should be a valid boolean"),
        (Kind::Object, v @ Value::Object(_)) => Ok(v),
        (Kind::Object, _) => Err("Input should be a valid dictionary"),
        (Kind::Strings, Value::Array(items)) if items.iter().all(Value::is_string) => {
            Ok(Value::Array(items))
        }
        (Kind::Objects, Value::Array(items)) if items.iter().all(Value::is_object) => {
            Ok(Value::Array(items))
        }
        (Kind::Strings | Kind::Objects, _) => Err("Input should be a valid list"),
    }
}

fn validate(schema: &Value, mut given: Map<String, Value>) -> Result<Map<String, Value>, String> {
    let required: Vec<&str> = schema["required"]
        .as_array()
        .map(|r| r.iter().filter_map(Value::as_str).collect())
        .unwrap_or_default();
    let mut out = Map::new();
    let empty = Map::new();
    for (field, property) in schema["properties"].as_object().unwrap_or(&empty) {
        let (kind, optional) = kind(property).ok_or_else(|| field.clone())?;
        let value = match given.remove(field) {
            Some(value) => value,
            None if required.contains(&field.as_str()) => {
                return Err(format!("{field}\n  Field required"));
            }
            None => {
                out.insert(field.clone(), property["default"].clone());
                continue;
            }
        };
        // Clients may send JSON text for structured fields; plain `str` fields are never parsed.
        let value = match value {
            Value::String(text) if kind != Kind::Str || optional => {
                match serde_json::from_str::<Value>(&text) {
                    Ok(parsed @ (Value::Array(_) | Value::Object(_) | Value::Null)) => parsed,
                    _ => Value::String(text),
                }
            }
            value => value,
        };
        let value = match value {
            Value::Null if optional => Value::Null,
            value => coerce(kind, value).map_err(|message| format!("{field}\n  {message}"))?,
        };
        out.insert(field.clone(), value);
    }
    Ok(out)
}

// ---- Dispatch ----

struct Args(Map<String, Value>);

impl Args {
    fn get(&self, key: &str) -> Value {
        self.0.get(key).cloned().unwrap_or(Value::Null)
    }
    fn str(&self, key: &str) -> String {
        self.0
            .get(key)
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned()
    }
    fn int(&self, key: &str) -> i64 {
        self.0.get(key).and_then(Value::as_i64).unwrap_or(0)
    }
    /// `str(UUID(value))`: canonical lowercase form or a rejected call.
    fn uuid(&self, key: &str) -> Result<Uuid, ApiError> {
        uuid(&self.get(key))
    }
    fn list(&self, key: &str) -> Value {
        match self.get(key) {
            Value::Null => json!([]),
            value => value,
        }
    }
    fn pick(&self, keys: &[&str]) -> Value {
        Value::Object(
            keys.iter()
                .map(|k| ((*k).to_owned(), self.get(k)))
                .collect(),
        )
    }
}

fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)
}

fn optional_uuid(value: &Value) -> Result<Value, ApiError> {
    match value {
        Value::Null => Ok(Value::Null),
        Value::String(s) if s.is_empty() => Ok(Value::Null),
        value => Ok(json!(uuid(value)?.to_string())),
    }
}

/// Length of Python `json.dumps(value)`: default separators, optionally ASCII-escaped.
fn py_len(value: &Value, ascii: bool) -> usize {
    match value {
        Value::Null | Value::Bool(true) => 4,
        Value::Bool(false) => 5,
        Value::Number(n) => n.to_string().len(),
        Value::String(s) => {
            2 + s
                .chars()
                .map(|c| match c {
                    '"' | '\\' | '\n' | '\r' | '\t' | '\u{8}' | '\u{c}' => 2,
                    c if (c as u32) < 0x20 => 6,
                    c if c.is_ascii() || !ascii => c.len_utf8(),
                    c if (c as u32) > 0xffff => 12,
                    _ => 6,
                })
                .sum::<usize>()
        }
        Value::Array(items) => {
            2 + items.iter().map(|v| py_len(v, ascii)).sum::<usize>()
                + 2 * items.len().saturating_sub(1)
        }
        Value::Object(map) => {
            2 + map
                .iter()
                .map(|(k, v)| py_len(&json!(k), ascii) + 2 + py_len(v, ascii))
                .sum::<usize>()
                + 2 * map.len().saturating_sub(1)
        }
    }
}

const CONTACTS: [&str; 4] = [
    "lumen_inbox_contacts",
    "lumen_inbox_contact_save",
    "lumen_inbox_contact_archive",
    "lumen_inbox_recipients",
];
const CALENDAR: [&str; 10] = [
    "lumen_inbox_calendar_search",
    "lumen_inbox_calendars",
    "lumen_calendar_events",
    "lumen_calendars_list",
    "lumen_inbox_calendar_events",
    "lumen_calendar_accounts",
    "lumen_calendar_propose",
    "lumen_inbox_calendar_edit",
    "lumen_inbox_calendar_availability",
    "lumen_inbox_calendar_propose",
];

fn too_large() -> ApiError {
    ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Ungültige Werkzeugparameter: die Eingabe ist zu groß.",
    )
}

async fn bounded<F: std::future::Future<Output = Result<Value, ApiError>>>(
    seconds: u64,
    output: usize,
    work: F,
) -> Result<Value, ApiError> {
    let value = tokio::time::timeout(Duration::from_secs(seconds), work)
        .await
        .map_err(|_| ApiError(StatusCode::GATEWAY_TIMEOUT, "Zeitüberschreitung."))??;
    if serde_json::to_vec(&json!({ "result": value }))
        .map_err(|_| invalid())?
        .len()
        > output
    {
        return Err(invalid());
    }
    Ok(value)
}

/// A fixed tool under the device grant recorded for this call (the former `tool` mode bounds).
async fn reader(
    db: &Database,
    caller: &Caller,
    capability: &str,
    name: &str,
    arguments: Value,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    db.paired_mcp_require(caller.user, caller.device, capability)
        .await?;
    let mut invocation =
        json!({"device":caller.device.to_string(),"name":name,"arguments":arguments});
    if let Some(operation) = operation {
        invocation["operation_id"] = json!(operation.to_string());
    }
    let calendar = CALENDAR.contains(&name);
    let input = if CONTACTS.contains(&name) {
        256 * 1024
    } else if calendar {
        65536
    } else {
        match name {
            "lumen_inbox_draft" => 1024 * 1024,
            "lumen_household_save" => 128 * 1024,
            "lumen_inbox_organize" => 32 * 1024,
            "lumen_project_create"
            | "lumen_project_update"
            | "lumen_project_task_update"
            | "lumen_inbox_rule_prepare" => 256 * 1024,
            _ => 8192,
        }
    };
    if py_len(&invocation, true) > input {
        return Err(too_large());
    }
    let output = match name {
        "lumen_inbox_contacts" => 16 * 1024 * 1024 + 4096,
        _ if calendar => 8 * 1024 * 1024 + 4096,
        "lumen_reader_marks" => 52 * 1024 * 1024,
        "lumen_household_entries" | "lumen_household_save" => 48 * 1024 * 1024,
        _ => 1024 * 1024,
    };
    let raw = serde_json::to_vec(&invocation).map_err(|_| invalid())?;
    bounded(if calendar { 45 } else { 20 }, output, async {
        Box::pin(crate::tool::execute_with(db, &raw, false))
            .await
            .map(|(value, _)| value)
    })
    .await
}

/// A user transaction for the bearer device, as the bridge routes open it.
async fn device_tx(
    db: &Database,
    caller: &Caller,
    capability: &str,
) -> Result<crate::access::RequestTransaction, ApiError> {
    let mut headers = HeaderMap::new();
    headers.insert(
        header::AUTHORIZATION,
        format!("Bearer {}", caller.bearer)
            .parse()
            .map_err(|_| invalid())?,
    );
    Ok(db.begin_device(&headers, capability).await?)
}

/// Persistent task handlers authenticated with the caller's current bearer.
async fn paired_task(
    caller: &Caller,
    db: &Database,
    method: &str,
    arguments: Value,
) -> Result<Value, ApiError> {
    let invocation = json!({"parent":std::process::id(),"bearer":caller.bearer,"method":method,"arguments":arguments});
    if py_len(&invocation, true) > 256 * 1024 {
        return Err(too_large());
    }
    let input: crate::paired_tasks::Input =
        serde_json::from_value(invocation).map_err(|_| invalid())?;
    bounded(
        40,
        2 * 1024 * 1024,
        Box::pin(crate::paired_tasks::execute(db, input)),
    )
    .await
}

fn reference(value: &Value) -> Result<Value, ApiError> {
    let kind = value["kind"]
        .as_str()
        .filter(|k| matches!(*k, "note" | "file" | "conversation"));
    let revision = coerce(Kind::Int, value["revision"].clone())
        .ok()
        .and_then(|r| r.as_i64())
        .filter(|r| *r >= 1);
    match (uuid(&value["id"]), kind, revision) {
        (Ok(id), Some(kind), Some(revision)) => {
            Ok(json!({"id":id.to_string(),"kind":kind,"revision":revision,"mode":"reference"}))
        }
        _ => Err(invalid()),
    }
}

fn uuids(value: &Value) -> Result<Value, ApiError> {
    value
        .as_array()
        .map(|items| {
            items
                .iter()
                .map(|v| uuid(v).map(|id| json!(id.to_string())))
                .collect()
        })
        .unwrap_or_else(|| Ok(vec![]))
        .map(Value::Array)
}

async fn dispatch(db: &Database, caller: &Caller, name: &str, a: Args) -> Result<Value, ApiError> {
    let new = || Some(Uuid::new_v4());
    let routine = |a: &Args| {
        json!({"name":a.str("name"),"prompt":a.str("prompt"),"kind":a.str("kind"),"trigger":a.str("trigger"),
            "interval_minutes":a.get("interval_minutes"),"cron":a.str("cron"),"timezone":a.str("timezone"),
            "source_ids":a.list("source_ids"),"service_ids":a.list("service_ids")})
    };
    let project = |a: &Args| a.uuid("project_id").map(|id| json!(id.to_string()));
    let item = |a: &Args| a.uuid("item_id").map(|id| json!(id.to_string()));
    let offset = |a: &Args, max: i64| {
        if (0..=max).contains(&a.int("offset")) {
            Ok(())
        } else {
            Err(invalid())
        }
    };
    let short = |a: &Args, key: &str| {
        if a.str(key).chars().count() > 200 {
            Err(invalid())
        } else {
            Ok(())
        }
    };
    let notify = |n: &'static str, arguments: Value, operation: Option<Uuid>| {
        reader(db, caller, "notifications", n, arguments, operation)
    };
    let tasks = |n: &'static str, arguments: Value, write: bool| {
        reader(
            db,
            caller,
            "tasks",
            n,
            arguments,
            if write { new() } else { None },
        )
    };
    let projects = |n: &'static str, arguments: Value, operation: Option<Uuid>| {
        reader(db, caller, "projects", n, arguments, operation)
    };
    let inbox = |n: &'static str, arguments: Value, operation: Option<Uuid>| {
        reader(db, caller, "inbox", n, arguments, operation)
    };
    match name {
        "lumen_server_status" => {
            let mut status = caller.status.clone();
            if let Some(map) = status.as_object_mut() {
                map.remove("data_owner");
            }
            Ok(status)
        }
        "lumen_notifications_list" => {
            notify("lumen_notifications_list", a.pick(&["after"]), None).await
        }
        "lumen_notification_state" => {
            notify(
                "lumen_notification_state",
                a.pick(&[
                    "identity",
                    "revision",
                    "read",
                    "archived",
                    "resolved",
                    "snoozed_until",
                ]),
                new(),
            )
            .await
        }
        "lumen_notification_send" => {
            let key = a.uuid("idempotency_key")?;
            let mut arguments = a.pick(&["kind", "title", "body", "idempotency_key", "task_id"]);
            arguments["idempotency_key"] = json!(key.to_string());
            notify("lumen_notification_send", arguments, Some(key)).await
        }
        "lumen_notification_remind" => {
            let key = a.uuid("idempotency_key")?;
            notify(
                "lumen_notification_remind",
                a.pick(&["title", "due", "idempotency_key"]),
                Some(key),
            )
            .await
        }
        "lumen_server_routine_preview" => {
            tasks("lumen_server_routine_preview", routine(&a), false).await
        }
        "lumen_server_routine_create" => {
            tasks("lumen_server_routine_create", routine(&a), true).await
        }
        "lumen_server_routine_edit" => {
            let mut arguments = routine(&a);
            arguments["id"] = json!(a.uuid("routine_id")?.to_string());
            arguments["revision"] = a.get("revision");
            tasks("lumen_server_routine_edit", arguments, true).await
        }
        "lumen_server_routine_enable" => {
            let arguments = json!({"id":a.uuid("routine_id")?.to_string(),"revision":a.get("revision"),"enabled":a.get("enabled")});
            tasks("lumen_server_routine_enable", arguments, true).await
        }
        "lumen_server_routine_history" => {
            let arguments = json!({"id":a.uuid("routine_id")?.to_string()});
            tasks("lumen_server_routine_history", arguments, false).await
        }
        "lumen_server_routines" => tasks("lumen_server_routines", json!({}), false).await,
        "lumen_server_projects" => {
            short(&a, "query")?;
            offset(&a, 5000)?;
            projects("lumen_projects_list", a.pick(&["query", "offset"]), None).await
        }
        "lumen_server_project" => {
            offset(&a, 5000)?;
            let arguments = json!({"project_id":project(&a)?,"offset":a.get("offset")});
            projects("lumen_project_read", arguments, None).await
        }
        "lumen_server_project_create" => {
            let key = a.uuid("idempotency_key")?;
            projects(
                "lumen_project_create",
                a.pick(&["title", "notes"]),
                Some(key),
            )
            .await
        }
        "lumen_server_project_update" => {
            let mut arguments = a.pick(&["project_id", "revision", "title", "notes", "archived"]);
            arguments["project_id"] = project(&a)?;
            projects("lumen_project_update", arguments, new()).await
        }
        "lumen_server_project_link" | "lumen_server_project_unlink" => {
            let mut arguments = a.pick(&["project_id", "revision", "kind", "resource_id"]);
            arguments["project_id"] = project(&a)?;
            arguments["resource_id"] = json!(a.uuid("resource_id")?.to_string());
            let native = if name == "lumen_server_project_link" {
                "lumen_project_link"
            } else {
                "lumen_project_unlink"
            };
            projects(native, arguments, new()).await
        }
        "lumen_server_project_resources" => {
            if !matches!(
                a.str("kind").as_str(),
                "file" | "note" | "conversation" | "task" | "project_task" | "folder" | "url"
            ) {
                return Err(invalid());
            }
            short(&a, "query")?;
            offset(&a, 5000)?;
            projects(
                "lumen_project_resources",
                a.pick(&["kind", "query", "offset"]),
                None,
            )
            .await
        }
        "lumen_server_project_tasks" => {
            offset(&a, 1000)?;
            let mut arguments = a.pick(&["project_id", "offset", "trashed"]);
            arguments["project_id"] = project(&a)?;
            projects("lumen_project_tasks", arguments, None).await
        }
        "lumen_server_project_task" => {
            let arguments = json!({"project_id":project(&a)?,"item_id":item(&a)?});
            projects("lumen_project_task_read", arguments, None).await
        }
        "lumen_server_project_task_create" => {
            let key = a.uuid("idempotency_key")?;
            let arguments = json!({"project_id":project(&a)?,"title":a.get("title")});
            projects("lumen_project_task_create", arguments, Some(key)).await
        }
        "lumen_server_project_task_update" => {
            let arguments = json!({"project_id":project(&a)?,"item_id":item(&a)?,"revision":a.get("revision"),"changes":a.get("changes")});
            projects("lumen_project_task_update", arguments, new()).await
        }
        "lumen_server_project_task_remind" => {
            let mut arguments = a.pick(&[
                "project_id",
                "item_id",
                "revision",
                "due",
                "phone",
                "reminder_revision",
            ]);
            arguments["project_id"] = project(&a)?;
            arguments["item_id"] = item(&a)?;
            projects("lumen_project_task_remind", arguments, new()).await
        }
        "lumen_server_project_task_archive" => {
            let arguments = json!({"project_id":project(&a)?,"item_id":item(&a)?,"revision":a.get("revision"),"archived":a.get("archived")});
            projects("lumen_project_task_archive", arguments, new()).await
        }
        "lumen_server_project_task_actions" => {
            offset(&a, 5000)?;
            let arguments = json!({"project_id":project(&a)?,"offset":a.get("offset")});
            projects("lumen_project_task_actions", arguments, None).await
        }
        "lumen_server_project_task_start" => {
            let key = a.uuid("idempotency_key")?;
            let arguments =
                json!({"project_id":project(&a)?,"item_id":item(&a)?,"revision":a.get("revision")});
            projects("lumen_project_task_action", arguments, Some(key)).await
        }
        "lumen_server_project_task_result" => {
            let arguments = json!({"project_id":project(&a)?,"item_id":item(&a)?});
            projects("lumen_project_task_result", arguments, None).await
        }
        "lumen_inbox_contacts" => {
            let mut arguments = a.pick(&["search", "after", "favorite", "trash"]);
            if a.str("after").is_empty() {
                arguments["after"] = Value::Null;
            }
            inbox("lumen_inbox_contacts", arguments, None).await
        }
        "lumen_inbox_contact_save" => {
            inbox("lumen_inbox_contact_save", a.pick(&["contact"]), new()).await
        }
        "lumen_inbox_contact_archive" => {
            inbox(
                "lumen_inbox_contact_archive",
                a.pick(&["contact_id", "revision", "trash"]),
                new(),
            )
            .await
        }
        "lumen_inbox_recipients" => inbox("lumen_inbox_recipients", a.pick(&["query"]), None).await,
        "lumen_inbox_organize" => {
            let arguments =
                json!({"message_id":a.uuid("message_id")?.to_string(),"changes":a.get("changes")});
            inbox("lumen_inbox_organize", arguments, None).await
        }
        "lumen_inbox_rule_prepare" => {
            let key = a.uuid("request_id")?;
            inbox(
                "lumen_inbox_rule_prepare",
                a.pick(&["name", "plan"]),
                Some(key),
            )
            .await
        }
        "lumen_inbox_draft" => {
            let key = a.uuid("request_id")?;
            let arguments = json!({"account_id":a.uuid("account_id")?.to_string(),"recipients":a.get("recipients"),
                "subject":a.get("subject"),"body":a.get("body"),"cc":a.list("cc"),"bcc":a.list("bcc"),
                "source_id":optional_uuid(&a.get("source_id"))?});
            inbox("lumen_inbox_draft", arguments, Some(key)).await
        }
        "lumen_inbox_calendars" => inbox("lumen_inbox_calendars", json!({}), None).await,
        "lumen_inbox_calendar_events" => {
            let arguments = a.pick(&["calendar_id", "start", "end", "after", "timezone"]);
            inbox("lumen_inbox_calendar_events", arguments, None).await
        }
        "lumen_inbox_calendar_search" | "lumen_inbox_calendar_availability" => {
            let native = if name == "lumen_inbox_calendar_search" {
                "lumen_inbox_calendar_search"
            } else {
                "lumen_inbox_calendar_availability"
            };
            inbox(native, a.pick(&["filters"]), None).await
        }
        "lumen_inbox_calendar_edit" => {
            let key = uuid(&a.get("change")["request_id"])?;
            inbox(
                "lumen_inbox_calendar_edit",
                a.pick(&["calendar_id", "change"]),
                Some(key),
            )
            .await
        }
        "lumen_inbox_calendar_propose" => {
            let key = a.uuid("request_id")?;
            let arguments = a.pick(&[
                "calendar_id",
                "title",
                "start",
                "end",
                "description",
                "location",
                "timezone",
                "repeat",
                "recurrence",
                "reminder_minutes",
                "attendees",
                "source_id",
            ]);
            inbox("lumen_inbox_calendar_propose", arguments, Some(key)).await
        }
        "lumen_calendar_accounts" => inbox("lumen_calendar_accounts", json!({}), None).await,
        "lumen_calendars" => inbox("lumen_calendars_list", a.pick(&["account_id"]), None).await,
        "lumen_calendar_events" => {
            let arguments = a.pick(&["account_id", "calendar", "start", "end"]);
            inbox("lumen_calendar_events", arguments, None).await
        }
        "lumen_calendar_propose" => {
            let key = a.uuid("request_id")?;
            let arguments = a.pick(&[
                "account_id",
                "calendar",
                "title",
                "start",
                "end",
                "description",
                "location",
                "path",
                "etag",
                "source_id",
            ]);
            inbox("lumen_calendar_propose", arguments, Some(key)).await
        }
        "lumen_reader_marks" => {
            let arguments = json!({"file_id":a.uuid("file_id")?.to_string()});
            reader(
                db,
                caller,
                "artifacts",
                "lumen_reader_marks",
                arguments,
                None,
            )
            .await
        }
        "lumen_server_submit" => {
            let references = a.list("references");
            let references = references.as_array().cloned().unwrap_or_default();
            if references.len() > 20 {
                return Err(invalid());
            }
            let attachments = references
                .iter()
                .map(reference)
                .collect::<Result<Vec<_>, _>>()?;
            if attachments.iter().any(|r| r["kind"] == "file") {
                db.paired_mcp_require(caller.user, caller.device, "artifacts")
                    .await?;
            }
            let services = uuids(&a.list("service_ids"))?;
            if services.as_array().is_some_and(|s| !s.is_empty()) {
                db.paired_mcp_require(caller.user, caller.device, "services")
                    .await?;
            }
            let body = json!({"service_ids":services,"prompt":a.get("prompt"),"idempotency_key":a.get("idempotency_key"),
                "kind":a.get("kind"),"context_ids":uuids(&a.list("context_ids"))?,"attachments":attachments});
            paired_task(caller, db, "submit", body).await
        }
        "lumen_server_task" | "lumen_server_cancel" => {
            let method = if name == "lumen_server_task" {
                "task"
            } else {
                "cancel"
            };
            let arguments = json!({"task_id":a.uuid("task_id")?.to_string()});
            paired_task(caller, db, method, arguments).await
        }
        "lumen_server_complete" => {
            let arguments = json!({"task_id":a.uuid("task_id")?.to_string(),"result":a.get("result"),
                "revision":a.get("revision"),"generation":a.get("generation")});
            paired_task(caller, db, "complete", arguments).await
        }
        "lumen_server_open_artifact" => {
            let arguments = json!({"file_id":a.uuid("file_id")?.to_string()});
            paired_task(caller, db, "open_artifact", arguments).await
        }
        "lumen_server_translate" => {
            db.paired_mcp_require(caller.user, caller.device, "tasks")
                .await?;
            let body = a.pick(&["text", "mode", "language", "style", "idempotency_key"]);
            let invocation =
                json!({"device":caller.device.to_string(),"body":body,"parent":std::process::id()});
            if py_len(&invocation, true) > 256 * 1024 {
                return Err(too_large());
            }
            bounded(
                20,
                1024 * 1024,
                Box::pin(crate::translate::paired(db, caller.device, body)),
            )
            .await
        }
        "lumen_service_catalogue" => {
            db.paired_mcp_require(caller.user, caller.device, "services")
                .await?;
            bounded(40, 1024 * 1024, async {
                let mut call = db
                    .reader_tool(
                        caller.device,
                        "lumen_service_catalogue".into(),
                        json!({}),
                        false,
                    )
                    .await?;
                let values = crate::service_access::list_values(&mut call.request).await?;
                call.finish().await?;
                Ok(values)
            })
            .await
        }
        "lumen_service_call" => {
            db.paired_mcp_require(caller.user, caller.device, "services")
                .await?;
            let request = json!({"service_id":a.uuid("service_id")?.to_string(),
                "call":{"id":a.uuid("request_id")?.to_string(),"operation":a.get("operation"),
                    "body":match a.get("body") { Value::Null => json!({}), body => body }}});
            if py_len(&request, false) > 65536 {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Die Dienstanfrage ist zu groß.",
                ));
            }
            let service = a.uuid("service_id")?;
            let call = serde_json::from_value(request["call"].clone()).map_err(|_| invalid())?;
            bounded(40, 1024 * 1024, async {
                let slot = crate::notes::work_slot().await?;
                crate::service_calls::propose_as(
                    db.clone(),
                    crate::service_calls::Caller::Mcp(caller.device),
                    service,
                    call,
                    slot,
                )
                .await
            })
            .await
        }
        "lumen_inbox_accounts" => {
            let mut tx = device_tx(db, caller, "inbox").await?;
            let value = crate::inbox_metadata::account_values(&mut tx).await?;
            tx.commit().await?;
            Ok(json!(value))
        }
        "lumen_inbox_labels" => {
            let account = match a.get("account_id") {
                Value::Null => None,
                Value::String(s) if s.is_empty() => None,
                value => Some(uuid(&value)?),
            };
            let mut tx = device_tx(db, caller, "inbox").await?;
            let value = crate::inbox_messages::labels_in(&mut tx, account).await?;
            tx.commit().await?;
            Ok(value)
        }
        "lumen_inbox_thread" => {
            let id = a.uuid("message_id")?;
            let mut tx = device_tx(db, caller, "inbox").await?;
            let value = crate::inbox_messages::thread_in(&mut tx, id).await?;
            tx.commit().await?;
            Ok(value)
        }
        "lumen_server_propose_change" => {
            let task = a.uuid("task_id")?;
            // Same bridge task check as before: the task must be visible to this device.
            paired_task(caller, db, "task", json!({"task_id":task.to_string()})).await?;
            let body = serde_json::from_value(
                json!({"document_id":a.get("document_id"),"document_revision":a.get("document_revision"),
                    "title":a.get("title"),"body":a.get("body")}),
            )
            .map_err(|_| invalid())?;
            let mut tx = device_tx(db, caller, "tasks").await?;
            // A proposal waits for her yes, but its area may stand at „nur lesen“: nobody watches this call.
            crate::acts::offered(&mut tx, name, false, None).await?;
            let value = Box::pin(crate::proposal_api::create_in(db, &mut tx, task, body)).await?;
            tx.commit().await?;
            Ok(value)
        }
        // devices2: desktop requests and the sync snapshot of this paired desktop.
        "lumen_server_sync" => {
            let mut headers = HeaderMap::new();
            headers.insert(
                header::AUTHORIZATION,
                format!("Bearer {}", caller.bearer)
                    .parse()
                    .map_err(|_| invalid())?,
            );
            let query = match a.get("after") {
                Value::Null => String::new(),
                value => format!("?after={}", uuid(&value)?),
            };
            let uri = format!("/bridge/sync{query}")
                .parse()
                .map_err(|_| invalid())?;
            let axum::Json(value) =
                crate::devices_bridge::sync(State(db.clone()), headers, uri).await?;
            Ok(value)
        }
        "lumen_desktop_open_app" | "lumen_desktop_system_status" => {
            let body = json!({"app":a.get("app")});
            let app = if name == "lumen_desktop_open_app" {
                crate::device_actions::launch_app(&body)?
            } else {
                "system_snapshot"
            };
            db.paired_mcp_require(caller.user, caller.device, "desktop")
                .await?;
            let mut tx = db.mcp_actor(caller.user).await?;
            let row = crate::device_actions::enqueue(
                tx.registry().await?,
                caller.device,
                app,
                caller.user,
                None,
            )
            .await?;
            tx.commit().await?;
            Ok(row)
        }
        "lumen_desktop_request_status" => {
            let id = a.uuid("request_id")?;
            db.paired_mcp_require(caller.user, caller.device, "desktop")
                .await?;
            let mut tx = db.mcp_actor(caller.user).await?;
            let row = crate::device_actions::status_of(&mut tx, id).await?;
            tx.commit().await?;
            if row["device_id"] != caller.device.to_string() {
                return Err(ApiError(
                    StatusCode::NOT_FOUND,
                    "Desktop-Anfrage nicht gefunden.",
                ));
            }
            Ok(row)
        }
        // devices2: end
        "lumen_household_entries" => {
            offset(&a, 1_000_000)?;
            let args = json!({"archived":a.get("archived"),"offset":a.get("offset")});
            reader(db, caller, "household", name, args, None).await
        }
        "lumen_household_save" => {
            let args = json!({ "entry": a.get("entry") });
            reader(db, caller, "household", name, args, new()).await
        }
        // r24: Code automations through the native Code owner, as the device's own caller.
        "lumen_server_code_list" => {
            offset(&a, 5000)?;
            reader(
                db,
                caller,
                "tasks",
                "lumen_code_list",
                a.pick(&["query", "offset"]),
                None,
            )
            .await
        }
        "lumen_server_code_read" => {
            let args = json!({"entry_id":a.uuid("entry_id")?.to_string()});
            reader(db, caller, "tasks", "lumen_code_read", args, None).await
        }
        "lumen_server_code_preview" => {
            let args =
                json!({"entry_id":a.uuid("entry_id")?.to_string(),"revision":a.get("revision")});
            reader(db, caller, "tasks", "lumen_code_preview", args, None).await
        }
        "lumen_server_code_prepare" => {
            let key = a.uuid("request_id")?;
            let mut args = a.pick(&["title", "plan"]);
            let entry = optional_uuid(&a.get("entry_id"))?;
            if !entry.is_null() {
                args["entry_id"] = entry;
                args["revision"] = a.get("revision");
            }
            reader(db, caller, "tasks", "lumen_code_prepare", args, Some(key)).await
        }
        "lumen_server_code_start" => {
            let key = a.uuid("request_id")?;
            let args = json!({"entry_id":a.uuid("entry_id")?.to_string(),"revision":a.get("revision"),
                "testing":a.get("testing")});
            reader(db, caller, "tasks", "lumen_code_start", args, Some(key)).await
        }
        "lumen_server_code_control" => {
            let args = json!({"entry_id":a.uuid("entry_id")?.to_string(),"run_id":a.uuid("run_id")?.to_string(),
                "revision":a.get("revision"),"action":a.get("action")});
            reader(db, caller, "tasks", "lumen_code_control", args, new()).await
        }
        "lumen_server_code_activation" => {
            let args = json!({"entry_id":a.uuid("entry_id")?.to_string(),"revision":a.get("revision"),
                "trigger_revision":a.get("trigger_revision"),"enabled":a.get("enabled")});
            reader(db, caller, "tasks", "lumen_code_activation", args, new()).await
        }
        // r24: Audio Studio producers; the device's Audio grant binds the job as before.
        "lumen_media_library" => reader(db, caller, "artifacts", name, json!({}), None).await,
        "lumen_media_transcribe" => {
            db.paired_mcp_require(caller.user, caller.device, "tasks")
                .await?;
            reader(
                db,
                caller,
                "artifacts",
                "lumen_paired_media_transcribe",
                Value::Object(a.0),
                None,
            )
            .await
        }
        "lumen_media_script" => {
            if a.get("attachments")
                .as_array()
                .is_some_and(|refs| refs.iter().any(|reference| reference["kind"] == "file"))
            {
                db.paired_mcp_require(caller.user, caller.device, "artifacts")
                    .await?;
            }
            // Unset optional fields arrive as null; the producer knows only present ones.
            let args = Value::Object(a.0.into_iter().filter(|(_, v)| !v.is_null()).collect());
            reader(db, caller, "tasks", "lumen_paired_media_script", args, None).await
        }
        "lumen_speak" => reader(db, caller, "tasks", name, Value::Object(a.0), None).await,
        "lumen_inbox_read"
        | "lumen_inbox_attachment_read"
        | "lumen_inbox_organized"
        | "lumen_inbox_search" => {
            if name == "lumen_inbox_search" {
                a.uuid("account_id")?;
            }
            db.paired_mcp_require(caller.user, caller.device, "inbox")
                .await?;
            crate::tool_dispatch::device_read(caller.device, name, Value::Object(a.0)).await
        }
        "lumen_inbox_folders" | "lumen_inbox_messages" | "lumen_inbox_message" => {
            use crate::mail_folders::{Principal, Read, request_as};
            let account = a.uuid("account_id")?;
            let folder = match a.get("folder") {
                Value::String(folder) => folder,
                _ => "INBOX".to_owned(),
            };
            let operation = match name {
                "lumen_inbox_folders" => Read::Folders,
                "lumen_inbox_messages" => {
                    let before = match a.get("before") {
                        Value::Null => None,
                        value => Some(
                            value
                                .as_u64()
                                .filter(|before| (2..=4294967295).contains(before))
                                .ok_or(ApiError(
                                    StatusCode::BAD_REQUEST,
                                    "Invalid message cursor",
                                ))? as u32,
                        ),
                    };
                    Read::Headers(crate::mail_transport::HeaderPage {
                        folder,
                        before,
                        search: String::new(),
                        include_folders: false,
                    })
                }
                _ => {
                    let number = |key: &str, error: &'static str| {
                        a.get(key)
                            .as_u64()
                            .filter(|value| (1..=4294967295).contains(value))
                            .map(|value| value as u32)
                            .ok_or(ApiError(StatusCode::BAD_REQUEST, error))
                    };
                    Read::Message(crate::mail_transport::MessagePage {
                        folder,
                        uid: number("uid", "Invalid message")?,
                        validity: number("validity", "Invalid mailbox identity")?,
                    })
                }
            };
            let mut headers = HeaderMap::new();
            headers.insert(
                header::AUTHORIZATION,
                format!("Bearer {}", caller.bearer)
                    .parse()
                    .map_err(|_| invalid())?,
            );
            let (mut tx, _, mut result) =
                request_as(db, Principal::Paired(&headers), account, operation).await?;
            match name {
                "lumen_inbox_messages" => {
                    let messages = result["messages"].as_array_mut().ok_or_else(invalid)?;
                    crate::mail_messages::remember(&mut tx, account, messages).await?;
                }
                "lumen_inbox_message" => {
                    crate::mail_messages::remember(
                        &mut tx,
                        account,
                        std::slice::from_mut(&mut result),
                    )
                    .await?;
                }
                _ => {}
            }
            tx.commit().await?;
            Ok(result)
        }
        "lumen_server_tools" | "lumen_server_read" => {
            db.paired_mcp_require(caller.user, caller.device, "tasks")
                .await?;
            let mut tx = device_tx(db, caller, "tasks").await?;
            let memory = crate::memory_preferences::load(&mut tx).await?["enabled"] == true;
            let capabilities = tx.session.capabilities.clone();
            tx.commit().await?;
            let rows = crate::assistant_catalogue::device_rows(memory, &capabilities);
            if name == "lumen_server_tools" {
                return Ok(match a.get("names") {
                    Value::Null => json!(
                        rows.iter()
                            .map(|row| {
                                let description = row["description"].as_str().unwrap_or("");
                                let first = description.split(". ").next().unwrap_or("");
                                json!({"name":row["name"],"writes":row["writes"],
                            "description":first.chars().take(220).collect::<String>()})
                            })
                            .collect::<Vec<_>>()
                    ),
                    Value::Array(names)
                        if names.len() <= 8
                            && names.iter().all(|name| {
                                name.as_str()
                                    .is_some_and(|name| name.chars().count() <= 100)
                            }) =>
                    {
                        json!(
                            rows.into_iter()
                                .filter(|row| names.contains(&row["name"]))
                                .collect::<Vec<_>>()
                        )
                    }
                    _ => return Err(invalid()),
                });
            }
            let tool = a.str("name");
            if !rows
                .iter()
                .any(|row| row["name"] == tool && row["writes"] == false)
            {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Änderungen benötigen einen Serverauftrag.",
                ));
            }
            let arguments = match a.get("arguments") {
                Value::Null => json!({}),
                arguments => arguments,
            };
            let result = crate::tool_dispatch::device_read(caller.device, &tool, arguments).await?;
            Ok(json!({"result": result}))
        }
        _ => Err(ApiError(StatusCode::NOT_FOUND, "Unbekanntes Werkzeug.")),
    }
}

/// Debug builds only: one paired-device tool call with the endpoint's own authentication, argument
/// check and grant rechecks, answering the unflattened value or the error's status and detail that
/// the endpoint keeps opaque. Tests use it for tool semantics; the wire format has its own tests.
#[cfg(debug_assertions)]
pub async fn call_seam() -> Result<(), Box<dyn std::error::Error>> {
    use std::io::Read;
    let mut input = Vec::new();
    std::io::stdin()
        .take(4 * 1024 * 1024)
        .read_to_end(&mut input)?;
    let request: Value = serde_json::from_slice(&input)?;
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL")?,
        &std::env::var("LUMEN_ORIGIN")?,
    )
    .await
    .map_err(|_| "database")?;
    let mut headers = HeaderMap::new();
    let bearer = format!("Bearer {}", request["bearer"].as_str().unwrap_or(""));
    headers.insert(header::AUTHORIZATION, bearer.parse()?);
    let name = request["name"].as_str().unwrap_or("");
    let reply = match authenticate(&db, &headers).await {
        // The endpoint's own refusal status (401 unknown key, 403 backup-only device).
        Err(refused) => {
            json!({"status":refused.status().as_u16(),"detail":"Gerät nicht verbunden oder Zugriff beendet."})
        }
        Ok(caller) => match TOOLS.iter().find(|t| t["name"] == name) {
            None => json!({"status":400,"detail":format!("Unknown tool: {name}")}),
            Some(tool) => {
                let arguments = request["arguments"]
                    .as_object()
                    .cloned()
                    .unwrap_or_default();
                match validate(&tool["inputSchema"], arguments) {
                    Err(field) => json!({"status":422,"detail":field}),
                    Ok(arguments) => {
                        match Box::pin(dispatch(&db, &caller, name, Args(arguments))).await {
                            Ok(value) => json!({ "result": value }),
                            Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
                        }
                    }
                }
            }
        },
    };
    println!("{reply}");
    db.close().await;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn catalogue_and_coercion_match_the_published_schema() {
        assert_eq!(TOOLS.len(), 83);
        let tool = TOOLS
            .iter()
            .find(|t| t["name"] == "lumen_server_submit")
            .unwrap();
        let mut given = Map::new();
        given.insert("prompt".into(), json!("x"));
        given.insert("idempotency_key".into(), json!("k"));
        given.insert("context_ids".into(), json!("[\"a\"]"));
        given.insert("extra".into(), json!(1));
        let out = validate(&tool["inputSchema"], given).unwrap();
        assert_eq!(out["context_ids"], json!(["a"]));
        assert_eq!(out["kind"], json!("assistant"));
        assert_eq!(out["references"], Value::Null);
        assert!(!out.contains_key("extra"));
        assert!(validate(&tool["inputSchema"], Map::new()).is_err());
        assert_eq!(coerce(Kind::Int, json!(" 7 ")).unwrap(), json!(7));
        assert_eq!(coerce(Kind::Int, json!(5.0)).unwrap(), json!(5));
        assert!(coerce(Kind::Int, json!(5.5)).is_err());
        assert_eq!(coerce(Kind::Bool, json!("Yes")).unwrap(), json!(true));
        assert!(coerce(Kind::Bool, json!(2)).is_err());
        assert!(coerce(Kind::Str, json!(5)).is_err());
        for tool in TOOLS.iter() {
            for property in tool["inputSchema"]["properties"]
                .as_object()
                .unwrap()
                .values()
            {
                assert!(kind(property).is_some(), "{tool}");
            }
        }
    }

    #[test]
    fn results_and_bounds_follow_the_former_wire_format() {
        let mut blocks = vec![];
        content(
            &json!([{"b":1,"a":"ü\n"},"plain",5,null,[1,2],[],1.5,true]),
            &mut blocks,
        );
        let texts: Vec<_> = blocks.iter().map(|b| b["text"].as_str().unwrap()).collect();
        assert_eq!(
            texts,
            [
                "{\n  \"a\": \"ü\\n\",\n  \"b\": 1\n}",
                "plain",
                "5",
                "1",
                "2",
                "1.5",
                "true"
            ]
        );
        assert_eq!(py_len(&json!({"a":[1,"é"],"b":null}), true), 31);
        assert_eq!(py_len(&json!("é😀"), false), "\"é😀\"".len());
        assert!(allowed("127.0.0.1:9", &["127.0.0.1:*".into()]));
        assert!(!allowed("127.0.0.1", &["127.0.0.1:*".into()]));
    }
}
