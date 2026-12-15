//! Lumen handelt: per area what Lumen may change on its own in a run without a spectator – nur
//! lesen, mit Erlaubnis ändern, ohne Rückfrage – and the steps it takes there. Every step is an `acts`
//! row written before anything changes: the receipt. A step without asking needs a way back, and
//! „Zurücknehmen“ restores the old state while nothing changed it since. Sending, buying and
//! deleting are no kind of step, so no level can allow them. Content from outside (mail, web
//! pages, events) reaches these runs only as data; no tool changes a level, only the person does.
//! „Ohne Rückfrage“ holds only while the person has switched on that Lumen may act on its own
//! (`effective`); without that switch every area is at most „mit Erlaubnis ändern“. A run that has read
//! content that is not the person's takes no step without her yes either (`execute`, the outflow
//! guard's finding). One thing needs neither step nor yes: her own routines and wakes add new files
//! and folders to her Drive (`offered`).
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    notification_delivery::{self as delivery, Notice},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::sync::LazyLock;
use uuid::Uuid;

/// Tools that show anything of the person's own (`reads_private` in the contract, set for every
/// tool, true when in doubt): her mail, files, notes, memory, tasks, household, devices, accounts.
static PRIVATE: LazyLock<Vec<&'static str>> = LazyLock::new(|| {
    crate::tool_contract::all()
        .iter()
        .filter(|(_, spec)| spec["reads_private"] == true)
        .map(|(name, _)| name.as_str())
        .collect()
});

/// Whether the run has read something that is the person's own: a completed receipt of a tool with
/// `reads_private` or of one removed since in its family (`lumen_family`: its conversation and its subtasks), what a run of that family was
/// given along (`tasks.context_sources`: the notes that fit its task and the sources the person chose, but not
/// the memory that fits its task, which every run is given: user decision of 12.12.2026; a memory that holds foreign
/// content, `lumen_document_foreign`, still counts), or a source handed along by
/// the start (a routine's chosen notes) to it or to the run that handed work to it. A Code turn can read its
/// project files directly, so it holds private context even before it calls a Lumen tool. With `her_computer` a
/// command on the person's own computer counts too (see `exposed`).
pub(crate) async fn read_private(
    tx: &mut RequestTransaction,
    task: Uuid,
    her_computer: bool,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks me WHERE me.id IN ($1,lumen_root($1)) AND (me.context_ids<>'[]'::jsonb OR me.attachments<>'[]'::jsonb)) OR EXISTS(SELECT 1 FROM tasks t WHERE t.id IN (SELECT lumen_family($1)) AND (EXISTS(SELECT 1 FROM jsonb_array_elements(t.context_sources) s WHERE jsonb_exists(t.context_ids,s->>'id') OR NOT EXISTS(SELECT 1 FROM documents d WHERE d.kind='memory' AND NOT lumen_document_foreign(d) AND d.id=CASE WHEN s->>'id' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN (s->>'id')::uuid END)) OR EXISTS(SELECT 1 FROM code_native_turns n WHERE n.task_id=t.id) OR EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id AND c.state='completed' AND (c.name=ANY($2) OR c.name<>ALL($3) AND NOT jsonb_exists(c.source_revisions,'_remote_mcp') OR $4 AND c.name=ANY($5) AND coalesce(c.arguments->>'computer','')<>''))))")
        .bind(task)
        .bind(&*PRIVATE)
        .bind(crate::tool_contract::names())
        .bind(her_computer)
        .bind(crate::outflow::own_computer())
        .fetch_one(tx.connection())
        .await?)
}

/// The run holds the person's private content and has read what is not hers: what it knows could
/// leave by a text it writes. In a run nobody watches these ways are closed then: calls to remote
/// and delegated services, a request for access, and Lumen's own computer has no network. Reading
/// at a system of the Infrastructure app and its Messwerte stay open (user decision of 09.12.2026).
pub(crate) async fn exposed(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    if !crate::outflow::foreign(tx, task).await? {
        return Ok(false);
    }
    // What a command printed on the person's own computer is hers but not foreign (`outflow::foreign_here`): it
    // counts as private content once the run also read what is not hers elsewhere. Lumen's own computer shows
    // nothing of hers.
    Ok(read_private(tx, task, false).await?
        || crate::outflow::foreign_here(tx, &[task]).await? && read_private(tx, task, true).await?)
}

/// `exposed` for a call that may belong to no run: outside any run nothing was read.
async fn exposed_in(tx: &mut RequestTransaction, task: Option<Uuid>) -> Result<bool, ApiError> {
    match task {
        Some(task) => exposed(tx, task).await,
        None => Ok(false),
    }
}

/// What a closed channel answers the model.
pub(crate) const CLOSED: &str = "Dieser Lauf hat Privates von dir gelesen und fremden Inhalt (Mail, Webseite, Datei, Dienstantwort). Solange niemand zuschaut, ist von hier darum kein Dienstaufruf und keine Anfrage nach Zugangsdaten mehr möglich. Nichts wurde gesendet oder eingerichtet. Schlage es der Person in deiner Meldung vor.";
/// The tools that exist only in a run nobody watches.
pub(crate) const TOOLS: [&str; 2] = ["lumen_act", "lumen_house_read"];
/// The areas with a level, in the order the page shows them.
pub(crate) const AREAS: [&str; 6] = ["household", "mail", "calendar", "tasks", "notes", "files"];
/// Lumen's own notes go to this collection, never into one of the person's.
pub(crate) const COLLECTION: &str = "Von Lumen";
/// The one place of the rules for the model, part of the instructions of every run nobody watches.
const SKILL: &str = include_str!("../../server/skills/lumen-acts/SKILL.md");

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) enum Level {
    Read,
    Confirm,
    Unasked,
}
impl Level {
    pub(crate) fn parse(value: &str) -> Option<Self> {
        match value {
            "read" => Some(Self::Read),
            "confirm" => Some(Self::Confirm),
            "unasked" => Some(Self::Unasked),
            _ => None,
        }
    }
    pub(crate) fn name(self) -> &'static str {
        match self {
            Self::Read => "read",
            Self::Confirm => "confirm",
            Self::Unasked => "unasked",
        }
    }
}

/// The area a kind of step changes; anything else is no step.
pub(crate) fn area(kind: &str) -> Option<&'static str> {
    match kind {
        "note" => Some("notes"),
        "reminder" | "task" => Some("tasks"),
        "mail_sort" | "mail_change" => Some("mail"),
        "project_link" | "project_task" | "project_update" => Some("tasks"),
        "file" => Some("files"),
        "household" => Some("household"),
        _ => None,
    }
}

/// The highest level an area offers: the calendar changes only with the person's yes.
fn highest(area: &str) -> Level {
    if area == "calendar" {
        Level::Confirm
    } else {
        Level::Unasked
    }
}

