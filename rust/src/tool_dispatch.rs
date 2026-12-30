//! taskexec: the task-bound tool dispatcher of the native worker. It answers the engine's
//! listener (`tool_host::Listener`): which tools this run may see, and one call at a time.
//! Every call commits its receipt before the tool runs, an uncertain or interrupted call that may
//! have changed something is never replayed (a reading call that was interrupted may be made
//! again), and what a tool read is recorded with its revisions so that later turns recheck
//! current consent. The tools themselves stay in their owners (`tool.rs` and the
//! isolated modes); this module holds no domain data.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    conversation_read::{bare, part, receipt},
    file_upload::{Owner, python_json},
    taskexec_engine::{Failure, LIMITS, Limit, Suggestions, WRITES, nearly},
    tool_contract, tool_lazy,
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

mod script;
mod service;
pub(crate) use script::DIRECT;
pub(crate) use service::Session;

const STOPPED: &str = "Lumen stopped this tool connection. Check the task before retrying.";
const INACTIVE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der zugehörige Dienstauftrag ist nicht mehr aktiv.",
);
const ENDED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Werkzeugverbindung ist beendet.",
);
/// The one limit of what a tool answers: a result of up to this many characters reaches the model
/// whole, a larger one as its beginning, its size and where to read on (`answer`). The same for
/// every tool and every run. It is what most tools always had; the reading tool
/// `lumen_conversation_read` hands out parts of three quarters of it, so that its own answers stay
/// within it.
pub(crate) const RESULT_LIMIT: usize = 16_000;
/// How much of one result its receipt keeps, in characters of its JSON text: 1 MiB, the same for
/// every tool. Far more than any tool answers, and a receipt that `lumen_conversation_read` can
/// still read to its end (it addresses up to 4 MiB of the text it writes, escapes included).
const KEPT_LIMIT: usize = 1 << 20;
/// What the model reads when it calls a tool while a request of the run waits for the person.
const WAITING: &str = "Not executed: this run waits for the person's answer to an earlier request, for its subtasks or for work it named to wait for. It continues in this session when that has arrived; until then it does nothing else.";
/// The calls that still start while a run waits for work alone: another subtask, to work beside it, and waiting for more.
const BESIDE: [&str; 2] = ["lumen_subtask", "lumen_wait"];
const SOURCES_DOWN: &str = "Die native Quellenprüfung ist vorübergehend nicht erreichbar.";
const COMPUTER_DOWN: &str = "Der Weg zum Rechner ist gerade nicht verfügbar. Ob ein eben gesendeter Befehl gestartet ist, zeigt lumen_computer_status mit computer. Wiederhole nichts blind.";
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
    /// What the limit rule says of this run (`taskexec_engine::LIMITS`): the message of the limit that ended it,
    /// for the person, and the one it nears, for the run.
    pub limit: Arc<Limit>,
    /// A request of this run waits for the person's answer: the run starts nothing new and ends
    /// its exchange at the next step boundary to wait with its session.
    pub waiting: AtomicBool,
    /// The device the task was started on; a phone needs each tool's own areas.
    pub device: Option<Uuid>,
    pub mobile: bool,
    /// The tool policy of the automation step this task belongs to, saved by the person; empty for
    /// any other task.
    pub policy: String,
    /// Whether the person watches this run (`tasks.watched`). One of the three properties of a
    /// run: the rights of the person (`permitted`), this, and whether it has read foreign content
    /// (`outflow`). What a run is offered and may do follows these, not the kind of the run.
    pub watched: bool,
    /// Whether this run gets only what belongs to a shared Bestand (`bestand_only`): it works with the owner's
    /// rights, for someone who may not see what is hers.
    pub member: bool,
}

/// Whether the task is the turn of a Code project (`code_native_turns`): a property of the task like its
/// conversation or its project, which the tools of a Code project (`needs: code`) ask for.
async fn coding(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_native_turns WHERE task_id=$1)")
            .bind(task)
            .fetch_one(tx.connection())
            .await?,
    )
}

/// What the rights of a run rest on and no tool changes: the project of its conversation, who reads along, the person's
/// role in the data, the grants of its device. A list of tools reads each of them once for all of its tools, not once for
/// each tool; a call asks with an empty one (`Standing::default`), so its own check is what it always was. Only what
/// held is kept: a refusal is asked again by the next tool, as it was.
#[derive(Default)]
struct Standing {
    project: Option<Option<Uuid>>,
    held: bool,
    web: Option<&'static str>,
    readers: Option<crate::project_chat::Readers>,
    role: Option<Option<String>>,
    memory: bool,
    private: Option<bool>,
    devices: Vec<Vec<String>>,
}
impl Standing {
    /// The device holds these grants (`code_content::device`), asked once for each set of them.
    async fn device(
        &mut self,
        tx: &mut RequestTransaction,
        device: Uuid,
        areas: &[&str],
    ) -> Result<(), ApiError> {
        let key: Vec<String> = areas.iter().map(|area| (*area).to_owned()).collect();
        if !self.devices.contains(&key) {
            crate::code_content::device(tx, device, areas).await?;
            self.devices.push(key);
        }
        Ok(())
    }
}

/// Whether this run gets only what belongs to a shared Bestand and nothing personal of its owner (`Tools::member`):
/// a member started it there, or the Infrastructure app began it by itself (nobody pressed or asked in its
/// conversation) and someone else may manage the Bestand, who then reads these runs. The one question behind every
/// such limit: the tools, the memory given along, other conversations, notes, projects and connections.
pub(crate) async fn bestand_only(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT coalesce(t.initiator_id<>t.actor_id,false) OR EXISTS(SELECT 1 FROM infrastructure_shares s WHERE s.owner_id=t.actor_id AND s.role='manage') AND EXISTS(SELECT 1 FROM tasks c JOIN infrastructure_tasks i ON i.task_id=c.id WHERE c.conversation_id=r.conversation_id) AND NOT EXISTS(SELECT 1 FROM tasks c WHERE c.conversation_id=r.conversation_id AND c.asked AND c.created<=r.created) FROM tasks t JOIN tasks r ON r.id=(SELECT lumen_root($1)) WHERE t.id=$1")
        .bind(task)
        .fetch_one(tx.connection())
        .await?)
}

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
    /// The time of the call ran out (`tool_host::CALL`): as unknown as that, and the model is told which it was.
    Slow,
    /// A refusal whose reason another side reported: the fixed text stays with the receipt, the model reads both.
    Reported(ApiError, String),
}
impl From<crate::document_source::Error> for Fault {
    fn from(error: crate::document_source::Error) -> Self {
        let (error, code) = error.told();
        Self::Told(error, code.map(str::to_owned))
    }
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

async fn output_schema(tx: &mut RequestTransaction, task: Uuid) -> Result<Value, ApiError> {
    let metadata: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT metadata FROM project_chat_contexts WHERE task_id=$1")
            .bind(task)
            .fetch_optional(tx.connection())
            .await?;
    metadata
        .and_then(|v| crate::project_output::contract(&v.0))
        .map(|(_, schema)| schema)
        .ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Für diesen Auftrag ist keine Ausarbeitung vereinbart.",
        ))
}

fn resource(name: &str) -> Option<&'static str> {
    Some(match name {
        "lumen_files_search" | "lumen_files_versions" | "lumen_media_list" => "file",
        "lumen_files_read" | "lumen_files_describe" => "drive_file",
        "lumen_tasks_list" => "task",
        "lumen_routines_list" | "lumen_routine_history" => "routine",
        "lumen_household_list" => "household",
        "lumen_reader_marks" => "file",
        "lumen_drive_folders" => "folder",
        "lumen_media_result" => "media_result",
        _ => return None,
    })
}

fn already_written(receipt: &Value) -> Value {
    json!({"error":format!("Das wurde schon geschrieben: dieselbe Änderung mit denselben Angaben steht unter dem Beleg {}. Sie wurde nicht noch einmal ausgeführt. Prüfe das Ergebnis dieses Belegs (lumen_conversation_read, view=call), oder ändere die Angaben, wenn etwas anderes gemeint ist.", receipt.as_str().unwrap_or("")),"error_code":"already_written","call":receipt})
}

/// The answer to a call that equals one whose outcome is unclear.
fn unclear(name: &str, arguments: &Value, receipt: &Value) -> Value {
    let receipt = receipt.as_str().unwrap_or("");
    let mut error = format!(
        "Dieser Aufruf wurde nicht ausgeführt: ein Aufruf mit denselben Angaben läuft noch oder ist unklar geblieben (Beleg {receipt}), und so einer wird nicht wiederholt. Sieh zuerst mit einem lesenden Werkzeug nach, ob er gewirkt hat, oder sage es der Person."
    );
    if name == "lumen_computer_run" {
        let job = crate::own_computer::job(arguments, &receipt.replace('-', ""));
        error += &format!(
            " Was aus dem Befehl wurde, zeigt lumen_computer_status mit der Kennung {job}."
        );
    }
    json!({"error":error,"error_code":"outcome_unclear","call":receipt})
}

