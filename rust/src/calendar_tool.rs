//! Calendar tools use the same readers as the visible Inbox. Lumen changes a calendar like everything else of the
//! person's (`acts`): one of its own here, a connected one in `calendar_proposals::tool`, which has no way back.
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
    calendar_events::{self as events, Event},
    calendar_series as series,
    calendar_shared::{self as shared, Access},
    mail_folders::Principal,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Account {
    account_id: Uuid,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Window {
    calendar_id: Uuid,
    start: String,
    end: String,
    #[serde(default)]
    after: Option<Uuid>,
    #[serde(default = "utc")]
    timezone: String,
}
fn utc() -> String {
    "UTC".into()
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RemoteWindow {
    account_id: Uuid,
    calendar: String,
    start: String,
    end: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Filters<T> {
    filters: T,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    calendar_id: Uuid,
    change: Change,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    /// `id` and `revision` as read, and only the fields that change.
    event: Map<String, Value>,
    #[serde(default)]
    whole_series: bool,
    /// One time of a series, by its `occurrence_key`.
    #[serde(default)]
    occurrence: Option<String>,
    #[serde(default)]
    cancel: bool,
}

pub(crate) async fn execute(
    db: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let args = call.arguments.clone();
    let result = match call.name.as_str() {
        "lumen_inbox_calendars" => {
            if args != json!({}) {
                return Err(invalid());
            }
            json!(
                crate::calendar_shared::overview_in(&mut call.request, false)
                    .await?
                    .into_iter()
                    .filter(|v| v["role"] != "invited")
                    .collect::<Vec<_>>()
            )
        }
        "lumen_calendar_accounts" => {
            if args != json!({}) {
                return Err(invalid());
            }
            json!(crate::calendar_accounts::list_in(&mut call.request).await?)
        }
        _ => {
            // A calendar's server answers while no lock is held on the task.
            let name = call.name.clone();
            call.release().await?;
            return remote(db, &name, args, Principal::Call(proof)).await;
        }
    };
    call.finish().await?;
    Ok(result)
}

/// What a read of an appointment shows of it and a change may name.
const FIELDS: [&str; 11] = [
    "title",
    "start",
    "end",
    "description",
    "location",
    "source_id",
    "repeat",
    "recurrence",
    "timezone",
    "reminder_minutes",
    "attendees",
];
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Termin inzwischen geändert. Beide Fassungen bleiben erhalten.",
);
const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Termin nicht gefunden.");

fn fields(view: &Value) -> Map<String, Value> {
    FIELDS
        .iter()
        .filter_map(|key| Some(((*key).to_owned(), view.get(*key)?.clone())))
        .collect()
}

/// The same inside a rule: a part not named stays, `null` is gone. A series ends by a count or by a date, so naming
/// one takes the other.
fn merge_rule(rule: &mut Map<String, Value>, parts: &Map<String, Value>) {
    for (part, value) in parts {
        if value.is_null() {
            rule.remove(part);
            continue;
        }
        match part.as_str() {
            "count" => drop(rule.remove("until")),
            "until" => drop(rule.remove("count")),
            _ => {}
        }
        rule.insert(part.clone(), value.clone());
    }
}

/// What an appointment comes to: two spellings of the same time are one.
fn gist(event: Map<String, Value>) -> Option<Value> {
    let event: Event = serde_json::from_value(event.into()).ok()?;
    let (_, _, mut payload, start, end) = event.payload().ok()?;
    for (key, stamp) in [("start", start), ("end", end)] {
        if payload[key].as_str()?.len() > 10 {
            payload[key] = json!(stamp);
        }
    }
    Some(payload)
}

/// A call of `lumen_inbox_calendar_edit`: calendar, appointment, the revision it was read at and what is asked.
fn asked(arguments: &Value) -> Result<(Uuid, Uuid, i32, Change), ApiError> {
    let Edit {
        calendar_id,
        mut change,
    } = serde_json::from_value(arguments.clone()).map_err(|_| invalid())?;
    let id = change
        .event
        .remove("id")
        .and_then(|v| v.as_str()?.parse().ok())
        .ok_or_else(invalid)?;
    let revision = change
        .event
        .remove("revision")
        .and_then(|v| i32::try_from(v.as_i64()?).ok())
        .ok_or_else(invalid)?;
    Ok((calendar_id, id, revision, change))
}

/// The appointment as a change finds it: itself, or one time of its series. Clears the key of a single one.
fn stands(row: &Value, actor: Uuid, change: &mut Change) -> Result<Value, ApiError> {
    let payload = &row["payload"];
    if payload["_trashed"] == true {
        return Err(MISSING);
    }
    let series = payload["repeat"] != "none";
    // A read gives every appointment a key; it names one time only in a series.
    if !series {
        change.occurrence = None;
    }
    // One time of a series, or all of it: a series is never changed by a guess.
    if payload["_closed"] == true || series && change.occurrence.is_some() == change.whole_series {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Bei einer Serie ausdrücklich wählen: ein einzelnes Mal oder die ganze Serie.",
        ));
    }
    match &change.occurrence {
        Some(key) => crate::calendar_read::occurrence_of(row, actor, key),
        None => events::public(row, actor),
    }
}