/// What may run now: the stored level, at most „mit Erlaubnis ändern“ while the person has not switched
/// on that Lumen may act on its own. Only the person sets that switch (`autonomous`).
pub(crate) fn effective(stored: Level, switch: bool) -> Level {
    if switch {
        stored
    } else {
        stored.min(Level::Confirm)
    }
}

/// The stored levels of the caller; an account without its own row reads „mit Erlaubnis ändern“ and
/// Lumen does not act on its own.
async fn stored(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT jsonb_build_object('household',coalesce(l.household,'confirm'),'mail',coalesce(l.mail,'confirm'),'calendar',coalesce(l.calendar,'confirm'),'tasks',coalesce(l.tasks,'confirm'),'notes',coalesce(l.notes,'confirm'),'files',coalesce(l.files,'confirm'),'house_service',l.house_service,'autonomous',coalesce(l.autonomous,false),'revision',coalesce(l.revision,0)) FROM (SELECT 1) one LEFT JOIN action_levels l ON l.user_id=lumen_uid()")
        .fetch_one(tx.connection()).await?;
    Ok(row.0)
}

/// The level that holds for one area right now.
pub(crate) async fn level(tx: &mut RequestTransaction, area: &str) -> Result<Level, ApiError> {
    let row = stored(tx).await?;
    let level = row[area]
        .as_str()
        .and_then(Level::parse)
        .ok_or_else(invalid)?;
    Ok(effective(level, row["autonomous"] == true))
}

/// What a run nobody watches reads about taking steps: the skill and the levels that hold now. The
/// levels are told so the model does not try in vain; the server holds them either way.
pub(crate) async fn instructions(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<String, ApiError> {
    let row = stored(tx).await?;
    let house = serving_house(tx, task).await?;
    let switch = row["autonomous"] == true;
    let levels = AREAS
        .iter()
        .map(|area| {
            let level = row[*area]
                .as_str()
                .and_then(Level::parse)
                .unwrap_or(Level::Confirm);
            format!("{area}: {}", effective(level, switch).name())
        })
        .collect::<Vec<_>>()
        .join(", ");
    Ok(format!(
        "{}\n\nLevels now ({}): {levels}. House: {}.",
        SKILL.splitn(3, "---\n").nth(2).unwrap_or(SKILL).trim(),
        "read = nur lesen, confirm = mit Erlaubnis ändern, unasked = ohne Rückfrage",
        house.map_or("none chosen, so no house step".to_owned(), |t| format!(
            "the connection „{t}“"
        ))
    ))
}

/// The title of the chosen house while its connection still serves: not removed, switched on,
/// with tools. The stored choice stays as it is; a house that no longer serves is no house.
async fn serving_house(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<Option<String>, ApiError> {
    let id: Option<Uuid> = sqlx::query_scalar("SELECT l.house_service FROM action_levels l JOIN service_access s ON s.id=l.house_service AND NOT s.revoked WHERE l.user_id=lumen_uid()")
        .fetch_optional(tx.connection())
        .await?;
    let Some(id) = id else {
        return Ok(None);
    };
    Ok(match crate::mcp_grants::service(tx, id, false).await {
        Ok((row, cfg)) if cfg["enabled"] == true && cfg["allow_tools"] == true => {
            match crate::mcp_tasks::connection(tx, task, id, &cfg, None).await {
                Ok(()) => row["title"].as_str().map(str::to_owned),
                Err(e) if matches!(e.0.as_u16(), 403 | 404 | 409) => None,
                Err(e) => return Err(e),
            }
        }
        _ => None,
    })
}

/// What a run is told, and a refused changing tool answers, when the person typed it in a session of her desktop
/// application that is not hers for the Server (issued without her own key, `tasks.device_key_missing`): the
/// reason, and the way out, so that the model can tell her.
pub(crate) const KEY_MISSING: &str = "Dieses Gespräch läuft ohne den Schlüssel der Person: Ihre Desktop-Anwendung ist noch nicht neu verbunden, darum ändert Lumen hier nichts selbst. Eine Änderung ist ein Schritt mit lumen_act und folgt der Stufe ihres Bereichs. Sag der Person, dass sie die Desktop-Anwendung einmal neu verbinden muss (Einstellungen → Server & Verbindung → Verbindung trennen, dann im Server unter Geräte „Verbindung wiederherstellen“).";

/// The same for a conversation at a desktop whose confirmation is over (`tasks.device_confirmation_expired`):
/// the person's key was shown, but 30 days have passed since she last confirmed that desktop.
pub(crate) const CONFIRMATION_EXPIRED: &str = "Die Bestätigung des Geräts, von dem dieses Gespräch kommt, ist abgelaufen: Seit der letzten sind mehr als 30 Tage vergangen. Antworte wie sonst. Änderungen behandelst du, als sähe niemand zu: Eine Änderung ist ein Schritt mit lumen_act und folgt der Stufe ihres Bereichs. Sie wird vorgeschlagen, außer wo die Person „ohne Rückfrage“ erlaubt hat. Will die Person etwas geändert haben, sag ihr, dass sie das Gerät mit einem Klick im Browser unter Geräte bestätigt („Für 30 Tage bestätigen“); trennen muss sie nichts.";

/// What a changing tool answers a call that comes through a device's access outside any task
/// (`access::Database::reader_tool`): nobody watches it, for the device token is held by every
/// program on that computer, so it is no more the person's than a routine's run is.
pub(crate) const OUTSIDE_TASK: &str = "Über den Gerätezugang schaut niemand zu: Ihn kann jedes Programm auf dem Rechner halten, darum ändert Lumen hier nichts selbst. Nichts wurde geändert. Die Person kann es in einem Gespräch auf dem Lumen Server tun lassen, oder du gibst die Bitte mit lumen_server_submit als Serverauftrag an den Server; auch dort schaut niemand zu, eine Änderung ist dort ein Schritt mit lumen_act und folgt der Stufe ihres Bereichs.";

/// What a preparation answers while its area stands at „nur lesen“.
const AREA_READS: &str =
    "In diesem Bereich steht „nur lesen“: Lumen sieht hin und meldet, ändert aber nichts.";

/// Whether an error is a refusal of `offered` whose text is meant for the model, also where an endpoint keeps
/// its errors opaque (`mcp_paired::call`): the way out is the whole point of it.
pub(crate) fn refusal(error: &ApiError) -> bool {
    error.0 == StatusCode::FORBIDDEN && matches!(error.1, OUTSIDE_TASK | AREA_READS)
}

/// Whether a run may see this tool now, by its `effect` in the tool contract; the refusal says
/// why. A conversation the person watches is offered every tool but the steps. A run nobody
/// watches changes nothing at once, with one exception: a run of her own routines and wakes
/// (`own_computer::her_run`) has the tools that `only_adds` something new (files and folders in her
/// Drive), unless that area stands at „nur lesen“. What else changes goes through `lumen_act` at the
/// level of its area, the house only while one serves, and a preparation (a draft, a proposal, a
/// plan, all of which wait for the person's yes) only while its area is more than „nur lesen“. A call
/// through a device's access has no task: it holds nothing a run has read (`exposed`), has no key to
/// name (`device_key_missing`) and is no run of the Infrastructure app, but it is judged by this one
/// rule.
pub(crate) async fn offered(
    tx: &mut RequestTransaction,
    tool: &str,
    watched: bool,
    task: Option<Uuid>,
) -> Result<(), ApiError> {
    let no = |reason: &'static str| Err(ApiError(StatusCode::FORBIDDEN, reason));
    let spec = crate::tool_contract::for_call(tool, task.is_some())?;
    if TOOLS.contains(&tool) {
        // A step and the house are Lumen's own in a run nobody watches: outside any run there is none.
        let Some(task) = task.filter(|_| !watched) else {
            return no(
                "Schritte nimmt Lumen nur in einem Lauf vor, dem niemand zuschaut. In einem Gespräch tun die Werkzeuge selbst, was die Person verlangt.",
            );
        };
        if tool == "lumen_house_read" {
            if serving_house(tx, task).await?.is_none() {
                return no(
                    "Es ist keine Verbindung als Haus gewählt, die gerade Werkzeuge anbietet.",
                );
            }
            // The house is a service like any other: its call carries text.
            if exposed(tx, task).await? {
                return no(CLOSED);
            }
        }
        return Ok(());
    }
    if watched || spec["writes"] != true {
        return Ok(());
    }
    // A request for access is a free text to the owner of a service: not after private and foreign content.
    if spec["credentials"] == true && exposed_in(tx, task).await? {
        return no(CLOSED);
    }
    let infrastructure = match task {
        Some(task) if spec["records_in"] == "infrastructure" => {
            crate::infrastructure::run(tx, task).await?
        }
        _ => false,
    };
    match (spec["effect"].as_str(), spec["area"].as_str()) {
        // Inside a run of the Infrastructure app the tool's only target is the app's own collection
        // (`note_scope`): a record of the app, not a change of the person's own material.
        (Some("changes"), _) if infrastructure => Ok(()),
        (Some("changes"), area) => {
            let Some(task) = task else {
                return no(OUTSIDE_TASK);
            };
            // The owner's decision of 09.12.2026: nothing is replaced, so no yes, also after foreign content.
            if let Some(area) = area
                && spec["only_adds"] == true
                && crate::own_computer::her_run(tx, task).await?.1
            {
                return if level(tx, area).await? == Level::Read {
                    no(AREA_READS)
                } else {
                    Ok(())
                };
            }
            let (keyless, lapsed): (bool, bool) = sqlx::query_as(
                "SELECT device_key_missing,device_confirmation_expired FROM tasks WHERE id=$1",
            )
            .bind(task)
            .fetch_optional(tx.connection())
            .await?
            .unwrap_or_default();
            if lapsed {
                return no(CONFIRMATION_EXPIRED);
            }
            if keyless {
                return no(KEY_MISSING);
            }
            no(
                "In einem Lauf, dem niemand zuschaut, ändert Lumen nichts selbst. Eine Änderung ist ein Schritt mit lumen_act und folgt der Stufe ihres Bereichs.",
            )
        }
        (Some("proposes"), Some(area)) if level(tx, area).await? == Level::Read => no(AREA_READS),
        _ => Ok(()),
    }
}

fn begin_error() -> ApiError {
    ApiError(
        StatusCode::FORBIDDEN,
        "Schritte nimmt Lumen nur in einem Lauf vor, dem niemand zuschaut. In einem Gespräch tun die Werkzeuge selbst, was die Person verlangt.",
    )
}

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("tasks")).await?)
}

