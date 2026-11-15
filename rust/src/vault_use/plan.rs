//! vault2: one approved, bounded HTTP/RPC plan. Credentials and sessions are never persisted.
use base64::Engine;
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, HashSet};
use std::time::{Duration, Instant};
use zeroize::Zeroizing;

/// Any failure stops the plan; neither the connector nor the model may replay it.
#[derive(Debug)]
pub(crate) struct Stop;

const METHODS: [&str; 5] = ["GET", "POST", "PUT", "PATCH", "DELETE"];

pub(crate) fn name_ok(value: &str) -> bool {
    let bytes = value.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 32
        && bytes[0].is_ascii_alphabetic()
        && bytes
            .iter()
            .all(|b| b.is_ascii_alphanumeric() || *b == b'_')
}

/// `^/(?:[^~]|~[01])*$`, at most 512 characters.
fn pointer_ok(value: &str) -> bool {
    let mut chars = value.chars();
    if value.chars().count() > 512 || chars.next() != Some('/') {
        return false;
    }
    while let Some(c) = chars.next() {
        if c == '~' && !matches!(chars.next(), Some('0' | '1')) {
            return false;
        }
    }
    true
}

#[derive(Clone, Debug)]
pub(crate) struct Step {
    pub method: String,
    pub path: String,
    pub body: Value,
    pub form: bool,
    pub capture_values: Vec<(String, String)>,
    pub capture_token: Option<String>,
    pub expect: Option<(String, Value)>,
    /// A minimum wait before the step, confirmed by the user; the plan total is capped too.
    pub delay_ms: u64,
}

/// Per step and for the whole plan: waits stay well inside the plan's 60 s deadline.
pub(crate) const MAX_DELAY_MS: u64 = 10_000;

fn scalar(value: &Value) -> Result<String, Stop> {
    match value {
        Value::String(s) => Ok(s.clone()),
        Value::Null => Ok("null".into()),
        Value::Bool(b) => Ok(b.to_string()),
        Value::Number(n) => Ok(n.to_string()),
        _ => Err(Stop),
    }
}

/// Placeholder syntax; with `available`, response references must name an earlier capture.
fn placeholders(
    value: &Value,
    depth: usize,
    available: Option<&HashSet<String>>,
) -> Result<(), Stop> {
    if depth > 24 {
        return Err(Stop);
    }
    match value {
        Value::Object(map) => {
            if let Some(name) = map.get("$response") {
                let name = name
                    .as_str()
                    .filter(|n| map.len() == 1 && name_ok(n))
                    .ok_or(Stop)?;
                if available.is_some_and(|a| !a.contains(name)) {
                    return Err(Stop);
                }
                return Ok(());
            }
            if let Some(field) = map.get("$vault") {
                if map.len() != 1 || !matches!(field.as_str(), Some("username" | "password")) {
                    return Err(Stop);
                }
                return Ok(());
            }
            map.values()
                .try_for_each(|v| placeholders(v, depth + 1, available))
        }
        Value::Array(items) => items
            .iter()
            .try_for_each(|v| placeholders(v, depth + 1, available)),
        _ => Ok(()),
    }
}

fn inject(
    value: &Value,
    username: &str,
    password: &str,
    responses: &BTreeMap<String, Value>,
    depth: usize,
) -> Result<Value, Stop> {
    if depth > 24 {
        return Err(Stop);
    }
    Ok(match value {
        Value::Object(map) => {
            if let Some(name) = map.get("$response") {
                let name = name
                    .as_str()
                    .filter(|n| map.len() == 1 && name_ok(n))
                    .ok_or(Stop)?;
                return responses.get(name).cloned().ok_or(Stop);
            }
            if let Some(field) = map.get("$vault") {
                return match (map.len(), field.as_str()) {
                    (1, Some("username")) => Ok(json!(username)),
                    (1, Some("password")) => Ok(json!(password)),
                    _ => Err(Stop),
                };
            }
            let mut result = Map::new();
            for (key, child) in map {
                result.insert(
                    key.clone(),
                    inject(child, username, password, responses, depth + 1)?,
                );
            }
            Value::Object(result)
        }
        Value::Array(items) => Value::Array(
            items
                .iter()
                .map(|v| inject(v, username, password, responses, depth + 1))
                .collect::<Result<_, _>>()?,
        ),
        other => other.clone(),
    })
}

