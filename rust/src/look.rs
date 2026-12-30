//! Looking first, without a model (`routines.check_command`). Before a start by the clock the server runs that command
//! on Lumen's computer: nothing printed and exit 0 is nothing new and no run; anything printed starts the run, which
//! gets it as data, like an event. What it saw last the command keeps itself in `~/.lumen-keep`; the server keeps no
//! output and compares nothing. The clock never waits for it: it sends the command and asks at later ticks
//! (`check_pending`). `check_last` says when it last looked and what came of it. It is an ordinary command: the
//! person's, with network, in a folder of the routine beside her `~/.lumen-keep`, at most as many at once as runs have
//! places.
mod check;
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    automation_policy as policy,
    routine_jobs::{self, External},
    taskexec_engine::LIMITS,
};
use axum::http::StatusCode;
pub(crate) use check::{after, reader, show, work};
use futures_util::StreamExt;
use jiff::{SignedDuration, Timestamp};
use serde_json::{Value, json};
use sqlx::types::Json;
use std::collections::HashMap;
use uuid::Uuid;

const UNREACHABLE: &str = "Lumens Rechner war nicht erreichbar oder belegt.";
const TOO_LONG: &str = "Der Befehl lief länger als zehn Minuten.";
const UNCLEAR: &str =
    "Ob der Befehl zu Ende lief, ist unklar: Lumens Rechner wurde dabei neu gestartet.";
const LOST: &str = "Es gab etwas Neues, aber der Lauf konnte nicht gleich starten, und die Ausgabe ist seither verloren.";
pub(crate) const NOT_ALLOWED: &str = "Lumens Rechner darf für diese Routine nicht benutzt werden.";
const STOPPED: &str = "Angehalten: Das Nachsehen ist zwölfmal hintereinander gescheitert.";

/// Whether the clock looks before it starts the run of routine `row`.
pub(crate) fn wanted(row: &Value) -> bool {
    (row["check_rule"].is_object() || row["check_command"].as_str().is_some_and(|c| !c.is_empty()))
        && matches!(row["trigger"].as_str(), Some("interval" | "schedule"))
}

