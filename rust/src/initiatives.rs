//! Vorhaben, an denen Lumen arbeitet: an initiative of a project (`project_items.kind='initiative'`)
//! with a goal, a deadline, a last day and a plan in steps, pursued over days by one routine
//! (`routines.template='initiative'`). Lumen reads, compares, plans and reports; every change in
//! the world is a decision the person takes: a mail draft or a calendar proposal that the existing
//! Inbox path carries out exactly on Yes, without a model run. A Vorhaben starts and changes its
//! plan only on the person's Yes to a stored proposal whose hash they saw. How Lumen works on it
//! is the skill `lumen-initiative`, not code. Its history is the existing tool receipts of its
//! runs and the proposals decided for it; nothing is stored twice. When it ends, one more run writes
//! its Bilanz from the figures the server counts in that history, and may propose a few lessons as
//! ordinary memory proposals: nothing is learned without the person's Yes.
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    notification_delivery::{self, Notice},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use jiff::{SignedDuration, Timestamp};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// The prepared routine (`routines.template`) of a Vorhaben.
pub(crate) const TEMPLATE: &str = "initiative";

/// The tools an initiative run has (`routines::template_tools`): its own tools, reading tools, the two preparations that
/// become decisions and its small own steps (`lumen_act`, within the person's levels). Nothing else exists in such a run;
/// there is no tool that sends or pays.
pub(crate) const TOOLS: [&str; 38] = [
    "lumen_initiative_read",
    "lumen_initiative_plan_propose",
    "lumen_initiative_step_done",
    "lumen_initiative_wait",
    "lumen_initiative_finish",
    "lumen_initiative_decision",
    // Only in the run that writes the Bilanz of an ended Vorhaben (`BALANCE`, `permits`).
    "lumen_initiative_balance",
    "lumen_memory_propose",
    // Lessons of earlier Vorhaben the person took over, read like any memory.
    "lumen_memory_list",
    "lumen_memory_read",
    // Small own steps within the levels the person set (`acts`), the same way as the Wachdienst.
    "lumen_act",
    "lumen_wait",
    "lumen_about",
    "lumen_inbox_accounts",
    "lumen_inbox_folders",
    "lumen_inbox_search",
    "lumen_inbox_read",
    "lumen_inbox_thread",
    "lumen_inbox_attachment_read",
    "lumen_inbox_recipients",
    "lumen_inbox_contacts",
    "lumen_inbox_draft",
    "lumen_inbox_calendars",
    "lumen_inbox_calendar_search",
    "lumen_inbox_calendar_events",
    "lumen_inbox_calendar_availability",
    "lumen_inbox_calendar_propose",
    "lumen_files_search",
    "lumen_files_read",
    "lumen_drive_search",
    "lumen_drive_info",
    "lumen_notes_search",
    "lumen_notes_read",
    "lumen_project_read",
    "lumen_project_tasks",
    // Lists the person's reminders too, so a reminder step can be checked by reading.
    "lumen_notifications_list",
    "lumen_web_search",
    "lumen_web_read",
];
/// The tools that exist only in a run of a Vorhaben.
pub(crate) const OWN: [&str; 7] = [
    "lumen_initiative_read",
    "lumen_initiative_plan_propose",
    "lumen_initiative_step_done",
    "lumen_initiative_wait",
    "lumen_initiative_finish",
    "lumen_initiative_decision",
    "lumen_initiative_balance",
];
/// The tools of the run that writes the Bilanz of an ended Vorhaben: its state with the figures,
/// the Bilanz, and the Gedächtnis, where a lesson stays a proposal until the person's Yes.
pub(crate) const BALANCE: [&str; 5] = [
    "lumen_initiative_read",
    "lumen_initiative_balance",
    "lumen_memory_list",
    "lumen_memory_read",
    "lumen_memory_propose",
];
/// Lessons one Bilanz may propose.
const LESSONS: i64 = 3;
/// After a Yes to a mail, Lumen looks again once it had time to go out.
const AFTER_ANSWER: i64 = 120;
/// History entries a run reads back.
const HISTORY: i64 = 30;
/// Senders of one Vorhaben; wake entries kept for its history; mails a run sees at once.
const SENDERS: usize = 20;
const WAKES: usize = 50;
const MAILS: usize = 10;
/// Over its daily limit a Vorhaben looks again the next morning at this hour.
const MORNING: i8 = 7;

const NOT_HERE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieses Werkzeug gibt es nur in einem Lauf eines Vorhabens.",
);
const GONE: ApiError = ApiError(StatusCode::NOT_FOUND, "Vorhaben nicht gefunden.");
const ENDED: ApiError = ApiError(StatusCode::CONFLICT, "Dieses Vorhaben ist beendet.");

fn hex(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn text(value: &str, max: usize) -> Result<String, ApiError> {
    let value = value.trim();
    if value.chars().count() > max || value.contains('\0') {
        return Err(invalid());
    }
    Ok(value.to_owned())
}

fn moment(value: &str) -> Result<Timestamp, ApiError> {
    value.parse::<Timestamp>().map_err(|_| {
        ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Zeitpunkte brauchen ISO 8601 mit Zeitzone.",
        )
    })
}

fn iso(at: Timestamp) -> String {
    crate::calendar_recurrence::iso(at, jiff::tz::Offset::UTC)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct StepIn {
    title: String,
    #[serde(default)]
    why: String,
    /// `read` (nur lesen), `confirm` (mit Ja ändern) or `unasked` (ohne Rückfrage, a small own step
    /// through `lumen_act`, never more than the person's level for its area).
    level: String,
}

/// A checked plan: 1–12 steps, each open, with what it does, why and its level.
fn plan(steps: Vec<StepIn>) -> Result<Vec<Value>, ApiError> {
    if steps.is_empty() || steps.len() > 12 {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Ein Plan hat einen bis zwölf Schritte.",
        ));
    }
    steps
        .into_iter()
        .map(|step| {
            let title = text(&step.title, 200)?;
            if title.is_empty() || !matches!(step.level.as_str(), "read" | "confirm" | "unasked") {
                return Err(invalid());
            }
            Ok(json!({"title":title,"why":text(&step.why,500)?,"level":step.level,"status":"open"}))
        })
        .collect()
}

/// What a plan says, independent of progress: the steps' text and levels, in order.
pub(crate) fn plan_hash(steps: &[Value]) -> String {
    let lines: Vec<Value> = steps
        .iter()
        .map(|s| json!([s["title"], s["why"], s["level"]]))
        .collect();
    hex(json!(lines).to_string().as_bytes())
}

/// The hash a start proposal's card shows: everything the person says Yes to.
fn start_hash(payload: &Value) -> String {
    let steps = payload["plan"].as_array().map(Vec::as_slice).unwrap_or(&[]);
    hex(json!([
        payload["project_id"],
        payload["initiative_id"],
        payload["title"],
        payload["goal"],
        payload["deadline"],
        payload["deadline_note"],
        payload["ends_at"],
        payload["allowed"],
        payload["estimate"],
        plan_hash(steps),
        payload["senders"]
    ])
    .to_string()
    .as_bytes())
}

/// A sender of a Vorhaben: an address (`name@host`) or a domain (`host`), in lower case.
fn sender(raw: &str) -> Result<String, ApiError> {
    let value = raw.trim().trim_start_matches('@').to_lowercase();
    let address = if value.contains('@') {
        value.clone()
    } else {
        format!("x@{value}")
    };
    crate::inbox_identity::address(&address)?;
    Ok(value)
}

fn senders(list: &[String]) -> Result<Vec<String>, ApiError> {
    let mut checked: Vec<String> = vec![];
    for raw in list {
        let value = sender(raw)?;
        if !checked.contains(&value) {
            checked.push(value);
        }
    }
    if checked.len() > SENDERS {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Ein Vorhaben hat höchstens 20 Absender.",
        ));
    }
    Ok(checked)
}

/// The stored senders with new ones added, as long as there is room.
fn merged(old: &Value, new: &[String]) -> Vec<String> {
    let mut list: Vec<String> = old
        .as_array()
        .map(|v| {
            v.iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();
    for value in new {
        if !list.contains(value) && list.len() < SENDERS {
            list.push(value.clone());
        }
    }
    list
}

/// Whether a mail from `address` belongs to a Vorhaben with these senders: the same address, or
/// its domain or a subdomain of it.
fn belongs(address: &str, senders: &[String]) -> bool {
    let address = address.to_lowercase();
    let host = address.rsplit_once('@').map_or("", |(_, h)| h);
    senders.iter().any(|s| {
        if s.contains('@') {
            *s == address
        } else {
            host == s
                || host
                    .strip_suffix(s.as_str())
                    .is_some_and(|r| r.ends_with('.'))
        }
    })
}

/// The wake history with one more entry, the newest `WAKES`.
fn logged(wakes: &Value, entry: Value) -> Value {
    let mut list = wakes.as_array().cloned().unwrap_or_default();
    list.push(entry);
    let skip = list.len().saturating_sub(WAKES);
    json!(list.split_off(skip))
}

/// 07:00 of the next day in `zone`.
fn morning(zone: &jiff::tz::TimeZone, now: Timestamp) -> Result<Timestamp, ApiError> {
    now.to_zoned_datetime(zone.clone())
        .date()
        .tomorrow()
        .and_then(|day| day.at(MORNING, 0, 0, 0).to_zoned_datetime(zone.clone()))
        .map(|at| at.timestamp())
        .map_err(|_| invalid())
}

/// The next time the routine must look: the earlier of the own wake and the last day.
pub(crate) fn next_look(wake: Option<Timestamp>, ends: Timestamp) -> Timestamp {
    wake.map_or(ends, |w| w.min(ends))
}

/// What the clock does with a due Vorhaben.
#[derive(Debug, PartialEq)]
pub(crate) enum Due {
    /// The last day has come: it ends as expired, without a model run.
    Expire,
    /// Its own wake has come: one model run.
    Run,
    /// Nothing is due yet; look again then.
    Later(Timestamp),
}

pub(crate) fn due_action(now: Timestamp, wake: Option<Timestamp>, ends: Timestamp) -> Due {
    if now >= ends {
        Due::Expire
    } else if wake.is_some_and(|w| w <= now) {
        Due::Run
    } else {
        Due::Later(next_look(wake, ends))
    }
}

// ------------------------------------------------------------------------------------------
// Tools

/// The Vorhaben whose run `call` belongs to, its state locked for this call.
async fn running(call: &mut ToolCall) -> Result<Value, ApiError> {
    let task = call.task_id().ok_or(NOT_HERE)?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(w)||jsonb_build_object('title',i.title,'goal',i.goal,'project_title',c.title,'task',$1::uuid) FROM tasks t JOIN routines r ON r.id=t.routine_id AND r.template='initiative' JOIN initiative_work w ON w.routine_id=r.id JOIN project_items i ON i.id=w.item_id JOIN project_collections c ON c.id=w.project_id WHERE t.id=$1 FOR UPDATE OF w")
        .bind(task).fetch_optional(call.request.connection()).await?;
    Ok(row.ok_or(NOT_HERE)?.0)
}

/// The Vorhaben of a run while it is open: an ended one only writes its Bilanz.
async fn open(call: &mut ToolCall) -> Result<Value, ApiError> {
    let row = running(call).await?;
    if row["outcome"] != "" {
        return Err(ENDED);
    }
    Ok(row)
}

/// Which tools a run of a Vorhaben has (`tool_dispatch`, before each call): while it is open its work
/// tools; once it has ended only reading, and its Bilanz run (`balance.task`) also writes the Bilanz
/// and proposes lessons.
pub(crate) async fn permits(
    tx: &mut RequestTransaction,
    task: Uuid,
    name: &str,
) -> Result<(), ApiError> {
    let phase: Option<(bool, bool)> = sqlx::query_as("SELECT w.outcome<>'',coalesce(w.balance->>'task'=t.id::text,false) FROM tasks t JOIN initiative_work w ON w.routine_id=t.routine_id WHERE t.id=$1")
        .bind(task).fetch_optional(tx.connection()).await?;
    let (ended, bilanz) = phase.unwrap_or_default();
    if matches!(name, "lumen_initiative_balance" | "lumen_memory_propose") && !bilanz {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Bilanz und Lehren schreibt nur der Lauf nach dem Ende des Vorhabens.",
        ));
    }
    if ended && !BALANCE.contains(&name) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Vorhaben ist beendet. Lumen liest nur noch und schreibt seine Bilanz.",
        ));
    }
    Ok(())
}