/// What it is to be: what is named on what stands; not named stays, `null` is gone. Also says whether that is anything
/// new. One time of a series has no rule of its own.
fn merged(
    stands: &Value,
    id: Uuid,
    revision: i32,
    one: bool,
    named: Map<String, Value>,
) -> Result<(Event, bool), ApiError> {
    let mut event = fields(stands);
    if one {
        event.remove("repeat");
        event.remove("recurrence");
    }
    event.insert("id".into(), json!(id));
    event.insert("revision".into(), json!(revision));
    let was = event.clone();
    // A rule belongs to its kind of repeating.
    if named
        .get("repeat")
        .is_some_and(|kind| event.get("repeat") != Some(kind))
    {
        event.remove("recurrence");
    }
    for (key, value) in named {
        if value.is_null() {
            // Gone would be their default here: UTC, one single event. The paired computer's calls pass no schema
            // that refuses it.
            if key == "repeat" || key == "timezone" {
                return Err(invalid());
            }
            event.remove(&key);
        } else if key == "recurrence"
            && let Some(parts) = value.as_object()
            && let Some(rule) = event.get_mut(&key).and_then(Value::as_object_mut)
        {
            merge_rule(rule, parts);
        } else {
            event.insert(key, value);
        }
    }
    if one && event.get("repeat").is_some_and(|kind| kind != "none") {
        return Err(invalid());
    }
    let new = !gist(event.clone()).is_some_and(|now| gist(was) == Some(now));
    let event: Event = serde_json::from_value(event.into()).map_err(|_| invalid())?;
    Ok((event.normalized()?, new))
}

/// Whether writing `after` moves her meeting in chat, which moves it for everybody there, as
/// `chat_meeting_dates::follow` will: with the rights of this call, on a card (`run`) with those her yes runs with.
async fn moves(
    tx: &mut RequestTransaction,
    run: Option<Uuid>,
    stands: &Value,
    after: &Value,
    one: bool,
) -> Result<bool, ApiError> {
    let stamp = |event: &Value| event["start"].as_str()?.parse::<jiff::Timestamp>().ok();
    let new = stamp(after);
    if (!one && stands["repeat"] != "none")
        || after["repeat"] != "none"
        || new.is_none_or(|new| new <= jiff::Timestamp::now())
        || new == stamp(stands)
    {
        return Ok(false);
    }
    let may = match run {
        Some(task) => crate::chat_meeting_dates::run_may_move(tx, task).await?,
        None => crate::chat_meeting_dates::may_move(tx),
    };
    if !may {
        return Ok(false);
    }
    let mut shown = stands.clone();
    crate::chat_meeting_dates::mark_moves(tx, std::iter::once(&mut shown)).await?;
    Ok(shown["can_move_meeting"] == true)
}

/// One time of a series as it stands, in short: what a held change of it was asked on. The series' rule is no part of
/// it (`merged`).
fn sum(stands: &Value) -> String {
    let mut one = fields(stands);
    one.remove("repeat");
    one.remove("recurrence");
    crate::file_upload::python_digest(&Value::Object(one).to_string())
}

/// What `lumen_inbox_calendar_edit` changes: an appointment of a calendar of Lumen's own that she may write in.
async fn writable(tx: &mut RequestTransaction, calendar: Uuid) -> Result<(), ApiError> {
    // A connected calendar is changed at its provider, and from Lumen only as far as the app does there.
    let connected: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM calendar_external_collections WHERE id=$1)",
    )
    .bind(calendar)
    .fetch_one(tx.connection())
    .await?;
    if connected {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Verbundener Kalender: Absagen und einzelne Termine einer Serie gehen nur im ursprünglichen Kalender. Andere Änderungen dort macht lumen_calendar_propose.",
        ));
    }
    shared::guard(tx, calendar, Access::Write, false).await?;
    Ok(())
}

