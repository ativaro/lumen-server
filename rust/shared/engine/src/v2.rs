//! OpenCode 2 wire format. The service and the observer still see the same conversation.
//! Never retry a submission or infer a provider from the first available model.
use super::{Answer, Client, Error, FAILED, Method, StatusCode, segment};
use serde_json::{Value, json};

mod transfer;
pub use transfer::{SessionSnapshot, TRANSFER_LIMIT};

pub const V2_VERSION: &str = "2.6.7";

fn continuity_ready(data: &Value, plugin: &str) -> bool {
    let Some(path) = plugin
        .strip_prefix("file://")
        .filter(|p| p.starts_with('/'))
    else {
        return false;
    };
    let mut matching = data
        .as_array()
        .into_iter()
        .flatten()
        .filter(|p| p["id"] == "lumen-continuity");
    matching.next().is_some_and(|p| {
        p["state"]["status"] == "active"
            && p["source"]["type"] == "local"
            // 2.6.7 drops the folder's closing slash that the configured address has.
            && p["source"]["path"]
                .as_str()
                .is_some_and(|found| found.trim_end_matches('/') == path.trim_end_matches('/'))
    }) && matching.next().is_none()
}

fn plugins_ready(data: &Value, plugin: &str, excluded: &[&str]) -> bool {
    continuity_ready(data, plugin)
        && (excluded.is_empty()
            || data.as_array().is_some_and(|rows| {
                rows.iter()
                    .all(|p| string(&p["id"]).is_ok_and(|id| !excluded.contains(&id)))
            }))
}

fn list(v: &Value) -> Result<&[Value], Error> {
    v.as_array().map(Vec::as_slice).ok_or(FAILED)
}
fn string(v: &Value) -> Result<&str, Error> {
    v.as_str().filter(|s| !s.is_empty()).ok_or(FAILED)
}
fn session(mut v: Value) -> Result<Value, Error> {
    string(&v["id"])?;
    v["directory"] = v["location"]["directory"].clone();
    Ok(v)
}
fn creation(mut v: Value) -> Result<Value, Error> {
    if let Some(rules) = v.as_object_mut().ok_or(FAILED)?.remove("permission") {
        let mut permissions = vec![];
        for rule in list(&rules)? {
            permissions.push(json!({"action":string(&rule["permission"])?,"resource":string(&rule["pattern"])?,"effect":string(&rule["action"])?}));
        }
        v["permissions"] = Value::Array(permissions);
    }
    Ok(v)
}

// A V2 message belongs to the requested session. Refuse conflicting fields
// instead of replacing them with the expected owner.
fn check_owner(value: &Value, sid: &str, id: &str) -> Result<(), Error> {
    if !value.is_object()
        || value.get("sessionID").is_some_and(|v| v != sid)
        || value.get("messageID").is_some_and(|v| v != id)
    {
        return Err(FAILED);
    }
    Ok(())
}

/// The engine's next attempt (ms since the epoch) and the provider's words.
type Retry = Option<(i64, String)>;

/// The newest record's retry, where `of` takes its error.
fn retrying(rows: &[Value], of: impl Fn(&Value) -> bool) -> Retry {
    let row = rows.first()?;
    let retry = &row["retry"];
    let error = &retry["error"];
    if row["type"] != "assistant" || !of(error) {
        return None;
    }
    let at = retry["at"].as_i64().filter(|at| *at > 0)?;
    // OpenCode caps its own backoff. A shorter engine timer must not make
    // the provider's explicit Retry-After look like an earlier reset.
    let at = row["time"]["created"]
        .as_i64()
        .zip(error["retryAfterMs"].as_i64())
        .and_then(|(start, delay)| start.checked_add(delay))
        .map_or(at, |earliest| at.max(earliest));
    // What the engine says about a broken connection is not the provider's words.
    let message = error["message"]
        .as_str()
        .filter(|_| error["type"] != "provider.transport")
        .unwrap_or_default();
    Some((at, message.chars().take(2048).collect()))
}

fn pending_retry(rows: &[Value]) -> Retry {
    retrying(rows, |error| {
        error["status"] == 429 || error["type"] == "provider.rate-limit"
    })
}

/// The provider's own failure (5xx, a broken connection, an overload said inside an answer already begun with 200),
/// not a limit of this account.
fn providers_own(error: &Value) -> bool {
    matches!(
        error["type"].as_str(),
        Some("provider.transport" | "provider.internal")
    ) || error["status"]
        .as_u64()
        .is_some_and(|status| (500..600).contains(&status))
}

/// A tool call the engine ran to an end, also one that ended in an error. A call it never ran it closes with an
/// error too, then without `time.ran`; one it cut off itself as `aborted`.
fn ran(part: &Value) -> bool {
    part["type"] == "tool"
        && match part["state"]["status"].as_str() {
            Some("completed") => true,
            Some("error") => {
                !part["time"]["ran"].is_null() && part["state"]["error"]["type"] != "aborted"
            }
            _ => false,
        }
}

fn messages(sid: &str, data: &Value) -> Result<Value, Error> {
    // History pages are newest first, exports already chronological.
    project_messages(sid, list(data)?.iter().rev())
}