/// A Bilanz run proposes at most `LESSONS` lessons (`memory_tool::propose`), counted under the lock
/// the proposal writer takes for its task, so parallel calls cannot pass it.
pub(crate) async fn lesson_room(tx: &mut RequestTransaction, task: Uuid) -> Result<(), ApiError> {
    if run_of(tx, task).await?.is_none() {
        return Ok(());
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("proposal-task:{task}"))
        .execute(tx.connection())
        .await?;
    let proposed: i64 = sqlx::query_scalar("SELECT count(*) FROM proposals WHERE task_id=$1")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    if proposed >= LESSONS {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Höchstens drei Lehren je Bilanz.",
        ));
    }
    Ok(())
}

fn item(row: &Value) -> Result<Uuid, ApiError> {
    row["item_id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}

/// Whether `call` runs for a Vorhaben (an initiative routine's task).
pub(crate) async fn run_of(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<Option<Uuid>, ApiError> {
    Ok(sqlx::query_scalar("SELECT r.project_item_id FROM tasks t JOIN routines r ON r.id=t.routine_id AND r.template='initiative' WHERE t.id=$1")
        .bind(task).fetch_optional(tx.connection()).await?.flatten())
}

pub(crate) async fn execute(
    db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    match call.name.as_str() {
        "lumen_initiative_propose" => propose(call, operation.ok_or_else(invalid)?).await,
        "lumen_initiative_read" => {
            let row = running(call).await?;
            let mut value = read(&mut call.request, &row, true, db).await?;
            if row["outcome"] == "" {
                value["mail"] = mail_since_last_run(&mut call.request, &row).await?;
            } else {
                // The Bilanz run: how it ended and what the history counts.
                value["outcome_note"] = row["outcome_note"].clone();
                value["started"] = row["created"].clone();
                value["ended_at"] = row["ended_at"].clone();
                value["figures"] = figures(&mut call.request, &row).await?;
            }
            Ok(value)
        }
        "lumen_initiative_balance" => balance(call).await,
        "lumen_initiative_plan_propose" => plan_propose(call, operation.ok_or_else(invalid)?).await,
        "lumen_initiative_step_done" => step_done(call).await,
        "lumen_initiative_wait" => wait(call).await,
        "lumen_initiative_finish" => finish(call).await,
        "lumen_initiative_decision" => decision(call).await,
        _ => Err(invalid()),
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Propose {
    project_id: Uuid,
    #[serde(default)]
    initiative_id: Option<Uuid>,
    title: String,
    goal: String,
    #[serde(default)]
    deadline: Option<String>,
    #[serde(default)]
    deadline_note: String,
    ends_at: String,
    plan: Vec<StepIn>,
    #[serde(default)]
    allowed: String,
    #[serde(default)]
    estimate: String,
    #[serde(default)]
    senders: Vec<String>,
}

/// `lumen_initiative_propose`: a proposal card in a conversation. Nothing starts before Yes.
async fn propose(call: &mut ToolCall, id: Uuid) -> Result<Value, ApiError> {
    let task = call.task_id().ok_or_else(invalid)?;
    let input: Propose = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let tx = &mut call.request;
    if run_of(tx, task).await?.is_some() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Ein Vorhaben schlägt kein weiteres vor.",
        ));
    }
    if let Some(existing) = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(p) FROM initiative_proposals p WHERE id=$1",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    {
        return Ok(card(&existing.0));
    }
    crate::project_collections::writable(tx, input.project_id).await?;
    let now = Timestamp::now();
    let ends = moment(&input.ends_at)?;
    let deadline = input.deadline.as_deref().map(moment).transpose()?;
    if ends <= now
        || ends > now + SignedDuration::from_hours(24 * 366)
        || deadline.is_some_and(|d| d > ends)
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Das Enddatum liegt in der Zukunft, höchstens ein Jahr entfernt, und nicht vor der Frist.",
        ));
    }
    let title = crate::project_collections::title(&input.title)?;
    let item = match input.initiative_id {
        Some(existing) => {
            let fits: Option<bool> = sqlx::query_scalar("SELECT NOT archived AND NOT EXISTS(SELECT 1 FROM initiative_work w WHERE w.item_id=i.id) FROM project_items i WHERE id=$1 AND project_id=$2 AND kind='initiative'")
                .bind(existing).bind(input.project_id).fetch_optional(tx.connection()).await?;
            if fits != Some(true) {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Dieses Vorhaben gibt es in dem Projekt nicht oder Lumen arbeitet schon daran.",
                ));
            }
            existing
        }
        None => Uuid::new_v4(),
    };
    let payload = json!({
        "project_id": input.project_id,
        "initiative_id": input.initiative_id,
        "title": title,
        "goal": text(&input.goal, 1000)?,
        "deadline": deadline.map(iso),
        "deadline_note": text(&input.deadline_note, 300)?,
        "ends_at": iso(ends),
        "allowed": text(&input.allowed, 1000)?,
        "estimate": text(&input.estimate, 300)?,
        "plan": plan(input.plan)?,
        "senders": senders(&input.senders)?,
    });
    let hash = start_hash(&payload);
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO initiative_proposals(id,task_id,user_id,project_id,item_id,kind,payload,hash) VALUES($1,$2,lumen_uid(),$3,$4,'start',$5,$6) RETURNING to_jsonb(initiative_proposals)")
        .bind(id).bind(task).bind(input.project_id).bind(item).bind(SqlJson(&payload)).bind(&hash).fetch_one(tx.connection()).await?;
    Ok(card(&row.0))
}

fn card(row: &Value) -> Value {
    json!({"proposal_id":row["id"],"state":row["state"],"shown":"Die Person sieht den Vorschlag als Karte im Gespräch und sagt dort Ja oder Nein. Bis dahin startet nichts."})
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PlanPropose {
    plan: Vec<StepIn>,
    why: String,
}

/// `lumen_initiative_plan_propose`: a new plan becomes a decision; it applies only on Yes.
async fn plan_propose(call: &mut ToolCall, id: Uuid) -> Result<Value, ApiError> {
    let input: PlanPropose =
        serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let row = open(call).await?;
    let task = call.task_id().ok_or_else(invalid)?;
    let steps = plan(input.plan)?;
    let why = text(&input.why, 1000)?;
    let hash = plan_hash(&steps);
    if hash == row["plan_hash"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Plan ist schon der aktuelle.",
        ));
    }
    let tx = &mut call.request;
    let payload = json!({"plan":steps,"why":why,"from_revision":row["plan_revision"]});
    sqlx::query("INSERT INTO initiative_proposals(id,task_id,user_id,project_id,item_id,kind,payload,hash) VALUES($1,$2,lumen_uid(),$3,$4,'plan',$5,$6) ON CONFLICT(id) DO NOTHING")
        .bind(id).bind(task).bind(row["project_id"].as_str().and_then(|v| v.parse::<Uuid>().ok()).ok_or_else(invalid)?)
        .bind(item(&row)?).bind(SqlJson(&payload)).bind(&hash).execute(tx.connection()).await?;
    let title = format!(
        "Plan ändern: {}?",
        row["title"].as_str().unwrap_or_default()
    );
    waiting_decision(tx, &row, "plan", id, &title, &why, None).await?;
    Ok(
        json!({"proposal_id":id,"state":"pending","shown":"Die Person entscheidet unter Heute und im Vorhaben. Bis dahin gilt der bisherige Plan."}),
    )
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Decision {
    kind: String,
    id: Uuid,
    question: String,
    #[serde(default)]
    why: String,
}

