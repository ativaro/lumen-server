//! Lumen acts: per area what Lumen may change on its own in a run without a spectator – read
//! only, change with permission, without asking. The change is the tool of the contract itself, held or run by the one
//! rule of every run (`offered`, `hold`): every held change is an `acts` row written before anything changes, the
//! receipt, and a change made without asking needs a way back, so „Zurücknehmen“ restores the old state while nothing
//! changed it since. Sending, buying and deleting are no change of an area, so no level can allow them. Content from
//! outside (mail, web pages, events) reaches these runs only as data; no tool changes a level, only the person does.
//! „Ohne Rückfrage“ holds only while the person has switched on that Lumen may act on its own
//! (`effective`); without that switch every area is at most „mit Erlaubnis ändern“. A run that has read
//! content that is not the person's changes nothing without her yes either (`hold`, the outflow guard's
//! finding). One thing needs neither step nor yes: her own routines and wakes add something new as it is
//! (`only_adds`: files and folders in her Drive, the transcript of a recording; `offered`).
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
use std::{collections::HashSet, sync::LazyLock};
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
/// project files directly, so it holds private context even before it calls a Lumen tool. A picture on Lumen's own
/// computer (`lumen_files_read` with a `path`) counts no more than what a command there prints (user decision of
/// 24.12.2026). With `her_computer` a command on the person's own computer counts too (see `exposed`).
pub(crate) async fn read_private(
    tx: &mut RequestTransaction,
    task: Uuid,
    her_computer: bool,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks me WHERE me.id IN ($1,lumen_root($1)) AND (me.context_ids<>'[]'::jsonb OR me.attachments<>'[]'::jsonb)) OR EXISTS(SELECT 1 FROM tasks t WHERE t.id IN (SELECT lumen_family($1)) AND (t.engine_trace#>>'{check,read}'='true' OR EXISTS(SELECT 1 FROM jsonb_array_elements(t.context_sources) s WHERE jsonb_exists(t.context_ids,s->>'id') OR NOT EXISTS(SELECT 1 FROM documents d WHERE d.kind='memory' AND NOT lumen_document_foreign(d) AND d.id=CASE WHEN s->>'id' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN (s->>'id')::uuid END)) OR EXISTS(SELECT 1 FROM code_native_turns n WHERE n.task_id=t.id) OR EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id AND c.state='completed' AND (c.name=ANY($2) AND NOT (c.name='lumen_files_read' AND coalesce(c.arguments->>'path','')<>'') OR c.name<>ALL($3) AND NOT jsonb_exists(c.source_revisions,'_remote_mcp') OR $4 AND c.name=ANY($5) AND coalesce(c.arguments->>'computer','')<>''))))")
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
    strictest(tx, &[area]).await
}

async fn strictest(tx: &mut RequestTransaction, areas: &[&str]) -> Result<Level, ApiError> {
    if areas.is_empty() {
        return Err(invalid());
    }
    let row = stored(tx).await?;
    let mut level = Level::Unasked;
    for &area in areas {
        level = level.min(
            row[area]
                .as_str()
                .and_then(Level::parse)
                .ok_or_else(invalid)?,
        );
    }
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
    // A chosen connection whose saved data cannot be used: the run reads that, not that none is chosen.
    let unusable = match (&house, chosen_house(tx).await?) {
        (None, Some(id)) => crate::mcp_grants::service(tx, id, false)
            .await
            .err()
            .filter(crate::service_config::broken),
        _ => None,
    };
    let house = match (house, unusable) {
        (Some(title), _) => format!("the connection „{title}“"),
        (None, Some(error)) => format!(
            "the chosen connection cannot be used now ({}), so no house",
            error.1
        ),
        (None, None) => "none chosen, so no house".to_owned(),
    };
    Ok(format!(
        "{}\n\nLevels now ({}): {levels}. House: {house}.",
        SKILL.splitn(3, "---\n").nth(2).unwrap_or(SKILL).trim(),
        "read = nur lesen, confirm = mit Erlaubnis ändern, unasked = ohne Rückfrage",
    ))
}

/// The connection chosen as her house. A removed one is none, and neither is one that carries a mailbox or a calendar
/// (`tool_remote::carriers`); the stored choice stays as it is.
pub(crate) async fn chosen_house(tx: &mut RequestTransaction) -> Result<Option<Uuid>, ApiError> {
    let carried = crate::tool_remote::carriers(tx).await?;
    Ok(sqlx::query_scalar("SELECT l.house_service FROM action_levels l JOIN service_access s ON s.id=l.house_service AND NOT s.revoked WHERE l.user_id=lumen_uid() AND s.id<>ALL($1)")
        .bind(carried).fetch_optional(tx.connection()).await?)
}

/// The title of the chosen house while its connection still serves: not removed, switched on,
/// with tools. The stored choice stays as it is; a house that no longer serves is no house.
async fn serving_house(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<Option<String>, ApiError> {
    let Some(id) = chosen_house(tx).await? else {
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
pub fn refusal(error: &ApiError) -> bool {
    error.0 == StatusCode::FORBIDDEN && matches!(error.1, OUTSIDE_TASK | AREA_READS)
}

/// Whether a run may see this tool now, by its `effect` in the tool contract; the refusal says
/// why. A conversation the person watches is offered every tool. A run nobody watches is offered a
/// tool that changes something in an area of hers (`held_area`) while that area is more than „nur lesen“,
/// and `hold` then decides whether the call waits for her yes or runs with a way back. Her own routines
/// and wakes (`own_computer::her_run`) also have the tools that `only_adds` something new (files and folders in
/// her Drive, the transcript of a recording), as they are, unless that area stands at „nur lesen“; nobody else's run has them. The house (to read it
/// and to change it) is there only in a run nobody watches and while one serves. A preparation (a draft, a proposal, a
/// plan, all of which wait for the person's yes) is offered only while its area is more than „nur lesen“. A call through a device's access has no task: it holds nothing a run has
/// read (`exposed`) and is no run of the Infrastructure app, but it is judged by this one rule.
pub async fn offered(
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
    // A tool that records in the Infrastructure app is offered to whoever has its collection: `hold` decides by where
    // the call writes.
    let records = task.is_some()
        && spec["records_in"] == "infrastructure"
        && crate::infrastructure_guides::records(tx, None, None).await?;
    match (
        crate::tool_contract::effect(spec, watched),
        spec["area"].as_str(),
    ) {
        (Some("changes"), _) if records => Ok(()),
        (Some("changes"), _) => {
            if task.is_none() {
                return no(OUTSIDE_TASK);
            }
            // The tool itself, at the level of its area: „nur lesen“ refuses it, the others make it wait for her yes or
            // run it with a way back (`hold`). A tool over several areas is there while one of them is more than that.
            let areas = held_areas(spec, None);
            if areas.is_empty() {
                return no(NO_CHANGE);
            }
            for area in areas {
                if level(tx, area).await? != Level::Read {
                    return Ok(());
                }
            }
            no(AREA_READS)
        }
        (Some("proposes"), Some(area)) if level(tx, area).await? == Level::Read => no(AREA_READS),
        _ => Ok(()),
    }
}

/// The steps (the list, her yes, „Zurücknehmen“) and the levels. Every change over a desktop takes her own key
/// (`task_approvals::needs_key`), as every yes over a desktop does.
async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("tasks")).await?;
    if method != Method::GET {
        crate::task_approvals::needs_key(&mut tx).await?;
    }
    Ok(tx)
}

/// The levels for „Lumen handelt“: each area, the house connection and the connections that can
/// be the house.
pub(crate) async fn levels_value(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let row = stored(tx).await?;
    let carried = crate::tool_remote::carriers(tx).await?;
    let houses = crate::mcp_connections::metadata(tx)
        .await?
        .into_iter()
        // A house is a service under an address, not one of a program or a computer.
        .filter(|c| c["enabled"] == true && c["allow_tools"] == true && c["program"].is_null())
        .filter(|c| !carried.iter().any(|id| c["id"] == json!(id)))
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

pub async fn levels_read(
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
pub async fn levels_save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) = step_input(&db, request, 4096).await?;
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
                || crate::tool_remote::carriers(&mut tx).await?.contains(&id)
            {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Diese Verbindung ist aus, bietet keine Werkzeuge an, trägt ein Postfach oder einen Kalender oder ist ein Programm auf deinem Rechner.",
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
/// `false`, and what a tool keeps of what it was asked on (`seen`).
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
            fields.keys().all(|key| {
                matches!(
                    key.as_str(),
                    "kind" | "tool" | "arguments" | "back" | "seen" | "others"
                )
            })
        });
    if !valid {
        return Err(invalid());
    }
    step["tool"]
        .as_str()
        .and_then(|tool| crate::tool_contract::get(tool).ok())
        .and_then(|spec| held_areas(spec, Some(&step["arguments"])).first().copied())
        .ok_or_else(invalid)
}

/// The most a held call may carry: what the largest tool takes as input (`lumen_project_create`, `lumen_media_speak`).
const TOOL_ARGUMENTS: usize = 256 * 1024;

/// What she is told when she asks to take back what nothing takes back: a step of a tool without a way back.
const NO_WAY_BACK: &str = "Das lässt sich nicht zurücknehmen.";

/// What „Zurücknehmen“ says of a thing that was changed since. Every other refusal keeps its own reason: lost rights,
/// the bin, a full storage, something gone or a mail released for sending overwrite nothing newer.
pub(crate) fn refused(reason: &'static str) -> &'static str {
    // Sentences say it at their start or inside („Eintrag inzwischen geändert …“).
    if reason
        .to_lowercase()
        .contains(&"Inzwischen geändert".to_lowercase())
    {
        "Inzwischen geändert. Zurücknehmen würde etwas Neueres überschreiben, darum bleibt es so."
    } else {
        reason
    }
}

/// What her yes to a step of a kind Lumen no longer makes answers.
const GONE: &str = "Diesen Vorschlag kann Lumen nicht mehr ausführen. Nichts wurde geändert. Du kannst ihn ablehnen, sonst läuft er von selbst ab.";

/// The operations that take a change back (`reverse`), named by what they do and not by the tool that asks: the
/// contract names one for every tool that has a way back (`tool_contract::undo`), and a step's `undo.op` is one of them.
pub(crate) const WAYS: [&str; 15] = [
    "note",
    "reminder",
    "task",
    "task_change",
    "draft_change",
    "mail_sort",
    "mail_change",
    "project_link",
    "project_task",
    "project_update",
    "file",
    "bin",
    "version",
    "household_change",
    "event",
];

/// A tool that runs on her yes (`allowed`, from `ToolCall::allowed`) hands over how its change is taken back, with its
/// answer: the operation and what that operation needs (the revision it left, the values before). A tool whose change
/// moves the revision of a project or a mail adds `target` (its id), `from` (the revision it was made on) and `to`
/// (the revision it left), so steps in one conversation follow each other (`chain`, `chain_back`). A step over several things
/// hands these three over for each of its `items`. A step that only added something there (a link, a task, photos) says so
/// with an empty `before`: that alone is followed by the steps of another card. `acts_tool` takes it out
/// of the answer and keeps it with the step, so the model never sees it. In every other call it is not made.
pub(crate) fn way_back(allowed: bool, answer: &mut Value, undo: impl FnOnce(&Value) -> Value) {
    if allowed && answer.is_object() {
        answer["_undo"] = undo(answer);
    }
}

/// The steps in one conversation are made on the state their runs saw. Each moves the project or
/// mail on. Only a step that was done after this one was held counts: one that was made after it knew that state. A tool with a revision of its own asks here, before its own check, for the revision its call counts from
/// now: the one it named, carried on over the steps of the same conversation that were done on it (`target`, `from` and `to`
/// of their `_undo`). The tool's check stays the guard: what anybody else changed meanwhile is no step of the card, the
/// chain breaks there, and the tool refuses. Returns that revision and the values before (`before`) of the steps on
/// the way, of a field that several set those of the earliest, which is how a tool knows which of its fields it did
/// not set out to change. Outside her yes the revision stays as named.
pub(crate) async fn chain(
    call: &mut ToolCall,
    target: Uuid,
    revision: i64,
) -> Result<(i64, Option<Value>), ApiError> {
    let (_, revision, before) = chain_file(call, target, revision).await?;
    Ok((revision, before))
}

/// `chain`, also for a file: a new version is the file under another id, which counts its revisions anew. Its way
/// back says so (`previous` at revision `at` is now `file` at revision `now`), and the steps after it on the card
/// count from there. Returns that id too.
pub(crate) async fn chain_file(
    call: &mut ToolCall,
    mut target: Uuid,
    mut revision: i64,
) -> Result<(Uuid, i64, Option<Value>), ApiError> {
    let (Some(card), true) = (call.task_id(), call.allowed()) else {
        return Ok((target, revision, None));
    };
    // Of another card only what it added is carried over (`way_back`). What it changed, took away or replaced
    // is not: the tool checks the revision the run saw and fails where she sees it.
    let mut first = None;
    loop {
        let next: Option<(Option<Uuid>, i64, Option<SqlJson<Value>>)> = sqlx::query_as("SELECT CASE WHEN moved.m->>'previous' IS NOT NULL THEN (moved.m->>'file')::uuid END,coalesce(moved.m->>'now',moved.m->>'to')::bigint,undo->'before' FROM acts,jsonb_array_elements(coalesce(undo->'items',jsonb_build_array(undo))) moved(m) WHERE user_id=lumen_uid() AND state='done' AND task_id IN (SELECT id FROM tasks WHERE conversation_id=(SELECT conversation_id FROM tasks WHERE id=$1))
            AND (task_id=$1 OR undo->'before'='{}'::jsonb)
            AND coalesce(moved.m->>'previous',moved.m->>'target')=$2 AND coalesce(moved.m->'at',moved.m->'from')=to_jsonb($3::bigint) AND decided>(SELECT created FROM acts WHERE user_id=lumen_uid() AND kind='tool' AND state='executing' AND task_id=$1 AND step->>'tool'=$4 AND step->'arguments'=$5 LIMIT 1) ORDER BY decided LIMIT 1")
            .bind(card)
            .bind(target.to_string())
            .bind(revision)
            .bind(&call.name)
            .bind(SqlJson(&call.arguments))
            .fetch_optional(call.request.connection())
            .await?;
        match next {
            Some((file, to, before)) if file.is_some() || to > revision => {
                if let Some(SqlJson(Value::Object(mut stood))) = before {
                    if let Some(Value::Object(earlier)) = first.take() {
                        stood.extend(earlier);
                    }
                    first = Some(Value::Object(stood));
                }
                target = file.unwrap_or(target);
                revision = to;
            }
            _ => return Ok((target, revision, first)),
        }
    }
}

/// Of the fields a held call names, those it set out to change on her yes: one that says what the thing said where the card
/// began (`chain`) was only repeated and leaves `fields`. A call that says nothing else takes an earlier step of the card
/// back, a box ticked and unticked: all of it is meant.
pub(crate) fn meant(fields: &mut Map<String, Value>, said_before: impl Fn(&str, &Value) -> bool) {
    if fields.iter().any(|(key, value)| !said_before(key, value)) {
        fields.retain(|key, value| !said_before(key, value));
    }
}

/// The same for the way back of a done step (`row`): it finds its target at the revision the step left (`revision`), or, where
/// the steps made after it in the same conversation were taken back again meanwhile, at the one they left it at (`after`).
/// Only completed reversals are followed. `finish_back` records `after` only when the intervening
/// step restored exactly the state it had found. Any edit still in effect breaks that chain.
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
        let after: Option<i64> = sqlx::query_scalar("SELECT (moved.m->>'after')::bigint FROM acts,jsonb_array_elements(coalesce(undo->'items',jsonb_build_array(undo))) moved(m) WHERE user_id=lumen_uid() AND state='undone' AND task_id IN (SELECT id FROM tasks WHERE conversation_id=(SELECT conversation_id FROM tasks WHERE id=$1::text::uuid)) AND moved.m->>'target'=$2 AND moved.m->'from'=to_jsonb($3::bigint) AND jsonb_exists(moved.m,'after') ORDER BY undone LIMIT 1")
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

const HELD_OTHERS: &str = "Not done yet: other people notice this change, so it waits until the person allows it, also while she watches. She allows all waiting changes together; nothing has changed so far. Prepare what else she asked for, then end your answer and say what waits for her. Do not make this call again.";

const HELD_MARKED: &str = "Not done yet: the task text of this routine was written after reading what others wrote, so switching it on waits until she allows it. She allows all waiting changes together; nothing has changed so far. Prepare what else she asked for, then end your answer and say what waits for her. Do not make this call again.";

const HELD_SWITCHES_OFF: &str = "Not done yet: this switches an automation off, and taking it back does not switch it on again, so it waits until she allows it, whatever her setting for this area says. She allows all waiting changes together; nothing has changed so far. Prepare what else she asked for, then end your answer and say what waits for her. Do not make this call again.";

/// A creation reserves its receipt id. A nonempty pointer names the field set only on updates.
fn makes(step: &Value) -> bool {
    step["tool"]
        .as_str()
        .and_then(|tool| crate::tool_contract::get(tool).ok())
        .and_then(|spec| spec["makes"].as_str())
        .is_some_and(|path| path.is_empty() || step["arguments"].pointer(path).is_none())
}

/// Only whole argument values can name another call's result, also in a list or nested object.
fn references(value: &Value, ids: &mut HashSet<Uuid>) {
    match value {
        Value::Object(map) => map.values().for_each(|v| references(v, ids)),
        Value::Array(list) => list.iter().for_each(|v| references(v, ids)),
        Value::String(text) => {
            if let Ok(id) = text.parse() {
                ids.insert(id);
            }
        }
        _ => {}
    }
}

/// Follow only the creations this call needs. Replaying unrelated pending edits would advance
/// revisions that `chain` can only follow once those edits have actually been made.
async fn builds_on(tx: &mut RequestTransaction, arguments: &Value) -> Result<Vec<Value>, ApiError> {
    let mut wanted = HashSet::new();
    let mut seen = HashSet::new();
    let mut needed = Vec::new();
    references(arguments, &mut wanted);
    while !wanted.is_empty() {
        let ids: Vec<_> = wanted.drain().filter(|id| seen.insert(*id)).collect();
        if ids.is_empty() {
            break;
        }
        let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(a) FROM acts a WHERE user_id=lumen_uid() AND id=ANY($1) AND kind='tool' AND (state='executing' OR state='proposed' AND expires>clock_timestamp())")
            .bind(ids)
            .fetch_all(tx.connection())
            .await?;
        for SqlJson(row) in rows {
            if makes(&row["step"]) {
                references(&row["step"]["arguments"], &mut wanted);
                needed.push(row);
            }
        }
    }
    needed.sort_by(|a, b| a["created"].as_str().cmp(&b["created"].as_str()));
    Ok(needed)
}

/// Why a change waits for her yes: the model's words, and the person's (`why` of the step, in her language).
enum Wait {
    Depends,
    Foreign,
    Level,
    NoWayBack,
    SwitchesOff,
    Marked,
    Others,
}
impl Wait {
    fn told(&self) -> &'static str {
        match self {
            Self::Depends => {
                "Not done yet: this needs another waiting step. Prepare the rest on the same card. Do not repeat this call."
            }
            Self::Foreign => HELD,
            Self::Level => HELD_LEVEL,
            Self::NoWayBack => HELD_NO_WAY_BACK,
            Self::SwitchesOff => HELD_SWITCHES_OFF,
            Self::Marked => HELD_MARKED,
            Self::Others => HELD_OTHERS,
        }
    }
    fn held(&self, id: Uuid, step: &Value, elsewhere: bool, goes_on: bool) -> Value {
        let mut status = if elsewhere {
            "Not done yet: already waiting under Heute on another card. Do not repeat this call."
        } else {
            self.told()
        }
        .to_owned();
        // Only where her answer wakes this conversation (`wake::goes_on`).
        if goes_on && !elsewhere {
            status += " Once she has answered, this conversation goes on by itself with what became of each step: do not ask her to write to you.";
        }
        let mut answer = json!({"done": false, "act": id, "status": status});
        if makes(step) {
            answer["id"] = json!(id);
            answer["revision"] = json!(1);
            answer["status"] = json!(format!(
                "{status} Use this id and the same revision in every dependent call. You cannot read the new item before permission."
            ));
        }
        answer
    }
    fn why(&self) -> &'static str {
        match self {
            Self::Depends => "Baut auf einem Schritt auf, der noch auf dich wartet.",
            Self::Foreign => {
                "Dieser Auftrag hat Fremdes gelesen, etwa Nachrichten, Mails oder Webseiten. Darum erst mit deiner Erlaubnis."
            }
            Self::Level => "Für diesen Bereich ändert Lumen nur mit deiner Erlaubnis.",
            Self::NoWayBack => {
                "Diese Änderung lässt sich nicht zurücknehmen. Darum erst mit deiner Erlaubnis."
            }
            Self::SwitchesOff => {
                "Dabei geht eine Automation aus, und „Zurücknehmen“ schaltet sie nicht wieder ein. Darum erst mit deiner Erlaubnis."
            }
            Self::Marked => {
                "Der Auftrag dieser Routine kann Fremdes enthalten. Darum erst mit deiner Erlaubnis."
            }
            Self::Others => "Andere bekommen das mit. Darum erst mit deiner Erlaubnis.",
        }
    }
}

/// Whether this call reaches other people by itself, so that it waits for her even while she watches. A tool that can
/// says so here: today only moving her own meeting, which moves it for everybody in its chat. Taking a step back reaches
/// whom that step reached: what it says of itself (`others`), else what its way back kept (`moved`).
async fn reaches_others(call: &mut ToolCall) -> Result<bool, ApiError> {
    if call.name == "lumen_code_control"
        && let Some(id) = call.arguments["step"]
            .as_str()
            .and_then(|id| id.parse::<Uuid>().ok())
    {
        let step = act(&mut call.request, id, false).await?;
        return Ok(
            step.is_some_and(|row| row["step"]["others"] == true || row["undo"]["moved"] == true)
        );
    }
    crate::calendar_tool::moves_meeting(call).await
}

/// What the person saved for the automation step a run belongs to replaces the level of an area (`tool_dispatch::permitted`):
/// a tool her policy names runs as it is.
pub(crate) async fn saved(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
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
    held_areas(spec, None).first().copied()
}

/// All of them: a tool that changes things of several kinds (`areas`: kind to area, `lumen_trash`) stands, for one
/// call, in the area of each kind its `items` name, and without a call in every area it can reach.
fn held_areas(spec: &Value, arguments: Option<&Value>) -> Vec<&'static str> {
    let named: Vec<&str> = if spec["holds_after_foreign"] == true {
        spec["area"]
            .as_str()
            .or(spec["capability"].as_str())
            .into_iter()
            .collect()
    } else if spec["effect"] == "changes" && spec["needs"].is_null() {
        match (spec["areas"].as_object(), arguments) {
            (Some(kinds), Some(arguments)) => arguments["items"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|item| kinds.get(item["kind"].as_str()?)?.as_str())
                .collect(),
            (Some(kinds), None) => kinds.values().filter_map(Value::as_str).collect(),
            (None, _) => spec["area"].as_str().into_iter().collect(),
        }
    } else {
        vec![]
    };
    named
        .into_iter()
        .filter_map(|area| AREAS.iter().copied().find(|known| *known == area))
        .collect()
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
        json!({"kind":"tool","tool":tool,"arguments":arguments,"back":crate::tool_contract::undo(tool, arguments).map_or(json!(false), |way| json!(way))}),
    ))
}