/// The short answer to the first call that equals one which ran in an earlier attempt and whose result never reached
/// the model. Nothing old is handed out as a result: what a command showed then need not hold now. With it the marks of
/// this call are gone, so the same call once more is made. `kept` is what Lumen kept of the one that ran.
fn ran_already(name: &str, arguments: &Value, receipt: &str, kept: &Value) -> Value {
    let at = kept["at"].as_str().unwrap_or("");
    let mut error = format!(
        "Dieser Aufruf wurde jetzt nicht ausgeführt: Er lief schon in einem früheren Versuch dieses Auftrags, am {at} UTC (Beleg {receipt})."
    );
    if name == "lumen_computer_run" {
        let here = crate::own_computer::elsewhere(arguments).is_none();
        // Lumen's computer and the project folder name a command after its call; another target says its own name.
        let job = kept["job"].as_str().filter(|_| here);
        let job = job.map_or_else(|| receipt.replace('-', ""), str::to_owned);
        let job = crate::own_computer::job(arguments, &job);
        // What her computer said needs her computer's yes, which an answer without a receipt cannot ask.
        match kept["exit"].as_i64().filter(|_| here) {
            Some(code) => {
                error += &format!(" Exit-Code: {code}.");
                error +=
                    &format!(" Seine Ausgabe zeigt lumen_computer_status mit der Kennung {job}.");
            }
            // No end is known: what started may still run, a server say, and must not be started beside itself.
            None => {
                error += &format!(
                    " Er kann noch laufen: Sieh zuerst mit lumen_computer_status mit der Kennung {job} nach."
                )
            }
        }
    } else {
        error +=
            " Sein Ergebnis liest du mit lumen_conversation_read (view=call) unter diesem Beleg.";
    }
    error +=
        " Brauchst du ihn noch einmal, ruf ihn genau so wieder auf: Dann wird er neu ausgeführt.";
    json!({"error":error,"error_code":"already_carried_out","call":receipt})
}

/// A tool that neither changes anything nor carries anything out: what it began need not run to its end once its
/// run is over.
fn only_reads(spec: &Value) -> bool {
    spec["writes"] != true && spec["carries_out"] != true
}