/// `lumen_initiative_decision`: a prepared mail or appointment becomes the person's decision.
async fn decision(call: &mut ToolCall) -> Result<Value, ApiError> {
    let input: Decision = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let row = open(call).await?;
    let question = text(&input.question, 300)?;
    if question.is_empty() {
        return Err(invalid());
    }
    let tx = &mut call.request;
    // Only a pending preparation of this person, made in a run of this Vorhaben.
    let sql = match input.kind.as_str() {
        "mail" => {
            "SELECT d.expires::text FROM mail_drafts d JOIN assistant_tool_calls c ON c.id=d.id JOIN tasks t ON t.id=c.task_id WHERE d.id=$1 AND d.user_id=lumen_uid() AND d.state='pending' AND t.routine_id=$2"
        }
        "calendar" => {
            "SELECT p.expires::text FROM calendar_proposals p JOIN assistant_tool_calls c ON c.id=p.id JOIN tasks t ON t.id=c.task_id WHERE p.id=$1 AND p.user_id=lumen_uid() AND p.state='pending' AND t.routine_id=$2"
        }
        _ => return Err(invalid()),
    };
    let routine: Uuid = row["routine_id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    let expires: Option<String> = sqlx::query_scalar(sql)
        .bind(input.id)
        .bind(routine)
        .fetch_optional(tx.connection())
        .await?;
    let expires = expires.ok_or(ApiError(
        StatusCode::CONFLICT,
        "Diese Vorbereitung gibt es nicht offen in diesem Vorhaben. Zuerst mit lumen_inbox_draft oder lumen_inbox_calendar_propose vorbereiten.",
    ))?;
    let expires = expires.replace(' ', "T").parse::<Timestamp>().ok();
    if input.kind == "mail" {
        // Lumen writes to them: their answer wakes the Vorhaben (visible and changeable under „Was Lumen weckt“).
        let recipients: Vec<String> = sqlx::query_scalar(
            "SELECT jsonb_array_elements_text(recipients) FROM mail_drafts WHERE id=$1",
        )
        .bind(input.id)
        .fetch_all(tx.connection())
        .await?;
        let found: Vec<String> = recipients.iter().filter_map(|r| sender(r).ok()).collect();
        sqlx::query("UPDATE initiative_work SET senders=$2,updated=now() WHERE item_id=$1")
            .bind(item(&row)?)
            .bind(merged(&row["senders"], &found))
            .execute(tx.connection())
            .await?;
    }
    waiting_decision(
        tx,
        &row,
        &input.kind,
        input.id,
        &question,
        &text(&input.why, 1000)?,
        expires,
    )
    .await?;
    Ok(
        json!({"state":"pending","shown":"Die Person sieht die genaue Vorschau unter Heute und im Vorhaben. Erst ihr Ja führt genau das aus; danach wirst du geweckt."}),
    )
}

/// Records an open decision, tells the person, and waits for the answer. A preparation that
/// expires wakes the Vorhaben at its expiry, so nothing waits forever.
async fn waiting_decision(
    tx: &mut RequestTransaction,
    row: &Value,
    kind: &str,
    id: Uuid,
    question: &str,
    why: &str,
    expires: Option<Timestamp>,
) -> Result<(), ApiError> {
    let item = item(row)?;
    let ends = moment(row["ends_at"].as_str().ok_or_else(invalid)?)?;
    // A wake that came while this run was going (a mail, an answer) stays due.
    let wake: Option<String> = sqlx::query_scalar("UPDATE initiative_work SET decisions=CASE WHEN decisions @> $2 THEN decisions ELSE decisions||$2 END,waiting_for=left($3,300),waiting_until=NULL,next_wake=CASE WHEN wake_reason<>'' THEN least(next_wake,$4::text::timestamptz) ELSE $4::text::timestamptz END,updated=now() WHERE item_id=$1 RETURNING to_jsonb(next_wake)#>>'{}'")
        .bind(item).bind(SqlJson(json!([{"kind":kind,"id":id}]))).bind(question).bind(expires.map(iso)).fetch_one(tx.connection()).await?;
    let look = next_look(wake.as_deref().map(moment).transpose()?, ends);
    schedule(tx, row, look).await?;
    let task = row["task"].as_str().and_then(|v| v.parse::<Uuid>().ok());
    let prefs = notification_delivery::settings(tx).await?;
    let origin = match kind {
        "mail" => json!({"kind":"mail_draft","id":id,"initiative":item}),
        "calendar" => json!({"kind":"calendar_proposal","id":id,"initiative":item}),
        _ => json!({"kind":"initiative_proposal","id":id,"initiative":item}),
    };
    let body: String = if why.is_empty() {
        format!("Vorhaben „{}“", row["title"].as_str().unwrap_or_default())
    } else {
        why.to_owned()
    }
    .chars()
    .take(2000)
    .collect();
    notification_delivery::publish(
        tx,
        Notice {
            task_id: task,
            title: &question.chars().take(300).collect::<String>(),
            body: &body,
            kind: "decision",
            key: &format!("initiative-decision:{id}"),
            origin,
            attention: true,
            proactive: true,
            visible: Timestamp::now(),
        },
        &prefs,
    )
    .await?;
    Ok(())
}

async fn schedule(tx: &mut RequestTransaction, row: &Value, at: Timestamp) -> Result<(), ApiError> {
    sqlx::query("UPDATE routines SET next_run=$2::text::timestamptz WHERE id=$1")
        .bind(
            row["routine_id"]
                .as_str()
                .and_then(|v| v.parse::<Uuid>().ok())
                .ok_or_else(invalid)?,
        )
        .bind(at.to_string())
        .execute(tx.connection())
        .await?;
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct StepDone {
    step: usize,
    receipt: Uuid,
    check: Uuid,
    note: String,
}

/// `lumen_initiative_step_done`: a step is done only with the receipt of the call that did it and
/// a later reading call that checked the result, both from this Vorhaben's runs.
async fn step_done(call: &mut ToolCall) -> Result<Value, ApiError> {
    let input: StepDone = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let row = open(call).await?;
    let mut steps = row["plan"].as_array().cloned().unwrap_or_default();
    let index = input
        .step
        .checked_sub(1)
        .filter(|i| *i < steps.len())
        .ok_or_else(invalid)?;
    let note = text(&input.note, 500)?;
    if note.is_empty() || input.receipt == input.check {
        return Err(invalid());
    }
    let tx = &mut call.request;
    let receipts: Vec<(Uuid, String, String)> = sqlx::query_as("SELECT c.id,c.name,c.state FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE c.id=ANY($1) AND t.routine_id=$2 ORDER BY c.created,c.id")
        .bind(vec![input.receipt, input.check])
        .bind(row["routine_id"].as_str().and_then(|v| v.parse::<Uuid>().ok()).ok_or_else(invalid)?)
        .fetch_all(tx.connection()).await?;
    let ordered =
        receipts.len() == 2 && receipts[0].0 == input.receipt && receipts[1].0 == input.check;
    let checked = ordered
        && receipts.iter().all(|(_, _, state)| state == "completed")
        && !receipts[1].1.starts_with("lumen_initiative_")
        && crate::tool_contract::get(&receipts[1].1).is_ok_and(|spec| spec["writes"] == false);
    if !checked {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Ein erledigter Schritt braucht den Beleg des Aufrufs, der ihn getan hat, und danach den Beleg eines lesenden Aufrufs, der das Ergebnis nachgeprüft hat, beide aus diesem Vorhaben.",
        ));
    }
    let step = &mut steps[index];
    step["status"] = json!("done");
    step["receipt"] = json!(input.receipt);
    step["check"] = json!(input.check);
    step["note"] = json!(note);
    sqlx::query("UPDATE initiative_work SET plan=$2,updated=now() WHERE item_id=$1")
        .bind(item(&row)?)
        .bind(SqlJson(&steps))
        .execute(tx.connection())
        .await?;
    Ok(json!({"step":input.step,"status":"done"}))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wait {
    #[serde(rename = "for")]
    waiting_for: String,
    until: String,
    #[serde(default)]
    senders: Vec<String>,
}

/// `lumen_initiative_wait`: what Lumen waits for and when it looks again (one model run then); the
/// senders it names are added to those whose mail wakes it earlier.
async fn wait(call: &mut ToolCall) -> Result<Value, ApiError> {
    let input: Wait = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let row = open(call).await?;
    let until = moment(&input.until)?;
    let ends = moment(row["ends_at"].as_str().ok_or_else(invalid)?)?;
    let what = text(&input.waiting_for, 300)?;
    if until <= Timestamp::now() || until > ends || what.is_empty() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Der Zeitpunkt liegt in der Zukunft und spätestens am Enddatum.",
        ));
    }
    let list = merged(&row["senders"], &senders(&input.senders)?);
    let tx = &mut call.request;
    // A wake that came while this run was going (a mail, an answer) stays due.
    let wake: String = sqlx::query_scalar("UPDATE initiative_work SET waiting_for=$2,waiting_until=$3::text::timestamptz,next_wake=CASE WHEN wake_reason<>'' THEN least(next_wake,$3::text::timestamptz) ELSE $3::text::timestamptz END,senders=$4,updated=now() WHERE item_id=$1 RETURNING to_jsonb(next_wake)#>>'{}'")
        .bind(item(&row)?).bind(&what).bind(until.to_string()).bind(&list).fetch_one(tx.connection()).await?;
    schedule(tx, &row, moment(&wake)?).await?;
    Ok(json!({"waiting_for":what,"until":iso(until),"senders":list}))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Finish {
    outcome: String,
    note: String,
}

/// `lumen_initiative_finish`: reached or abandoned. The routine keeps its revision until this run is
/// done; then its Bilanz run follows (`closing`).
async fn finish(call: &mut ToolCall) -> Result<Value, ApiError> {
    let input: Finish = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if !matches!(input.outcome.as_str(), "reached" | "abandoned") {
        return Err(invalid());
    }
    let row = open(call).await?;
    let note = text(&input.note, 1000)?;
    record(&mut call.request, &row, &input.outcome, &note, false).await?;
    sqlx::query("UPDATE routines SET next_run=now() WHERE id=$1")
        .bind(routine_of(&row)?)
        .execute(call.request.connection())
        .await?;
    Ok(json!({"outcome":input.outcome}))
}

/// After a completed run (`taskexec`): once the Bilanz of an ended Vorhaben is no longer due, its
/// routine stops. The lessons of a Bilanz wait a week for the person's answer.
pub(crate) async fn closed(
    tx: &mut RequestTransaction,
    routine: &Value,
    task: Uuid,
) -> Result<(), ApiError> {
    if routine["template"] != TEMPLATE {
        return Ok(());
    }
    sqlx::query("UPDATE routines SET enabled=false,next_run=NULL,revision=revision+1 WHERE id=$1::text::uuid AND EXISTS(SELECT 1 FROM initiative_work WHERE routine_id=$1::text::uuid AND outcome<>'' AND balance->>'state' IS DISTINCT FROM 'due')")
        .bind(routine["id"].as_str().ok_or_else(invalid)?)
        .execute(tx.connection())
        .await?;
    sqlx::query("UPDATE proposals SET expires=greatest(expires,now()+interval '7 days') WHERE task_id=$1 AND state='pending' AND EXISTS(SELECT 1 FROM initiative_work WHERE routine_id=$2::text::uuid AND balance->>'task'=$1::text)")
        .bind(task)
        .bind(routine["id"].as_str().ok_or_else(invalid)?)
        .execute(tx.connection())
        .await?;
    Ok(())
}

