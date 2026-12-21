//! Lumen handelt: per area what Lumen may change on its own in a run without a spectator – nur
//! lesen, mit Erlaubnis ändern, ohne Rückfrage. The change is the tool of the contract itself, held or run by the one
//! rule of every run (`offered`, `hold`): every held change is an `acts` row written before anything changes, the
//! receipt, and a change made without asking needs a way back, so „Zurücknehmen“ restores the old state while nothing
//! changed it since. Sending, buying and deleting are no change of an area, so no level can allow them. Content from
//! outside (mail, web pages, events) reaches these runs only as data; no tool changes a level, only the person does.
//! „Ohne Rückfrage“ holds only while the person has switched on that Lumen may act on its own
//! (`effective`); without that switch every area is at most „mit Erlaubnis ändern“. A run that has read
//! content that is not the person's changes nothing without her yes either (`hold`, the outflow guard's
//! finding). One thing needs neither step nor yes: her own routines and wakes add new files and folders to her Drive
//! (`offered`).
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    notification_delivery::{self as delivery, Notice},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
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
/// at a system of the Infrastructure app and its Messwerte stay open (user decision of 09.12.2026), and
/// so does reading the house (`acts_house::read`, user decision of 19.12.2026).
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
/// The areas with a level, in the order the page shows them.
pub(crate) const AREAS: [&str; 6] = ["mail", "calendar", "tasks", "notes", "files", "household"];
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