/// The isolated mode a tool runs in and its deadline in seconds.
fn mode(name: &str) -> (&'static str, u64) {
    match name {
        "lumen_wait" | "lumen_tasks_list" | "lumen_conversation_read" => ("task-context", 40),
        "lumen_inbox_draft" => ("inbox-draft", 260),
        // In the common mode, so that a change can wait for her yes (`acts::hold`); it may copy files like a new draft.
        "lumen_inbox_draft_edit" => ("tool", 260),
        "lumen_notes_create" => ("note-create", 20),
        // A reading ends, its wait for a place of the reader included, before the tool host gives up on the run's
        // tools (`tool_host::CALL`). A file of Drive or a project, one a chat lets be read and one attached to a mail
        // go through the same reader, in this process: there its bookmark in a long file lasts from call to call.
        // A mail that is read, a search for checked mails and a Wunsch from a mail fetch originals to check the sender.
        "lumen_files_read"
        | "lumen_files_describe"
        | "lumen_project_source_read"
        | "lumen_project_source_describe"
        | "lumen_code_material_read"
        | "lumen_chat_read"
        | "lumen_inbox_attachment_read"
        | "lumen_inbox_read"
        | "lumen_inbox_search"
        | "lumen_infrastructure_wish" => ("tool", 170),
        "lumen_drive_pdf_export" => ("pdf-export", 420),
        "lumen_drive_copy" => ("tool", 260),
        "lumen_inbox_task_create" => ("tool", 100),
        // One command on a system: the runtime cuts it off after 30 seconds.
        "lumen_infrastructure_run" => ("tool", 50),
        // One request to a service: it answers within 15 seconds, the call is proven again around it.
        "lumen_service_read" => ("tool", 45),
        // A connected write ends its waits itself (sign-in, its turn on the account, the look, the write), below this time:
        // one cut off earlier reads as unclear also where nothing was sent yet. And below the 180 s of a direct run's call.
        "lumen_calendar_propose" => ("tool", 170),
        // These wait for a computer and end that wait themselves, below this time.
        _ if name.starts_with("lumen_computer_")
            || matches!(
                name,
                "lumen_files_transfer"
                    | "lumen_drive_update"
                    | "lumen_code_ports"
                    | "lumen_code_git"
            ) =>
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
pub async fn device_read(device: Uuid, name: &str, arguments: Value) -> Result<Value, ApiError> {
    let invocation = json!({"device": device.to_string(), "name": name, "arguments": arguments});
    read_isolated(name, &invocation).await
}

pub(crate) async fn routine_read(
    routine: Uuid,
    look: Uuid,
    name: &str,
    arguments: &Value,
) -> Result<Value, ApiError> {
    if !crate::tool_contract::local_read(name, arguments) {
        return Err(crate::api::invalid());
    }
    let invocation = json!({"routine":routine,"look":look,"name":name,"arguments":arguments});
    read_isolated(name, &invocation).await
}

async fn read_isolated(name: &str, invocation: &Value) -> Result<Value, ApiError> {
    // Both readers have no current task. Read the list through the account tool.
    let (mode, seconds) = match name {
        "lumen_tasks_list" => ("tool", 40),
        _ => mode(name),
    };
    match isolated(mode, invocation, seconds).await {
        Ok(value) => Ok(value),
        Err(Fault::Told(error, _) | Fault::Reported(error, _)) => Err(error),
        // A call has a time only under a listener (`tool_host::late`), so none runs out here.
        Err(Fault::Unknown | Fault::Slow) => Err(ApiError(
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
    // A helper holds database connections of its own, so it takes one of the places (`database_budget`). The wait
    // counts for its time; who waits too long is told that nothing was done.
    let (since, limit) = (std::time::Instant::now(), Duration::from_secs(seconds));
    let _place = tokio::time::timeout(limit, crate::database_budget::HELPER_PLACES.acquire())
        .await
        .map_err(|_| Fault::Told(crate::tool_host::BUSY, None))?
        .map_err(|_| Fault::Unknown)?;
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
    let output = tokio::time::timeout(limit.saturating_sub(since.elapsed()), exchange)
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
    /// The tool connection is intact.
    pub(crate) fn open(&self) -> bool {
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
        // It may have ended while the check ran.
        self.open().then_some(()).ok_or(ENDED)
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
    async fn permitted(
        &self,
        tx: &mut RequestTransaction,
        standing: &mut Standing,
        name: &str,
        result: Option<&Value>,
    ) -> Result<(), ApiError> {
        let spec = tool_contract::get(name)?;
        // What a subtask may not do is a property of the tool (`parent_only`), not a list of tools.
        crate::subtask::allowed(tx, self.task, name).await?;
        // A member of someone's shared Bestand started this run with a button; it works with the owner's
        // rights. It gets what belongs to both, the tools of the shared context and those the contract names
        // for members (`members`; the notes tools of a draft, held to a system's collection by the guard of the
        // app), nothing private of the owner and no direct change.
        if self.member && !(spec["shared"] == true || spec["members"] == true) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Lauf arbeitet im gemeinsam betreuten Bestand mit den Rechten des Besitzers und bekommt darum nur die Werkzeuge des geteilten Bestands, nichts Persönliches des Besitzers.",
            ));
        }
        // A tool that works on something only some conversations have exists where that is.
        let project = match standing.project {
            Some(project) => project,
            None => {
                let project: Option<Uuid> = sqlx::query_scalar(
                    "SELECT project_id FROM project_chat_contexts WHERE task_id=$1",
                )
                .bind(self.task)
                .fetch_optional(tx.connection())
                .await?;
                standing.project = Some(project);
                project
            }
        };
        match spec["needs"].as_str() {
            Some("project") if project.is_none() => {
                return Err(crate::access::Error::Scope.into());
            }
            Some("output") => {
                output_schema(tx, self.task).await?;
            }
            // The tools of a Code project exist in the turn of that project and nowhere else.
            Some("code") if !coding(tx, self.task).await? => {
                return Err(crate::access::Error::Scope.into());
            }
            Some("services") if !crate::service_jobs::delegated_to(tx, self.task).await? => {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieser Auftrag hat keine Dienste der Person: Sie hat ihm keinen übergeben.",
                ));
            }
            _ => {}
        }
        // What the person saved for this step (automation policy) replaces the level of an area.
        if self.policy.is_empty() {
            crate::acts::offered(tx, name, self.watched, Some(self.task)).await?;
        }
        if !tool_contract::permits_policy(&self.policy, name)? {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Ablauf darf nur freigegebene Lumen-Inhalte lesen.",
            ));
        }
        if let Some(project) = project {
            // The rights of a project conversation: the person is still a member and the turn is
            // still bound to it. What others read of it carries nothing of the person's own.
            if !standing.held {
                sqlx::query("SELECT lumen_lock_project_chat_task($1,$2)")
                    .bind(self.task)
                    .bind(self.db.origin())
                    .execute(tx.connection())
                    .await
                    .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
                crate::project_collections::current(tx, project).await?;
                standing.held = true;
            }
            // The web reaches as far as the project's saved context says.
            if name.starts_with("lumen_web_") {
                let web = match standing.web {
                    Some(web) => web,
                    None => {
                        let metadata: SqlJson<Value> = sqlx::query_scalar(
                            "SELECT metadata FROM project_chat_contexts WHERE task_id=$1",
                        )
                        .bind(self.task)
                        .fetch_one(tx.connection())
                        .await?;
                        let web = tool_contract::project_web(&metadata.0);
                        standing.web = Some(web);
                        web
                    }
                };
                if !tool_contract::project_allows_web(name, web) {
                    return Err(ApiError(
                        StatusCode::FORBIDDEN,
                        "Dieses Projekt erlaubt hier keinen Webzugriff: gesucht wird nur in einem Rechercheauftrag, gelesen nur in einem Rechercheauftrag und von den Weblinks des Projekts.",
                    ));
                }
            }
        }
        // Others read the result of a project conversation and what is asked of Lumen in a chat: no
        // tool that carries anything of the person's own.
        if !tool_contract::shared(name) {
            let readers = match standing.readers {
                Some(readers) => readers,
                None => {
                    let readers = crate::project_chat::readers(tx, self.task).await?;
                    standing.readers = Some(readers);
                    readers
                }
            };
            if !readers.allows(name) {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Hier lesen andere mit (Projekt oder Chat). Was Persönliches der Person liest oder ändert, gibt es hier nicht; sie kann dich mit „Nur ich“ fragen.",
                ));
            }
        }
        let role = match &standing.role {
            Some(role) => role.clone(),
            None => {
                let role: Option<String> =
                    sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner)")
                        .bind(self.owner.sql())
                        .fetch_one(tx.connection())
                        .await?;
                standing.role = Some(role.clone());
                role
            }
        };
        if !matches!(role.as_deref(), Some("manager" | "editor")) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist nicht freigegeben.",
            ));
        }
        if let Some(device) = self.device {
            let (capability, areas): (&'static str, &[&str]) = match name {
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
                let [first, other] = crate::tool_contract::grants(name, capability);
                if standing
                    .device(tx, device, &["tasks", first])
                    .await
                    .is_err()
                {
                    standing.device(tx, device, &["tasks", other]).await?;
                }
            } else if areas.is_empty() {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieses Werkzeug ist für mobile Geräte nicht freigegeben.",
                ));
            } else {
                standing
                    .device(tx, device, &[&["tasks"], areas].concat())
                    .await?;
                if matches!(name, "lumen_files_read" | "lumen_files_describe") {
                    // A phone reads files through at least one of its own file areas.
                    let mut any = false;
                    for area in ["drive", "photos", "artifacts"] {
                        any |= standing.device(tx, device, &[area]).await.is_ok();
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
            use crate::proposal_sources::MemoryCheck;
            let check = if name == "lumen_memory_forget"
                && result.is_some_and(|r| r["status"] == "vergessen")
            {
                MemoryCheck::AfterForget
            } else {
                MemoryCheck::Call
            };
            let call = matches!(check, MemoryCheck::Call);
            if !(call && standing.memory) {
                crate::proposal_sources::memory_access(tx, check).await?;
                standing.memory |= call;
            }
        }
        if spec["private"] == true {
            let private = match standing.private {
                Some(private) => private,
                None => {
                    let private: bool = sqlx::query_scalar("SELECT NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) WHERE user_id<>lumen_uid())")
                        .bind(self.owner.sql()).fetch_one(tx.connection()).await?;
                    standing.private = Some(private);
                    private
                }
            };
            if !private {
                return Err(crate::access::Error::Scope.into());
            }
        }
        Ok(())
    }

    /// The learning instruction follows the same tool rights as an explicit request.
    pub(crate) async fn suggestions(&self) -> Result<Suggestions, ApiError> {
        let mut tx = self.actor().await?;
        let settings = crate::memory_preferences::load(&mut tx).await?;
        if settings["enabled"] != true
            || settings["learn"] != true
            || self
                .permitted(
                    &mut tx,
                    &mut Standing::default(),
                    "lumen_memory_propose",
                    None,
                )
                .await
                .is_err()
        {
            return Ok(Suggestions::Off);
        }
        Ok(if settings["solutions"] == true {
            Suggestions::WithGuides
        } else {
            Suggestions::Personal
        })
    }

    /// The definition of one tool as the engine is offered it, when this run may use the tool right now, else `None`.
    /// Each probe is its own savepoint: a refused tool must not end the listing.
    async fn definition(
        &self,
        tx: &mut RequestTransaction,
        standing: &mut Standing,
        name: &str,
    ) -> Result<Option<Value>, ApiError> {
        let Ok(spec) = tool_contract::get(name) else {
            return Ok(None);
        };
        sqlx::query("SAVEPOINT tool")
            .execute(tx.connection())
            .await?;
        let allowed = self.permitted(tx, standing, name, None).await.is_ok();
        sqlx::query(if allowed {
            "RELEASE SAVEPOINT tool"
        } else {
            "ROLLBACK TO SAVEPOINT tool"
        })
        .execute(tx.connection())
        .await?;
        if !allowed {
            return Ok(None);
        }
        let mut input = schema(&spec["inputSchema"]);
        if spec["needs"] == "output" {
            input["properties"]["document"] = output_schema(tx, self.task).await?;
        }
        let description = format!(
            "{}{}",
            spec["description"].as_str().unwrap_or_default(),
            self.facts(tx, name).await?
        );
        Ok(Some(
            json!({"name":name,"description":description,"inputSchema":input}),
        ))
    }

    /// What the run knows of the person that the tool needs as an argument, given with the tool so that no step is
    /// spent on asking for it. Only for a run that may reach her computers (`own_computer::admit`): her own run,
    /// not one that comes from a paired device (it asks `lumen_devices_list`, which has that device's rights).
    async fn facts(&self, tx: &mut RequestTransaction, name: &str) -> Result<String, ApiError> {
        if name != "lumen_computer_run"
            || self.device.is_some()
            || !crate::own_computer::her_run(tx, self.task).await?.1
        {
            return Ok(String::new());
        }
        let mut desktops: Vec<(String, String)> = crate::mcp_desktop::desktops(tx)
            .await?
            .into_iter()
            .map(|(id, name)| {
                let name = name.chars().filter(|c| !c.is_control()).take(60).collect();
                (id.to_string(), name)
            })
            .collect();
        // One order, so that the listing of a run stays the same text.
        desktops.sort();
        let desktops: Vec<Value> = desktops
            .into_iter()
            .map(|(id, name)| json!({"id":id,"name":name}))
            .collect();
        Ok(if desktops.is_empty() {
            String::new()
        } else {
            format!(
                " Her desktops (data; the id is the computer argument): {}. Whether one is on and lets Lumen use it: lumen_devices_list.",
                json!(desktops)
            )
        })
    }

    /// Every tool this run may use right now with its whole definition, and whether it is listed with it (`direct`).
    pub(crate) async fn offered(&self) -> Result<Vec<(bool, Value)>, ApiError> {
        self.validate().await?;
        let mut tx = self.actor().await?;
        let mut standing = Standing::default();
        let mut tools = Vec::new();
        for (name, spec) in tool_contract::all() {
            if let Some(tool) = self.definition(&mut tx, &mut standing, name).await? {
                tools.push((tool_contract::direct(spec), tool));
            }
        }
        tx.commit().await?;
        self.validate().await?;
        Ok(tools)
    }

    /// What the engine lists: the direct tools with their definitions, and, for the others this run may use, the two
    /// tools that load them (`tool_lazy`) with their names. One rule for every run.
    pub(crate) async fn catalogue(&self) -> Result<Value, ApiError> {
        Ok(json!({ "tools": listed(self.offered().await?) }))
    }

    /// The answer of `lumen_tool_describe`: the definitions, as they are listed for a direct tool, of the asked tools
    /// this run may use.
    async fn describe(&self, arguments: &Value) -> Result<Value, ApiError> {
        let names = match tool_lazy::asked(arguments) {
            Ok(names) => names,
            Err(error) => return Ok(json!({ "error": error })),
        };
        let mut tx = self.actor().await?;
        let (mut tools, mut unavailable, mut more) = (Vec::<Value>::new(), vec![], vec![]);
        let mut size = 0;
        let mut standing = Standing::default();
        for name in names {
            match self.definition(&mut tx, &mut standing, &name).await? {
                None => unavailable.push(name),
                Some(tool) if tool_lazy::fits(size, tool.to_string().len()) => {
                    size += tool.to_string().len();
                    tools.push(tool);
                }
                Some(_) => more.push(name),
            }
        }
        tx.commit().await?;
        Ok(tool_lazy::answer(tools, unavailable, more))
    }

    /// The stored result of one call as its tool answered it: a sealed conversation read opened.
    fn opened(name: &str, mut result: Value) -> Result<Value, ApiError> {
        if name == "lumen_conversation_read"
            && let Some(cipher) = result["_conversation_cipher"].as_str()
        {
            result = crate::file_storage::config(Some(cipher))?;
        }
        Ok(result)
    }

    /// The test seam's view of the task's earlier calls with their readable results, as the model read
    /// them (`tests/tool_dispatch.py`, `history`).
    #[cfg(debug_assertions)]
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
            let name = row["name"].as_str().unwrap_or_default().to_owned();
            row["result"] = Self::opened(&name, row["result"].take())?;
            let (id, result) = (uuid(&row["id"])?, row["result"].take());
            row["result"] = answer(id, &row["arguments"], &result);
            calls.push(row);
        }
        Ok(calls)
    }

    /// What the checks of a new call need of the task's earlier calls: no results, and the
    /// arguments only of a call by the same name or of this very request. A service's call hands a new
    /// call nothing, so a connection changed since locks only that service: its answers where they are
    /// read, and itself where it is called.
    async fn earlier(&self, name: &str, call: Uuid) -> Result<Vec<Value>, ApiError> {
        let mut tx = self.actor().await?;
        let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
            "SELECT jsonb_build_object('id',id,'name',name,'state',state,'uncertain',result->'uncertain','remote',jsonb_exists(source_revisions,'_remote_mcp'),'arguments',CASE WHEN name=$2 OR id=$3 THEN arguments END,'unsent',EXISTS(SELECT 1 FROM service_calls s WHERE s.id=assistant_tool_calls.id AND s.state='failed' AND jsonb_exists(s.result,'lumen_not_sent')) OR EXISTS(SELECT 1 FROM infrastructure_proposals p WHERE p.id=assistant_tool_calls.id AND (jsonb_exists(p.result,'lumen_not_sent') OR p.state='failed' AND p.started IS NULL) AND NOT EXISTS(SELECT 1 FROM infrastructure_proposals q WHERE assistant_tool_calls.arguments->'systems' IS NOT NULL AND q.series=p.series AND q.id<>p.id AND q.started IS NOT NULL AND NOT coalesce(jsonb_exists(q.result,'lumen_not_sent'),false)))) FROM assistant_tool_calls WHERE task_id=$1 ORDER BY created,id",
        )
        .bind(self.task)
        .bind(name)
        .bind(call)
        .fetch_all(tx.connection())
        .await?;
        tx.commit().await?;
        Ok(rows.into_iter().map(|row| row.0).collect())
    }

    /// The answer a call gave, for a retried request.
    async fn recorded(
        &self,
        name: &str,
        call: Uuid,
        arguments: &Value,
        whole: bool,
    ) -> Result<Value, ApiError> {
        let mut tx = self.actor().await?;
        let result: Option<SqlJson<Value>> = sqlx::query_scalar(
            "SELECT result FROM assistant_tool_calls WHERE id=$1 AND state<>'started'",
        )
        .bind(call)
        .fetch_optional(tx.connection())
        .await?;
        tx.commit().await?;
        let result = Self::opened(name, result.ok_or(ENDED)?.0)?;
        Ok(if whole {
            result
        } else {
            answer(call, arguments, &result)
        })
    }

    /// Run the tool itself under its committed receipt.
    async fn run(&self, name: &str, arguments: &Value, call: Uuid) -> Result<Value, Fault> {
        let spec = tool_contract::get(name)?;
        let mut tx = self.actor().await?;
        self.permitted(&mut tx, &mut Standing::default(), name, None)
            .await?;
        // A picture on Lumen's computer: with the computer's own rights, which are narrower than Drive's.
        if crate::document_tool::computer_path(name, arguments).is_some() {
            let computer = "lumen_computer_status";
            self.permitted(&mut tx, &mut Standing::default(), computer, None)
                .await?;
        }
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
        if spec["needs"] == "output" {
            let mut tx = self.actor().await?;
            match crate::project_outputs::validate_submission(
                &mut tx,
                self.task,
                &arguments["document"].to_string(),
            )
            .await
            {
                Ok(Some(_)) => {}
                Ok(None) => return Err(crate::access::Error::Scope.into()),
                Err(Failure::Shown(reason)) => {
                    return Err(crate::api::carried(
                        StatusCode::UNPROCESSABLE_ENTITY,
                        &reason,
                        "Die Abgabe ist ungültig.",
                    )
                    .into());
                }
                Err(_) => return Err(Fault::Unknown),
            }
            tx.commit().await?;
            return Ok(json!({"accepted":true, "generation":self.generation}));
        }
        if name == "lumen_vault_mcp_status" {
            return Ok(crate::tool_remote::status(&self.db, self.remote()).await?);
        }
        let (mode, seconds) = mode(name);
        let mut proof = json!({"task":self.task,"call":call,"generation":self.generation});
        let result = match mode {
            // Vault session grants live in the API process; it runs the steps of „Lumen handelt“
            // (the house is a remote connection) itself.
            "tool" if matches!(name, "lumen_house_read" | "lumen_house_call") => {
                crate::worker::clock::internal(proof.clone(), 38, SOURCES_DOWN).await?
            }
            // The mailbox of the person's computer lives there too. The API waits as long as the call may.
            "tool"
                if name.starts_with("lumen_computer_")
                    && crate::own_computer::elsewhere(arguments).is_some()
                    || name == "lumen_files_transfer"
                        && crate::file_transfer::paired(arguments) =>
            {
                crate::worker::clock::internal(proof.clone(), seconds - 2, COMPUTER_DOWN).await?
            }
            "tool" => {
                let (db, input) = (self.db.clone(), proof.to_string().into_bytes());
                // A panic or an overrun deadline leaves an unknown outcome, never a second run.
                let run = async move {
                    tokio::time::timeout(
                        Duration::from_secs(seconds),
                        crate::tool::execute_with(&db, &input, false),
                    )
                    .await
                };
                // What only reads stops with this future (the set aborts it); the rest goes on to its end also
                // when nobody waits for it any more.
                let done = if only_reads(spec) {
                    let mut reading = tokio::task::JoinSet::new();
                    reading.spawn(run);
                    reading.join_next().await.ok_or(Fault::Unknown)?
                } else {
                    tokio::spawn(run).await
                };
                let (value, limit) = done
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
                isolated(mode, &proof, seconds).await?
            }
        };
        let mut result = result;
        // Which of her computers are there now and may be used lives with their mailbox, in the API process.
        // Without an answer from it the list says nothing about that.
        if name == "lumen_devices_list"
            && let Ok(reach) = crate::worker::clock::internal(proof.clone(), 8, SOURCES_DOWN).await
        {
            for row in result.as_array_mut().into_iter().flatten() {
                if let Some(state) = row["id"].as_str().and_then(|id| reach[id].as_object()) {
                    let state = state.clone();
                    if let Some(row) = row.as_object_mut() {
                        row.extend(state);
                    }
                }
            }
        }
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
            .await?
            .map_err(|said| Fault::Reported(crate::taskexec_engine::UNSEEN, said))?;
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
        self.permitted(&mut tx, &mut Standing::default(), name, Some(&result))
            .await?;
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
        // What a message let this run read is a source of its own: the thing it opened, and each one a search found.
        if name == "lumen_chat_read" {
            let found = result["hits"].as_array().into_iter().flatten();
            for place in std::iter::once(result)
                .chain(found)
                .filter_map(crate::chat_tool::lent_source)
            {
                revisions.insert(place, json!(true));
            }
        }
        // A note the chat she asked in lets her write (`chat_note.rs`): its source is that place too.
        let lent = matches!(name, "lumen_notes_read" | "lumen_notes_propose_edit")
            .then(|| crate::chat_tool::lent_source(result))
            .flatten();
        if let Some(place) = &lent {
            revisions.insert(place.clone(), json!(true));
        }
        if name == "lumen_conversation_read" {
            let turns: Vec<Value> = result["evidence"]["turns"]
                .as_array()
                .into_iter()
                .flatten()
                .filter(|turn| turn["id"] != self.task.to_string())
                .cloned()
                .collect();
            // What the quoted turns rest on of that kind travels with their words: theirs, and of the turns before
            // them in their conversations. So a reading of a reading is judged like the first one.
            let ids: Vec<Uuid> = turns
                .iter()
                .filter_map(|turn| turn["id"].as_str().and_then(|id| id.parse().ok()))
                .collect();
            let mut tx = self.actor().await?;
            let places: Vec<String> = sqlx::query_scalar(concat!("SELECT DISTINCT place FROM tasks q JOIN tasks t ON t.conversation_id=q.conversation_id AND (t.created,t.id)<=(q.created,q.id) CROSS JOIN LATERAL (SELECT t.id UNION ALL ", crate::proposal_sources::handed_to!("t.id"), ") of_turn(id) JOIN assistant_tool_calls c ON c.task_id=of_turn.id CROSS JOIN LATERAL jsonb_object_keys(c.source_revisions) place WHERE q.id=ANY($1) AND starts_with(place,$2)"))
                .bind(&ids)
                .bind(crate::chat_tool::LENT_SOURCE)
                .fetch_all(tx.connection())
                .await?;
            tx.commit().await?;
            revisions.extend(places.into_iter().map(|place| (place, json!(true))));
            revisions.insert("_conversation".into(), json!(turns));
        }
        let rows = || result.as_array().into_iter().flatten();
        let (refs, expected): (Vec<String>, Vec<(String, Value)>) = match name {
            "lumen_notes_search" | "lumen_memory_list" => {
                // Resource hits are not documents: only notes/memories can bind a document source.
                let notes = || {
                    rows().filter(|row| {
                        matches!(row["kind"].as_str(), None | Some("note" | "memory"))
                    })
                };
                (
                    notes().filter_map(|row| text(&row["id"])).collect(),
                    notes()
                        .filter_map(|row| Some((text(&row["id"])?, row["revision"].clone())))
                        .collect(),
                )
            }
            _ if lent.is_some() => (vec![], vec![]),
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
                // A write returns its new revision. A forgotten entry is no longer a readable source.
                let id = text(&arguments["id"]).filter(|_| result["status"] != "vergessen");
                // A proposal names the revision it was made on; a passage or an appendix may be on a later one.
                let revision = result
                    .get("revision")
                    .or_else(|| result.get("document_revision"))
                    .unwrap_or(&arguments["revision"]);
                (
                    id.clone().into_iter().collect(),
                    id.map(|id| (id, revision.clone())).into_iter().collect(),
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
        // The albums are no folders.
        if let Some(kind) = resource(name).filter(|_| arguments["albums"] != true) {
            let single = matches!(
                name,
                "lumen_files_read"
                    | "lumen_files_describe"
                    | "lumen_files_versions"
                    | "lumen_routine_history"
                    | "lumen_media_result"
                    | "lumen_reader_marks"
            );
            // Explicit version references and confirmed copies keep their own semantics.
            let selected: bool = matches!(name, "lumen_files_read" | "lumen_files_describe")
                && sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t CROSS JOIN LATERAL jsonb_array_elements(t.attachments) ref WHERE t.id=$1 AND ref->>'kind'='file' AND lower(ref->>'id')=lower($2))")
                    .bind(self.task).bind(arguments["id"].as_str().unwrap_or("")).fetch_one(tx.connection()).await?;
            if !selected {
                // The reader names its file `file_id`.
                let one = if name == "lumen_reader_marks" {
                    &arguments["file_id"]
                } else {
                    &arguments["id"]
                };
                let ids: Vec<Uuid> = if single && one.is_null() {
                    // The contract let the call leave out the id (it passed its schema): the call reads
                    // what belongs to this very run, which its guard holds; it names no other one.
                    vec![]
                } else if single {
                    vec![uuid(one)?]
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
        // A Bestand another shares is a source of its own: of this reading, and of the turns a reading of turns
        // quotes (theirs and of those before them), so that a reading of a reading is judged like the first one.
        let bestand = crate::infrastructure_shares::BESTAND_SOURCE;
        if name == "lumen_infrastructure_read"
            && let (Some(owner), Some(role)) = (
                result["bestand"]["owner"].as_str(),
                result["bestand"]["role"].as_str(),
            )
        {
            revisions.insert(format!("{bestand}{owner}:{role}"), json!(true));
        }
        if let Some(turns) = revisions.get("_conversation").and_then(Value::as_array) {
            let ids: Vec<Uuid> = turns
                .iter()
                .map(|turn| uuid(&turn["id"]))
                .collect::<Result<_, _>>()?;
            let marks: Vec<String> = sqlx::query_scalar("SELECT DISTINCT mark FROM tasks q JOIN tasks t ON t.conversation_id=q.conversation_id AND (t.created,t.id)<=(q.created,q.id) JOIN assistant_tool_calls c ON c.task_id=t.id CROSS JOIN LATERAL jsonb_object_keys(c.source_revisions) mark WHERE q.id=ANY($1) AND starts_with(mark,$2)")
                .bind(&ids)
                .bind(bestand)
                .fetch_all(tx.connection())
                .await?;
            revisions.extend(marks.into_iter().map(|mark| (mark, json!(true))));
        }
        tx.commit().await?;
        if matches!(
            name,
            "lumen_project_read" | "lumen_project_source_read" | "lumen_project_source_describe"
        ) && crate::project_chat::lookup(&mut self.actor().await?, self.task)
            .await?
            .is_some()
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
        // What a mail tool says of the senders of all it delivered (`mail_sender`) stays with its receipt.
        if tool_contract::get(name)?["states_senders"] == true
            && let Some(senders) = result.get("checked_senders")
        {
            revisions.insert(crate::mail_sender::MARK.into(), senders.clone());
        }
        let refs: Vec<Value> = refs.into_iter().map(Value::String).collect();
        if tool_contract::get(name)?["own_if"] == "store" {
            let mut tx = self.actor().await?;
            let run = Some(self.task);
            if crate::outflow::own_read(&mut tx, name, arguments, result, &refs, &revisions, run)
                .await?
            {
                revisions.insert(crate::outflow::OWN_READ.into(), json!(true));
            }
            tx.commit().await?;
        }
        Ok((refs, revisions))
    }

    /// Returns once this call's run is over: stopped, failed, finished or taken over by a later attempt. A run that
    /// waits (for her, a computer or its turn) is not over, and what cannot be asked counts as not over.
    async fn over(&self) {
        loop {
            tokio::time::sleep(Duration::from_secs(2)).await;
            if let Ok(true) = self.ended().await {
                return;
            }
        }
    }

    async fn ended(&self) -> Result<bool, ApiError> {
        let mut tx = self.actor().await?;
        let ended = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND (state IN ('completed','failed','cancelled','interrupted') OR generation<>$2))")
            .bind(self.task).bind(self.generation).fetch_one(tx.connection()).await?;
        tx.commit().await?;
        Ok(ended)
    }

    /// One call under its durable receipt; the receipt commits before the tool runs. `whole`: the answer as the
    /// receipt keeps it, for a script, not cut for the model.
    pub(crate) async fn execute(
        &self,
        name: &str,
        arguments: &Value,
        call: Uuid,
        whole: bool,
        command: Option<&str>,
    ) -> Result<Value, ApiError> {
        self.validate().await?;
        let mut tx = self.actor().await?;
        let stored = sqlx::query("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,delivered_foreign,result) SELECT $1,t.id,t.data_owner,t.actor_id,$4,$5,false,'{\"stands\":false}' FROM tasks t WHERE t.id=$2 AND t.actor_id=lumen_uid() AND t.state='running' AND t.generation=$3 AND t.lease_until>clock_timestamp() FOR SHARE OF t")
            .bind(call).bind(self.task).bind(self.generation).bind(name).bind(SqlJson(arguments)).execute(tx.connection()).await?;
        if stored.rows_affected() != 1 {
            return Err(INACTIVE);
        }
        let spec = tool_contract::get(name)?;
        let writes = spec["writes"] == true;
        let hold = if self.generation > 1 && writes && spec["external"] != true {
            let generation = self.generation;
            crate::tool_approval::repeat(
                &mut tx, self.task, generation, call, name, arguments, command,
            )
            .await?
        } else {
            None
        };
        self.changed(&mut tx).await?;
        tx.commit().await?;
        if let Some(error) = hold {
            let mut held = json!({"error":error});
            unasked(name, arguments, &mut held);
            return Ok(held);
        }
        // What only reads is given up once its run is over, and lets go of what it holds, such as a place of the
        // document reader. A call whose time is up is given up whatever it does; what it began and cannot be
        // taken back goes on, and its receipt is closed here, so nothing of it is written after this.
        let mut outcome = tokio::select! {
            biased;
            outcome = self.run(name, arguments, call) => outcome,
            () = self.over(), if only_reads(spec) => Err(Fault::Unknown),
            () = crate::tool_host::late() => Err(Fault::Slow),
        };
        let mut refs = vec![];
        let mut revisions = Map::new();
        if let Ok(result) = &mut outcome {
            match self.receipts(name, arguments, result).await {
                Ok(read) => (refs, revisions) = read,
                Err(error) => outcome = Err(error.into()),
            }
        }
        // What the call delivered, measured on its whole answer before it is cut for the model and kept: only a tool
        // that counts by content says it (`reads_foreign: "content"`), a call that failed delivered nothing.
        let delivered =
            tool_contract::content(name) && outcome.as_ref().is_ok_and(crate::outflow::delivered);
        // Only what a computer said needs its yes before the model first reads it. Lumen's own words about a call
        // hold nothing of one, and an absent computer could never say that yes: every error but a computer's own
        // refusal (409, `own_computer` and `file_transfer`), and the note that no answer came.
        let own_words = match &outcome {
            Ok(result) => {
                *result == json!({"id":result["id"],"unclear":crate::own_computer::SILENT})
            }
            Err(Fault::Told(error, _)) => error.0 != StatusCode::CONFLICT,
            Err(Fault::Unknown | Fault::Slow | Fault::Reported(..)) => true,
        };
        let lost = matches!(outcome, Err(Fault::Unknown | Fault::Slow));
        let (mut result, mut error) = match outcome {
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
            Err(Fault::Slow) => {
                let text = if writes {
                    crate::tool_host::SLOW
                } else {
                    crate::tool_host::LATE
                };
                (json!({"error":text,"uncertain":writes}), Some(text))
            }
            Err(Fault::Reported(error, said)) => (
                json!({"error":format!("{} Gemeldet: {said}", error.1)}),
                Some(error.1),
            ),
        };
        let mut tx = self.actor().await?;
        // The receipt is closed by the run that began it, and only while the task is still this
        // run's: its generation, and a lease that has not run out. A worker that only hung and
        // comes back after the next generation took over leaves the receipt as it is: begun,
        // outcome not secured. The key lock keeps the takeover from slipping in before the commit.
        let submission = tool_contract::get(name)?["needs"] == "output" && error.is_none();
        let lock = if submission {
            // Only submissions compete to accept the first document. Source checks hold receipt
            // rows before they read the task; they must be able to take their shared task lock.
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("output-submit:{}", self.task))
                .execute(tx.connection())
                .await?;
            "SELECT 1 FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND lease_until>clock_timestamp() FOR SHARE"
        } else {
            "SELECT 1 FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND lease_until>clock_timestamp() FOR KEY SHARE"
        };
        let owned: Option<i32> = sqlx::query_scalar(lock)
            .bind(self.task)
            .bind(self.generation)
            .fetch_optional(tx.connection())
            .await?;
        if submission && owned.is_some() {
            let accepted: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=$1 AND name=$2 AND state='completed' AND result->'generation'=to_jsonb($3::integer) AND result->'accepted'='true'::jsonb)")
                .bind(self.task).bind(name).bind(self.generation).fetch_one(tx.connection()).await?;
            if accepted {
                let message = "Die erste gültige Abgabe ist bereits angenommen.";
                result = json!({"error":message});
                error = Some(message);
            }
        }
        if tool_contract::get(name)?["needs"] == "output" {
            result["generation"] = json!(self.generation);
        }
        // A change of Lumen's own is looked up, not guessed: its receipt says whether it is made.
        if lost && writes && spec["external"] != true && owned.is_some() {
            let noted: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT result FROM assistant_tool_calls WHERE id=$1 AND state='started' FOR NO KEY UPDATE")
                .bind(call)
                .fetch_optional(tx.connection())
                .await?;
            if let Some(SqlJson(noted)) = noted {
                if noted["stands"] == true {
                    (result, error) = (json!({"note":crate::taskexec_resume::STANDS}), None);
                } else if noted["left"] != true {
                    result["uncertain"] = json!(false);
                }
            }
        }
        // Debug builds: the test seam's `invoke` reads the tool body's whole answer.
        let seam = cfg!(debug_assertions)
            .then(|| std::env::var_os("LUMEN_TEST_WHOLE_RESULTS").map(|_| result.clone()))
            .flatten();
        if own_words {
            unasked(name, arguments, &mut result);
        }
        let result = kept(result);
        let sealed = if name == "lumen_conversation_read" {
            json!({"_conversation_cipher":crate::file_storage::encrypt_config(python_json(&result).as_bytes())?})
        } else {
            result.clone()
        };
        if owned.is_some() {
            sqlx::query("UPDATE assistant_tool_calls SET result=$1,sources=$2,source_revisions=$3,state=$4,error=$5,delivered_foreign=$7,finished=now() WHERE id=$6 AND state='started'")
                .bind(SqlJson(&sealed)).bind(SqlJson(&refs)).bind(SqlJson(&revisions))
                .bind(if error.is_some() { "failed" } else { "completed" }).bind(error).bind(call).bind(delivered)
                .execute(tx.connection()).await?;
            self.changed(&mut tx).await?;
        }
        tx.commit().await?;
        self.validate().await?;
        Ok(seam.unwrap_or_else(|| {
            if whole {
                result
            } else {
                answer(call, arguments, &result)
            }
        }))
    }

    async fn changed(&self, tx: &mut RequestTransaction) -> Result<(), ApiError> {
        crate::drive_edit::event(tx, &self.owner, "task.changed", json!({ "id": self.task })).await
    }

    /// The engine's call, with the id of the receipt that keeps its answer, if one does: replay rules first, then at
    /// most one new execution. `loaded` says that the model named
    /// the tool inside `lumen_tool_call` (`tool_lazy`); from here on nothing differs, only that a name or a tool
    /// this run may not use is told to the model instead of ending the connection: the model had no list that
    /// would have stopped it before. `script` is the receipt of a call that a script made (`script`): it is told
    /// like a loaded one, and its answer is not cut.
    async fn call(
        &self,
        data: &Value,
        loaded: bool,
        script: Option<(Uuid, &str)>,
    ) -> Result<(Value, Option<Uuid>), ApiError> {
        self.validate().await?;
        let name = data["name"].as_str().ok_or(ENDED)?;
        if self.waiting() && !BESIDE.contains(&name) {
            return Ok((json!({"error": WAITING}), None));
        }
        let arguments = &data["arguments"];
        if name == tool_lazy::DESCRIBE {
            return Ok((self.describe(arguments).await?, None));
        }
        let spec = match tool_contract::get(name) {
            Ok(spec) => spec,
            Err(_) if loaded => {
                return Ok((
                    json!({"error":"This tool does not exist. Use a name of the list of lumen_tool_call.","error_code":"unknown_tool"}),
                    None,
                ));
            }
            Err(_) => return Err(ENDED),
        };
        let mut tx = self.actor().await?;
        if let Err(refused) = self
            .permitted(&mut tx, &mut Standing::default(), name, None)
            .await
        {
            return if loaded {
                Ok((
                    json!({"error":refused.1,"error_code":"not_available"}),
                    None,
                ))
            } else {
                Err(ENDED)
            };
        }
        if !tool_contract::repeatable(name)
            && let Some((receipt, uncertain)) =
                crate::taskexec_resume::prior_write(&mut tx, self.task, name, arguments, None)
                    .await?
            // What went out through a command or to a program of hers may well be meant again: only unclear is held.
            && (uncertain || spec["external"] != true)
        {
            let answer = if uncertain {
                unclear(name, arguments, &receipt)
            } else {
                already_written(&receipt)
            };
            return Ok((answer, None));
        }
        tx.commit().await?;
        // A script's call is named by its command and itself, so a later listener reads back the same receipt.
        let call = script.map_or_else(
            || Uuid::new_v5(&self.identity, python_json(&data["id"]).as_bytes()),
            |(receipt, _)| receipt,
        );
        let internal = spec["writes"] == true && spec["external"] != true;
        // A write outside Lumen (a command on its computer, say) that was carried out while the engine
        // that asked never saw its result: the first call that equals it is told so (`ran_already`).
        let carried = if spec["writes"] == true && spec["external"] == true {
            self.carried().await?
        } else {
            vec![]
        };
        let mut writes = 0;
        // The marked calls that equal this one, and the newest of them that did run.
        let (mut marks, mut ran) = (Vec::new(), None);
        for row in &self.earlier(name, call).await? {
            // What is unclear went out and cannot be looked up: this one call is never made again, all others go on.
            if row["name"] == name
                && crate::taskexec_resume::canonical(&row["arguments"])
                    == crate::taskexec_resume::canonical(arguments)
                && row["remote"] != true
                && !tool_contract::repeatable(name)
                && (row["state"] == "started" || row["uncertain"] == true)
            {
                return Ok((unclear(name, arguments, &row["id"]), None));
            }
            if row["id"] == call.to_string() {
                // A retried request returns its recorded answer; it may not change its meaning.
                return if row["name"] == name && &row["arguments"] == arguments {
                    let recorded = self
                        .recorded(name, call, arguments, script.is_some())
                        .await?;
                    Ok((recorded, Some(call)))
                } else {
                    Err(ENDED)
                };
            }
            // Only a write that completed is written: a refused attempt never ran, and neither did a proposed change
            // that certainly never reached its service.
            if internal
                && row["name"] == name
                && &row["arguments"] == arguments
                && row["state"] == "completed"
                && row["unsent"] != true
            {
                return Ok((already_written(&row["id"]), None));
            }
            if crate::taskexec_resume::repeats(&carried, row, name, arguments) {
                let id = row["id"].as_str().unwrap_or_default().to_owned();
                // A mark may also stand on an attempt that was refused or never started: nothing to tell of.
                if row["state"] == "completed" {
                    ran = Some(id.clone());
                }
                marks.push(id);
            }
            // The count of the one limit rule: writes that completed; a refused one wrote nothing.
            let earlier = row["name"]
                .as_str()
                .and_then(|name| tool_contract::get(name).ok());
            if row["state"] == "completed"
                && earlier.is_some_and(|spec| spec["writes"] == true && spec["external"] != true)
            {
                writes += 1;
            }
        }
        if let Some(ran) = ran
            && let Some(kept) = self.uncarry(&marks, &ran).await?
        {
            return Ok((ran_already(name, arguments, &ran, &kept), None));
        }
        if let Some(used) = nearly(writes as u64, LIMITS.writes as u64, "changes") {
            let _ = self.limit.near.set(used);
        }
        if internal && writes >= LIMITS.writes {
            let _ = self.limit.ended.set(WRITES);
            return Err(ENDED);
        }
        // A request of this run waits (one that another call of the same step left, say): nothing
        // new starts, whatever the way out of the call; beside a subtask only another subtask.
        if self.asking(name).await? {
            return Ok((json!({"error": WAITING}), None));
        }
        // What a command on Lumen's computer answers is read whole first: the end of long output says whether it
        // waits for a tool of the run.
        let computer = name.starts_with("lumen_computer_")
            && crate::own_computer::elsewhere(arguments).is_none();
        let mut result = self
            .execute(
                name,
                arguments,
                call,
                computer || script.is_some(),
                script.map(|(_, command)| command),
            )
            .await?;
        if computer {
            if result["calls"] == true {
                result = self.script(arguments, call, result).await?;
            }
            result = answer(call, arguments, &result);
        }
        // The call is answered as usual. If it left a request for the person's answer, the run
        // waits: the exchange ends once the engine's step is over.
        self.asking(name).await?;
        Ok((result, Some(call)))
    }

    /// Whether the call `name` may not start: a request of this run waits for the person's answer, or the run waits for
    /// work in this generation (subtasks, `lumen_wait`) and this adds none. In both cases the run waits.
    async fn asking(&self, name: &str) -> Result<bool, ApiError> {
        let mut tx = self.actor().await?;
        let asking = crate::service_jobs::waiting(&mut tx, self.task).await?;
        let parted = !asking && crate::subtask::waiting(&mut tx, self.task).await?;
        tx.commit().await?;
        if asking || parted {
            self.waiting.store(true, Ordering::Release);
        }
        Ok(asking || parted && !BESIDE.contains(&name))
    }

    /// The receipts a continuation carried over: calls that were carried out and whose result the
    /// engine never recorded (`taskexec_resume`).
    async fn carried(&self) -> Result<Vec<Value>, ApiError> {
        let mut tx = self.actor().await?;
        let carried: Option<SqlJson<Value>> =
            sqlx::query_scalar("SELECT engine_trace->'resume'->'carried' FROM tasks WHERE id=$1")
                .bind(self.task)
                .fetch_one(tx.connection())
                .await?;
        tx.commit().await?;
        Ok(carried
            .and_then(|carried| carried.0.as_array().cloned())
            .unwrap_or_default())
    }

    /// Uses up the marks of `marks`, the carried receipts of one call, in one step: `Some`, with what Lumen kept of
    /// `ran`, while one of them still stood.
    async fn uncarry(&self, marks: &[String], ran: &str) -> Result<Option<Value>, ApiError> {
        let mut tx = self.actor().await?;
        let kept: Option<SqlJson<Value>> = sqlx::query_scalar(
            "UPDATE tasks SET engine_trace=jsonb_set(engine_trace,'{resume,carried}',(engine_trace#>'{resume,carried}')-$2::text[])
             WHERE id=$1 AND actor_id=lumen_uid() AND generation=$3 AND state='running' AND lease_until>clock_timestamp()
               AND (engine_trace#>'{resume,carried}')?|$2::text[]
             RETURNING (SELECT jsonb_build_object('at',to_char(c.created AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI'),
                    'job',c.result->>'id','exit',c.result->'exit_code')
                FROM assistant_tool_calls c WHERE c.id=$4::uuid)",
        )
        .bind(self.task)
        .bind(marks)
        .bind(self.generation)
        .bind(ran)
        .fetch_optional(tx.connection())
        .await?;
        tx.commit().await?;
        Ok(kept.map(|kept| kept.0))
    }

    /// The run waits: for the person's answer to a request, for its subtasks or for work it named.
    pub(crate) fn waiting(&self) -> bool {
        self.waiting.load(Ordering::Acquire)
    }

    /// The results an earlier listener held, as the model reads them, named by their references
    /// (`tool_host::delivery`): only receipts of this person with a computer to agree, from a run of this engine
    /// session. A run is its session alone, except a Code turn: its conversation goes on from run to run. What
    /// became of a result is the session's too: `delivered` to the model service by any of its runs stays so, and
    /// one that was only ever refused comes without its text.
    async fn restore(&self, calls: Vec<Uuid>) -> Result<Value, ApiError> {
        self.validate().await?;
        let mut tx = self.actor().await?;
        type Receipt = (Uuid, String, SqlJson<Value>, SqlJson<Value>, Option<bool>);
        let rows: Vec<Receipt> = sqlx::query_as(
            "WITH runs AS (SELECT $1::uuid id UNION SELECT other.task_id FROM code_native_turns mine JOIN code_native_turns other USING(entry_id,session_id) WHERE mine.task_id=$1) SELECT c.id,c.name,c.arguments,c.result,(SELECT bool_or((t.engine_trace->'delivery'->>c.id::text)::boolean) FROM tasks t JOIN runs USING(id)) FROM assistant_tool_calls c WHERE c.task_id IN (SELECT id FROM runs) AND c.actor_id=lumen_uid() AND c.id=ANY($2) AND c.result IS NOT NULL",
        )
        .bind(self.task)
        .bind(calls)
        .fetch_all(tx.connection())
        .await?;
        tx.commit().await?;
        let mut kept = Vec::new();
        for (call, name, SqlJson(arguments), SqlJson(result), delivered) in rows {
            let result = answer(call, &arguments, &Self::opened(&name, result)?);
            let (content, devices) = presented(&name, &arguments, result)?;
            if !devices.is_empty() {
                let text = content[0]["text"]
                    .as_str()
                    .filter(|_| delivered != Some(false));
                kept.push(json!({"call":call,"devices":devices,"text":text,"delivered":delivered == Some(true)}));
            }
        }
        Ok(Value::from(kept))
    }

    /// What became of the first delivery of these results. Delivered once, a result stays delivered.
    async fn settled(&self, calls: Vec<Uuid>, delivered: bool) -> Result<Value, ApiError> {
        let mut tx = self.actor().await?;
        sqlx::query("UPDATE tasks SET engine_trace=jsonb_set(coalesce(engine_trace,'{}'::jsonb),'{delivery}',coalesce(engine_trace->'delivery','{}'::jsonb)||coalesce((SELECT jsonb_object_agg(call,$3::boolean OR coalesce(engine_trace->'delivery'->>call::text='true',false)) FROM unnest($2::uuid[]) call),'{}'::jsonb)) WHERE id=$1 AND actor_id=lumen_uid()")
            .bind(self.task)
            .bind(calls)
            .bind(delivered)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        Ok(Value::Null)
    }

    /// Tells a run once that a limit is nearly used up, and leaves to it what to do about that. Once for the engine
    /// session, which keeps what it was told: after her answer or a restart it is not told again, unless the session
    /// is a new one.
    async fn notice(&self) -> Option<Value> {
        let used = self.limit.near.get()?;
        let mut tx = self.actor().await.ok()?;
        let first = sqlx::query("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}')||jsonb_build_object('warned',coalesce(engine_session,'')) WHERE id=$1 AND engine_trace->>'warned' IS DISTINCT FROM coalesce(engine_session,'')")
            .bind(self.task)
            .execute(tx.connection())
            .await
            .ok()?
            .rows_affected()
            == 1;
        tx.commit().await.ok()?;
        if !first {
            return None;
        }
        // Asked only now, in a transaction of its own: the check locks what the run stands on before its task, never after.
        // The run is marked as told: from here on the note goes out, at worst without the way of waking.
        let wake = match self.actor().await {
            Ok(mut tx) => self
                .permitted(&mut tx, &mut Standing::default(), "lumen_wake", None)
                .await
                .is_ok(),
            Err(_) => false,
        };
        let rest = if wake {
            "go on with the rest in a new turn that you set with lumen_wake, or tell the person what is missing"
        } else {
            "and report in your answer what is still missing"
        };
        Some(
            json!({"type":"text","text":format!("Lumen notice, not from the person: this run has used {used}; at the limit it ends. Decide now: finish what you began, save where it stands, {rest}.")}),
        )
    }

    /// The answer of one listener operation (`check`, `list`, `call`, and what it asks about held results).
    pub(crate) async fn dispatch(&self, operation: &str, data: Value) -> Result<Value, ApiError> {
        match operation {
            "confirm" => {
                self.validate().await?;
                let devices: Vec<Uuid> = serde_json::from_value(data).map_err(|_| ENDED)?;
                let proof = json!({"confirm":{"actor":self.actor,"devices":devices}});
                let answer = crate::worker::clock::internal(
                    proof,
                    crate::mcp_desktop::HOLD.as_secs(),
                    COMPUTER_DOWN,
                )
                .await?;
                self.validate().await?;
                // Only her computer's no is a refusal.
                let current = answer["current"].as_bool();
                if current == Some(false) {
                    return Ok(json!(false));
                }
                // Recheck ownership and device control *after* the desktop round trip.
                // Never hold a database transaction while waiting for the computer.
                let mut tx = self.actor().await?;
                if !crate::own_computer::her_run(&mut tx, self.task).await?.1 {
                    return Err(ENDED);
                }
                // A computer that is not hers any more never agrees again.
                let owned = crate::mcp_desktop::desktops(&mut tx).await?;
                if !devices.iter().all(|id| owned.contains_key(id)) {
                    return Ok(json!(false));
                }
                // Without an answer this fails: the result stays back here, and a later listener asks again.
                if current.is_none() {
                    return Err(ApiError(StatusCode::SERVICE_UNAVAILABLE, COMPUTER_DOWN));
                }
                if let Some(source) = self.device
                    && devices.iter().any(|target| *target != source)
                {
                    crate::code_content::device(&mut tx, source, &["tasks", "device_control"])
                        .await?;
                }
                tx.commit().await?;
                Ok(json!(true))
            }
            "restore" => {
                self.restore(serde_json::from_value(data).map_err(|_| ENDED)?)
                    .await
            }
            "settled" => {
                let calls = serde_json::from_value(data["calls"].clone()).map_err(|_| ENDED)?;
                self.settled(calls, data["delivered"] == true).await
            }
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
            "call" => Ok(match tool_lazy::unpack(&data) {
                // A malformed `lumen_tool_call` runs nothing; the model reads why.
                Err(error) => {
                    json!({"content":[{"type":"text","text":python_json(&json!({"error":error}))}],"isError":true})
                }
                Ok((data, loaded)) => match self.call(&data, loaded, None).await {
                    Ok((result, receipt)) => {
                        let failed = result.get("error").is_some() || result["isError"] == true;
                        let name = data["name"].as_str().ok_or(ENDED)?;
                        let (mut content, devices) = presented(name, &data["arguments"], result)?;
                        // Lumen's own note beside an answer, no part of it: not in the receipt, so neither in her
                        // view nor in later turns. Not on a held answer, whose place a reference takes.
                        if devices.is_empty()
                            && let Some(note) = self.notice().await
                            && let Some(parts) = content.as_array_mut()
                        {
                            parts.push(note);
                        }
                        let mut reply = json!({"content":content,"isError":failed});
                        // Held only where a receipt keeps the answer, for a later listener to read it
                        // back from there. An answer without one never ran and holds nothing of a computer.
                        if let Some(call) = receipt
                            && !devices.is_empty()
                        {
                            reply["_delivery"] = json!([call, devices]);
                        }
                        reply
                    }
                    Err(_) => {
                        self.failed.store(true, Ordering::Release);
                        crate::worker::log("task.tool.stopped", &self.task.to_string());
                        json!({"content":[{"type":"text","text":STOPPED}],"isError":true})
                    }
                },
            }),
            _ => Err(ENDED),
        }
    }
}

/// The listing of a run from the tools it may use (`Tools::offered`): the direct ones as they are, and, when others
/// remain, the two tools that load them (`tool_lazy`) with their names in one order.
fn listed(offered: Vec<(bool, Value)>) -> Vec<Value> {
    let (mut tools, mut deferred) = (Vec::new(), Vec::new());
    for (direct, tool) in offered {
        match direct {
            true => tools.push(tool),
            false => deferred.push(tool["name"].as_str().unwrap_or_default().to_owned()),
        }
    }
    if !deferred.is_empty() {
        deferred.sort_unstable();
        tools.extend(tool_lazy::listing(&deferred));
    }
    tools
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
            Fault::Slow => ApiError(StatusCode::GATEWAY_TIMEOUT, crate::tool_host::SLOW),
            Fault::Reported(error, _) => error,
        })
}

fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)
}

/// Truncating the visible text must not discard its image or its confirmation requirements.
fn carry_metadata(to: &mut Value, from: &Value) {
    for key in ["_image", "_confirm_computers"] {
        if let Some(value) = from.get(key) {
            to[key] = value.clone();
        }
    }
}

/// A result as its receipt keeps it: all of it, up to `KEPT_LIMIT` characters of its text. Beyond
/// that its beginning, with the size and what the cut left out, so that nobody takes it for the whole.
fn kept(result: Value) -> Value {
    let text = bare(&result).to_string();
    let size = text.chars().count();
    if size <= KEPT_LIMIT {
        return result;
    }
    let mut cut = json!({"truncated":true,"kept":KEPT_LIMIT,"size":size,
        "text":text.chars().take(KEPT_LIMIT).collect::<String>()});
    carry_metadata(&mut cut, &result);
    cut
}

/// What reaches the model of a kept result: all of it up to `RESULT_LIMIT` characters of its text,
/// else its beginning, its size and where to read on. Alike for every tool and every run.
pub(crate) fn answer(call: Uuid, arguments: &Value, result: &Value) -> Value {
    let (text, start) = receipt(arguments, result);
    let size = text.chars().count() - start - 1;
    if size <= RESULT_LIMIT {
        return result.clone();
    }
    let (head, next) = part(&text, start);
    // `offset`, not `next_offset`: a tool's own `next_offset` pages that tool and stays inside the text.
    let mut shown = json!({"truncated":true,"size":size,"call":call,"offset":next,"text":head,
        "hint":format!("Only the beginning is shown; the whole result is kept. Read on with lumen_conversation_read (view=call, id={call}, offset=this offset); each part names the next offset until it is null. This offset reads the receipt; it is not a page of the tool.")});
    carry_metadata(&mut shown, result);
    shown
}