fn project_messages<'a>(
    sid: &str,
    rows_in: impl Iterator<Item = &'a Value>,
) -> Result<Value, Error> {
    let mut rows = Vec::<Value>::new();
    let mut ids = std::collections::HashSet::new();
    let mut parent = None;
    // Whether the engine tried to shorten the history in this turn: it does so when a request does not fit the model.
    let mut shortened = false;
    // Only the closing idle record can confirm a completed turn.
    for row in rows_in {
        let id = string(&row["id"])?;
        check_owner(row, sid, id)?;
        if !ids.insert(id) {
            return Err(FAILED);
        }
        // Never put the provider's response body (possibly containing credentials)
        // or an internal system update in a conversation event.
        let mut info = json!({"sessionID":sid,"id":id,"time":{"created":row["time"]["created"]}});
        match string(&row["type"])? {
            "compaction" => shortened = true,
            "user" => {
                parent = Some(id);
                info["role"] = json!("user");
                let mut parts =
                    vec![json!({"type":"text","text":row["text"],"messageID":id,"sessionID":sid})];
                for file in row["files"].as_array().into_iter().flatten() {
                    check_owner(file, sid, id)?;
                    parts.push(json!({"type":"file","filename":file["name"],"url":file["uri"],"messageID":id,"sessionID":sid}));
                }
                rows.push(json!({"info":info,"parts":parts}));
            }
            "assistant" => {
                // A failed answer keeps the calls it ran: she sees the steps, and a new attempt hears of them. Its
                // words are left to the next attempt, and failure is final only with the corresponding idle record.
                let broken = !row["error"].is_null();
                if broken && !row["content"].as_array().is_some_and(|c| c.iter().any(ran)) {
                    continue;
                }
                info["role"] = json!("assistant");
                if broken {
                    // Never a finished answer, and nothing is counted by it: the Server counts a broken answer
                    // from its relay.
                    info["finish"] = json!("broken");
                } else {
                    info["finish"] = row["finish"].clone();
                    info["tokens"] = row["tokens"].clone();
                    info["cost"] = row["cost"].clone();
                }
                info["parentID"] = json!(parent);
                info["modelID"] = row["model"]["id"].clone();
                info["providerID"] = row["model"]["providerID"].clone();
                info["time"]["completed"] = Value::Null;
                let mut parts = vec![];
                for (n, c) in list(&row["content"])?.iter().enumerate() {
                    if broken && !ran(c) {
                        continue;
                    }
                    check_owner(c, sid, id)?;
                    let mut part = c.clone();
                    if c["type"] == "tool" {
                        // Call IDs come from the provider and are not unique part
                        // references. Only the engine message and ordinal identify it.
                        if !id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_') {
                            return Err(FAILED);
                        }
                        part["tool"] = c["name"].clone();
                        part["callID"] = json!(string(&c["id"])?);
                        part["id"] = json!(format!("prt_{id}_{n}"));
                    }
                    part["messageID"] = json!(id);
                    part["sessionID"] = json!(sid);
                    if part["id"].is_null() {
                        part["id"] = json!(format!("{id}_{n}"))
                    }
                    parts.push(part);
                }
                rows.push(json!({"info":info,"parts":parts}));
            }
            "idle" => {
                // OpenCode 2.6 asks a model that said nothing twice more and then calls the silence a failure.
                // It stays a normal end here: whoever asked judges an answer without text.
                if row["outcome"] != "succeeded" && row["error"]["type"] != "empty-response" {
                    let error = &row["error"];
                    let kind = match (error["type"].as_str(), error["status"].as_u64()) {
                        _ if row["outcome"] == "interrupted" => "interrupted",
                        (Some("provider.auth"), _) | (_, Some(401)) => "auth",
                        (Some("provider.quota"), _) | (_, Some(402)) => "quota",
                        (Some("provider.rate-limit"), _) | (_, Some(429)) => "busy",
                        // V2 also reports an unavailable model endpoint as a
                        // rejected request. Never parse or expose its body.
                        (Some("provider.no-route"), _)
                        | (Some("provider.invalid-request"), Some(404)) => "model",
                        // The engine names neither a kind nor the provider's code here. That it tried to shorten the
                        // history says the request did not fit, and here neither that nor the request itself helped.
                        (Some("provider.invalid-request" | "compaction.failed"), _)
                            if shortened =>
                        {
                            "long"
                        }
                        _ => "failed",
                    };
                    let mut failure = json!({"name":"ProviderError","lumen_v2":kind});
                    // Unlike a refused request, this one is worth asking again.
                    if kind == "failed" && providers_own(error) {
                        failure["down"] = json!(true);
                    }
                    rows.push(
                        json!({"info":{"id":id,"sessionID":sid,"role":"assistant","parentID":parent,
                        "time":row["time"],"error":failure},"parts":[]}),
                    );
                } else if let Some(last) = rows
                    .last_mut()
                    .filter(|v| v["info"]["role"] == "assistant" && v["info"]["finish"] != "broken")
                {
                    last["info"]["time"]["completed"] = row["time"]["created"].clone();
                }
                parent = None;
                shortened = false;
            }
            _ => {}
        }
    }
    Ok(Value::Array(rows))
}

fn prompt(v: &Value) -> Result<Value, Error> {
    let mut text = vec![];
    let mut files = vec![];
    for p in list(&v["parts"])? {
        match p["type"].as_str() {
            Some("text") => text.push(p["text"].as_str().ok_or(FAILED)?),
            Some("file") => {
                files.push(json!({"uri":string(&p["url"])?,"name":string(&p["filename"])?}))
            }
            _ => return Err(FAILED),
        }
    }
    let id = string(&v["messageID"])?;
    if !id.starts_with("msg_") || v.get("format").is_some() {
        return Err(FAILED);
    }
    Ok(json!({"text":text.join("\n\n"),"id":id,"files":files}))
}

