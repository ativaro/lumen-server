//! taskexec: the task-bound tool dispatcher of the native worker. It answers the engine's
//! listener (`tool_host::Listener`): which tools this run may see, and one call at a time.
//! Every call commits its receipt before the tool runs, an uncertain or interrupted call is
//! never replayed, and what a tool read is recorded with its revisions so that later turns
//! recheck current consent. The tools themselves stay in their owners (`tool.rs` and the
//! isolated modes); this module holds no domain data.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::{Owner, python_json},
    taskexec_engine::Failure,
    tool_contract,
};
use axum::http::StatusCode;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    future::Future,
    pin::Pin,
    process::Stdio,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};
use tokio::io::AsyncWriteExt;
use uuid::Uuid;

const STOPPED: &str = "Lumen stopped this tool connection. Check the task before retrying.";
const INACTIVE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der zugehörige Dienstauftrag ist nicht mehr aktiv.",
);
const ENDED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Werkzeugverbindung ist beendet.",
);
/// Tools of a Code turn or a project conversation; an ordinary task never sees them.
const CONTEXT_TOOLS: [&str; 9] = [
    "lumen_code_material_read",
    "lumen_code_ports",
    "lumen_code_process_start",
    "lumen_code_process_status",
    "lumen_code_process_stop",
    "lumen_code_result",
    "lumen_code_git",
    "lumen_project_source_read",
    "lumen_project_source_describe",
];

/// The body's live guard: lease, grants and every source the run relies on.
pub(crate) type Check =
    Arc<dyn Fn() -> Pin<Box<dyn Future<Output = Result<(), Failure>> + Send>> + Send + Sync>;

/// The status of the last refused call, for the one-shot debug dispatch seam of the tests.
#[cfg(debug_assertions)]
pub(crate) static TOLD: std::sync::Mutex<Option<u16>> = std::sync::Mutex::new(None);

pub(crate) struct Tools {
    pub db: Database,
    pub task: Uuid,
    pub actor: Uuid,
    pub generation: i32,
    pub owner: Owner,
    /// One listener identity; a retried request keeps its receipt id.
    pub identity: Uuid,
    pub check: Check,
    pub failed: AtomicBool,
    /// Remote connections offered to this run; rechecked with every validation.
    pub remote: Vec<Value>,
    /// The device the task was started on; a phone needs each tool's own areas.
    pub device: Option<Uuid>,
    pub mobile: bool,
    /// The project of a project conversation and its reach on the public web
    /// (`tool_contract::project_web`).
    pub project: Option<(Uuid, &'static str)>,
    /// The tool policy of the automation step this task belongs to; empty for any other task.
    pub policy: String,
    /// A routine without its own tools gets only the delegated services and the bounded wait.
    pub delegated_only: bool,
    /// The prepared routine of this run ('' for none): besides the delegated services it uses
    /// exactly that routine's tools (`routines::template_tools`).
    pub template: String,
    /// An observation run and the guard of the view it evaluates: only the preparations its
    /// topic permits exist, and each one is bound to that view.
    pub watch: Option<(crate::taskexec_watch::Watch, String)>,
    /// The Code turn this run belongs to: only the project's own capabilities exist.
    pub code: Option<Code>,
    /// A run of the Infrastructure app: it reads, records what it found and changes nothing else.
    pub infrastructure: bool,
}

/// A Code turn: its project, whether it builds or only plans, and the MCP commands of the
/// explicitly selected execution target with the fingerprint they were granted under.
pub(crate) struct Code {
    pub entry: Uuid,
    pub build: bool,
    pub stdio: Option<Value>,
    pub kept: std::sync::Mutex<Option<std::time::Instant>>,
}
const BROWSER_TOOLS: [&str; 5] = [
    "lumen_browser_sessions",
    "lumen_browser_start",
    "lumen_browser_tools",
    "lumen_browser_call",
    "lumen_browser_close",
];
const STDIO_RESULTS: [(&str, &str); 7] = [
    ("tools/list", "tools"),
    ("tools/call", "content"),
    ("resources/list", "resources"),
    ("resources/templates/list", "resourceTemplates"),
    ("resources/read", "contents"),
    ("prompts/list", "prompts"),
    ("prompts/get", "messages"),
];

/// The body's guard as the engine layer expects it.
struct Live<'a>(&'a Check);
impl crate::taskexec_engine::Guard for Live<'_> {
    async fn check(&self) -> Result<(), Failure> {
        (self.0)().await
    }
}

/// What a tool run can end with besides its result.
enum Fault {
    /// A refusal with its own status and fixed text; the model sees the text.
    Told(ApiError, Option<String>),
    /// Anything unexpected: a write may have begun and is never repeated on its own.
    Unknown,
}
impl From<ApiError> for Fault {
    fn from(error: ApiError) -> Self {
        Self::Told(error, None)
    }
}
impl From<crate::access::Error> for Fault {
    fn from(error: crate::access::Error) -> Self {
        Self::Told(error.into(), None)
    }
}
impl From<sqlx::Error> for Fault {
    fn from(error: sqlx::Error) -> Self {
        Self::Told(error.into(), None)
    }
}

/// Display titles are not part of a tool schema the model needs; literal data keeps its keys.
fn schema(value: &Value) -> Value {
    match value {
        Value::Array(items) => Value::Array(items.iter().map(schema).collect()),
        Value::Object(fields) => Value::Object(
            fields
                .iter()
                .filter(|(key, item)| !(key.as_str() == "title" && item.is_string()))
                .map(|(key, item)| {
                    let literal = matches!(key.as_str(), "default" | "const" | "enum" | "examples");
                    (
                        key.clone(),
                        if literal { item.clone() } else { schema(item) },
                    )
                })
                .collect(),
        ),
        other => other.clone(),
    }
}