/// Refuses a change while another of the same appointment waits (`on` names it as the arguments of the call do; two
/// times of one series are two): her card of the second is built without the first, so it could say one time and her
/// yes make another. A run that wants it different withdraws the waiting one and prepares one that holds both.
/// A step taken back changes its appointment too, at the time the step changed. Two of those chain on her card
/// (`acts::chain_back`), so a take-back is second to a change alone, and of any time: it goes by the revision of the series.
async fn alone(
    call: &mut ToolCall,
    operation: Uuid,
    on: Value,
    occurrence: Option<&str>,
) -> Result<(), ApiError> {
    let back = call.name == "lumen_code_control";
    let waits: Option<Uuid> = sqlx::query_scalar("SELECT id FROM acts a WHERE user_id=lumen_uid() AND id<>$1 AND kind='tool' AND state='proposed' AND expires>clock_timestamp() AND (step->>'tool'=$2 AND step->'arguments'<>$3 AND step->'arguments' @> $4 AND (step->'arguments'->'change'->>'occurrence'<>$5) IS NOT TRUE OR $6 AND step->>'tool'='lumen_code_control' AND EXISTS(SELECT 1 FROM acts t WHERE t.user_id=lumen_uid() AND t.id::text=lower(a.step->'arguments'->>'step') AND t.state='done' AND t.undo->>'target'=lower($4::jsonb#>>'{change,event,id}') AND (t.step->'arguments'->'change'->>'occurrence'<>$5) IS NOT TRUE)) ORDER BY created,id LIMIT 1")
        .bind(operation)
        .bind(if back { "lumen_inbox_calendar_edit" } else { &call.name })
        .bind(SqlJson(&call.arguments))
        .bind(SqlJson(on))
        .bind(occurrence)
        .bind(!back)
        .fetch_optional(call.request.connection())
        .await?;
    let Some(step) = waits else { return Ok(()) };
    Err(crate::api::carried(
        StatusCode::CONFLICT,
        &format!(
            "Für diesen Termin wartet schon eine Änderung auf die Erlaubnis (Schritt {step}). Zieh sie mit lumen_code_control (action undo, step) zurück und leg eine neue vor, die beides enthält. Lässt sie sich nicht zurückziehen, sag der Person, dass sie noch wartet."
        ),
        "Für diesen Termin wartet schon eine Änderung auf die Erlaubnis. Zieh sie zurück und leg eine neue vor, die beides enthält. Lässt sie sich nicht zurückziehen, sag der Person, dass sie noch wartet.",
    ))
}

/// What a held call on an appointment keeps of what it was asked on (`acts::hold`). It is also refused here what no
/// waiting step can cure, a calendar she may only read: the refusal of the rehearsal is passed over while something
/// else waits on the run. Of one time of a series: the revision counts the whole series, her yes only that time, so that
/// a change of another one meanwhile, as from a second card, does not stop it.
pub(crate) async fn seen(
    db: &Database,
    call: &mut ToolCall,
    operation: Uuid,
    mut step: Value,
) -> Result<Value, ApiError> {
    if call.name == "lumen_calendar_propose" {
        // The plan reads the database alone.
        crate::calendar_proposals::plan(db, call, Some(operation)).await?;
        // A new appointment has no path yet: nothing to be second to.
        if call.arguments["path"]
            .as_str()
            .is_some_and(|path| !path.is_empty())
        {
            let on = ["account_id", "calendar", "path", "etag"]
                .map(|key| (key.to_owned(), call.arguments[key].clone()));
            alone(
                call,
                operation,
                Value::Object(on.into_iter().collect()),
                None,
            )
            .await?;
        }
        if let Some(stood) = stood(&mut call.request, &call.arguments).await? {
            step["seen"] = stood;
        }
        return Ok(step);
    }
    if call.name == "lumen_inbox_calendar_propose" {
        let calendar = call.arguments["calendar_id"]
            .as_str()
            .and_then(|id| id.parse().ok())
            .ok_or_else(invalid)?;
        shared::guard(&mut call.request, calendar, Access::Write, false).await?;
        return Ok(step);
    }
    if call.name == "lumen_code_control" {
        let id: Option<Uuid> = call.arguments["step"]
            .as_str()
            .and_then(|id| id.parse().ok());
        let target: Option<String> = sqlx::query_scalar("SELECT undo->>'target' FROM acts WHERE id=$1 AND user_id=lumen_uid() AND undo->>'op'='event'")
            .bind(id)
            .fetch_optional(call.request.connection())
            .await?;
        if let Some(target) = target {
            let on = json!({"change":{"event":{"id":target}}});
            alone(call, operation, on, None).await?;
        }
        return Ok(step);
    }
    if call.name != "lumen_inbox_calendar_edit" {
        return Ok(step);
    }
    let Ok((calendar, id, revision, mut change)) = asked(&call.arguments) else {
        return Ok(step);
    };
    writable(&mut call.request, calendar).await?;
    let actor = call.request.session.id;
    let row = events::row(&mut call.request, calendar, id).await?;
    // Not there and no step that still makes it: nothing that waits can cure the rehearsal's „not found“, which is passed
    // over while something else waits, and the card would name a time her yes cannot make.
    if row.is_none() {
        let coming: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM acts WHERE id=$1 AND user_id=lumen_uid() AND step->>'tool'='lumen_inbox_calendar_propose' AND (state='executing' OR state='proposed' AND expires>clock_timestamp()))")
            .bind(id)
            .fetch_one(call.request.connection())
            .await?;
        if !coming {
            return Err(MISSING);
        }
    }
    // `stands` also drops the key of a time where there is no series.
    let found = row.as_ref().map(|row| stands(row, actor, &mut change));
    // Cancelling one that is not made yet joins a waiting change of it: what comes of the two is clear.
    if !(change.cancel && row.is_none()) {
        let on = json!({"change":{"event":{"id":call.arguments["change"]["event"]["id"]}}});
        alone(call, operation, on, change.occurrence.as_deref()).await?;
    }
    // Only what still stood as the call had read it.
    if let (Some(row), Some(Ok(stands))) = (row, found)
        && row["revision"] == revision
        && change.occurrence.is_some()
    {
        step["seen"] = json!(sum(&stands));
    }
    Ok(step)
}