/// What became of a call that may change something: it goes on, or it was held or made as a step and is answered.
// Passed back once per tool call: a box would only add an allocation.
#[allow(clippy::large_enum_variant)]
pub(crate) enum Hold {
    Goes(ToolCall),
    Taken(Value),
}

pub(crate) async fn hold(
    db: &Database,
    call: ToolCall,
    operation: Option<Uuid>,
) -> Result<Hold, ApiError> {
    hold_with(db, call, operation, |db, step| {
        Box::pin(crate::tool::in_transaction(db, step, operation, None, None))
    })
    .await
}

/// A borrowed call can only prepare the change. Only the owner can commit,
/// release locks, reserve a place, or ask a service to carry it out.
pub(crate) async fn staged<T, F: Future<Output = Result<Value, ApiError>>>(
    db: &Database,
    call: ToolCall,
    operation: Option<Uuid>,
    prepare: impl for<'a> Fn(
        &'a Database,
        &'a mut ToolCall,
    ) -> futures_util::future::BoxFuture<'a, Result<T, ApiError>>,
    finish: impl FnOnce(ToolCall, T) -> F,
) -> Result<Value, ApiError> {
    match hold_with(db, call, operation, &prepare).await? {
        Hold::Taken(answer) => Ok(answer),
        Hold::Goes(mut call) => {
            let prepared = prepare(db, &mut call).await?;
            finish(call, prepared).await
        }
    }
}

/// A change waits for her yes where she has not given it before (`offered`, `Wait`), and runs with its way back where
/// she has: after the call of a run that has read what is not hers, in every kind of run alike. A run she watches
/// changes at once until it reads foreign content. A run nobody watches follows the level of the tool's area (the
/// stored level, at most „mit Erlaubnis ändern“ without the switch of acting on its own): „mit Erlaubnis ändern“ holds
/// the call exactly as made as a step, and „ohne Rückfrage“ takes it now, as the same step and with the way back its
/// tool brings, but only where one exists and nothing foreign was read: a change that cannot be taken back is never made
/// without her yes. The step is the receipt; it commits before the tool is reached, and the tool then runs as itself
/// (`acts_tool`). What the tool refuses by itself it refuses here too.
async fn hold_with<T>(
    db: &Database,
    mut call: ToolCall,
    operation: Option<Uuid>,
    prepare: impl for<'a> FnOnce(
        &'a Database,
        &'a mut ToolCall,
    ) -> futures_util::future::BoxFuture<'a, Result<T, ApiError>>,
) -> Result<Hold, ApiError> {
    let (Some(task), Some(operation)) = (call.task_id(), operation) else {
        return Ok(Hold::Goes(call));
    };
    // Her yes was given to exactly this call (`acts_tool`): it runs now.
    if call.allowed() {
        return Ok(Hold::Goes(call));
    }
    let Some((title, step)) = tool_step(&call.name, &call.arguments) else {
        return Ok(Hold::Goes(call));
    };
    let foreign = crate::outflow::foreign(&mut call.request, task).await?;
    // A routine whose text carries the mark is switched on only with her card, in any run.
    let marked = call.name == "lumen_routine_edit"
        && crate::routines::marked(&mut call.request, &call.arguments).await?;
    // What reaches other people waits for her in every run.
    let others = reaches_others(&mut call).await?;
    let watched = call.watched();
    let needed = builds_on(&mut call.request, &call.arguments).await?;
    if watched && !foreign && !marked && !others && needed.is_empty() {
        return Ok(Hold::Goes(call));
    }
    let spec = crate::tool_contract::get(&call.name)?;
    // A new note in the Infrastructure app's collection is the app's record, in every run: it takes effect nowhere until
    // she approves it there. Elsewhere it is a note like any other, and a run that may not write there is refused here.
    if spec["records_in"] == "infrastructure" {
        let collection = call.arguments["collection"]
            .as_str()
            .unwrap_or_default()
            .to_owned();
        crate::infrastructure_guides::note_scope(&mut call, Some(&collection), None).await?;
        if crate::infrastructure_guides::records(&mut call.request, Some(&collection), None).await?
        {
            return Ok(Hold::Goes(call));
        }
    }
    // What a run itself proposed and she has not touched since stays a proposal while it writes on it: it goes nowhere
    // without her, so this needs no permission where the run has the tool (`offered`: not where the area only reads).
    // Another run writing on it goes the way of every change. The contract says what the call's `id` names
    // (`own_proposal`).
    if spec["own_proposal"] == "mail_draft"
        && crate::inbox_draft_tool::untouched(
            &mut call.request,
            &call.arguments,
            operation,
            task,
            watched,
        )
        .await?
    {
        return Ok(Hold::Goes(call));
    }
    let mut run = false;
    let mut wait = match foreign {
        false if marked => Wait::Marked,
        false if others => Wait::Others,
        _ => Wait::Foreign,
    };
    if !watched {
        // What stays with the tool: what is no change of the contract's, and what she saved for this automation step.
        if spec["effect"] != "changes" || saved(&mut call.request, task).await? {
            return Ok(Hold::Goes(call));
        }
        // The owner's decision of 09.12.2026: her own routines and wakes add new files and folders to her Drive as they
        // are, no step and no yes, also after foreign content; the same for the transcript of a recording (10b,
        // 28.12.2026). Nobody else's run does.
        if spec["only_adds"] == true
            && needed.is_empty()
            && crate::own_computer::her_run(&mut call.request, task)
                .await?
                .1
        {
            return Ok(Hold::Goes(call));
        }
        // A call over several areas is judged by the strictest of them.
        let areas = held_areas(spec, Some(&call.arguments));
        match strictest(&mut call.request, &areas).await? {
            Level::Read => return Err(ApiError(StatusCode::FORBIDDEN, AREA_READS)),
            Level::Confirm => wait = Wait::Level,
            Level::Unasked if foreign => {}
            Level::Unasked if others => wait = Wait::Others,
            Level::Unasked if crate::tool_contract::undo(&call.name, &call.arguments).is_none() => {
                wait = Wait::NoWayBack;
            }
            // Like pausing it: taking it back does not switch it on again.
            Level::Unasked
                if crate::trash_tool::switches_off(&mut call.request, &call.arguments).await? =>
            {
                wait = Wait::SwitchesOff;
            }
            Level::Unasked => run = true,
        }
    }
    if !needed.is_empty() && (run || watched && !foreign && !marked && !others) {
        wait = Wait::Depends;
        run = false;
    }
    // What the tool itself refuses, holding it does not allow: the rule of conversations others read.
    call.check_step_workflow(db).await?;
    let mut step = crate::calendar_tool::seen(db, &mut call, operation, step).await?;
    // Her yes runs with the rights of the run's device, so the same call of two runs can reach others in one and not
    // in the other: only what reaches as far is the same change (`same_proposal`).
    if others {
        step["others"] = json!(true);
    }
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
    if !run
        && let Some((known, elsewhere)) =
            same_proposal(&mut call.request, turn, &input.step).await?
    {
        if !elsewhere {
            join_cards(&mut call.request, known, turn, &needed).await?;
        }
        let goes_on = crate::wake::goes_on(&mut call.request, turn).await?;
        // No mark on the receipt: nothing was made, and an answer that gets lost must not read as done.
        call.pause().await?;
        return Ok(Hold::Taken(wait.held(
            known,
            &input.step,
            elsewhere,
            goes_on,
        )));
    }
    if let Some(known) = act(&mut call.request, operation, false).await? {
        // A retry gets what the first call left, without trying or making it again.
        if run {
            call.finish().await?;
            return Ok(Hold::Taken(ran(&known)));
        }
    } else {
        // All of this runs under the same savepoint. A creation needing a place outside
        // the transaction (a copy, for example) leaves the dependent call without a verdict.
        let mut ready = false;
        let refusal = crate::tool::rehearse(&mut call, async |step| {
            for row in &needed {
                // Already being made: still a prerequisite, but never try it again or wait on its locks.
                if row["state"] == "executing" {
                    return Ok(());
                }
                let id = identity(&row["id"])?;
                let name = row["step"]["tool"].as_str().ok_or_else(invalid)?;
                let original = std::mem::replace(&mut step.name, name.to_owned());
                let arguments =
                    std::mem::replace(&mut step.arguments, row["step"]["arguments"].clone());
                let made =
                    Box::pin(crate::tool::in_transaction(db, step, Some(id), None, None)).await;
                step.name = original;
                step.arguments = arguments;
                if made?.is_none() {
                    return Ok(());
                }
            }
            ready = !needed.is_empty();
            prepare(db, step).await.map(|_| ())
        })
        .await?;
        if let Some(reason) = refusal
            && (ready || run || !has_waiting_step(&mut call.request, turn).await?)
        {
            return Err(reason);
        }
        // Locked before it is stored as being made (`tidy`).
        let working = if run {
            Some(db.step_lock(operation).await?.ok_or_else(invalid)?)
        } else {
            None
        };
        propose(
            &mut call.request,
            operation,
            turn,
            ("tool", area),
            &input,
            !run,
        )
        .await?;
        if let Some(working) = working {
            remember(&mut call.request, operation).await?;
            let actor = call.request.session.id;
            // The step is stored as being made: what it comes to is its own to say.
            call.note(json!({"stands":false,"left":true})).await?;
            call.into_request().commit().await?;
            let who = crate::acts_house::Principal::Actor(actor);
            // The tool runs as itself with nothing of this call held: it may sign in at a mail server.
            let row = crate::acts_tool::run(db, who, operation, working).await?;
            // As `finish`: a run that has ended meanwhile is told so.
            let mut after = db.mcp_actor(actor).await?;
            crate::access::leased(&mut after, task).await?;
            after.commit().await?;
            return Ok(Hold::Taken(ran(&row)));
        }
        join_cards(&mut call.request, operation, turn, &needed).await?;
    }
    let goes_on = crate::wake::goes_on(&mut call.request, turn).await?;
    // All this commit does is ask her, also for a tool that goes elsewhere.
    call.note(json!({"asked":true})).await?;
    call.finish().await?;
    Ok(Hold::Taken(wait.held(
        operation,
        &input.step,
        false,
        goes_on,
    )))
}