/// Puts a look under way, which the clock's next round sends: one at a time per routine. `due` is the start it looks
/// for. `hand`: asked for by hand, with the key of that start and the chain of the run that asked.
pub(crate) async fn ask(
    tx: &mut RequestTransaction,
    id: Uuid,
    due: &Value,
    hand: Option<(Uuid, Option<&[String]>)>,
) -> Result<(), ApiError> {
    let hand = hand.map_or_else(
        || json!({}),
        |(key, chain)| json!({"hand":key,"chain":chain}),
    );
    // A look that was called off but not yet ended is ended by the one that takes its place (`drop`). By hand, what
    // waits for its start (`after`) is tried at once; one still looking stays what it is, so a failure is still told.
    sqlx::query("UPDATE routines SET check_pending=CASE WHEN (check_pending->>'revision')::int=revision THEN check_pending||CASE WHEN jsonb_exists($3,'hand') AND jsonb_exists(check_pending,'after') THEN jsonb_build_object('after',clock_timestamp())||$3 ELSE '{}'::jsonb END ELSE jsonb_build_object('id',gen_random_uuid(),'revision',revision,'due',$2::jsonb,'since',clock_timestamp(),'drop',check_pending->>'id')||$3 END WHERE id=$1")
        .bind(id)
        .bind(Json(due))
        .bind(Json(hand))
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// What the computer says became of the command of a look.
enum Seen {
    Running,
    Nothing,
    /// What it printed, and how many bytes before that are not shown.
    News(String, Option<u64>),
    Failed(String, String),
    Unknown,
    Unclear,
    Unreachable,
}

fn read(answer: &Value, literal: bool) -> Seen {
    if !answer["interrupted"].is_null() {
        return Seen::Unclear;
    }
    let Some(code) = answer["exit_code"].as_i64() else {
        return if answer["running"] == true {
            Seen::Running
        } else {
            Seen::Unclear
        };
    };
    let output = answer["output"].as_str().unwrap_or("");
    let output = if literal { output } else { output.trim() }.to_owned();
    let cut = answer["earlier_bytes_not_shown"].as_u64();
    if code != 0 {
        Seen::Failed(format!("Der Befehl endete mit Fehler {code}."), output)
    } else if output.trim().is_empty() && cut.is_none() {
        Seen::Nothing
    } else {
        Seen::News(output, cut)
    }
}

/// One round of the clock: every look under way is sent or asked after, all at once and each for a few seconds, so
/// that none holds up the clock or another. As many run at once as runs have places, per person as many as their runs
/// may hold (`worker::jobs`).
pub(crate) async fn rounds(
    db: &Database,
    now: Timestamp,
    places: usize,
) -> Result<usize, ApiError> {
    let looks = db.routine_looks().await?;
    let share = crate::worker::jobs::share(places);
    let mut held: HashMap<String, usize> = HashMap::new();
    // One whose command is over and whose run waits takes no place of the computer.
    for look in looks
        .iter()
        .filter(|look| !look["pending"]["sent"].is_null() && look["pending"]["after"].is_null())
    {
        *held.entry(look["user_id"].to_string()).or_default() += 1;
    }
    let mut running: usize = held.values().sum();
    let chosen: Vec<(Value, bool)> = looks
        .into_iter()
        .map(|look| {
            let own = held.entry(look["user_id"].to_string()).or_default();
            let send = look["pending"]["sent"].is_null()
                && look["pending"]["after"].is_null()
                && running < places
                && *own < share;
            if send {
                *own += 1;
                running += 1;
            }
            (look, send)
        })
        .collect();
    // As many at a time as there are places: each holds a connection to the database.
    let each: Vec<_> = chosen
        .iter()
        .map(|(look, send)| async move {
            match one(db, look, *send, now).await {
                Err(error) => refused(db, look, error, now).await.map(|()| 0),
                done => done,
            }
        })
        .collect();
    let done: Vec<Result<usize, ApiError>> = futures_util::stream::iter(each)
        .buffer_unordered(places.max(1))
        .collect()
        .await;
    let mut started = 0;
    for outcome in done {
        match outcome {
            Ok(count) => started += count,
            Err(error) => eprintln!(
                "{}",
                json!({"event":"routine.look_failed","status":error.0.as_u16(),"detail":error.1})
            ),
        }
    }
    Ok(started)
}

/// The run for what a look found was refused. A wake whose permission cannot be confirmed pauses at once, as at its
/// start (`routine_jobs::unconfirmed`); anything else is tried again and, after the time a run may stand still, ends
/// the look as a failed one: nothing is to read as looking that is not.
async fn refused(
    db: &Database,
    look: &Value,
    error: ApiError,
    now: Timestamp,
) -> Result<(), ApiError> {
    let actor = policy::id(look, "user_id")?;
    let id = policy::id(look, "id")?;
    let mut tx = db.mcp_actor(actor).await?;
    let Some(row) = locked(&mut tx, id).await? else {
        return Err(error);
    };
    let pending = &row["check_pending"];
    let unconfirmed = error.0 == StatusCode::FORBIDDEN && row["origin"] == "lumen";
    let waited = ["after", "since"]
        .iter()
        .find(|field| !pending[**field].is_null())
        .is_some_and(|field| older(&pending[*field], now));
    // Busy is not refused: it is tried again, as at any start. So is the check after the work, which only records:
    // it never becomes a start or a pause.
    if pending["id"] != look["pending"]["id"]
        || pending["post"].is_string()
        || error.0 == StatusCode::CONFLICT
        || !unconfirmed && !waited
    {
        return Err(error);
    }
    let job = pending["id"].as_str().map(|job| job.replace('-', ""));
    let reason = if unconfirmed {
        routine_jobs::UNCONFIRMED
    } else {
        error.1
    };
    // One for the next time only has no next look, and `failed` would try the refused start again.
    if pending["hand"].is_null() && (unconfirmed || row["once"] == true) {
        policy::pause(&mut tx, &row, reason).await?;
        record(
            &mut tx,
            id,
            json!({"at":now.to_string(),"outcome":"failed","reason":reason}),
        )
        .await?;
        tell(&mut tx, &row, true, reason, "", &pending["since"], now).await?;
    } else {
        failed(&mut tx, &row, reason, "", now, db.origin()).await?;
    }
    tx.commit().await?;
    if let Some(job) = job {
        stop(actor, id, &job).await;
    }
    Ok(())
}

/// The routine of a look, locked; `None` while another holds it, or once it is gone.
async fn locked(tx: &mut RequestTransaction, id: Uuid) -> Result<Option<Value>, ApiError> {
    let row: Option<Json<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(r) FROM routines r WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE SKIP LOCKED",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    Ok(row.map(|row| row.0))
}

fn time(value: &Value) -> Option<Timestamp> {
    value.as_str()?.parse().ok()
}

/// Ends the command of a look on the computer.
async fn stop(owner: Uuid, routine: Uuid, job: &str) {
    let body = json!({"owner":owner,"conversation":routine,"id":job});
    let _ = crate::own_computer::ask("stop", &body, 10).await;
}

/// Ends the command of the look `pending` of the routine `row`, which is gone.
pub(crate) async fn called_off(row: &Value, pending: &Value) {
    let ids = (
        policy::id(row, "user_id"),
        policy::id(row, "id"),
        policy::id(pending, "id"),
    );
    if let (Ok(owner), Ok(routine), Ok(look)) = ids {
        stop(owner, routine, &look.simple().to_string()).await;
    }
}

/// The command of the routine of `look` goes to the computer (`sent` false), or is asked after.
async fn command(owner: Uuid, routine: Uuid, look: Uuid, command: Option<&str>) -> Seen {
    let job = look.simple().to_string();
    let answer = match command {
        Some(command) => {
            let body = json!({"owner":owner,"conversation":routine,"command":command,"task":look,"root":look,
                "own":routine,"job":job,"network":true,"wait":0,"project":null,"sweep":true});
            let answer = crate::own_computer::ask("run", &body, 10).await;
            // Nobody takes calls of its tools: the run it may start is not there yet.
            crate::own_computer::over(look, true).await;
            answer
        }
        None => {
            let body = json!({"owner":owner,"conversation":routine,"id":job,"wait":0});
            crate::own_computer::ask("status", &body, 5).await
        }
    };
    match answer {
        Ok(answer) => {
            let seen = read(&answer, false);
            // What it left running in the background ends with it.
            if !matches!(seen, Seen::Running) && answer["running"] == true {
                stop(owner, routine, &job).await;
            }
            seen
        }
        // Not there, or every place of the computer is taken: asked again, and for a command not yet there, sent again.
        Err(ApiError(StatusCode::SERVICE_UNAVAILABLE, _)) => Seen::Unreachable,
        Err(ApiError(StatusCode::NOT_FOUND, _)) if command.is_none() => Seen::Unknown,
        Err(ApiError(StatusCode::NOT_FOUND | StatusCode::GONE, _)) => Seen::Unclear,
        Err(error) => Seen::Failed(error.1.to_owned(), String::new()),
    }
}

async fn one(db: &Database, look: &Value, send: bool, now: Timestamp) -> Result<usize, ApiError> {
    let actor = policy::id(look, "user_id")?;
    let id = policy::id(look, "id")?;
    // An open id, including one from before we recorded attempts, may already have a result.
    // Ask outside the transaction. Only an unknown command can be started under the gate below.
    let known = if send {
        let key = policy::id(&look["pending"], "id")?;
        match command(actor, id, key, None).await {
            Seen::Unknown => None,
            answer => Some(answer),
        }
    } else {
        None
    };
    let mut tx = match db.mcp_actor(actor).await {
        Ok(tx) => tx,
        Err(crate::access::Error::Login) => return Ok(0),
        Err(error) => return Err(error.into()),
    };
    let Some(row) = locked(&mut tx, id).await? else {
        return Ok(0);
    };
    let pending = row["check_pending"].clone();
    let Some(key) = pending["id"].as_str().and_then(|v| v.parse::<Uuid>().ok()) else {
        return Ok(0);
    };
    if pending["id"] != look["pending"]["id"] {
        return Ok(0);
    }
    let sent = time(&pending["sent"]);
    // Paused, edited or ended since: the look is called off. A command not marked as sent may be on its way.
    if pending["revision"] != row["revision"]
        || !row["ended"].is_null()
        || row["enabled"] != true && pending["hand"].is_null()
    {
        clear(&mut tx, id).await?;
        tx.commit().await?;
        stop(actor, id, &key.simple().to_string()).await;
        return Ok(0);
    }
    if !crate::own_computer::hers_unwatched(&mut tx, id).await? {
        let started = failed(&mut tx, &row, NOT_ALLOWED, "", now, db.origin()).await?;
        tx.commit().await?;
        if sent.is_some() {
            stop(actor, id, &key.simple().to_string()).await;
        }
        return Ok(started);
    }
    // A finished look whose run could not start yet waits: quiet time, a busy conversation, the budget. One not yet
    // sent waits for a free place, as runs do.
    let start = sent.is_none() && pending["after"].is_null() && known.is_none();
    if time(&pending["after"]).is_some_and(|after| after > now) || start && !send {
        return Ok(0);
    }
    if start && pending["hand"].is_null() && row["origin"] == "lumen" {
        if let Some(hold) = crate::wake::gate(&mut tx, &row, now).await? {
            clear(&mut tx, id).await?;
            crate::wake::hold(&mut tx, id, hold).await?;
            tx.commit().await?;
            return Ok(0);
        }
        tx.woken_project(policy::id(&row, "wake_conversation")?)
            .await?;
    }
    if start {
        mark(&mut tx, id, "attempted", now).await?;
    }
    let text = start.then(|| row["check_command"].as_str().unwrap_or_default().to_owned());
    // No network in a transaction.
    tx.commit().await?;
    if start && let Some(job) = pending["drop"].as_str() {
        stop(actor, id, &job.replace('-', "")).await;
    }
    let seen = match known {
        Some(answer) => answer,
        None => command(actor, id, key, text.as_deref()).await,
    };
    let mut tx = db.mcp_actor(actor).await?;
    let Some(row) = locked(&mut tx, id).await? else {
        // Deleted meanwhile, not merely held by another: its command ends.
        let there: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM routines WHERE id=$1 AND user_id=lumen_uid())",
        )
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
        if !there {
            stop(actor, id, &key.simple().to_string()).await;
        }
        return Ok(0);
    };
    // Paused or edited meanwhile: the command ends now, the next round calls the look off.
    if row["check_pending"]["id"] != pending["id"] || row["revision"] != pending["revision"] {
        drop(tx);
        stop(actor, id, &key.simple().to_string()).await;
        return Ok(0);
    }
    let mut ends = false;
    let started = match seen {
        Seen::Running => {
            if sent.is_some_and(|sent| sent + standstill() < now) {
                ends = true;
                failed(&mut tx, &row, TOO_LONG, "", now, db.origin()).await?
            } else {
                if sent.is_none() {
                    mark(&mut tx, id, "sent", now).await?;
                }
                0
            }
        }
        Seen::Unreachable => {
            let waited = ["after", "sent", "since"]
                .iter()
                .find(|field| !pending[**field].is_null());
            if waited.is_some_and(|field| older(&pending[*field], now)) {
                ends = sent.is_some();
                failed(&mut tx, &row, UNREACHABLE, "", now, db.origin()).await?
            } else {
                0
            }
        }
        // It fails, and the next one comes at its time; a start that has no next one is told why. What had already
        // found something is told too: the command may count it as seen.
        Seen::Unclear | Seen::Unknown => {
            if !pending["after"].is_null() {
                failed(&mut tx, &row, LOST, "", now, db.origin()).await?
            } else if row["once"] == true {
                failed(&mut tx, &row, UNCLEAR, "", now, db.origin()).await?
            } else {
                clear(&mut tx, id).await?;
                0
            }
        }
        Seen::Failed(reason, output) => {
            failed(&mut tx, &row, &reason, &output, now, db.origin()).await?
        }
        Seen::Nothing => {
            record(
                &mut tx,
                id,
                json!({"at":now.to_string(),"outcome":"nothing"}),
            )
            .await?;
            // „Nur beim nächsten Mal“: it has looked, and there was nothing.
            if row["once"] == true {
                crate::wake::end(&mut tx, id).await?;
            }
            0
        }
        Seen::News(output, cut) => {
            let mut data = json!({"ausgabe":output});
            if cut.is_some() {
                data["anfang_fehlt"] = json!(true);
            }
            let input = crate::routine_events::input("nachsehen", &data)?;
            let outcome = json!({"at":now.to_string(),"outcome":"news"});
            usize::from(begin(&mut tx, &row, &input, outcome, now, db.origin()).await?)
        }
    };
    tx.commit().await?;
    if ends {
        stop(actor, id, &key.simple().to_string()).await;
    }
    Ok(started)
}