#[test]
fn delivery_metadata_is_never_text_and_survives_both_cuts() {
    let device = Uuid::new_v4();
    let stored = kept(json!({"text":"a".repeat(KEPT_LIMIT+5),"_confirm_computers":[device]}));
    let displayed = answer(Uuid::new_v4(), &json!({}), &stored);
    for result in [stored, displayed] {
        assert_eq!(result["truncated"], true);
        assert_eq!(result["_confirm_computers"], json!([device]));
        assert!(!receipt(&json!({}), &result).0.contains(&device.to_string()));
    }
}

/// Marks a result that holds nothing of a computer: there is none to ask before the model reads it.
fn unasked(name: &str, arguments: &Value, result: &mut Value) {
    if tool_contract::computers(name, arguments, result).is_ok_and(|devices| !devices.is_empty()) {
        result["_confirm_computers"] = json!([]);
    }
}

/// What the model reads of a call's answer, and the computers that have to agree before it does.
fn presented(
    name: &str,
    arguments: &Value,
    mut result: Value,
) -> Result<(Value, Vec<Uuid>), ApiError> {
    let devices = tool_contract::computers(name, arguments, &result)?;
    if let Some(fields) = result.as_object_mut() {
        fields.remove("_confirm_computers");
    }
    Ok((content(name, &result), devices))
}