/// `step`, which waits on the turn `turn`, builds on `needed`. It can be allowed no longer than those of them that
/// still wait, and they stand on one card with it, so that one yes takes them through together: a card of an ended turn
/// of this conversation that holds one of them comes over, whole, to the turn that asks now.
async fn join_cards(
    tx: &mut RequestTransaction,
    step: Uuid,
    turn: Uuid,
    needed: &[Value],
) -> Result<(), ApiError> {
    if needed.is_empty() {
        return Ok(());
    }
    let ids = needed
        .iter()
        .map(|row| identity(&row["id"]))
        .collect::<Result<Vec<_>, _>>()?;
    sqlx::query("UPDATE acts SET expires=least(expires,(SELECT min(expires) FROM acts WHERE user_id=lumen_uid() AND id=ANY($1) AND state='proposed')) WHERE user_id=lumen_uid() AND id=$2 AND state='proposed'")
        .bind(&ids)
        .bind(step)
        .execute(tx.connection())
        .await?;
    // A card stays where it is and waits as a card of its own when moving it would change more than where it stands:
    // her yes runs with what the run of a step may (`confirmation_authority`), so only a run that may as much takes it
    // over; a card she has answered in part is told by its run once the rest is answered too (`wake::allowed`); and an
    // automation waits for the steps of its own turns.
    let waiting: Vec<(Uuid, Uuid)> = sqlx::query_as(
        "SELECT a.id,a.task_id FROM acts a JOIN tasks t ON t.id=a.task_id JOIN tasks n ON n.id=$2
         WHERE a.user_id=lumen_uid() AND a.kind='tool' AND a.state='proposed' AND a.expires>clock_timestamp()
           AND a.task_id IN (SELECT task_id FROM acts WHERE user_id=lumen_uid() AND id=ANY($1) AND state='proposed')
           AND a.task_id<>n.id AND t.conversation_id=n.conversation_id AND NOT t.conversation_deleted
           AND t.state IN ('completed','failed','interrupted','paused')
           AND (t.tool_device_id,t.data_owner,t.routine_id,t.routine_revision,t.manual_run,t.initiator_id,t.engine_trace->'automation_origin')
             IS NOT DISTINCT FROM (n.tool_device_id,n.data_owner,n.routine_id,n.routine_revision,n.manual_run,n.initiator_id,n.engine_trace->'automation_origin')
           AND NOT EXISTS (SELECT 1 FROM acts o WHERE o.user_id=lumen_uid() AND o.task_id=a.task_id AND o.asked AND o.state<>'proposed')
           AND NOT EXISTS (SELECT 1 FROM code_block_runs b WHERE b.owner_id=lumen_uid()
             AND b.value->'steps' @> jsonb_build_array(jsonb_build_object('task_id',t.conversation_id)))
         ORDER BY a.created,a.id FOR UPDATE OF a",
    )
    .bind(&ids)
    .bind(turn)
    .fetch_all(tx.connection())
    .await?;
    for (id, from) in waiting {
        moved(tx, id, from, turn).await?;
    }
    Ok(())
}

/// As in `task_control::ends`, count the steps on this turn and all its parts.
async fn has_waiting_step(tx: &mut RequestTransaction, turn: Uuid) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM acts a JOIN tasks t ON t.id=a.task_id WHERE a.user_id=lumen_uid() AND a.state='proposed' AND a.expires>clock_timestamp() AND t.state<>'cancelled' AND (a.task_id=$1 OR lumen_root(a.task_id)=$1))")
        .bind(turn)
        .fetch_one(tx.connection())
        .await?)
}