/// Response references occupy complete path segments and never change a query.
fn references(path: &str) -> Result<Vec<String>, Stop> {
    let (pathname, query) = path.split_once('?').unwrap_or((path, ""));
    if query.contains(['{', '}']) {
        return Err(Stop);
    }
    let mut names = Vec::new();
    for part in pathname.split('/') {
        if part.contains(['{', '}']) {
            let name = part
                .strip_prefix('{')
                .and_then(|p| p.strip_suffix('}'))
                .filter(|n| name_ok(n))
                .ok_or(Stop)?;
            if !names.iter().any(|n| n == name) {
                names.push(name.to_owned());
            }
        }
    }
    Ok(names)
}

fn literal(path: &str) -> String {
    let mut result = String::new();
    let mut rest = path;
    while let Some(start) = rest.find('{') {
        result.push_str(&rest[..start]);
        let tail = &rest[start + 1..];
        match tail.find('}') {
            Some(end) if name_ok(&tail[..end]) => rest = &tail[end + 1..],
            _ => {
                result.push('{');
                rest = tail;
            }
        }
    }
    result.push_str(rest);
    result
}

fn step(value: &Value) -> Result<Step, Stop> {
    let map = value.as_object().ok_or(Stop)?;
    if map.keys().any(|k| {
        !matches!(
            k.as_str(),
            "method"
                | "path"
                | "body"
                | "encoding"
                | "capture_values"
                | "capture_token"
                | "expect"
                | "delay_before_ms"
        )
    }) {
        return Err(Stop);
    }
    let method = map
        .get("method")
        .and_then(Value::as_str)
        .filter(|m| METHODS.contains(m))
        .ok_or(Stop)?;
    let path = map.get("path").and_then(Value::as_str).ok_or(Stop)?;
    let body = map.get("body").cloned().unwrap_or(Value::Null);
    if !(body.is_null() || body.is_object() || body.is_array()) {
        return Err(Stop);
    }
    let form = match map.get("encoding").map(Value::as_str) {
        None | Some(Some("json")) => false,
        Some(Some("form_urlencoded")) => true,
        Some(_) => return Err(Stop),
    };
    let capture_values = match map.get("capture_values") {
        None => Vec::new(),
        Some(Value::Object(values)) if values.len() <= 16 => values
            .iter()
            .map(|(name, location)| {
                location
                    .as_str()
                    .filter(|p| name_ok(name) && pointer_ok(p))
                    .map(|p| (name.clone(), p.to_owned()))
                    .ok_or(Stop)
            })
            .collect::<Result<_, _>>()?,
        Some(_) => return Err(Stop),
    };
    let capture_token = match map.get("capture_token") {
        None | Some(Value::Null) => None,
        Some(Value::String(p)) if pointer_ok(p) => Some(p.clone()),
        Some(_) => return Err(Stop),
    };
    let expect = match map.get("expect") {
        None | Some(Value::Null) => None,
        Some(Value::Object(e)) => {
            let pointer = e
                .get("pointer")
                .and_then(Value::as_str)
                .filter(|p| pointer_ok(p));
            let equals = e.get("equals").filter(|v| !(v.is_object() || v.is_array()));
            match (e.len(), pointer, equals) {
                (2, Some(p), Some(v)) => Some((p.to_owned(), v.clone())),
                _ => return Err(Stop),
            }
        }
        Some(_) => return Err(Stop),
    };
    let delay_ms = match map.get("delay_before_ms") {
        None => 0,
        Some(Value::Number(n)) => n.as_u64().filter(|v| *v <= MAX_DELAY_MS).ok_or(Stop)?,
        Some(_) => return Err(Stop),
    };
    if !crate::service_access::valid_path(path) {
        return Err(Stop);
    }
    references(path)?;
    if method == "GET" && !body.is_null() {
        return Err(Stop);
    }
    placeholders(&body, 0, None)?;
    if form {
        let values = body.as_object().ok_or(Stop)?;
        if values.contains_key("$vault") || values.contains_key("$response") {
            return Err(Stop);
        }
        for value in values.values() {
            let reference = value.as_object().is_some_and(|o| {
                o.len() == 1 && (o.contains_key("$vault") || o.contains_key("$response"))
            });
            if !reference {
                scalar(value)?;
            }
        }
    }
    Ok(Step {
        method: method.to_owned(),
        path: path.to_owned(),
        body,
        form,
        capture_values,
        capture_token,
        expect,
        delay_ms,
    })
}