/// What a held change of a connected calendar goes over (`calendar_view::stored`): title and time, and of the rest what
/// the change names. Kept with the step, since a card waits longer than a stored reading does.
async fn stood(tx: &mut RequestTransaction, arguments: &Value) -> Result<Option<Value>, ApiError> {
    let text = |key: &str| arguments[key].as_str().filter(|value| !value.is_empty());
    let account = text("account_id").and_then(|id| id.parse::<Uuid>().ok());
    let (Some(account), Some(calendar), Some(path), Some(etag)) =
        (account, text("calendar"), text("path"), text("etag"))
    else {
        return Ok(None);
    };
    let Some(event) = crate::calendar_view::stored(tx, account, calendar, path, etag).await? else {
        return Ok(None);
    };
    Ok(Some(
        ["title", "start", "end", "location", "description"]
            .into_iter()
            .filter(|key| !arguments[*key].is_null())
            .map(|key| (key.to_owned(), event[key].clone()))
            .collect::<Map<_, _>>()
            .into(),
    ))
}

/// Whether this call moves her meeting in chat (`acts::reaches_others`). A call the tool would refuse does not.
pub(crate) async fn moves_meeting(call: &mut ToolCall) -> Result<bool, ApiError> {
    if call.name != "lumen_inbox_calendar_edit" {
        return Ok(false);
    }
    let Ok((calendar, id, revision, mut change)) = asked(&call.arguments) else {
        return Ok(false);
    };
    let named = std::mem::take(&mut change.event);
    if change.cancel {
        return Ok(false);
    }
    let actor = call.request.session.id;
    let Some(row) = events::row(&mut call.request, calendar, id).await? else {
        return Ok(false);
    };
    let Ok(stands) = stands(&row, actor, &mut change) else {
        return Ok(false);
    };
    let one = change.occurrence.is_some();
    let Ok((after, _)) = merged(&stands, id, revision, one, named) else {
        return Ok(false);
    };
    let after = serde_json::to_value(&after).map_err(|_| invalid())?;
    moves(&mut call.request, None, &stands, &after, one).await
}