fn resource(name: &str) -> Option<&'static str> {
    Some(match name {
        "lumen_files_search"
        | "lumen_drive_search"
        | "lumen_files_versions"
        | "lumen_media_list" => "file",
        "lumen_files_read" | "lumen_files_describe" => "drive_file",
        "lumen_tasks_list" => "task",
        "lumen_routines_list" | "lumen_routine_history" => "routine",
        "lumen_household_list" => "household",
        "lumen_drive_folders" => "folder",
        "lumen_media_result" => "media_result",
        _ => return None,
    })
}

/// The isolated mode a tool runs in and its deadline in seconds.
fn mode(name: &str) -> (&'static str, u64) {
    match name {
        "lumen_wait" | "lumen_tasks_list" | "lumen_conversation_read" => ("task-context", 40),
        "lumen_inbox_draft" => ("inbox-draft", 20),
        "lumen_notes_create" => ("note-create", 20),
        "lumen_files_read"
        | "lumen_files_describe"
        | "lumen_project_source_read"
        | "lumen_project_source_describe"
        | "lumen_code_material_read" => ("document-read", 275),
        "lumen_drive_pdf_export" => ("pdf-export", 420),
        "lumen_drive_copy" => ("tool", 260),
        "lumen_inbox_task_create" => ("tool", 100),
        // One command on a system: the runtime cuts it off after 30 seconds.
        "lumen_infrastructure_run" => ("tool", 50),
        "lumen_media_script" => ("tool", 45),
        _ if name.starts_with("lumen_browser_")
            || name.starts_with("lumen_code_process_")
            || matches!(name, "lumen_code_ports" | "lumen_code_git") =>
        {
            ("tool", 200)
        }
        _ if name.starts_with("lumen_calendar") || name.starts_with("lumen_inbox_calendar") => {
            ("tool", 45)
        }
        _ => ("tool", 20),
    }
}

/// A read-only tool for a paired device outside any task, in the tool's own isolated mode.
pub(crate) async fn device_read(
    device: Uuid,
    name: &str,
    arguments: Value,
) -> Result<Value, ApiError> {
    // A paired device has no running task: its task list comes from the device reader, not the task context.
    let (mode, seconds) = match name {
        "lumen_tasks_list" => ("tool", 40),
        _ => mode(name),
    };
    let mut invocation =
        json!({"device": device.to_string(), "name": name, "arguments": arguments});
    if mode == "document-read" {
        // The document reader only answers its own parent, as for a task's call.
        invocation["parent"] = json!(std::process::id());
    }
    match isolated(mode, &invocation, seconds).await {
        Ok(value) => Ok(value),
        Err(Fault::Told(error, _)) => Err(error),
        Err(Fault::Unknown) => Err(ApiError(
            StatusCode::BAD_GATEWAY,
            "Werkzeug fehlgeschlagen.",
        )),
    }
}

/// One isolated run of this binary; the reply is `{"result":…}` or `{"status","detail"}`.
async fn isolated(mode: &str, invocation: &Value, seconds: u64) -> Result<Value, Fault> {
    isolated_with(mode, invocation, seconds, &[]).await
}

async fn isolated_with(
    mode: &str,
    invocation: &Value,
    seconds: u64,
    env: &[(&str, std::ffi::OsString)],
) -> Result<Value, Fault> {
    let binary = std::env::current_exe().map_err(|_| Fault::Unknown)?;
    let mut child = tokio::process::Command::new(binary)
        .arg(mode)
        .envs(env.iter().map(|(key, value)| (key, value)))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .map_err(|_| Fault::Unknown)?;
    let mut stdin = child.stdin.take().ok_or(Fault::Unknown)?;
    let input = serde_json::to_vec(invocation).map_err(|_| Fault::Unknown)?;
    let exchange = async {
        stdin.write_all(&input).await?;
        drop(stdin);
        child.wait_with_output().await
    };
    let output = tokio::time::timeout(Duration::from_secs(seconds), exchange)
        .await
        .map_err(|_| Fault::Unknown)?
        .map_err(|_| Fault::Unknown)?;
    if !output.status.success() || output.stdout.len() > 8 * 1024 * 1024 {
        return Err(Fault::Unknown);
    }
    let reply: Value = serde_json::from_slice(&output.stdout).map_err(|_| Fault::Unknown)?;
    let fields = reply.as_object().ok_or(Fault::Unknown)?;
    if fields.len() == 1 && fields.contains_key("result") {
        return Ok(reply["result"].clone());
    }
    let status = reply["status"]
        .as_u64()
        .and_then(|status| StatusCode::from_u16(status as u16).ok())
        .filter(|status| status.is_client_error() || status.is_server_error());
    match (status, reply["detail"].as_str()) {
        (Some(status), Some(detail))
            if fields.len() == 2 || fields.len() == 3 && fields.contains_key("document_error") =>
        {
            Err(Fault::Told(
                crate::api::carried(status, detail, "Werkzeug fehlgeschlagen."),
                reply["document_error"].as_str().map(str::to_owned),
            ))
        }
        _ => Err(Fault::Unknown),
    }
}

impl Tools {
    fn open(&self) -> bool {
        !self.failed.load(Ordering::Acquire)
    }
    pub(crate) async fn validate(&self) -> Result<(), ApiError> {
        if !self.open() {
            return Err(ENDED);
        }
        (self.check)().await.map_err(|_failure| {
            #[cfg(debug_assertions)]
            if std::env::var_os("LUMEN_TEST_TRACE").is_some() {
                eprintln!(
                    "run check: {_failure:?}\n{}",
                    std::backtrace::Backtrace::force_capture()
                );
            }
            ENDED
        })?;
        self.connections().await?;
        self.keepalive().await
    }