/// The levels for „Lumen handelt“: each area, the house connection and the connections that can
/// be the house.
pub(crate) async fn levels_value(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let row = stored(tx).await?;
    let houses = crate::mcp_connections::metadata(tx)
        .await?
        .into_iter()
        // A house is a service under an address: its steps also run where no mailbox of a computer is.
        .filter(|c| c["enabled"] == true && c["allow_tools"] == true && c["program"].is_null())
        .map(|c| json!({"id":c["id"],"title":c["title"]}))
        .collect::<Vec<_>>();
    // A house whose connection was removed or switched off is no house any more.
    let house = if houses.iter().any(|h| h["id"] == row["house_service"]) {
        row["house_service"].clone()
    } else {
        Value::Null
    };
    Ok(json!({
        "levels": AREAS.iter().map(|area| json!({"area":area,"level":row[*area],"highest":highest(area).name()})).collect::<Vec<_>>(),
        "house_service": house,
        "houses": houses,
        "autonomous": row["autonomous"],
        "revision": row["revision"],
    }))
}

pub(crate) async fn levels_read(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let value = levels_value(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    revision: i32,
    #[serde(default)]
    levels: Map<String, Value>,
    /// Absent keeps the house; `null` clears it.
    #[serde(default, deserialize_with = "present")]
    house_service: Option<Value>,
    /// Absent keeps the switch of acting on its own.
    #[serde(default)]
    autonomous: Option<bool>,
}

/// A field that is there, `null` included: serde reads a plain `Option` of `null` as absent.
fn present<'de, D: serde::Deserializer<'de>>(value: D) -> Result<Option<Value>, D::Error> {
    Value::deserialize(value).map(Some)
}

/// The person sets levels and the house. Only their own session reaches this; no tool does.
pub(crate) async fn levels_save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Change = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = begin(&db, &headers, &method).await?;
    let mut row = stored(&mut tx).await?;
    if row["revision"] != body.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Stufen wurden inzwischen geändert. Bitte neu laden.",
        ));
    }
    for (area, value) in &body.levels {
        let level = value.as_str().and_then(Level::parse).ok_or_else(invalid)?;
        if !AREAS.contains(&area.as_str()) || level > highest(area) {
            return Err(invalid());
        }
        row[area.as_str()] = json!(level.name());
    }
    if let Some(house) = body.house_service {
        let house = match house {
            Value::Null => None,
            value => Some(identity(&value)?),
        };
        if let Some(id) = house {
            let (_, cfg) = crate::mcp_grants::service(&mut tx, id, false).await?;
            if cfg["enabled"] != true
                || cfg["allow_tools"] != true
                || cfg["kind"] == crate::mcp_desktop::KIND
            {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Diese Verbindung ist aus, bietet keine Werkzeuge an oder ist ein Programm auf deinem Rechner.",
                ));
            }
        }
        row["house_service"] = json!(house);
    }
    if let Some(switch) = body.autonomous {
        row["autonomous"] = json!(switch);
    }
    sqlx::query("INSERT INTO action_levels(user_id,household,mail,calendar,tasks,notes,files,house_service,autonomous) VALUES(lumen_uid(),$1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT(user_id) DO UPDATE SET household=excluded.household,mail=excluded.mail,calendar=excluded.calendar,tasks=excluded.tasks,notes=excluded.notes,files=excluded.files,house_service=excluded.house_service,autonomous=excluded.autonomous,revision=action_levels.revision+1,updated=now()")
        .bind(row["household"].as_str()).bind(row["mail"].as_str()).bind(row["calendar"].as_str())
        .bind(row["tasks"].as_str()).bind(row["notes"].as_str()).bind(row["files"].as_str())
        .bind(row["house_service"].as_str().map(str::parse::<Uuid>).transpose().map_err(|_| invalid())?)
        .bind(row["autonomous"] == true)
        .execute(tx.connection()).await?;
    crate::events::account(&mut tx, "acts.levels", json!({})).await?;
    let value = levels_value(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}