/// The card of a write in a connected calendar. Its server is not asked for a card: what stood is what the step kept of
/// Lumen's reading (`stood`), `null` where that did not hold this version.
async fn connected_card(
    tx: &mut RequestTransaction,
    step: &Value,
) -> Result<Option<Value>, ApiError> {
    let arguments = &step["arguments"];
    let account = arguments["account_id"]
        .as_str()
        .and_then(|id| id.parse::<Uuid>().ok());
    let (Some(account), Some(calendar)) = (account, arguments["calendar"].as_str()) else {
        return Ok(None);
    };
    let title: Option<String> = sqlx::query_scalar("SELECT coalesce((SELECT title FROM calendar_external_collections WHERE account_id=$1 AND path=$2),(SELECT title FROM calendar_accounts WHERE id=$1))")
        .bind(account)
        .bind(calendar)
        .fetch_one(tx.connection())
        .await?;
    let change = arguments["path"]
        .as_str()
        .is_some_and(|path| !path.is_empty());
    let mut after =
        json!({"title":arguments["title"],"start":arguments["start"],"end":arguments["end"]});
    // A change says only what it names: an empty value clears, one left out stays.
    for key in ["location", "description"] {
        match arguments[key].as_str() {
            Some(value) => after[key] = json!(value),
            None if !change => after[key] = json!(""),
            None => {}
        }
    }
    Ok(Some(
        json!({"calendar":title,"change":change,"before":step["seen"],"after":after}),
    ))
}

/// What her card says of a change of an appointment (`acts::named`): the calendar, how it stands and how it is to be,
/// and whether her meeting moves along. Words and times, never an id. Plain reads: a card never fails her list.
pub(crate) async fn card(
    tx: &mut RequestTransaction,
    tool: &str,
    step: &Value,
    run: Option<Uuid>,
) -> Result<Option<Value>, ApiError> {
    if tool == "lumen_calendar_propose" {
        return connected_card(tx, step).await;
    }
    let arguments = &step["arguments"];
    // A link to a mail is an id: the card only says that there is one.
    let said = |view: &Value| {
        let mut shown = fields(view);
        if shown.remove("source_id").is_some_and(|id| !id.is_null()) {
            shown.insert("mail".into(), json!(true));
        }
        Value::Object(shown)
    };
    let edit = (tool == "lumen_inbox_calendar_edit")
        .then(|| asked(arguments).ok())
        .flatten();
    let calendar = match &edit {
        Some((calendar, ..)) => Some(*calendar),
        None => arguments["calendar_id"]
            .as_str()
            .and_then(|id| id.parse().ok()),
    };
    let Some(calendar) = calendar else {
        return Ok(None);
    };
    let found: Option<(String, bool)> = sqlx::query_as("SELECT title,owner_id<>lumen_uid() OR EXISTS(SELECT 1 FROM inbox_calendar_members o WHERE o.calendar_id=c.id AND o.state='accepted') FROM inbox_calendars c WHERE id=$1")
        .bind(calendar)
        .fetch_optional(tx.connection())
        .await?;
    let Some((title, others)) = found else {
        return Ok(None);
    };
    let mut card =
        json!({"calendar":title,"shared":others,"before":null,"after":null,"moves":false});
    let Some((_, id, revision, mut change)) = edit else {
        if tool == "lumen_inbox_calendar_edit" {
            return Ok(None);
        }
        card["after"] = said(arguments);
        return Ok(Some(card));
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(e) FROM inbox_calendar_events e WHERE id=$1 AND calendar_id=$2",
    )
    .bind(id)
    .bind(calendar)
    .fetch_optional(tx.connection())
    .await?;
    let row = match row {
        Some(row) => crate::drive::public_row(row),
        // Its own step on the card still has to make it, or the card was declined with it.
        None => match not_made(tx, calendar, id).await? {
            Some(row) => row,
            None => return Ok(Some(card)),
        },
    };
    let actor = tx.session.id;
    let named = std::mem::take(&mut change.event);
    let Ok(stands) = stands(&row, actor, &mut change) else {
        return Ok(Some(card));
    };
    let one = change.occurrence.is_some();
    let mut before = said(&stands);
    // One time has no rule of its own (`merged`): its card says nothing of the series'.
    if one && let Some(before) = before.as_object_mut() {
        before.remove("repeat");
        before.remove("recurrence");
    }
    card["before"] = before;
    card["meeting"] = json!(!stands["meeting"].is_null());
    card["one"] = json!(one);
    card["series"] = json!(!one && row["payload"]["repeat"] != "none");
    card["cancel"] = json!(change.cancel);
    if !change.cancel
        && let Ok((after, _)) = merged(&stands, id, revision, one, named)
    {
        let after = serde_json::to_value(&after).map_err(|_| invalid())?;
        card["moves"] = json!(moves(tx, run, &stands, &after, one).await?);
        card["after"] = said(&after);
    }
    Ok(Some(card))
}

