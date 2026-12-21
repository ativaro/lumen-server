//! A signed connector ticket names one actor, running task generation and service revision.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    mcp_grants as grants,
    mcp_receipts::{Outcome, Record},
    mcp_transport::{Authority, Credential},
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
    sync::{Arc, LazyLock, Mutex},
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
        if all.len() >= 64 && !all.contains_key(&(connection, revision)) {
            all.clear();
        }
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

/// The refusal of a changing call in a run nobody watches: nothing was sent.
const UNWATCHED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Leitplanke Dienst: In einem Lauf, dem niemand zuschaut, ruft Lumen nur Werkzeuge auf, die der Dienst als lesend ausweist. Dieses weist er nicht als lesend aus, oder Lumen kennt es nicht aus seiner Werkzeugliste. Nichts wurde gesendet. Eine Änderung braucht die Erlaubnis der Person: Schlage sie ihr in deiner Meldung vor.",
);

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
    // What a connected service of hers holds is hers: a question others in a chat read along reaches none. A project
    // conversation has her release per project (`tool_remote::context_allowed`).
    match crate::project_chat::readers(tx, id).await? {
        crate::project_chat::Readers::Nobody | crate::project_chat::Readers::Project => {}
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
}

async fn authorize(db: &Database, ticket: &Ticket) -> Result<Access, ApiError> {
    let mut tx = db.mcp_actor(ticket.user_id).await?;
    let (connection, config, grant, system, watched) = check(db, ticket, &mut tx).await?;
    Ok(Access {
        transaction: tx,
        connection,
        config,
        grant,
        system,
        watched,
    })
}

async fn check(
    db: &Database,
    ticket: &Ticket,
    tx: &mut RequestTransaction,
) -> Result<(Value, Value, Option<Arc<grants::Grant>>, Option<Uuid>, bool), ApiError> {
    let scope = authority(db, tx, ticket.task_id, ticket.generation, true).await?;
    let system = crate::infrastructure::system(tx, ticket.task_id, ticket.connection_id).await?;
    let (row, cfg) = grants::service(tx, ticket.connection_id, false).await?;
    if row["revision"] != ticket.revision
        || cfg["enabled"] != true
        || cfg["allow_tools"] != true
        || cfg["vault_ref"].is_object() != (ticket.purpose == "vault-mcp")
        || !crate::tool_remote::context_allowed(&cfg, &scope)
    {
        return Err(denied());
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
    let grant = if ticket.purpose == "vault-mcp" {
        Some(grants::live(db, ticket.connection_id, i64::from(ticket.revision)).await?)
    } else {
        None
    };
    if grant.is_none() {
        grants::prune_task_scopes(
            tx,
            &format!("stored:{}:{}", ticket.connection_id, ticket.revision),
        )
        .await?;
    }
    Ok((row, cfg, grant, system, scope.watched))
}

pub(crate) async fn receipt(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    row: &Value,
) -> Result<(), ApiError> {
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
    let (service, cfg) = grants::service(tx, connection_id, false).await?;
    if service["revision"] != meta["revision"]
        || service["origin"] != meta["origin"]
        || service["data_owner"] != crate::photo_publish::owner(task)?.key()
    {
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
        task_id: task["id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(denied)?,
        generation: task["generation"]
            .as_i64()
            .and_then(|v| i32::try_from(v).ok())
            .ok_or_else(denied)?,
        connection_id,
        revision: meta["revision"]
            .as_i64()
            .and_then(|v| i32::try_from(v).ok())
            .ok_or_else(denied)?,
    };
    check(db, &ticket, tx).await?;
    Ok(())
}

struct TaskAuthority {
    db: Database,
    ticket: Ticket,
    nonce: Option<Uuid>,
    origin: String,
    system: Option<Uuid>,
    watched: bool,
    record: tokio::sync::Mutex<Option<Arc<Record>>>,
}
impl TaskAuthority {
    async fn current(&self) -> Result<RequestTransaction, ApiError> {
        let access = authorize(&self.db, &self.ticket).await?;
        if access.grant.as_ref().map(|g| g.nonce) != self.nonce {
            return Err(grants::ended());
        }
        Ok(access.transaction)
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
            let record = Arc::new(Record::prepare(
                self.ticket.user_id,
                self.ticket.task_id,
                self.ticket.generation,
                &json!({"id":self.ticket.connection_id,"revision":self.ticket.revision,"origin":self.origin}),
                &request,
                secret.as_bytes(),
            )?);
            // A system of the Infrastructure app only reads, whoever asks. A run nobody watches
            // calls only what its service declared read-only, in every connection.
            let tool = request["params"]["name"].as_str().unwrap_or("");
            let exposed =
                !self.watched && crate::acts::exposed(&mut tx, self.ticket.task_id).await?;
            let refusal = match self.system {
                _ if exposed => Some(EXPOSED),
                Some(system) if !crate::infrastructure::reads(&mut tx, system, tool).await? => {
                    Some(crate::infrastructure::REFUSED)
                }
                None if !self.watched
                    && !declared_reads(self.ticket.connection_id, self.ticket.revision, tool) =>
                {
                    Some(UNWATCHED)
                }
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
            record.reserve(tx).await
        })
    }
    fn accept(&self, response: Value) -> BoxFuture<'_, Result<(), ApiError>> {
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
                return Ok(());
            };
            let Some(outcome) = record.accept(&response) else {
                return Ok(());
            };
            let (tx, outcome) = match self.current().await {
                Ok(tx) => (tx, outcome),
                Err(_) => (
                    self.db.mcp_actor(self.ticket.user_id).await?,
                    Outcome::unknown(),
                ),
            };
            record.finish(tx, outcome).await?;
            *slot = None;
            Ok(())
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
        record: tokio::sync::Mutex::new(None),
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

pub(crate) async fn vault_proxy(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    method: Method,
    headers: HeaderMap,
    body: Body,
) -> Result<Response<Body>, ApiError> {
    proxy(db, id, method, headers, body, "vault-mcp").await
}
pub(crate) async fn remote_proxy(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    method: Method,
    headers: HeaderMap,
    body: Body,
) -> Result<Response<Body>, ApiError> {
    proxy(db, id, method, headers, body, "remote-mcp").await
}