/// The same change asked for twice waits once, as long as the first can still be allowed. A creation that a waiting step
/// takes away again (a whole appointment cancelled, a thing binned) is not the one asked for now.
async fn same_proposal(
    tx: &mut RequestTransaction,
    turn: Uuid,
    step: &Value,
) -> Result<Option<(Uuid, bool)>, ApiError> {
    // Two runs can ask at the same time. Serialize the lookup and insert of this person's exact step, named as the
    // lookup names it: what it was asked on (`seen`) is no part of it.
    sqlx::query(
        "SELECT pg_advisory_xact_lock(hashtextextended(lumen_uid()::text || ($1::jsonb-'seen')::text,0))",
    )
    .bind(SqlJson(step))
    .execute(tx.connection())
    .await?;
    let mut runs: Vec<Uuid> = crate::taskexec_resume::earlier_runs(tx, turn)
        .await?
        .into_iter()
        .map(|run| run.0)
        .collect();
    runs.push(turn);
    // An automation waits for its own steps. It cannot use a card left on an unrelated turn.
    let known: Option<(Uuid, Uuid, bool)> = sqlx::query_as(concat!(
        "SELECT a.id,a.task_id,t.state IN ('completed','failed','interrupted','paused')
         FROM acts a JOIN tasks t ON t.id=a.task_id
         WHERE a.user_id=lumen_uid() AND NOT t.conversation_deleted AND t.state<>'cancelled'
           AND a.kind='tool' AND a.state='proposed' AND a.step-'seen'=$2::jsonb-'seen' AND a.expires>clock_timestamp()
           AND (a.task_id=$3 OR t.routine_id IS NULL OR EXISTS(",
           crate::access::current_routine!("t.routine_id", "t.manual_run", "t.routine_revision"),
           "))
           AND (a.task_id=ANY($1) OR NOT EXISTS (
             SELECT 1 FROM code_block_runs b WHERE b.owner_id=lumen_uid() AND b.state='running'
             AND b.value->'steps'->b.cursor->>'task_id'=(SELECT conversation_id::text FROM tasks WHERE id=$3)))
           AND NOT EXISTS (SELECT 1 FROM acts g WHERE g.user_id=lumen_uid() AND g.state='proposed' AND g.expires>clock_timestamp()
             AND (g.step->>'tool'='lumen_inbox_calendar_edit' AND g.step->'arguments'->'change'->>'occurrence' IS NULL
                 AND g.step->'arguments'->'change' @> jsonb_build_object('cancel',true,'event',jsonb_build_object('id',a.id))
               OR g.step->>'tool'='lumen_trash'
                 AND g.step->'arguments' @> jsonb_build_object('action','trash','items',jsonb_build_array(jsonb_build_object('id',a.id)))))
         ORDER BY a.task_id=$3 DESC,a.task_id=ANY($1) DESC,a.created,a.id LIMIT 1 FOR UPDATE OF a"
    ))
    .bind(&runs)
    .bind(SqlJson(step))
    .bind(turn)
    .fetch_optional(tx.connection())
    .await?;
    if let Some((known, stood, ended)) = known {
        // The step stands on the run that asks last, so that this one says that something waits; a run still at work
        // keeps its own.
        let elsewhere = !runs.contains(&stood);
        if !elsewhere && ended && stood != turn {
            moved(tx, known, stood, turn).await?;
        }
        return Ok(Some((known, elsewhere)));
    }
    Ok(None)
}

/// A step that still waits goes over from the ended run `from` to `to`, which asked for the same change again or for
/// one that builds on it: its notice and what the two runs say of their waiting steps go with it.
async fn moved(
    tx: &mut RequestTransaction,
    id: Uuid,
    from: Uuid,
    to: Uuid,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE acts SET task_id=$1 WHERE id=$2 AND state='proposed'")
        .bind(to)
        .bind(id)
        .execute(tx.connection())
        .await?;
    let row = act(tx, id, true).await?.ok_or_else(invalid)?;
    notify(tx, &row).await?;
    let prefs = delivery::settings(tx).await?;
    tally(tx, from, None, &prefs).await?;
    over(tx, Some(from)).await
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
    if act(tx, id, false).await?.is_some() {
        return Ok(());
    }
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
    let turns: Vec<Option<Uuid>> = sqlx::query_scalar("UPDATE acts SET state='declined',decided=now() WHERE user_id=lumen_uid() AND kind='quiet' AND state='proposed' AND step->>'wake'=$1 RETURNING task_id")
        .bind(wake.to_string())
        .fetch_all(tx.connection())
        .await?;
    for turn in turns {
        over(tx, turn).await?;
    }
    Ok(())
}

/// The end of a wake ends its quiet time, and withdraws one she has not allowed yet.
pub(crate) async fn lift(tx: &mut RequestTransaction, wake: Uuid) -> Result<(), ApiError> {
    let turns: Vec<Option<Uuid>> = sqlx::query_scalar("UPDATE acts SET state=CASE state WHEN 'done' THEN 'undone' ELSE 'declined' END,decided=coalesce(decided,now()),undone=CASE state WHEN 'done' THEN now() END WHERE user_id=lumen_uid() AND kind='quiet' AND state IN ('done','proposed') AND step->>'wake'=$1 RETURNING task_id")
        .bind(wake.to_string())
        .fetch_all(tx.connection())
        .await?;
    for turn in turns {
        over(tx, turn).await?;
    }
    Ok(())
}

fn told(row: &Value) -> Value {
    // The error of a done step names to her what did not work. The model has `result.failed`; a thing this run was
    // refused does not reach it by name.
    let error = if row["state"] == "done" {
        json!("")
    } else {
        row["error"].clone()
    };
    json!({"act":row["id"],"state":row["state"],"asked":row["asked"],"error":error,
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
const COUNTED: [&str; 6] = [
    "SELECT jsonb_build_object('revision',revision,'title',title,'notes',notes,'archived',archived) FROM project_collections WHERE id=$1::text::uuid",
    "SELECT jsonb_build_object('revision',revision) FROM inbox_message_states WHERE id=$1::text::uuid",
    "SELECT jsonb_build_object('revision',revision) FROM inbox_tasks WHERE id=$1::text::uuid",
    "SELECT jsonb_build_object('revision',revision) FROM mail_drafts WHERE id=$1::text::uuid",
    "SELECT jsonb_build_object('revision',revision) FROM household WHERE id=$1::text::uuid",
    "SELECT jsonb_build_object('revision',revision) FROM inbox_calendar_events WHERE id=$1::text::uuid",
];

/// The revision a project, a mail, a task, a mail draft, a household entry or an appointment (by its id) stands at.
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
        None => crate::outflow::stamp_foreign(tx.connection(), true).await?,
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

/// What a step that went through only in part did not do, one line each. A tool that does several things in one call names
/// those that did not work in `failed`, each with its `reason`; their names are the step's (`remember`).
fn not_done(row: &Value) -> Option<String> {
    let mut lines: Vec<String> = row["result"]["failed"]
        .as_array()?
        .iter()
        .filter_map(|item| {
            let reason = item["reason"].as_str()?;
            let name = item["id"]
                .as_str()
                .and_then(|id| row["names"][id].as_str())
                .map(|name| name.split_whitespace().collect::<Vec<_>>().join(" "))
                .filter(|name| !name.is_empty());
            Some(match name {
                Some(name) => format!("„{name}“: {reason}"),
                None => reason.to_owned(),
            })
        })
        .collect();
    (!lines.is_empty()).then(|| {
        lines.insert(0, "Nicht gelungen:".to_owned());
        lines.join("\n")
    })
}

/// The reason of a step Lumen took back itself before she answered (`withdraw_step`): it reads as declined, but nobody
/// declined it, so her cards, the work steps and the report after her answer say that instead.
pub(crate) const WITHDRAWN: &str = "Von Lumen zurückgezogen.";
const DECLINED_PARENT: &str = "Baut auf einem abgelehnten Schritt auf.";
const UNDONE_PARENT: &str = "Baut auf einem zurückgenommenen Schritt auf.";
const FAILED_PARENT: &str = "Baut auf einem Schritt auf, der nicht gelungen ist.";

/// Close only steps that need the missing creation, including indirect uses (a folder in a folder). The steps of
/// `run` are left alone: whoever stops it has closed those itself (`stopped`).
async fn decline_dependents(
    tx: &mut RequestTransaction,
    parents: &[Value],
    state: &str,
    run: Option<Uuid>,
) -> Result<bool, ApiError> {
    let undone = state == "undone";
    let (state, reason) = match state {
        "failed" => ("failed", FAILED_PARENT),
        "undone" => ("declined", UNDONE_PARENT),
        _ => ("declined", DECLINED_PARENT),
    };
    let pending: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT id,step FROM acts WHERE user_id=lumen_uid() AND kind='tool' AND state='proposed' AND expires>clock_timestamp() AND ($1::uuid IS NULL OR task_id IS DISTINCT FROM $1) ORDER BY created,id")
        .bind(run)
        .fetch_all(tx.connection()).await?;
    let mut missing = parents
        .iter()
        .map(|parent| identity(&parent["id"]))
        .collect::<Result<HashSet<_>, _>>()?;
    // Every step's row first, in this order, and only then what takes the row of a run (`over`): whoever answers one of
    // these steps holds its row and takes that of its run afterwards.
    let mut closed = vec![];
    for (child, SqlJson(step)) in pending {
        let mut ids = HashSet::new();
        references(&step["arguments"], &mut ids);
        if ids.is_disjoint(&missing) {
            continue;
        }
        let Some(SqlJson(row)) = sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE acts SET state=$3,decided=now(),error=$2 WHERE id=$1 AND user_id=lumen_uid() AND state='proposed' AND expires>clock_timestamp() RETURNING to_jsonb(acts)")
            .bind(child).bind(reason).bind(state).fetch_optional(tx.connection()).await? else {
            continue;
        };
        if makes(&step) {
            missing.insert(child);
        }
        closed.push((child, row));
    }
    let any = !closed.is_empty();
    for (child, row) in closed {
        remember(tx, child).await?;
        notify(tx, &row).await?;
        read(tx, child).await?;
        if let Some(turn) = row["task_id"].as_str().and_then(|v| v.parse().ok()) {
            over(tx, Some(turn)).await?;
            // Undo has no separate wake of its own after commit.
            if undone
                || parents
                    .iter()
                    .all(|parent| parent["task_id"] != row["task_id"])
            {
                tx.closed.insert(turn);
            }
        }
    }
    Ok(any)
}

/// Commit the outcome and all its consequences together. Other cards can have lost
/// their last open step too: their conversations are told after the commit.
async fn commit_decision(mut tx: RequestTransaction, row: &Value) -> Result<(), ApiError> {
    if let Some(state @ ("declined" | "failed")) = row["state"].as_str()
        && makes(&row["step"])
    {
        decline_dependents(&mut tx, std::slice::from_ref(row), state, None).await?;
    }
    tx.commit().await?;
    Ok(())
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
    let mut row: SqlJson<Value> = sqlx::query_scalar("UPDATE acts SET state=$2,result=CASE WHEN $2 IN ('undone','undo_failed') THEN result ELSE $3 END,undo=coalesce($4,undo),error=$5,undone=CASE WHEN $2='undone' THEN now() ELSE undone END WHERE id=$1 RETURNING to_jsonb(acts)")
        .bind(id).bind(state).bind(SqlJson(result)).bind(undo.map(SqlJson)).bind(error)
        .fetch_one(tx.connection()).await?;
    // Stored with the step, so her card, her Mitteilung and the answer that follows her yes say it from here.
    if state == "done"
        && let Some(said) = not_done(&row.0)
    {
        sqlx::query("UPDATE acts SET error=$2 WHERE id=$1")
            .bind(id)
            .bind(&said)
            .execute(tx.connection())
            .await?;
        row.0["error"] = json!(said);
    }
    notify(tx, &row.0).await?;
    over(
        tx,
        row.0["task_id"].as_str().and_then(|turn| turn.parse().ok()),
    )
    .await?;
    Ok(row.0)
}

/// Asks again where the database answers that no connection is free or a row is taken for a moment (503). For what may
/// be asked twice, the proof of a call or the storing of an outcome; never for what reaches outside.
pub(crate) async fn again<T, F: Future<Output = Result<T, ApiError>>>(
    mut once: impl FnMut() -> F,
) -> Result<T, ApiError> {
    let mut attempt = 0;
    loop {
        match once().await {
            Err(ApiError(StatusCode::SERVICE_UNAVAILABLE, _)) if attempt < 4 => {
                attempt += 1;
                tokio::time::sleep(std::time::Duration::from_millis(100 * attempt)).await;
            }
            outcome => return outcome,
        }
    }
}

/// `settle` for work that is done outside: its outcome, in a transaction of its own, asked `again` while whoever did the
/// work still holds the step's lock.
pub(crate) async fn settle_outside(
    db: &Database,
    who: &crate::acts_house::Principal,
    id: Uuid,
    state: &str,
    result: &Value,
    undo: Option<&Value>,
    error: &str,
) -> Result<Value, ApiError> {
    again(|| async move {
        let mut tx = crate::acts_house::begin(db, who).await?;
        let row = settle(&mut tx, id, state, result, undo, error).await?;
        // What it made leads back to the message the run is about.
        if state == "done"
            && let Some(made) = undo.map(|undo| &undo["made"])
        {
            crate::chat_links::made_by_step(&mut tx, id, made).await?;
        }
        commit_decision(tx, &row).await?;
        Ok(row)
    })
    .await
}

/// The run's wait notice (`task-approval`) is done once no step of it is open and, where the run waits itself (for work, a
/// request of a service, a plan), no request of it either. Where the run no longer waits itself but a step still does, the
/// notice speaks of the step. Every way a step leaves `proposed` comes here, and so does the claim of a run (`taskexec::execute`):
/// whatever it waited for itself, a run that goes on was let go. What ends a run or a step without coming here is brought
/// here by the clock (`tidy`). The task's row is locked
/// first (after the step's), so two decisions, or one beside the run's end, see each other; a running call holds a key
/// lock on it, which this one does not collide with. Where the row cannot be had, the notice stays as it is: it never
/// undoes what was decided, nor the outcome of a step that is already made.
pub(crate) async fn over(tx: &mut RequestTransaction, turn: Option<Uuid>) -> Result<(), ApiError> {
    let Some(turn) = turn else { return Ok(()) };
    sqlx::query("SAVEPOINT wait_notice")
        .execute(tx.connection())
        .await?;
    let told = async {
        let itself: Option<bool> = sqlx::query_scalar(
            "SELECT state='waiting_approval' FROM tasks WHERE id=$1 FOR NO KEY UPDATE",
        )
        .bind(turn)
        .fetch_optional(tx.connection())
        .await?;
        match itself {
            Some(false) if waits(tx, turn).await? => {
                crate::notification_delivery::held_approval(tx, turn).await?;
            }
            Some(false) => crate::notification_delivery::settle_approval(tx, turn).await?,
            // The run waits itself, for work or for a request: its notice stays while anything of it is open.
            Some(true) => allowed_itself(tx, turn).await?,
            None => {}
        }
        Ok::<_, ApiError>(())
    }
    .await;
    if told.is_err() {
        sqlx::query("ROLLBACK TO SAVEPOINT wait_notice")
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

/// Something of a run that waits itself was just answered (a request to a service, a plan, a held step): where nothing
/// else of that run waits for her, its wait notice is done at once, not only when the run goes on.
pub(crate) async fn allowed_itself(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<(), ApiError> {
    let open: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM service_calls WHERE task_id=$1 AND user_id=lumen_uid() AND state='pending') OR EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=$1 AND actor_id=lumen_uid() AND decision_state='pending') OR EXISTS(SELECT 1 FROM infrastructure_proposals WHERE task_id=$1 AND user_id=lumen_uid() AND state='pending' AND expires>clock_timestamp())")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    if !open && !waits(tx, task).await? {
        crate::notification_delivery::settle_approval(tx, task).await?;
    }
    Ok(())
}

async fn expire(db: &Database, user: Uuid, turn: Uuid) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    let marked = sqlx::query(
        "UPDATE acts SET decided=expires WHERE user_id=lumen_uid() AND task_id=$1
             AND kind='tool' AND asked AND state='proposed' AND decided IS NULL
             AND expires BETWEEN now()-interval '1 day' AND now()",
    )
    .bind(turn)
    .execute(tx.connection())
    .await?;
    if marked.rows_affected() > 0 {
        crate::wake::allowed(&mut tx, turn, db.origin(), crate::wake::Answer::Clock).await?;
    }
    tx.commit().await?;
    Ok(())
}

/// The clock's part (`service_calls::lapse`): what waits for her and what her Mitteilungen say agree, whoever ended a
/// run or a step and however, so that none of those ways has to think of them.
pub(crate) async fn tidy(db: &Database) -> Result<(), ApiError> {
    let mut tx = db.worker_transaction().await?;
    // What a stopped run had prepared can never be made (`access::tool::step_call` takes no step of a cancelled run),
    // however it was stopped: it reads as declined.
    sqlx::query("UPDATE acts a SET state='declined',decided=now() FROM tasks t WHERE t.id=a.task_id AND t.state='cancelled' AND a.state='proposed'")
        .execute(&mut *tx)
        .await?;
    // The notice may already have been dismissed. Claim the actual steps, one transaction
    // per turn, and do not bring back old cards on the first tick after an update.
    let expired: Vec<(Uuid,Uuid)> = sqlx::query_as(
        "SELECT DISTINCT a.user_id,a.task_id FROM acts a JOIN users u ON u.id=a.user_id
         WHERE u.active AND a.task_id IS NOT NULL AND a.kind='tool' AND a.asked
           AND a.state='proposed' AND a.decided IS NULL AND a.expires BETWEEN now()-interval '1 day' AND now()")
        .fetch_all(&mut *tx).await?;
    // A step is stored as being made or taken back only under its lock (`Database::step_lock`). A lock lost with its
    // connection leaves a step at work bare, so none is closed before the longest any may take, and a minute more.
    let margin = (crate::acts_tool::WAIT + std::time::Duration::from_secs(60)).as_secs_f64();
    let left: Vec<(Uuid, Uuid)> = sqlx::query_as("SELECT a.id,a.user_id FROM acts a JOIN users u ON u.id=a.user_id WHERE u.active AND a.state IN ('executing','undoing') AND coalesce(a.decided,a.created)<now()-make_interval(secs=>$1) ORDER BY a.created LIMIT 100")
        .bind(margin)
        .fetch_all(&mut *tx)
        .await?;
    // A step's own notice that still says it waits: it ran out of time, gave way to one asked anew or ended with its wake.
    // The step is looked up by the id in the notice's key (`act:<id>`, `notify`), so only open notices are read; a large
    // backlog goes in portions, each inside the database's time for one statement.
    sqlx::query("WITH due AS (SELECT n.id FROM notifications n JOIN acts a ON a.id=CASE WHEN starts_with(n.source_key,'act:') THEN substr(n.source_key,5)::uuid END AND a.user_id=n.user_id WHERE n.kind='decision' AND NOT n.resolved AND (a.state<>'proposed' OR a.expires<=clock_timestamp()) LIMIT 1000 FOR UPDATE OF n SKIP LOCKED) UPDATE notifications n SET resolved=true,attention=false,push_pending=false FROM due WHERE n.id=due.id")
        .execute(&mut *tx)
        .await?;
    // The Mitteilung that counts a run's waiting steps (`tally`): done once none of them is open.
    sqlx::query("UPDATE notifications n SET resolved=true,attention=false,push_pending=false WHERE n.kind='decision' AND NOT n.resolved AND starts_with(n.source_key,'acts:') AND NOT EXISTS(SELECT 1 FROM acts a WHERE a.user_id=n.user_id AND a.task_id=n.task_id AND a.state='proposed' AND a.expires>clock_timestamp())")
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    for (user, turn) in expired {
        if let Err(error) = expire(db, user, turn).await {
            eprintln!(
                "{}",
                json!({"event":"acts.expiry_failed","turn":turn,"status":error.0.as_u16(),"detail":error.1})
            );
        }
    }
    for (id, user) in left {
        if let Err(error) = cut_off(db, id, user).await {
            eprintln!(
                "{}",
                json!({"event":"acts.cut_off_failed","act":id,"status":error.0.as_u16(),"detail":error.1})
            );
        }
    }
    // Run's notices that no longer hold: no step is open and the run does not wait itself, or they name what the run
    // itself waited for while only a step still waits.
    let mut tx = db.worker_transaction().await?;
    let stale: Vec<(Uuid, Uuid)> = sqlx::query_as(concat!("SELECT n.user_id,t.id FROM notifications n JOIN tasks t ON t.id=n.task_id WHERE n.kind='decision' AND NOT n.resolved AND n.source_key='task-approval:'||t.id AND t.state<>'waiting_approval' AND (NOT EXISTS(SELECT 1 FROM acts a WHERE a.user_id=n.user_id AND a.task_id=t.id AND a.state='proposed' AND a.expires>clock_timestamp()) AND NOT EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id AND c.actor_id=n.user_id AND c.decision_state='pending' AND c.decision_expires>clock_timestamp() AND ", crate::access::outlives!("$1"), ") OR n.origin->>'kind' IS DISTINCT FROM 'task' AND t.state NOT IN ('queued','running')) LIMIT 100"))
        .bind(crate::tool_contract::on_yes())
        .fetch_all(&mut *tx)
        .await?;
    tx.commit().await?;
    for (user, turn) in stale {
        let mut tx = db.worker_actor(user).await?;
        over(&mut tx, Some(turn)).await?;
        tx.commit().await?;
    }
    // A count that went out before its run was through (`tally`), and the run works no longer.
    let mut tx = db.worker_transaction().await?;
    let short: Vec<(Uuid, i64)> = sqlx::query_as("SELECT n.user_id,n.id FROM notifications n JOIN tasks t ON t.id=n.task_id WHERE NOT n.resolved AND starts_with(n.source_key,'acts:') AND jsonb_exists(n.origin,'again') AND NOT t.conversation_deleted AND (t.state NOT IN ('queued','running','pause_requested','device_running') OR t.state='queued' AND t.engine_trace#>>'{provider,state}'='waiting') LIMIT 100")
        .fetch_all(&mut *tx)
        .await?;
    tx.commit().await?;
    for (user, id) in short {
        let mut tx = db.worker_actor(user).await?;
        say_again(&mut tx, id).await?;
        tx.commit().await?;
    }
    Ok(())
}

/// A count notice once more with the number it has now, as she chose for its kind.
async fn say_again(tx: &mut RequestTransaction, id: i64) -> Result<(), ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(n) FROM notifications n WHERE id=$1 AND NOT resolved AND jsonb_exists(origin,'again') FOR UPDATE",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let Some(SqlJson(mut row)) = row else {
        return Ok(());
    };
    if let Some(origin) = row["origin"].as_object_mut() {
        origin.remove("again");
    }
    let said = |field: &str| row[field].as_str().unwrap_or_default();
    let notice = Notice {
        task_id: said("task_id").parse().ok(),
        title: said("title"),
        body: said("body"),
        kind: said("kind"),
        key: said("source_key"),
        origin: row["origin"].clone(),
        attention: row["attention"] == true,
        proactive: row["proactive"] == true,
        visible: jiff::Timestamp::now(),
    };
    let prefs = delivery::settings(tx).await?;
    delivery::publish(tx, notice, &prefs).await?;
    Ok(())
}

/// A step whose program ended while it was made or taken back: it is never made again. Whether it changed anything is
/// unclear, she is told, and the conversation goes on with that.
async fn cut_off(db: &Database, id: Uuid, user: Uuid) -> Result<(), ApiError> {
    // Held: somebody is at it, however long that takes.
    let Some(_free) = db.step_lock(id).await? else {
        return Ok(());
    };
    let mut tx = db.mcp_actor(user).await?;
    let Some(row) = act(&mut tx, id, true).await? else {
        return Ok(());
    };
    let state = match row["state"].as_str() {
        Some("executing") => "uncertain",
        Some("undoing") => "undo_failed",
        _ => return Ok(()),
    };
    settle(&mut tx, id, state, &json!({}), None, "").await?;
    tx.commit().await?;
    if state == "uncertain"
        && let Some(turn) = row["task_id"].as_str().and_then(|v| v.parse().ok())
    {
        let mut tx = db.mcp_actor(user).await?;
        crate::wake::allowed(&mut tx, turn, db.origin(), crate::wake::Answer::Person).await?;
        tx.commit().await?;
    }
    Ok(())
}

/// What an earlier turn had prepared and the one she stops took over (`join_cards`, `same_proposal`) is not what she
/// stops: it goes back, together as one card, to the latest of the turns that prepared one of them. Only for the stop of
/// one run: what ends a routine or an automation ends these steps too. The caller holds the run's row, as for `stopped`.
pub(crate) async fn hand_back(tx: &mut RequestTransaction, run: Uuid) -> Result<(), ApiError> {
    let taken: Vec<(Uuid, Uuid)> = sqlx::query_as("SELECT a.id,t.id FROM acts a JOIN assistant_tool_calls c ON c.id=a.id JOIN tasks t ON t.id=lumen_root(c.task_id) WHERE a.user_id=lumen_uid() AND a.task_id=$1 AND a.state='proposed' AND t.id<>$1 AND t.state<>'cancelled' ORDER BY t.created DESC,t.id FOR UPDATE OF a SKIP LOCKED")
        .bind(run)
        .fetch_all(tx.connection())
        .await?;
    let Some(&(_, back)) = taken.first() else {
        return Ok(());
    };
    // Neither `moved` nor `notify`: both count a run's steps under a lock that whoever answers another step of that run
    // holds while waiting for the run's row or for a row taken here. Her notice of the step only changes the run it stands
    // with; `tidy` closes the count of the stopped run.
    for (id, _) in taken {
        sqlx::query("UPDATE acts SET task_id=$1 WHERE id=$2")
            .bind(back)
            .bind(id)
            .execute(tx.connection())
            .await?;
        // A deleted conversation hides its notices, and no notice may be moved to where it is hidden (`notify`).
        // Open again where the count of the stopped run stood for it (`covered`).
        sqlx::query("UPDATE notifications SET task_id=$1,read=read AND NOT archived,resolved=false,archived=false,attention=true WHERE user_id=lumen_uid() AND source_key='act:'||$2::uuid::text AND NOT EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND conversation_deleted)")
            .bind(back)
            .bind(id)
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

/// Her stop ends what the run had prepared: nothing of it can be made any more, and it reads as declined, with its
/// notice. A step of the run that somebody is just answering is left to that answer, and the count of the waiting ones to
/// the clock (`tidy`, which also declines the steps of a run that ended as cancelled in another way): the caller holds the
/// run's row, which whoever answers a step or counts them takes after theirs (`over`), so it waits for neither. The steps
/// elsewhere that build on these it does wait for, before it takes the row of another run (`decline_dependents`).
pub async fn stopped(tx: &mut RequestTransaction, run: Uuid) -> Result<(), ApiError> {
    let ended: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "WITH open AS (SELECT id FROM acts WHERE user_id=lumen_uid() AND task_id=$1 AND state='proposed' FOR UPDATE SKIP LOCKED),
         ended AS (UPDATE acts a SET state='declined',decided=now() FROM open WHERE a.id=open.id RETURNING a.*),
         resolved AS (UPDATE notifications SET resolved=true,attention=false,push_pending=false WHERE user_id=lumen_uid()
           AND kind='decision' AND NOT resolved AND source_key IN (SELECT 'act:'||id::text FROM ended))
         SELECT to_jsonb(ended) FROM ended WHERE kind='tool'")
        .bind(run)
        .fetch_all(tx.connection())
        .await?;
    // A stop closes other cards' dependent steps too. A chat whose last open step that was goes on as after her
    // „Nicht jetzt“; nothing is woken in the conversation she stopped.
    let made: Vec<Value> = ended
        .into_iter()
        .map(|row| row.0)
        .filter(|row| makes(&row["step"]))
        .collect();
    if !made.is_empty() {
        decline_dependents(tx, &made, "declined", Some(run)).await?;
    }
    if !tx.closed.is_empty() {
        let here: Vec<Uuid> = sqlx::query_scalar("SELECT t.id FROM tasks t JOIN tasks s ON s.conversation_id=t.conversation_id WHERE s.id=$1")
            .bind(run)
            .fetch_all(tx.connection())
            .await?;
        tx.closed.retain(|turn| !here.contains(turn));
    }
    crate::infrastructure_changes::run_stopped(tx, run).await
}

/// Whether something the turn prepared still waits for her Erlaubnis: a step it holds (as the lists count it,
/// `task_read`), or a message of a run that ended badly (`outlives!`).
pub(crate) async fn waits(tx: &mut RequestTransaction, turn: Uuid) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar(concat!("SELECT EXISTS(SELECT 1 FROM acts WHERE user_id=lumen_uid() AND task_id=$1 AND state='proposed' AND expires>clock_timestamp()) OR EXISTS(SELECT 1 FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE c.task_id=$1 AND c.actor_id=lumen_uid() AND c.decision_state='pending' AND c.decision_expires>clock_timestamp() AND ", crate::access::outlives!("$2"), ")"))
        .bind(turn)
        .bind(crate::tool_contract::on_yes())
        .fetch_one(tx.connection())
        .await?)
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
    // A done step with an error went through only in part (`not_done`): a problem, and its step says what did not.
    let whole = row["error"].as_str().unwrap_or_default().is_empty();
    let (kind, title, body) = match row["state"].as_str().ok_or_else(invalid)? {
        "proposed" => (
            "decision",
            title.to_owned(),
            "Lumen schlägt das vor und wartet auf deine Erlaubnis.",
        ),
        "done" if !whole => (
            "problem",
            title.to_owned(),
            "Nur zum Teil erledigt. Was nicht gelungen ist, steht beim Schritt.",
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
            if !whole {
                row["error"].as_str().unwrap_or_default()
            } else if crate::trash_tool::puts_away_automation(&row["step"]["arguments"]) {
                "Zurückgeholt. Eine Automation bleibt dabei ausgeschaltet."
            } else {
                "Der alte Stand ist wiederhergestellt."
            },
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
    let task = row["task_id"].as_str().and_then(|v| v.parse::<Uuid>().ok());
    let prefs = delivery::settings(tx).await?;
    let id = identity(&row["id"])?;
    let notice = Notice {
        task_id: task,
        title: &title,
        body,
        kind,
        key: &format!("act:{id}"),
        origin: json!({"kind":"act","id":id,"area":row["area"],"state":row["state"],"asked":asked,"why":row["why"]}),
        attention: kind == "decision",
        proactive: true,
        visible: jiff::Timestamp::now(),
    };
    let Some(task) = task else {
        delivery::publish(tx, notice, &prefs).await?;
        return Ok(());
    };
    // A run may take hundreds of steps: its first rings on its own, every later one stays in Lumen, and one Mitteilung
    // says how many there are (`tally`).
    let later: bool = sqlx::query_scalar(
        "SELECT id<>$2 FROM acts WHERE user_id=lumen_uid() AND task_id=$1 ORDER BY created,id LIMIT 1",
    )
    .bind(task)
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .unwrap_or(false);
    // What waits in a run she asked from her phone or browser is said once, by the run's own notice
    // (`notification_delivery::devices`): neither the step nor the count rings.
    let said = kind == "decision" && delivery::from_device(tx, task).await?;
    if later || said {
        delivery::publish_as(tx, notice, &prefs, delivery::Mode::Inbox).await?;
    } else {
        delivery::publish(tx, notice, &prefs).await?;
    }
    // What the person herself answered needs no count: her card says it, and after her yes so does the run's report.
    let counted = match row["state"].as_str() {
        Some("proposed") => Some(0),
        Some("done") if !asked && whole => Some(1),
        Some("done" | "failed" | "uncertain" | "undo_failed") if !asked => Some(2),
        _ => None,
    };
    let rings = counted.filter(|_| later && !said);
    tally(tx, task, rings, &prefs).await
}

/// The waiting steps of `task` have one Mitteilung that speaks for them, the run's count (`tally`) or its wait notice
/// (`taskexec`): their own are done with, and none of them rings any more (`news` still names each). One that somebody is
/// just answering is left to that answer. Says whether one of their own was still open.
pub(crate) async fn covered(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    let closed = sqlx::query("UPDATE notifications SET resolved=true,archived=true,read=true,attention=false,push_pending=false WHERE id IN (SELECT id FROM notifications WHERE user_id=lumen_uid() AND kind='decision' AND NOT resolved AND source_key IN (SELECT 'act:'||id::text FROM acts WHERE user_id=lumen_uid() AND task_id=$1 AND state='proposed') FOR UPDATE SKIP LOCKED)")
        .bind(task)
        .execute(tx.connection())
        .await?;
    Ok(closed.rows_affected() > 0)
}

/// `covered` for the run's wait notice. Said again in the same words that one stays as she left it (`renewed!` in
/// `notification_delivery`): where it comes to speak for a step she has not heard of, it is new again, without a ring.
pub(crate) async fn covered_by_wait(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<(), ApiError> {
    if covered(tx, task).await? {
        sqlx::query("UPDATE notifications SET read=false,archived=false WHERE user_id=lumen_uid() AND source_key='task-approval:'||$1::uuid::text AND NOT resolved")
            .bind(task)
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

/// The Mitteilungen that count a run's steps, one each for what waits for her, what was done without asking and what did
/// not work there. `rings` (the place in that list): a later step of that kind has come, and her devices may hear of the
/// count, a minute after the last such step, as she chose for Mitteilungen of its kind. Otherwise only the words of a
/// count that stands are kept true, and one that counts nothing is done. What waits is one card, so its count stands for
/// the steps' own Mitteilungen (`covered`) and the card rings once; the other counts, gone out already, are said once
/// more when the run stops working (`tidy`).
async fn tally(
    tx: &mut RequestTransaction,
    task: Uuid,
    rings: Option<usize>,
    prefs: &delivery::Delivery,
) -> Result<(), ApiError> {
    // Parts of one run store steps at once: one counts after the other, so the count left standing is the true one.
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("acts:{task}"))
        .execute(tx.connection())
        .await?;
    let counts: (i64, i64, i64) = sqlx::query_as("SELECT count(*) FILTER (WHERE state='proposed' AND expires>clock_timestamp()),count(*) FILTER (WHERE state='done' AND error='' AND NOT asked),count(*) FILTER (WHERE (state IN ('failed','uncertain','undo_failed') OR state='done' AND error<>'') AND NOT asked) FROM acts WHERE user_id=lumen_uid() AND task_id=$1")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    let kinds = [
        (
            "decision",
            counts.0,
            "1 Änderung wartet auf deine Erlaubnis",
            "{0} Änderungen warten auf deine Erlaubnis",
            "Lumen schlägt das vor und wartet auf deine Erlaubnis.",
        ),
        (
            "result",
            counts.1,
            "1 Änderung ohne Rückfrage erledigt",
            "{0} Änderungen ohne Rückfrage erledigt",
            "Ohne Rückfrage erledigt. Zurücknehmen stellt den alten Stand wieder her.",
        ),
        (
            "problem",
            counts.2,
            "Bei 1 Änderung gab es ein Problem",
            "{0} Änderungen mit Problemen",
            "Lumen versucht es nicht noch einmal. Was nicht gelungen ist, steht beim Lauf.",
        ),
    ];
    for (place, (kind, count, one, many, body)) in kinds.into_iter().enumerate() {
        let key = format!("acts:{task}:{kind}");
        let title = if count == 1 {
            one.to_owned()
        } else {
            many.replace("{0}", &count.to_string())
        };
        let rings = rings == Some(place);
        let waiting = kind == "decision";
        let open: Option<i64> = sqlx::query_scalar(
            "SELECT id FROM notifications WHERE user_id=lumen_uid() AND source_key=$1 AND NOT resolved",
        )
        .bind(&key)
        .fetch_optional(tx.connection())
        .await?;
        // Also where no later step said so: a step moved over from an earlier turn (`moved`) makes a card of two. In a run
        // she asked from a device, the run's own wait notice is that one.
        let due = rings
            || waiting && count > 1 && open.is_none() && !delivery::from_device(tx, task).await?;
        let shown = match open {
            Some(id) if count == 0 => {
                sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false WHERE id=$1")
                    .bind(id)
                    .execute(tx.connection())
                    .await?;
                continue;
            }
            Some(id) => {
                sqlx::query("UPDATE notifications SET title=$2,updated=clock_timestamp() WHERE id=$1 AND title<>$2")
                    .bind(id)
                    .bind(&title)
                    .execute(tx.connection())
                    .await?;
                id
            }
            None if due && count > 0 => {
                let notice = Notice {
                    task_id: Some(task),
                    title: &title,
                    body,
                    kind,
                    key: &key,
                    origin: json!({"kind":"task","id":task}),
                    attention: kind == "decision",
                    proactive: true,
                    visible: jiff::Timestamp::now(),
                };
                // The first step's own Mitteilung has gone out already: the card has rung.
                let rang: bool = waiting && sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM notifications n JOIN acts a ON a.user_id=n.user_id AND n.source_key='act:'||a.id::text WHERE n.user_id=lumen_uid() AND a.task_id=$1 AND a.state='proposed' AND a.expires>clock_timestamp() AND n.push_mode<>'inbox' AND NOT n.push_pending)")
                    .bind(task)
                    .fetch_one(tx.connection())
                    .await?;
                if rang {
                    delivery::publish_as(tx, notice, prefs, delivery::Mode::Inbox).await?
                } else {
                    delivery::publish(tx, notice, prefs).await?
                }
            }
            None => continue,
        };
        if waiting {
            covered(tx, task).await?;
        }
        if rings {
            sqlx::query("UPDATE notifications SET push_after=greatest(push_after,clock_timestamp()+interval '1 minute') WHERE id=$1 AND push_pending AND push_mode='immediate'")
                .bind(shown)
                .execute(tx.connection())
                .await?;
            // The card grew: unread again, without a ring. Another count has gone out already, with an earlier number.
            sqlx::query(if waiting {
                "UPDATE notifications SET read=false,archived=false WHERE id=$1"
            } else {
                "UPDATE notifications SET origin=coalesce(origin,'{}')||'{\"again\":true}' WHERE id=$1 AND NOT push_pending AND push_mode<>'inbox'"
            })
            .bind(shown)
            .execute(tx.connection())
            .await?;
        }
    }
    Ok(())
}

/// How many of the newest steps a list holds when the page does not ask for more.
const PAGE: i64 = 50;

#[derive(Deserialize)]
pub struct Page {
    limit: Option<i64>,
    /// Runs, their ids joined by commas: every step of theirs, however many (the card of a run, the lines in a chat).
    tasks: Option<String>,
}

/// What the person sees of their steps: newest first, with the exact step. The newest `limit` (a page of fifty, and as
/// many more as the page asks for: the list has no ceiling), and every step that still waits for her yes besides:
/// however many newer ones came after it, it can be seen and decided. With `tasks` every step of those runs.
/// A step of a run that was stopped is never offered (`can_decide`): no yes of hers could make it.
pub async fn list(
    State(db): State<Database>,
    Query(page): Query<Page>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tasks: Option<Vec<Uuid>> = page
        .tasks
        .map(|ids| {
            ids.split(',')
                .map(str::parse::<Uuid>)
                .collect::<Result<Vec<_>, _>>()
        })
        .transpose()
        .map_err(|_| invalid())?;
    let limit = match tasks {
        Some(_) => i64::MAX,
        None => page.limit.unwrap_or(PAGE).max(1),
    };
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(a)-'undo'-'user_id'-'place'||jsonb_build_object('can_undo',a.state='done' AND (a.kind='quiet' OR jsonb_exists(a.undo,'op')),'can_decide',a.state='proposed' AND a.expires>now() AND a.kind IN ('tool','quiet') AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.id=a.task_id AND t.state='cancelled'),'expired',a.state='proposed' AND a.expires<=now(),'withdrawn',a.state='declined' AND a.error=$3) FROM (SELECT *,row_number() OVER (ORDER BY (kind='quiet' AND state='done' AND (step->>'until')::timestamptz>now()) DESC,created DESC,id) AS place FROM acts WHERE user_id=lumen_uid() AND ($2::uuid[] IS NULL OR task_id=ANY($2))) a WHERE place<=$1 OR (state='proposed' AND expires>now()) ORDER BY place")
        .bind(limit)
        .bind(tasks)
        .bind(WITHDRAWN)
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
    // The control of automation runs also takes a step back and stops a task.
    if row["step"]["tool"] == "lumen_code_control" && !row["step"]["arguments"]["step"].is_null() {
        return Some("Schritt zurücknehmen".into());
    }
    if row["step"]["tool"] == "lumen_code_control" && !row["step"]["arguments"]["task"].is_null() {
        return Some("Auftrag stoppen".into());
    }
    // Saving a new version also brings an earlier one back.
    if row["step"]["tool"] == "lumen_drive_update" && !row["step"]["arguments"]["version"].is_null()
    {
        return Some("Frühere Fassung zurückholen".into());
    }
    // The one tool changes files, folders and photo albums: a card about an album says so.
    if row["step"]["tool"] == "lumen_drive_edit" && row["step"]["arguments"]["kind"] == "album" {
        return Some("Fotoalbum ändern".into());
    }
    (row["step"]["kind"] == "tool")
        .then(|| row["step"]["tool"].as_str())
        .flatten()
        .and_then(crate::tool_contract::named)
}

/// What a step is about, as its card heads it: the title or name of its call, else the stored name of what it points at.
fn subject(row: &Value) -> Option<String> {
    let call = &row["step"]["arguments"];
    // A tool that takes the whole thing as one `entry`, or what changes as `change.event`, names it inside.
    let call = [&call["entry"], &call["change"]["event"]]
        .into_iter()
        .find(|inner| inner.is_object())
        .unwrap_or(call);
    ["title", "name"]
        .iter()
        .find_map(|key| call[*key].as_str().filter(|value| !value.trim().is_empty()))
        .or_else(|| {
            ["resource_id", "message_id", "id", "project_id", "task"]
                .iter()
                .find_map(|key| row["names"][call[*key].as_str()?].as_str())
        })
        .or_else(|| row["names"]["appointment"]["before"]["title"].as_str())
        .map(str::to_owned)
        // A call over several things (`items`, the bin) is about all of them.
        .or_else(|| {
            let names: Vec<&str> = (call["items"].as_array()?.iter())
                .filter_map(|item| row["names"][item["id"].as_str()?].as_str())
                .collect();
            (!names.is_empty()).then(|| names.join(", "))
        })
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
    // What a switch-on leaves as stored stands on the card too, and is named like what the call says: the lookups read
    // each step with it.
    let mut stays = Vec::with_capacity(rows.len());
    let mut seen = Vec::with_capacity(rows.len());
    for row in rows.iter() {
        let stored = crate::routines::switched_on(tx, &row["step"]["arguments"]).await?;
        let mut full = row.clone();
        for (key, value) in stored.iter().flat_map(|stored| &stored.1) {
            full["step"]["arguments"][key] = value.clone();
        }
        stays.push(stored);
        seen.push(full);
    }
    let keys = |row: &Value| -> Vec<(String, Uuid)> {
        // A held change holds the fields of its call one level down; in the files area its `id` is a file.
        let step = &row["step"]["arguments"];
        // What is put into a project: the call of the tool says `kind`.
        let resource = step["kind"].as_str().unwrap_or_default();
        let file = if row["area"] == "files" { "id" } else { "" };
        // In the area of the tasks it is a task or a routine, in the area of the mail a mail draft.
        let task = if row["area"] == "tasks" { "id" } else { "" };
        let draft = if row["area"] == "mail" { "id" } else { "" };
        // The files a change of a draft adds, each by what it comes from: a file, or the mail it is attached to.
        let added = step["attachments"]
            .as_array()
            .map_or(&[][..], Vec::as_slice);
        // The photos of an album change.
        let photos = step["files"].as_array().map_or(&[][..], Vec::as_slice);
        // The sources of a PDF export are files; a contact is named by its own id or inside the one to be saved.
        let sources = step["plan"]["sources"]
            .as_array()
            .map_or(&[][..], Vec::as_slice);
        [
            ("project", &step["project_id"]),
            ("project_task", &step["item_id"]),
            (resource, &step["resource_id"]),
            ("mail", &step["message_id"]),
            ("mail", &step["source_id"]),
            ("file", &step[file]),
            ("routine", &step[task]),
            ("mail_account", &step["mail_account"]),
            // `lumen_drive_edit` takes a folder under the same id.
            ("folder", &step[file]),
            ("inbox_task", &step[task]),
            // A tool that takes a file by its own name for it (`lumen_media_transcribe`).
            ("file", &step["file_id"]),
            ("folder", &step["folder_id"]),
            ("folder", &step["parent_id"]),
            ("contact", &step["contact_id"]),
            ("contact", &step["contact"]["id"]),
            ("mail_draft", &step[draft]),
            ("household", &step["entry"]["id"]),
        ]
        .into_iter()
        .chain(photos.iter().map(|id| ("file", id)))
        .chain(sources.iter().map(|source| ("file", &source["id"])))
        .chain(added.iter().map(|source| ("file", &source["id"])))
        .chain(added.iter().map(|source| ("mail", &source["message_id"])))
        // The receipts of a household entry.
        .chain(
            step["entry"]["file_ids"]
                .as_array()
                .into_iter()
                .flatten()
                .map(|id| ("file", id)),
        )
        // The notes a routine reads.
        .chain(
            step["source_ids"]
                .as_array()
                .into_iter()
                .flatten()
                .map(|id| ("note", id)),
        )
        .filter_map(|(kind, id)| Some((kind.to_owned(), id.as_str()?.parse().ok()?)))
        .collect()
    };
    let all: Vec<_> = seen.iter().flat_map(keys).collect();
    let found = crate::project_sources::resolve(tx, &all).await?;
    // The things of a call over several (`items`), also those that lie in a bin.
    let items = |row: &Value| -> Vec<Uuid> {
        row["step"]["arguments"]["items"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|item| item["id"].as_str()?.parse().ok())
            .collect()
    };
    // What a call names and `found` lacks may lie in a bin: it goes by its name there, to a device that may see it.
    let several: Vec<_> = seen
        .iter()
        .flat_map(|row| {
            items(row)
                .into_iter()
                .chain(keys(row).into_iter().map(|k| k.1))
        })
        .collect();
    // A waiting creation has a name before it has a row in the project's sources.
    let mut several = crate::trash_tool::names(tx, &several).await?;
    let missing: Vec<_> = all
        .iter()
        .filter(|key| !found.contains_key(key) && !several.contains_key(&key.1))
        .map(|key| key.1)
        .collect();
    if !missing.is_empty() {
        let targets: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT id,to_jsonb(a) FROM acts a WHERE user_id=lumen_uid() AND id=ANY($1) AND kind='tool'")
            .bind(missing).fetch_all(tx.connection()).await?;
        for (id, SqlJson(target)) in targets {
            if makes(&target["step"])
                && let Some(name) = subject(&target)
            {
                several.insert(id, name);
            }
        }
    }
    let grants = tx.project_resource_grants().await?;
    let phone = tx.session.device.phone_like();
    let sees = |kind: &str| {
        grants.as_ref().is_none_or(|granted| {
            let has = |area: &str| granted.iter().any(|g| g == area);
            match kind {
                "file" | "folder" => has("drive") && (!phone || has("photos")),
                "inbox_task" | "mail_draft" => has("inbox"),
                "project" | "project_task" => has("projects"),
                "note" => has("notes"),
                "chat" => has("chat"),
                "household" => has("household"),
                "event" => has("inbox"),
                "task" => has("tasks"),
                "service" => has("services"),
                _ => false,
            }
        })
    };
    // The files a change takes out of a draft have their names in the draft's own list, also once they are out.
    let out = |row: &Value| -> Vec<Uuid> {
        (row["step"]["arguments"]["remove_attachments"].as_array())
            .into_iter()
            .flatten()
            .filter_map(|id| id.as_str()?.parse().ok())
            .collect()
    };
    let gone: Vec<Uuid> = rows.iter().flat_map(out).collect();
    let gone: std::collections::HashMap<Uuid, String> = if gone.is_empty() || !sees("mail_draft") {
        Default::default()
    } else {
        sqlx::query_as("SELECT id,name FROM inbox_draft_attachments WHERE id=ANY($1)")
            .bind(&gone)
            .fetch_all(tx.connection())
            .await?
            .into_iter()
            .collect()
    };
    // The chat a call names, or a chat one of the files it adds lies in.
    let talks = |row: &Value| -> Vec<String> {
        let step = &row["step"]["arguments"];
        let added = step["attachments"].as_array().into_iter().flatten();
        std::iter::once(&step["chat_id"])
            .chain(added.map(|source| &source["chat"]))
            .filter_map(|id| id.as_str().map(str::to_owned))
            .collect()
    };
    // A chat is called by its group's name or the other person's, to a device that may see chats (as `resolve` asks).
    let chats = sees("chat") && seen.iter().any(|row| !talks(row).is_empty());
    let people: std::collections::HashMap<Uuid, String> = match chats {
        true => tx.chat_directory().await?.into_iter().collect(),
        false => Default::default(),
    };
    // The services a routine is handed, by their names.
    let handed: Vec<Uuid> = seen
        .iter()
        .flat_map(|row| {
            row["step"]["arguments"]["service_refs"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|id| id.as_str()?.parse().ok())
        })
        .collect();
    let services: Vec<(Uuid, String)> = if handed.is_empty() || !sees("service") {
        vec![]
    } else {
        sqlx::query_as(
            "SELECT id,title FROM service_access WHERE id=ANY($1) AND user_id=lumen_uid()",
        )
        .bind(handed)
        .fetch_all(tx.connection())
        .await?
    };
    for ((row, full), stays) in rows.iter_mut().zip(&seen).zip(stays) {
        let stored = row["names"].take();
        let mut names: Map<String, Value> = keys(full)
            .into_iter()
            .filter_map(|key| {
                let Some(card) = found.get(&key) else {
                    let name = several.get(&key.1).filter(|_| sees(&key.0))?;
                    return Some((key.1.to_string(), json!(name)));
                };
                let title = card["title"].as_str()?;
                let name = match card["sender"].as_str() {
                    Some(sender) => format!("{title} ({sender})"),
                    None => title.to_owned(),
                };
                Some((key.1.to_string(), json!(name)))
            })
            .collect();
        names.extend(
            items(row)
                .into_iter()
                .filter_map(|id| Some((id.to_string(), json!(several.get(&id)?)))),
        );
        names.extend(
            out(row)
                .into_iter()
                .filter_map(|id| Some((id.to_string(), json!(gone.get(&id)?)))),
        );
        for id in talks(full).into_iter().filter(|_| chats) {
            if let Ok(chat) = id.parse()
                && let Ok(name) = crate::chat::called(tx, chat, &people).await
            {
                names.insert(id, json!(name));
            }
        }
        // A file of a chat message or of a mail goes by its own name, keyed by message and place, as it will stand
        // at the draft: the card says which file goes along, not only where it lies.
        let added = row["step"]["arguments"]["attachments"].as_array();
        for source in added.into_iter().flatten() {
            let id = |key: &str| source[key].as_str().and_then(|id| id.parse::<Uuid>().ok());
            let (holder, place, name): (_, _, Option<String>) = if let Some(mail) =
                id("message_id").filter(|m| found.contains_key(&("mail".to_owned(), *m)))
            {
                let name = sqlx::query_scalar("SELECT part->>'name' FROM inbox_message_states m,jsonb_array_elements(m.metadata->'attachments') part WHERE m.id=$1 AND part->'id'=$2")
                        .bind(mail)
                        .bind(SqlJson(&source["part"]))
                        .fetch_optional(tx.connection())
                        .await?;
                (mail, &source["part"], name)
            } else if let Some(chat) = id("chat").filter(|_| chats) {
                let name = sqlx::query_scalar("SELECT file->>'name' FROM chat_messages WHERE chat_id=$1 AND seq=$2 AND withdrawn IS NULL")
                        .bind(chat)
                        .bind(source["number"].as_i64())
                        .fetch_optional(tx.connection())
                        .await?
                        .flatten();
                (chat, &source["number"], name)
            } else {
                continue;
            };
            if let Some(name) = name.and_then(|name| crate::file_upload::filename(&name).ok()) {
                names.insert(format!("{holder}:{place}"), json!(name));
            }
        }
        names.extend(
            services
                .iter()
                .map(|(id, title)| (id.to_string(), json!(title))),
        );
        // A stop of a scheduled mail says when it would have gone: once stopped, nothing else does.
        let given = &row["step"]["arguments"];
        if row["step"]["tool"] == crate::inbox_draft_tool::EDIT
            && given["action"] == "unschedule"
            && sees("mail_draft")
            && let Some(draft) = given["id"].as_str().and_then(|id| id.parse::<Uuid>().ok())
            && let Some(at) = sqlx::query_scalar::<_, Option<String>>(
                "SELECT to_jsonb(d)->>'scheduled_at' FROM mail_drafts d WHERE id=$1",
            )
            .bind(draft)
            .fetch_optional(tx.connection())
            .await?
            .flatten()
        {
            names.insert(format!("{draft}:send_at"), json!(at));
        }
        // A step to take back goes by what it was, what it is about and when it was made.
        if row["step"]["tool"] == "lumen_code_control"
            && let Some(id) = given["step"]
                .as_str()
                .and_then(|id| id.parse::<Uuid>().ok())
            && let Some(target) = act(tx, id, false).await?
        {
            let label = label_of(&target).or_else(|| target["title"].as_str().map(str::to_owned));
            names.insert(format!("{id}:undone_step"), json!(label));
            names.insert(format!("{id}:made"), target["created"].clone());
            if let Some(subject) = subject(&target) {
                names.insert(id.to_string(), json!(subject));
            }
            // Taking back what moved her meeting moves it again: the card says so, as the card of moving it did.
            if target["undo"]["moved"] == true
                && sees("event")
                && let Some(card) = crate::calendar_tool::card_back(
                    tx,
                    &target["undo"],
                    row["task_id"].as_str().and_then(|id| id.parse().ok()),
                )
                .await?
            {
                names.insert("appointment".into(), card);
            }
        }
        // A task to stop goes by its title, with what ends with it.
        if row["step"]["tool"] == "lumen_code_control"
            && sees("task")
            && let Some(id) = given["task"]
                .as_str()
                .and_then(|id| id.parse::<Uuid>().ok())
            && let Some(title) =
                sqlx::query_scalar::<_, String>("SELECT title FROM tasks WHERE id=$1")
                    .bind(id)
                    .fetch_optional(tx.connection())
                    .await?
        {
            names.insert(id.to_string(), json!(title));
            let (waiting, wakes, commands) = crate::task_control::ends(tx, id).await?;
            for (key, count) in [("waiting_cards", waiting), ("wakes", wakes)] {
                if count > 0 {
                    names.insert(format!("{id}:{key}"), json!(count.to_string()));
                }
            }
            if commands {
                names.insert(format!("{id}:computer_commands"), json!("true"));
            }
        }
        // An album goes by its title.
        if row["step"]["tool"] == "lumen_drive_edit"
            && given["kind"] == "album"
            && sees("file")
            && let Some(id) = given["id"].as_str().and_then(|id| id.parse::<Uuid>().ok())
            && let Some(title) =
                sqlx::query_scalar::<_, String>("SELECT title FROM photo_albums WHERE id=$1")
                    .bind(id)
                    .fetch_optional(tx.connection())
                    .await?
        {
            names.insert(id.to_string(), json!(title));
        }
        // An earlier version that is the file again goes by the day it was saved.
        if row["step"]["tool"] == "lumen_drive_update"
            && sees("file")
            && let Some(version) = given["version"]
                .as_str()
                .and_then(|id| id.parse::<Uuid>().ok())
            && let Some(at) = sqlx::query_scalar::<_, Option<String>>(
                "SELECT to_jsonb(f)->>'created' FROM files f WHERE id=$1",
            )
            .bind(version)
            .fetch_optional(tx.connection())
            .await?
            .flatten()
        {
            names.insert(version.to_string(), json!(at));
        }
        // A change of an appointment shows how it stands and how it is to be.
        if let Some(
            tool @ ("lumen_inbox_calendar_propose"
            | "lumen_inbox_calendar_edit"
            | "lumen_calendar_propose"),
        ) = row["step"]["tool"].as_str()
            && sees("event")
            && let Some(card) = crate::calendar_tool::card(
                tx,
                tool,
                &row["step"],
                row["task_id"].as_str().and_then(|id| id.parse().ok()),
            )
            .await?
        {
            names.insert("appointment".into(), card);
        }
        if let Some((routine, stays)) = stays {
            for (key, value) in stays {
                // A list stands as one line, by name where its parts have one.
                let value = match value {
                    Value::Array(list) => json!(
                        list.iter()
                            .filter_map(Value::as_str)
                            .map(|part| names.get(part).and_then(Value::as_str).unwrap_or(part))
                            .collect::<Vec<_>>()
                            .join(", ")
                    ),
                    value => value,
                };
                names.insert(format!("{routine}:{key}"), value);
            }
        }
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

/// The body of a request about steps, read once her session is checked.
async fn step_input(
    db: &Database,
    request: Request,
    limit: usize,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    crate::notes::input(db, request, limit, Some(Scope::Area("tasks")), "tasks").await
}

/// The person's yes or no to a step Lumen proposed. Yes takes exactly the stored step.
pub async fn decide(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    // Only reading her answer takes a work place (`notes::work_slot`): there are two for all writes, and a tool may take minutes.
    let (headers, value, _) = step_input(&db, request, 1024).await?;
    let body: Decision = serde_json::from_value(value).map_err(|_| invalid())?;
    // Her answer is hers, not the connection's (`telemetry::owned_writes`): a page that is closed, reloaded or put to sleep
    // (a locked phone) in the middle neither leaves a step `executing` nor a step whose conversation never hears of it.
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
/// the rest stays on the card, as when the page sent one request after the other. Like `decide` it holds no work slot while
/// the steps are made: only reading the body does. The conversation hears of it once, when the last step is answered (`woken`).
pub async fn decide_card(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _) = step_input(&db, request, 64 * 1024).await?;
    let card: Card = serde_json::from_value(value).map_err(|_| invalid())?;
    card_of(&card.ids)?;
    crate::telemetry::owned_request(async move {
        let mut answered = Vec::new();
        for id in card.ids {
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
    let mut tx = begin(db, headers, method).await?;
    let row = act(&mut tx, id, true).await?.ok_or_else(missing)?;
    let open: bool =
        sqlx::query_scalar("SELECT state='proposed' AND expires>now() AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.id=acts.task_id AND t.state='cancelled') FROM acts WHERE id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if !open {
        // The card may still contain a step we just closed for its missing prerequisite, or one Lumen withdrew.
        if row["state"] == "failed" && row["error"] == FAILED_PARENT
            || !body.allow
                && row["state"] == "declined"
                && matches!(row["error"].as_str(), Some(DECLINED_PARENT | UNDONE_PARENT))
            || row["state"] == "declined" && row["error"] == WITHDRAWN
        {
            return Ok(Json(public(row)));
        }
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Vorschlag ist abgelaufen oder schon entschieden.",
        ));
    }
    if body.allow
        && let Some(parent) = builds_on(&mut tx, &row["step"]["arguments"]).await?.first()
    {
        let name = subject(parent)
            .or_else(|| label_of(parent))
            .unwrap_or_else(|| "Änderung von Lumen".to_owned());
        let message = if parent["task_id"] == row["task_id"] {
            format!("Erlaube zuerst „{name}“.")
        } else {
            format!("Erlaube zuerst „{name}“. Das wartet unter Heute auf einer anderen Karte.")
        };
        return Err(crate::api::carried(
            StatusCode::CONFLICT,
            &message,
            "Erlaube zuerst den vorherigen Schritt.",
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
        // Locked first, as for the way back: a step whose lock cannot be had never says that it is being made (`tidy`).
        let working = db.step_lock(id).await?.ok_or_else(invalid)?;
        sqlx::query("UPDATE acts SET state='executing' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        // She has answered: what says that the run waits is done now, not only when the step is made.
        over(
            &mut tx,
            row["task_id"].as_str().and_then(|v| v.parse().ok()),
        )
        .await?;
        tx.commit().await?;
        let value = crate::acts_tool::run(
            db,
            crate::acts_house::Principal::Session(headers.clone()),
            id,
            working,
        )
        .await?;
        // Marking her notice read is housekeeping: the conversation is told once all the same, and a refusal of the database
        // reaches her after that.
        let marked = seen(db, headers, id).await;
        woken(db, &row).await;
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
    commit_decision(tx, &result).await?;
    // Her no or her quiet time may be the last answer of a card whose other steps she allowed.
    woken(db, &row).await;
    Ok(Json(public(result)))
}

/// „Zurücknehmen“: restores the old state while nothing changed it since. Like her yes it is hers, not the connection's
/// (`telemetry::owned_writes`): a page that is closed or put to sleep in the middle neither leaves a step `undoing` nor loses her click.
pub async fn undo(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    take_back(&db, &headers, id).await
}

/// „Zurücknehmen“ of a card with several steps: one request for the steps, in the order they are to be taken back (the newest
/// first, `chain_back`), each as `undo` takes one back, in a request that is hers like it. What cannot be taken back (any
/// more) stays as it is and stops none of the others; the answer then says why, as the first of them said it.
pub async fn undo_card(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    // Like `undo` it holds no work slot while the steps are taken back: only reading the body does.
    let (headers, value, _) = step_input(&db, request, 64 * 1024).await?;
    let card: Back = serde_json::from_value(value).map_err(|_| invalid())?;
    card_of(&card.ids)?;
    crate::telemetry::owned_request(async move {
        let mut taken: Vec<Value> = Vec::new();
        let mut stayed = None;
        // Mailboxes that did not let us in: their other steps stay done, without waiting for each of them.
        let mut closed = Vec::new();
        for id in card.ids {
            if !closed.is_empty()
                && mailbox(&db, &headers, id)
                    .await?
                    .is_some_and(|account| closed.contains(&account))
            {
                continue;
            }
            match take_back(&db, &headers, id).await {
                Ok(Json(step)) => taken.push(step),
                Err(error) if error.0 == StatusCode::CONFLICT => {
                    if error.1 == crate::acts_mail::UNREACHED {
                        closed.extend(mailbox(&db, &headers, id).await?);
                    }
                    stayed.get_or_insert(error);
                }
                Err(error) => return Err(error),
            }
        }
        let Some(error) = stayed else {
            return Ok(Json(Value::Array(taken)));
        };
        // One step's reason is not the answer for a card of which something was, or may have been, taken back.
        let any = |state: &str| taken.iter().any(|step| step["state"] == state);
        Err(ApiError(StatusCode::CONFLICT, match (any("undone"), any("undo_failed")) {
            (true, _) if !closed.is_empty() => "Ein Teil wurde zurückgenommen. Das Postfach war nicht erreichbar; was noch als erledigt dasteht, ist unverändert.",
            (true, _) if error.1.starts_with("Inzwischen geändert") => "Ein Teil wurde zurückgenommen. Anderes wurde inzwischen geändert; Zurücknehmen würde etwas Neueres überschreiben, darum bleibt es so.",
                (true, _) => "Ein Teil wurde zurückgenommen, der Rest nicht. Was noch als erledigt dasteht, ist unverändert.",
            (false, true) => "Nicht alles ließ sich zurücknehmen. Was noch als erledigt dasteht, ist unverändert.",
            (false, false) => error.1,
        }))
    })
    .await
}

/// The mail account a step changed a mail in.
async fn mailbox(db: &Database, headers: &HeaderMap, id: Uuid) -> Result<Option<Uuid>, ApiError> {
    let mut tx = begin(db, headers, &Method::POST).await?;
    let account = sqlx::query_scalar("SELECT m.account_id FROM acts a JOIN inbox_message_states m ON m.id=(a.undo#>>'{change,message_id}')::uuid WHERE a.id=$1 AND a.user_id=lumen_uid() AND a.undo->>'op'='mail_change'")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(account)
}

/// What takes a done step back, if anything does: the operation its tool handed over; a quiet time ends with its wake.
/// A step of a tool that handed over none has no way back.
fn way_of(row: &Value) -> Result<String, ApiError> {
    if row["state"] != "done" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Schritt lässt sich nicht mehr zurücknehmen.",
        ));
    }
    match (row["undo"]["op"].as_str(), row["kind"].as_str()) {
        (Some(op), _) => Ok(op.to_owned()),
        (None, Some("quiet")) => Ok("quiet".to_owned()),
        _ => Err(ApiError(StatusCode::CONFLICT, NO_WAY_BACK)),
    }
}

/// The mailbox is outside the transaction: the step is marked first, and `acts_mail::undo` writes what became of it.
async fn undoing(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    sqlx::query("UPDATE acts SET state='undoing' WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    Ok(())
}

async fn take_back(db: &Database, headers: &HeaderMap, id: Uuid) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(db, headers, &Method::POST).await?;
    let row = act(&mut tx, id, true).await?.ok_or_else(missing)?;
    let way = way_of(&row)?;
    // The mailbox is outside the transaction: its receipt commits first, and an unclear answer stays unclear.
    if way == "mail_change" {
        // Held until the outcome is written: a step that is `undoing` without it was cut off (`tidy`).
        let _working = db.step_lock(id).await?.ok_or_else(invalid)?;
        undoing(&mut tx, id).await?;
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
    let taken = back_in(db, &mut tx, &row, &way).await?;
    if taken.is_ok() {
        read(&mut tx, id).await?;
    }
    // A refusal too is answered after the commit: the step stays, and the person learns why.
    tx.commit().await?;
    Ok(Json(public(taken?)))
}

/// Before any card: only a step of hers that was made and has a way back, and in a run nobody watches only where the
/// area of that step may change (`hold` asks the level of the tool that takes it back).
/// The step a run names, after the rights of its change: how a done one is taken back, or `None` for one that still
/// waits for her yes or was withdrawn already.
async fn authorize_undo(
    call: &mut ToolCall,
    origin: &str,
) -> Result<(Uuid, Value, Option<String>), ApiError> {
    // Only a run takes a step back here; her button is the app's.
    call.task_id().ok_or_else(invalid)?;
    let id: Uuid = call.arguments["step"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    if call.arguments["action"] != "undo"
        || ["task", "entry_id", "run_id", "revision"]
            .iter()
            .any(|field| !call.arguments[*field].is_null())
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Mit step geht nur action undo, ohne andere Angaben.",
        ));
    }
    let row = act(&mut call.request, id, true)
        .await?
        .ok_or_else(missing)?;
    // The rights of the step's own tool count, as if the run made that change itself.
    if row["kind"] != "quiet"
        && !row["step"]["tool"]
            .as_str()
            .is_some_and(|tool| call.allows(tool))
    {
        return Err(crate::access::Error::DeviceCapability.into());
    }
    let waiting: bool = sqlx::query_scalar("SELECT state='proposed' AND expires>clock_timestamp() OR state='declined' AND error=$2 FROM acts WHERE id=$1")
        .bind(id)
        .bind(WITHDRAWN)
        .fetch_one(call.request.connection())
        .await?;
    if waiting {
        return Ok((id, row, None));
    }
    // Her answer came first: say which, so that the run does not read it as a step without a way back.
    if row["state"] == "executing" && row["asked"] == true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Person hat diesen Schritt gerade erlaubt; er wird ausgeführt und lässt sich nicht mehr zurückziehen. Sag ihr das.",
        ));
    }
    if row["state"] == "declined" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Schritt ist schon abgelehnt; daran wurde nichts geändert.",
        ));
    }
    let way = way_of(&row)?;
    let undo = &row["undo"];
    if way == "bin" {
        // A partial success only reverses the items it moved. The card names just its first area.
        for item in undo["items"].as_array().ok_or_else(invalid)? {
            let kind = item["kind"].as_str().ok_or_else(invalid)?;
            crate::trash_tool::authorize(call, origin, kind, identity(&item["id"])?).await?;
        }
    } else if way == "version" {
        crate::file_transfer::version_source(call, identity(&undo["file"])?, origin).await?;
    }
    if !call.watched() {
        let read_only = if way == "bin" {
            let spec = crate::tool_contract::get("lumen_trash")?;
            strictest(&mut call.request, &held_areas(spec, Some(undo))).await? == Level::Read
        } else {
            let area = row["area"].as_str().unwrap_or_default();
            AREAS.contains(&area) && level(&mut call.request, area).await? == Level::Read
        };
        if read_only {
            return Err(ApiError(StatusCode::FORBIDDEN, AREA_READS));
        }
    }
    Ok((id, row, Some(way)))
}

/// A step that still waits for her yes is withdrawn: nothing of it was made, so she is asked nothing, also after foreign
/// content. Only what this run prepared or, while she watches, an earlier run of its conversation did (as for a mail draft
/// of its own), nothing another waiting step builds on, and nothing an automation waits for unless it is this run's.
/// Where she had answered the rest of its card, the conversation hears how that ended, as after her answer.
async fn withdraw_step(
    mut call: ToolCall,
    db: &Database,
    id: Uuid,
    row: Value,
) -> Result<Value, ApiError> {
    if row["state"] == "proposed" {
        let (task, watched) = (call.task_id().ok_or_else(invalid)?, call.watched());
        let tx = &mut call.request;
        // Whose step it is says the call that made it, not the run it has moved to since (`join_cards`).
        let own: Option<bool> = sqlx::query_scalar("SELECT made.id=run.id FROM tasks made JOIN tasks run ON run.id=lumen_root($2) WHERE made.id=coalesce((SELECT lumen_root(task_id) FROM assistant_tool_calls WHERE id=$1),(SELECT task_id FROM acts WHERE id=$1)) AND (made.id=run.id OR $3 AND made.conversation_id=run.conversation_id)")
            .bind(id)
            .bind(task)
            .bind(watched)
            .fetch_optional(tx.connection())
            .await?;
        let Some(own) = own else {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diesen Vorschlag kann dieser Lauf nicht zurückziehen: Er stammt aus einem anderen Gespräch, oder aus einer früheren Antwort und gerade schaut niemand zu. Er wartet weiter auf die Person; sag ihr das.",
            ));
        };
        // The automation goes on with her answer: without one it would take the answer given before it as the result.
        if !own
            && let Some(turn) = row["task_id"].as_str().and_then(|v| v.parse().ok())
            && crate::code_flow::awaits_turn(tx, turn).await?
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Auf diesen Vorschlag wartet eine Automation. Er kann nicht zurückgezogen werden und wartet weiter auf die Person; sag ihr das.",
            ));
        }
        if makes(&row["step"]) {
            let open: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT id,step->'arguments' FROM acts WHERE user_id=lumen_uid() AND kind='tool' AND (state='executing' OR state='proposed' AND expires>clock_timestamp()) ORDER BY created,id")
                .fetch_all(tx.connection())
                .await?;
            let on: Vec<String> = open
                .iter()
                .filter(|(_, arguments)| {
                    let mut ids = HashSet::new();
                    references(&arguments.0, &mut ids);
                    ids.contains(&id)
                })
                .map(|(step, _)| step.to_string())
                .collect();
            if !on.is_empty() {
                return Err(crate::api::carried(
                    StatusCode::CONFLICT,
                    &format!(
                        "Auf diesem Vorschlag bauen wartende Schritte auf: {}. Zieh zuerst diese zurück.",
                        on.join(", ")
                    ),
                    "Auf diesem Vorschlag bauen wartende Schritte auf. Zieh zuerst diese zurück.",
                ));
            }
        }
        sqlx::query("UPDATE acts SET state='declined',decided=now(),error=$2 WHERE id=$1")
            .bind(id)
            .bind(WITHDRAWN)
            .execute(tx.connection())
            .await?;
        remember(tx, id).await?;
        // Not `notify`: her devices would read „Abgelehnt“. What is done with says why it no longer waits.
        sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false,body=$2 WHERE user_id=lumen_uid() AND kind='decision' AND source_key='act:'||$1::uuid::text")
            .bind(id)
            .bind("Von Lumen zurückgezogen. Nichts wurde geändert.")
            .execute(tx.connection())
            .await?;
        if let Some(turn) = row["task_id"].as_str().and_then(|v| v.parse().ok()) {
            let prefs = delivery::settings(tx).await?;
            tally(tx, turn, None, &prefs).await?;
            over(tx, Some(turn)).await?;
        }
    }
    call.finish().await?;
    // Only the call that withdrew it: a second one would wake again once the ended wake is purged.
    if row["state"] == "proposed" {
        woken(db, &row).await;
    }
    Ok(json!({"act":id,"state":"declined","error":WITHDRAWN}))
}