/// What her card says of taking back a step (`undo`, `take_back`) that moved her meeting: the card of the change that
/// makes the appointment again as it was.
pub(crate) async fn card_back(
    tx: &mut RequestTransaction,
    undo: &Value,
    run: Option<Uuid>,
) -> Result<Option<Value>, ApiError> {
    let row = json!({"creator_id":tx.session.id,"id":undo["target"],"payload":undo["before"]});
    let prior = match undo["occurrence"].as_str() {
        Some(key) => crate::calendar_read::occurrence_of(&row, tx.session.id, key),
        None => events::public(&row, tx.session.id),
    };
    let Ok(was) = prior else {
        return Ok(None);
    };
    let mut event = fields(&was);
    event.insert("id".into(), undo["target"].clone());
    event.insert("revision".into(), undo["revision"].clone());
    if undo["occurrence"].is_string() {
        event.remove("repeat");
        event.remove("recurrence");
    }
    let step = json!({"arguments":{"calendar_id":undo["calendar"],"change":{"event":event,"occurrence":undo["occurrence"]}}});
    card(tx, "lumen_inbox_calendar_edit", &step, run).await
}

/// The appointment a call of `lumen_inbox_calendar_propose` asks for, under the id `id`, and its calendar.
async fn asked_new(
    tx: &mut RequestTransaction,
    arguments: &Value,
    id: Uuid,
) -> Result<(Uuid, Event), ApiError> {
    let mut args = arguments.clone();
    let given = args.as_object_mut().ok_or_else(invalid)?;
    let calendar = given
        .remove("calendar_id")
        .and_then(|v| v.as_str()?.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    if given.get("recurrence").is_some_and(Value::is_null) {
        given.insert("recurrence".into(), json!({}));
    }
    given.insert("id".into(), json!(id));
    // No zone named: the person's own. A series under UTC would slip an hour at the change of the clocks.
    if given
        .get("timezone")
        .and_then(Value::as_str)
        .unwrap_or_default()
        .is_empty()
    {
        let zone = crate::notification_delivery::settings(tx)
            .await?
            .zone()
            .to_owned();
        given.insert("timezone".into(), json!(zone));
    }
    let event = serde_json::from_value(args).map_err(|_| invalid())?;
    Ok((calendar, event))
}

/// An appointment that is in no calendar, because the step that makes it still waits or never made it: how it would
/// stand is what that step asks for, under the step's id and at its first revision (`makes`).
async fn not_made(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
) -> Result<Option<Value>, ApiError> {
    let arguments: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT step->'arguments' FROM acts WHERE id=$1 AND user_id=lumen_uid() AND step->>'tool'='lumen_inbox_calendar_propose' AND lower(step->'arguments'->>'calendar_id')=$2 AND state NOT IN ('done','undone','undo_failed')")
        .bind(id)
        .bind(calendar.to_string())
        .fetch_optional(tx.connection())
        .await?;
    let Some(SqlJson(arguments)) = arguments else {
        return Ok(None);
    };
    // What the tool would refuse stands nowhere.
    let Ok((_, event)) = asked_new(tx, &arguments, id).await else {
        return Ok(None);
    };
    let Ok((_, revision, payload, _, _)) = event.payload() else {
        return Ok(None);
    };
    Ok(Some(
        json!({"id":id,"revision":revision,"creator_id":tx.session.id,"payload":payload}),
    ))
}

/// A new appointment, made as the tool itself: at once, rehearsed, or on her yes.
async fn add(call: &mut ToolCall, operation: Uuid) -> Result<Value, ApiError> {
    let (calendar, event) = asked_new(&mut call.request, &call.arguments, operation).await?;
    let saved = events::save(&mut call.request, calendar, event, false).await?;
    // A new appointment of a run about a message leads back to it.
    if let Some(task) = call.task_id() {
        crate::chat_links::made_in_run(&mut call.request, task, "event", operation).await?;
    }
    let revision = saved["revision"].clone();
    let mut answer = json!({"id":operation,"calendar_id":calendar,"revision":revision,
        "link":format!("/?app=inbox&calendar={calendar}&event={operation}")});
    crate::acts::way_back(call.allowed(), &mut answer, |_| {
        json!({"op":"event","calendar":calendar,"target":operation,"from":0,"to":revision,"revision":revision,
            "before":null,"made":{"kind":"event","id":operation}})
    });
    Ok(answer)
}

/// A change or cancellation of an appointment. The answer says nothing of what was stored: an appointment may hold
/// what others wrote, and this tool reads none of it to the model.
async fn change(call: &mut ToolCall, operation: Uuid) -> Result<Value, ApiError> {
    let (calendar, id, named_revision, mut change) = asked(&call.arguments)?;
    writable(&mut call.request, calendar).await?;
    // The steps of one card each count from what the one before left.
    let (revision, _) = crate::acts::chain(call, id, named_revision.into()).await?;
    let revision = i32::try_from(revision).map_err(|_| invalid())?;
    let allowed = call.allowed();
    let tx = &mut call.request;
    let row = events::row(tx, calendar, id).await?.ok_or(MISSING)?;
    let named = std::mem::take(&mut change.event);
    let stands = stands(&row, tx.session.id, &mut change);
    if row["revision"] != revision {
        // Her yes to one time of a series goes through while that time is as it was when the change was held (`seen`).
        let still = match &stands {
            Ok(stands) if allowed && change.occurrence.is_some() => {
                sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT 1 FROM acts WHERE id=$1 AND user_id=lumen_uid() AND step->>'seen'=$2)")
                    .bind(operation)
                    .bind(sum(stands))
                    .fetch_one(tx.connection())
                    .await?
            }
            _ => false,
        };
        if !still {
            return Err(CHANGED);
        }
    }
    let stands = stands?;
    // What it is made on, as the series counts it (the way back, `chain`).
    let revision = row["revision"]
        .as_i64()
        .and_then(|n| i32::try_from(n).ok())
        .ok_or_else(invalid)?;
    let was = row["payload"].clone();
    let mut answer = json!({"id":id,"calendar_id":calendar});
    let saved = if change.cancel {
        answer["cancelled"] = json!(true);
        match &change.occurrence {
            Some(key) => {
                let one = series::Change::one(operation, revision, key, None);
                series::apply(tx, calendar, id, one).await?["event"].take()
            }
            None => events::move_to_bin(tx, calendar, id, revision, false).await?,
        }
    } else {
        let one = change.occurrence.is_some();
        let (after, new) = merged(&stands, id, revision, one, named)?;
        // Her card would not say that nothing changes, and allowing it would still pin that time of a series.
        if !new {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Die Änderung ändert nichts am Termin. Die neuen Angaben nennen oder zum Absagen cancel=true setzen. Was schon auf die Erlaubnis wartet, bleibt; soll es nicht mehr gelten, zieh es zurück (lumen_code_control, action undo).",
            ));
        }
        let link = format!("/?app=inbox&calendar={calendar}&event={id}");
        answer["link"] = json!(one_time_link(
            link,
            &row["payload"],
            change.occurrence.as_deref()
        ));
        match &change.occurrence {
            Some(key) => {
                let one = series::Change::one(operation, revision, key, Some(after));
                series::apply(tx, calendar, id, one).await?["event"].take()
            }
            None => events::save(tx, calendar, after, true).await?,
        }
    };
    if let Some(key) = &change.occurrence {
        answer["occurrence"] = json!(key);
    }
    let now = saved["revision"].clone();
    let moved = saved["meeting_moved"] == true;
    answer["revision"] = now.clone();
    if moved {
        answer["meeting_moved"] = json!(true);
    }
    crate::acts::way_back(call.allowed(), &mut answer, |_| {
        json!({"op":"event","calendar":calendar,"target":id,"from":revision,"to":now,"revision":now,
            "before":was,"moved":moved,"occurrence":change.occurrence})
    });
    Ok(answer)
}