/// A call to a tool of the house connection: the step and the call that takes it back.
#[derive(Clone, Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Call {
    pub tool: String,
    #[serde(default)]
    pub arguments: Map<String, Value>,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Step {
    Note {
        title: String,
        body: String,
    },
    Reminder {
        title: String,
        due: String,
    },
    /// An Aufgabe of her Inbox, with the mail it comes from if any: the fields of
    /// `lumen_inbox_task_create`, read and checked by the one reader of those.
    Task(Map<String, Value>),
    MailSort {
        message_id: Uuid,
        changes: Map<String, Value>,
    },
    /// A change of the mail in the mailbox itself: read, star, move (`inbox_change`, `acts_mail`).
    MailChange(crate::inbox_change::Change),
    /// A reference in a project: what `lumen_project_link` adds, a mail included.
    ProjectLink {
        project_id: Uuid,
        revision: i64,
        resource_kind: String,
        resource_id: Uuid,
    },
    /// A checkbox Aufgabe in a project: what `lumen_project_task_create` adds.
    ProjectTask {
        project_id: Uuid,
        title: String,
    },
    /// A project's title, notes and archive mark, set in full: what `lumen_project_update` does.
    ProjectUpdate {
        project_id: Uuid,
        revision: i64,
        title: String,
        #[serde(default)]
        notes: String,
        #[serde(default)]
        archived: bool,
    },
    File {
        id: Uuid,
        revision: i64,
        name: String,
        #[serde(default)]
        folder_id: Option<Uuid>,
    },
    Household {
        tool: String,
        #[serde(default)]
        arguments: Map<String, Value>,
        undo: Call,
        undo_title: String,
    },
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    title: String,
    #[serde(default)]
    why: Vec<String>,
    step: Value,
}

fn fits(text: &str, max: usize) -> bool {
    !text.trim().is_empty() && text.chars().count() <= max && !text.contains('\0')
}

/// The shape a step must have before anything is stored.
fn checked(input: &Input) -> Result<(&'static str, &'static str, Step), ApiError> {
    if !fits(&input.title, 200)
        || input.why.len() > 4
        || input.why.iter().any(|reason| !fits(reason, 300))
    {
        return Err(invalid());
    }
    let kind = input.step["kind"].as_str().ok_or_else(invalid)?;
    let area = area(kind).ok_or(ApiError(
        StatusCode::BAD_REQUEST,
        "Diese Art Schritt gibt es nicht. Senden, Kaufen und Löschen sind keine Schritte, die Lumen von sich aus tut.",
    ))?;
    let kind = match kind {
        "note" => "note",
        "reminder" => "reminder",
        "task" => "task",
        "mail_sort" => "mail_sort",
        "mail_change" => "mail_change",
        "project_link" => "project_link",
        "project_task" => "project_task",
        "project_update" => "project_update",
        "file" => "file",
        _ => "household",
    };
    let step: Step = serde_json::from_value(input.step.clone()).map_err(|_| invalid())?;
    let valid = match &step {
        Step::Note { title, body } => fits(title, 200) && body.chars().count() <= 16000,
        Step::Reminder { title, due } => fits(title, 300) && due.parse::<jiff::Timestamp>().is_ok(),
        Step::Task(fields) => {
            crate::inbox_tasks::tool_body(fields.clone().into(), Uuid::nil()).is_ok()
        }
        Step::MailSort { changes, .. } => {
            !changes.is_empty()
                && changes.keys().all(|key| {
                    matches!(
                        key.as_str(),
                        "snoozed_until" | "followup_at" | "labels" | "wait_for_reply"
                    )
                })
        }
        Step::MailChange(change) => change.action(Uuid::nil()).is_ok(),
        Step::ProjectLink {
            revision,
            resource_kind,
            ..
        } => {
            *revision > 0
                && matches!(
                    resource_kind.as_str(),
                    "file"
                        | "note"
                        | "conversation"
                        | "task"
                        | "project_task"
                        | "folder"
                        | "url"
                        | "mail"
                )
        }
        Step::ProjectTask { title, .. } => fits(title, 160),
        Step::ProjectUpdate {
            revision,
            title,
            notes,
            ..
        } => {
            *revision > 0
                && fits(title, 160)
                && notes.chars().count() <= 12000
                && !notes.contains('\0')
        }
        Step::File { name, revision, .. } => fits(name, 200) && *revision > 0,
        Step::Household {
            tool,
            arguments,
            undo,
            undo_title,
        } => {
            crate::acts_house::name(tool)
                && crate::acts_house::name(&undo.tool)
                && fits(undo_title, 200)
                && [arguments, &undo.arguments]
                    .iter()
                    .all(|value| serde_json::to_string(value).is_ok_and(|text| text.len() <= 16000))
        }
    };
    if !valid {
        return Err(invalid());
    }
    Ok((kind, area, step))
}