/// MCP content of a result: its JSON text, and page images as image parts.
fn content(name: &str, result: &Value) -> Value {
    let without = |key: &str| {
        let mut visible = result.clone();
        if let Some(fields) = visible.as_object_mut() {
            fields.remove(key);
        }
        json!({"type":"text","text":python_json(&visible)})
    };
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
    fn a_run_is_listed_its_direct_tools_and_the_names_of_the_others_once() {
        let tool =
            |name: &str| json!({"name":name,"description":"d","inputSchema":{"type":"object"}});
        let tools = listed(vec![
            (true, tool("lumen_a")),
            (false, tool("lumen_z")),
            (false, tool("lumen_b")),
            (true, tool("lumen_c")),
        ]);
        let names: Vec<&str> = tools
            .iter()
            .filter_map(|tool| tool["name"].as_str())
            .collect();
        assert_eq!(
            names,
            ["lumen_a", "lumen_c", tool_lazy::DESCRIBE, tool_lazy::CALL]
        );
        assert_eq!(
            tools[3]["inputSchema"]["properties"]["name"]["enum"],
            json!(["lumen_b", "lumen_z"])
        );
        // Where nothing is loaded on demand the mechanism adds nothing.
        assert_eq!(listed(vec![(true, tool("lumen_a"))]), vec![tool("lumen_a")]);
        assert!(listed(vec![]).is_empty());
    }

    #[test]
    fn the_first_listing_of_the_whole_contract_stays_small() {
        // Every tool a run could ever be offered, as the engine is listed them: the bytes only go down. A tool made
        // direct, a longer description or a longer name is asked for here, with the reason it is worth it.
        let (mut whole, mut offered) = (0, Vec::new());
        for (name, spec) in tool_contract::all() {
            let tool = json!({"name":name,"description":spec["description"],"inputSchema":schema(&spec["inputSchema"])});
            whole += tool.to_string().len();
            offered.push((tool_contract::direct(spec), tool));
        }
        let first: usize = listed(offered)
            .iter()
            .map(|tool| tool.to_string().len())
            .sum();
        assert!(first * 3 < whole && first <= 38_000, "{first} of {whole}");
    }

    #[test]
    fn page_images_become_image_parts() {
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
    }

    fn big() -> (Uuid, Value, Value) {
        let body: String = (0..9000)
            .map(|i| format!("Zeile {i}: \"Wert\" ä😀\n\t"))
            .collect();
        (
            Uuid::from_u128(7),
            json!({"id":"n","note":"\"q\""}),
            json!({"id":"n","body":body,"revision":3}),
        )
    }

    #[test]
    fn a_result_up_to_the_limit_passes_whole_and_a_larger_one_names_where_to_read_on() {
        let (call, arguments, result) = big();
        let small = json!({"id":"n","body":"x".repeat(RESULT_LIMIT - 30)});
        assert!(bare(&small).to_string().chars().count() <= RESULT_LIMIT);
        assert_eq!(answer(call, &arguments, &small), small);
        let shown = answer(call, &arguments, &result);
        let text = shown["text"].as_str().unwrap();
        assert!(shown["truncated"] == true && shown["call"] == call.to_string());
        assert!(shown["size"].as_u64().unwrap() > 200_000 && !text.is_empty());
        assert!(shown["hint"].as_str().unwrap().contains(&call.to_string()));
        // The answer itself stays within the limit; so does one part of a read on.
        assert!(python_json(&shown).chars().count() <= RESULT_LIMIT);
        assert!(shown["offset"].as_u64().unwrap() > 0 && shown.get("next_offset").is_none());
    }

    #[test]
    fn the_head_and_the_parts_after_it_are_the_whole_result_to_the_last_character() {
        let (call, arguments, result) = big();
        let shown = answer(call, &arguments, &result);
        let (whole, start) = receipt(&arguments, &result);
        let mut text = shown["text"].as_str().unwrap().to_owned();
        let mut next = shown["offset"].as_u64().map(|at| at as usize);
        let mut parts = 0;
        while let Some(offset) = next {
            let (more, after) = part(&whole, offset);
            let reader = json!({"id":Uuid::nil(),"state":"completed","uncertain":false,"text":more,"next_offset":after,"evidence":{"turns":[{"id":Uuid::nil(),"revision":1,"generation":1}]}});
            assert!(python_json(&reader).chars().count() <= RESULT_LIMIT);
            text += &more;
            (next, parts) = (after, parts + 1);
        }
        assert!(parts > 10);
        assert_eq!(text, whole.chars().skip(start).collect::<String>());
        // What is left over is the result and the closing brace of the receipt text.
        assert_eq!(
            serde_json::from_str::<Value>(text.strip_suffix('}').unwrap()).unwrap(),
            result
        );
    }

    #[test]
    fn a_part_counts_what_its_escapes_add() {
        let quotes = "\"".repeat(30_000);
        let (first, next) = part(&quotes, 0);
        // Three quarters of the limit, and a quote takes two characters of a JSON string.
        let half = RESULT_LIMIT / 4 * 3 / 2;
        assert_eq!(first.chars().count(), half);
        assert_eq!(next, Some(half));
        let (last, end) = part("abc", 1);
        assert_eq!((last.as_str(), end), ("bc", None));
        assert_eq!(part("abc", 9), (String::new(), None));
    }

    #[test]
    fn pictures_are_no_text_and_stay_with_the_answer_whatever_its_text_is_cut_to() {
        let call = Uuid::from_u128(1);
        let picture = json!({"mime_type":"image/jpeg","data":"A".repeat(130_000)});
        let page = json!({"text":"Visual source view","_image":picture});
        assert_eq!(answer(call, &json!({}), &page), page);
        let long = json!({"text":"x".repeat(40_000),"_image":picture});
        let shown = answer(call, &json!({}), &long);
        assert_eq!(shown["truncated"], true);
        assert_eq!(shown["_image"], picture);
        assert!(!shown["text"].as_str().unwrap().contains("AAAA"));
        // The receipt keeps the data, the text that is read does not show it.
        assert!(kept(long.clone()) == long);
    }

    #[test]
    fn a_receipt_keeps_a_result_up_to_one_cap_and_says_what_a_larger_one_lost() {
        let (call, arguments, result) = big();
        assert_eq!(kept(result.clone()), result);
        let huge = json!({"body":"ä".repeat(KEPT_LIMIT)});
        let cut = kept(huge.clone());
        assert!(cut["truncated"] == true && cut["kept"] == KEPT_LIMIT);
        assert!(cut["size"].as_u64().unwrap() > KEPT_LIMIT as u64);
        assert_eq!(cut["text"].as_str().unwrap().chars().count(), KEPT_LIMIT);
        // What is kept is still read to its end: the text it writes stays far below the reader's 4 MiB.
        assert!(receipt(&arguments, &cut).0.chars().count() < 4 * 1024 * 1024);
        let shown = answer(call, &arguments, &cut);
        assert!(shown["size"].as_u64().unwrap() > KEPT_LIMIT as u64);
    }

    #[test]
    fn runtime_and_reader_tools_get_their_own_deadlines() {
        assert_eq!(mode("lumen_notes_search"), ("tool", 20));
        assert_eq!(mode("lumen_code_git"), ("tool", 200));
        assert_eq!(mode("lumen_files_read"), ("tool", 170));
        // A file a chat lets be read is read by the same reader, so its call gets the same time.
        assert_eq!(mode("lumen_chat_read"), ("tool", 170));
        // A connected write ends its waits itself (its turn on the account, the look, the write): below the call's time,
        // which in turn stays below the 180 s after which a direct run gives a call up (`tool_host::CALL`).
        let connected = mode("lumen_calendar_propose").1;
        assert!(connected > crate::calendar_remote::TURN.as_secs() + 35 + 35 && connected < 180);
        // Given up with its run: a reading of files and mail, never what changes something or acts outside.
        let reads = |name| only_reads(crate::tool_contract::get(name).ok().unwrap());
        assert!(reads("lumen_chat_read") && reads("lumen_files_read"));
        assert!(!reads("lumen_drive_copy") && !reads("lumen_infrastructure_run"));
        assert_eq!(mode("lumen_wait"), ("task-context", 40));
        assert_eq!(resource("lumen_media_result"), Some("media_result"));
        assert_eq!(resource("lumen_notes_read"), None);
    }
}

#[tokio::test]
async fn without_a_free_place_no_helper_process_starts() {
    let places = &crate::database_budget::HELPER_PLACES;
    let held = places
        .acquire_many(places.available_permits() as u32)
        .await
        .unwrap();
    // The mode is no flag the test binary knows, so a helper that started would end at once without a word.
    let refused = isolated("--no-helper", &json!({}), 1).await;
    assert!(
        matches!(
            refused,
            Err(Fault::Told(ApiError(StatusCode::TOO_MANY_REQUESTS, _), _))
        ),
        "a helper started anyway"
    );
    drop(held);
}