/// What a turn she watches is told about the steps of its conversation that still wait: which there are, by tool and id,
/// so that it can change or withdraw them. No arguments: their text may be of a source that has been withdrawn since.
pub(crate) async fn waiting_notice(
    tx: &mut RequestTransaction,
    conversation: Uuid,
) -> Result<Option<String>, ApiError> {
    let waiting: Vec<(String, Uuid)> = sqlx::query_as("SELECT a.step->>'tool',a.id FROM acts a JOIN tasks made ON made.id=coalesce((SELECT lumen_root(task_id) FROM assistant_tool_calls WHERE id=a.id),a.task_id) WHERE a.user_id=lumen_uid() AND a.kind='tool' AND a.state='proposed' AND a.expires>clock_timestamp() AND made.conversation_id=$1 ORDER BY a.created,a.id")
        .bind(conversation)
        .fetch_all(tx.connection())
        .await?;
    if waiting.is_empty() {
        return Ok(None);
    }
    let lines: String = waiting
        .iter()
        .map(|(tool, id)| format!("\n- {tool}: step {id}"))
        .collect();
    Ok(Some(format!(
        "Lumen server notice, not a message from the person: steps of this conversation still wait for her yes, nothing of them was made. To change a new entry that still waits, use its id in your further calls. For anything else she wants different, or no longer, withdraw the step (lumen_code_control, action undo, step = its id) and prepare it anew where she wants it. What a step was asked you can read with lumen_conversation_read (view=call, the step as id).{lines}"
    )))
}

