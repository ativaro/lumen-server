//! taskexec: one turn of a Code project. OpenCode runs in the project's private runtime; this
//! body binds it to the turn: the project and its released materials stay proven, the model
//! provider is reached only through this run's listener (credentials never leave the worker),
//! and the turn has just its project's capabilities.
use super::{Body, hidden, shown};
use crate::{
    api::ApiError,
    code_runtime::{history, transfer, turn_call, turn_materials, turn_origin},
    file_upload::python_json,
    taskexec_engine::{self as engine, Failure, Guard, Progress},
    tool_dispatch::Tools,
    tool_host::Listener,
};
use axum::http::StatusCode;
use reqwest::Method;
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use uuid::Uuid;

const AGENT: &str = "Build and maintain real applications using the project files and normal OpenCode tools. Work only in this private working copy. Only the user applies reviewed changes. Load lumen-code for the project workflow and use other applicable skills. Use only tools exposed in this session and verify their actual results. Give short public progress updates at meaningful milestones in the user's language, without disclosing private reasoning. Finish with a concise final answer describing the actual changes, verified results and any remaining limits. Tool activity alone is not a final answer.";
/// Where the project's commands run: Lumen's computer, the SSH machine the project selected, or nowhere
/// (a selected machine that is no longer there).
const LUMEN_COMPUTER: &str = " Run commands with lumen_computer_run: it is your computer, and its folder is this project (bash, git, node with npm, python with pip, a C toolchain; the internet over HTTPS only). Paths in commands are the project's files. There is no other shell. Do not claim build success without a successful real exit code. An HTTP app must listen on 127.0.0.1:$PORT; the user can open its separate browser preview.";
const SSH_TARGET: &str = " Use lumen_computer_run for commands on the explicitly selected external SSH build machine. Use paths relative to the shell working directory; absolute paths from file tools refer to the server copy. Each command receives the current files and returns changed files after it ends. Do not claim build success without a successful real exit code. An HTTP app must listen on 127.0.0.1:$PORT; the user can open its separate browser preview.";
const NO_TARGET: &str = " The execution target this project selected is not available. Continue creating and editing actual project files with normal file tools. Do not run commands or claim executed tests, builds or a running preview; say that the person can choose another target for this project under Build & Test.";

/// What the engine of a turn may use: the project's files, its own helpers and skills, and the tools Lumen offers it
/// (the one catalogue, the commands of the execution target and the person's connected services, `services` by the
/// name of their connection). Nothing else: OpenCode's own web (`webfetch`, `websearch`, `codesearch`) is not among
/// them, so the network is reached through Lumen's tools only, with their guardrails (decision of 09.12.2026). Only
/// a Build turn edits files, and only with an execution target runs commands.
/// `shell` is the engine's own, which exists only for an SSH machine: on Lumen's computer a command goes
/// through `lumen_computer_run`, where the rule about the network holds.
fn permission(build: bool, shell: bool, services: &[String]) -> Value {
    let mut permission = json!({"*":"deny","external_directory":"deny","lumen_*":"allow"});
    for name in [
        "read",
        "glob",
        "grep",
        "list",
        "lsp",
        "skill",
        "task",
        "todowrite",
        "question",
        // The engine asks before the same call is made again and again; polling a process is no loop.
        "doom_loop",
    ] {
        permission[name] = json!("allow");
    }
    for service in services {
        permission[format!("{service}_*").as_str()] = json!("allow");
    }
    if build {
        permission["edit"] = json!("allow");
        if shell {
            permission["bash"] = json!("allow");
        }
    }
    permission
}

/// Only the final answer in the exported session can be confirmed. The control
/// frame names it rather than carrying a second, possibly divergent copy.
async fn completed(
    response: reqwest::Response,
    sid: String,
    prompt: String,
) -> Result<(Value, lumen_engine::SessionSnapshot), Failure> {
    if !response.status().is_success() {
        return Err(Failure::Shown(format!(
            "OpenCode hat den Auftrag mit HTTP {} beendet.",
            response.status().as_u16()
        )));
    }
    if !response
        .headers()
        .get("content-type")
        .is_some_and(|v| v == transfer::MIME)
    {
        let bytes = axum::body::to_bytes(
            axum::body::Body::from_stream(response.bytes_stream()),
            transfer::CONTROL,
        )
        .await
        .map_err(|_| Failure::Other)?;
        let reply: Value = serde_json::from_slice(&bytes).map_err(|_| Failure::Other)?;
        let error = &reply["info"]["error"];
        if truthy(error) {
            if let Some(text) = engine::provider_reason(error) {
                return Err(shown(text));
            }
            let message = match &error["data"]["message"] {
                Value::Null => error["name"]
                    .as_str()
                    .unwrap_or("Modellanfrage fehlgeschlagen.")
                    .to_owned(),
                Value::String(text) => text.clone(),
                other => other.to_string(),
            };
            return Err(Failure::Shown(format!("OpenCode: {message}")));
        }

        return Err(shown(history::INVALID.1));
    }
    let (control, saved) =
        transfer::receive(axum::body::Body::from_stream(response.bytes_stream()))
            .await
            .map_err(|_| shown(history::INVALID.1))?;
    tokio::task::spawn_blocking(move || {
        let id: String = serde_json::from_slice(&control).ok()?;
        let snapshot = lumen_engine::SessionSnapshot::decode(&sid, &saved).ok()?;
        let mut messages = snapshot.messages().ok()?;
        let at = lumen_engine::asked_at(&messages, &prompt)?;
        let reply = messages.as_array_mut()?.pop()?;
        let info = &reply["info"];
        (info["id"] == id
            && info["sessionID"] == sid
            && info["role"] == "assistant"
            && info["time"]["completed"].as_f64()? > 0.
            && lumen_engine::answers(&prompt, Some(at), info))
        .then_some((reply, snapshot))
    })
    .await
    .map_err(|_| Failure::Other)?
    .ok_or_else(|| shown(history::INVALID.1))
}

