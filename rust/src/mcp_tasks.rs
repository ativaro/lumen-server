//! A signed connector ticket names one actor, running task generation and service revision.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    mcp_grants as grants,
    mcp_receipts::{Answered, Outcome, Record},
    mcp_transport::{Authority, Credential, Passed},
};
use axum::{
    body::Body,
    extract::{Path, State},
    http::{HeaderMap, HeaderValue, Method, Response, StatusCode},
};
use futures_util::future::BoxFuture;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::{
    collections::HashMap,
    sync::{Arc, LazyLock, Mutex, OnceLock},
};
use uuid::Uuid;

/// The relay's answer to `HEAD` for a connection to a program says here whether its computer is there.
pub(crate) const CONNECTED: &str = "x-lumen-program";

/// What the service of each connection declared about its tools in a listing the relay saw: tool
/// name -> declared read-only (`mcp_client::read_only`). A run nobody watches calls only a tool
/// declared read-only here; a tool never listed since this server started is not. The relay is
/// one process and the engine lists the tools again at the start of every run.
static DECLARED: LazyLock<Mutex<HashMap<(Uuid, i32), Declared>>> = LazyLock::new(Mutex::default);
type Declared = HashMap<String, bool>;

/// The listing of a connection's tools as the relay saw it; pages of one listing add up.
fn declare(connection: Uuid, revision: i32, tools: &[Value]) {
    let mut seen: HashMap<String, bool> = HashMap::new();
    for tool in tools.iter().take(200) {
        let Some(name) = tool["name"].as_str().filter(|name| {
            (1..=128).contains(&name.len())
                && name
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
        }) else {
            continue;
        };
        let reads = crate::mcp_client::read_only(tool) && seen.get(name).is_none_or(|v| *v);
        seen.insert(name.to_owned(), reads);
    }
    if let Ok(mut all) = DECLARED.lock() {
        // One entry per connection: what it declared before it was saved again counts no more.
        all.retain(|(id, saved), _| *id != connection || *saved == revision);
        all.entry((connection, revision)).or_default().extend(seen);
    }
}

/// Whether the service declared the tool read-only in a listing this server saw.
fn declared_reads(connection: Uuid, revision: i32, tool: &str) -> bool {
    DECLARED.lock().is_ok_and(|all| {
        all.get(&(connection, revision))
            .and_then(|tools| tools.get(tool))
            .is_some_and(|reads| *reads)
    })
}

/// The refusal of any call after the run read private and foreign content: nothing was sent.
const EXPOSED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Leitplanke Dienst: Dieser Lauf hat Privates von dir und fremden Inhalt gelesen. Solange niemand zuschaut, ruft Lumen darum keinen Dienst mehr auf, auch kein lesendes Werkzeug: Ein Aufruf könnte das Gelesene als Text hinaustragen. Nichts wurde gesendet. Schlage es der Person in deiner Meldung vor.",
);

/// What goes to a service after private and foreign content, besides a tool call: the handshake, the discovery
/// and the listings. Their parameters are the engine's own, never what the model put together.
const PLAIN: [&str; 8] = [
    "server/discover",
    "initialize",
    "notifications/initialized",
    "ping",
    "tools/list",
    "resources/list",
    "resources/templates/list",
    "prompts/list",
];

/// The refusal of a changing call in a run that cannot wait for her (a subtask, whose run acts, and a Code turn):
/// nothing was sent.
const UNWATCHED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Leitplanke Dienst: In einem Lauf, dem niemand zuschaut, ruft Lumen nur Werkzeuge auf, die der Dienst als lesend ausweist. Dieses weist er nicht als lesend aus, oder Lumen kennt es nicht aus seiner Werkzeugliste. Nichts wurde gesendet. Eine Änderung braucht die Erlaubnis der Person: Schlage sie ihr in deiner Meldung vor.",
);

/// What a run is told of a change nobody watches: it waits for her on a card, nothing was sent.
const HELD: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Noch nicht ausgeführt: Niemand schaut zu, und dieses Werkzeug kann beim Dienst etwas ändern. Der Aufruf steht als Karte bei der Person, der Lauf wartet bis zu sieben Tage auf sie. Beende diesen Schritt. Nach ihrer Erlaubnis mache genau denselben Aufruf erneut, mit denselben Angaben.",
);

/// The refusal of a call she said no to, or did not answer, on its card (the service's question, or her permission).
const DECLINED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Nicht ausgeführt: Die Person hat diesen Aufruf abgelehnt oder nicht beantwortet. Nichts wurde gesendet. Wiederhole ihn in diesem Lauf nicht und sag ihr, dass es nicht getan wurde.",
);
/// A command does not reach a program on the person's computer (`tool_dispatch::service`).
const HERS: ApiError = ApiError(StatusCode::FORBIDDEN, crate::tool_dispatch::DIRECT);
/// What the model reads when its call went out and the exchange ended without an answer; the receipt says the same
/// (`Outcome::unknown`).
pub(crate) const UNCLEAR: &str = "Der Aufruf ging an den Dienst, aber seine Antwort kam nicht an: Die Verbindung wurde inzwischen geändert oder brach ab. Es ist unklar, ob er ausgeführt wurde. Wiederhole ihn nicht und sag der Person, dass der Ausgang unklar ist.";
/// The same for a tool the service declares reading.
const UNREAD: &str = "Die Antwort des Dienstes kam nicht an: Die Verbindung wurde inzwischen geändert oder brach ab. Das Werkzeug liest nur, derselbe Aufruf darf noch einmal hinaus.";
/// What the model is told in place of a question of the service.
const ASKED: &str = "Not carried out yet: the connected service asks the person something before it does this. The question is on a card for her now and this run waits for her answer, up to seven days. End this step. After her answer make exactly the same call again, with the same arguments.";
const AGAIN: &str = "Not carried out: the service did not accept her earlier answer (its question may have expired) and asks once more. She has a new card and this run waits. End this step. After her answer make exactly the same call again.";
const CODE_TURN: &str =
    "A Code turn cannot wait for her answer; tell her to ask Lumen in a conversation.";