/// The writes of Lumen's own calendar, in the call's transaction.
pub(crate) async fn write(call: &mut ToolCall, operation: Option<Uuid>) -> Result<Value, ApiError> {
    let operation = operation.ok_or_else(invalid)?;
    match call.name.as_str() {
        "lumen_inbox_calendar_propose" => add(call, operation).await,
        _ => change(call, operation).await,
    }
}

/// „Zurücknehmen“ of a step of these tools (`acts::reverse`): a new appointment goes to the calendar's bin, a changed or
/// cancelled one is again as it stood, while nobody else changed it since.
pub(crate) async fn take_back(tx: &mut RequestTransaction, row: &Value) -> Result<(), ApiError> {
    let undo = &row["undo"];
    let identity = |key: &str| crate::drive_edit::id(undo, key)?.ok_or_else(invalid);
    let (calendar, id) = (identity("calendar")?, identity("target")?);
    let left = undo["revision"].as_i64().ok_or_else(invalid)?;
    let revision = crate::acts::chain_back(tx, row, left).await?;
    let revision = i32::try_from(revision).map_err(|_| invalid())?;
    shared::guard(tx, calendar, Access::Write, false).await?;
    let stored = events::row(tx, calendar, id).await?.ok_or(CHANGED)?;
    // A new one that is in the bin is as taken back as it gets, unless a step of Lumen put it there: that one is taken back
    // first, or it would bring back an appointment that reads as taken back.
    if undo["before"].is_null()
        && stored["payload"]["_trashed"] == true
        && !sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT 1 FROM acts a CROSS JOIN LATERAL jsonb_array_elements(coalesce(a.undo->'items',jsonb_build_array(a.undo))) m WHERE a.user_id=lumen_uid() AND a.state='done' AND a.id<>$1::text::uuid AND m->>'target'=$2)")
            .bind(row["id"].as_str())
            .bind(id.to_string())
            .fetch_one(tx.connection())
            .await?
    {
        return Ok(());
    }
    if stored["revision"] != revision {
        return Err(CHANGED);
    }
    if undo["before"].is_null() {
        events::move_to_bin(tx, calendar, id, revision, false).await?;
        return Ok(());
    }
    let saved = series::write(tx, &stored, undo["before"].clone()).await?;
    // Her meeting went along with it: it comes back with it, or the step stays as it is.
    if undo["moved"] == true {
        let moved = if undo["occurrence"].is_string() {
            crate::chat_meeting_dates::series::follow(tx, &stored, &saved, true).await?
        } else {
            crate::chat_meeting_dates::follow(tx, &stored, &saved).await?
        };
        if !moved {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Besprechung lässt sich nicht mehr zurückverschieben.",
            ));
        }
    }
    Ok(())
}