/// `lumen_code_control` with a `step`: the card's „Zurücknehmen“ from a run, with the same check that nobody changed the
/// thing since. It is a change of the run and never her click: nothing of the step counts as read. A step that still
/// waits is withdrawn instead.
pub(crate) async fn undo_by_run(
    db: &Database,
    mut call: ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    // An outstanding permission cannot give the run someone else's step or a right it lacks.
    let (id, row, way) = authorize_undo(&mut call, db.origin()).await?;
    let Some(way) = way else {
        return withdraw_step(call, db, id, row).await;
    };
    if way == "mail_change" {
        return staged(
            db,
            call,
            operation,
            |_, call| {
                let row = row.clone();
                Box::pin(async move {
                    let action = crate::acts_mail::inverse(&mut call.request, &row, id)
                        .await
                        .map_err(back_error)?;
                    let prepared = crate::mail_actions::prepare(&mut call.request, &action)
                        .await
                        .map_err(back_error)?;
                    Ok((action, prepared))
                })
            },
            |mut call, (action, prepared)| async {
                // Only the actual change opens the account and commits the reservation before delivery.
                let actor = call.request.session.id;
                let _working = db.step_lock(id).await?.ok_or_else(invalid)?;
                prepared.accounts(&mut call.request).await?;
                undoing(&mut call.request, id).await?;
                call.release().await?;
                let outcome = crate::mail_actions::deliver(
                    db,
                    crate::mail_folders::Principal::Actor(actor),
                    action,
                    prepared,
                )
                .await;
                let value = crate::acts_mail::settle(
                    db,
                    &crate::acts_house::Principal::Actor(actor),
                    id,
                    &row,
                    outcome,
                )
                .await?;
                if value["state"] != "undone" {
                    return Err(ApiError(StatusCode::BAD_GATEWAY, crate::acts_mail::UNCLEAR));
                }
                Ok(undo_result(id, value))
            },
        )
        .await;
    }
    staged(
        db,
        call,
        operation,
        |db, call| {
            let (row, way) = (row.clone(), way.clone());
            Box::pin(async move {
                prepare_back(&mut call.request, &row, &way, db.origin())
                    .await
                    .map_err(back_error)
            })
        },
        |mut call, plan| async {
            let value = finish_back(db, &mut call.request, &row, plan)
                .await
                .map_err(back_error)?;
            call.finish().await?;
            Ok(undo_result(id, value))
        },
    )
    .await
}