pub(crate) fn standstill() -> SignedDuration {
    SignedDuration::from_secs(LIMITS.stall.as_secs() as i64)
}

fn older(value: &Value, now: Timestamp) -> bool {
    time(value).is_some_and(|since| since + standstill() < now)
}

async fn mark(
    tx: &mut RequestTransaction,
    id: Uuid,
    field: &str,
    at: Timestamp,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE routines SET check_pending=check_pending||jsonb_build_object($2::text,$3::text) WHERE id=$1")
        .bind(id)
        .bind(field)
        .bind(at.to_string())
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The look is over without an outcome. „Nur beim nächsten Mal“ has no other time: the one it looked for (`due`) is
/// still to come.
async fn clear(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    sqlx::query("UPDATE routines SET check_pending=NULL,next_run=CASE WHEN once AND ended IS NULL AND next_run IS NULL AND trigger IN ('interval','schedule') THEN (check_pending->>'due')::timestamptz ELSE next_run END WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The look is over: `check_last` says what came of it.
async fn record(tx: &mut RequestTransaction, id: Uuid, last: Value) -> Result<(), ApiError> {
    sqlx::query("UPDATE routines SET check_pending=NULL,check_last=$2 WHERE id=$1")
        .bind(id)
        .bind(Json(last))
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Starts the run for what a look found, with it as data below the routine's text; `outcome` is what `check_last`
/// says of it. `false`: not now, the look waits.
async fn begin(
    tx: &mut RequestTransaction,
    row: &Value,
    input: &str,
    outcome: Value,
    now: Timestamp,
    server: &str,
) -> Result<bool, ApiError> {
    let id = policy::id(row, "id")?;
    let pending = &row["check_pending"];
    let started = if let Some(key) = pending["hand"].as_str().and_then(|v| v.parse().ok()) {
        let chain: Option<Vec<String>> =
            serde_json::from_value(pending["chain"].clone()).map_err(|_| invalid())?;
        !matches!(
            routine_jobs::by_hand(tx, row, key, chain.as_deref(), Some(input), server).await?,
            External::Deferred("busy" | "budget", _)
        )
    } else {
        let active = routine_jobs::active(tx, id).await?;
        let mut due = row.clone();
        due["next_run"] = pending["due"].clone();
        !active && routine_jobs::ordinary(tx, &due, now, false, server, Some(input)).await?
    };
    if started {
        record(tx, id, outcome).await?;
    } else {
        // What it found is known already, also while its start waits.
        if row["check_pending"]["after"].is_null() {
            sqlx::query("UPDATE routines SET check_last=$2 WHERE id=$1")
                .bind(id)
                .bind(Json(outcome))
                .execute(tx.connection())
                .await?;
        }
        // At the time the start was moved to (quiet time, budget), else soon: not at the next regular one.
        let moved: Option<Option<String>> = sqlx::query_scalar(
            "SELECT to_jsonb(next_run)#>>'{}' FROM routines WHERE id=$1 AND next_run IS DISTINCT FROM $2::text::timestamptz",
        )
        .bind(id)
        .bind(row["next_run"].as_str())
        .fetch_optional(tx.connection())
        .await?;
        let after = moved
            .flatten()
            .and_then(|moved| moved.parse().ok())
            .filter(|moved| *moved > now)
            .unwrap_or(now + crate::wake::BUSY);
        mark(tx, id, "after", after).await?;
    }
    Ok(started)
}

/// A look that did not work: the person learns it once, and after twelve in a row the routine stops, as a wake with
/// twelve empty runs does. A wake for the next time only has no next one: its run starts and is told why.
async fn failed(
    tx: &mut RequestTransaction,
    row: &Value,
    reason: &str,
    output: &str,
    now: Timestamp,
    server: &str,
) -> Result<usize, ApiError> {
    let id = policy::id(row, "id")?;
    let hand = !row["check_pending"]["hand"].is_null();
    let last = &row["check_last"];
    let before = if last["outcome"] == "failed" {
        last["failures"].as_u64().unwrap_or(0)
    } else {
        0
    };
    // A look by hand is seen at once and counts for nothing.
    let failures = before + u64::from(!hand);
    let since = if before > 0 {
        last["since"].clone()
    } else {
        json!(now.to_string())
    };
    let mut outcome = json!({"at":now.to_string(),"outcome":"failed","reason":reason,"failures":failures,"since":since});
    if row["check_rule"].is_object() {
        outcome["found"] = json!(last["found"] == true);
        outcome["open"] = last["open"].clone();
        outcome["partial"] = last["partial"].clone();
        outcome["hidden"] = last["hidden"].clone();
        outcome["tools"] = last["tools"].clone();
    }
    if row["once"] == true && !hand {
        let mut data = json!({"gescheitert":reason,"ausgabe":output});
        if row["check_rule"].is_object() {
            data["Prüfsatz"] = row["check_rule"]["claim"].clone();
        }
        let input = crate::routine_events::input("nachsehen", &data)?;
        return Ok(usize::from(
            begin(tx, row, &input, outcome, now, server).await?,
        ));
    }
    record(tx, id, outcome).await?;
    if hand {
        return Ok(0);
    }
    let stops = failures >= crate::wake::IDLE as u64;
    if stops {
        policy::pause(tx, row, STOPPED).await?;
    }
    if failures == 1 || stops {
        tell(tx, row, stops, reason, output, &since, now).await?;
    }
    Ok(0)
}

/// The reason of a failed look, and below it the end of what the command printed, as far as a Mitteilung holds it.
/// Only she reads it there: the server keeps the output nowhere else.
fn explained(reason: &str, output: &str) -> String {
    let room = crate::notification_delivery::BODY.saturating_sub(reason.chars().count() + 1);
    let mut end: Vec<char> = output
        .chars()
        .rev()
        .filter(|c| matches!(c, '\n' | '\t') || !c.is_control())
        .take(room)
        .collect();
    end.reverse();
    let end: String = end.into_iter().collect();
    match end.trim() {
        "" => reason.to_owned(),
        end => format!("{reason}\n{end}"),
    }
}

/// The notice about a routine whose look does not work, once per run of failures; `stops`: it was paused for it.
async fn tell(
    tx: &mut RequestTransaction,
    row: &Value,
    stops: bool,
    reason: &str,
    output: &str,
    since: &Value,
    now: Timestamp,
) -> Result<(), ApiError> {
    let id = policy::id(row, "id")?;
    let name = row["name"].as_str().unwrap_or_default();
    let title = if stops {
        format!("„{name}“ angehalten: Das Nachsehen scheitert")
    } else {
        format!("„{name}“ kann nicht nachsehen")
    };
    let visible = crate::notification_delivery::after_quiet(tx, now)
        .await?
        .unwrap_or(now);
    let prefs = crate::notification_delivery::settings(tx).await?;
    crate::notification_delivery::publish(
        tx,
        crate::notification_delivery::Notice {
            task_id: None,
            title: &title,
            body: &explained(reason, output),
            kind: "problem",
            key: &format!(
                "routine.check{}:{id}:{}",
                if stops { ".stopped" } else { "" },
                since.as_str().ok_or_else(invalid)?
            ),
            origin: json!({"kind":"routine","id":id}),
            attention: true,
            proactive: false,
            visible,
        },
        &prefs,
    )
    .await?;
    Ok(())
}