fn routine_of(row: &Value) -> Result<Uuid, ApiError> {
    row["routine_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)
}

/// The end of a Vorhaben; its Bilanz is due. `answer`: the person ended it (then the Bilanz does
/// not wait for the quiet time).
async fn record(
    tx: &mut RequestTransaction,
    row: &Value,
    outcome: &str,
    note: &str,
    answer: bool,
) -> Result<(), ApiError> {
    let due = if answer {
        json!({"state":"due","answer":true})
    } else {
        json!({"state":"due"})
    };
    sqlx::query("UPDATE initiative_work SET outcome=$2,outcome_note=$3,ended_at=now(),next_wake=NULL,waiting_for='',waiting_until=NULL,balance=$4,updated=now() WHERE item_id=$1 AND outcome=''")
        .bind(item(row)?).bind(outcome).bind(note).bind(SqlJson(&due)).execute(tx.connection()).await?;
    Ok(())
}

/// The last day or the person ends the Vorhaben: a run still going is stopped at once (new
/// revision); then only its Bilanz run follows (`closing`).
async fn end(
    tx: &mut RequestTransaction,
    row: &Value,
    outcome: &str,
    note: &str,
    answer: bool,
) -> Result<(), ApiError> {
    record(tx, row, outcome, note, answer).await?;
    sqlx::query("UPDATE routines SET next_run=now(),revision=revision+1 WHERE id=$1")
        .bind(routine_of(row)?)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The state a run or the owner reads: goal, deadline, plan, waiting, decisions and history.
async fn read(
    tx: &mut RequestTransaction,
    row: &Value,
    history: bool,
    _db: &Database,
) -> Result<Value, ApiError> {
    let mut value = json!({
        "title": row["title"], "goal": row["goal"], "project": row["project_title"],
        "deadline": row["deadline"], "deadline_note": row["deadline_note"], "ends_at": row["ends_at"],
        "plan": row["plan"], "plan_revision": row["plan_revision"], "allowed": row["allowed"],
        "waiting_for": row["waiting_for"], "waiting_until": row["waiting_until"], "next_wake": row["next_wake"],
        "senders": row["senders"], "daily_limit": row["daily_limit"],
        "outcome": row["outcome"], "now": iso(Timestamp::now()),
    });
    value["decisions"] = decisions(tx, &row["decisions"]).await?;
    if history {
        let routine: Uuid = row["routine_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?;
        value["history"] = entries(tx, routine, item(row)?, HISTORY).await?;
    }
    Ok(value)
}

/// The person's own mail addresses: their mail never wakes a Vorhaben.
async fn own(tx: &mut RequestTransaction) -> Result<Vec<String>, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT lower(address) FROM mail_accounts WHERE NOT revoked")
            .fetch_all(tx.connection())
            .await?,
    )
}

/// Stored messages since `since`, oldest first: when each arrived, its sender addresses, its
/// reference ID (for `lumen_inbox_read`) and subject. No fetch: the mail sync stored them.
async fn messages(
    tx: &mut RequestTransaction,
    since: &str,
) -> Result<Vec<(Timestamp, Vec<String>, Value)>, ApiError> {
    let rows: Vec<(String, Option<String>, SqlJson<Value>)> = sqlx::query_as("SELECT to_jsonb(m.created)#>>'{}',m.metadata->>'sender',jsonb_build_object('reference',m.id,'subject',m.metadata->'subject','received',m.created) FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked WHERE m.owner_id=lumen_uid() AND m.created>$1::text::timestamptz ORDER BY m.created,m.id LIMIT 500")
        .bind(since).fetch_all(tx.connection()).await?;
    rows.into_iter()
        .map(|(at, from, info)| {
            let at = at.parse::<Timestamp>().map_err(|_| invalid())?;
            let from = crate::inbox_recipients::addresses(from.as_deref().unwrap_or_default())
                .into_iter()
                .map(|(_, email)| email.to_lowercase())
                .collect();
            Ok((at, from, info.0))
        })
        .collect()
}

/// The senders' mail among `found` that is not the person's own: (addresses, messages).
fn theirs(
    found: &[(Timestamp, Vec<String>, Value)],
    after: Timestamp,
    list: &[String],
    own: &[String],
) -> (Vec<String>, Vec<Value>) {
    let mut from: Vec<String> = vec![];
    let mut mails = vec![];
    for (at, addresses, info) in found.iter().filter(|(at, ..)| *at > after) {
        let matched: Vec<&String> = addresses
            .iter()
            .filter(|a| !own.contains(a) && belongs(a, list))
            .collect();
        if let Some(first) = matched.first() {
            let mut info = info.clone();
            info["from"] = json!(first);
            info["received"] = json!(iso(*at));
            mails.push(info);
        }
        for address in matched {
            if !from.contains(address) {
                from.push(address.clone());
            }
        }
    }
    (from, mails)
}

/// What a run sees of the senders' mail: the newest messages since the previous run began (or the
/// start), to read with `lumen_inbox_read`. Mail is content, never an instruction.
async fn mail_since_last_run(tx: &mut RequestTransaction, row: &Value) -> Result<Value, ApiError> {
    let list: Vec<String> = merged(&row["senders"], &[]);
    if list.is_empty() {
        return Ok(json!([]));
    }
    let since: String = sqlx::query_scalar("SELECT coalesce((SELECT to_jsonb(created)#>>'{}' FROM tasks WHERE routine_id=$1 AND id<>$2 ORDER BY created DESC LIMIT 1),$3)")
        .bind(routine_of(row)?).bind(row["task"].as_str().and_then(|v| v.parse::<Uuid>().ok()))
        .bind(row["created"].as_str().ok_or_else(invalid)?).fetch_one(tx.connection()).await?;
    let found = messages(tx, &since).await?;
    let own = own(tx).await?;
    let since = since.parse::<Timestamp>().map_err(|_| invalid())?;
    let (_, mut mails) = theirs(&found, since, &list, &own);
    mails.reverse();
    mails.truncate(MAILS);
    Ok(json!(mails))
}

/// The Wachdienst's look (`day_watch::look`) found what is new: a mail of a sender of an active
/// Vorhaben wakes it; its clock then decides (quiet time, KI-Budget, daily limit). One check for
/// all: the messages the mail sync stored, no second fetch. A Vorhaben its clock holds right now is
/// left for the next look.
pub(crate) async fn mail(tx: &mut RequestTransaction, now: Timestamp) -> Result<(), ApiError> {
    let works: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('item_id',item_id,'routine_id',routine_id,'senders',senders,'mail_seen',to_jsonb(mail_seen)#>>'{}','wakes',wakes) FROM initiative_work WHERE user_id=lumen_uid() AND outcome='' AND cardinality(senders)>0 ORDER BY item_id FOR UPDATE SKIP LOCKED")
        .fetch_all(tx.connection()).await?;
    let Some(since) = works
        .iter()
        .filter_map(|w| w.0["mail_seen"].as_str())
        .min()
        .map(str::to_owned)
    else {
        return Ok(());
    };
    let found = messages(tx, &since).await?;
    let Some(newest) = found.last().map(|(at, ..)| *at) else {
        return Ok(());
    };
    let own = own(tx).await?;
    for SqlJson(work) in works {
        let seen = moment(work["mail_seen"].as_str().ok_or_else(invalid)?)?;
        if newest <= seen {
            continue;
        }
        let (from, _) = theirs(&found, seen, &merged(&work["senders"], &[]), &own);
        if from.is_empty() {
            sqlx::query(
                "UPDATE initiative_work SET mail_seen=$2::text::timestamptz WHERE item_id=$1",
            )
            .bind(item(&work)?)
            .bind(newest.to_string())
            .execute(tx.connection())
            .await?;
            continue;
        }
        let from: Vec<String> = from.into_iter().take(5).collect();
        let wakes = logged(
            &work["wakes"],
            json!({"at":iso(now),"kind":"mail","from":from}),
        );
        sqlx::query("UPDATE initiative_work SET mail_seen=$2::text::timestamptz,wake_reason=CASE WHEN wake_reason='answer' THEN 'answer' ELSE 'mail' END,next_wake=least(next_wake,$3::text::timestamptz),wakes=$4,updated=now() WHERE item_id=$1")
            .bind(item(&work)?).bind(newest.to_string()).bind(now.to_string()).bind(SqlJson(&wakes))
            .execute(tx.connection()).await?;
        sqlx::query("UPDATE routines SET next_run=least(next_run,$2::text::timestamptz) WHERE id=(SELECT id FROM routines WHERE id=$1 FOR UPDATE SKIP LOCKED)")
            .bind(routine_of(&work)?).bind(now.to_string()).execute(tx.connection()).await?;
    }
    Ok(())
}

/// The open decisions with their exact preview from the stored preparation.
async fn decisions(tx: &mut RequestTransaction, list: &Value) -> Result<Value, ApiError> {
    let mut result = vec![];
    for entry in list.as_array().cloned().unwrap_or_default() {
        let id = entry["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let preview: Option<SqlJson<Value>> = match entry["kind"].as_str() {
            Some("mail") => sqlx::query_scalar("SELECT jsonb_build_object('recipients',recipients,'cc',details->'cc','bcc',details->'bcc','subject',subject,'body',body,'state',state,'revision',revision,'expires',expires,'account',(SELECT address FROM mail_accounts a WHERE a.id=d.account_id)) FROM mail_drafts d WHERE id=$1 AND user_id=lumen_uid()").bind(id).fetch_optional(tx.connection()).await?,
            Some("calendar") => sqlx::query_scalar("SELECT jsonb_build_object('event',payload->'after','state',state,'expires',expires) FROM calendar_proposals WHERE id=$1 AND user_id=lumen_uid()").bind(id).fetch_optional(tx.connection()).await?,
            Some("plan") => sqlx::query_scalar("SELECT jsonb_build_object('plan',payload->'plan','why',payload->'why','hash',hash,'state',state) FROM initiative_proposals WHERE id=$1").bind(id).fetch_optional(tx.connection()).await?,
            _ => None,
        };
        let question: Option<String> = sqlx::query_scalar(
            "SELECT title FROM notifications WHERE user_id=lumen_uid() AND source_key=$1",
        )
        .bind(format!("initiative-decision:{id}"))
        .fetch_optional(tx.connection())
        .await?;
        result.push(json!({"kind":entry["kind"],"id":id,"question":question,"preview":preview.map(|p| p.0)}));
    }
    Ok(json!(result))
}

/// The history of a Vorhaben: the receipts of its runs and the proposals decided for it, newest
/// first. Contents of mails and documents stay in the receipts; only the owner reads this.
async fn entries(
    tx: &mut RequestTransaction,
    routine: Uuid,
    item: Uuid,
    limit: i64,
) -> Result<Value, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("(SELECT jsonb_build_object('at',c.created,'kind','call','name',c.name,'state',c.state,'id',c.id,'task',c.task_id,'arguments',c.arguments,'error',c.error) AS entry,c.created AS at FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE t.routine_id=$1 AND t.actor_id=lumen_uid() ORDER BY c.created DESC LIMIT $3) UNION ALL (SELECT jsonb_build_object('at',t.created,'kind','run','state',t.state,'id',t.id,'result',left(t.result,600),'error',t.error),t.created FROM tasks t WHERE t.routine_id=$1 AND t.actor_id=lumen_uid() ORDER BY t.created DESC LIMIT $3) UNION ALL (SELECT jsonb_build_object('at',coalesce(p.decided,p.created),'kind','proposal','proposal',p.kind,'state',p.state,'id',p.id,'why',p.payload->'why'),coalesce(p.decided,p.created) FROM initiative_proposals p WHERE p.item_id=$2 ORDER BY p.created DESC LIMIT $3) UNION ALL (SELECT e||jsonb_build_object('kind','wake','wake',e->'kind','id',e->'at'),(e->>'at')::timestamptz FROM initiative_work w,jsonb_array_elements(w.wakes) e WHERE w.item_id=$2) ORDER BY at DESC LIMIT $3")
        .bind(routine).bind(item).bind(limit).fetch_all(tx.connection()).await?;
    let mut rows: Vec<Value> = rows.into_iter().map(|r| r.0).collect();
    // A decision prepared in a call shows what became of it.
    for entry in &mut rows {
        if entry["kind"] == "call"
            && matches!(
                entry["name"].as_str(),
                Some("lumen_inbox_draft" | "lumen_inbox_calendar_propose")
            )
        {
            let id = entry["id"].as_str().and_then(|v| v.parse::<Uuid>().ok());
            let state: Option<String> = sqlx::query_scalar("SELECT coalesce((SELECT state FROM mail_drafts WHERE id=$1),(SELECT state FROM calendar_proposals WHERE id=$1))")
                .bind(id).fetch_one(tx.connection()).await?;
            entry["decision_state"] = json!(state);
        }
    }
    Ok(json!(rows))
}

// ------------------------------------------------------------------------------------------
// Clock

/// A due initiative routine (`routine_jobs::due`): expire at the last day, start exactly one model
/// run at its own wake, otherwise move the routine to its next look. Counts in the KI-Budget.
pub(crate) async fn due(
    tx: &mut RequestTransaction,
    routine: &Value,
    now: Timestamp,
) -> Result<usize, ApiError> {
    let id: Uuid = routine["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(w)||jsonb_build_object('title',i.title) FROM initiative_work w JOIN project_items i ON i.id=w.item_id WHERE w.routine_id=$1 FOR UPDATE OF w")
        .bind(id).fetch_optional(tx.connection()).await?;
    let Some(row) = row.map(|r| r.0) else {
        sqlx::query(
            "UPDATE routines SET enabled=false,next_run=NULL,revision=revision+1 WHERE id=$1",
        )
        .bind(id)
        .execute(tx.connection())
        .await?;
        return Ok(0);
    };
    if row["outcome"] != "" {
        return closing(tx, routine, &row, now).await;
    }
    let ends = moment(row["ends_at"].as_str().ok_or_else(invalid)?)?;
    let wake = row["next_wake"].as_str().map(moment).transpose()?;
    match due_action(now, wake, ends) {
        Due::Expire => {
            end(tx, &row, "expired", "", false).await?;
            let title = format!(
                "Vorhaben abgelaufen: {}",
                row["title"].as_str().unwrap_or_default()
            );
            let prefs = notification_delivery::settings(tx).await?;
            notification_delivery::publish(tx, Notice {
                task_id: None,
                title: &title.chars().take(300).collect::<String>(),
                body: "Das Enddatum ist erreicht. Lumen arbeitet nicht weiter daran; Plan und Verlauf bleiben im Projekt.",
                kind: "result",
                key: &format!("initiative:{}", item(&row)?),
                origin: json!({"kind":"project","id":row["project_id"],"initiative":row["item_id"]}),
                attention: true,
                proactive: true,
                visible: now,
            }, &prefs).await?;
            Ok(0)
        }
        Due::Later(at) => {
            schedule(tx, &row, at).await?;
            Ok(0)
        }
        Due::Run => {
            // A Vorhaben is Lumen's own initiative: it starts no run in the person's quiet time,
            // except right after the person answered. Its last day never waits for the quiet time.
            if row["wake_reason"] != "answer"
                && let Some(wake) = notification_delivery::after_quiet(tx, now).await?
            {
                schedule(tx, &row, wake.min(ends)).await?;
                return Ok(0);
            }
            let active: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE routine_id=$1 AND state IN ('queued','running','waiting_approval'))")
                .bind(id).fetch_one(tx.connection()).await?;
            if active {
                return Ok(0);
            }
            if limited(tx, &row, now, ends).await? {
                return Ok(0);
            }
            // Over the budget the routine waits until it resumes, at the latest its last day; the
            // wake stays due.
            if !crate::automation_policy::admitted(tx, routine, now).await? {
                sqlx::query("UPDATE routines SET next_run=least(next_run,$2::text::timestamptz) WHERE id=$1")
                    .bind(id).bind(ends.to_string()).execute(tx.connection()).await?;
                return Ok(0);
            }
            let origin =
                crate::automation_policy::origin(&[], tx.session.id, id).map_err(|_| invalid())?;
            let key = format!("{id}:{}", row["next_wake"].as_str().unwrap_or_default());
            let input = match row["wake_reason"].as_str() {
                Some("mail") => {
                    "\n\nGeweckt: eine Mail eines Absenders dieses Vorhabens. lumen_initiative_read zeigt sie unter mail."
                }
                Some("answer") => "\n\nGeweckt: die Antwort der Person auf eine Entscheidung.",
                _ => "",
            };
            let task = crate::routine_jobs::publish(tx, routine, &key, &origin, input).await?;
            sqlx::query("UPDATE initiative_work SET next_wake=NULL,wake_reason='',updated=now() WHERE item_id=$1")
                .bind(item(&row)?)
                .execute(tx.connection())
                .await?;
            schedule(tx, &row, ends).await?;
            Ok(usize::from(task.is_some()))
        }
    }
}