/// The stored action shape; retried legacy rows keep it without a migration.
pub(crate) fn dump(steps: &[Step]) -> Value {
    let requests = steps
        .iter()
        .map(|s| {
            let mut value = json!({
                "method": s.method,
                "path": s.path,
                "body": s.body,
                "capture_token": s.capture_token,
                "expect": s.expect.as_ref().map(|(p, v)| json!({"pointer": p, "equals": v})),
            });
            if s.form {
                value["encoding"] = json!("form_urlencoded");
            }
            if s.delay_ms > 0 {
                value["delay_before_ms"] = json!(s.delay_ms);
            }
            if !s.capture_values.is_empty() {
                value["capture_values"] = Value::Object(
                    s.capture_values
                        .iter()
                        .map(|(k, v)| (k.clone(), json!(v)))
                        .collect(),
                );
            }
            value
        })
        .collect::<Vec<_>>();
    json!({"kind": "http", "requests": requests})
}

pub(crate) fn plan(value: &Value) -> Result<Vec<Step>, Stop> {
    let map = value.as_object().ok_or(Stop)?;
    if map.keys().any(|k| k != "kind" && k != "requests")
        || map.get("kind").is_some_and(|k| k != "http")
    {
        return Err(Stop);
    }
    let requests = map.get("requests").and_then(Value::as_array).ok_or(Stop)?;
    if requests.is_empty() || requests.len() > 12 {
        return Err(Stop);
    }
    let steps = requests.iter().map(step).collect::<Result<Vec<_>, _>>()?;
    if steps.iter().map(|s| s.delay_ms).sum::<u64>() > MAX_DELAY_MS {
        return Err(Stop);
    }
    let mut available = HashSet::new();
    for step in &steps {
        placeholders(&step.body, 0, Some(&available))?;
        if references(&step.path)?
            .iter()
            .any(|n| !available.contains(n))
        {
            return Err(Stop);
        }
        for (name, _) in &step.capture_values {
            if !available.insert(name.clone()) {
                return Err(Stop);
            }
        }
        if available.len() > 32 {
            return Err(Stop);
        }
    }
    if serde_json::to_vec(&dump(&steps)).map_err(|_| Stop)?.len() > 32768 {
        return Err(Stop);
    }
    Ok(steps)
}

fn percent(value: &str, plus: bool) -> String {
    let mut result = String::new();
    for b in value.bytes() {
        if b.is_ascii_alphanumeric() || b"_.-~".contains(&b) {
            result.push(b as char);
        } else if plus && b == b' ' {
            result.push('+');
        } else {
            result.push_str(&format!("%{b:02X}"));
        }
    }
    result
}

/// `quote(value, safe="")`
pub(crate) fn quote(value: &str) -> String {
    percent(value, false)
}