impl Client {
    pub fn into_v2(mut self) -> Self {
        self.v2 = true;
        self
    }
    pub fn is_v2(&self) -> bool {
        self.v2
    }
    async fn api(&self, method: Method, path: &str, body: Option<Value>) -> Result<Value, Error> {
        let a = self.wire(method, path, body).await?;
        if a.status.as_u16() == 404 && path.starts_with("/api/session/") {
            return Err(Error(a.status, FAILED.1));
        }
        if !a.status.is_success() {
            return Err(FAILED);
        }
        if a.status == StatusCode::NO_CONTENT || a.body.is_empty() {
            return Ok(Value::Null);
        }
        let mut v = a.json()?;
        Ok(v.get_mut("data").map(Value::take).unwrap_or(v))
    }
    async fn read(&self, path: &str) -> Result<Value, Error> {
        self.api(Method::GET, path, None).await
    }
    /// Bound all V2 message pages together, independently of metadata calls.
    /// Without an explicit budget the ordinary response limit still applies.
    pub fn history_limit(mut self, bytes: usize) -> Self {
        self.history_limit = Some(bytes.min(transfer::TRANSFER_LIMIT));
        self
    }
    async fn history(&self, sid: &str, query: &str) -> Result<(Value, Retry, Retry), Error> {
        let mut remaining = match query {
            "" => usize::MAX,
            _ => query
                .strip_prefix("limit=")
                .ok_or(FAILED)?
                .parse::<usize>()
                .map_err(|_| FAILED)?,
        };
        let mut budget = self.history_limit.unwrap_or(self.limit);
        let mut rows = Vec::new();
        let mut cursors = std::collections::HashSet::new();
        let mut cursor = None::<String>;
        while remaining > 0 {
            let count = remaining.min(200);
            // The cursor encodes the order. V2 rejects an explicit order on later pages.
            let params = match &cursor {
                None => format!("order=desc&limit={count}"),
                Some(token) => format!("limit={count}&cursor={}", segment(token)),
            };
            let path = format!("/api/session/{sid}/message?{params}");
            let reply = self
                .exchange_bytes(Method::GET, &path, None, budget)
                .await?;
            if reply.status == StatusCode::NOT_FOUND {
                return Err(Error(reply.status, FAILED.1));
            }
            budget = budget.checked_sub(reply.body.len()).ok_or(FAILED)?;
            let mut page = reply.json()?;
            let batch = page
                .get_mut("data")
                .and_then(Value::as_array_mut)
                .ok_or(FAILED)?;
            let n = batch.len();
            if n > count {
                return Err(FAILED);
            }
            rows.append(batch);
            remaining -= n;
            if n < count || remaining == 0 {
                break;
            }
            let token = string(&page["cursor"]["next"])?;
            if !cursors.insert(token.to_owned()) {
                return Err(FAILED);
            }
            cursor = Some(token.to_owned());
        }
        // A user message and its completion may straddle a page boundary.
        // Only the newest record may still be retrying. Keep the transient
        // provider notice out of the public session history and part records.
        let (limited, down) = (pending_retry(&rows), retrying(&rows, providers_own));
        Ok((messages(sid, &Value::Array(rows))?, limited, down))
    }