/// The answer of a tool call that did nothing.
fn told(text: &str) -> Passed {
    Passed::End(
        json!({"result":{"content":[{"type":"text","text":text}],"isError":true,"resultType":"complete"}}),
    )
}

/// What the client says it can do about a question of the service: a form, where she can be asked, never a page to
/// open. In the handshake (2025-11-25) and on every request (2026-07-28).
pub(crate) fn capable(payload: &mut Value, forms: bool) -> bool {
    let initialize = payload["method"] == "initialize";
    let Some(params) = payload.get_mut("params").and_then(Value::as_object_mut) else {
        return false;
    };
    let capabilities = if initialize {
        params.get_mut("capabilities")
    } else {
        params
            .get_mut("_meta")
            .and_then(|meta| meta.get_mut("io.modelcontextprotocol/clientCapabilities"))
    };
    let Some(capabilities) = capabilities.and_then(Value::as_object_mut) else {
        return false;
    };
    if forms {
        capabilities.insert("elicitation".into(), json!({"form":{}}));
        true
    } else {
        capabilities.remove("elicitation").is_some()
    }
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Ticket {
    purpose: String,
    user_id: Uuid,
    task_id: Uuid,
    generation: i32,
    connection_id: Uuid,
    revision: i32,
}
fn ended() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Dieser Auftrag ist beendet oder wurde ersetzt.",
    )
}
fn denied() -> ApiError {
    ApiError(
        StatusCode::FORBIDDEN,
        "Keine aktuelle MCP-Auftragsfreigabe.",
    )
}

const CHANGED: &str = "Remote-MCP-Verbindung inzwischen geändert oder widerrufen.";
const CARRIES: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Diese Verbindung trägt jetzt ein Postfach oder einen Kalender und gibt Läufen ihre Werkzeuge nicht mehr.",
);

/// What an external-service call of a running task may act for.
pub(crate) struct Scope {
    pub code: Option<Uuid>,
    pub project: Option<Uuid>,
    pub routine: Option<Uuid>,
    /// Whether the person watches the run (`tasks.watched`).
    pub watched: bool,
}

/// The one task authority for external services (remote MCP, programs of the person's computer,
/// Vault MCP): a live personal assistant task, its Code turn, project conversation or manual routine, the
/// automation run it belongs to and its device grants. The relay answers every refusal with
/// one text; a model tool keeps the specific reason.
pub(crate) async fn authority(
    db: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
    generation: i32,
    relay: bool,
) -> Result<Scope, ApiError> {
    scope(db, tx, id, generation, relay, false).await
}

/// `authority` for the tool connection of a run: a task the person handed services to
/// (`service_refs`) reaches it too, with the tools of those services, but no remote connection
/// (`tool_remote::configuration` still asks `authority`). `authority` stays closed to services on
/// purpose: it is also the gate of the Vault MCP tools, and a routine's
/// background consent for a connection names routines without services (`code_targets_mcp.rs`, the
/// selection) while editing a routine leaves that selection untouched, so this check is what keeps
/// the old consent from reaching a routine that was given services since. The rule can go when the
/// consent follows the routine's services.
pub(crate) async fn tool_connection(
    db: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
    generation: i32,
) -> Result<Scope, ApiError> {
    scope(db, tx, id, generation, false, true).await
}