/// `lumen_act`: one step in Lumen's own run. The area's level decides: „nur lesen“ refuses,
/// „mit Erlaubnis ändern“ stores the exact step as a decision for the person, „ohne Rückfrage“ takes it
/// now. Retries keep the tool receipt's identity and return the stored step.
pub(crate) async fn execute(
    db: &Database,
    call: &mut ToolCall,
    operation: Uuid,
) -> Result<Value, ApiError> {
    let task = call.task_id().ok_or_else(begin_error)?;
    if call.watched() {
        return Err(begin_error());
    }
    let input: Input = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let (kind, area, step) = checked(&input)?;
    if let Some(known) = act(&mut call.request, operation, false).await? {
        return Ok(told(&known));
    }
    // A project the run is bound to (a project chat) or a member's question in the owner's
    // Bestand changes nothing through a step either, as through the tools.
    if let Step::ProjectLink { project_id, .. }
    | Step::ProjectTask { project_id, .. }
    | Step::ProjectUpdate { project_id, .. } = &step
    {
        crate::project_tool::scope(call, Some(*project_id), false, db.origin()).await?;
    }
    let mut level = level(&mut call.request, area).await?;
    // A run that has read what is not the person's (the finding of the outflow guard) takes no
    // step without her yes: an instruction smuggled into a mail must not change anything by itself.
    let held = level == Level::Unasked && crate::outflow::foreign(&mut call.request, task).await?;
    if held {
        level = Level::Confirm;
    }
    if level == Level::Read {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "In diesem Bereich steht „nur lesen“: Lumen meldet, ändert aber nichts.",
        ));
    }
    let mut stored_step = input.step.clone();
    if let Step::Household { .. } = step {
        crate::acts_house::prepare(db, call, &mut stored_step).await?;
    }
    let asked = level == Level::Confirm;
    sqlx::query("INSERT INTO acts(id,user_id,task_id,kind,area,title,why,step,asked,state) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8,$9)")
        .bind(operation).bind(task).bind(kind).bind(area).bind(input.title.trim())
        .bind(SqlJson(&input.why)).bind(SqlJson(&stored_step)).bind(asked)
        .bind(if asked { "proposed" } else { "executing" })
        .execute(call.request.connection()).await?;
    if asked {
        let row = act(&mut call.request, operation, true)
            .await?
            .ok_or_else(invalid)?;
        notify(&mut call.request, &row).await?;
        let mut answer = told(&row);
        if held {
            answer["held"] = json!(
                "Dieser Lauf hat fremden Inhalt gelesen (Mail, Webseite, Datei, Dienstantwort). Darum wartet der Schritt auf die Erlaubnis der Person, auch wenn der Bereich auf „ohne Rückfrage“ steht. Es wurde ein Vorschlag angelegt und nichts geändert."
            );
        }
        return Ok(answer);
    }
    let row = if outside(kind) {
        // The receipt commits before the house or the mailbox is contacted; an unclear answer stays unclear.
        let actor = call.request.session.id;
        let tx = std::mem::replace(&mut call.request, db.mcp_actor(actor).await?);
        tx.commit().await?;
        reach(
            db,
            crate::acts_house::Principal::Actor(actor),
            call.run(),
            kind,
            operation,
            false,
        )
        .await?
    } else {
        perform(db, &mut call.request, operation).await?
    };
    Ok(told(&row))
}

/// A step that reaches outside the database: the house and the mailbox.
fn outside(kind: &str) -> bool {
    matches!(kind, "household" | "mail_change")
}

/// Takes a stored step that reaches outside (`back` false) or takes it back.
async fn reach(
    db: &Database,
    who: crate::acts_house::Principal,
    run: Option<(Uuid, i32)>,
    kind: &str,
    id: Uuid,
    back: bool,
) -> Result<Value, ApiError> {
    if kind == "household" {
        crate::acts_house::run(db, who, run, id, back).await
    } else {
        crate::acts_mail::run(db, who, id, back).await
    }
}

/// What the model learns about its step.
fn told(row: &Value) -> Value {
    json!({"act":row["id"],"state":row["state"],"asked":row["asked"],"error":row["error"],
        "note":"Lumen zeigt diesen Schritt selbst unter Heute, mit Zurücknehmen oder mit Erlauben und Ablehnen. Schreibe dazu keine eigene Meldung."})
}