/// The highest level an area offers: the calendar changes only with the person's yes, and so does the house, where
/// nothing can be taken back (`hold`: a change without a way back always waits for it).
fn highest(area: &str) -> Level {
    if matches!(area, "calendar" | "household") {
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
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT jsonb_build_object('mail',coalesce(l.mail,'confirm'),'calendar',coalesce(l.calendar,'confirm'),'tasks',coalesce(l.tasks,'confirm'),'notes',coalesce(l.notes,'confirm'),'files',coalesce(l.files,'confirm'),'household',coalesce(l.household,'confirm'),'house_service',l.house_service,'autonomous',coalesce(l.autonomous,false),'revision',coalesce(l.revision,0)) FROM (SELECT 1) one LEFT JOIN action_levels l ON l.user_id=lumen_uid()")
        .fetch_one(tx.connection()).await?;
    Ok(row.0)
}

/// The level an area is shown and told as: what is stored, at most what the area offers. A level stored before the area stopped
/// offering it (the house at „ohne Rückfrage“) is not rewritten; it only no longer reads as more than it does.
fn shown(row: &Value, area: &str) -> Level {
    row[area]
        .as_str()
        .and_then(Level::parse)
        .unwrap_or(Level::Confirm)
        .min(highest(area))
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
        .map(|area| format!("{area}: {}", effective(shown(&row, area), switch).name()))
        .collect::<Vec<_>>()
        .join(", ");
    Ok(format!(
        "{}\n\nLevels now ({}): {levels}. House: {}.",
        SKILL.splitn(3, "---\n").nth(2).unwrap_or(SKILL).trim(),
        "read = nur lesen, confirm = mit Erlaubnis ändern, unasked = ohne Rückfrage",
        house.map_or("none chosen, so no house".to_owned(), |t| format!(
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
pub(crate) const KEY_MISSING: &str = "Dieses Gespräch läuft ohne den Schlüssel der Person: Ihre Desktop-Anwendung ist noch nicht neu verbunden, darum ändert Lumen hier nichts selbst. Eine Änderung folgt der Stufe ihres Bereichs. Sag der Person, dass sie die Desktop-Anwendung einmal neu verbinden muss (Einstellungen → Server & Verbindung → Verbindung trennen, dann im Server unter Geräte „Verbindung wiederherstellen“).";

/// The same for a conversation at a desktop whose confirmation is over (`tasks.device_confirmation_expired`):
/// the person's key was shown, but 30 days have passed since she last confirmed that desktop.
pub(crate) const CONFIRMATION_EXPIRED: &str = "Die Bestätigung des Geräts, von dem dieses Gespräch kommt, ist abgelaufen: Seit der letzten sind mehr als 30 Tage vergangen. Antworte wie sonst. Änderungen behandelst du, als sähe niemand zu: Eine Änderung folgt der Stufe ihres Bereichs. Sie wird vorgeschlagen, außer wo die Person „ohne Rückfrage“ erlaubt hat. Will die Person etwas geändert haben, sag ihr, dass sie das Gerät mit einem Klick im Browser unter Geräte bestätigt („Für 30 Tage bestätigen“); trennen muss sie nichts.";

/// What a changing tool answers a call that comes through a device's access outside any task
/// (`access::Database::reader_tool`): nobody watches it, for the device token is held by every
/// program on that computer, so it is no more the person's than a routine's run is.
pub(crate) const OUTSIDE_TASK: &str = "Über den Gerätezugang schaut niemand zu: Ihn kann jedes Programm auf dem Rechner halten, darum ändert Lumen hier nichts selbst. Nichts wurde geändert. Die Person kann es in einem Gespräch auf dem Lumen Server tun lassen, oder du gibst die Bitte mit lumen_server_submit als Serverauftrag an den Server; auch dort schaut niemand zu, eine Änderung folgt dort der Stufe ihres Bereichs.";

/// What a preparation answers while its area stands at „nur lesen“.
const AREA_READS: &str =
    "In diesem Bereich steht „nur lesen“: Lumen sieht hin und meldet, ändert aber nichts.";

/// What a transfer of new files into her Drive answers a run nobody watches that is not one of her own routines or wakes
/// (`file_transfer`): such a run adds them only through the tools of the Drive, which wait for her yes or take them as her
/// level says.
pub(crate) const NOT_HERS: &str = "Ohne Zuschauer legt Lumen nur in den eigenen Routinen und Wecken der Person neue Dateien und Ordner in ihrem Drive an. Nichts wurde angelegt.";

/// What a tool answers that changes something no area of the person's holds (it has none, or needs a context of its own)
/// in a run nobody watches.
const NO_CHANGE: &str = "In einem Lauf, dem niemand zuschaut, ändert Lumen damit nichts selbst. Nichts wurde geändert. Schlage es der Person in deiner Meldung vor.";

/// Whether an error is a refusal of `offered` whose text is meant for the model, also where an endpoint keeps
/// its errors opaque (`mcp_paired::call`): the way out is the whole point of it.
pub(crate) fn refusal(error: &ApiError) -> bool {
    error.0 == StatusCode::FORBIDDEN && matches!(error.1, OUTSIDE_TASK | AREA_READS)
}

/// Whether a run may see this tool now, by its `effect` in the tool contract; the refusal says
/// why. A conversation the person watches is offered every tool. A run nobody watches is offered a
/// tool that changes something in an area of hers (`held_area`) while that area is more than „nur lesen“,
/// and `hold` then decides whether the call waits for her yes or runs with a way back. Her own routines
/// and wakes (`own_computer::her_run`) also have the tools that `only_adds` something new (files and folders in
/// her Drive), as they are, unless that area stands at „nur lesen“; nobody else's run has them. The house (to read it
/// and to change it) is there only in a run nobody watches and while one serves. A preparation (a draft, a proposal, a
/// plan, all of which wait for the person's yes) is offered only while its area is more than „nur lesen“. A call through a device's access has no task: it holds nothing a run has
/// read (`exposed`) and is no run of the Infrastructure app, but it is judged by this one rule.
pub(crate) async fn offered(
    tx: &mut RequestTransaction,
    tool: &str,
    watched: bool,
    task: Option<Uuid>,
) -> Result<(), ApiError> {
    let no = |reason: &'static str| Err(ApiError(StatusCode::FORBIDDEN, reason));
    let spec = crate::tool_contract::for_call(tool, task.is_some())?;
    if matches!(tool, "lumen_house_read" | "lumen_house_call") {
        // The house is in a run nobody watches: outside any run there is none.
        let Some(task) = task.filter(|_| !watched) else {
            return no(
                "Das Haus liest und ändert Lumen nur in einem Lauf, dem niemand zuschaut. In einem Gespräch tun die Werkzeuge selbst, was die Person verlangt.",
            );
        };
        if serving_house(tx, task).await?.is_none() {
            return no("Es ist keine Verbindung als Haus gewählt, die gerade Werkzeuge anbietet.");
        }
        // Reading the house is open as often as the run wants, also after private and foreign content (its own answer
        // counts as both for the other tools). A change waits for her permission like every change (`hold`).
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
    match (
        crate::tool_contract::effect(spec, watched),
        spec["area"].as_str(),
    ) {
        // Inside a run of the Infrastructure app the tool's only target is the app's own collection
        // (`note_scope`): a record of the app, not a change of the person's own material.
        (Some("changes"), _) if infrastructure => Ok(()),
        (Some("changes"), _) => {
            if task.is_none() {
                return no(OUTSIDE_TASK);
            }
            // The tool itself, at the level of its area: „nur lesen“ refuses it, the others make it wait for her yes or
            // run it with a way back (`hold`).
            match held_area(spec) {
                Some(area) if level(tx, area).await? == Level::Read => no(AREA_READS),
                Some(_) => Ok(()),
                None => no(NO_CHANGE),
            }
        }
        (Some("proposes"), Some(area)) if level(tx, area).await? == Level::Read => no(AREA_READS),
        _ => Ok(()),
    }
}

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("tasks")).await?)
}

/// The steps themselves (the list, her yes, „Zurücknehmen“): also in the chat window of a desktop whose device holds `tasks`
/// (`Scope::Held`), where they stand under the message of the run. Her yes and her way back come over a desktop only with
/// her own key (`task_approvals::needs_key`), as every yes over a desktop does. The levels stay hers in the browser and on
/// the phone (`begin`).
async fn begin_steps(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Held("tasks")).await?;
    if method != Method::GET {
        crate::task_approvals::needs_key(&mut tx).await?;
    }
    Ok(tx)
}

/// The levels for „Lumen handelt“: each area, the house connection and the connections that can
/// be the house.
pub(crate) async fn levels_value(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let row = stored(tx).await?;
    let houses = crate::mcp_connections::metadata(tx)
        .await?
        .into_iter()
        // A house is a service under an address, not one of a program or a computer.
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
        "levels": AREAS.iter().map(|area| json!({"area":area,"level":shown(&row, area).name(),"highest":highest(area).name()})).collect::<Vec<_>>(),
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
    sqlx::query("INSERT INTO action_levels(user_id,mail,calendar,tasks,notes,files,household,house_service,autonomous) VALUES(lumen_uid(),$1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT(user_id) DO UPDATE SET mail=excluded.mail,calendar=excluded.calendar,tasks=excluded.tasks,notes=excluded.notes,files=excluded.files,household=excluded.household,house_service=excluded.house_service,autonomous=excluded.autonomous,revision=action_levels.revision+1,updated=now()")
        .bind(row["mail"].as_str()).bind(row["calendar"].as_str())
        .bind(row["tasks"].as_str()).bind(row["notes"].as_str()).bind(row["files"].as_str()).bind(row["household"].as_str())
        .bind(row["house_service"].as_str().map(str::parse::<Uuid>).transpose().map_err(|_| invalid())?)
        .bind(row["autonomous"] == true)
        .execute(tx.connection()).await?;
    crate::events::account(&mut tx, "acts.levels", json!({})).await?;
    let value = levels_value(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}

/// The stored step of a quiet time (`lumen_wake` with `ruhe_durch`): notices wait, except messages of the chats in
/// `except`. Only its own tool proposes it.
#[derive(Deserialize)]
struct Quiet {
    until: String,
    except: Vec<Uuid>,
    wake: Uuid,
}

/// What a held change is stored as: title, reasons and the step (`tool_step`).
struct Input {
    title: String,
    why: Vec<String>,
    step: Value,
}

fn fits(text: &str, max: usize) -> bool {
    !text.trim().is_empty() && text.chars().count() <= max && !text.contains('\0')
}

/// The shape a held change must have before anything is stored; returns its area. The step is the call of a tool of the
/// contract exactly as it was made (`tool_step`): her call and the way back the contract names for it (`WAYS`), or
/// `false`.
fn shaped(input: &Input) -> Result<&'static str, ApiError> {
    if !fits(&input.title, 200)
        || input.why.len() > 4
        || input.why.iter().any(|reason| !fits(reason, 300))
    {
        return Err(invalid());
    }
    let step = &input.step;
    let back = &step["back"];
    let valid = step["kind"] == "tool"
        && step["arguments"].is_object()
        && serde_json::to_string(&step["arguments"]).is_ok_and(|text| text.len() <= TOOL_ARGUMENTS)
        && (back.is_null()
            || *back == false
            || back.as_str().is_some_and(|way| WAYS.contains(&way)))
        && step.as_object().is_some_and(|fields| {
            fields
                .keys()
                .all(|key| matches!(key.as_str(), "kind" | "tool" | "arguments" | "back"))
        });
    if !valid {
        return Err(invalid());
    }
    step["tool"]
        .as_str()
        .and_then(held_area_of)
        .ok_or_else(invalid)
}

/// The most a held call may carry: what the largest tool takes as input (`lumen_project_create`, `lumen_media_speak`).
const TOOL_ARGUMENTS: usize = 256 * 1024;

/// What she is told when she asks to take back what nothing takes back: a step of a tool without a way back.
const NO_WAY_BACK: &str = "Das lässt sich nicht zurücknehmen.";

/// What her yes to a step of a kind Lumen no longer makes answers.
const GONE: &str = "Diesen Vorschlag kann Lumen nicht mehr ausführen. Nichts wurde geändert. Du kannst ihn ablehnen, sonst läuft er von selbst ab.";

/// The operations that take a change back (`reverse`), named by what they do and not by the tool that asks: the
/// contract names one for every tool that has a way back (`tool_contract::undo`), and a step's `undo.op` is one of them.
pub(crate) const WAYS: [&str; 9] = [
    "note",
    "reminder",
    "task",
    "mail_sort",
    "mail_change",
    "project_link",
    "project_task",
    "project_update",
    "file",
];

/// A tool that runs on her yes (`allowed`, from `ToolCall::allowed`) hands over how its change is taken back, with its
/// answer: the operation and what that operation needs (the revision it left, the values before). A tool whose change
/// moves the revision of a project or a mail adds `target` (its id), `from` (the revision it was made on) and `to`
/// (the revision it left), so the steps of one card follow each other (`chain`, `chain_back`). `acts_tool` takes it out
/// of the answer and keeps it with the step, so the model never sees it. In every other call it is not made.
pub(crate) fn way_back(allowed: bool, answer: &mut Value, undo: impl FnOnce(&Value) -> Value) {
    if allowed && answer.is_object() {
        answer["_undo"] = undo(answer);
    }
}

/// The steps of one card are made on the state their run saw, one after the other on her yes; each moves the project or
/// mail on. Only a step that was done after this one was held counts: one that was made after it knew that state. A tool with a revision of its own asks here, before its own check, for the revision its call counts from
/// now: the one it named, carried on over the steps of the same card that were done on it (`target`, `from` and `to`
/// of their `_undo`). The tool's check stays the guard: what anybody else changed meanwhile is no step of the card, the
/// chain breaks there, and the tool refuses. Returns that revision and the values before (`before`) of the first step
/// on the way that handed over some, which is how a tool that sets all of a thing's fields knows which of them it did
/// not set out to change. Outside her yes the revision stays as named.
pub(crate) async fn chain(
    call: &mut ToolCall,
    target: Uuid,
    mut revision: i64,
) -> Result<(i64, Option<Value>), ApiError> {
    let (Some(card), true) = (call.task_id(), call.allowed()) else {
        return Ok((revision, None));
    };
    let mut first = None;
    loop {
        let next: Option<(i64, Option<SqlJson<Value>>)> = sqlx::query_as("SELECT (undo->>'to')::bigint,undo->'before' FROM acts WHERE user_id=lumen_uid() AND state='done' AND task_id=$1 AND undo->>'target'=$2 AND undo->'from'=to_jsonb($3::bigint) AND decided>(SELECT created FROM acts WHERE user_id=lumen_uid() AND kind='tool' AND state='executing' AND task_id=$1 AND step->>'tool'=$4 AND step->'arguments'=$5 LIMIT 1) ORDER BY decided LIMIT 1")
            .bind(card)
            .bind(target.to_string())
            .bind(revision)
            .bind(&call.name)
            .bind(SqlJson(&call.arguments))
            .fetch_optional(call.request.connection())
            .await?;
        match next {
            Some((to, before)) if to > revision => {
                first = first.or(before.map(|before| before.0));
                revision = to;
            }
            _ => return Ok((revision, first)),
        }
    }
}

/// The same for the way back of a done step (`row`): it finds its target at the revision the step left (`revision`), or, where
/// the steps made after it on the same card were taken back again meanwhile, at the one they left it at (`after`).
/// What anybody else changed in between is in no `after`, so the way back refuses it.
pub(crate) async fn chain_back(
    tx: &mut RequestTransaction,
    row: &Value,
    mut revision: i64,
) -> Result<i64, ApiError> {
    let (Some(card), Some(target)) = (row["task_id"].as_str(), row["undo"]["target"].as_str())
    else {
        return Ok(revision);
    };
    loop {
        let after: Option<i64> = sqlx::query_scalar("SELECT (undo->>'after')::bigint FROM acts WHERE user_id=lumen_uid() AND state='undone' AND task_id=$1::text::uuid AND undo->>'target'=$2 AND undo->'from'=to_jsonb($3::bigint) AND jsonb_exists(undo,'after') ORDER BY undone LIMIT 1")
            .bind(card)
            .bind(target)
            .bind(revision)
            .fetch_optional(tx.connection())
            .await?;
        match after {
            Some(next) if next > revision => revision = next,
            _ => return Ok(revision),
        }
    }
}

/// What the model is told when a change waits: the reason, and what to do. `HELD` is the one after foreign content.
const HELD: &str = "Not done yet: this run has read what others wrote, so the change waits until the person allows it. She allows all waiting changes together; nothing has changed so far. Prepare what else she asked for, then end your answer and say what waits for her. Do not make this call again.";
const HELD_LEVEL: &str = "Not done yet: the person's setting for this area asks her to allow each change, so this one waits until she allows it. She allows all waiting changes together; nothing has changed so far. Prepare what else she asked for, then end your answer and say what waits for her. Do not make this call again.";
const HELD_NO_WAY_BACK: &str = "Not done yet: this change cannot be taken back, so it waits until she allows it, whatever her setting for this area says. She allows all waiting changes together; nothing has changed so far. Prepare what else she asked for, then end your answer and say what waits for her. Do not make this call again.";

/// Why a change waits for her yes: the model's words, and the person's (`why` of the step, in her language).
enum Wait {
    Foreign,
    Level,
    NoWayBack,
}
impl Wait {
    fn told(&self) -> &'static str {
        match self {
            Self::Foreign => HELD,
            Self::Level => HELD_LEVEL,
            Self::NoWayBack => HELD_NO_WAY_BACK,
        }
    }
    fn why(&self) -> &'static str {
        match self {
            Self::Foreign => {
                "Dieser Auftrag hat Fremdes gelesen, etwa Nachrichten, Mails oder Webseiten. Darum erst mit deiner Erlaubnis."
            }
            Self::Level => "Für diesen Bereich ändert Lumen nur mit deiner Erlaubnis.",
            Self::NoWayBack => {
                "Diese Änderung lässt sich nicht zurücknehmen. Darum erst mit deiner Erlaubnis."
            }
        }
    }
}

/// What the person saved for the automation step a run belongs to replaces the level of an area (`tool_dispatch::permitted`):
/// a tool her policy names runs as it is.
async fn saved(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    let key: Option<Option<String>> =
        sqlx::query_scalar("SELECT idempotency_key FROM tasks WHERE id=$1")
            .bind(task)
            .fetch_optional(tx.connection())
            .await?;
    let Some(run) = key
        .flatten()
        .and_then(|key| crate::taskexec::step_of(&json!({"idempotency_key": key})))
    else {
        return Ok(false);
    };
    Ok(!crate::taskexec::step_policy(tx, run).await?.is_empty())
}

/// The area a tool's held call stands in, from its contract row: every tool that `changes` something in an area of the
/// person's and needs no special context (the rule `offered` already goes by), and the one that says it
/// `holds_after_foreign` although it only `records` (`lumen_bookmarks_save`: her routines may write the sentences of
/// a bookmark, but a bookmark with an address is a change). `watched_effect` is no part of it (memory, decision of 12.12.2026).
/// No list of names: a new tool is held by what its row says.
fn held_area(spec: &Value) -> Option<&'static str> {
    let area = if spec["holds_after_foreign"] == true {
        spec["area"].as_str().or(spec["capability"].as_str())
    } else if spec["effect"] == "changes" && spec["needs"].is_null() {
        spec["area"].as_str()
    } else {
        None
    }?;
    AREAS.iter().copied().find(|known| *known == area)
}