/// The task and its root's service limits. Listings use the current generation,
/// signed requests also have to match the generation on their receipt.
async fn bound(
    tx: &mut RequestTransaction,
    id: Uuid,
    generation: Option<i32>,
    relay: bool,
    delegated: bool,
) -> Result<(Value, Option<Uuid>), ApiError> {
    let no = |text: &'static str| {
        if relay {
            denied()
        } else {
            ApiError(StatusCode::FORBIDDEN, text)
        }
    };
    const PERSONAL: &str = "Remote-MCP-Verbindungen sind nur für persönliche Aufträge freigegeben.";
    const BACKGROUND: &str = "Dieser Hintergrundkontext ist nicht für MCP freigegeben.";
    let user = tx.session.id;
    // What bounds the rights of a run (the consent of a routine) is read from its root: a subtask has the context of the
    // run that handed it work, never a wider one (`lumen_root`).
    let task:Option<Json<Value>>=sqlx::query_scalar(r#"SELECT jsonb_build_object(
        'id',t.id,'actor_id',t.actor_id,'data_owner',lumen_data_key(t.data_owner),'generation',t.generation,'state',t.state,'live',t.lease_until>clock_timestamp(),
        'kind',t.kind,'target',t.target,'tools_enabled',t.tools_enabled,'service_refs',r.service_refs,'restricted',t.quellen IS NOT NULL OR r.quellen IS NOT NULL,'routine_id',r.routine_id,
        'routine_revision',r.routine_revision,'manual_run',r.manual_run,'watched',t.watched,'idempotency_key',t.idempotency_key,'tool_device_id',t.tool_device_id,
        'parent_id',t.parent_id,'rerun_of',t.rerun_of,'context_ids',t.context_ids,'attachments',t.attachments,'media_file',t.media_file,'photo_import_id',t.photo_import_id,
        'prompt',CASE WHEN t.idempotency_key LIKE 'cr:%' THEN t.prompt ELSE NULL END)
        FROM tasks t JOIN tasks r ON r.id=(SELECT lumen_root($1)) WHERE t.id=$1 AND t.actor_id=lumen_uid() AND r.actor_id=t.actor_id AND r.data_owner=t.data_owner FOR SHARE OF t"#)
        .bind(id).fetch_optional(tx.connection()).await?;
    let task = task.ok_or_else(ended)?.0;
    if generation.is_some_and(|g| task["generation"] != g)
        || task["state"] != "running"
        || task["live"] != true
    {
        return Err(ended());
    }
    let routine = task["routine_id"]
        .as_str()
        .map(|id| id.parse::<Uuid>().map_err(|_| denied()))
        .transpose()?;
    if task["kind"] != "assistant"
        || task["target"] != "server"
        || task["tools_enabled"] != true && routine.is_none()
        || !delegated && task["restricted"] == true
        || !delegated
            && task["service_refs"]
                .as_array()
                .is_none_or(|v| !v.is_empty())
        || task["data_owner"] != json!(crate::file_upload::Owner(user, None).key())
    {
        return Err(no(PERSONAL));
    }
    // What a connected service of hers holds is hers: a question others in a chat read along reaches none, and keeps
    // its own tools (`delegated`: a follow-up of such a question runs as a routine). A project conversation has her
    // release per project (`tool_remote::context_allowed`).
    match crate::project_chat::readers(tx, id).await? {
        crate::project_chat::Readers::Nobody | crate::project_chat::Readers::Project => {}
        crate::project_chat::Readers::Chat(_) | crate::project_chat::Readers::Guests(_)
            if delegated => {}
        crate::project_chat::Readers::Chat(_) | crate::project_chat::Readers::Guests(_) => {
            return Err(no(
                "Hier lesen andere im Chat mit: Verbundene Dienste gibt es hier nicht. Die Person kann dich mit „Nur ich“ fragen.",
            ));
        }
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(crate::file_upload::Owner(user, None).sql())
        .execute(tx.connection())
        .await?;
    if let Some(routine) = routine {
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'data_owner',lumen_data_key(data_owner),'revision',revision,'enabled',enabled,'kind',kind,'service_refs',service_refs,'prompt',prompt,'name',name,'source_ids',source_ids) FROM routines WHERE id=$1 AND user_id=lumen_uid() FOR SHARE")
            .bind(routine).fetch_optional(tx.connection()).await?;
        let row = row.ok_or_else(|| no(BACKGROUND))?.0;
        if row["revision"] != task["routine_revision"]
            || row["enabled"] != true && task["manual_run"] != true
            || row["kind"] != "assistant"
            || row["data_owner"] != task["data_owner"]
            || !delegated && row["service_refs"].as_array().is_none_or(|v| !v.is_empty())
        {
            return Err(no(BACKGROUND));
        }
        crate::task_control::manual(tx, &task).await?;
    }
    Ok((task, routine))
}

/// Same ceiling for a connection reached through a local tool as through the relay.
/// The listing has no relay ticket. A call additionally proves its live authority.
pub(crate) async fn connection(
    tx: &mut RequestTransaction,
    task: Uuid,
    service: Uuid,
    cfg: &Value,
    call: Option<Scope>,
) -> Result<(), ApiError> {
    let scope = if let Some(scope) = call {
        scope
    } else {
        let (row, routine) = bound(tx, task, None, false, false).await?;
        if let Some(device) = row["tool_device_id"].as_str() {
            crate::code_content::device(
                tx,
                device.parse().map_err(|_| denied())?,
                &["services", "tasks"],
            )
            .await?;
        }
        let (code, project) = sqlx::query_as("SELECT (SELECT entry_id FROM code_native_turns WHERE task_id=$1),(SELECT project_id FROM project_chat_contexts WHERE task_id=$1)")
            .bind(task).fetch_one(tx.connection()).await?;
        Scope {
            code,
            project,
            routine,
            watched: row["watched"] == true,
        }
    };
    if !crate::tool_remote::context_allowed(cfg, &scope) {
        return Err(denied());
    }
    crate::infrastructure::system(tx, task, service).await?;
    Ok(())
}