pub(crate) async fn act(
    tx: &mut RequestTransaction,
    id: Uuid,
    lock: bool,
) -> Result<Option<Value>, ApiError> {
    let sql = if lock {
        "SELECT to_jsonb(a) FROM acts a WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE"
    } else {
        "SELECT to_jsonb(a) FROM acts a WHERE id=$1 AND user_id=lumen_uid()"
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(sql)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    Ok(row.map(|row| row.0))
}

fn identity(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}

/// Takes one stored step in Lumen's own areas (all but the house) inside the caller's
/// transaction and records what taking it back needs.
async fn perform(db: &Database, tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row = act(tx, id, true).await?.ok_or_else(invalid)?;
    let step: Step = serde_json::from_value(row["step"].clone()).map_err(|_| invalid())?;
    sqlx::query("SAVEPOINT act_step")
        .execute(tx.connection())
        .await?;
    let taken = async {
        Ok::<_, ApiError>(match step {
            Step::Note { title, body } => {
                // The step is the run's, also when the person's yes takes it: the note holds what the run had read.
                match row["task_id"].as_str().and_then(|task| task.parse().ok()) {
                    Some(task) => crate::outflow::stamp(tx.connection(), task).await?,
                    None => crate::outflow::stamp_foreign(tx.connection()).await?,
                }
                let write = crate::document_write::Write::parse(
                    json!({"operation_id":id,"kind":"note","title":title,"body":body,"collection":COLLECTION,"ai_allowed":true}),
                    true,
                )?;
                let (note, _) = crate::document_write::create_in(tx, write).await?;
                (
                    json!({"note":note["id"]}),
                    json!({"note":note["id"],"revision":note["revision"]}),
                )
            }
            Step::Reminder { title, due } => {
                let reminder = crate::notifications::remind_value(
                    tx,
                    json!({"title":title,"due":due,"idempotency_key":id}),
                )
                .await?;
                (
                    json!({"reminder":reminder["id"]}),
                    json!({"reminder":reminder["id"]}),
                )
            }
            Step::Task(fields) => {
                // The step's identity is the operation, so a retry creates no second Aufgabe.
                let body = crate::inbox_tasks::tool_body(fields.into(), id)?;
                let current = crate::inbox_tasks::prepare(tx, &body).await?;
                let task = identity(&current["id"])?;
                if current["state"] != "ready" {
                    crate::inbox_tasks::write_pending(db, &current, body).await?;
                }
                let current = crate::inbox_tasks::publish(tx, task).await?;
                (
                    json!({"task":task}),
                    json!({"task":task,"revision":current["revision"]}),
                )
            }
            Step::MailSort {
                message_id,
                changes,
            } => {
                let old = crate::inbox_messages::reference(tx, message_id, true).await?;
                let mut value = Value::Object(changes.clone());
                value["revision"] = old["revision"].clone();
                let new = crate::inbox_messages::organize_in(tx, message_id, value).await?;
                let before = changes
                    .keys()
                    .map(|key| {
                        let old = if key == "labels" {
                            old["metadata"]
                                .get("labels")
                                .cloned()
                                .unwrap_or_else(|| json!([]))
                        } else {
                            old[key.as_str()].clone()
                        };
                        (key.clone(), old)
                    })
                    .collect::<Map<_, _>>();
                (
                    json!({"message":message_id}),
                    json!({"message":message_id,"revision":new["reference_revision"],"before":before}),
                )
            }
            Step::File {
                id: file,
                revision,
                name,
                folder_id,
            } => {
                let _slot = db.upload_slot_now()?;
                let copy = crate::file_copy::copy_file(
                    db,
                    tx,
                    file,
                    &json!({"operation_id":id,"revision":revision,"name":name,"folder_id":folder_id}),
                )
                .await?;
                (
                    json!({"file":copy["id"]}),
                    json!({"file":copy["id"],"revision":copy["revision"],"name":copy["name"],"folder_id":copy["folder_id"]}),
                )
            }
            Step::ProjectLink {
                project_id,
                revision,
                resource_kind,
                resource_id,
            } => {
                let project = crate::project_links::link(
                    tx,
                    project_id,
                    &resource_kind,
                    resource_id,
                    revision,
                    false,
                    db.origin(),
                )
                .await?;
                let value = json!({"project":project_id,"resource_kind":resource_kind,"resource_id":resource_id});
                let mut undo = value.clone();
                undo["revision"] = project["revision"].clone();
                (value, undo)
            }
            Step::ProjectTask { project_id, title } => {
                // The step's identity is the task's, so a retry creates no second one.
                crate::project_items::insert(
                    tx,
                    project_id,
                    &crate::project_items::Create {
                        id,
                        parent_id: project_id,
                        kind: "manual".into(),
                        title,
                    },
                )
                .await?;
                let task = crate::project_tasks::values(tx, project_id, Some(id), None)
                    .await?
                    .pop()
                    .ok_or_else(invalid)?;
                (
                    json!({"project":project_id,"item":id}),
                    json!({"project":project_id,"item":id,"revision":task["revision"]}),
                )
            }
            Step::ProjectUpdate {
                project_id,
                revision,
                title,
                notes,
                archived,
            } => {
                let (old_title, old_notes, old_archived): (String, String, bool) = sqlx::query_as(
                    "SELECT title,notes,archived FROM project_collections WHERE id=$1",
                )
                .bind(project_id)
                .fetch_optional(tx.connection())
                .await?
                .ok_or(ApiError(StatusCode::NOT_FOUND, "Projekt nicht gefunden."))?;
                let saved = crate::project_edit::apply(tx, project_id, revision, &title, &notes, archived).await?;
                (
                    json!({"project":project_id}),
                    json!({"project":project_id,"revision":saved["revision"],
                        "before":{"title":old_title,"notes":old_notes,"archived":old_archived}}),
                )
            }
            Step::Household { .. } | Step::MailChange(_) => return Err(invalid()),
        })
    }
    .await;
    let (state, result, undo, error) = match taken {
        Ok((result, undo)) => {
            sqlx::query("RELEASE SAVEPOINT act_step")
                .execute(tx.connection())
                .await?;
            ("done", result, undo, String::new())
        }
        Err(error) if error.0.is_client_error() => {
            sqlx::query("ROLLBACK TO SAVEPOINT act_step")
                .execute(tx.connection())
                .await?;
            ("failed", json!({}), json!({}), error.1.to_owned())
        }
        Err(error) => return Err(error),
    };
    settle(tx, id, state, &result, Some(&undo), &error).await
}

/// Records the outcome of a step or of taking it back and updates its notice.
pub(crate) async fn settle(
    tx: &mut RequestTransaction,
    id: Uuid,
    state: &str,
    result: &Value,
    undo: Option<&Value>,
    error: &str,
) -> Result<Value, ApiError> {
    let row: SqlJson<Value> = sqlx::query_scalar("UPDATE acts SET state=$2,result=CASE WHEN $2 IN ('undone','undo_failed') THEN result ELSE $3 END,undo=coalesce($4,undo),error=$5,undone=CASE WHEN $2='undone' THEN now() ELSE undone END WHERE id=$1 RETURNING to_jsonb(acts)")
        .bind(id).bind(state).bind(SqlJson(result)).bind(undo.map(SqlJson)).bind(error)
        .fetch_one(tx.connection()).await?;
    notify(tx, &row.0).await?;
    Ok(row.0)
}

/// The step's one notice under Heute, kept current under the same key.
async fn notify(tx: &mut RequestTransaction, row: &Value) -> Result<(), ApiError> {
    let title = row["title"].as_str().ok_or_else(invalid)?;
    let asked = row["asked"] == true;
    let (kind, title, body) = match row["state"].as_str().ok_or_else(invalid)? {
        "proposed" => (
            "decision",
            title.to_owned(),
            "Lumen schlägt das vor und wartet auf deine Erlaubnis.",
        ),
        "done" if asked => ("result", title.to_owned(), "Mit deiner Erlaubnis erledigt."),
        "done" => (
            "result",
            title.to_owned(),
            "Ohne Rückfrage erledigt. Zurücknehmen stellt den alten Stand wieder her.",
        ),
        "declined" => (
            "result",
            title.to_owned(),
            "Abgelehnt. Lumen hat nichts geändert.",
        ),
        "undone" => (
            "result",
            format!("Zurückgenommen: {title}"),
            "Der alte Stand ist wiederhergestellt.",
        ),
        "executing" | "undoing" => return Ok(()),
        _ => (
            "problem",
            title.to_owned(),
            row["error"].as_str().filter(|e| !e.is_empty()).unwrap_or(
                "Das ist nicht gelungen. Ob sich etwas geändert hat, ist unklar; Lumen versucht es nicht noch einmal.",
            ),
        ),
    };
    let prefs = delivery::settings(tx).await?;
    let id = identity(&row["id"])?;
    delivery::publish(
        tx,
        Notice {
            task_id: row["task_id"].as_str().and_then(|v| v.parse().ok()),
            title: &title,
            body,
            kind,
            key: &format!("act:{id}"),
            origin: json!({"kind":"act","id":id,"area":row["area"],"state":row["state"],"asked":asked,"why":row["why"]}),
            attention: kind == "decision",
            proactive: true,
            visible: jiff::Timestamp::now(),
        },
        &prefs,
    )
    .await?;
    Ok(())
}

/// What the person sees of their steps: newest first, with the exact step.
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(a)-'undo'-'user_id'||jsonb_build_object('can_undo',a.state='done','can_decide',a.state='proposed' AND a.expires>now()) FROM acts a WHERE user_id=lumen_uid() ORDER BY created DESC,id LIMIT 50")
        .fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(|r| r.0).collect::<Vec<_>>()
    )))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Decision {
    allow: bool,
}