fn ascii_json(value: &str) -> String {
    let mut result = String::new();
    for c in value.chars() {
        match c {
            '"' => result.push_str("\\\""),
            '\\' => result.push_str("\\\\"),
            '\n' => result.push_str("\\n"),
            '\r' => result.push_str("\\r"),
            '\t' => result.push_str("\\t"),
            '\u{8}' => result.push_str("\\b"),
            '\u{c}' => result.push_str("\\f"),
            ' '..='~' => result.push(c),
            _ => {
                let mut units = [0u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    result.push_str(&format!("\\u{unit:04x}"));
                }
            }
        }
    }
    result
}

fn forms(secret: &str) -> [String; 9] {
    use base64::engine::general_purpose::{STANDARD, STANDARD_NO_PAD, URL_SAFE, URL_SAFE_NO_PAD};
    let raw = secret.as_bytes();
    [
        secret.to_owned(),
        STANDARD.encode(raw),
        STANDARD_NO_PAD.encode(raw),
        URL_SAFE.encode(raw),
        URL_SAFE_NO_PAD.encode(raw),
        raw.iter().map(|b| format!("{b:02x}")).collect(),
        percent(secret, false),
        percent(secret, true),
        ascii_json(secret),
    ]
}

fn contains_text(text: &str, secrets: &HashSet<String>) -> bool {
    secrets
        .iter()
        .filter(|s| !s.is_empty())
        .any(|s| forms(s).iter().any(|form| text.contains(form.as_str())))
}

pub(crate) fn contains_bytes(payload: &[u8], secrets: &HashSet<String>) -> bool {
    contains_text(&String::from_utf8_lossy(payload), secrets)
}

pub(crate) fn contains_json(value: &Value, secrets: &HashSet<String>) -> bool {
    serde_json::to_string(value).is_ok_and(|text| contains_text(&text, secrets))
}

fn credential_fields(value: &Value, depth: usize) -> bool {
    if depth > 24 {
        return true;
    }
    match value {
        Value::Object(map) => map.iter().any(|(key, child)| {
            let name = key.replace(['-', '_'], "").to_lowercase();
            name.ends_with("token")
                || name.ends_with("secret")
                || name.ends_with("password")
                || matches!(
                    name.as_str(),
                    "authorization"
                        | "cookie"
                        | "setcookie"
                        | "credentials"
                        | "apikey"
                        | "privatekey"
                )
                || credential_fields(child, depth + 1)
        }),
        Value::Array(items) => items.iter().any(|v| credential_fields(v, depth + 1)),
        _ => false,
    }
}

fn pointer<'a>(value: &'a Value, path: &str) -> Option<&'a Value> {
    let mut current = value;
    for part in path.get(1..)?.split('/') {
        let part = part.replace("~1", "/").replace("~0", "~");
        current = match current {
            Value::Object(map) => map.get(&part)?,
            Value::Array(items) => {
                let canonical = part == "0"
                    || part.starts_with(|c: char| ('1'..='9').contains(&c))
                        && part.bytes().all(|b| b.is_ascii_digit());
                if !canonical {
                    return None;
                }
                items.get(part.parse::<usize>().ok()?)?
            }
            _ => return None,
        };
    }
    Some(current)
}

/// Same JSON scalar type and value (integers and floats are distinct types).
fn same(actual: &Value, expected: &Value) -> bool {
    match (actual, expected) {
        (Value::Number(a), Value::Number(b)) => {
            a.is_f64() == b.is_f64()
                && if a.is_f64() {
                    a.as_f64() == b.as_f64()
                } else {
                    a == b
                }
        }
        _ => actual == expected,
    }
}

fn expand(
    path: &str,
    responses: &BTreeMap<String, Value>,
    url_secrets: &HashSet<String>,
) -> Result<String, Stop> {
    let mut result = path.to_owned();
    for name in references(path)? {
        let value = responses
            .get(&name)
            .and_then(Value::as_str)
            .filter(|v| {
                !v.is_empty()
                    && *v != "."
                    && *v != ".."
                    && !v.chars().any(|c| {
                        "/\\?#%{}".contains(c) || c.is_whitespace() || c.is_ascii_control()
                    })
            })
            .ok_or(Stop)?;
        if contains_json(&json!(value), url_secrets) {
            return Err(Stop);
        }
        result = result.replace(&format!("{{{name}}}"), &quote(value));
    }
    if !crate::service_access::valid_path(&result) {
        return Err(Stop);
    }
    Ok(result)
}