async fn scope(
    db: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
    generation: i32,
    relay: bool,
    delegated: bool,
) -> Result<Scope, ApiError> {
    let no = |text: &'static str| {
        if relay {
            denied()
        } else {
            ApiError(StatusCode::FORBIDDEN, text)
        }
    };
    const BACKGROUND: &str = "Dieser Hintergrundkontext ist nicht für MCP freigegeben.";
    let (task, routine) = bound(tx, id, Some(generation), relay, delegated).await?;
    let code: Option<Json<Value>> =
        sqlx::query_scalar("SELECT jsonb_build_object('mode',mode,'entry_id',entry_id) FROM code_native_turns WHERE task_id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let project: Option<Uuid> =
        sqlx::query_scalar("SELECT project_id FROM project_chat_contexts WHERE task_id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let mut entry = None;
    if let Some(code) = code.as_ref() {
        if project.is_some() || routine.is_some() {
            return Err(no(if project.is_some() {
                "Widersprüchliche Auftragskontexte."
            } else {
                BACKGROUND
            }));
        }
        let valid: bool = sqlx::query_scalar("SELECT lumen_lock_code_native_turn($1,true)")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .map_err(|e| {
                crate::task_read::policy(
                    e,
                    if relay {
                        crate::task_read::DENIED
                    } else {
                        "Die Code-Auftragsfreigabe wurde geändert oder entzogen."
                    },
                )
            })?;
        if code.0["mode"] != "build" || !valid {
            return Err(no("Planen erteilt keinen externen Dienstzugriff."));
        }
        let identity = code.0["entry_id"]
            .as_str()
            .and_then(|s| s.parse::<Uuid>().ok())
            .ok_or_else(denied)?;
        let item:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('project_id',project_id) FROM code_library WHERE id=$1 AND NOT archived AND kind='code' FOR SHARE").bind(identity).fetch_optional(tx.connection()).await?;
        let item = item.ok_or_else(denied)?.0;
        if let Some(project) = item["project_id"].as_str() {
            crate::project_collections::current(tx, project.parse().map_err(|_| denied())?).await?;
        }
        entry = Some(identity);
    } else if let Some(project) = project {
        if routine.is_some() {
            return Err(no("Widersprüchliche Auftragskontexte."));
        }
        sqlx::query("SELECT lumen_lock_project_chat_task($1,$2)")
            .bind(id)
            .bind(db.origin())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        let row = crate::project_collections::current(tx, project)
            .await
            .map_err(|e| {
                if relay || !matches!(e.0.as_u16(), 403 | 404 | 409) {
                    e
                } else {
                    ApiError(
                        StatusCode::FORBIDDEN,
                        "Das Projekt ist nicht mehr für diesen Dienstzugriff freigegeben.",
                    )
                }
            })?;
        if row["archived"] == true || !matches!(row["role"].as_str(), Some("manager" | "editor")) {
            return Err(no("Dieses Projekt hat keinen freigegebenen Dienstzugriff."));
        }
    }
    crate::code_workflow::task(db, tx, &task).await?;
    if let Some(device) = task["tool_device_id"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
    {
        let mut areas = vec!["services", if entry.is_some() { "code" } else { "tasks" }];
        if project.is_some() {
            areas.push("projects");
        }
        crate::code_content::device(tx, device, &areas).await?;
    }
    Ok(Scope {
        code: entry,
        project,
        routine,
        watched: task["watched"] == true,
    })
}

struct Access {
    transaction: RequestTransaction,
    connection: Value,
    config: Value,
    grant: Option<Arc<grants::Grant>>,
    /// The Infrastructure system this connection is entered as: read only, in any run.
    system: Option<Uuid>,
    /// Whether the person watches the run.
    watched: bool,
    /// A Code turn: it cannot wait for her answer to a card.
    code: bool,
}

async fn authorize(db: &Database, ticket: &Ticket) -> Result<Access, ApiError> {
    let mut tx = db.mcp_actor(ticket.user_id).await?;
    let (connection, config, system, watched, code) = check(db, ticket, &mut tx).await?;
    // One that carries a mailbox or a calendar by now gives no run its raw tools (`tool_remote::carriers`).
    if crate::tool_remote::carriers(&mut tx)
        .await?
        .contains(&ticket.connection_id)
    {
        return Err(CARRIES);
    }
    // The release of a Vault connection lives in the memory of this process, the API server, and nowhere else.
    let grant = if ticket.purpose == "vault-mcp" {
        Some(grants::live(db, ticket.connection_id, i64::from(ticket.revision)).await?)
    } else {
        grants::prune_task_scopes(
            &mut tx,
            &format!("stored:{}:{}", ticket.connection_id, ticket.revision),
        )
        .await?;
        None
    };
    Ok(Access {
        transaction: tx,
        connection,
        config,
        grant,
        system,
        watched,
        code,
    })
}

/// What the database says about the connection of a ticket; the release of a Vault connection is asked apart.
async fn check(
    db: &Database,
    ticket: &Ticket,
    tx: &mut RequestTransaction,
) -> Result<(Value, Value, Option<Uuid>, bool, bool), ApiError> {
    let scope = authority(db, tx, ticket.task_id, ticket.generation, true).await?;
    let system = crate::infrastructure::system(tx, ticket.task_id, ticket.connection_id).await?;
    // The run reads why its own connection is refused, a removed one too: never as 404, which the engine's MCP client
    // takes for a lost session.
    let refuse = |why| Err(ApiError(StatusCode::FORBIDDEN, why));
    let (row, cfg) = match grants::service(tx, ticket.connection_id, false).await {
        Err(error) if error.0 == StatusCode::NOT_FOUND => return refuse(CHANGED),
        Err(error) if crate::service_config::broken(&error) => return refuse(error.1),
        found => found?,
    };
    if cfg["enabled"] != true || cfg["allow_tools"] != true {
        return refuse("Diese Remote-MCP-Verbindung ist nicht mehr freigegeben.");
    }
    if !crate::tool_remote::context_allowed(&cfg, &scope) {
        return refuse("Dieser Dienst ist für das aktuelle Projekt nicht mehr freigegeben.");
    }
    if row["revision"] != ticket.revision
        || cfg["vault_ref"].is_object() != (ticket.purpose == "vault-mcp")
    {
        return refuse(CHANGED);
    }
    match crate::mcp_desktop::Program::of(tx.session.id, &cfg) {
        // A program on the person's computer: no address to approve, but the computer is still theirs.
        Some(program) => {
            if !crate::mcp_desktop::desktops(tx)
                .await?
                .contains_key(&program.device)
            {
                return Err(denied());
            }
        }
        None => {
            crate::service_config::approved(tx, row["origin"].as_str().ok_or_else(denied)?).await?
        }
    }
    Ok((row, cfg, system, scope.watched, scope.code.is_some()))
}

/// Whether the running task may see what a connected service answered one of her own earlier calls. `Err`: the call
/// is not hers, or this run has no right to her services. `Some`: the connection is no longer asked the way it was
/// (saved again, its Vault release ended, removed), with the refusal. That closes the answer; what Lumen itself
/// wrote into the call stays hers to read.
pub(crate) async fn receipt(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    row: &Value,
    granted: &mut std::collections::BTreeSet<String>,
) -> Result<Option<ApiError>, ApiError> {
    let meta = row["source_revisions"]["_remote_mcp"]
        .as_object()
        .ok_or_else(denied)?;
    if meta.len() != 6
        || [
            "id",
            "revision",
            "origin",
            "generation",
            "tool",
            "request_hash",
        ]
        .iter()
        .any(|k| !meta.contains_key(*k))
        || meta["generation"].as_i64().is_none()
        || meta["revision"].as_i64().is_none()
        || row["actor_id"] != task["actor_id"]
        || row["data_owner"] != task["data_owner"]
    {
        return Err(denied());
    }
    let connection_id = meta["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(denied)?;
    let task_id = task["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(denied)?;
    let generation = task["generation"]
        .as_i64()
        .and_then(|v| i32::try_from(v).ok())
        .ok_or_else(denied)?;
    // What this check asked before for the same run stands: its right, and the service as it was asked then.
    let right = format!("run {task_id} {generation}");
    let service = format!(
        "service {task_id} {generation} {connection_id} {} {}",
        meta["revision"], meta["origin"]
    );
    // The run's own right first: a personal task of hers that nobody else reads along.
    if !granted.contains(&right) {
        authority(db, tx, task_id, generation, true).await?;
        granted.insert(right);
    }
    // What Lumen itself wrote into her calls needs no word of the service (`conversation_read`, a run's own checks).
    if task["services"] == "unasked" || granted.contains(&service) {
        return Ok(None);
    }
    // Asking about the connection may refuse inside the database; the transaction has to stay usable.
    sqlx::query("SAVEPOINT mcp_receipt")
        .execute(tx.connection())
        .await?;
    let asked = async {
        let (service, cfg) = grants::service(tx, connection_id, false).await?;
        if service["revision"] != meta["revision"] || service["origin"] != meta["origin"] {
            return Err(denied());
        }
        let ticket = Ticket {
            purpose: if cfg["vault_ref"].is_object() {
                "vault-mcp"
            } else {
                "remote-mcp"
            }
            .into(),
            user_id: tx.session.id,
            task_id,
            generation,
            connection_id,
            revision: meta["revision"]
                .as_i64()
                .and_then(|v| i32::try_from(v).ok())
                .ok_or_else(denied)?,
        };
        check(db, &ticket, tx).await?;
        // Also here in a run's worker, which holds no release: asked of the API server, the way its calls take.
        if cfg["vault_ref"].is_object() {
            let run = crate::tool_remote::Run {
                task: task_id,
                actor: ticket.user_id,
                generation,
            };
            let reference = json!({"id":connection_id,"revision":ticket.revision});
            crate::tool_remote::require(run, &reference, "vault-mcp").await?;
        }
        Ok(())
    }
    .await;
    let (end, closed) = match asked {
        Ok(()) => ("RELEASE SAVEPOINT mcp_receipt", None),
        Err(error) if error.0.is_client_error() => {
            ("ROLLBACK TO SAVEPOINT mcp_receipt", Some(error))
        }
        Err(error) => return Err(error),
    };
    sqlx::query(end).execute(tx.connection()).await?;
    if closed.is_none() {
        granted.insert(service);
    }
    Ok(closed)
}

struct TaskAuthority {
    db: Database,
    ticket: Ticket,
    nonce: Option<Uuid>,
    origin: String,
    system: Option<Uuid>,
    watched: bool,
    code: bool,
    record: tokio::sync::Mutex<Option<Arc<Record>>>,
    /// Her yes that goes with this call: the card she answered (`question` and `answer`), if it is one.
    answered: tokio::sync::Mutex<Option<Value>>,
    /// The questions of this call she has answered that a service on the stream has asked again in this exchange.
    repeated: tokio::sync::Mutex<Vec<Value>>,
    /// Set when a call of this exchange was let out to the service: what is said if its answer never comes.
    sent: OnceLock<&'static str>,
}
impl TaskAuthority {
    async fn current(&self) -> Result<RequestTransaction, ApiError> {
        let access = authorize(&self.db, &self.ticket).await?;
        if access.grant.as_ref().map(|g| g.nonce) != self.nonce {
            return Err(grants::ended());
        }
        Ok(access.transaction)
    }

    /// The service asks her in the middle of the call (`mcp_questions`): its words go onto a card of this run, the
    /// call ends having done nothing, and the run waits. Her answer goes with the same call made again. The service
    /// is never answered about anything she has not seen.
    async fn question(&self, message: Value) -> Result<Passed, ApiError> {
        let mut slot = self.record.lock().await;
        let Some(record) = slot.clone() else {
            // Only a call of a tool can ask her: nothing else has a card to show.
            return Ok(Passed::End(
                json!({"error":{"code":-32603,"message":"Lumen asks the person only in a tool call."}}),
            ));
        };
        if message["result"].is_object() && message.get("id") != Some(&record.rpc) {
            return Ok(Passed::Withheld);
        }
        let question = match crate::mcp_questions::read(&message) {
            Ok(question) if !self.code => question,
            read => {
                let why = read.err().unwrap_or(CODE_TURN);
                record
                    .finish(self.current().await?, Outcome::without_effect("unanswered"))
                    .await?;
                *slot = None;
                return Ok(told(&format!(
                    "Not carried out: the service got no answer to its question. {why} Do not repeat the call; tell her."
                )));
            }
        };
        let answered = self.answered.lock().await.clone();
        let known = crate::mcp_questions::known(
            answered.as_ref(),
            &question,
            &mut *self.repeated.lock().await,
        );
        let (before, again) = match known {
            crate::mcp_questions::Known::Give(message) => return Ok(Passed::Answer(message)),
            crate::mcp_questions::Known::Ask { before, again } => (before, again),
        };
        let mut tx = self.current().await?;
        let english = crate::english::chosen(&mut tx).await?;
        let (service, _) = grants::service(&mut tx, self.ticket.connection_id, false).await?;
        let mut plan = crate::mcp_questions::card(
            english,
            service["title"].as_str().unwrap_or(""),
            record.tool(),
            &record.arguments,
            &question,
            again,
            before,
        )?;
        // A command waits for this call and makes it again itself (`tool_dispatch::script`).
        if crate::mcp_receipts::by_command(&record.rpc) {
            plan["outcome"] = json!({
                "allowed": "she answered the service's question. Nothing was carried out yet: the command that made the call makes it again by itself. Call lumen_computer_status with that command's id and wait; do not make the call yourself",
                "restarted": "she answered the service's question. If that call is listed as carried out, do not make it again; otherwise call lumen_computer_status with that command's id and wait: the command makes the call again by itself",
                "declined": "she declined; nothing was carried out. Do not make that call again in this run, and say that it was not done. The command still waits: lumen_computer_status with its id and wait gives it the refusal",
                "expired": "no answer arrived within seven days; nothing was carried out. Do not make that call again in this run, and say that it was not done. The command still waits: lumen_computer_status with its id and wait gives it the refusal"});
        }
        crate::tool_approval::request(
            &mut tx,
            record.task,
            self.ticket.generation,
            record.id,
            &plan,
        )
        .await?;
        record.finish(tx, Outcome::without_effect("asked")).await?;
        *slot = None;
        Ok(told(if again { AGAIN } else { ASKED }))
    }

    /// A change nobody watches: the call goes onto a card of the run, nothing is sent, and the run waits for her.
    async fn hold(&self, record: &Record, command: bool) -> Result<(), ApiError> {
        let mut tx = self.current().await?;
        let english = crate::english::chosen(&mut tx).await?;
        let (service, _) = grants::service(&mut tx, self.ticket.connection_id, false).await?;
        let plan = crate::mcp_questions::permission(
            english,
            service["title"].as_str().unwrap_or(""),
            record.tool(),
            &record.arguments,
            command,
        )?;
        crate::tool_approval::request(
            &mut tx,
            record.task,
            self.ticket.generation,
            record.id,
            &plan,
        )
        .await?;
        record.finish(tx, Outcome::without_effect("held")).await?;
        Ok(())
    }
}
impl Authority for TaskAuthority {
    fn check(&self) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async {
            self.current().await?.commit().await?;
            Ok(())
        })
    }
    fn message(&self, method: &str) -> BoxFuture<'_, Result<(), ApiError>> {
        let plain = PLAIN.contains(&method);
        Box::pin(async move {
            let mut tx = self.current().await?;
            // The same closing as for a tool call: after private and foreign content nothing but the
            // handshake and the listings goes to a service while nobody watches.
            if !plain && !self.watched && crate::acts::exposed(&mut tx, self.ticket.task_id).await?
            {
                return Err(EXPOSED);
            }
            tx.commit().await?;
            Ok(())
        })
    }
    fn start(&self, request: Value) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async move {
            let mut tx = self.current().await?;
            let secret = std::env::var("LUMEN_SECRET_KEY").map_err(|_| invalid())?;
            if secret.chars().count() < 32 {
                return Err(invalid());
            }
            let mut record = Record::prepare(
                self.ticket.user_id,
                self.ticket.task_id,
                self.ticket.generation,
                &json!({"id":self.ticket.connection_id,"revision":self.ticket.revision,"origin":self.origin}),
                &request,
                secret.as_bytes(),
            )?;
            // A system of the Infrastructure app only reads, whoever asks. In a run nobody watches a call of what
            // its service did not declare read-only waits for her on a card, in every connection; a subtask only reads
            // (its run acts) and a Code turn cannot wait for her.
            let tool = request["params"]["name"].as_str().unwrap_or("");
            let command = crate::mcp_receipts::by_command(&request["id"]);
            let declared = declared_reads(self.ticket.connection_id, self.ticket.revision, tool);
            record.reads = self.system.is_some() || declared;
            let record = Arc::new(record);
            let exposed =
                !self.watched && crate::acts::exposed(&mut tx, self.ticket.task_id).await?;
            let change = self.system.is_none() && !self.watched && !declared;
            let waits = change
                && !self.code
                // A subtask is not its own root.
                && sqlx::query_scalar::<_, bool>("SELECT lumen_root($1)=$1")
                    .bind(self.ticket.task_id)
                    .fetch_one(tx.connection())
                    .await?;
            let refusal = match self.system {
                // After private and foreign content nothing is looked up any more; a change she sees first.
                _ if exposed && !waits => Some(EXPOSED),
                Some(system) if !crate::infrastructure::reads(&mut tx, system, tool).await? => {
                    Some(crate::infrastructure::REFUSED)
                }
                _ if command && self.origin.starts_with("desktop://") => Some(HERS),
                _ if change && !waits => Some(UNWATCHED),
                _ => None,
            };
            if let Some(refusal) = refusal {
                // Nothing is sent. The refusal keeps a receipt: the owner sees what was tried.
                record.reserve(tx).await?;
                let tx = self.db.mcp_actor(self.ticket.user_id).await?;
                record.finish(tx, Outcome::refused()).await?;
                return Err(refusal);
            }
            let mut slot = self.record.lock().await;
            if slot.is_some() {
                return Err(ended());
            }
            *slot = Some(record.clone());
            match record.reserve(tx).await? {
                Some(Answered::No) => {
                    let tx = self.db.mcp_actor(self.ticket.user_id).await?;
                    record
                        .finish(tx, Outcome::without_effect("declined"))
                        .await?;
                    *slot = None;
                    return Err(DECLINED);
                }
                // Her answer to the service's own question goes with the call; her permission only lets it go.
                Some(Answered::Yes(plan)) if plan["question"]["forms"] != json!([]) => {
                    *self.answered.lock().await = Some(plan)
                }
                None if waits => {
                    self.hold(&record, command).await?;
                    *slot = None;
                    return Err(HELD);
                }
                Some(Answered::Yes(_)) | None => {}
            }
            let _ = self.sent.set(if record.reads { UNREAD } else { UNCLEAR });
            Ok(())
        })
    }
    fn unanswered(&self) -> Option<&'static str> {
        self.sent.get().copied()
    }
    fn outgoing(&self, mut payload: Value) -> BoxFuture<'_, Result<Option<Value>, ApiError>> {
        Box::pin(async move {
            let mut changed = capable(&mut payload, !self.code);
            // Protocol 2026-07-28: her answer and the state of the question go with the repeated call.
            if payload["method"] == "tools/call"
                && let Some(plan) = self.answered.lock().await.as_ref()
                && plan["question"]["stream"] != true
            {
                let retry = crate::mcp_questions::retry(&plan["question"], &plan["answer"])?;
                payload["params"]
                    .as_object_mut()
                    .ok_or_else(invalid)?
                    .extend(retry);
                changed = true;
            }
            Ok(changed.then_some(payload))
        })
    }
    fn pass(&self, response: Value) -> BoxFuture<'_, Result<Passed, ApiError>> {
        Box::pin(async move {
            if crate::mcp_questions::asks(&response) {
                return self.question(response).await;
            }
            self.accept(response).await?;
            Ok(Passed::On)
        })
    }
    fn accept(&self, response: Value) -> BoxFuture<'_, Result<bool, ApiError>> {
        Box::pin(async move {
            if let Some(tools) = response["result"]["tools"].as_array() {
                // The service's own tool listing is what later decides a call to it.
                match self.system {
                    Some(system) => {
                        let mut tx = self.current().await?;
                        crate::infrastructure::declared(&mut tx, system, tools).await?;
                        tx.commit().await?;
                    }
                    None => declare(self.ticket.connection_id, self.ticket.revision, tools),
                }
            }
            let mut slot = self.record.lock().await;
            let Some(record) = slot.as_ref() else {
                return Ok(false);
            };
            let Some(outcome) = record.accept(&response) else {
                return Ok(false);
            };
            let saved = match self.current().await {
                Ok(tx) => record.finish(tx, outcome).await?,
                Err(_) => {
                    let tx = self.db.mcp_actor(self.ticket.user_id).await?;
                    record.finish(tx, Outcome::unknown()).await?;
                    false
                }
            };
            *slot = None;
            Ok(saved)
        })
    }
    fn finish(&self) -> BoxFuture<'_, ()> {
        Box::pin(async {
            let mut slot = self.record.lock().await;
            if let Some(record) = slot.as_ref()
                && let Ok(tx) = self.db.mcp_actor(self.ticket.user_id).await
                && record.finish(tx, Outcome::unknown()).await.is_ok()
            {
                *slot = None;
            }
        })
    }
}