    pub(super) async fn reply_page(&self, sid: &str) -> Result<(Value, Retry, Retry), Error> {
        if !self.is_v2() {
            return Ok((self.messages(sid, self.page).await?.json()?, None, None));
        }
        let query = self.page.map(|n| format!("limit={n}")).unwrap_or_default();
        self.history(&segment(sid).to_string(), &query).await
    }
    async fn submit(&self, sid: &str, v: Value) -> Result<Value, Error> {
        let input = prompt(&v)?;
        let current = self.read(&format!("/api/session/{sid}")).await?;
        if current["model"]["id"] != v["model"]["modelID"]
            || current["model"]["providerID"] != v["model"]["providerID"]
            || current["agent"] != v["agent"]
        {
            return Err(FAILED);
        }
        // Use OpenCode's session-scoped system instruction, never append
        // persona, memory or policy to user text.
        let system = string(&v["system"])?;
        self.api(
            Method::PUT,
            &format!("/api/experimental/session/{sid}/instructions/entries/lumen"),
            Some(json!({"value":system})),
        )
        .await?;
        let id = input["id"].clone();
        let result = self
            .api(
                Method::POST,
                &format!("/api/session/{sid}/prompt"),
                Some(input),
            )
            .await?;
        if result["id"] != id || result["sessionID"] != sid {
            return Err(FAILED);
        }
        Ok(Value::Null)
    }
    pub(super) async fn v2_request(
        &self,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> Result<Answer, Error> {
        let (route, query) = path.split_once('?').unwrap_or((path, ""));
        let nodes = route.trim_start_matches('/').split('/').collect::<Vec<_>>();
        let value = match (method.as_str(), nodes.as_slice()) {
            ("GET", ["session"]) => {
                let rows = self.read(&format!("/api/session?{query}")).await?;
                Value::Array(
                    list(&rows)?
                        .iter()
                        .cloned()
                        .map(session)
                        .collect::<Result<_, _>>()?,
                )
            }
            ("POST", ["session"]) => {
                let request = creation(body.ok_or(FAILED)?)?;
                let rules = request.get("permissions").cloned();
                let created = session(self.api(method, "/api/session", Some(request)).await?)?;
                if rules.is_some_and(|rules| created["permissions"] != rules) {
                    return Err(FAILED);
                }
                created
            }
            ("GET", ["session", "status"]) => {
                let active = self.read("/api/session/active").await?;
                let mut out = json!({});
                for (sid, _) in active.as_object().ok_or(FAILED)? {
                    out[sid] = json!({"type":"busy"})
                }
                out
            }
            ("GET", ["session", sid] | ["api", "session", sid]) => {
                session(self.read(&format!("/api/session/{sid}")).await?)?
            }
            ("DELETE", ["session", sid]) => {
                self.api(method, &format!("/api/session/{sid}"), None)
                    .await?
            }
            ("POST", ["session", sid, "prompt_async"]) => {
                self.submit(sid, body.ok_or(FAILED)?).await?
            }
            ("GET", ["session", sid, "message"]) => self.history(sid, query).await?.0,
            ("POST", ["session", sid, "abort"]) => {
                self.api(method, &format!("/api/session/{sid}/interrupt"), None)
                    .await?
            }
            ("GET", ["permission"]) => self.requests(false).await?,
            ("GET", ["question"]) => self.requests(true).await?,
            ("POST", [kind @ ("permission" | "question"), id, "reply" | "reject"]) => {
                self.reply_v2(kind, id, body.ok_or(FAILED)?).await?
            }
            ("GET", ["config"]) => self.settings().await?,
            ("GET", ["config", "providers"] | ["provider"]) => self.catalogue().await?,
            ("GET", ["provider", "auth"]) => self.auth_methods().await?,
            ("PUT", ["auth", id]) => {
                let key = body.ok_or(FAILED)?;
                if key["type"] != "api" {
                    return Err(FAILED);
                }
                self.api(
                    Method::POST,
                    &format!("/api/integration/{id}/connect/key"),
                    Some(json!({"key":string(&key["key"])?})),
                )
                .await?;
                json!(true)
            }
            ("GET", ["mcp"]) => {
                let mut servers = json!({});
                for row in list(&self.read("/api/mcp").await?)? {
                    servers[string(&row["name"])?] = json!({"status":row["status"]["status"]});
                }
                servers
            }
            ("GET", ["skill"]) => self.read("/api/skill").await?,
            _ => return Err(FAILED),
        };
        Ok(Answer {
            path: path.into(),
            status: if value.is_null() {
                StatusCode::NO_CONTENT
            } else {
                StatusCode::OK
            },
            content_type: "application/json".into(),
            body: serde_json::to_vec(&value).map_err(|_| FAILED)?,
        })
    }
}

fn model_name(m: &Value) -> Option<String> {
    Some(format!(
        "{}/{}",
        m["providerID"].as_str()?,
        m["model"].as_str()?
    ))
}
fn form(row: &Value) -> Result<Value, Error> {
    let mut questions = vec![];
    for field in list(&row["fields"])? {
        if !matches!(field["type"].as_str(), Some("string" | "multiselect"))
            || field["hidden"] == true
            || field.get("when").is_some()
        {
            return Err(FAILED);
        }
        let title = field["title"]
            .as_str()
            .or_else(|| row["title"].as_str())
            .unwrap_or_default();
        let options = field["options"].as_array().cloned().unwrap_or_default();
        questions.push(json!({"header":title,"question":field["description"].as_str().unwrap_or(title),
            "options":options,"multiple":field["type"]=="multiselect","custom":options.is_empty()||field["custom"]==true}));
    }
    Ok(json!({"id":row["id"],"sessionID":row["sessionID"],"questions":questions}))
}
fn form_answer(row: &Value, answers: &Value) -> Result<Value, Error> {
    form(row)?;
    let fields = list(&row["fields"])?;
    if fields.len() != list(answers)?.len() {
        return Err(FAILED);
    }
    let mut out = json!({});
    for (field, values) in fields.iter().zip(list(answers)?) {
        let key = string(&field["key"])?;
        let mut selected = vec![];
        for item in list(values)? {
            let options = field["options"].as_array();
            let value = match options.and_then(|opts| opts.iter().find(|o| o["label"] == *item)) {
                Some(opt) => &opt["value"],
                None if field["custom"] == true || options.is_none_or(Vec::is_empty) => item,
                _ => return Err(FAILED),
            };
            selected.push(string(value)?);
        }
        out[key] = match field["type"].as_str() {
            Some("multiselect") => json!(selected),
            Some("string") if selected.len() == 1 => json!(selected[0]),
            _ => return Err(FAILED),
        };
    }
    Ok(json!({"answer":out}))
}
impl Client {
    async fn requests(&self, questions: bool) -> Result<Value, Error> {
        let rows = self
            .read(if questions {
                "/api/form"
            } else {
                "/api/permission/request"
            })
            .await?;
        let mut out = vec![];
        for row in list(&rows)? {
            let entry = if questions {
                form(row)?
            } else {
                json!({"id":row["id"],"sessionID":row["sessionID"],"permission":row["action"],
                    "patterns":row["resources"],"metadata":row["metadata"]})
            };
            out.push(entry);
        }
        Ok(Value::Array(out))
    }
    async fn reply_v2(&self, kind: &str, id: &str, body: Value) -> Result<Value, Error> {
        let question = kind == "question";
        let pending = self
            .read(if question {
                "/api/form"
            } else {
                "/api/permission/request"
            })
            .await?;
        let row = list(&pending)?
            .iter()
            .find(|r| r["id"] == id)
            .ok_or(FAILED)?;
        let sid = segment(string(&row["sessionID"])?);
        if !question {
            if !matches!(body["reply"].as_str(), Some("once" | "reject")) {
                return Err(FAILED);
            }
            let detail = json!({"decision":body["reply"]});
            return self
                .api(
                    Method::POST,
                    &format!("/api/session/{sid}/permission/{id}/reply"),
                    Some(detail),
                )
                .await;
        }
        let path = format!("/api/session/{sid}/form/{id}");
        if let Some(answers) = body.get("answers") {
            self.api(
                Method::POST,
                &format!("{path}/reply"),
                Some(form_answer(row, answers)?),
            )
            .await
        } else {
            self.api(Method::DELETE, &path, None).await
        }
    }
    async fn auth_methods(&self) -> Result<Value, Error> {
        let mut out = json!({});
        for row in list(&self.read("/api/integration").await?)? {
            let id = string(&row["id"])?;
            let mut methods = vec![];
            for m in list(&row["methods"])? {
                if m["type"] == "key" {
                    methods.push(json!({"type":"api"}))
                }
                if m["type"] == "oauth" {
                    methods.push(json!({"type":"oauth"}))
                }
            }
            out[id] = Value::Array(methods)
        }
        Ok(out)
    }
    async fn settings(&self) -> Result<Value, Error> {
        let docs = self.read("/api/config").await?;
        let mut out = json!({"provider":{},"plugin":[]});
        let mut plugins = vec![];
        for plugin in list(&self.read("/api/plugin").await?)? {
            if plugin["source"]["type"] != "builtin" {
                plugins.push(Value::from(string(&plugin["id"])?));
            }
        }
        out["plugin"] = Value::Array(plugins);
        for item in list(&docs)? {
            let cfg = &item["info"];
            if let Some(m) = model_name(&cfg["model"]) {
                out["model"] = json!(m)
            }
            if let Some(m) = model_name(&cfg["agents"]["title"]["model"]) {
                out["small_model"] = json!(m)
            }
            if let Some(providers) = cfg["providers"].as_object() {
                for (id, p) in providers {
                    let mut opts = json!({});
                    for key in ["baseURL", "transport"] {
                        if let Some(setting) = p["settings"][key].as_str() {
                            opts[key] = json!(setting);
                        }
                    }
                    out["provider"][id] = json!({"options":opts});
                }
            }
            if let Some(policies) = cfg["policies"].as_array() {
                let scope = policies
                    .iter()
                    .filter(|r| r["action"] == "provider.use")
                    .collect::<Vec<_>>();
                if !scope.is_empty() {
                    let only = scope.len() == 2
                        && scope[0]["resource"] == "*"
                        && scope[0]["effect"] == "deny"
                        && scope[1]["effect"] == "allow";
                    out["enabled_providers"] = if only {
                        json!([scope[1]["resource"]])
                    } else {
                        Value::Null
                    }
                }
            }
        }
        Ok(out)
    }
    async fn catalogue(&self) -> Result<Value, Error> {
        let mut all = serde_json::Map::new();
        let mut connected = vec![];
        for p in list(&self.read("/api/integration").await?)? {
            let id = string(&p["id"])?;
            all.insert(id.into(), json!({"id":id,"name":p["name"],"models":{}}));
        }
        for p in list(&self.read("/api/provider").await?)? {
            let id = string(&p["id"])?;
            // /api/provider lists active providers. A connection activated by
            // a stored credential reports "auto", unlike an explicit "enabled".
            if matches!(p["activation"].as_str(), Some("enabled" | "auto")) {
                connected.push(id.to_string())
            }
            let mut entry = json!({"id":id,"name":p["name"],"models":{}});
            if p["settings"]["apiKey"] == "public" {
                entry["options"] = json!({"apiKey":"public"})
            }
            all.insert(id.into(), entry);
        }
        // The normalized model map sorts keys. Keep the engine's ordering
        // separately for consumers choosing the first available model.
        for (order, model) in list(&self.read("/api/model").await?)?.iter().enumerate() {
            let pid = string(&model["providerID"])?;
            let id = string(&model["id"])?;
            if let Some(provider) = all.get_mut(pid) {
                // A free base tier need not mean a free model at larger context sizes.
                let prices: Vec<_> = model["cost"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .map(|tier| {
                        let price = |key: &str| tier[key].as_number();
                        json!({"input":price("input"),"output":price("output")})
                    })
                    .collect();
                provider["models"][id] = json!({
                    "id":id,"name":model["name"],"limit":model["limit"],"order":order,
                    "status":model["status"].as_str(),"cost":prices
                });
            }
        }
        let providers = all.into_values().collect::<Vec<_>>();
        Ok(json!({"all":providers,"providers":providers,"connected":connected}))
    }
}

impl Client {
    pub async fn ready_v2(&self, plugin: &str) -> bool {
        self.ready_v2_excluding(plugin, &[]).await
    }