/// Session cookies of one plan: same origin, discarded afterwards.
#[derive(Default)]
pub(crate) struct Jar {
    cookies: Vec<(String, String, String, bool)>,
}
impl Jar {
    fn default_path(path: &str) -> String {
        let path = path.split('?').next().unwrap_or("");
        match path.rfind('/') {
            Some(0) | None => "/".into(),
            Some(i) => path[..i].into(),
        }
    }
    pub(crate) fn store(&mut self, headers: &[String], host: &str, path: &str) {
        let host = host.to_ascii_lowercase();
        let ip = host.parse::<std::net::IpAddr>().is_ok() || host.starts_with('[');
        for header in headers {
            let mut parts = header.split(';');
            let Some((name, value)) = parts.next().and_then(|p| p.split_once('=')) else {
                continue;
            };
            let (name, value) = (name.trim().to_owned(), value.trim().to_owned());
            if name.is_empty() {
                continue;
            }
            let (mut cookie_path, mut secure, mut expired, mut accepted, mut max_age) =
                (Self::default_path(path), false, false, true, false);
            for attribute in parts {
                let (key, val) = attribute.split_once('=').unwrap_or((attribute, ""));
                let val = val.trim().trim_matches('"');
                match key.trim().to_ascii_lowercase().as_str() {
                    "secure" => secure = true,
                    "path" if val.starts_with('/') => cookie_path = val.to_owned(),
                    "domain" if !val.is_empty() => {
                        let domain = val.trim_start_matches('.').to_ascii_lowercase();
                        let suffix = host.strip_suffix(&domain).and_then(|p| p.strip_suffix('.'));
                        accepted &= domain == host
                            || !ip
                                && domain.contains('.')
                                && suffix.is_some_and(|p| !p.contains('.'));
                    }
                    "max-age" => {
                        if let Ok(seconds) = val.parse::<i64>() {
                            max_age = true;
                            expired = seconds <= 0;
                        }
                    }
                    "expires" if !max_age => {
                        let normalized = val.replace('-', " ");
                        if let Ok(time) = jiff::fmt::rfc2822::parse(&normalized) {
                            expired = time.timestamp() <= jiff::Timestamp::now();
                        }
                    }
                    _ => {}
                }
            }
            if !accepted {
                continue;
            }
            self.cookies
                .retain(|(n, _, p, _)| !(n == &name && p == &cookie_path));
            if !expired {
                self.cookies.push((name, value, cookie_path, secure));
            }
        }
    }
    pub(crate) fn header(&self, path: &str, https: bool) -> Option<String> {
        let path = path.split('?').next().unwrap_or("");
        let mut matching = self
            .cookies
            .iter()
            .filter(|(_, _, p, secure)| {
                (https || !secure)
                    && (path == p
                        || path.starts_with(p.as_str())
                            && (p.ends_with('/') || path[p.len()..].starts_with('/')))
            })
            .collect::<Vec<_>>();
        matching.sort_by_key(|(_, _, p, _)| std::cmp::Reverse(p.len()));
        (!matching.is_empty()).then(|| {
            matching
                .iter()
                .map(|(n, v, _, _)| format!("{n}={v}"))
                .collect::<Vec<_>>()
                .join("; ")
        })
    }
    pub(crate) fn values(&self) -> impl Iterator<Item = &String> {
        self.cookies
            .iter()
            .map(|(_, v, _, _)| v)
            .filter(|v| !v.is_empty())
    }
}