async fn proxy(
    db: Database,
    id: Uuid,
    method: Method,
    headers: HeaderMap,
    body: Body,
    purpose: &str,
) -> Result<Response<Body>, ApiError> {
    let mut tokens = headers.get_all("authorization").iter();
    let token = tokens
        .next()
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .filter(|s| s.len() <= 8192)
        .ok_or_else(denied)?;
    if tokens.next().is_some() {
        return Err(denied());
    }
    let ticket: Ticket = serde_json::from_value(crate::service_config::ticket(token, 3600)?)
        .map_err(|_| denied())?;
    if ticket.purpose != purpose
        || ticket.connection_id != id
        || ticket.generation < 0
        || ticket.revision < 1
    {
        return Err(denied());
    }
    let access = authorize(&db, &ticket).await?;
    access.transaction.commit().await?;
    let program = crate::mcp_desktop::Program::of(ticket.user_id, &access.config);
    if method == Method::HEAD {
        let mut response = Response::new(Body::empty());
        *response.status_mut() = StatusCode::NO_CONTENT;
        response
            .headers_mut()
            .insert("cache-control", HeaderValue::from_static("no-store"));
        if let Some(grant) = access.grant.as_ref() {
            response.headers_mut().insert(
                "x-lumen-grant-expires",
                HeaderValue::from_str(&grant.expires).map_err(|_| invalid())?,
            );
        }
        if program.as_ref().is_some_and(|program| program.connected()) {
            response
                .headers_mut()
                .insert(CONNECTED, HeaderValue::from_static("connected"));
        }
        return Ok(response);
    }
    let authority = Arc::new(TaskAuthority {
        db: db.clone(),
        ticket: ticket.clone(),
        nonce: access.grant.as_ref().map(|g| g.nonce),
        origin: access.connection["origin"]
            .as_str()
            .ok_or_else(denied)?
            .to_owned(),
        system: access.system,
        watched: access.watched,
        code: access.code,
        record: tokio::sync::Mutex::new(None),
        answered: tokio::sync::Mutex::new(None),
        repeated: tokio::sync::Mutex::new(Vec::new()),
        sent: OnceLock::new(),
    });
    let cfg = &access.config;
    let mut outgoing = HeaderMap::new();
    let (url, plaintext, secrets, scope) = if program.is_some() {
        (
            authority.origin.clone(),
            false,
            vec![],
            format!("stored:{id}:{}", ticket.revision),
        )
    } else if let Some(grant) = access.grant.as_ref() {
        outgoing.insert(
            axum::http::header::AUTHORIZATION,
            HeaderValue::from_str(&format!("Bearer {}", grant.token)).map_err(|_| invalid())?,
        );
        (
            grant.url.clone(),
            false,
            vec![grant.token.clone()],
            grant.nonce.to_string(),
        )
    } else {
        if cfg["oauth"] == true {
            let token = crate::mcp_oauth_tokens::ensure(
                id,
                || async {
                    let access = authorize(&db, &ticket).await?;
                    Ok((access.transaction, access.connection, access.config))
                },
                authority.clone(),
            )
            .await?;
            outgoing.insert(
                axum::http::header::AUTHORIZATION,
                HeaderValue::from_str(&format!("Bearer {token}")).map_err(|_| invalid())?,
            );
        } else {
            for (name, value) in cfg["headers"].as_object().ok_or_else(denied)? {
                outgoing.append(
                    axum::http::HeaderName::from_bytes(name.as_bytes()).map_err(|_| denied())?,
                    HeaderValue::from_str(value.as_str().ok_or_else(denied)?)
                        .map_err(|_| denied())?,
                );
            }
        }
        (
            cfg["url"].as_str().ok_or_else(denied)?.to_owned(),
            cfg["allow_plaintext"] == true,
            vec![],
            format!("stored:{id}:{}", ticket.revision),
        )
    };
    let credential = Credential {
        url,
        origin: authority.origin.clone(),
        plaintext,
        headers: outgoing,
        secrets,
        scope: crate::mcp_sessions::Scope {
            grant: scope,
            task: format!("{}:{}", ticket.task_id, ticket.generation),
        },
        authority,
        program,
    };
    // The run's call goes with the run: a request for a program on her computer that no desktop has taken yet is
    // taken back when the run has gone (`telemetry::with_the_page`), and is never handed out after it.
    crate::telemetry::with_the_page(crate::mcp_transport::relay(
        method,
        headers,
        body,
        credential,
        grants::hub().sessions.clone(),
    ))
    .await
}