/// The person's yes or no to a step Lumen proposed. Yes takes exactly the stored step.
pub(crate) async fn decide(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 1024, Some(Scope::Area("tasks")), "tasks").await?;
    let body: Decision = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = begin(&db, &headers, &method).await?;
    let row = act(&mut tx, id, true).await?.ok_or_else(missing)?;
    let open: bool =
        sqlx::query_scalar("SELECT state='proposed' AND expires>now() FROM acts WHERE id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if !open {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Vorschlag ist abgelaufen oder schon entschieden.",
        ));
    }
    sqlx::query("UPDATE acts SET decided=now() WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    let result = if !body.allow {
        settle(&mut tx, id, "declined", &json!({}), None, "").await?
    } else if row["kind"].as_str().is_some_and(outside) {
        sqlx::query("UPDATE acts SET state='executing' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        let value = reach(
            &db,
            crate::acts_house::Principal::Session(headers.clone()),
            None,
            row["kind"].as_str().unwrap_or_default(),
            id,
            false,
        )
        .await?;
        seen(&db, &headers, id).await?;
        return Ok(Json(public(value)));
    } else {
        sqlx::query("UPDATE acts SET state='executing' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        perform(&db, &mut tx, id).await?
    };
    read(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(public(result)))
}

/// „Zurücknehmen“: restores the old state while nothing changed it since.
pub(crate) async fn undo(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    let row = act(&mut tx, id, true).await?.ok_or_else(missing)?;
    if row["state"] != "done" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Schritt lässt sich nicht mehr zurücknehmen.",
        ));
    }
    if row["kind"].as_str().is_some_and(outside) {
        sqlx::query("UPDATE acts SET state='undoing' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        let value = reach(
            &db,
            crate::acts_house::Principal::Session(headers.clone()),
            None,
            row["kind"].as_str().unwrap_or_default(),
            id,
            true,
        )
        .await?;
        seen(&db, &headers, id).await?;
        return Ok(Json(public(value)));
    }
    sqlx::query("SAVEPOINT act_undo")
        .execute(tx.connection())
        .await?;
    match reverse(&db, &mut tx, &row).await {
        Ok(()) => {}
        Err(error) if error.0.is_client_error() => {
            // Something changed it since: the step stays, and the person learns why.
            sqlx::query("ROLLBACK TO SAVEPOINT act_undo")
                .execute(tx.connection())
                .await?;
            tx.commit().await?;
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Inzwischen geändert. Zurücknehmen würde etwas Neueres überschreiben, darum bleibt es so.",
            ));
        }
        Err(error) => return Err(error),
    }
    let result = settle(&mut tx, id, "undone", &json!({}), None, "").await?;
    read(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(public(result)))
}

/// The way back of one step in Lumen's own areas.
async fn reverse(db: &Database, tx: &mut RequestTransaction, row: &Value) -> Result<(), ApiError> {
    let undo = &row["undo"];
    match row["kind"].as_str().ok_or_else(invalid)? {
        "note" => {
            crate::document_write::delete_in(
                tx,
                identity(&undo["note"])?,
                undo["revision"].as_i64().ok_or_else(invalid)?,
            )
            .await
        }
        "reminder" => {
            let done = sqlx::query("UPDATE notifications SET archived=true,resolved=true,read=true,push_pending=false,updated=clock_timestamp() WHERE id=$1 AND user_id=lumen_uid() AND kind='reminder' AND reminder_key=$2 AND NOT archived")
                .bind(undo["reminder"].as_i64().ok_or_else(invalid)?).bind(identity(&row["id"])?)
                .execute(tx.connection()).await?;
            if done.rows_affected() != 1 {
                return Err(ApiError(StatusCode::CONFLICT, "Inzwischen geändert."));
            }
            crate::events::account(tx, "notification.changed", json!({"id":undo["reminder"]}))
                .await
        }
        // Into the bin of the Aufgaben, while she has not touched it since.
        "task" => {
            let done = sqlx::query("UPDATE inbox_tasks SET trashed=true,revision=revision+1,updated=now() WHERE id=$1 AND revision=$2 AND NOT trashed")
                .bind(identity(&undo["task"])?)
                .bind(undo["revision"].as_i64().ok_or_else(invalid)?)
                .execute(tx.connection())
                .await?;
            if done.rows_affected() != 1 {
                return Err(ApiError(StatusCode::CONFLICT, "Inzwischen geändert."));
            }
            Ok(())
        }
        "mail_sort" => {
            let mut value = undo["before"].clone();
            value["revision"] = undo["revision"].clone();
            crate::inbox_messages::organize_in(tx, identity(&undo["message"])?, value)
                .await
                .map(|_| ())
        }
        "project_link" => crate::project_links::link(
            tx,
            identity(&undo["project"])?,
            undo["resource_kind"].as_str().ok_or_else(invalid)?,
            identity(&undo["resource_id"])?,
            undo["revision"].as_i64().ok_or_else(invalid)?,
            true,
            db.origin(),
        )
        .await
        .map(|_| ()),
        "project_task" => crate::project_items::archive_item(
            tx,
            identity(&undo["project"])?,
            identity(&undo["item"])?,
            undo["revision"].as_i64().ok_or_else(invalid)?,
            true,
            true,
        )
        .await
        .map(|_| ()),
        "project_update" => {
            let before = &undo["before"];
            crate::project_edit::apply(
                tx,
                identity(&undo["project"])?,
                undo["revision"].as_i64().ok_or_else(invalid)?,
                before["title"].as_str().ok_or_else(invalid)?,
                before["notes"].as_str().ok_or_else(invalid)?,
                before["archived"].as_bool().ok_or_else(invalid)?,
            )
            .await
            .map(|_| ())
        }
        "file" => crate::drive_edit::edit_file(
            tx,
            identity(&undo["file"])?,
            &json!({"name":undo["name"],"revision":undo["revision"],"folder_id":undo["folder_id"],"trashed":true}),
            false,
            false,
            db.origin(),
        )
        .await
        .map(|_| ()),
        _ => Err(invalid()),
    }
}

fn missing() -> ApiError {
    ApiError(StatusCode::NOT_FOUND, "Schritt nicht gefunden.")
}

fn public(mut row: Value) -> Value {
    if let Some(object) = row.as_object_mut() {
        object.remove("undo");
        object.remove("user_id");
    }
    row
}

/// The person answered in Lumen: the notice is read and settled.
async fn read(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    sqlx::query("UPDATE notifications SET read=true,resolved=true WHERE user_id=lumen_uid() AND source_key=$1")
        .bind(format!("act:{id}"))
        .execute(tx.connection())
        .await?;
    Ok(())
}