pub(crate) struct Reply {
    pub status: u16,
    /// Lower-cased response `content-type`.
    pub content_type: String,
    pub identity: bool,
    pub cookies: Vec<String>,
    pub payload: Vec<u8>,
}

pub(crate) struct Outbound {
    pub method: String,
    pub path: String,
    pub body: Option<Vec<u8>>,
    pub headers: Vec<(String, String)>,
    pub limit: usize,
}

pub(crate) fn json_headers(form: bool) -> Vec<(String, String)> {
    let kind = if form {
        "application/x-www-form-urlencoded"
    } else {
        "application/json"
    };
    vec![
        ("Accept".into(), "application/json".into()),
        ("Accept-Encoding".into(), "identity".into()),
        ("Content-Type".into(), kind.into()),
    ]
}

pub(crate) trait Transport {
    /// Live approval, revocation and destination policy before each request.
    async fn check(&mut self) -> Result<(), Stop>;
    async fn send(&mut self, request: Outbound) -> Result<Reply, Stop>;
}

pub(crate) struct Login {
    pub username: Zeroizing<String>,
    pub password: Zeroizing<String>,
    pub plaintext: bool,
}

pub(crate) async fn send_plan<T: Transport>(
    transport: &mut T,
    steps: &[Step],
    login: &Login,
    host: &str,
    https: bool,
) -> Value {
    let mut receipts = Vec::new();
    let outcome = run(transport, steps, login, host, https, &mut receipts).await;
    let receipts: Vec<Value> = receipts.into_iter().map(Value::Object).collect();
    match outcome {
        Ok(Some(error)) => json!({"steps": receipts, "error": error, "untrusted_content": true}),
        Ok(None) => {
            let status = receipts
                .last()
                .map(|r| r["http_status"].clone())
                .unwrap_or(Value::Null);
            json!({"steps": receipts, "http_status": status, "untrusted_content": true})
        }
        // Partial receipts are preserved; uncertain writes must not be retried.
        Err(Stop) => json!({
            "steps": receipts,
            "uncertain": steps.iter().any(|s| s.method != "GET"),
            "error": "plan_stopped",
            "untrusted_content": true,
        }),
    }
}