fn held_area_of(tool: &str) -> Option<&'static str> {
    held_area(crate::tool_contract::get(tool).ok()?)
}

/// The step of a held change: her call exactly as it was made, with a general title (the contract has no sentence per
/// tool; the card and the notice name the tool as the person reads it, `label_of`, and the card shows the arguments) and what the contract says of its way
/// back, so the card tells her before she allows it.
fn tool_step(tool: &str, arguments: &Value) -> Option<(String, Value)> {
    held_area_of(tool)?;
    arguments.as_object()?;
    Some((
        "Änderung von Lumen".to_owned(),
        json!({"kind":"tool","tool":tool,"arguments":arguments,"back":crate::tool_contract::undo(tool).map_or(json!(false), |way| json!(way))}),
    ))
}

/// A change waits for her yes where she has not given it before (`offered`, `Wait`), and runs with its way back where
/// she has: after the call of a run that has read what is not hers, in every kind of run alike. A run she watches
/// changes at once until it reads foreign content. A run nobody watches follows the level of the tool's area (the
/// stored level, at most „mit Erlaubnis ändern“ without the switch of acting on its own): „mit Erlaubnis ändern“ holds
/// the call exactly as made as a step, and „ohne Rückfrage“ takes it now, as the same step and with the way back its
/// tool brings, but only where one exists and nothing foreign was read: a change that cannot be taken back is never made
/// without her yes. The step is the receipt; it commits before the tool is reached, and the tool then runs as itself
/// (`acts_tool`). What the tool refuses by itself it refuses here too.
pub(crate) async fn hold(
    db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Option<Value>, ApiError> {
    let (Some(task), Some(operation)) = (call.task_id(), operation) else {
        return Ok(None);
    };
    // Her yes was given to exactly this call (`acts_tool`): it runs now.
    if call.allowed() {
        return Ok(None);
    }
    let Some((title, step)) = tool_step(&call.name, &call.arguments) else {
        return Ok(None);
    };
    let foreign = crate::outflow::foreign(&mut call.request, task).await?;
    let watched = call.watched();
    if watched && !foreign {
        return Ok(None);
    }
    let infrastructure = crate::infrastructure::run(&mut call.request, task).await?;
    let mut run = false;
    let mut wait = Wait::Foreign;
    if watched {
        // A run of the Infrastructure app writes only into the app's own collection (`offered`).
        if infrastructure {
            return Ok(None);
        }
    } else {
        let spec = crate::tool_contract::get(&call.name)?;
        // What stays with the tool: what is no change of the contract's, the app's own records, and what she saved for
        // this automation step.
        if spec["effect"] != "changes"
            || infrastructure && spec["records_in"] == "infrastructure"
            || saved(&mut call.request, task).await?
        {
            return Ok(None);
        }
        // The owner's decision of 09.12.2026: her own routines and wakes add new files and folders to her Drive as they
        // are, no step and no yes, also after foreign content. Nobody else's run does.
        if spec["only_adds"] == true
            && crate::own_computer::her_run(&mut call.request, task)
                .await?
                .1
        {
            return Ok(None);
        }
        let area = held_area(spec).ok_or_else(invalid)?;
        match level(&mut call.request, area).await? {
            Level::Read => return Err(ApiError(StatusCode::FORBIDDEN, AREA_READS)),
            Level::Confirm => wait = Wait::Level,
            Level::Unasked if foreign => {}
            Level::Unasked if crate::tool_contract::undo(&call.name).is_none() => {
                wait = Wait::NoWayBack;
            }
            Level::Unasked => run = true,
        }
    }
    // What the tool itself refuses, holding it does not allow: the rule of conversations others read.
    call.workflow(db).await?;
    // The step is stored as the program writes it; every list says it in the language of whoever reads it (the web's
    // `tr`, for the app `english::for_the_app`), so a change of language is followed by the steps she already has.
    let input = Input {
        title,
        why: if run {
            vec![]
        } else {
            vec![wait.why().to_owned()]
        },
        step,
    };
    let area = shaped(&input)?;
    // The step of a delegated part stands on the turn she sees.
    let turn: Uuid = sqlx::query_scalar("SELECT lumen_root($1)")
        .bind(task)
        .fetch_one(call.request.connection())
        .await?;
    if run {
        // The same call twice is one step: a retry gets what the first one left, and is never made again.
        if let Some(known) = act(&mut call.request, operation, false).await? {
            return Ok(Some(ran(&known)));
        }
        propose(
            &mut call.request,
            operation,
            turn,
            ("tool", area),
            &input,
            false,
        )
        .await?;
        remember(&mut call.request, operation).await?;
        let actor = call.request.session.id;
        let open = std::mem::replace(&mut call.request, db.mcp_actor(actor).await?);
        open.commit().await?;
        let row = crate::acts_tool::run(db, crate::acts_house::Principal::Actor(actor), operation)
            .await?;
        return Ok(Some(ran(&row)));
    }
    // The same change asked for twice waits once.
    let known: Option<Uuid> = sqlx::query_scalar("SELECT id FROM acts WHERE user_id=lumen_uid() AND task_id=$1 AND kind='tool' AND state='proposed' AND step=$2 LIMIT 1")
        .bind(turn)
        .bind(SqlJson(&input.step))
        .fetch_optional(call.request.connection())
        .await?;
    if let Some(known) = known {
        return Ok(Some(
            json!({"done": false, "act": known, "status": wait.told()}),
        ));
    }
    propose(
        &mut call.request,
        operation,
        turn,
        ("tool", area),
        &input,
        true,
    )
    .await?;
    Ok(Some(
        json!({"done": false, "act": operation, "status": wait.told()}),
    ))
}

/// What the model learns of a change made at once: how it ended, and what the tool answered.
fn ran(row: &Value) -> Value {
    let mut answer = told(row);
    answer["done"] = json!(row["state"] == "done");
    answer["result"] = row["result"].clone();
    answer
}

/// Stores a step: one that waits for her yes and tells her (`asked`), or one that is made at once (state `executing`, no
/// notice before it ends). The receipt is the step's identity: a call that comes again stores no second one.
async fn propose(
    tx: &mut RequestTransaction,
    id: Uuid,
    task: Uuid,
    (kind, area): (&str, &str),
    input: &Input,
    asked: bool,
) -> Result<(), ApiError> {
    if act(tx, id, false).await?.is_some() {
        return Ok(());
    }
    sqlx::query("INSERT INTO acts(id,user_id,task_id,kind,area,title,why,step,asked,state) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8,$9)")
        .bind(id)
        .bind(task)
        .bind(kind)
        .bind(area)
        .bind(&input.title)
        .bind(SqlJson(&input.why))
        .bind(SqlJson(&input.step))
        .bind(asked)
        .bind(if asked { "proposed" } else { "executing" })
        .execute(tx.connection())
        .await?;
    if !asked {
        return Ok(());
    }
    let row = act(tx, id, true).await?.ok_or_else(invalid)?;
    notify(tx, &row).await
}

/// The quiet time of a wake, as a step for her yes: every run asks for it, also one nobody watches.
pub(crate) async fn quiet(
    tx: &mut RequestTransaction,
    id: Uuid,
    task: Uuid,
    title: String,
    why: Vec<String>,
    step: Value,
) -> Result<(), ApiError> {
    let input = Input {
        title: title.chars().take(200).collect(),
        why: why
            .iter()
            .map(|reason| reason.chars().take(300).collect())
            .collect(),
        step,
    };
    propose(tx, id, task, ("quiet", "tasks"), &input, true).await
}

/// The quiet time a wake asked for or has: its stored step.
pub(crate) async fn quiet_of(
    tx: &mut RequestTransaction,
    wake: Uuid,
) -> Result<Option<Value>, ApiError> {
    let step: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT step FROM acts WHERE user_id=lumen_uid() AND kind='quiet' AND state IN ('done','proposed') AND step->>'wake'=$1 ORDER BY created DESC,state DESC LIMIT 1")
        .bind(wake.to_string())
        .fetch_optional(tx.connection())
        .await?;
    Ok(step.map(|step| step.0))
}

/// What she has not answered yet of a wake's quiet time gives way to what is asked anew.
pub(crate) async fn withdraw(tx: &mut RequestTransaction, wake: Uuid) -> Result<(), ApiError> {
    sqlx::query("UPDATE acts SET state='declined',decided=now() WHERE user_id=lumen_uid() AND kind='quiet' AND state='proposed' AND step->>'wake'=$1")
        .bind(wake.to_string())
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The end of a wake ends its quiet time, and withdraws one she has not allowed yet.
pub(crate) async fn lift(tx: &mut RequestTransaction, wake: Uuid) -> Result<(), ApiError> {
    sqlx::query("UPDATE acts SET state=CASE state WHEN 'done' THEN 'undone' ELSE 'declined' END,decided=coalesce(decided,now()),undone=CASE state WHEN 'done' THEN now() END WHERE user_id=lumen_uid() AND kind='quiet' AND state IN ('done','proposed') AND step->>'wake'=$1")
        .bind(wake.to_string())
        .execute(tx.connection())
        .await?;
    Ok(())
}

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

/// What a held change counts its changes of: a project, or a mail of the Inbox.
const COUNTED: [&str; 2] = [
    "SELECT jsonb_build_object('revision',revision,'title',title,'notes',notes,'archived',archived) FROM project_collections WHERE id=$1::text::uuid",
    "SELECT jsonb_build_object('revision',revision) FROM inbox_message_states WHERE id=$1::text::uuid",
];

/// The revision a project or a mail (by its id) stands at.
pub(crate) async fn revision_of(
    tx: &mut RequestTransaction,
    id: &str,
) -> Result<Option<i64>, ApiError> {
    for sql in COUNTED {
        let found: Option<SqlJson<Value>> = sqlx::query_scalar(sql)
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
        if let Some(found) = found {
            return Ok(found.0["revision"].as_i64());
        }
    }
    Ok(None)
}

/// Her yes to a quiet time: nothing to make, the allowed step is the quiet time itself (`lumen_wake`, `ruhe_durch`).
async fn allow_quiet(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row = act(tx, id, true).await?.ok_or_else(invalid)?;
    let Quiet {
        until,
        except,
        wake,
    } = serde_json::from_value(row["step"].clone()).map_err(|_| invalid())?;
    // The step is the run's, also when the person's yes takes it: what it writes holds what the run had read.
    match row["task_id"].as_str().and_then(|task| task.parse().ok()) {
        Some(task) => crate::outflow::stamp(tx.connection(), task).await?,
        None => crate::outflow::stamp_foreign(tx.connection()).await?,
    }
    sqlx::query("SAVEPOINT act_step")
        .execute(tx.connection())
        .await?;
    let taken = async {
        if until.parse::<jiff::Timestamp>().map_err(|_| invalid())? <= jiff::Timestamp::now() {
            return Err(ApiError(StatusCode::CONFLICT, "Die Ruhe ist schon vorbei."));
        }
        // A new end she allows replaces the one she had allowed before.
        sqlx::query("UPDATE acts SET state='undone',undone=now() WHERE user_id=lumen_uid() AND kind='quiet' AND state='done' AND step->>'wake'=$1")
            .bind(wake.to_string())
            .execute(tx.connection())
            .await?;
        Ok((json!({"wake":wake,"through":except.len()}), json!({})))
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
    // The notices of a deleted conversation are hidden with it (`conversation_visible`), and a hidden one cannot be
    // updated: its step is still decided, only the notice is no longer written.
    if let Some(task) = row["task_id"].as_str().and_then(|v| v.parse::<Uuid>().ok()) {
        let deleted: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND conversation_deleted)",
        )
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
        if deleted {
            return Ok(());
        }
    }
    // A held change is named in her bell as its card names it, by its tool as she reads it; the stored title is the general one.
    let title = label_of(row)
        .or_else(|| row["title"].as_str().map(str::to_owned))
        .ok_or_else(invalid)?;
    let title = title.as_str();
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

/// How many of the newest steps a list holds when the page does not ask for more.
const PAGE: i64 = 50;

#[derive(Deserialize)]
pub(crate) struct Page {
    limit: Option<i64>,
}

/// What the person sees of their steps: newest first, with the exact step. The newest `limit` (a page of fifty, and as
/// many more as the page asks for: the list has no ceiling), and every step that still waits for her yes besides:
/// however many newer ones came after it, it can be seen and decided.
pub(crate) async fn list(
    State(db): State<Database>,
    Query(page): Query<Page>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin_steps(&db, &headers, &Method::GET).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(a)-'undo'-'user_id'-'place'||jsonb_build_object('can_undo',a.state='done' AND (a.kind='quiet' OR jsonb_exists(a.undo,'op')),'can_decide',a.state='proposed' AND a.expires>now() AND a.kind IN ('tool','quiet')) FROM (SELECT *,row_number() OVER (ORDER BY (kind='quiet' AND state='done' AND (step->>'until')::timestamptz>now()) DESC,created DESC,id) AS place FROM acts WHERE user_id=lumen_uid()) a WHERE place<=$1 OR (state='proposed' AND expires>now()) ORDER BY place")
        .bind(page.limit.unwrap_or(PAGE).max(1))
        .fetch_all(tx.connection()).await?;
    let mut rows: Vec<Value> = rows.into_iter().map(|r| r.0).collect();
    named(&mut tx, &mut rows).await?;
    for row in &mut rows {
        if let Some(label) = label_of(row) {
            row["label"] = json!(label);
        }
    }
    tx.commit().await?;
    Ok(Json(Value::Array(rows)))
}

/// What a held change calls its tool, as the person reads it, said now (`tool_contract::named`): what was stored (`tool_step`)
/// stays as it was. A step of another kind, or of a tool this program no longer has, says none: it keeps the title it was
/// stored with.
fn label_of(row: &Value) -> Option<String> {
    (row["step"]["kind"] == "tool")
        .then(|| row["step"]["tool"].as_str())
        .flatten()
        .and_then(crate::tool_contract::named)
}

/// The names a step points at, as they are while she decides it or it runs without asking: the history says them as they
/// were then, whatever the project or the file is called later. A step of before has none stored and shows today's.
async fn remember(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    let Some(mut row) = act(tx, id, false).await? else {
        return Ok(());
    };
    named(tx, std::slice::from_mut(&mut row)).await?;
    sqlx::query("UPDATE acts SET names=$2 WHERE id=$1")
        .bind(id)
        .bind(SqlJson(&row["names"]))
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// What a step points at, by id, as the person may see it: the card that asks for her yes names the project, the mail
/// and the thing, not only their ids. What was stored of a step (`remember`) stays what it was.
async fn named(tx: &mut RequestTransaction, rows: &mut [Value]) -> Result<(), ApiError> {
    let keys = |row: &Value| -> Vec<(String, Uuid)> {
        // A held change holds the fields of its call one level down; in the files area its `id` is a file.
        let step = &row["step"]["arguments"];
        // What is put into a project: the call of the tool says `kind`.
        let resource = step["kind"].as_str().unwrap_or_default();
        let file = if row["area"] == "files" { "id" } else { "" };
        // The sources of a PDF export are files; a contact is named by its own id or inside the one to be saved.
        let sources = step["plan"]["sources"]
            .as_array()
            .map_or(&[][..], Vec::as_slice);
        [
            ("project", &step["project_id"]),
            (resource, &step["resource_id"]),
            ("mail", &step["message_id"]),
            ("mail", &step["source_id"]),
            ("file", &step[file]),
            // A tool that takes a file by its own name for it (`lumen_media_transcribe`).
            ("file", &step["file_id"]),
            ("folder", &step["folder_id"]),
            ("folder", &step["parent_id"]),
            ("contact", &step["contact_id"]),
            ("contact", &step["contact"]["id"]),
        ]
        .into_iter()
        .chain(sources.iter().map(|source| ("file", &source["id"])))
        .filter_map(|(kind, id)| Some((kind.to_owned(), id.as_str()?.parse().ok()?)))
        .collect()
    };
    let all: Vec<_> = rows.iter().flat_map(keys).collect();
    let found = crate::project_sources::resolve(tx, &all).await?;
    for row in rows {
        let stored = row["names"].take();
        let mut names: Map<String, Value> = keys(row)
            .into_iter()
            .filter_map(|key| {
                let card = found.get(&key)?;
                let title = card["title"].as_str()?;
                let name = match card["sender"].as_str() {
                    Some(sender) => format!("{title} ({sender})"),
                    None => title.to_owned(),
                };
                Some((key.1.to_string(), json!(name)))
            })
            .collect();
        if let Value::Object(then) = stored {
            names.extend(then);
        }
        row["names"] = Value::Object(names);
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Decision {
    allow: bool,
}

/// The body of a request about steps, read once her session is checked: the scope of the steps, which in a chat window of a
/// desktop is the chat alone (`begin_steps`).
async fn step_input(
    db: &Database,
    request: Request,
    limit: usize,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    crate::notes::input(db, request, limit, Some(Scope::Held("tasks")), "tasks").await
}

/// The person's yes or no to a step Lumen proposed. Yes takes exactly the stored step.
pub(crate) async fn decide(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, slot) = step_input(&db, request, 1024).await?;
    let body: Decision = serde_json::from_value(value).map_err(|_| invalid())?;
    // Her answer is hers, not the connection's (`telemetry::owned_writes`): a page that is closed, reloaded or put to sleep
    // (a locked phone) in the middle neither leaves a step `executing` nor a step whose conversation never hears of it.
    let _slot = slot;
    answer(&db, &headers, &method, id, body).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Card {
    ids: Vec<Uuid>,
    allow: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Back {
    ids: Vec<Uuid>,
}

/// The steps of a card are the ones she saw, each once: an empty list or a step named twice is no card, and nothing is
/// answered for it (a step named twice would be refused at its second turn, after the first was answered).
fn card_of(ids: &[Uuid]) -> Result<(), ApiError> {
    let mut seen = std::collections::HashSet::new();
    if ids.is_empty() || !ids.iter().all(|id| seen.insert(id)) {
        return Err(invalid());
    }
    Ok(())
}

/// What a card with several steps hears of her yes or no: one request for the steps she saw, in the order of the card. They
/// are answered one after the other in this request, which is hers (like `decide`), so a page that is closed or put to sleep
/// right after the tap leaves none of them open. It stops at the first step that is refused: the ones before stay answered,
/// the rest stays on the card, as when the page sent one request after the other. Each step takes a work place for itself
/// (`notes::work_slot`) and gives it back when it is answered, as a request of its own did: the card does not keep one of the
/// two for as long as its tools take, and a step that gets none (503) stops the card like a refusal. The conversation hears of
/// it once, when the last step is answered (`woken`).
pub(crate) async fn decide_card(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, slot) = step_input(&db, request, 64 * 1024).await?;
    let card: Card = serde_json::from_value(value).map_err(|_| invalid())?;
    card_of(&card.ids)?;
    crate::telemetry::owned_request(async move {
        // The place that read the body is the place of the first step.
        let mut slot = Some(slot);
        let mut answered = Vec::new();
        for id in card.ids {
            let _slot = match slot.take() {
                Some(held) => held,
                None => crate::notes::work_slot().await?,
            };
            let Json(step) =
                answer(&db, &headers, &method, id, Decision { allow: card.allow }).await?;
            answered.push(step);
        }
        Ok(Json(Value::Array(answered)))
    })
    .await
}

async fn answer(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    id: Uuid,
    body: Decision,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin_steps(db, headers, method).await?;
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
    // A step of a kind Lumen no longer makes (neither a held change nor a quiet time) cannot be taken: she can decline
    // it, or it expires by itself.
    if body.allow && !matches!(row["kind"].as_str(), Some("tool" | "quiet")) {
        return Err(ApiError(StatusCode::CONFLICT, GONE));
    }
    sqlx::query("UPDATE acts SET decided=now() WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    remember(&mut tx, id).await?;
    let result = if !body.allow {
        settle(&mut tx, id, "declined", &json!({}), None, "").await?
    } else if row["kind"] == "tool" {
        sqlx::query("UPDATE acts SET state='executing' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        let value = crate::acts_tool::run(
            db,
            crate::acts_house::Principal::Session(headers.clone()),
            id,
        )
        .await?;
        // Marking her notice read is housekeeping: the conversation is told once all the same, and a refusal of the database
        // reaches her after that.
        let marked = seen(db, headers, id).await;
        woken(db, headers, &row).await;
        marked?;
        return Ok(Json(public(value)));
    } else {
        sqlx::query("UPDATE acts SET state='executing' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        allow_quiet(&mut tx, id).await?
    };
    read(&mut tx, id).await?;
    tx.commit().await?;
    // Her no or her quiet time may be the last answer of a card whose other steps she allowed.
    woken(db, headers, &row).await;
    Ok(Json(public(result)))
}

/// „Zurücknehmen“: restores the old state while nothing changed it since. Like her yes it is hers, not the connection's
/// (`telemetry::owned_writes`): a page that is closed or put to sleep in the middle neither leaves a step `undoing` nor loses her click.
pub(crate) async fn undo(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    take_back(&db, &headers, id).await
}

/// „Zurücknehmen“ of a card with several steps: one request for the steps, in the order they are to be taken back (the newest
/// first, `chain_back`), each as `undo` takes one back, in a request that is hers like it, and stopping at the first that is refused.
pub(crate) async fn undo_card(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    // Like `undo` it holds no work slot while the steps are taken back: only reading the body does.
    let (headers, value, _) = step_input(&db, request, 64 * 1024).await?;
    let card: Back = serde_json::from_value(value).map_err(|_| invalid())?;
    card_of(&card.ids)?;
    crate::telemetry::owned_request(async move {
        let mut taken = Vec::new();
        for id in card.ids {
            let Json(step) = take_back(&db, &headers, id).await?;
            taken.push(step);
        }
        Ok(Json(Value::Array(taken)))
    })
    .await
}

async fn take_back(db: &Database, headers: &HeaderMap, id: Uuid) -> Result<Json<Value>, ApiError> {
    let mut tx = begin_steps(db, headers, &Method::POST).await?;
    let row = act(&mut tx, id, true).await?.ok_or_else(missing)?;
    if row["state"] != "done" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Schritt lässt sich nicht mehr zurücknehmen.",
        ));
    }
    // What takes it back: the operation its tool handed over; a quiet time ends with its wake. A step of a tool that
    // handed over none has no way back.
    let way = match (row["undo"]["op"].as_str(), row["kind"].as_str()) {
        (Some(op), _) => op,
        (None, Some("quiet")) => "quiet",
        _ => return Err(ApiError(StatusCode::CONFLICT, NO_WAY_BACK)),
    };
    // The mailbox is outside the transaction: its receipt commits first, and an unclear answer stays unclear.
    if way == "mail_change" {
        sqlx::query("UPDATE acts SET state='undoing' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        let value = crate::acts_mail::undo(
            db,
            crate::acts_house::Principal::Session(headers.clone()),
            id,
        )
        .await?;
        seen(db, headers, id).await?;
        return Ok(Json(public(value)));
    }
    // A step of a tool that moved a project or mail on (`chain`): where that stands now, and where it must stand for
    // the way back to be the next one in the chain.
    let chained = match (row["undo"]["target"].as_str(), row["undo"]["to"].as_i64()) {
        (Some(target), Some(to)) => Some((
            revision_of(&mut tx, target).await?,
            chain_back(&mut tx, &row, to).await?,
        )),
        _ => None,
    };
    sqlx::query("SAVEPOINT act_undo")
        .execute(tx.connection())
        .await?;
    match reverse(db, &mut tx, &row, way).await {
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
    // What the step made no longer leads back to a message.
    crate::chat_links::unmake(&mut tx, &row["undo"]["made"]).await?;
    // Only a way back made while the target stood where the chain says (no change of anybody else since) is passed on to
    // the steps before it.
    let mut kept = None;
    if let (Some((now, expected)), Some(target)) = (chained, row["undo"]["target"].as_str())
        && now == Some(expected)
        && let Some(after) = revision_of(&mut tx, target).await?
    {
        let mut undo = row["undo"].clone();
        undo["after"] = json!(after);
        kept = Some(undo);
    }
    let result = settle(&mut tx, id, "undone", &json!({}), kept.as_ref(), "").await?;
    read(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(public(result)))
}

/// The way back of one step in Lumen's own areas: the operation (`WAYS`) its tool handed over.
async fn reverse(
    db: &Database,
    tx: &mut RequestTransaction,
    row: &Value,
    way: &str,
) -> Result<(), ApiError> {
    let undo = &row["undo"];
    let revision = |undo: &Value| undo["revision"].as_i64().ok_or_else(invalid);
    match way {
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
                .bind(undo["reminder"].as_i64().ok_or_else(invalid)?)
                .bind(identity(if undo["key"].is_null() { &row["id"] } else { &undo["key"] })?)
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
            value["revision"] = json!(chain_back(tx, row, revision(undo)?).await?);
            crate::inbox_messages::organize_in(tx, identity(&undo["message"])?, value)
                .await
                .map(|_| ())
        }
        // A link taken away again, or (`restore`) one that was taken away put back.
        "project_link" => {
            let at = chain_back(tx, row, revision(undo)?).await?;
            crate::project_links::link(
                tx,
                identity(&undo["project"])?,
                undo["resource_kind"].as_str().ok_or_else(invalid)?,
                identity(&undo["resource_id"])?,
                at,
                undo["restore"] != true,
                db.origin(),
            )
            .await
            .map(|_| ())
        }
        // An Aufgabe archived again, or (`archived` false) one that was archived put back.
        "project_task" => crate::project_items::archive_item(
            tx,
            identity(&undo["project"])?,
            identity(&undo["item"])?,
            undo["revision"].as_i64().ok_or_else(invalid)?,
            undo["archived"] != false,
            true,
        )
        .await
        .map(|_| ()),
        "project_update" => {
            let before = &undo["before"];
            let at = chain_back(tx, row, revision(undo)?).await?;
            crate::project_edit::apply(
                tx,
                identity(&undo["project"])?,
                at,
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
        // The wake that ends the quiet time stops with it (`wake::stop`, as when she ends the wake in the list).
        "quiet" => crate::wake::stop(tx, identity(&row["step"]["wake"])?).await,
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
        // Only the list names what a step points at (`named`); the column is its memory.
        object.remove("names");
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
    let mut tx = begin_steps(db, headers, &Method::POST).await?;
    read(&mut tx, id).await?;
    tx.commit().await?;
    Ok(())
}

/// Her answer settled the step: the conversation of its run hears how it ended, once the card is answered (`wake::allowed`). Her
/// answer stands whatever comes of it: the step is made and settled, and a conversation that cannot go on is no reason to refuse.
async fn woken(db: &Database, headers: &HeaderMap, row: &Value) {
    let Some(turn) = row["task_id"].as_str().and_then(|v| v.parse().ok()) else {
        return;
    };
    let told = async {
        // In the session of her answer, which in a chat window of a desktop is the chat alone (`begin_steps`).
        let mut tx = begin_steps(db, headers, &Method::POST).await?;
        crate::wake::allowed(&mut tx, turn, db.origin()).await?;
        tx.commit().await?;
        Ok::<_, ApiError>(())
    };
    // A failed wake leaves the step as it was made: she sees it done in the card, and the conversation does not hear of it.
    if let Err(error) = told.await {
        eprintln!(
            "{}",
            json!({"event":"acts.wake_failed","act":row["id"],"status":error.0.as_u16(),"detail":error.1})
        );
    }
}

#[cfg(test)]
mod tests {

    use super::*;

    /// The tools held by their row in the real contract: what `offered` calls a change in an area, and the row that says so.
    fn held() -> Vec<&'static str> {
        crate::tool_contract::all()
            .iter()
            .filter(|(_, spec)| held_area(spec).is_some())
            .map(|(name, _)| name.as_str())
            .collect()
    }

    #[test]
    fn every_held_tool_makes_a_step_that_passes_the_check() {
        // The tools whose change used to wait as a step of its own kind are held like every other one.
        let held = held();
        for tool in [
            "lumen_notes_create",
            "lumen_notification_remind",
            "lumen_inbox_task_create",
            "lumen_inbox_organize",
            "lumen_inbox_change",
            "lumen_project_link",
            "lumen_project_task_create",
            "lumen_project_update",
            "lumen_house_call",
        ] {
            assert!(held.contains(&tool), "{tool}");
        }
        assert_eq!(held.len(), 28, "{held:?}");
        for tool in &held {
            let (title, step) = tool_step(tool, &json!({"x": 1})).expect(tool);
            let area = shaped(&Input {
                title,
                why: vec![],
                step,
            })
            .unwrap_or_else(|_| panic!("{tool}"));
            // The area is one a stored step can have.
            assert!(
                ["tasks", "files", "mail", "notes", "household"].contains(&area),
                "{tool}: {area}"
            );
            assert_eq!(held_area_of(tool), Some(area));
        }
        assert_eq!(held_area_of("lumen_drive_pdf_export"), Some("files"));
        assert_eq!(held_area_of("lumen_bookmarks_save"), Some("tasks"));
        assert_eq!(held_area_of("lumen_house_call"), Some("household"));
        // Left out on purpose: they wait on their own way, or are no change of hers, or are not a run's.
        for tool in [
            "lumen_memory_propose",
            "lumen_memory_forget",
            "lumen_notification_send",
            "lumen_code_git",
            "lumen_code_ports",
            "lumen_desktop_wake",
            "lumen_service_propose",
            "lumen_wake",
            "lumen_subtask",
            "lumen_computer_run",
            "lumen_files_transfer",
            "lumen_infrastructure_record",
        ] {
            assert_eq!(held_area_of(tool), None, "{tool}");
        }
    }

    #[test]
    fn a_step_is_made_only_for_a_held_tool_with_the_call_as_it_was_made() {
        let input = |step: Value| Input {
            title: "Änderung".into(),
            why: vec![],
            step,
        };
        let step = json!({"kind":"tool","tool":"lumen_drive_edit","arguments":{"id":Uuid::nil(),"revision":1,"action":"trash"},"back":false});
        assert_eq!(shaped(&input(step.clone())).ok(), Some("files"));
        // The way back is one the contract has (`WAYS`), or none.
        let mut back = step.clone();
        back["back"] = json!("note");
        assert!(shaped(&input(back)).is_ok());
        for way in [json!("tool"), json!("quiet"), json!(1)] {
            let mut bad = step.clone();
            bad["back"] = way.clone();
            assert!(shaped(&input(bad)).is_err(), "{way}");
        }
        for bad in [
            json!({"kind":"tool","tool":"lumen_memory_forget","arguments":{}}),
            json!({"kind":"tool","tool":"lumen_nothing","arguments":{}}),
            json!({"kind":"tool","tool":"lumen_drive_edit","arguments":{},"undo":{"tool":"x"}}),
            json!({"kind":"tool","arguments":{}}),
            json!({"kind":"note","title":"Zählertausch","body":"Donnerstag 10 Uhr"}),
            json!({"kind":"mail_change","message_id":Uuid::nil(),"revision":2,"action":"star"}),
            json!({"kind":"tool","tool":"lumen_drive_edit","arguments":"trash"}),
        ] {
            assert!(shaped(&input(bad.clone())).is_err(), "{bad}");
        }
        // Title and reasons are bounded.
        let mut long = input(step);
        long.why = vec!["a".into(); 5];
        assert!(shaped(&long).is_err());
        long.why = vec![];
        long.title = " ".into();
        assert!(shaped(&long).is_err());
    }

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
    fn the_areas_and_the_highest_level_each_offers() {
        // The calendar and the house change only with her yes: a proposal, and a change nothing takes back.
        for area in ["calendar", "household"] {
            assert_eq!(highest(area), Level::Confirm, "{area}");
        }
        assert!(
            AREAS
                .iter()
                .filter(|a| !["calendar", "household"].contains(a))
                .all(|a| highest(a) == Level::Unasked)
        );
        // Sending, buying and deleting are no area, and no held tool stands in one.
        for area in ["send", "mail_send", "buy", "pay", "delete", "trash"] {
            assert!(!AREAS.contains(&area), "{area}");
        }
    }

    #[test]
    fn a_quiet_time_reads_as_it_was_stored() {
        let wake = Uuid::nil();
        let stored =
            json!({"kind":"quiet","until":"2026-12-24T08:00:00Z","except":[wake],"wake":wake});
        let quiet: Quiet = serde_json::from_value(stored).unwrap();
        assert_eq!((quiet.except.len(), quiet.wake), (1, wake));
        // A step of a kind that is gone is no quiet time.
        assert!(
            serde_json::from_value::<Quiet>(json!({"kind":"note","title":"x","body":"y"})).is_err()
        );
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