pub async fn vault_proxy(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    method: Method,
    headers: HeaderMap,
    body: Body,
) -> Result<Response<Body>, ApiError> {
    proxy(db, id, method, headers, body, "vault-mcp").await
}
pub async fn remote_proxy(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    method: Method,
    headers: HeaderMap,
    body: Body,
) -> Result<Response<Body>, ApiError> {
    proxy(db, id, method, headers, body, "remote-mcp").await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_service_hears_of_forms_only_where_she_can_be_asked() {
        let engine = json!({"elicitation":{"form":{},"url":{}},"roots":{}});
        for (method, place) in [
            ("initialize", "/params/capabilities"),
            (
                "tools/call",
                "/params/_meta/io.modelcontextprotocol~1clientCapabilities",
            ),
        ] {
            let body = if method == "initialize" {
                json!({"method":method,"params":{"capabilities":engine}})
            } else {
                json!({"method":method,"params":{"_meta":{"io.modelcontextprotocol/clientCapabilities":engine}}})
            };
            let mut asked = body.clone();
            assert!(capable(&mut asked, true));
            assert_eq!(
                asked.pointer(place),
                Some(&json!({"elicitation":{"form":{}},"roots":{}}))
            );
            let mut code = body.clone();
            assert!(capable(&mut code, false));
            assert_eq!(code.pointer(place), Some(&json!({"roots":{}})));
        }
        let mut plain = json!({"method":"notifications/initialized"});
        assert!(!capable(&mut plain, true) && plain.get("params").is_none());
    }

    #[test]
    fn what_a_service_declared_stays_known_beside_many_others() {
        let reading = |name: &str| json!({"name":name,"annotations":{"readOnlyHint":true}});
        let id = Uuid::from_u128(1);
        declare(id, 1, &[reading("a")]);
        declare(id, 1, &[reading("b")]);
        for other in 2..400 {
            declare(Uuid::from_u128(other), 1, &[reading("a")]);
        }
        assert!(declared_reads(id, 1, "a") && declared_reads(id, 1, "b"));
        declare(id, 2, &[reading("b")]);
        assert!(!declared_reads(id, 1, "a") && !declared_reads(id, 2, "a"));
        assert!(declared_reads(id, 2, "b"));
    }
}