async fn run<T: Transport>(
    transport: &mut T,
    steps: &[Step],
    login: &Login,
    host: &str,
    https: bool,
    receipts: &mut Vec<Map<String, Value>>,
) -> Result<Option<&'static str>, Stop> {
    let (username, password) = (login.username.as_str(), login.password.as_str());
    let mut known: HashSet<String> = [username.to_owned(), password.to_owned()].into();
    let mut url_secrets = known.clone();
    let mut bearer = Zeroizing::new(String::new());
    let mut responses = BTreeMap::new();
    let mut remaining: usize = 1024 * 1024;
    let deadline = Instant::now() + Duration::from_secs(60);
    let mut jar = Jar::default();
    for step in steps {
        // Authority is rechecked throughout a wait, not only before it.
        let ready = Instant::now() + Duration::from_millis(step.delay_ms);
        loop {
            transport.check().await?;
            let now = Instant::now();
            if now >= deadline {
                return Err(Stop);
            }
            if now >= ready {
                break;
            }
            tokio::time::sleep(
                (ready - now)
                    .min(deadline - now)
                    .min(Duration::from_millis(500)),
            )
            .await;
        }
        if contains_json(&json!(literal(&step.path)), &url_secrets) {
            return Err(Stop);
        }
        let path = expand(&step.path, &responses, &url_secrets)?;
        let body = inject(&step.body, username, password, &responses, 0)?;
        let data = if step.form {
            let values = body.as_object().ok_or(Stop)?;
            let mut encoded = Vec::new();
            for (key, value) in values {
                encoded.push(format!(
                    "{}={}",
                    percent(key, true),
                    percent(&scalar(value)?, true)
                ));
            }
            Some(encoded.join("&").into_bytes())
        } else if body.is_null() {
            None
        } else {
            Some(serde_json::to_vec(&body).map_err(|_| Stop)?)
        };
        if data.as_ref().is_some_and(|d| d.len() > 32768) {
            return Err(Stop);
        }
        let mut headers = json_headers(step.form);
        if !bearer.is_empty() {
            headers.push((
                "Authorization".into(),
                format!("Bearer {}", bearer.as_str()),
            ));
        }
        if let Some(cookie) = jar.header(&path, https) {
            headers.push(("Cookie".into(), cookie));
        }
        let reply = transport
            .send(Outbound {
                method: step.method.clone(),
                path: path.clone(),
                body: data,
                headers,
                limit: remaining,
            })
            .await?;
        remaining = remaining.saturating_sub(reply.payload.len());
        jar.store(&reply.cookies, host, &path);
        for value in jar.values() {
            known.insert(value.clone());
            url_secrets.insert(value.clone());
        }
        if known.len() > 256 || !reply.identity {
            return Err(Stop);
        }
        let payload = &reply.payload;
        let json_type = reply.content_type.contains("json");
        let used = body != step.body || path != step.path;
        let mut result = Map::new();
        result.insert("http_status".into(), json!(reply.status));
        result.insert("untrusted_content".into(), json!(true));
        // Authentication responses and cookies are connector state, never model context.
        if used
            || step.capture_token.is_some()
            || !step.capture_values.is_empty()
            || contains_bytes(payload, &known)
        {
            result.insert("response_withheld".into(), json!(true));
            result.insert("authentication_verified".into(), json!(false));
        } else {
            if !payload.is_empty() && !json_type {
                return Err(Stop);
            }
            let data = if payload.is_empty() {
                Value::Null
            } else {
                serde_json::from_slice(payload).map_err(|_| Stop)?
            };
            if contains_json(&data, &known) || credential_fields(&data, 0) {
                result.insert("response_withheld".into(), json!(true));
            } else {
                result.insert("data".into(), data);
            }
        }
        let index = receipts.len();
        receipts.push(result);
        if !(200..300).contains(&reply.status) {
            return Ok(None);
        }
        let decoded = || serde_json::from_slice::<Value>(payload).map_err(|_| Stop);
        if !payload.is_empty() && json_type {
            let value = decoded()?;
            let replies = value.as_array().cloned().unwrap_or_else(|| vec![value]);
            if replies.iter().any(|r| {
                r.get("jsonrpc") == Some(&json!("2.0"))
                    && r.get("error").is_some_and(|e| !e.is_null())
            }) {
                receipts[index].insert("protocol_error".into(), json!(true));
                return Ok(Some("rpc_error"));
            }
        }
        if let Some((location, expected)) = &step.expect {
            let value = decoded()?;
            let met = pointer(&value, location).is_some_and(|actual| same(actual, expected));
            receipts[index].insert("expectation_met".into(), json!(met));
            if !met {
                return Ok(Some("response_check_failed"));
            }
        }
        if let Some(location) = &step.capture_token {
            let value = decoded()?;
            let token = pointer(&value, location)
                .and_then(Value::as_str)
                .filter(|t| {
                    (1..=4096).contains(&t.len()) && t.bytes().all(|b| (0x21..=0x7e).contains(&b))
                })
                .ok_or(Stop)?;
            *bearer = token.to_owned();
            known.insert(token.to_owned());
            url_secrets.insert(token.to_owned());
            if url_secrets.len() > 256 {
                return Err(Stop);
            }
            receipts[index].insert("token_stored".into(), json!(true));
        }
        for (name, location) in &step.capture_values {
            let value = decoded()?;
            let captured = pointer(&value, location).ok_or(Stop)?;
            let text = scalar(captured)?;
            if text.len() > 4096 {
                return Err(Stop);
            }
            responses.insert(name.clone(), captured.clone());
            known.insert(text);
        }
    }
    Ok(None)
}

#[cfg(test)]
mod tests;