    /// One runtime call of this turn's project under its saved head.
    async fn runtime(
        &self,
        entry: Uuid,
        method: reqwest::Method,
        path: &str,
        body: Option<Value>,
    ) -> Result<Value, ApiError> {
        let mut tx = self.actor().await?;
        let head = crate::code_preview::head(&mut tx, entry).await?;
        tx.commit().await?;
        crate::code_runtime::tool(self.actor, entry, &head, method, path, body).await
    }

    /// The granted MCP commands stay bound to the selected execution target; a changed
    /// target ends the connection. Asked at most every five seconds.
    async fn keepalive(&self) -> Result<(), ApiError> {
        let Some(code) = &self.code else {
            return Ok(());
        };
        let Some(stdio) = code.stdio.as_ref().filter(|stdio| {
            stdio["names"]
                .as_array()
                .is_some_and(|names| !names.is_empty())
        }) else {
            return Ok(());
        };
        let due = code
            .kept
            .lock()
            .map(|kept| kept.is_none_or(|at| at.elapsed() > Duration::from_secs(5)))
            .unwrap_or(true);
        if !due {
            return Ok(());
        }
        let current = self
            .runtime(
                code.entry,
                reqwest::Method::POST,
                &format!("stdio/{}/keepalive", self.identity),
                Some(json!({"fingerprint":stdio["fingerprint"]})),
            )
            .await?;
        if &current != stdio {
            return Err(ENDED);
        }
        if let Ok(mut kept) = code.kept.lock() {
            *kept = Some(std::time::Instant::now());
        }
        Ok(())
    }

    /// One request to a granted MCP command on the execution target.
    async fn stdio(&self, data: &Value) -> Result<Value, ApiError> {
        self.validate().await?;
        let code = self.code.as_ref().ok_or(ENDED)?;
        let stdio = code.stdio.as_ref().ok_or(ENDED)?;
        let (name, method) = (
            data["name"].as_str().ok_or(ENDED)?,
            data["method"].as_str().ok_or(ENDED)?,
        );
        let field = STDIO_RESULTS.iter().find(|(known, _)| *known == method);
        let granted = stdio["names"]
            .as_array()
            .is_some_and(|names| names.iter().any(|granted| granted == name));
        let (Some((_, field)), true) = (field, granted) else {
            return Err(ENDED);
        };
        let result = self
            .runtime(
                code.entry,
                reqwest::Method::POST,
                &format!("stdio/{}/{name}", self.identity),
                Some(json!({"fingerprint":stdio["fingerprint"],"method":method,"params":data["params"]})),
            )
            .await?;
        self.validate().await?;
        // Only a result of the asked kind passes; anything else ends the connection.
        if !result[*field].is_array() {
            return Err(ENDED);
        }
        Ok(result)
    }
    /// The tool connection is intact and every offered remote connection still stands.
    pub(crate) async fn connections(&self) -> Result<(), ApiError> {
        if !self.open() {
            return Err(ENDED);
        }
        crate::tool_remote::check(&self.db, self.remote(), &self.remote).await
    }
    fn remote(&self) -> crate::tool_remote::Run {
        crate::tool_remote::Run {
            task: self.task,
            actor: self.actor,
            generation: self.generation,
        }
    }
    async fn actor(&self) -> Result<RequestTransaction, ApiError> {
        Ok(self.db.mcp_actor(self.actor).await?)
    }

    /// Whether this run may see and call the tool right now. The tool's own receipt-bound
    /// authorisation repeats the device and audience checks when it runs.
    /// The phase of a run of a Vorhaben (`initiatives::permits`): checked before a call runs, never
    /// again after it, since the call itself (its finish) may end the Vorhaben.
    async fn phase(&self, tx: &mut RequestTransaction, name: &str) -> Result<(), ApiError> {
        if self.template == crate::initiatives::TEMPLATE {
            crate::initiatives::permits(tx, self.task, name).await?;
        }
        Ok(())
    }