/// Gives every listed appointment the address that opens it, for the sources of an answer.
fn linked(result: &mut Value) {
    for item in result["items"].as_array_mut().into_iter().flatten() {
        if let (Some(calendar), Some(id)) = (item["calendar_id"].as_str(), item["id"].as_str()) {
            let link = format!("/?app=inbox&calendar={calendar}&event={id}");
            item["link"] = json!(one_time_link(link, item, item["occurrence_key"].as_str()));
        }
    }
}

/// The address of the appointment `shown`. One time of a series is named by its `occurrence_key`, as the app does; a
/// single one needs none and is still found after it moved.
pub(crate) fn one_time_link(mut link: String, shown: &Value, occurrence: Option<&str>) -> String {
    let series = shown["repeat"].as_str().is_some_and(|kind| kind != "none");
    if let Some(key) = occurrence.filter(|_| series) {
        link.push_str("&occurrence=");
        link.extend(form_urlencoded::byte_serialize(key.as_bytes()));
    }
    link
}

/// The tools that ask a calendar's server; every transaction of theirs proves the call again.
async fn remote(
    db: &Database,
    name: &str,
    args: Value,
    principal: Principal<'_>,
) -> Result<Value, ApiError> {
    match name {
        "lumen_calendars_list" => {
            let args: Account = serde_json::from_value(args).map_err(|_| invalid())?;
            crate::calendar_remote::read(db, principal, args.account_id, None).await
        }
        "lumen_calendar_events" => {
            let args: RemoteWindow = serde_json::from_value(args).map_err(|_| invalid())?;
            crate::calendar_remote::read(
                db,
                principal,
                args.account_id,
                Some(crate::calendar_remote::Window {
                    calendar: args.calendar,
                    start: args.start,
                    end: args.end,
                }),
            )
            .await
        }
        "lumen_inbox_calendar_events" => {
            let args: Window = serde_json::from_value(args).map_err(|_| invalid())?;
            let mut result = crate::calendar_view::read(
                db,
                principal,
                args.calendar_id,
                crate::calendar_view::Window {
                    start: args.start,
                    end: args.end,
                    after: args.after,
                    timezone: args.timezone,
                    fresh: Some("true".into()),
                },
            )
            .await?;
            linked(&mut result);
            Ok(result)
        }
        "lumen_inbox_calendar_search" => {
            let args: Filters<crate::calendar_search::Search> =
                serde_json::from_value(args).map_err(|_| invalid())?;
            let mut result = crate::calendar_search::search_in(db, principal, args.filters).await?;
            linked(&mut result);
            Ok(result)
        }
        "lumen_inbox_calendar_availability" => {
            let args: Filters<crate::calendar_search::Availability> =
                serde_json::from_value(args).map_err(|_| invalid())?;
            crate::calendar_search::availability_in(db, principal, args.filters).await
        }
        _ => Err(invalid()),
    }
}