/// The final answer of a finished turn; tool activity alone is none.
fn answer(reply: &Value) -> Result<String, Failure> {
    if reply["info"]["finish"] == "length" {
        return Err(shown(
            "Das Modell hat sein Antwortlimit erreicht. Der Code-Auftrag ist nicht abgeschlossen; bitte im Code-Gespräch fortsetzen.",
        ));
    }
    let texts: Vec<&str> = reply["parts"]
        .as_array()
        .ok_or(Failure::Other)?
        .iter()
        .filter(|part| part["type"] == "text" && !truthy(&part["synthetic"]))
        .map(|part| part["text"].as_str().ok_or(Failure::Other))
        .collect::<Result<_, _>>()?;
    let answer = texts.join("\n\n");
    if answer.trim().is_empty() {
        return Err(shown(
            "OpenCode hat keine abschließende Antwort geliefert. Bisherige Dateiänderungen bleiben erhalten; bitte im Code-Gespräch fortsetzen.",
        ));
    }
    Ok(answer)
}

fn truthy(value: &Value) -> bool {
    !matches!(value, Value::Null | Value::Bool(false))
}

/// The messages of the turn's session, read through the project runtime as the app reads them.
struct Messages<'a> {
    client: &'a reqwest::Client,
    url: String,
    token: &'a str,
}

impl Messages<'_> {
    /// The whole list; `None` when it cannot be read (the runtime says no, or does not answer). That is no movement of the
    /// turn and no end of it.
    async fn list(&self) -> Option<Vec<Value>> {
        let response = self
            .client
            .get(&self.url)
            .header("x-lumen-turn-progress", "1")
            .bearer_auth(self.token)
            .send()
            .await
            .ok()?;
        if !response.status().is_success() {
            return None;
        }
        match serde_json::from_slice(&response.bytes().await.ok()?).ok()? {
            Value::Array(list) => Some(list),
            _ => None,
        }
    }

    /// The ids of the messages the session holds now.
    async fn ids(&self) -> Option<HashSet<String>> {
        let list = self.list().await?;
        Some(
            list.iter()
                .filter_map(|message| message_id(message).map(str::to_owned))
                .collect(),
        )
    }
}

fn message_id(message: &Value) -> Option<&str> {
    message["info"]["id"].as_str()
}

/// The turn's hold on the one rule of every run (`LIMITS`), the same as for any run: ten minutes without a change of the
/// session, 500 model steps or 5 million tokens end it with the rule's own text. It returns only then. A session keeps
/// the turns before this one, so `earlier`, the ids of its messages when the turn began, do not count; without them
/// nothing can be told apart and only the standstill ends the turn. The turn's own answer ends the exchange.
async fn limit_reached(
    messages: &Messages<'_>,
    earlier: Option<HashSet<String>>,
    progress: Progress,
    every: Duration,
) -> Failure {
    let rule = Mutex::new(progress);
    // Every message counts once by its id however often the list is read; an unchanged list is no movement.
    let reading = async {
        loop {
            tokio::time::sleep(every).await;
            let (Some(earlier), Some(list)) = (&earlier, messages.list().await) else {
                continue;
            };
            let new = list
                .into_iter()
                .filter(|message| !message_id(message).is_some_and(|id| earlier.contains(id)))
                .collect();
            if let Ok(Err(text)) = rule
                .lock()
                .map(|mut rule| rule.messages(&Value::Array(new)))
            {
                return shown(text);
            }
        }
    };
    // Looked at on its own, so that a read that does not answer does not hold the standstill back.
    let standing = async {
        loop {
            tokio::time::sleep(every).await;
            if let Ok(Err(text)) = rule.lock().map(|rule| rule.check()) {
                return shown(text);
            }
        }
    };
    tokio::select! {
        failure = reading => failure,
        failure = standing => failure,
    }
}

/// What the engine may ask of a granted MCP command on the execution target, by its result field.
const STDIO_RESULTS: [(&str, &str); 7] = [
    ("tools/list", "tools"),
    ("tools/call", "content"),
    ("resources/list", "resources"),
    ("resources/templates/list", "resourceTemplates"),
    ("resources/read", "contents"),
    ("prompts/list", "prompts"),
    ("prompts/get", "messages"),
];
/// A command that was refused or ended: the engine reads the connection as ended.
const ENDED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Werkzeugverbindung ist beendet.",
);

/// The MCP commands of the explicitly selected execution target with the fingerprint they were granted under. They are
/// the turn's own connection to its project's target, next to the tools of the one catalogue (`Tools`): the grant stays
/// bound to the target, and a changed target ends the turn.
struct Commands {
    body: Arc<Body>,
    entry: Uuid,
    /// The relay of this turn at the runtime; its end closes the commands.
    identity: Uuid,
    stdio: Value,
    kept: Mutex<Option<Instant>>,
}