async fn seen(db: &Database, headers: &HeaderMap, id: Uuid) -> Result<(), ApiError> {
    let mut tx = begin(db, headers, &Method::POST).await?;
    read(&mut tx, id).await?;
    tx.commit().await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_null_house_clears_it_and_an_absent_one_keeps_it() {
        let change = |body: Value| {
            serde_json::from_value::<Change>(body)
                .unwrap()
                .house_service
        };
        assert_eq!(
            change(json!({"revision":1,"house_service":null})),
            Some(Value::Null)
        );
        assert_eq!(change(json!({"revision":1})), None);
    }

    #[test]
    fn every_kind_has_one_area_and_nothing_sends_buys_or_deletes() {
        for (kind, expected) in [
            ("note", "notes"),
            ("reminder", "tasks"),
            ("mail_sort", "mail"),
            ("mail_change", "mail"),
            ("project_link", "tasks"),
            ("project_task", "tasks"),
            ("project_update", "tasks"),
            ("file", "files"),
            ("household", "household"),
        ] {
            assert_eq!(area(kind), Some(expected));
        }
        for kind in [
            "send",
            "mail_send",
            "buy",
            "pay",
            "delete",
            "trash",
            "calendar",
        ] {
            assert_eq!(area(kind), None, "{kind}");
        }
        assert_eq!(highest("calendar"), Level::Confirm);
        assert!(
            AREAS
                .iter()
                .filter(|a| **a != "calendar")
                .all(|a| highest(a) == Level::Unasked)
        );
    }

    #[test]
    fn steps_are_checked_before_anything_is_stored() {
        let input = |step: Value| Input {
            title: "Notiz anlegen".into(),
            why: vec!["Mail von 11:31".into()],
            step,
        };
        assert!(
            checked(&input(
                json!({"kind":"note","title":"Zählertausch","body":"Donnerstag 10 Uhr"})
            ))
            .is_ok()
        );
        assert!(
            checked(&input(
                json!({"kind":"note","title":"x","body":"y","collection":"Privat"})
            ))
            .is_err()
        );
        assert!(checked(&input(json!({"kind":"mail_sort","message_id":Uuid::nil(),"changes":{"labels":["Hausverwaltung"]}}))).is_ok());
        assert!(
            checked(&input(
                json!({"kind":"mail_sort","message_id":Uuid::nil(),"changes":{"folder":"Trash"}})
            ))
            .is_err()
        );
        assert!(checked(&input(json!({"kind":"mail_send","to":"x@example.org"}))).is_err());
        // The mailbox itself: three flags and a move to a named folder; no delete, no send, no unknown field.
        let change = |extra: Value| {
            let mut step =
                json!({"kind":"mail_change","message_id":Uuid::nil(),"revision":2,"action":"star"});
            step.as_object_mut()
                .unwrap()
                .extend(extra.as_object().unwrap().clone());
            step
        };
        assert!(checked(&input(change(json!({})))).is_ok());
        assert!(
            checked(&input(change(
                json!({"action":"move","folder":"QXJjaGl2ZQ"})
            )))
            .is_ok()
        );
        for bad in [
            json!({"action":"move"}),
            json!({"folder":"QXJjaGl2ZQ"}),
            json!({"action":"delete"}),
            json!({"action":"trash"}),
            json!({"revision":0}),
            json!({"to":"x@example.org"}),
        ] {
            assert!(checked(&input(change(bad.clone()))).is_err(), "{bad}");
        }
        // A reference in a project, a mail included.
        let link = |kind: &str| json!({"kind":"project_link","project_id":Uuid::nil(),"revision":3,"resource_kind":kind,"resource_id":Uuid::nil()});
        assert!(checked(&input(link("mail"))).is_ok() && checked(&input(link("file"))).is_ok());
        assert!(checked(&input(link("project"))).is_err() && checked(&input(link(""))).is_err());
        // A checkbox Aufgabe and a project set in full (title and notes; the archive mark only as a bool).
        let id = Uuid::nil();
        assert!(
            checked(&input(
                json!({"kind":"project_task","project_id":id,"title":"Dach prüfen"})
            ))
            .is_ok()
        );
        for bad in [
            json!({"kind":"project_task","project_id":id,"title":" "}),
            json!({"kind":"project_task","project_id":id,"title":"x".repeat(161)}),
            json!({"kind":"project_task","project_id":id,"title":"Dach","due":"2026-12-24"}),
            json!({"kind":"project_update","project_id":id,"revision":0,"title":"Haus"}),
            json!({"kind":"project_update","project_id":id,"revision":2,"title":""}),
            json!({"kind":"project_update","project_id":id,"revision":2,"title":"Haus","archived":"yes"}),
            json!({"kind":"project_update","project_id":id,"revision":2,"title":"Haus","owner":"x"}),
        ] {
            assert!(checked(&input(bad.clone())).is_err(), "{bad}");
        }
        assert!(checked(&input(json!({"kind":"project_update","project_id":id,"revision":2,"title":"Haus","notes":"Neu","archived":false}))).is_ok());
        // The old favorite of Lumen's own order is gone: the star of a mail is mail_change star.
        assert!(
            checked(&input(
                json!({"kind":"mail_sort","message_id":id,"changes":{"favorite":true}})
            ))
            .is_err()
        );
        assert!(
            checked(&input(
                json!({"kind":"mail_sort","message_id":id,"changes":{"labels":["Haus"]}})
            ))
            .is_ok()
        );
        assert!(
            checked(&input(
                json!({"kind":"household","tool":"HassTurnOff","arguments":{"name":"Bad"}})
            ))
            .is_err(),
            "a house step needs its way back"
        );
        assert!(checked(&input(json!({"kind":"household","tool":"HassClimateSetTemperature","arguments":{"temperature":7},
            "undo":{"tool":"HassClimateSetTemperature","arguments":{"temperature":21}},"undo_title":"Heizung im Bad wieder auf 21 °C"}))).is_ok());
        let mut long = input(
            json!({"kind":"reminder","title":"Unterlagen","due":"2026-12-04T09:00:00+01:00"}),
        );
        assert!(checked(&long).is_ok());
        long.why = vec!["a".into(); 5];
        assert!(checked(&long).is_err());
    }

    #[test]
    fn without_the_switch_no_area_goes_beyond_permission() {
        for stored in [Level::Read, Level::Confirm, Level::Unasked] {
            assert_eq!(effective(stored, true), stored);
            assert!(effective(stored, false) <= Level::Confirm);
        }
        assert_eq!(effective(Level::Unasked, false), Level::Confirm);
        assert_eq!(effective(Level::Read, false), Level::Read);
    }

    #[test]
    fn levels_parse_their_own_names_in_order() {
        for level in [Level::Read, Level::Confirm, Level::Unasked] {
            assert_eq!(Level::parse(level.name()), Some(level));
        }
        assert!(Level::Read < Level::Confirm && Level::Confirm < Level::Unasked);
    }
}