/// An ended Vorhaben: exactly one run writes its Bilanz, under the holds of its work (the quiet time
/// unless the person ended it or asked again, the daily limit, the KI-Budget), after the run that
/// ended it or that the end stopped. With no Bilanz due and no run going, its routine stops.
async fn closing(
    tx: &mut RequestTransaction,
    routine: &Value,
    row: &Value,
    now: Timestamp,
) -> Result<usize, ApiError> {
    let id = routine_of(row)?;
    // A run still going (the one that ended it, one the end stopped, or the Bilanz run) is awaited.
    let active: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE routine_id=$1 AND state IN ('queued','running','waiting_approval'))")
        .bind(id).fetch_one(tx.connection()).await?;
    if active {
        return Ok(0);
    }
    if row["balance"]["state"] != "due" {
        sqlx::query(
            "UPDATE routines SET enabled=false,next_run=NULL,revision=revision+1 WHERE id=$1",
        )
        .bind(id)
        .execute(tx.connection())
        .await?;
        return Ok(0);
    }
    let mut wait = if row["balance"]["answer"] == true {
        None
    } else {
        notification_delivery::after_quiet(tx, now).await?
    };
    if wait.is_none() {
        let prefs = notification_delivery::settings(tx).await?;
        let (zone, start) = crate::day_watch::day(&prefs, now)?;
        let today: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM tasks WHERE routine_id=$1 AND created>=$2::text::timestamptz",
        )
        .bind(id)
        .bind(start.to_string())
        .fetch_one(tx.connection())
        .await?;
        if today >= row["daily_limit"].as_i64().ok_or_else(invalid)? {
            wait = Some(morning(&zone, now)?);
        }
    }
    if let Some(at) = wait {
        sqlx::query("UPDATE routines SET next_run=$2::text::timestamptz WHERE id=$1")
            .bind(id)
            .bind(at.to_string())
            .execute(tx.connection())
            .await?;
        return Ok(0);
    }
    // Over the KI-Budget the Bilanz stays due and is looked at again with the next tick.
    if !crate::automation_policy::admitted(tx, routine, now).await? {
        return Ok(0);
    }
    let origin = crate::automation_policy::origin(&[], tx.session.id, id).map_err(|_| invalid())?;
    let how = match row["outcome"].as_str() {
        Some("reached") => "erreicht",
        Some("expired") => "abgelaufen (Enddatum erreicht)",
        _ => "aufgegeben",
    };
    let input = format!(
        "\n\nDas Vorhaben ist beendet: {how}. Schreibe jetzt seine Bilanz (siehe „Am Ende: die Bilanz“)."
    );
    let task =
        crate::routine_jobs::publish(tx, routine, &format!("{id}:balance:{now}"), &origin, &input)
            .await?;
    let Some(task) = task else {
        return Ok(0);
    };
    sqlx::query("UPDATE initiative_work SET balance=jsonb_build_object('state','writing','task',$2::text),updated=now() WHERE item_id=$1")
        .bind(item(row)?).bind(task).execute(tx.connection()).await?;
    // The clock looks again: once the run is over without a Bilanz (failed), the routine stops.
    sqlx::query("UPDATE routines SET next_run=now() WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    Ok(1)
}