impl Commands {
    /// One runtime call of this turn's project under its saved head.
    async fn runtime(
        &self,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> Result<Value, ApiError> {
        let mut tx = self.body.db.mcp_actor(self.body.actor).await?;
        let head = crate::code_preview::head(&mut tx, self.entry).await?;
        tx.commit().await?;
        crate::code_runtime::tool(self.body.actor, self.entry, &head, method, path, body).await
    }

    /// The granted commands stay bound to the selected execution target; a changed target ends the turn.
    /// Asked at most every five seconds.
    async fn keepalive(&self) -> Result<(), Failure> {
        if !self.stdio["names"]
            .as_array()
            .is_some_and(|names| !names.is_empty())
        {
            return Ok(());
        }
        let due = self
            .kept
            .lock()
            .map(|kept| kept.is_none_or(|at| at.elapsed() > Duration::from_secs(5)))
            .unwrap_or(true);
        if !due {
            return Ok(());
        }
        let current = self
            .runtime(
                Method::POST,
                &format!("stdio/{}/keepalive", self.identity),
                Some(json!({"fingerprint":self.stdio["fingerprint"]})),
            )
            .await
            .map_err(hidden)?;
        if current != self.stdio {
            return Err(shown(
                "Die Ausführungsumgebung wurde geändert. Bitte erneut senden.",
            ));
        }
        if let Ok(mut kept) = self.kept.lock() {
            *kept = Some(Instant::now());
        }
        Ok(())
    }

    /// One request to a granted command on the execution target, while the turn's guard holds.
    async fn relay(&self, tools: &Tools, data: &Value) -> Result<Value, ApiError> {
        tools.validate().await?;
        let (name, method) = (
            data["name"].as_str().ok_or(ENDED)?,
            data["method"].as_str().ok_or(ENDED)?,
        );
        if !Body::watched(&self.body.row()) {
            let mut tx = self.body.actor().await.map_err(|_| ENDED)?;
            if crate::acts::exposed(&mut tx, self.body.id).await? {
                return Err(ApiError(StatusCode::FORBIDDEN, crate::acts::CLOSED));
            }
            tx.commit().await?;
        }
        let field = STDIO_RESULTS.iter().find(|(known, _)| *known == method);
        let granted = self.stdio["names"]
            .as_array()
            .is_some_and(|names| names.iter().any(|granted| granted == name));
        let (Some((_, field)), true) = (field, granted) else {
            return Err(ENDED);
        };
        let result = self
            .runtime(
                Method::POST,
                &format!("stdio/{}/{name}", self.identity),
                Some(json!({"fingerprint":self.stdio["fingerprint"],"method":method,"params":data["params"]})),
            )
            .await?;
        tools.validate().await?;
        // Only a result of the asked kind passes; anything else ends the connection.
        if !result[*field].is_array() {
            return Err(ENDED);
        }
        Ok(result)
    }
}

/// The turn's stored binding and what stays proven while it runs.
struct Turn {
    body: Arc<Body>,
    entry: Uuid,
    head: String,
    lineage: Vec<String>,
    configuration: Value,
}

impl Guard for Turn {
    async fn check(&self) -> Result<(), Failure> {
        let body = &self.body;
        Body::check(body).await?;
        let mut tx = body.actor().await?;
        turn_origin(&mut tx, body.id, self.entry)
            .await
            .map_err(hidden)?;
        if crate::code_preview::head(&mut tx, self.entry)
            .await
            .map_err(hidden)?
            != self.head
        {
            return Err(hidden(history::INVALID));
        }
        turn_materials(
            &mut tx,
            body.db.origin(),
            self.entry,
            None,
            Some(self.lineage.clone()),
        )
        .await
        .map_err(hidden)?;
        tx.commit().await?;
        if engine::config(&body.db, body.actor).await? != self.configuration {
            return Err(shown(
                "Die Modellanbindung wurde geändert. Bitte erneut senden.",
            ));
        }
        engine::origin(&body.db, body.actor, &self.configuration)
            .await
            .map_err(|_| shown(crate::provider::NOT_APPROVED))
    }
    async fn progress(&self, text: &str) -> Result<(), Failure> {
        self.check().await?;
        Body::progress(&self.body, text).await
    }
}

impl Body {
    /// Commit the answer or save a private wait for this turn's delegated work.
    pub(super) async fn coding(self: &Arc<Self>) -> Result<(), Failure> {
        let task = self.row();
        let mut tx = self.actor().await?;
        let (entry, session, mode, wake): (Uuid, String, String, Option<Value>) = sqlx::query_as(
            "SELECT entry_id,session_id,mode,wake_origin FROM code_native_turns WHERE task_id=$1",
        )
        .bind(self.id)
        .fetch_one(tx.connection())
        .await?;
        history::lock(&mut tx, entry).await.map_err(hidden)?;
        turn_origin(&mut tx, self.id, entry).await.map_err(hidden)?;
        let lineage = turn_materials(&mut tx, self.db.origin(), entry, Some(&session), None)
            .await
            .map_err(hidden)?;
        let head = crate::code_preview::head(&mut tx, entry)
            .await
            .map_err(hidden)?;
        if wake
            .as_ref()
            .is_some_and(|origin| origin["lineage"] != json!(lineage))
        {
            return Err(hidden(history::INVALID));
        }
        let checkpoint = (self.generation > 1).then(|| task["engine_trace"]["code_wait"].clone());
        if checkpoint.as_ref().is_some_and(|wait| wait["head"] != head) {
            return Err(hidden(history::INVALID));
        }
        let own = Some((self.id, self.generation));
        let prior = history::History::load(&mut tx, entry, &session, own)
            .await
            .map_err(hidden)?;
        tx.commit().await?;
        let (prior, previous, saved) = tokio::task::spawn_blocking(move || {
            let (previous, snapshot) = prior.restore().map_err(hidden)?;
            if wake.is_some_and(|origin| origin["parent_snapshot"] != json!(previous)) {
                return Err(hidden(history::INVALID));
            }
            let snapshot = match checkpoint {
                Some(wait) => Some(prior.resume(previous, &wait).map_err(hidden)?),
                None => snapshot,
            };
            let saved = snapshot
                .map(|s| s.encode())
                .transpose()
                .map_err(|_| hidden(history::INVALID))?;
            Ok::<_, Failure>((prior, previous, saved))
        })
        .await
        .map_err(|_| Failure::Other)??;
        let materials: Vec<Value> = task["attachments"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|row| json!({"id":row["id"],"kind":row["kind"],"revision":row["revision"],"title":row["title"]}))
            .collect();
        let turn = Arc::new(Turn {
            body: self.clone(),
            entry,
            head,
            lineage,
            configuration: engine::config(&self.db, self.actor).await?,
        });
        let cfg = &turn.configuration;
        let text = |key| crate::provider::text(cfg, key);
        let model = task["model"]
            .as_str()
            .filter(|model| !model.is_empty())
            .unwrap_or(text("model"));
        if self.generation > 1 && task["engine_trace"]["code_wait"]["model"] != model {
            return Err(hidden(history::INVALID));
        }
        if model.is_empty() {
            return Err(shown("Bitte zuerst ein Modell in Lumen auswählen."));
        }
        if engine::anonymous(cfg, model) {
            return Err(shown(
                "Der anonyme OpenCode-Zugang ist derzeit deaktiviert. Bitte eine eigene KI-Anbindung mit Schlüssel oder freigegebener Anbieteradresse einrichten.",
            ));
        }
        let (provider, name) = model.split_once('/').ok_or(Failure::Other)?;
        let configured = match text("provider") {
            "" => text("model").split('/').next().unwrap_or(""),
            provider => provider,
        };
        if provider
            != if configured.is_empty() {
                "opencode"
            } else {
                configured
            }
        {
            return Err(shown(
                "Die Anbieteranbindung dieses Auftrags wurde geändert. Bitte den passenden Anbieter wieder verbinden oder einen neuen Auftrag mit dem gewünschten Modell senden.",
            ));
        }
        let pinned = &turn.head;
        let call = |method: Method,
                    path: &'static str,
                    body: Option<Value>,
                    snapshot: Option<Vec<u8>>| async move {
            let mut tx = self.actor().await?;
            turn_origin(&mut tx, self.id, entry).await.map_err(hidden)?;
            // Every project operation except the execution status is bound to the saved head.
            let head = match path {
                "execution" => None,
                _ => Some(
                    crate::code_preview::head(&mut tx, entry)
                        .await
                        .map_err(hidden)?,
                ),
            };
            if head.as_ref().is_some_and(|value| value != pinned) {
                return Err(hidden(history::INVALID));
            }
            tx.commit().await?;
            turn_call(
                self.actor,
                entry,
                method,
                path,
                body,
                head.as_deref(),
                snapshot,
            )
            .await
            .map_err(hidden)
        };
        let (package, target) = engine::endpoint(cfg, provider, name)?;
        let build = mode == "build";
        // The engine's own SSH shell and target programs cannot isolate a later call from the network.
        // An unattended turn runs commands through the computer tool, which checks each call.
        let persona = engine::person(
            &self.db,
            self.actor,
            self.id,
            task["persona_choice"].as_str().unwrap_or(""),
            true,
        )
        .await?;
        let language = engine::language(&persona, task["prompt"].as_str().unwrap_or(""));
        let watched = Self::watched(&task);
        let stdio = if build {
            Some(call(Method::GET, "stdio", None, None).await?)
        } else {
            None
        };
        let names: Vec<String> = stdio
            .as_ref()
            .and_then(|stdio| serde_json::from_value(stdio["names"].clone()).ok())
            .unwrap_or_default();
        let token = crate::access::secret(32).map_err(engine::shown)?;
        let mut remote = crate::tool_remote::configuration(
            &self.db,
            crate::tool_remote::Run {
                task: self.id,
                actor: self.actor,
                generation: self.generation,
            },
        )
        .await
        .map_err(hidden)?;
        // The commands of the execution target are bound to this turn and checked with every guard of its tools.
        let commands = stdio.map(|stdio| {
            Arc::new(Commands {
                body: self.clone(),
                entry,
                identity: Uuid::new_v4(),
                stdio,
                kept: Default::default(),
            })
        });
        let guard = turn.clone();
        let bound = commands.clone();
        let check: crate::tool_dispatch::Check = Arc::new(move || {
            let (guard, bound) = (guard.clone(), bound.clone());
            Box::pin(async move {
                guard.check().await?;
                match bound {
                    Some(commands) => commands.keepalive().await,
                    None => Ok(()),
                }
            })
        });
        // A turn that only plans has the tool policy „nur lesen“; every other has the catalogue by the person's rights.
        let tools = self.dispatcher_for(!build, check).await?;
        tools.validate().await.map_err(hidden)?;
        let hook = tools.clone();
        let relay = commands.clone();
        let listener = Listener::start_with(
            token.clone(),
            std::mem::take(&mut remote.relays),
            names.clone(),
            Some(target),
            Arc::new(move |operation, data| {
                let (tools, commands) = (hook.clone(), relay.clone());
                Box::pin(async move {
                    match (operation.as_str(), commands) {
                        // A refused or failed command is an error of that one request, not of the run.
                        ("stdio", Some(commands)) => commands.relay(&tools, &data).await,
                        ("stdio", None) => Err(ENDED),
                        _ => tools.dispatch(&operation, data).await,
                    }
                })
            }),
        )
        .await
        .map_err(engine::shown)?;
        let port = listener.host.port;
        let bearer = json!({"Authorization": format!("Bearer {token}")});
        let mut servers = serde_json::Map::new();
        servers.insert(
            "lumen".into(),
            json!({"type":"remote","url":format!("http://127.0.0.1:{port}/mcp"),"enabled":true,"oauth":false,"headers":bearer,"timeout":crate::tool_host::ENGINE_WAIT_MS}),
        );
        let mut services = vec![];
        for (alias, mut entry) in remote.entries {
            let id = entry["url"].as_str().and_then(|url| url.split_once(':'));
            let id = id.map(|(_, id)| id.to_owned()).ok_or(Failure::Other)?;
            entry["url"] = json!(format!("http://127.0.0.1:{port}/remote/{id}"));
            entry["headers"] = bearer.clone();
            services.push(alias.clone());
            servers.insert(alias, entry);
        }
        for name in &names {
            services.push(format!("s_{name}"));
            servers.insert(
                format!("s_{name}"),
                json!({"type":"remote","url":format!("http://127.0.0.1:{port}/stdio/{name}"),"headers":bearer,"enabled":true,"oauth":false,"timeout":crate::tool_host::ENGINE_WAIT_MS}),
            );
        }
        let run = async {
            let execution = call(Method::GET, "execution", None, None).await?;
            let available = truthy(&execution["available"]);
            let remote = !execution["target"].as_str().unwrap_or_default().is_empty();
            let permission = permission(build, available && remote && watched, &services);
            let computer = match (available, remote) {
                (true, true) => SSH_TARGET,
                (true, false) => LUMEN_COMPUTER,
                (false, _) => NO_TARGET,
            };
            let options = json!({
                "skills":{"paths":["/runner/skills/lumen-code","/runner/skills/lumen-service-access"]},
                "permission":permission,
                "enabled_providers":[provider],
                "model":model,
                "provider":{provider:{"npm":package,"options":{"baseURL":format!("http://127.0.0.1:{port}/model"),"apiKey":token},
                    "models":{name:{"name":name}}}},
                "mcp":servers,
                "agent":{"lumen-code":{"mode":"primary","description":"Lumen Code","prompt":format!("{AGENT}{computer}{language}")}}});
            turn.check().await?;
            turn.progress("OpenCode arbeitet in deiner privaten Projektfassung.").await?;
            let text = if self.generation>1 {json!(self.resume_notice(false).await?)} else {task["prompt"].clone()};
            // From here the engine is held for this turn, until the abort below: no `?` in between.
            call(
                Method::POST,
                "open",
                Some(json!({"configuration":options,"mode":mode,"broker_port":port,"session_id":session})),
                saved,
            )
            .await?;
            let mut parts = vec![json!({"type":"text","text":text})];
            if self.generation==1 && !materials.is_empty() {
                parts.push(json!({"type":"text","synthetic":true,"text":format!(
                    "Selected Lumen material references. Read the relevant source portions with the material tool:\n{}",
                    python_json(&json!(materials)))}));
            }
            let engine_url = crate::code_preview::runtime_url(&format!(
                "{}/session/{session}",
                crate::code_preview::endpoint(self.actor, entry, "engine")
            ));
            let client = crate::code_preview::runtime_client();
            let runtime_token = crate::code_preview::runtime_token();
            let session_messages = Messages {
                client,
                url: format!("{engine_url}/message"),
                token: &runtime_token,
            };
            // The session keeps the turns before this one: what it holds now is not this turn's to count.
            let earlier = session_messages.ids().await;
            let prompt = history::prompt_id(self.id, self.generation);
            let message = async {
                let response = client
                    .post(format!("{engine_url}/message"))
                    .bearer_auth(&runtime_token)
                    .header("content-type", "application/json")
                    .body(json!({
                        "agent":"lumen-code", "messageID":prompt,
                        "model":{"providerID":provider,"modelID":name}, "parts":parts
                    }).to_string())
                    .send().await.map_err(|_| Failure::Other)?;
                let (reply, snapshot) = completed(response, session.clone(), prompt.clone()).await?;
                let meta = snapshot.info();
                if meta["agent"] != "lumen-code" || meta["permissions"] != json!([])
                    || meta["model"]["id"] != name || meta["model"]["providerID"] != provider
                {
                    return Err(shown(history::INVALID.1));
                }
                Ok((reply, snapshot))
            };
            tokio::pin!(message);
            // The rule looks at the session every five seconds: how often it looks, no time of the turn.
            let reached = limit_reached(
                &session_messages,
                earlier,
                Progress::default(),
                Duration::from_secs(5),
            );
            tokio::pin!(reached);
            let answered: Result<_, Failure> = async {
                loop {
                    // The turn lasts as long as its consent does and the one rule of every run lets it.
                    let intact = || shown("Native Werkzeugverbindung ist beendet oder fehlgeschlagen.");
                    tools.validate().await.map_err(|_| intact())?;
                    engine::origin(&self.db, self.actor, &turn.configuration).await?;
                    tokio::select! {
                        biased;
                        response = &mut message => {
                            // An answer counts only while the tool connection is still intact.
                            tools.validate().await.map_err(|_| intact())?;
                            break response;
                        }
                        failure = &mut reached => break Err(failure),
                        _ = tokio::time::sleep(Duration::from_secs(1)) => {}
                    }
                }
            }
            .await;
            // However the exchange ended, the session stops working for this turn.
            let _ = tokio::time::timeout(
                Duration::from_secs(5),
                client.post(format!("{engine_url}/abort")).bearer_auth(&runtime_token).send(),
            )
            .await;
            let (reply, snapshot) = answered?;
            turn.check().await?;
            let mut tx = self.actor().await?;
            let ids = crate::subtask::members(&mut tx,self.id,self.generation).await.map_err(hidden)?;
            tx.commit().await?;
            let wait = (!ids.is_empty()).then(||json!({"generation":self.generation,"head":turn.head,"model":model,"parts":ids}));
            let (prior, write, wait) = tokio::task::spawn_blocking(move || {
                prior.stage(previous, &snapshot, wait.as_ref()).map(|w| (prior, w,wait))
            }).await.map_err(|_| Failure::Other)?.map_err(hidden)?;
            let mut tx = self.actor().await?;
            // Status readers hold the task before checking its project. Take the
            // write lock in that order for both a private wait and a final answer.
            let current: Option<Uuid> = sqlx::query_scalar(
                "SELECT id FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2
                   AND state='running' AND engine_trace->>'code_snapshot' IS NULL
                   AND lease_until>clock_timestamp() FOR NO KEY UPDATE")
                .bind(self.id).bind(self.generation).fetch_optional(tx.connection()).await?;
            if current.is_none() {
                return Err(shown("Der Code-Auftrag wurde inzwischen beendet."));
            }
            history::lock(&mut tx, entry).await.map_err(hidden)?;
            turn_origin(&mut tx, self.id, entry).await.map_err(hidden)?;
            turn_materials(&mut tx, self.db.origin(), entry, None, Some(turn.lineage.clone()))
                .await.map_err(hidden)?;
            if crate::code_preview::head(&mut tx,entry).await.map_err(hidden)? != turn.head || prior != history::History::load(&mut tx, entry, &session, own).await.map_err(hidden)? {
                return Err(shown(history::INVALID.1));
            }
            if let Some(mut binding) = wait {
                binding["write"] = json!(write);
                // A Code turn has no words of its own in `result` while it works, only the line that says it works.
                let saved=sqlx::query("UPDATE tasks SET result='',engine_trace=jsonb_set(coalesce(engine_trace,'{}'::jsonb),'{code_wait}',$3::jsonb)
                    WHERE id=$1 AND generation=$2 AND state='running'
                      AND engine_trace->>'code_snapshot' IS NULL AND lease_until>clock_timestamp()")
                    .bind(self.id).bind(self.generation).bind(binding).execute(tx.connection()).await?;
                if saved.rows_affected()!=1 {return Err(hidden(history::INVALID));}
                self.wait_in(tx).await?;
                self.waiting.store(true,std::sync::atomic::Ordering::Release);
                return Ok(());
            }
            let result = answer(&reply)?;
            let changed: Option<Uuid> = sqlx::query_scalar(
                "UPDATE tasks SET state='completed',result=$1,
                 engine_trace=jsonb_set(coalesce(engine_trace,'{}'::jsonb)-'code_wait','{code_snapshot}',to_jsonb($4::uuid)),
                 lease_until=NULL,revision=revision+1,updated=now()
                 WHERE id=$2 AND generation=$3 AND state='running'
                   AND engine_trace->>'code_snapshot' IS NULL AND lease_until>clock_timestamp() RETURNING id")
                .bind(&result).bind(self.id).bind(self.generation).bind(write)
                .fetch_optional(tx.connection()).await?;
            if changed.is_none() {
                return Err(shown("Der Code-Auftrag wurde inzwischen beendet."));
            }
            self.answered(&mut tx, &task, &result).await.map_err(hidden)?;
            crate::drive_edit::event(&mut tx, &self.owner, "task.completed", json!({"id":self.id}))
                .await
                .map_err(hidden)?;
            tx.commit().await?;
            Ok(())
        }
        .await;
        if let Some(commands) = commands.filter(|_| !names.is_empty()) {
            // The commands of this turn end with it; a lost request only leaves a short lease.
            let path = format!("stdio/{}", commands.identity);
            let head = async {
                let mut tx = self.actor().await.ok()?;
                let head = crate::code_preview::head(&mut tx, entry).await.ok()?;
                tx.commit().await.ok()?;
                Some(head)
            }
            .await;
            if turn_call(
                self.actor,
                entry,
                Method::DELETE,
                &path,
                None,
                head.as_deref(),
                None,
            )
            .await
            .is_err()
            {
                crate::worker::log("task.code.stdio_cleanup", &self.id.to_string());
            }
        }
        drop(listener);
        run
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::taskexec_engine::{Limits, STALLED, STEPS, TOKENS};
    use axum::{Json, Router, extract::State, http::HeaderMap, http::StatusCode, routing::get};
    use std::{
        pin::pin,
        sync::atomic::{AtomicUsize, Ordering},
        time::Instant,
    };

    #[test]
    fn the_engine_of_a_turn_has_its_files_the_tools_lumen_offers_and_no_web_of_its_own() {
        let services = vec!["s_echo".to_owned(), "m_0a1b2c3d4e5f".to_owned()];
        let plan = permission(false, true, &services);
        let build = permission(true, false, &services);
        let target = permission(true, true, &services);
        for permission in [&plan, &build, &target] {
            // Nothing is allowed that is not named; the web of the engine is not named.
            assert_eq!(permission["*"], "deny");
            assert_eq!(permission["external_directory"], "deny");
            for name in ["webfetch", "websearch", "codesearch"] {
                assert!(permission.get(name).is_none(), "{name}");
            }
            for name in [
                "read",
                "grep",
                "glob",
                "skill",
                "task",
                "question",
                "doom_loop",
            ] {
                assert_eq!(permission[name], "allow", "{name}");
            }
            // The tools of Lumen, its commands on the target and the person's services, each by its connection.
            for name in ["lumen_*", "s_echo_*", "m_0a1b2c3d4e5f_*"] {
                assert_eq!(permission[name], "allow", "{name}");
            }
        }
        // Only a Build turn edits files, and only with a target runs commands.
        assert!(plan.get("edit").is_none() && plan.get("bash").is_none());
        assert_eq!(build["edit"], "allow");
        assert!(build.get("bash").is_none());
        assert_eq!(
            (&target["edit"], &target["bash"]),
            (&json!("allow"), &json!("allow"))
        );
    }

    #[test]
    fn only_real_final_text_is_an_answer() {
        let reply = json!({"info":{},"parts":[{"type":"tool"},{"type":"text","text":"Fertig."},
            {"type":"text","synthetic":true,"text":"intern"},{"type":"text","text":"Geprüft."}]});
        assert_eq!(answer(&reply).unwrap(), "Fertig.\n\nGeprüft.");
        assert!(
            matches!(answer(&json!({"info":{"finish":"length"},"parts":[]})), Err(Failure::Shown(text)) if text.contains("Antwortlimit"))
        );
        assert!(
            matches!(answer(&json!({"info":{},"parts":[{"type":"tool"}]})), Err(Failure::Shown(text)) if text.contains("keine abschließende Antwort"))
        );
        assert_eq!(
            engine::sdk_address("@ai-sdk/groq"),
            Some("https://api.groq.com/openai/v1")
        );
        assert_eq!(engine::sdk_address("@ai-sdk/openai-compatible"), None);
    }

    /// The project runtime's proxy as a turn reads its session: the list of messages, or a refusal (`None`).
    struct Runtime {
        list: Mutex<Option<Value>>,
        reads: AtomicUsize,
        unauthorized: AtomicUsize,
    }
    async fn read(
        State(runtime): State<Arc<Runtime>>,
        headers: HeaderMap,
    ) -> (StatusCode, Json<Value>) {
        runtime.reads.fetch_add(1, Ordering::SeqCst);
        if headers
            .get("authorization")
            .and_then(|value| value.to_str().ok())
            != Some("Bearer runtime")
        {
            runtime.unauthorized.fetch_add(1, Ordering::SeqCst);
        }
        match &*runtime.list.lock().unwrap() {
            Some(list) => (StatusCode::OK, Json(list.clone())),
            None => (
                StatusCode::CONFLICT,
                Json(json!({"detail":"OpenCode arbeitet noch in einem anderen Gespräch."})),
            ),
        }
    }
    async fn runtime(list: Option<Value>) -> (Arc<Runtime>, String) {
        let runtime = Arc::new(Runtime {
            list: Mutex::new(list),
            reads: AtomicUsize::new(0),
            unauthorized: AtomicUsize::new(0),
        });
        let router = Router::new()
            .route("/session/ses_turn/message", get(read))
            .with_state(runtime.clone());
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!(
            "http://{}/session/ses_turn/message",
            listener.local_addr().unwrap()
        );
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        (runtime, url)
    }
    fn set(runtime: &Runtime, list: Option<Value>) {
        *runtime.list.lock().unwrap() = list;
    }
    fn step(id: &str, tokens: u64) -> Value {
        json!({"info":{"id":id,"role":"assistant","tokens":{"input":tokens,"output":0,"reasoning":0,"cache":{"read":0,"write":0}}},"parts":[{"type":"step-start"},{"type":"text","text":"x"}]})
    }
    fn user(id: &str) -> Value {
        json!({"info":{"id":id,"role":"user"},"parts":[{"type":"text","text":"Auftrag"}]})
    }
    const EVERY: Duration = Duration::from_millis(40);
    fn limits(stall: Duration) -> Limits {
        Limits {
            stall,
            steps: 3,
            tokens: 100,
            writes: 5,
        }
    }
    fn messages(url: String) -> Messages<'static> {
        let _ = rustls::crypto::ring::default_provider().install_default();
        Messages {
            client: crate::code_preview::runtime_client(),
            url,
            token: "runtime",
        }
    }
    /// What the turn is told within `within`, if anything.
    async fn ended(
        reached: &mut (impl std::future::Future<Output = Failure> + Unpin),
        within: Duration,
    ) -> Option<Failure> {
        tokio::time::timeout(within, reached).await.ok()
    }

    #[tokio::test]
    async fn a_turn_ends_by_its_steps_and_tokens_counted_once_and_not_those_of_earlier_turns() {
        // The session holds earlier turns: four steps and 180 tokens, above both limits of the rule.
        let before = json!([
            user("u0"),
            step("o1", 90),
            step("o2", 90),
            step("o3", 0),
            step("o4", 0)
        ]);
        let (runtime, url) = runtime(Some(before.clone())).await;
        let session = messages(url);
        let earlier = session.ids().await;
        assert_eq!(earlier.as_ref().map(HashSet::len), Some(5));
        let mut reached = pin!(limit_reached(
            &session,
            earlier,
            Progress::new(limits(Duration::from_secs(60))),
            EVERY
        ));
        // Nothing of this turn yet; the same list read again and again counts nothing.
        assert!(
            ended(&mut reached, Duration::from_millis(300))
                .await
                .is_none()
        );
        assert!(
            runtime.reads.load(Ordering::SeqCst) >= 4,
            "the list was read again and again"
        );
        // Its own three steps and 90 tokens are within the rule, however often they are read.
        let now = |rows: &[Value]| {
            Some(json!(
                [before.as_array().unwrap().clone(), rows.to_vec()].concat()
            ))
        };
        set(
            &runtime,
            now(&[user("u1"), step("a", 30), step("b", 30), step("c", 30)]),
        );
        assert!(
            ended(&mut reached, Duration::from_millis(400))
                .await
                .is_none()
        );
        // A fourth step is one too many: the rule's own text.
        set(
            &runtime,
            now(&[
                user("u1"),
                step("a", 30),
                step("b", 30),
                step("c", 30),
                step("d", 0),
            ]),
        );
        assert_eq!(
            ended(&mut reached, Duration::from_secs(5)).await,
            Some(Failure::Shown(STEPS.into()))
        );
        // Tokens: 101 over two messages, one step each.
        let mut reached = pin!(limit_reached(
            &session,
            Some(HashSet::new()),
            Progress::new(limits(Duration::from_secs(60))),
            EVERY
        ));
        set(&runtime, Some(json!([step("a", 60), step("b", 41)])));
        assert_eq!(
            ended(&mut reached, Duration::from_secs(5)).await,
            Some(Failure::Shown(TOKENS.into()))
        );
        assert_eq!(
            runtime.unauthorized.load(Ordering::SeqCst),
            0,
            "every read carried the runtime's token"
        );
    }

    #[tokio::test]
    async fn a_turn_that_stands_still_ends_and_what_cannot_be_read_is_no_movement() {
        let stall = Duration::from_millis(1000);
        // An unchanged session, read again and again, is a standstill.
        let (runtime, url) = runtime(Some(json!([step("o", 1)]))).await;
        let session = messages(url);
        let earlier = session.ids().await;
        let started = Instant::now();
        let mut reached = pin!(limit_reached(
            &session,
            earlier.clone(),
            Progress::new(limits(stall)),
            EVERY
        ));
        assert_eq!(
            ended(&mut reached, Duration::from_secs(10)).await,
            Some(Failure::Shown(STALLED.into()))
        );
        assert!(
            started.elapsed() >= stall,
            "ended by the standstill and not before it"
        );
        assert!(runtime.reads.load(Ordering::SeqCst) > 3);
        // A change of the session is movement: a new step 600 ms in puts the end back by as much.
        set(&runtime, Some(json!([step("o", 1)])));
        let started = Instant::now();
        let mut reached = pin!(limit_reached(
            &session,
            earlier.clone(),
            Progress::new(limits(stall)),
            EVERY
        ));
        assert!(
            ended(&mut reached, Duration::from_millis(600))
                .await
                .is_none()
        );
        set(&runtime, Some(json!([step("o", 1), step("new", 1)])));
        assert_eq!(
            ended(&mut reached, Duration::from_secs(10)).await,
            Some(Failure::Shown(STALLED.into()))
        );
        assert!(
            started.elapsed() >= Duration::from_millis(1400),
            "a changed session moved the turn"
        );
        // A list that cannot be read neither moves the turn nor ends it by steps, however many it would show: only the
        // standstill ends it.
        set(&runtime, None);
        let mut reached = pin!(limit_reached(
            &session,
            earlier,
            Progress::new(limits(stall)),
            EVERY
        ));
        assert_eq!(
            ended(&mut reached, Duration::from_secs(10)).await,
            Some(Failure::Shown(STALLED.into()))
        );
        // Without the ids of the earlier turns nothing can be told apart: the same.
        set(
            &runtime,
            Some(json!([
                step("a", 0),
                step("b", 0),
                step("c", 0),
                step("d", 0),
                step("e", 0)
            ])),
        );
        assert!(session.ids().await.is_some());
        let mut reached = pin!(limit_reached(
            &session,
            None,
            Progress::new(limits(stall)),
            EVERY
        ));
        assert_eq!(
            ended(&mut reached, Duration::from_secs(10)).await,
            Some(Failure::Shown(STALLED.into()))
        );
        set(&runtime, None);
        assert!(session.ids().await.is_none());
    }
}