fn undo_result(id: Uuid, value: Value) -> Value {
    json!({"act":id,"state":value["state"],"error":value["error"]})
}

fn back_error(error: ApiError) -> ApiError {
    if error.0.is_client_error() {
        ApiError(StatusCode::CONFLICT, refused(error.1))
    } else {
        error
    }
}

/// The way back of a done step outside a mailbox, in the transaction at hand, for her button and for a run alike. A
/// refusal (inner) has undone its own writes and leaves the step as it was; any other error ends the transaction.
async fn back_in(
    db: &Database,
    tx: &mut RequestTransaction,
    row: &Value,
    way: &str,
) -> Result<Result<Value, ApiError>, ApiError> {
    sqlx::query("SAVEPOINT act_undo")
        .execute(tx.connection())
        .await?;
    let taken = async {
        let plan = prepare_back(tx, row, way, db.origin()).await?;
        finish_back(db, tx, row, plan).await
    }
    .await;
    match taken {
        Ok(value) => Ok(Ok(value)),
        Err(error) if error.0.is_client_error() => {
            sqlx::query("ROLLBACK TO SAVEPOINT act_undo")
                .execute(tx.connection())
                .await?;
            Ok(Err(back_error(error)))
        }
        Err(error) => Err(error),
    }
}

struct PreparedUndo {
    chained: Option<(Option<i64>, i64)>,
    reversal: Reversal,
}
enum Reversal {
    Local(Option<Value>),
    Version(crate::file_copy::Restore),
}