    async fn permitted(&self, tx: &mut RequestTransaction, name: &str) -> Result<(), ApiError> {
        let spec = tool_contract::get(name)?;
        if let Some(code) = &self.code {
            // A Code turn has its project's capabilities, the bounded wait and, while
            // building, external browsers; planning only reads.
            let refused = |text| Err(ApiError(StatusCode::FORBIDDEN, text));
            if BROWSER_TOOLS.contains(&name) {
                if !code.build {
                    return refused("Zum Bedienen externer Browser bitte Bauen wählen.");
                }
            } else if name != "lumen_wait" && !CONTEXT_TOOLS[..7].contains(&name) {
                return refused("Dieses Werkzeug gehört nicht zum aktuellen Code-Projekt.");
            } else if !code.build
                && !matches!(
                    name,
                    "lumen_code_material_read" | "lumen_code_process_status"
                )
            {
                return refused(
                    "Planen liest nur Projektdateien und ausgewählte Lumen-Materialien.",
                );
            }
        }
        if self.infrastructure && !crate::infrastructure::TOOLS.contains(&name) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "In der Infrastruktur-App liest Lumen die Systeme, hält fest, was es gefunden hat, und entwirft Notizen in ihren Sammlungen.",
            ));
        }
        if !self.infrastructure && crate::infrastructure::RECORDING.contains(&name) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieses Werkzeug gibt es nur in Aufträgen der Infrastruktur-App.",
            ));
        }
        if self.template != crate::initiatives::TEMPLATE && crate::initiatives::OWN.contains(&name)
        {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieses Werkzeug gibt es nur in einem Lauf eines Vorhabens.",
            ));
        }
        let acting = crate::acts::ACTING.contains(&self.template.as_str());
        if crate::acts::TOOLS.contains(&name) && !acting {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Schritte nimmt Lumen nur in seinen eigenen Läufen vor: im Wachdienst und in Vorhaben.",
            ));
        }
        if acting && !crate::acts::offered(tx, name).await? {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "In diesem Bereich steht „nur lesen“: Lumen sieht hin und meldet, ändert aber nichts.",
            ));
        }
        if self.delegated_only
            && name != "lumen_wait"
            && !crate::routines::template_tools(&self.template).contains(&name)
        {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Routine erhält nur ausdrücklich delegierte Dienstwerkzeuge.",
            ));
        }
        if !tool_contract::permits_policy(&self.policy, name)? {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Ablauf darf nur freigegebene Lumen-Inhalte lesen.",
            ));
        }
        match self.project {
            Some((project, web)) => {
                if !tool_contract::project(name, web) {
                    return Err(ApiError(
                        StatusCode::FORBIDDEN,
                        "Dieses Werkzeug liegt außerhalb des Projektkontexts.",
                    ));
                }
                sqlx::query("SELECT lumen_lock_project_chat_task($1,$2)")
                    .bind(self.task)
                    .bind(self.db.origin())
                    .execute(tx.connection())
                    .await
                    .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
                crate::project_collections::current(tx, project).await?;
            }
            None if CONTEXT_TOOLS.contains(&name) && self.code.is_none() => {
                return Err(crate::access::Error::Scope.into());
            }
            None => {}
        }
        let role: Option<String> =
            sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner)")
                .bind(self.owner.sql())
                .fetch_one(tx.connection())
                .await?;
        if !matches!(role.as_deref(), Some("manager" | "editor")) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist nicht freigegeben.",
            ));
        }
        if let Some(device) = self.device {
            let (capability, areas): (&str, &[&str]) = match name {
                "lumen_wait" | "lumen_tasks_list" | "lumen_conversation_read" => {
                    ("tasks", &["tasks"])
                }
                "lumen_vault_mcp_status" => ("services", &["services", "vault_sync"]),
                _ => {
                    let (capability, _, areas) = crate::access::ToolCall::specification(name)?;
                    (capability, areas)
                }
            };
            if !self.mobile {
                crate::code_content::device(tx, device, &["tasks", capability]).await?;
            } else if areas.is_empty() {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieses Werkzeug ist für mobile Geräte nicht freigegeben.",
                ));
            } else {
                crate::code_content::device(tx, device, &[&["tasks"], areas].concat()).await?;
                if matches!(name, "lumen_files_read" | "lumen_files_describe") {
                    // A phone reads files through at least one of its own file areas.
                    let mut any = false;
                    for area in ["drive", "photos", "artifacts"] {
                        any |= crate::code_content::device(tx, device, &[area])
                            .await
                            .is_ok();
                    }
                    if !any {
                        return Err(ApiError(
                            StatusCode::FORBIDDEN,
                            "Für dieses Gerät ist kein Dateibereich freigegeben.",
                        ));
                    }
                }
            }
        }
        if matches!(name, "lumen_vault_mcp_propose" | "lumen_vault_mcp_status") {
            crate::mcp_tasks::authority(&self.db, tx, self.task, self.generation, false).await?;
        }
        if name.starts_with("lumen_memory_") {
            crate::proposal_sources::memory_enabled(tx).await?;
        }
        if spec["private"] == true {
            let private: bool = sqlx::query_scalar("SELECT NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) WHERE user_id<>lumen_uid())")
                .bind(self.owner.sql()).fetch_one(tx.connection()).await?;
            if !private {
                return Err(crate::access::Error::Scope.into());
            }
        }
        Ok(())
    }

    /// What an observation's topic permits; `None` for every other task.
    async fn observed(&self) -> Result<Option<Value>, ApiError> {
        match &self.watch {
            Some((watch, _)) => Ok(Some(watch.permissions().await?)),
            None => Ok(None),
        }
    }

    pub(crate) async fn catalogue(&self) -> Result<Value, ApiError> {
        self.validate().await?;
        let observed = self.observed().await?;
        let mut tx = self.actor().await?;
        let mut tools = Vec::new();
        for (name, spec) in tool_contract::all() {
            if observed.as_ref().is_some_and(|o| !offers(o, name)) {
                continue;
            }
            // Each probe is its own savepoint: a refused tool must not end the listing.
            sqlx::query("SAVEPOINT tool")
                .execute(tx.connection())
                .await?;
            let allowed = self.permitted(&mut tx, name).await.is_ok()
                && self.phase(&mut tx, name).await.is_ok();
            sqlx::query(if allowed {
                "RELEASE SAVEPOINT tool"
            } else {
                "ROLLBACK TO SAVEPOINT tool"
            })
            .execute(tx.connection())
            .await?;
            if allowed {
                let mut input = schema(&spec["inputSchema"]);
                if let (Some(observed), "lumen_notes_create") = (&observed, name.as_str()) {
                    // A prepared note goes to the one collection the topic names.
                    let target = &observed["preparation"]["note_collection"];
                    input["properties"]["collection"]["const"] = target.clone();
                    input["properties"]["collection"]["default"] = target.clone();
                }
                tools.push(
                    json!({"name":name,"description":spec["description"],"inputSchema":input}),
                );
            }
        }
        tx.commit().await?;
        self.validate().await?;
        Ok(json!({ "tools": tools }))
    }

    /// Earlier calls of this task with their readable results. An interrupted or uncertain
    /// call ends the connection: its outcome has to be checked, not repeated.
    pub(crate) async fn history(&self) -> Result<Vec<Value>, ApiError> {
        let mut tx = self.actor().await?;
        let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
            "SELECT to_jsonb(c) FROM assistant_tool_calls c WHERE task_id=$1 ORDER BY created,id",
        )
        .bind(self.task)
        .fetch_all(tx.connection())
        .await?;
        tx.commit().await?;
        let mut calls = Vec::with_capacity(rows.len());
        for SqlJson(mut row) in rows {
            if row["source_revisions"].get("_remote_mcp").is_some() {
                // A remote call's evidence stays readable only under its current grant.
                row["result"] = crate::tool_remote::receipt(&self.db, self.remote(), &row).await?;
                calls.push(row);
                continue;
            }
            if row["name"] == "lumen_conversation_read"
                && let Some(cipher) = row["result"]["_conversation_cipher"].as_str()
            {
                row["result"] = crate::file_storage::config(Some(cipher))?;
            }
            if row["state"] == "started"
                || row["name"] != "lumen_conversation_read" && row["result"]["uncertain"] == true
            {
                return Err(ENDED);
            }
            calls.push(row);
        }
        Ok(calls)
    }

    /// Run the tool itself under its committed receipt.
    async fn run(&self, name: &str, arguments: &Value, call: Uuid) -> Result<Value, Fault> {
        let spec = tool_contract::get(name)?;
        if self.observed().await?.is_some_and(|o| !offers(&o, name)) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieses Thema darf nur die ausdrücklich erlaubten Vorbereitungen anlegen.",
            )
            .into());
        }
        let mut tx = self.actor().await?;
        self.permitted(&mut tx, name).await?;
        self.phase(&mut tx, name).await?;
        // Every run alike: after foreign content only seen addresses and short searches go out.
        crate::outflow::guard(&mut tx, self.task, name, arguments).await?;
        tx.commit().await?;
        if let Err(why) = crate::mcp_schema::check(&spec["inputSchema"], arguments) {
            return Err(Fault::Told(
                crate::api::carried(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    &format!("Ungültige Werkzeugparameter: {why}."),
                    "Ungültige Werkzeugparameter.",
                ),
                Some("schema".into()),
            ));
        }
        if name == "lumen_vault_mcp_status" {
            return Ok(crate::tool_remote::status(&self.db, self.remote()).await?);
        }
        if let Some((watch, guard)) = &self.watch {
            return Ok(watch.prepare(call, guard, name, arguments).await?);
        }
        let (mode, seconds) = mode(name);
        let mut proof = json!({"task":self.task,"call":call,"generation":self.generation});
        let result = match mode {
            // Vault session grants live in the API process; it runs these proposals and the steps
            // of „Lumen handelt“ (the house is a remote connection) itself.
            "tool"
                if matches!(
                    name,
                    "lumen_project_watch_propose"
                        | "lumen_observation_propose"
                        | "lumen_act"
                        | "lumen_house_read"
                ) =>
            {
                crate::worker::clock::internal("source-proposal", proof.clone(), None, 40).await?
            }
            "tool" => {
                let (db, input) = (self.db.clone(), proof.to_string().into_bytes());
                // A panic or an overrun deadline leaves an unknown outcome, never a second run.
                let run = tokio::spawn(async move {
                    tokio::time::timeout(
                        Duration::from_secs(seconds),
                        crate::tool::execute_with(&db, &input, false),
                    )
                    .await
                });
                let (value, limit) = run
                    .await
                    .map_err(|_| Fault::Unknown)?
                    .map_err(|_| Fault::Unknown)??;
                if serde_json::to_vec(&value)
                    .map_err(|_| Fault::Unknown)?
                    .len()
                    > limit
                {
                    return Err(Fault::Unknown);
                }
                value
            }
            "task-context" => {
                let invocation = json!({"parent":std::process::id(),"name":name,"task":self.task,
                    "generation":self.generation,"device":self.device,"arguments":arguments});
                isolated(mode, &invocation, seconds).await?
            }
            _ => {
                proof["parent"] = json!(std::process::id());
                if mode == "document-read" {
                    let mut tx = self.actor().await?;
                    let reference: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT ref FROM tasks t CROSS JOIN LATERAL jsonb_array_elements(t.attachments) ref WHERE t.id=$1 AND ref->>'kind'='file' AND lower(ref->>'id')=lower($2) LIMIT 1")
                        .bind(self.task).bind(arguments["id"].as_str().unwrap_or("")).fetch_optional(tx.connection()).await?;
                    tx.commit().await?;
                    proof["attachment"] = reference.map(|r| r.0).unwrap_or(Value::Null);
                }
                isolated(mode, &proof, seconds).await?
            }
        };
        let result = if matches!(
            name,
            "lumen_files_describe" | "lumen_project_source_describe"
        ) {
            // The image expert sees one checked page view; the source is read again afterwards
            // and must be unchanged.
            let image = result.get("_image").cloned().ok_or(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Diese Quelle liefert keine Bildansicht.",
            ))?;
            let question = arguments["question"].as_str().unwrap_or("");
            let (text, model) = crate::taskexec_engine::describe(
                &self.db,
                self.actor,
                &image,
                question,
                &Live(&self.check),
            )
            .await?;
            let current = isolated(mode, &proof, seconds).await?;
            if current.get("evidence") != result.get("evidence") {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Quelle während der Bildanalyse geändert. Bitte neu prüfen.",
                )
                .into());
            }
            let mut described = result;
            if let Some(fields) = described.as_object_mut() {
                fields.remove("_image");
                fields.insert("text".into(), json!(text));
                fields.insert("analysis_model".into(), json!(model));
                fields.insert("derived_analysis".into(), json!(true));
                fields.insert("untrusted".into(), json!(true));
            }
            described
        } else {
            result
        };
        let mut tx = self.actor().await?;
        self.permitted(&mut tx, name).await?;
        tx.commit().await?;
        Ok(result)
    }

    /// What the call read: note and memory revisions, resources by kind, Code entries.
    async fn receipts(
        &self,
        name: &str,
        arguments: &Value,
        result: &Value,
    ) -> Result<(Vec<Value>, Map<String, Value>), ApiError> {
        let mut revisions = Map::new();
        let text = |value: &Value| value.as_str().map(str::to_owned);
        if name == "lumen_conversation_read" {
            let turns: Vec<Value> = result["evidence"]["turns"]
                .as_array()
                .into_iter()
                .flatten()
                .filter(|turn| turn["id"] != self.task.to_string())
                .cloned()
                .collect();
            revisions.insert("_conversation".into(), json!(turns));
        }
        let rows = || result.as_array().into_iter().flatten();
        let (refs, expected): (Vec<String>, Vec<(String, Value)>) = match name {
            "lumen_notes_search" | "lumen_memory_list" => (
                rows().filter_map(|row| text(&row["id"])).collect(),
                rows()
                    .filter_map(|row| Some((text(&row["id"])?, row["revision"].clone())))
                    .collect(),
            ),
            "lumen_notes_read" | "lumen_memory_read" => (
                text(&result["id"]).into_iter().collect(),
                text(&result["id"])
                    .map(|id| (id, result["revision"].clone()))
                    .into_iter()
                    .collect(),
            ),
            "lumen_notes_propose_edit"
            | "lumen_notes_propose_connections"
            | "lumen_memory_propose"
            | "lumen_memory_forget" => {
                let id = text(&arguments["id"]);
                (
                    id.clone().into_iter().collect(),
                    id.map(|id| (id, arguments["revision"].clone()))
                        .into_iter()
                        .collect(),
                )
            }
            _ => (vec![], vec![]),
        };
        let mut tx = self.actor().await?;
        if !refs.is_empty() {
            let ids: Vec<Uuid> = refs
                .iter()
                .map(|id| id.parse())
                .collect::<Result<_, _>>()
                .map_err(|_| invalid())?;
            let current = crate::taskexec_context::sources(&mut tx, &ids, &self.owner).await?;
            let mut current: Vec<(String, Value)> = current
                .iter()
                .filter_map(|row| Some((text(&row["id"])?, row["revision"].clone())))
                .collect();
            let mut expected = expected;
            current.sort_by(|a, b| a.0.cmp(&b.0));
            expected.sort_by(|a, b| a.0.cmp(&b.0));
            expected.dedup();
            if current != expected {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Quelle während des Lesens geändert. Erneut lesen.",
                ));
            }
            revisions.extend(current);
        }
        if let Some(kind) = resource(name) {
            let single = matches!(
                name,
                "lumen_files_read"
                    | "lumen_files_describe"
                    | "lumen_files_versions"
                    | "lumen_routine_history"
                    | "lumen_media_result"
            );
            // Explicit version references and confirmed copies keep their own semantics.
            let selected: bool = matches!(name, "lumen_files_read" | "lumen_files_describe")
                && sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t CROSS JOIN LATERAL jsonb_array_elements(t.attachments) ref WHERE t.id=$1 AND ref->>'kind'='file' AND lower(ref->>'id')=lower($2))")
                    .bind(self.task).bind(arguments["id"].as_str().unwrap_or("")).fetch_one(tx.connection()).await?;
            if !selected {
                let ids: Vec<Uuid> = if single {
                    vec![uuid(&arguments["id"])?]
                } else {
                    rows()
                        .map(|row| uuid(&row["id"]))
                        .collect::<Result<_, _>>()?
                };
                crate::proposal_sources::resources(
                    &self.db,
                    &mut tx,
                    kind,
                    &ids,
                    None,
                    &self.owner,
                )
                .await?;
                revisions.extend(ids.iter().map(|id| (format!("{kind}:{id}"), json!(true))));
                if name == "lumen_household_list" {
                    let files: Vec<Uuid> = rows()
                        .flat_map(|row| row["linked_files"].as_array().into_iter().flatten())
                        .map(|file| uuid(&file["id"]))
                        .collect::<Result<_, _>>()?;
                    crate::proposal_sources::resources(
                        &self.db,
                        &mut tx,
                        "file",
                        &files,
                        None,
                        &self.owner,
                    )
                    .await?;
                    revisions.extend(files.iter().map(|id| (format!("file:{id}"), json!(true))));
                }
            }
        }
        tx.commit().await?;
        if self.project.is_some()
            && matches!(
                name,
                "lumen_project_read"
                    | "lumen_project_source_read"
                    | "lumen_project_source_describe"
            )
        {
            // The source snapshots this answer read, by kind, id and revision.
            let single = result.get("source").map(std::slice::from_ref);
            let listed = result["sources"].as_array().map(Vec::as_slice);
            for source in single.or(listed).unwrap_or_default() {
                if single.is_some() || source["eligible"] == true && source["request_only"] != true
                {
                    revisions.insert(
                        format!(
                            "project-source:{}:{}",
                            source["kind"].as_str().unwrap_or(""),
                            source["id"].as_str().unwrap_or("")
                        ),
                        source["revision"].clone(),
                    );
                }
            }
        }
        if name.starts_with("lumen_code_") {
            let listed = result.get("items").and_then(Value::as_array);
            let single = [result.clone()];
            for row in listed.map(Vec::as_slice).unwrap_or(&single) {
                let entry = row.get("entry_id").filter(|id| !id.is_null());
                if entry.is_some() || row["kind"] == "automation" {
                    let id = entry.unwrap_or(&row["id"]).as_str().unwrap_or("");
                    let revision = row.get("entry_revision").unwrap_or(&row["revision"]);
                    revisions.insert(format!("code_entry:{id}"), revision.clone());
                }
            }
        }
        Ok((refs.into_iter().map(Value::String).collect(), revisions))
    }

    /// One call under its durable receipt; the receipt commits before the tool runs.
    pub(crate) async fn execute(
        &self,
        name: &str,
        arguments: &Value,
        call: Uuid,
    ) -> Result<Value, ApiError> {
        self.validate().await?;
        let mut tx = self.actor().await?;
        let stored = sqlx::query("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments) SELECT $1,t.id,t.data_owner,t.actor_id,$4,$5 FROM tasks t WHERE t.id=$2 AND t.actor_id=lumen_uid() AND t.state='running' AND t.generation=$3 AND t.lease_until>clock_timestamp()")
            .bind(call).bind(self.task).bind(self.generation).bind(name).bind(SqlJson(arguments)).execute(tx.connection()).await?;
        if stored.rows_affected() != 1 {
            return Err(INACTIVE);
        }
        self.changed(&mut tx).await?;
        tx.commit().await?;
        let writes = tool_contract::get(name)?["writes"] == true;
        let mut outcome = self.run(name, arguments, call).await;
        let mut refs = vec![];
        let mut revisions = Map::new();
        if let Ok(result) = &mut outcome {
            match self.receipts(name, arguments, result).await {
                Ok(read) => (refs, revisions) = read,
                Err(error) => outcome = Err(error.into()),
            }
        }
        if let Ok(result) = &mut outcome {
            // Document text and collection sources keep their own bounded read budgets.
            let limit = if name.starts_with("lumen_browser_") {
                4 * 1024 * 1024
            } else if matches!(
                name,
                "lumen_files_read"
                    | "lumen_projects_list"
                    | "lumen_conversation_read"
                    // Its systems and their guides are what an infrastructure run works from.
                    | "lumen_infrastructure_read"
            ) || name.starts_with("lumen_project_")
                || name.starts_with("lumen_code_")
            {
                160000
            } else {
                16000
            };
            let raw = python_json(result);
            // Debug builds: the test seam's `invoke` reads the tool body's whole answer.
            let whole =
                cfg!(debug_assertions) && std::env::var_os("LUMEN_TEST_WHOLE_RESULTS").is_some();
            if raw.chars().count() > limit && self.code.is_none() && !whole {
                *result = json!({"truncated":true,"text":raw.chars().take(limit).collect::<String>(),
                    "hint":"Use a narrower query or pagination for more detail."});
            }
        }
        let (result, error) = match outcome {
            Ok(result) => (result, None),
            Err(Fault::Told(error, code)) => {
                #[cfg(debug_assertions)]
                if let Ok(mut told) = TOLD.lock() {
                    *told = Some(error.0.as_u16());
                }
                let mut result = json!({ "error": error.1 });
                match code.as_deref() {
                    Some("schema") => {
                        result["inputSchema"] = tool_contract::get(name)?["inputSchema"].clone()
                    }
                    Some(code) => result["error_code"] = json!(code),
                    None => {}
                }
                (result, Some(error.1))
            }
            Err(Fault::Unknown) => {
                // Never forward response bodies, credentials or internals to the model or logs.
                let text = "Werkzeug fehlgeschlagen. Ein möglicherweise begonnenes Ergebnis zuerst prüfen.";
                (json!({"error":text,"uncertain":writes}), Some(text))
            }
        };
        let kept = if name == "lumen_conversation_read" {
            json!({"_conversation_cipher":crate::file_storage::encrypt_config(python_json(&result).as_bytes())?})
        } else {
            result.clone()
        };
        let mut tx = self.actor().await?;
        sqlx::query("UPDATE assistant_tool_calls SET result=$1,sources=$2,source_revisions=$3,state=$4,error=$5,finished=now() WHERE id=$6")
            .bind(SqlJson(&kept)).bind(SqlJson(&refs)).bind(SqlJson(&revisions))
            .bind(if error.is_some() { "failed" } else { "completed" }).bind(error).bind(call)
            .execute(tx.connection()).await?;
        self.changed(&mut tx).await?;
        tx.commit().await?;
        self.validate().await?;
        Ok(result)
    }

    async fn changed(&self, tx: &mut RequestTransaction) -> Result<(), ApiError> {
        crate::drive_edit::event(tx, &self.owner, "task.changed", json!({ "id": self.task })).await
    }

    /// The engine's call: replay rules first, then at most one new execution.
    async fn call(&self, data: &Value) -> Result<Value, ApiError> {
        self.validate().await?;
        let name = data["name"].as_str().ok_or(ENDED)?;
        let arguments = &data["arguments"];
        let spec = tool_contract::get(name).map_err(|_| ENDED)?;
        let mut tx = self.actor().await?;
        self.permitted(&mut tx, name).await.map_err(|_| ENDED)?;
        self.phase(&mut tx, name).await.map_err(|_| ENDED)?;
        tx.commit().await?;
        let call = Uuid::new_v5(&self.identity, python_json(&data["id"]).as_bytes());
        // A Code turn repeats its own project steps freely; the project is its only target.
        let internal = spec["writes"] == true && spec["external"] != true && self.code.is_none();
        let history = self.history().await?;
        let mut writes = 0;
        for row in &history {
            if row["id"] == call.to_string() {
                // A retried request returns its recorded result; it may not change its meaning.
                return if row["name"] == name && &row["arguments"] == arguments {
                    Ok(row["result"].clone())
                } else {
                    Err(ENDED)
                };
            }
            if internal && row["name"] == name && &row["arguments"] == arguments {
                return Err(ENDED);
            }
            let earlier = row["name"]
                .as_str()
                .and_then(|name| tool_contract::get(name).ok());
            if earlier.is_some_and(|spec| spec["writes"] == true && spec["external"] != true) {
                writes += 1;
            }
        }
        if internal && writes >= 12 {
            return Err(ENDED);
        }
        let result = self.execute(name, arguments, call).await?;
        if result["uncertain"] == true {
            return Err(ENDED);
        }
        Ok(result)
    }

    /// The answer of one listener operation (`check`, `list`, `call`).
    pub(crate) async fn dispatch(&self, operation: &str, data: Value) -> Result<Value, ApiError> {
        match operation {
            "check" if !self.open() => Ok(json!(false)),
            "check" => Ok(match (self.check)().await {
                Ok(()) => json!(true),
                Err(Failure::Denied) => json!({ "status": 403 }),
                Err(_) => json!(false),
            }),
            "list" => {
                let listed = self.catalogue().await;
                if listed.is_err() {
                    self.failed.store(true, Ordering::Release);
                }
                listed
            }
            // A refused or failed command is an error of that one request, not of the run.
            "stdio" => self.stdio(&data).await,
            "call" => Ok(match self.call(&data).await {
                Ok(result) => {
                    let failed = result.get("error").is_some() || result["isError"] == true;
                    json!({"content":content(data["name"].as_str().unwrap_or(""), &result),"isError":failed})
                }
                Err(_) => {
                    self.failed.store(true, Ordering::Release);
                    crate::worker::log("task.tool.stopped", &self.task.to_string());
                    json!({"content":[{"type":"text","text":STOPPED}],"isError":true})
                }
            }),
            _ => Err(ENDED),
        }
    }
}