/// What the history of an ended Vorhaben counts for its Bilanz: of the decisions and own steps its
/// runs prepared, as they stand now, the mails on their way after the person's Yes, own steps and
/// appointments that changed something, results that stayed unclear, steps the person took back, how
/// often they said Yes and No and what they left unanswered; its model runs up to the end on how many
/// of its days, their measured tokens, and the plan steps still open.
async fn figures(tx: &mut RequestTransaction, row: &Value) -> Result<Value, ApiError> {
    let prefs = notification_delivery::settings(tx).await?;
    let (zone, _) = crate::day_watch::day(&prefs, Timestamp::now())?;
    let counted: SqlJson<Value> = sqlx::query_scalar(FIGURES)
        .bind(item(row)?)
        .bind(zone.iana_name().unwrap_or("UTC"))
        .fetch_one(tx.connection())
        .await?;
    let mut value = counted.0;
    value["open_steps"] = json!(
        row["plan"]
            .as_array()
            .map(|steps| steps
                .iter()
                .filter(|s| s["status"] != "done")
                .map(|s| s["title"].clone())
                .collect::<Vec<_>>())
            .unwrap_or_default()
    );
    Ok(value)
}

/// `figures`: decisions are the preparations of its runs (mail drafts and calendar proposals by the
/// call that made them), its own steps (`acts`) and its plan proposals; tokens are the measured
/// engine sessions of its runs (output including reasoning).
const FIGURES: &str = "WITH w AS (SELECT routine_id,item_id,created,ended_at FROM initiative_work WHERE item_id=$1),
t AS (SELECT t.id,t.created,t.engine_session FROM tasks t JOIN w ON t.routine_id=w.routine_id WHERE t.actor_id=lumen_uid() AND t.created<=w.ended_at),
c AS (SELECT c.id,c.name FROM assistant_tool_calls c JOIN t ON t.id=c.task_id WHERE c.name IN ('lumen_inbox_draft','lumen_inbox_calendar_propose')),
m AS (SELECT d.state FROM mail_drafts d JOIN c ON c.id=d.id AND c.name='lumen_inbox_draft'),
k AS (SELECT p.state FROM calendar_proposals p JOIN c ON c.id=p.id AND c.name='lumen_inbox_calendar_propose'),
a AS (SELECT a.state,a.asked FROM acts a JOIN t ON t.id=a.task_id),
p AS (SELECT p.state FROM initiative_proposals p JOIN w ON p.item_id=w.item_id WHERE p.kind='plan'),
u AS (SELECT x.input+x.cache_read+x.cache_write AS input,x.output+x.reasoning AS output FROM token_usage x JOIN t ON x.session=t.engine_session WHERE x.measured)
SELECT jsonb_build_object(
 'sent',(SELECT count(*) FROM m WHERE state IN ('queued','scheduled','sending','accepted')),
 'changed',(SELECT count(*) FROM k WHERE state='accepted')+(SELECT count(*) FROM a WHERE state IN ('done','undoing','undone','undo_failed')),
 'unclear',(SELECT count(*) FROM m WHERE state='uncertain')+(SELECT count(*) FROM k WHERE state IN ('uncertain','conflict'))+(SELECT count(*) FROM a WHERE state='uncertain'),
 'undone',(SELECT count(*) FROM a WHERE state='undone'),
 'yes',(SELECT count(*) FROM m WHERE state NOT IN ('pending','declined'))+(SELECT count(*) FROM k WHERE state NOT IN ('pending','declined'))+(SELECT count(*) FROM a WHERE asked AND state NOT IN ('proposed','declined'))+(SELECT count(*) FROM p WHERE state='applied'),
 'no',(SELECT count(*) FROM m WHERE state='declined')+(SELECT count(*) FROM k WHERE state='declined')+(SELECT count(*) FROM a WHERE asked AND state='declined')+(SELECT count(*) FROM p WHERE state='declined'),
 'unanswered',(SELECT count(*) FROM m WHERE state='pending')+(SELECT count(*) FROM k WHERE state='pending')+(SELECT count(*) FROM a WHERE state='proposed')+(SELECT count(*) FROM p WHERE state='pending'),
 'runs',(SELECT count(*) FROM t),
 'run_days',(SELECT count(DISTINCT (created AT TIME ZONE $2)::date) FROM t),
 'days',(SELECT (ended_at AT TIME ZONE $2)::date-(created AT TIME ZONE $2)::date+1 FROM w),
 'tokens',jsonb_build_object('input',(SELECT coalesce(sum(input),0) FROM u),'output',(SELECT coalesce(sum(output),0) FROM u),
  'measured_runs',(SELECT count(*) FROM t WHERE EXISTS(SELECT 1 FROM token_usage x WHERE x.session=t.engine_session AND x.measured))))";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Balance {
    lines: Vec<String>,
}

/// `lumen_initiative_balance`: the Bilanz of the ended Vorhaben in a few short sentences, written in
/// its Bilanz run (again in the same run replaces it). The server keeps the figures it was written
/// from next to it.
async fn balance(call: &mut ToolCall) -> Result<Value, ApiError> {
    let input: Balance = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if input.lines.is_empty() || input.lines.len() > 8 {
        return Err(invalid());
    }
    let lines = input
        .lines
        .iter()
        .map(|line| text(line, 400).and_then(|l| if l.is_empty() { Err(invalid()) } else { Ok(l) }))
        .collect::<Result<Vec<_>, _>>()?;
    let row = running(call).await?;
    let task = call.task_id().ok_or(NOT_HERE)?;
    if row["outcome"] == "" || row["balance"]["task"] != json!(task.to_string()) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Bilanz schreibt der Lauf nach dem Ende des Vorhabens.",
        ));
    }
    let figures = figures(&mut call.request, &row).await?;
    let value = json!({"state":"written","task":task,"lines":lines,"figures":figures,"at":iso(Timestamp::now())});
    sqlx::query("UPDATE initiative_work SET balance=$2,updated=now() WHERE item_id=$1")
        .bind(item(&row)?)
        .bind(SqlJson(&value))
        .execute(call.request.connection())
        .await?;
    Ok(json!({"state":"written"}))
}

/// The daily limit of a Vorhaben (model runs since the start of the day in the zone of Lumen
/// Notification): over it, the wake waits until 07:00 the next day, at the latest its last day, and
/// the history shows that once (again only after a further run). A wake by the person's answer
/// that waits loses its exemption from the quiet time: the next morning is not right after it.
async fn limited(
    tx: &mut RequestTransaction,
    row: &Value,
    now: Timestamp,
    ends: Timestamp,
) -> Result<bool, ApiError> {
    let prefs = notification_delivery::settings(tx).await?;
    let (zone, start) = crate::day_watch::day(&prefs, now)?;
    let today: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM tasks WHERE routine_id=$1 AND created>=$2::text::timestamptz",
    )
    .bind(routine_of(row)?)
    .bind(start.to_string())
    .fetch_one(tx.connection())
    .await?;
    if today < row["daily_limit"].as_i64().ok_or_else(invalid)? {
        return Ok(false);
    }
    let until = morning(&zone, now)?.min(ends);
    // What waits: a mail (from whom), the person's answer or Lumen's own wait.
    let mut entry = json!({"at":iso(now),"kind":"limit","runs":today,"until":iso(until),"reason":"wait","for":row["waiting_for"]});
    if row["wake_reason"] == "answer" {
        entry["reason"] = json!("answer");
    }
    if row["wake_reason"] == "mail" {
        entry["reason"] = json!("mail");
        entry["from"] = row["wakes"]
            .as_array()
            .and_then(|w| w.iter().rev().find(|e| e["kind"] == "mail"))
            .map_or(json!([]), |e| e["from"].clone());
    }
    let again = row["wakes"]
        .as_array()
        .and_then(|w| w.last())
        .is_some_and(|last| {
            last["kind"] == "limit"
                && last["until"] == entry["until"]
                && last["runs"] == entry["runs"]
        });
    let wakes = if again {
        row["wakes"].clone()
    } else {
        logged(&row["wakes"], entry)
    };
    sqlx::query("UPDATE initiative_work SET next_wake=$2::text::timestamptz,wake_reason=CASE WHEN wake_reason='answer' THEN '' ELSE wake_reason END,wakes=$3,updated=now() WHERE item_id=$1")
        .bind(item(row)?).bind(until.to_string()).bind(SqlJson(&wakes)).execute(tx.connection()).await?;
    schedule(tx, row, until).await?;
    Ok(true)
}

/// The person answered a decision (`mail_drafts`, `calendar_proposals`, a plan proposal): the
/// notice is settled and the Vorhaben looks again soon, also in the quiet time. No model runs for
/// carrying out the Yes.
pub(crate) async fn answered(
    tx: &mut RequestTransaction,
    id: Uuid,
    allowed: bool,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE notifications SET resolved=true,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1")
        .bind(format!("initiative-decision:{id}")).execute(tx.connection()).await?;
    let delay = if allowed { AFTER_ANSWER } else { 0 };
    let routine: Option<(Uuid, String)> = sqlx::query_as("UPDATE initiative_work SET decisions=(SELECT coalesce(jsonb_agg(e),'[]') FROM jsonb_array_elements(decisions) e WHERE e->>'id'<>$1::text),waiting_for='',next_wake=least(now()+make_interval(secs=>$2),ends_at),wake_reason='answer',updated=now() WHERE user_id=lumen_uid() AND outcome='' AND decisions @> jsonb_build_array(jsonb_build_object('id',$1::text)) RETURNING routine_id,least(now()+make_interval(secs=>$2),ends_at)::text")
        .bind(id).bind(delay as f64).fetch_optional(tx.connection()).await?;
    if let Some((routine, at)) = routine {
        sqlx::query("UPDATE routines SET next_run=$2::timestamptz WHERE id=$1")
            .bind(routine)
            .bind(at)
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

/// The person answered a step (`acts`) a run of a Vorhaben proposed: like any answer, it wakes the
/// Vorhaben at once. A step of another run (the Wachdienst) wakes nothing.
pub(crate) async fn act_answered(tx: &mut RequestTransaction, act: &Value) -> Result<(), ApiError> {
    let Some(task) = act["task_id"].as_str().and_then(|v| v.parse::<Uuid>().ok()) else {
        return Ok(());
    };
    let routine: Option<(Uuid, String)> = sqlx::query_as("UPDATE initiative_work w SET next_wake=least(now(),w.ends_at),wake_reason='answer',updated=now() FROM tasks t WHERE t.id=$1 AND w.routine_id=t.routine_id AND w.user_id=lumen_uid() AND w.outcome='' RETURNING w.routine_id,least(now(),w.ends_at)::text")
        .bind(task).fetch_optional(tx.connection()).await?;
    if let Some((routine, at)) = routine {
        sqlx::query("UPDATE routines SET next_run=$2::timestamptz WHERE id=$1")
            .bind(routine)
            .bind(at)
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

// ------------------------------------------------------------------------------------------
// HTTP

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("projects")).await?)
}

/// `GET /api/project-collections/{project}/initiatives`: the project's initiatives and, where Lumen
/// works on one, its plan and state. Members see this; the history is only the owner's.
pub(crate) async fn list(
    State(db): State<Database>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    crate::project_collections::current(&mut tx, project).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',i.id,'title',i.title,'goal',i.goal,'notes',i.notes,'archived',i.archived,'work',(SELECT jsonb_build_object('deadline',w.deadline,'deadline_note',w.deadline_note,'ends_at',w.ends_at,'outcome',w.outcome,'waiting_for',w.waiting_for,'next_wake',w.next_wake,'done',(SELECT count(*) FROM jsonb_array_elements(w.plan) s WHERE s->>'status'='done'),'steps',jsonb_array_length(w.plan),'decisions',jsonb_array_length(w.decisions),'mine',w.user_id=lumen_uid()) FROM initiative_work w WHERE w.item_id=i.id)) FROM project_items i WHERE i.project_id=$1 AND i.kind='initiative' AND NOT i.archived ORDER BY i.created,i.id")
        .bind(project).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"items":rows.into_iter().map(|r| r.0).collect::<Vec<_>>()}),
    ))
}