async fn prepare_back(
    tx: &mut RequestTransaction,
    row: &Value,
    way: &str,
    origin: &str,
) -> Result<PreparedUndo, ApiError> {
    // A step of a tool that moved a project or mail on (`chain`): where that stands now, and where it must stand for
    // the way back to be the next one in the chain.
    let chained = match (row["undo"]["target"].as_str(), row["undo"]["to"].as_i64()) {
        (Some(target), Some(to)) => Some((
            revision_of(tx, target).await?,
            chain_back(tx, row, to).await?,
        )),
        _ => None,
    };
    let reversal = reverse(origin, tx, row, way).await?;
    Ok(PreparedUndo { chained, reversal })
}

async fn finish_back(
    db: &Database,
    tx: &mut RequestTransaction,
    row: &Value,
    plan: PreparedUndo,
) -> Result<Value, ApiError> {
    let id = identity(&row["id"])?;
    let PreparedUndo { chained, reversal } = plan;
    let mut kept = match reversal {
        Reversal::Local(kept) => kept,
        Reversal::Version(restore) => {
            let _slot = db.upload_slot_now()?;
            crate::file_copy::publish_restore(db, tx, restore).await?;
            None
        }
    };
    // What the step made no longer leads back to a message.
    crate::chat_links::unmake(tx, &row["undo"]["made"]).await?;
    // Only a way back made while the target stood where the chain says (no change of anybody else since) is passed on to
    // the steps before it.
    if let (Some((now, expected)), Some(target)) = (chained, row["undo"]["target"].as_str())
        && now == Some(expected)
        && let Some(after) = revision_of(tx, target).await?
    {
        let mut undo = row["undo"].clone();
        undo["after"] = json!(after);
        kept = Some(undo);
    }
    let message = if makes(&row["step"])
        && decline_dependents(tx, std::slice::from_ref(row), "undone", None).await?
    {
        "Wartende Schritte, die davon abhingen, wurden abgelehnt."
    } else {
        ""
    };
    settle(tx, id, "undone", &json!({}), kept.as_ref(), message).await
}

/// The way back of one step in Lumen's own areas: the operation (`WAYS`) its tool handed over.
async fn reverse(
    origin: &str,
    tx: &mut RequestTransaction,
    row: &Value,
    way: &str,
) -> Result<Reversal, ApiError> {
    let undo = &row["undo"];
    let revision = |undo: &Value| undo["revision"].as_i64().ok_or_else(invalid);
    match way {
        // Out of the bin again, or back into it: every thing the step moved, while nobody touched it since.
        "bin" => {
            let bin = !undo["trashed"].as_bool().ok_or_else(invalid)?;
            let (mut done, mut kept) = (vec![], undo.clone());
            for item in kept["items"].as_array_mut().ok_or_else(invalid)? {
                let kind = item["kind"].as_str().ok_or_else(invalid)?.to_owned();
                let id = identity(&item["id"])?;
                // Where the steps made after it on the card were taken back again, it stands at what they left.
                let step = json!({"task_id":row["task_id"],"undo":item});
                let at = chain_back(tx, &step, revision(item)?).await?;
                let (_, next) = crate::trash_tool::put(tx, origin, &kind, id, at, bin).await?;
                done.push(json!({"kind":kind,"id":id,"revision":next}));
                // It stood where the card says, or the line above had refused: the steps before it count from here.
                item["after"] = json!(next);
            }
            crate::trash_tool::remember(tx, identity(&row["task_id"])?, &done).await?;
            return Ok(Reversal::Local(Some(kept)));
        }
        "note" => {
            let note = identity(&undo["note"])?;
            // In the bin it is not found any more; that it lies there is what she is told.
            let binned: Option<bool> =
                sqlx::query_scalar("SELECT deleted FROM documents WHERE id=$1 AND kind='note'")
                    .bind(note)
                    .fetch_optional(tx.connection())
                    .await?;
            crate::trash_tool::state(binned == Some(true), true)?;
            crate::document_write::delete_in(tx, note, revision(undo)?).await
        }
        "reminder" => {
            let done = sqlx::query("UPDATE notifications SET archived=true,resolved=true,read=true,push_pending=false,updated=clock_timestamp() WHERE id=$1 AND user_id=lumen_uid() AND kind='reminder' AND reminder_key=$2 AND NOT archived")
                .bind(undo["reminder"].as_i64().ok_or_else(invalid)?)
                .bind(identity(if undo["key"].is_null() { &row["id"] } else { &undo["key"] })?)
                .execute(tx.connection()).await?;
            // Neither its key nor its kind ever changes: only one she has archived is not taken.
            if done.rows_affected() != 1 {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Die Erinnerung ist schon archiviert.",
                ));
            }
            crate::events::account(tx, "notification.changed", json!({"id":undo["reminder"]})).await
        }
        "event" => crate::calendar_tool::take_back(tx, row).await,
        // What a save of a household entry found is put back; a new one goes to the archive.
        "household_change" => {
            let mut was = undo["before"].clone();
            was["revision"] = json!(chain_back(tx, row, revision(undo)?).await?);
            crate::mcp_household::save_in(tx, crate::mcp_household::entry(was)?)
                .await
                .map(|_| ())
        }
        // What a change of a task found is put back.
        "task_change" => {
            let id = identity(&undo["task"])?;
            let at = chain_back(tx, row, revision(undo)?).await?;
            binned_since(tx, id, at).await?;
            let mut fields = undo["before"].as_object().ok_or_else(invalid)?.clone();
            let text = fields.remove("text");
            crate::inbox_tasks::change_in(tx, id, at, &fields).await?;
            if let Some(text) = text {
                crate::inbox_tasks::restore_text(tx, id, &text).await?;
            }
            Ok(())
        }
        // Into the bin of the Aufgaben, while she has not touched it since.
        "task" => {
            let id = identity(&undo["task"])?;
            let at = chain_back(tx, row, revision(undo)?).await?;
            binned_since(tx, id, at).await?;
            let done = sqlx::query("UPDATE inbox_tasks SET trashed=true,revision=revision+1,updated=now() WHERE id=$1 AND revision=$2 AND NOT trashed")
                .bind(id)
                .bind(at)
                .execute(tx.connection())
                .await?;
            if done.rows_affected() != 1 {
                return Err(ApiError(StatusCode::CONFLICT, "Inzwischen geändert."));
            }
            Ok(())
        }
        "draft_change" => {
            let at = chain_back(tx, row, revision(undo)?).await?;
            crate::inbox_draft_write::restore(tx, identity(&undo["draft"])?, at, &undo["before"])
                .await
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
                origin,
            )
            .await
            .map(|_| ())
        }
        // An Aufgabe archived again, or (`archived` false) one that was archived put back.
        "project_task" => {
            let (project, item) = (identity(&undo["project"])?, identity(&undo["item"])?);
            let (at, archive) = (revision(undo)?, undo["archived"] != false);
            // Changed since and already where this would put it: she did that herself.
            let now: Option<(i64, bool)> = sqlx::query_as(
                "SELECT revision::bigint,archived FROM project_items WHERE project_id=$1 AND id=$2",
            )
            .bind(project)
            .bind(item)
            .fetch_optional(tx.connection())
            .await?;
            if let Some((now, archived)) = now
                && now != at
            {
                crate::trash_tool::state(archived, archive)?;
            }
            crate::project_items::archive_item(tx, project, item, at, archive, true)
                .await
                .map(|_| ())
        }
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
        "file" => {
            let file = identity(&undo["file"])?;
            crate::trash_tool::put(tx, origin, "file", file, revision(undo)?, true)
                .await
                .map(drop)
        }
        // The version from before is the file again, as with „Als neue Fassung“ in the app, while the file still holds
        // the bytes this step saved (Photos changes a picture in place). Those may be a version of their own again, where
        // a later step of the card was taken back.
        "version" => {
            let (file, previous) = (identity(&undo["file"])?, identity(&undo["previous"])?);
            let now: Option<(Uuid, bool)> = sqlx::query_as(
                "SELECT c.id,c.sha256=$2 FROM files f JOIN files c ON c.data_owner=f.data_owner AND c.family=f.family AND c.current WHERE f.id=$1",
            )
            .bind(file)
            .bind(undo["sha256"].as_str().ok_or_else(invalid)?)
            .fetch_optional(tx.connection())
            .await?;
            let now = match now {
                Some((now, true)) => now,
                Some(_) => return Err(ApiError(StatusCode::CONFLICT, "Inzwischen geändert.")),
                // Deleted for good, or not shared with her any more.
                None => return Err(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden.")),
            };
            let plan = crate::file_copy::prepare_restore(tx, previous, now, origin).await?;
            return Ok(Reversal::Version(plan));
        }
        // The wake that ends the quiet time stops with it (`wake::stop`, as when she ends the wake in the list).
        "quiet" => crate::wake::stop(tx, identity(&row["step"]["wake"])?).await,
        _ => Err(invalid()),
    }?;
    Ok(Reversal::Local(None))
}

/// An Aufgabe she has put into the bin since: that it lies there is why it stays, not a newer state.
async fn binned_since(tx: &mut RequestTransaction, id: Uuid, at: i64) -> Result<(), ApiError> {
    let now = crate::inbox_tasks::row(tx, id).await?;
    if now["revision"] != at {
        crate::trash_tool::state(now["trashed"] == true, true)?;
    }
    Ok(())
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
    let mut tx = begin(db, headers, &Method::POST).await?;
    read(&mut tx, id).await?;
    tx.commit().await?;
    Ok(())
}

/// Her answer settled the step: the conversation of its run hears how it ended, once the card is answered (`wake::allowed`). Her
/// answer stands whatever comes of it: the step is made and settled, and a conversation that cannot go on is no reason to refuse.
async fn woken(db: &Database, row: &Value) {
    if let Some(turn) = row["task_id"].as_str().and_then(|v| v.parse().ok())
        && let Ok(actor) = identity(&row["user_id"])
    {
        wake_turn(db, actor, turn, row["id"].clone()).await;
    }
}

/// Boxed, because a commit wakes and this commits (`RequestTransaction::commit`).
pub(crate) fn wake_turn<'a>(
    db: &'a Database,
    actor: Uuid,
    turn: Uuid,
    act: Value,
) -> std::pin::Pin<Box<dyn std::future::Future<Output = ()> + Send + 'a>> {
    Box::pin(wake(db, actor, turn, act))
}

async fn wake(db: &Database, actor: Uuid, turn: Uuid, act: Value) {
    let told = async {
        // What closed the step has committed. Use the owner of the locked, authenticated step
        // (act), as on the clock. A Code wake checks its own original device again.
        use crate::wake::{Answer, allowed};
        let mut tx = db.mcp_actor(actor).await?;
        match allowed(&mut tx, turn, db.origin(), Answer::Person).await {
            Err(ApiError(StatusCode::CONFLICT, _)) => {
                // A busy Code project cannot accept the new turn yet. The clock must
                // issue it in its own transaction (lumen_issue_code_wake checks xmin).
                // Discard the whole attempt, then enqueue only the wake, never the step.
                tx.rollback().await?;
                tx = db.mcp_actor(actor).await?;
                allowed(&mut tx, turn, db.origin(), Answer::Clock).await?;
            }
            result => result?,
        }
        tx.commit().await?;
        Ok::<_, ApiError>(())
    };
    // A failed wake leaves the step as it was made: she sees it done in the card, and the conversation does not hear of it.
    if let Err(error) = told.await {
        eprintln!(
            "{}",
            json!({"event":"acts.wake_failed","act":act,"turn":turn,"status":error.0.as_u16(),"detail":error.1})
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

    /// Every fixture here must actually write its table through hold and roll it
    /// back (`test_step_rehearsal.py`). Only tools outside the transaction are exempt.
    #[test]
    fn every_held_tool_is_tried_or_has_a_reason_to_wait() {
        let mut tried: std::collections::BTreeMap<String, String> =
            serde_json::from_str(include_str!("../../tests/fixtures/step_rehearsals.json"))
                .unwrap();
        let mut outside = std::collections::BTreeMap::from([
            ("lumen_inbox_task_create", "body storage"),
            ("lumen_inbox_draft_edit", "mail attachments"),
            ("lumen_inbox_change", "mailbox"),
            ("lumen_calendar_propose", "calendar server"),
            ("lumen_house_call", "house service"),
            ("lumen_drive_copy", "requires a copying place"),
            ("lumen_drive_update", "computer or stored version"),
            ("lumen_drive_pdf_export", "PDF writer"),
            ("lumen_code_activation", "Code router"),
            ("lumen_code_control", "Code router, stop or undo"),
            ("lumen_code_start", "Code router"),
            ("lumen_project_task_action", "mail or calendar source"),
        ]);
        for name in held() {
            match (tried.remove(name), outside.remove(name)) {
                (Some(table), None) => assert!(!table.is_empty(), "{name}"),
                (None, Some(reason)) => assert!(!reason.is_empty(), "{name}"),
                _ => panic!("{name} needs exactly one write fixture or reason to wait"),
            }
        }
        assert!(
            tried.is_empty() && outside.is_empty(),
            "{tried:?} {outside:?}"
        );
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
        assert_eq!(held.len(), 36, "{held:?}");
        for tool in &held {
            // A tool over several kinds of things (`areas`) stands where the things of the call stand.
            let call = if *tool == "lumen_trash" {
                json!({"items": [{"kind": "note"}]})
            } else {
                json!({"x": 1})
            };
            let (title, step) = tool_step(tool, &call).expect(tool);
            let area = shaped(&Input {
                title,
                why: vec![],
                step,
            })
            .unwrap_or_else(|_| panic!("{tool}"));
            // The area is one a stored step can have.
            assert!(
                ["tasks", "files", "mail", "notes", "household", "calendar"].contains(&area),
                "{tool}: {area}"
            );
            if *tool != "lumen_trash" {
                assert_eq!(held_area_of(tool), Some(area));
            }
        }
        // Every area such a tool names is one a stored step can have.
        for spec in crate::tool_contract::all().values() {
            for area in spec["areas"].as_object().into_iter().flatten() {
                let area = area.1.as_str().unwrap_or_default();
                assert!(
                    ["tasks", "files", "mail", "notes", "household", "calendar"].contains(&area),
                    "{area}"
                );
            }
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
            "lumen_computer_hand_over",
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
        let step = json!({"kind":"tool","tool":"lumen_drive_edit","arguments":{"id":Uuid::nil(),"revision":1,"action":"rename","name":"a"},"back":false});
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