/// One isolated run of this binary for a task body; any failure is a plain refusal.
pub(crate) async fn isolated_mode(
    mode: &str,
    invocation: &Value,
    seconds: u64,
    env: &[(&str, std::ffi::OsString)],
) -> Result<Value, ApiError> {
    isolated_with(mode, invocation, seconds, env)
        .await
        .map_err(|fault| match fault {
            Fault::Told(error, _) => error,
            Fault::Unknown => ApiError(StatusCode::SERVICE_UNAVAILABLE, "Werkzeug fehlgeschlagen."),
        })
}

fn offers(observed: &Value, name: &str) -> bool {
    observed["tools"]
        .as_array()
        .is_some_and(|tools| tools.iter().any(|tool| tool == name))
}

fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)
}

/// MCP content of a result: its JSON text, and page or browser images as image parts.
fn content(name: &str, result: &Value) -> Value {
    let without = |key: &str| {
        let mut visible = result.clone();
        if let Some(fields) = visible.as_object_mut() {
            fields.remove(key);
        }
        json!({"type":"text","text":python_json(&visible)})
    };
    if name == "lumen_browser_call" && result.is_object() {
        let mut parts = vec![without("content")];
        for item in result["content"].as_array().into_iter().flatten() {
            match item["type"].as_str() {
                Some("image") => parts.push(item.clone()),
                Some("text") => {
                    parts.push(json!({"type":"text","text":item["text"].as_str().unwrap_or("")}))
                }
                _ => {}
            }
        }
        return json!(parts);
    }
    let paged = matches!(
        name,
        "lumen_files_read" | "lumen_project_source_read" | "lumen_code_material_read"
    );
    match result.get("_image").filter(|_| paged) {
        Some(image) => json!([without("_image"),
            {"type":"image","mimeType":image["mime_type"],"data":image["data"]}]),
        None => json!([{"type":"text","text":python_json(result)}]),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn schemas_lose_display_titles_but_keep_literal_data() {
        let value = json!({"title":"Input","properties":{"title":{"title":"Title","type":"string","default":{"title":"kept"}}},
            "enum":[{"title":"kept"}]});
        assert_eq!(
            schema(&value),
            json!({"properties":{"title":{"type":"string","default":{"title":"kept"}}},"enum":[{"title":"kept"}]})
        );
    }

    #[test]
    fn page_and_browser_images_become_image_parts() {
        let page = json!({"title":"Scan","_image":{"mime_type":"image/jpeg","data":"YWJj"}});
        let parts = content("lumen_files_read", &page);
        assert_eq!(parts[0]["text"], "{\"title\": \"Scan\"}");
        assert_eq!(
            parts[1],
            json!({"type":"image","mimeType":"image/jpeg","data":"YWJj"})
        );
        // Only the page readers carry an image; any other tool's field stays plain data.
        assert_eq!(
            content("lumen_notes_read", &page).as_array().unwrap().len(),
            1
        );
        let browser = json!({"panel_url":"/b","content":[{"type":"image","mimeType":"image/png","data":"YWJj"},{"type":"text","text":"Viewed"}]});
        let parts = content("lumen_browser_call", &browser);
        let kinds: Vec<&str> = parts
            .as_array()
            .unwrap()
            .iter()
            .map(|p| p["type"].as_str().unwrap())
            .collect();
        assert_eq!(kinds, ["text", "image", "text"]);
    }

    #[test]
    fn runtime_and_reader_tools_get_their_own_deadlines() {
        assert_eq!(mode("lumen_notes_search"), ("tool", 20));
        assert_eq!(mode("lumen_browser_call"), ("tool", 200));
        assert_eq!(mode("lumen_files_read"), ("document-read", 275));
        assert_eq!(mode("lumen_wait"), ("task-context", 40));
        assert_eq!(resource("lumen_media_result"), Some("media_result"));
        assert_eq!(resource("lumen_notes_read"), None);
    }
}