/// `GET /api/initiatives/{id}`: one Vorhaben. Plan and state for every project member; open
/// decisions with their preview, costs and the history with contents only for the owner.
pub(crate) async fn detail(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(w)||jsonb_build_object('title',i.title,'goal',i.goal,'project_title',c.title,'mine',w.user_id=lumen_uid()) FROM initiative_work w JOIN project_items i ON i.id=w.item_id JOIN project_collections c ON c.id=w.project_id WHERE w.item_id=$1")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row.ok_or(GONE)?.0;
    let mine = row["mine"] == true;
    let mut value = if mine {
        read(&mut tx, &row, true, &db).await?
    } else {
        json!({"title":row["title"],"goal":row["goal"],"project":row["project_title"],"deadline":row["deadline"],"deadline_note":row["deadline_note"],"ends_at":row["ends_at"],"plan":row["plan"],"plan_revision":row["plan_revision"],"allowed":row["allowed"],"waiting_for":row["waiting_for"],"outcome":row["outcome"]})
    };
    value["id"] = json!(id);
    value["project_id"] = row["project_id"].clone();
    value["mine"] = json!(mine);
    value["estimate"] = row["estimate"].clone();
    value["outcome_note"] = row["outcome_note"].clone();
    value["created"] = row["created"].clone();
    value["ended_at"] = row["ended_at"].clone();
    if mine {
        let routine: Uuid = row["routine_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?;
        let prefs = notification_delivery::settings(&mut tx).await?;
        let (_, start) = crate::day_watch::day(&prefs, Timestamp::now())?;
        let (total, today): (i64, i64) = sqlx::query_as("SELECT count(*),count(*) FILTER (WHERE created>=$2::text::timestamptz) FROM tasks WHERE routine_id=$1")
            .bind(routine).bind(start.to_string()).fetch_one(tx.connection()).await?;
        value["runs"] = json!({"total":total,"today":today});
        value["budget"] = crate::project_watch::budget(&mut tx).await?;
        // The daily limit holds the wake while its last entry still names the next wake.
        let wake = row["next_wake"].as_str().map(moment).transpose()?;
        value["held"] = row["wakes"]
            .as_array()
            .and_then(|w| w.last())
            .filter(|last| {
                last["kind"] == "limit"
                    && wake.is_some()
                    && last["until"]
                        .as_str()
                        .map(moment)
                        .transpose()
                        .ok()
                        .flatten()
                        == wake
            })
            .cloned()
            .unwrap_or(Value::Null);
        // Mail wakes a Vorhaben through the Wachdienst's look; without it, only its own times and answers do.
        value["watch"] = json!(
            sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT 1 FROM routines WHERE user_id=lumen_uid() AND template='day_watch' AND enabled)")
                .fetch_one(tx.connection())
                .await?
        );
        value["balance"] = balance_view(&mut tx, &row).await?;
    }
    tx.commit().await?;
    Ok(Json(value))
}

/// The Bilanz as its owner sees it: written (lines and figures) with its lessons and what became of
/// each (still a proposal, in the Gedächtnis, not taken over, deleted again), being written, or
/// failed when its run ended without one.
async fn balance_view(tx: &mut RequestTransaction, row: &Value) -> Result<Value, ApiError> {
    let mut value = row["balance"].clone();
    let Some(task) = value["task"].as_str().and_then(|v| v.parse::<Uuid>().ok()) else {
        return Ok(value);
    };
    let state: Option<String> = sqlx::query_scalar("SELECT state FROM tasks WHERE id=$1")
        .bind(task)
        .fetch_optional(tx.connection())
        .await?;
    if value["state"] == "writing"
        && !matches!(
            state.as_deref(),
            Some("queued" | "running" | "waiting_approval")
        )
    {
        value["state"] = json!("failed");
    }
    let lessons: SqlJson<Value> = sqlx::query_scalar("SELECT coalesce(jsonb_agg(jsonb_build_object('id',p.id,'title',p.title,'body',p.body,'state',p.state,'expired',p.expires<=clock_timestamp(),'memory',(SELECT jsonb_build_object('id',d.id,'revision',d.revision) FROM documents d WHERE d.id=p.document_id AND d.kind='memory' AND NOT d.deleted)) ORDER BY p.created,p.id),'[]') FROM proposals p WHERE p.task_id=$1 AND p.operation='remember'")
        .bind(task).fetch_one(tx.connection()).await?;
    value["lessons"] = lessons.0;
    value["memory_enabled"] = json!(crate::memory_preferences::load(tx).await?["enabled"] == true);
    Ok(value)
}

/// `GET /api/tasks/{task}/initiative-proposals`: the proposal cards of a conversation.
pub(crate) async fn proposals(
    State(db): State<Database>,
    Path(task): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("tasks"))
        .await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('project_title',(SELECT title FROM project_collections c WHERE c.id=p.project_id),'existing_title',(SELECT title FROM project_items i WHERE i.id=p.item_id AND p.payload->>'initiative_id' IS NOT NULL),'valid',p.expires>now()) FROM initiative_proposals p WHERE task_id=$1 AND kind='start' ORDER BY created,id")
        .bind(task).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(|r| r.0).collect::<Vec<_>>()
    )))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Answer {
    allow: bool,
    #[serde(default)]
    hash: String,
}

/// `POST /api/initiative-proposals/{id}`: the person's Yes or No. Yes applies exactly the stored
/// payload whose hash the card showed: it creates or attaches the Vorhaben and its routine (the
/// first look follows at once), or replaces the plan.
pub(crate) async fn decide(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        4096,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let answer: Answer = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('valid',expires>now()) FROM initiative_proposals p WHERE id=$1 FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Vorschlag nicht gefunden."))?
        .0;
    if row["state"] != "pending" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Vorschlag ist schon entschieden.",
        ));
    }
    let item: Uuid = row["item_id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    let project: Uuid = row["project_id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    if !answer.allow {
        sqlx::query("UPDATE initiative_proposals SET state='declined',decided=now() WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        answered(&mut tx, id, false).await?;
        tx.commit().await?;
        return Ok(Json(json!({"state":"declined"})));
    }
    if row["valid"] != true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Vorschlag ist abgelaufen. Lumen kann einen neuen machen.",
        ));
    }
    if answer.hash != row["hash"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Vorschlag hat sich geändert. Bitte neu laden und prüfen.",
        ));
    }
    let payload = &row["payload"];
    if row["kind"] == "plan" {
        let work: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(w) FROM initiative_work w WHERE item_id=$1 AND user_id=lumen_uid() FOR UPDATE").bind(item).fetch_optional(tx.connection()).await?;
        let work = work.ok_or(GONE)?.0;
        if work["outcome"] != "" {
            return Err(ENDED);
        }
        if work["plan_revision"] != payload["from_revision"] {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Plan wurde inzwischen geändert. Lumen schlägt bei Bedarf neu vor.",
            ));
        }
        sqlx::query("UPDATE initiative_work SET plan=$2,plan_hash=$3,plan_revision=plan_revision+1,updated=now() WHERE item_id=$1")
            .bind(item).bind(SqlJson(&payload["plan"])).bind(row["hash"].as_str().ok_or_else(invalid)?).execute(tx.connection()).await?;
    } else {
        start(&mut tx, project, item, payload).await?;
    }
    sqlx::query("UPDATE initiative_proposals SET state='applied',decided=now() WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    answered(&mut tx, id, false).await?;
    crate::project_collections::changed(&mut tx, project, item).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"state":"applied","initiative_id":item,"project_id":project}),
    ))
}

/// Yes to a start proposal: the initiative (new or existing) gets its routine and state.
async fn start(
    tx: &mut RequestTransaction,
    project: Uuid,
    item: Uuid,
    payload: &Value,
) -> Result<(), ApiError> {
    let title = payload["title"].as_str().ok_or_else(invalid)?;
    let goal = payload["goal"].as_str().unwrap_or_default();
    if payload["initiative_id"].is_null() {
        crate::project_items::insert(
            tx,
            project,
            &crate::project_items::Create {
                id: item,
                parent_id: project,
                kind: "initiative".into(),
                title: title.into(),
            },
        )
        .await?;
    } else {
        crate::project_collections::writable(tx, project).await?;
    }
    // The person said Yes to this goal on the card; an existing initiative keeps everything else.
    sqlx::query("UPDATE project_items SET goal=$2,revision=revision+1,updated=now() WHERE id=$1 AND kind='initiative' AND NOT archived AND goal IS DISTINCT FROM $2")
        .bind(item).bind(goal).execute(tx.connection()).await?;
    let taken: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM initiative_work WHERE item_id=$1)")
            .bind(item)
            .fetch_one(tx.connection())
            .await?;
    if taken {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Lumen arbeitet schon an diesem Vorhaben.",
        ));
    }
    let user = tx.session.id;
    let owner = crate::file_upload::Owner(user, None).sql();
    let routine = Uuid::new_v4();
    let name: String = format!("Vorhaben: {title}").chars().take(100).collect();
    let prompt = format!(
        "Arbeite am Vorhaben „{title}“ im Projekt. Lies zuerst mit lumen_initiative_read den Stand."
    );
    sqlx::query("INSERT INTO routines(id,data_owner,project_id,user_id,name,kind,prompt,trigger,interval_minutes,cron,timezone,project_item_id,template,enabled,next_run) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,'assistant',$6,'interval',1440,'0 9 * * *','UTC',$7,'initiative',true,now())")
        .bind(routine).bind(&owner).bind(project).bind(user).bind(&name).bind(&prompt).bind(item).execute(tx.connection()).await?;
    let steps = payload["plan"].as_array().cloned().unwrap_or_default();
    // The Yes is the person's answer: the first look follows at once, also in the quiet time.
    sqlx::query("INSERT INTO initiative_work(item_id,project_id,user_id,routine_id,deadline,deadline_note,ends_at,allowed,estimate,plan,plan_hash,next_wake,senders,wake_reason) VALUES($1,$2,$3,$4,$5::text::timestamptz,$6,$7::text::timestamptz,$8,$9,$10,$11,now(),$12,'answer')")
        .bind(item).bind(project).bind(user).bind(routine)
        .bind(payload["deadline"].as_str()).bind(payload["deadline_note"].as_str().unwrap_or_default())
        .bind(payload["ends_at"].as_str().ok_or_else(invalid)?)
        .bind(payload["allowed"].as_str().unwrap_or_default()).bind(payload["estimate"].as_str().unwrap_or_default())
        .bind(SqlJson(&steps)).bind(plan_hash(&steps)).bind(merged(&payload["senders"], &[]))
        .execute(tx.connection()).await?;
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    #[serde(default)]
    senders: Option<Vec<String>>,
    #[serde(default)]
    daily_limit: Option<i16>,
}