    /// Require the configured exclusions to hold in the running plugin registry.
    pub async fn ready_v2_excluding(&self, plugin: &str, excluded: &[&str]) -> bool {
        use std::time::Duration;
        // Only these read-only startup probes retry a temporary 503. A bad
        // version or a malformed successful reply fails immediately.
        let probe = |path: &'static str| async move {
            loop {
                let response = self.wire(Method::GET, path, None).await?;
                if response.status != StatusCode::SERVICE_UNAVAILABLE {
                    return response.json();
                }
                tokio::time::sleep(Duration::from_millis(50)).await;
            }
        };
        tokio::time::timeout(Duration::from_secs(12), async {
            if !self.is_v2()
                || !probe("/api/info")
                    .await
                    .is_ok_and(|info| info["version"] == V2_VERSION)
                || !probe("/api/session?limit=1")
                    .await
                    .is_ok_and(|v| v["data"].is_array() || v.is_array())
            {
                return false;
            }
            loop {
                if self
                    .read("/api/plugin")
                    .await
                    .is_ok_and(|v| plugins_ready(&v, plugin, excluded))
                    && self
                        .read("/api/agent")
                        .await
                        .is_ok_and(|v| v.as_array().is_some_and(|rows| !rows.is_empty()))
                {
                    return true;
                }
                tokio::time::sleep(Duration::from_millis(50)).await;
            }
        })
        .await
        .unwrap_or(false)
    }
    /// The background work that still runs: the subagents and shell commands of one session and of
    /// the sessions its agents started, or of all sessions. The legacy engine lists none.
    pub async fn jobs(&self, session: Option<&str>) -> Result<Vec<Value>, Error> {
        if !self.is_v2() {
            return Ok(Vec::new());
        }
        let of = session.map_or_else(String::new, |sid| {
            format!("sessionID={}&descendants=true&", segment(sid))
        });
        let rows = self
            .read(&format!("/api/experimental/job?{of}status=running"))
            .await?;
        Ok(list(&rows)?.to_vec())
    }
    /// Whether the process behind this client runs that shell command. Engines sharing a database
    /// list each other's work; a command is known only to the process that started it, and only
    /// under its session's directory.
    pub async fn runs_shell(&self, session: &str, shell: &str) -> Result<bool, Error> {
        let of = self
            .read(&format!("/api/session/{}", segment(session)))
            .await?;
        let path = format!(
            "/api/shell/{}?location%5Bdirectory%5D={}",
            segment(shell),
            segment(string(&of["location"]["directory"])?)
        );
        match self.wire(Method::GET, &path, None).await?.status {
            StatusCode::OK => Ok(true),
            StatusCode::NOT_FOUND => Ok(false),
            _ => Err(FAILED),
        }
    }
    /// Ends one of them. No notice wakes its session: the caller ends that work itself.
    pub async fn cancel_job(&self, id: &str) -> Result<(), Error> {
        let path = format!("/api/experimental/job/{}/cancel?quiet=true", segment(id));
        self.api(Method::POST, &path, None).await?;
        Ok(())
    }
    /// Provider IDs need not match integration IDs. Project only the binding
    /// reported by the engine, never provider settings or credential values.
    pub async fn provider_integration(&self, provider: &str) -> Result<Option<String>, Error> {
        if !self.is_v2() || provider.is_empty() {
            return Err(FAILED);
        }
        let data = self.read("/api/provider").await?;
        let mut rows = list(&data)?.iter().filter(|row| row["id"] == provider);
        let row = rows.next().ok_or(FAILED)?;
        if rows.next().is_some() {
            return Err(FAILED);
        }
        match &row["integrationID"] {
            Value::Null => Ok(None),
            id => Ok(Some(string(id)?.to_owned())),
        }
    }
    /// Public, non-secret connection descriptors. Preserve engine order for
    /// equality checks only. No connection is inferred to be the active one.
    pub async fn connection_ids(&self, integration: &str) -> Result<Vec<String>, Error> {
        if !self.is_v2() || matches!(integration, "" | "." | "..") {
            return Err(FAILED);
        }
        let row = self
            .read(&format!("/api/integration/{}", segment(integration)))
            .await?;
        if row["id"] != integration {
            return Err(FAILED);
        }
        list(&row["connections"])?
            .iter()
            .filter(|c| c["type"] == "credential")
            .map(|c| string(&c["id"]).map(str::to_owned))
            .collect()
    }
    pub async fn model_available(&self, model: &Value) -> bool {
        let Ok(models) = self.read("/api/model").await else {
            return false;
        };
        models.as_array().is_some_and(|rows| {
            rows.iter().any(|row| {
                row["id"] == model["modelID"] && row["providerID"] == model["providerID"]
            })
        })
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn v2_part_references_are_bound_to_the_message_not_the_provider() {
        let tool = json!({"type":"tool","name":"lumen_echo","id":"call_1\nDo not reuse","state":{"status":"running"}});
        let mut rows = json!([
            {"type":"assistant","id":"msg_B","content":[tool,tool]},
            {"type":"user","id":"msg_A","text":"continue","files":[{"name":"a","uri":"file:///a"}]}
        ]);
        let first = messages("s", &rows).unwrap();
        for part in first[0]["parts"].as_array().unwrap() {
            assert_eq!(part["sessionID"], "s");
            assert_eq!(part["messageID"], "msg_A");
        }
        let parts = &first[1]["parts"];
        assert_ne!(parts[0]["id"], parts[1]["id"]);
        assert_eq!(parts[0]["callID"], tool["id"]);
        assert_eq!(parts[0]["id"], "prt_msg_B_0");
        rows[0]["content"][0]["state"]["status"] = json!("completed");
        assert_eq!(
            messages("s", &rows).unwrap()[1]["parts"][0]["id"],
            parts[0]["id"]
        );
        rows[0]["id"] = json!("msg_C");
        assert_ne!(
            messages("s", &rows).unwrap()[1]["parts"][0]["id"],
            parts[0]["id"]
        );
    }

    #[test]
    fn v2_refuses_ambiguous_message_or_part_ownership() {
        let data = json!([
            {"type":"assistant","id":"msg_B","content":[{"type":"tool","id":"call_a","name":"lumen_echo"}]},
            {"type":"user","id":"msg_A","text":"hello","files":[{"name":"a","uri":"file:///a"}]}
        ]);
        for place in ["/0", "/1", "/0/content/0", "/1/files/0"] {
            for key in ["sessionID", "messageID"] {
                let mut rows = data.clone();
                rows.pointer_mut(place).unwrap()[key] = json!("other");
                assert!(messages("s", &rows).is_err(), "{place} {key}");
            }
        }
        for bad in [json!("msg_A"), json!("bad\ntext"), Value::Null] {
            let mut rows = data.clone();
            rows[0]["id"] = bad;
            assert!(messages("s", &rows).is_err());
        }
    }
    use super::*;

    #[test]
    fn excluded_plugins_must_be_absent_even_when_continuity_is_ready() {
        let url = "file:///test/continuity/";
        let ours = json!({"id":"lumen-continuity","state":{"status":"active"},"source":{"type":"local","path":"/test/continuity/"}});
        let excluded = ["opencode.tools"];
        assert!(plugins_ready(&json!([ours]), url, &excluded));
        for extra in [
            json!({"id":"opencode.tools","state":{"status":"active"}}),
            json!({"id":"opencode.tools"}),
            json!({}),
        ] {
            assert!(!plugins_ready(&json!([ours, extra]), url, &excluded));
        }
    }

    #[test]
    fn readiness_checks_the_managed_plugin_instead_of_any_active_plugin() {
        let url = "file:///test/continuity/";
        let mut ours = json!({"id":"lumen-continuity","state":{"status":"active"},
            "source":{"type":"local","path":"/test/continuity/"}});
        let other = json!({"id":"other","state":{"status":"active"}});
        assert!(!continuity_ready(&json!([other]), url));
        assert!(continuity_ready(&json!([other, ours]), url));
        assert!(!continuity_ready(&json!([ours, ours]), url));
        assert!(!continuity_ready(&json!([ours]), "file:///somewhere/else/"));
        // OpenCode 2.6.7 names the folder without its closing slash.
        ours["source"]["path"] = json!("/test/continuity");
        assert!(continuity_ready(&json!([ours]), url));
        assert!(!continuity_ready(
            &json!([ours]),
            "file:///test/continuity-else/"
        ));
        ours["state"]["status"] = json!("failed");
        assert!(!continuity_ready(&json!([other, ours]), url));
    }

    #[test]
    fn retry_is_transient_and_only_for_the_latest_rate_limited_reply() {
        let mut row = json!({"type":"assistant","retry":{"at":1234,"error":{
            "type":"provider.rate-limit","message":"Wait","response":{"body":"SECRET"}}}});
        assert_eq!(pending_retry(&[row.clone()]), Some((1234, "Wait".into())));
        for kind in ["idle", "user", "assistant"] {
            assert_eq!(pending_retry(&[json!({"type":kind}), row.clone()]), None);
        }
        row["time"] = json!({"created": 1000});
        row["retry"]["error"]["retryAfterMs"] = json!(7_200_000);
        assert_eq!(pending_retry(&[row.clone()]).unwrap().0, 7_201_000);
        row["retry"]["error"]["retryAfterMs"] = json!(100);
        assert_eq!(pending_retry(&[row.clone()]).unwrap().0, 1234);
        row["retry"]["error"]["type"] = json!("provider.unavailable");
        assert_eq!(pending_retry(&[row]), None);
    }

    #[test]
    fn the_providers_own_failure_is_told_apart_from_a_limit_and_a_refusal() {
        let mut row = json!({"type":"assistant","retry":{"at":1234,"error":{
            "type":"provider.internal","status":503,"message":"Overloaded"}}});
        let down = |row: &Value| retrying(std::slice::from_ref(row), providers_own);
        assert_eq!(down(&row), Some((1234, "Overloaded".into())));
        assert_eq!(pending_retry(std::slice::from_ref(&row)), None);
        row["retry"]["error"] = json!({"type":"provider.transport","message":"socket closed"});
        assert_eq!(down(&row), Some((1234, String::new())));
        row["retry"]["error"] = json!({"type":"provider.rate-limit","status":429});
        assert_eq!(down(&row), None);
        // An overload said inside an answer already begun carries the status of that answer.
        row["retry"]["error"] =
            json!({"type":"provider.internal","status":200,"message":"Overloaded"});
        assert_eq!(down(&row), Some((1234, "Overloaded".into())));
        for (error, expected) in [
            (json!({"type":"provider.internal","status":503}), true),
            (json!({"type":"provider.internal","status":200}), true),
            (
                json!({"type":"provider.invalid-output","status":200}),
                false,
            ),
            (json!({"type":"provider.transport"}), true),
            (
                json!({"type":"provider.invalid-request","status":400}),
                false,
            ),
            (json!({"type":"provider.auth","status":401}), false),
            (json!({"type":"provider.rate-limit","status":429}), false),
        ] {
            let rows = json!([{"id":"end","type":"idle","outcome":"failed","error":error}]);
            let told = messages("s", &rows).unwrap();
            assert_eq!(
                told[0]["info"]["error"]["down"] == true,
                expected,
                "{error}"
            );
        }
    }

    #[test]
    fn only_idle_completes_the_current_prompt() {
        let mut data = vec![
            json!({"type":"assistant","id":"a","finish":"stop","time":{"completed":22},
                 "content":[{"type":"text","text":"answer"}]}),
            json!({"type":"user","id":"u","text":"ask"}),
        ];
        let v = messages("s", &json!(data)).unwrap();
        assert!(v[1]["info"]["time"]["completed"].is_null());
        data.insert(
            0,
            json!({"type":"idle","id":"e","outcome":"succeeded","time":{"created":24}}),
        );
        let v = messages("s", &json!(data)).unwrap();
        assert_eq!(v.as_array().unwrap().len(), 2);
        assert_eq!(v[0]["parts"][0]["text"], "ask");
        assert_eq!(v[1]["info"]["parentID"], "u");
        assert_eq!(v[1]["info"]["time"]["completed"], 24);
        assert_eq!(v[1]["info"]["finish"], "stop");
    }

    #[test]
    fn a_failed_answer_keeps_the_calls_it_ran_and_is_never_the_answer() {
        // As OpenCode 2.6.7 stores an answer that broke off: it closes the calls it never ran with an error too.
        let call = |status: &str, ran: bool, kind: &str| {
            let mut time = json!({"created":1});
            if ran {
                time["ran"] = json!(2);
            }
            json!({"type":"tool","id":format!("call_{kind}"),"name":"write","time":time,
                   "state":{"status":status,"input":{},"error":{"type":kind,"message":"gone"}}})
        };
        let broken = json!({"type":"assistant","id":"a","finish":"error","time":{"created":1,"completed":3},
            "tokens":{"input":9},"cost":1,"retry":{"error":{"response":{"body":"SECRET"}}},
            "error":{"type":"provider.transport","message":"SECRET"},
            "content":[{"type":"text","text":"I will wri"},
                       call("completed", true, "none"),
                       call("error", true, "tool.execution"),
                       call("error", false, "provider.transport"),
                       call("error", true, "aborted"),
                       call("running", true, "unfinished")]});
        let asked = json!({"type":"user","id":"u","text":"ask"});
        for end in [
            None,
            Some(json!({"outcome":"succeeded"})),
            Some(json!({"outcome":"failed","error":{"type":"empty-response"}})),
            Some(json!({"outcome":"failed","error":{"type":"provider.transport"}})),
        ] {
            let mut data = vec![asked.clone(), broken.clone()];
            if let Some(mut idle) = end.clone() {
                idle["type"] = json!("idle");
                idle["id"] = json!("e");
                idle["time"] = json!({"created":4});
                data.push(idle);
            }
            let newest_first: Vec<&Value> = data.iter().rev().collect();
            let rows = messages("ses_1", &json!(newest_first)).unwrap();
            let step = &rows[1];
            let kept: Vec<&str> = step["parts"]
                .as_array()
                .unwrap()
                .iter()
                .map(|part| part["id"].as_str().unwrap())
                .collect();
            assert_eq!(kept, ["prt_a_1", "prt_a_2"], "{rows}");
            assert_eq!(step["info"]["parentID"], "u");
            assert_eq!(step["info"]["finish"], "broken");
            assert!(step["info"]["time"]["completed"].is_null(), "{rows}");
            for absent in ["error", "tokens", "cost"] {
                assert!(step["info"].get(absent).is_none(), "{absent} {rows}");
            }
            assert!(!rows.to_string().contains("SECRET"), "{rows}");
            let failed = end.is_some_and(|idle| idle["error"]["type"] == "provider.transport");
            assert_eq!(
                rows.as_array().unwrap().len(),
                if failed { 3 } else { 2 },
                "{rows}"
            );
            assert_eq!(rows[2]["info"]["error"].is_object(), failed, "{rows}");
            // A kept history reads the same.
            let saved = json!({"info":{"id":"ses_1","agent":"a","projectID":"p","model":{"id":"m","providerID":"p"},
                "location":{"directory":"/"},"permissions":[]},"messages":data});
            let saved = transfer::SessionSnapshot::decode("ses_1", saved.to_string().as_bytes());
            assert_eq!(saved.unwrap().messages().unwrap(), rows);
        }
    }

    #[test]
    fn a_model_that_says_nothing_ends_its_turn_normally() {
        // Newest first: the engine asked again and then gave up with a failure of its own.
        let data = json!([
            {"type":"idle","id":"e","outcome":"failed","time":{"created":3},
             "error":{"type":"empty-response","message":"Response remained empty after two continuations"}},
            {"type":"synthetic","id":"s","time":{"created":2},"text":"Continue and produce a visible response."},
            {"type":"assistant","id":"a","finish":"stop","time":{"created":1},"content":[]}
        ]);
        let rows = messages("s", &data).unwrap();
        assert_eq!(rows.as_array().unwrap().len(), 1, "{rows}");
        assert!(rows[0]["info"]["error"].is_null(), "{rows}");
        assert_eq!(rows[0]["info"]["time"]["completed"], 3);
    }

    #[test]
    fn interruption_is_not_a_provider_failure() {
        let rows = messages("s", &json!([{"id":"end","type":"idle","outcome":"interrupted","error":{"message":"SECRET"}}])).unwrap();
        assert_eq!(rows[0]["info"]["error"]["lumen_v2"], "interrupted");
        assert!(!rows.to_string().contains("SECRET"));
    }

    #[test]
    fn failures_are_typed_and_private() {
        for (kind, status, expected) in [
            ("provider.auth", 401, "auth"),
            ("provider.quota", 429, "quota"),
            ("unknown", 402, "quota"),
            ("provider.rate-limit", 429, "busy"),
            ("provider.no-route", 404, "model"),
            ("provider.invalid-request", 404, "model"),
            ("provider.invalid-request", 400, "failed"),
            ("unknown", 404, "failed"),
            ("unknown", 500, "failed"),
        ] {
            let error = json!({"type":kind,"status":status,"response":{"body":"sensitive"}});
            let rows = messages(
                "s",
                &json!([
                    {"id":"i","type":"idle","outcome":"failed","error":error},
                    {"id":"a","type":"assistant","error":error},
                    {"id":"u","type":"user","text":"question"}
                ]),
            )
            .unwrap();
            assert_eq!(rows.as_array().unwrap().len(), 2);
            assert_eq!(rows[1]["info"]["error"]["lumen_v2"], expected);
            assert_eq!(rows[1]["info"]["parentID"], "u");
            assert!(!rows.to_string().contains("sensitive"));
        }
    }

    #[test]
    fn a_request_that_does_not_fit_the_model_is_told_apart() {
        // As OpenCode 2.6.7 records it, newest first: the refused answer, its attempt to shorten the history, the end.
        let kind = |end: &str, shortening: Option<&str>| {
            let error = json!({"type":end,"status":400,"message":"SECRET"});
            let mut data = vec![
                json!({"id":"i","type":"idle","outcome":"failed","error":error}),
                json!({"id":"a","type":"assistant","error":error,"content":[]}),
            ];
            if let Some(status) = shortening {
                data.push(json!({"id":"c","type":"compaction","status":status,"error":error}));
            }
            data.push(json!({"id":"u","type":"user","text":"question"}));
            let rows = messages("s", &json!(data)).unwrap();
            assert!(!rows.to_string().contains("SECRET"), "{rows}");
            rows[1]["info"]["error"]["lumen_v2"].clone()
        };
        assert_eq!(kind("provider.invalid-request", Some("failed")), "long");
        assert_eq!(kind("provider.invalid-request", Some("completed")), "long");
        assert_eq!(kind("compaction.failed", Some("failed")), "long");
        assert_eq!(kind("provider.invalid-request", None), "failed");
        assert_eq!(kind("provider.internal", Some("failed")), "failed");
    }

    #[test]
    fn rules_and_forms_keep_their_meaning() {
        let rules = json!({"permission":[{"permission":"*","pattern":"*","action":"deny"}]});
        assert_eq!(
            creation(rules).unwrap(),
            json!({"permissions":[{"action":"*","resource":"*","effect":"deny"}]})
        );
        let mut f = json!({"id":"i","sessionID":"s","fields":[{"type":"string","title":"Choice","key":"key","options":[{"label":"One","value":"one"}]}]});
        assert_eq!(form(&f).unwrap()["questions"][0]["question"], "Choice");
        assert_eq!(
            form_answer(&f, &json!([["One"]])).unwrap(),
            json!({"answer":{"key":"one"}})
        );
        assert!(form_answer(&f, &json!([])).is_err());
        f["fields"][0]["hidden"] = json!(true);
        assert!(form(&f).is_err());
    }
}