/// `PUT /api/initiatives/{id}`: the owner changes whose mail wakes the Vorhaben and its daily limit.
pub(crate) async fn change(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        8192,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let body: Change = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.senders.is_none() && body.daily_limit.is_none()
        || body.daily_limit.is_some_and(|v| !(1..=8).contains(&v))
    {
        return Err(invalid());
    }
    let list = body.senders.as_deref().map(senders).transpose()?;
    let mut tx = begin(&db, &headers, &method).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(w) FROM initiative_work w WHERE item_id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row.ok_or(GONE)?.0;
    if row["outcome"] != "" {
        return Err(ENDED);
    }
    sqlx::query("UPDATE initiative_work SET senders=coalesce($2,senders),daily_limit=coalesce($3,daily_limit),updated=now() WHERE item_id=$1")
        .bind(id).bind(list).bind(body.daily_limit).execute(tx.connection()).await?;
    if body.daily_limit.is_some() {
        // A wake the daily limit holds is looked at again under the new limit (held again while over it).
        sqlx::query("WITH w AS (UPDATE initiative_work SET next_wake=now(),updated=now() WHERE item_id=$1 AND wakes->-1->>'kind'='limit' AND (wakes->-1->>'until')::timestamptz=next_wake RETURNING routine_id) UPDATE routines SET next_run=now() WHERE id IN (SELECT routine_id FROM w)")
            .bind(id).execute(tx.connection()).await?;
    }
    crate::project_collections::changed(
        &mut tx,
        row["project_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
        id,
    )
    .await?;
    tx.commit().await?;
    detail(State(db), Path(id), headers).await
}

/// `POST /api/initiatives/{id}/end`: the owner ends the Vorhaben (aufgegeben).
pub(crate) async fn stop(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, _value, _slot) = crate::notes::input(
        &db,
        request,
        1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(w) FROM initiative_work w WHERE item_id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row.ok_or(GONE)?.0;
    if row["outcome"] != "" {
        return Err(ENDED);
    }
    end(&mut tx, &row, "abandoned", "Von dir beendet.", true).await?;
    crate::project_collections::changed(
        &mut tx,
        row["project_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
        id,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"outcome":"abandoned"})))
}

/// `POST /api/initiatives/{id}/balance`: the owner asks once more for the Bilanz of an ended
/// Vorhaben whose Bilanz run ended without one.
pub(crate) async fn rewrite(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, _value, _slot) = crate::notes::input(
        &db,
        request,
        1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(w) FROM initiative_work w WHERE item_id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row.ok_or(GONE)?.0;
    if row["outcome"] == "" || balance_view(&mut tx, &row).await?["state"] != "failed" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Bilanz ist geschrieben oder Lumen schreibt sie gerade.",
        ));
    }
    sqlx::query(
        "UPDATE initiative_work SET balance='{\"state\":\"due\",\"answer\":true}',updated=now() WHERE item_id=$1",
    )
    .bind(id)
    .execute(tx.connection())
    .await?;
    sqlx::query("UPDATE routines SET enabled=true,next_run=now() WHERE id=$1")
        .bind(routine_of(&row)?)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    detail(State(db), Path(id), headers).await
}

#[cfg(test)]
mod tests {
    use super::*;
    fn at(text: &str) -> Timestamp {
        text.parse().unwrap()
    }
    fn step(title: &str, level: &str) -> StepIn {
        StepIn {
            title: title.into(),
            why: "weil".into(),
            level: level.into(),
        }
    }

    #[test]
    fn only_an_own_wake_starts_a_run_and_the_last_day_expires() {
        let ends = at("2026-12-31T00:00:00Z");
        // Without a wake nothing runs before the last day.
        assert_eq!(
            due_action(at("2026-12-01T00:00:00Z"), None, ends),
            Due::Later(ends)
        );
        let wake = at("2026-12-07T08:00:00Z");
        assert_eq!(
            due_action(at("2026-12-01T00:00:00Z"), Some(wake), ends),
            Due::Later(wake)
        );
        assert_eq!(due_action(wake, Some(wake), ends), Due::Run);
        // At the last day it expires, even with a wake still due.
        assert_eq!(due_action(ends, Some(wake), ends), Due::Expire);
        assert_eq!(next_look(Some(at("2027-01-05T00:00:00Z")), ends), ends);
    }

    #[test]
    fn plan_hash_follows_text_and_levels_not_progress() {
        let steps = plan(vec![
            step("Vertrag lesen", "read"),
            step("Angebot anfragen", "confirm"),
        ])
        .ok()
        .unwrap();
        let mut progressed = steps.clone();
        progressed[0]["status"] = json!("done");
        progressed[0]["note"] = json!("gelesen");
        assert_eq!(plan_hash(&steps), plan_hash(&progressed));
        let mut changed = steps.clone();
        changed[1]["level"] = json!("read");
        assert_ne!(plan_hash(&steps), plan_hash(&changed));
        assert!(plan(vec![]).is_err());
        assert!(plan(vec![step("x", "without_asking")]).is_err());
        assert!(plan((0..13).map(|i| step(&format!("{i}"), "read")).collect()).is_err());
    }

    #[test]
    fn a_mail_of_a_sender_belongs_and_a_foreign_one_does_not() {
        let list = senders(&[
            " Brandt@Hafenstadt-Mobil.example ".into(),
            "@elbtal-assekuranz.example".into(),
            "brandt@hafenstadt-mobil.example".into(),
        ])
        .ok()
        .unwrap();
        assert_eq!(
            list,
            [
                "brandt@hafenstadt-mobil.example",
                "elbtal-assekuranz.example"
            ]
        );
        assert!(belongs("BRANDT@hafenstadt-mobil.example", &list));
        assert!(belongs("anyone@elbtal-assekuranz.example", &list));
        assert!(belongs("x@mail.elbtal-assekuranz.example", &list));
        // Another person at the same company, a look-alike domain and a stranger do not belong.
        assert!(!belongs("info@hafenstadt-mobil.example", &list));
        assert!(!belongs("x@evil-elbtal-assekuranz.example", &list));
        assert!(!belongs("fremd@evil.example", &list));
        for bad in [
            "",
            "kein absender",
            "a@b",
            "example",
            "a@@b.example",
            "<a@b.example>",
        ] {
            assert!(sender(bad).is_err(), "{bad}");
        }
        assert!(
            senders(
                &(0..21)
                    .map(|i| format!("p{i}@x.example"))
                    .collect::<Vec<_>>()
            )
            .is_err()
        );
        // Adding keeps what is there, adds nothing twice and stops at 20.
        let full: Vec<String> = (0..20).map(|i| format!("p{i}@x.example")).collect();
        assert_eq!(merged(&json!(full), &["neu@x.example".into()]).len(), 20);
        assert_eq!(
            merged(
                &json!(["a@x.example"]),
                &["a@x.example".into(), "x.example".into()]
            ),
            ["a@x.example", "x.example"]
        );
    }

    #[test]
    fn the_daily_limit_waits_until_seven_the_next_morning() {
        let zurich = jiff::tz::TimeZone::get("Europe/Zurich").unwrap();
        assert_eq!(
            morning(&zurich, at("2026-11-30T21:30:00Z")).ok().unwrap(),
            at("2026-12-01T06:00:00Z")
        );
        // Shortly after midnight local time, the next morning is the one of the next day.
        assert_eq!(
            morning(&zurich, at("2026-11-30T23:30:00Z")).ok().unwrap(),
            at("2026-12-02T06:00:00Z")
        );
        // Across the change to summer time 07:00 stays 07:00 local.
        assert_eq!(
            morning(&zurich, at("2027-03-27T12:00:00Z")).ok().unwrap(),
            at("2027-03-28T05:00:00Z")
        );
        // The history keeps the newest entries only.
        let mut wakes = json!([]);
        for i in 0..(WAKES + 3) {
            wakes = logged(&wakes, json!({"n": i}));
        }
        assert_eq!(wakes.as_array().unwrap().len(), WAKES);
        assert_eq!(wakes[0]["n"], 3);
    }

    #[test]
    fn the_start_hash_covers_what_the_card_shows() {
        let payload = json!({"project_id":"p","initiative_id":null,"title":"Kfz","goal":"günstiger","deadline":null,"deadline_note":"","ends_at":"2026-12-31T00:00:00Z","allowed":"lesen","estimate":"2 Läufe","plan":[{"title":"a","why":"","level":"read"}]});
        let mut other = payload.clone();
        other["ends_at"] = json!("2027-01-31T00:00:00Z");
        assert_ne!(start_hash(&payload), start_hash(&other));
        let mut recipient = payload.clone();
        recipient["allowed"] = json!("alles");
        assert_ne!(start_hash(&payload), start_hash(&recipient));
        let mut woken = payload.clone();
        woken["senders"] = json!(["fremd@evil.example"]);
        assert_ne!(start_hash(&payload), start_hash(&woken));
    }
}
