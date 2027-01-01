//! The person's yes that a tool call waits for, recorded on its receipt: once per run before commands and file
//! transfers on her computer, where a yes is needed (`own_computer::admit`), for what a tool does in her name before
//! it is done, and once per ambiguous internal write after a worker loss. Every plan that asks says it
//! the same way, as `title` (the question), `body` (the words themselves), `lines` (label and text of what it adds)
//! and `note` (what her yes means, a paragraph to a line): the one card of the page shows exactly that, no matter what is asked.
//! Which window of a device may show and answer a card, the plan says itself (`window`). What her yes does is the
//! tool's: where the contract says `runs_on_yes`, her yes is the call itself made once more with the plan she was shown
//! (`tool::carry`); otherwise it lets the run go on.
//! It also says what follows her answer, in fields the server reads without knowing what was asked: `notice` (`title` and
//! `body` of the Mitteilung while the run waits; `{more}` and `{until}` stand where the server puts "und 2 weitere" and the time
//! the request lapses), `outcome` (what the run is told of her yes `allowed`, her no `declined` and no answer `expired`, and
//! optionally `restarted`, what it is told of her yes after a restart) and, written by whoever carries her yes out, `effect`
//! (what it did, for the page of the run; its `line`, `what` and `subject` of it, is what stands of it under the
//! message a run is about, like the steps of `acts` do).
//! A question of a connected service (`mcp_questions`) is such a card too: what she fills in stands in its `lines`,
//! and what she filled in is checked there and kept on the receipt. Her yes runs nothing by itself: the run makes the
//! call again and the answer goes with it (`mcp_receipts`).
use crate::{
    access::{Database, RequestTransaction, ToolCall, Yes},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Entscheidung ist abgelaufen oder der Auftrag hat sich geändert.",
);
/// At most 500 characters each, or the worker's call replaces the text (`worker::clock::internal`).
const ASKED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Noch nicht ausgeführt: Niemand schaut zu, und dieser Lauf oder sein Gespräch hat Fremdes gelesen. Die Person wird jetzt um ihre Erlaubnis für diesen Lauf gefragt, der Lauf wartet bis zu sieben Tage. Beende diesen Schritt. Nach ihrer Erlaubnis mache denselben Aufruf erneut; sie gilt für alle weiteren Befehle und Dateiübertragungen dieses Laufs. lumen_computer_status und lumen_computer_stop brauchen keines.",
);
const REFUSED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Nicht ausgeführt: Die Person hat den Rechner für diesen Lauf nicht erlaubt (abgelehnt oder nicht beantwortet). Starte in diesem Lauf keinen Befehl dort, übertrage keine Datei dorthin oder von dort und frage nicht erneut. Sag ihr, dass es nicht getan wurde.",
);

/// What a run is told when no further attempt of a repeated change is allowed.
const NO_REPEAT: &str = "no new permission to repeat this operation. Do not retry it";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Answer {
    allow: bool,
    /// Echoed from a card that was asked again: who it names now.
    renewed: Option<String>,
    repeat: Option<Uuid>,
    /// What she filled in on a card with fields, one object per form of the question.
    values: Option<Value>,
}

/// Only a worker loss establishes this boundary. Lock the previous receipt before looking
/// for a decision, so two listeners cannot reserve the same permission. The reservation
/// and the new start receipt commit together, before the normal tool path can run. A call that was held as a step of
/// `acts` (its answer says `done: false` and names the step) made no change: her yes stands in the step.
/// A call of a `command` (`tool_dispatch::script`) started before that boundary is no repetition: the command
/// ran on through the loss and knows what it did.
pub(crate) async fn repeat(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
    call: Uuid,
    name: &str,
    arguments: &Value,
    command: Option<&str>,
) -> Result<Option<&'static str>, ApiError> {
    let previous: Option<Uuid> = sqlx::query_scalar(
        "SELECT c.id FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id
         WHERE t.id=$1 AND t.generation=$2 AND t.actor_id=lumen_uid() AND t.state='running'
           AND c.actor_id=t.actor_id AND c.data_owner=t.data_owner AND c.name=$3 AND c.state='completed'
           AND NOT coalesce(c.result->>'done'='false' AND jsonb_exists(c.result,'act'),false)
           AND jsonb_exists(t.engine_trace#>'{resume,before_restart}',c.id::text)
           AND NOT EXISTS(SELECT 1 FROM assistant_tool_calls r WHERE r.task_id=t.id AND r.name='lumen_computer_run'
             AND r.result->>'id'=$4 AND (jsonb_exists(t.engine_trace#>'{resume,before_restart}',r.id::text)
               OR jsonb_exists(r.result,'settled')))
         ORDER BY c.created DESC,c.id DESC LIMIT 1 FOR UPDATE OF c")
        .bind(task).bind(generation).bind(name).bind(command).fetch_optional(tx.connection()).await?;
    let Some(previous) = previous else {
        return Ok(None);
    };
    let decision: Option<(Uuid, bool)> = sqlx::query_as(
        "SELECT c.id, c.decision_state='queued' AND c.decision_generation+1=$2
            AND c.decision_expires>clock_timestamp() AND c.arguments=$5
            AND NOT jsonb_exists(c.confirmation,'used')
         FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id
         WHERE t.id=$1 AND c.actor_id=lumen_uid() AND c.data_owner=t.data_owner AND c.name=$3
           AND c.confirmation->>'repeat'=$4 AND c.state='failed'
           AND (NOT jsonb_exists(c.confirmation,'used') OR c.arguments=$5)
         ORDER BY c.created DESC,c.id DESC LIMIT 1 FOR UPDATE OF c",
    )
    .bind(task)
    .bind(generation)
    .bind(name)
    .bind(previous.to_string())
    .bind(SqlJson(arguments))
    .fetch_optional(tx.connection())
    .await?;
    if let Some((id, true)) = decision {
        let used=sqlx::query("UPDATE assistant_tool_calls SET confirmation=confirmation||jsonb_build_object('used',$2::uuid)
             WHERE id=$1 AND decision_expires>clock_timestamp() AND NOT jsonb_exists(confirmation,'used')")
            .bind(id).bind(call).execute(tx.connection()).await?;
        if used.rows_affected() != 1 {
            return Err(CHANGED);
        }
        return Ok(None);
    }
    let text = if decision.is_some() {
        "Nicht ausgeführt. Für diese weitere Änderung gibt es keine gültige einmalige Erlaubnis. Nicht erneut versuchen."
    } else {
        "Noch nicht ausgeführt. Nach der Unterbrechung könnte dies eine Wiederholung sein. Der Auftrag wartet auf eine einmalige Entscheidung. Beende diesen Schritt."
    };
    if decision.is_none() {
        let english = crate::english::chosen(tx).await?;
        let say = |german: &str| crate::english::say(english, german);
        let plan = json!({"repeat": previous, "name":name, "title": say("Weitere Änderung erlauben?"), "code": true,
            "lines": [{"label": say("Bereits ausgeführt"), "text": say(&crate::tool_contract::label(name))}],
            "note": format!("{}\n{}: {previous}", say("Nach der Unterbrechung könnte sich die Änderung wiederholen. Deine Erlaubnis gilt nur für die Angaben oben."), say("Vorheriger Beleg")),
            "notice": {"title": "Der Auftrag wartet auf deine Erlaubnis", "body": "Nach einer Unterbrechung könnte eine Änderung doppelt erfolgen. Prüfe sie im Browser im Auftrag. Ohne deine Erlaubnis bleibt sie aus. Offen bis {until}."},
            "outcome": {"allowed": "the person allowed one additional attempt with the exact requested arguments. The decision ran nothing. Retry that call unchanged once", "restarted": NO_REPEAT, "declined": NO_REPEAT, "expired": NO_REPEAT}});
        request(tx, task, generation, call, &plan).await?;
    }
    let changed = sqlx::query(
        "UPDATE assistant_tool_calls SET state='failed',error=$2,result=jsonb_build_object('error',$2::text),finished=now()
         WHERE id=$1 AND actor_id=lumen_uid() AND state='started'")
        .bind(call).bind(text).execute(tx.connection()).await?;
    if changed.rows_affected() != 1 {
        return Err(CHANGED);
    }
    Ok(Some(text))
}

/// What keeps this command or transfer from starting, if anything. Her yes holds for the whole run, whatever it
/// does there; a run is asked once. The call that asks records the request on its own receipt and ends refused, so that the run, once
/// continued, makes the call again (a completed receipt would count as already done).
pub(crate) async fn computer(
    call: &mut ToolCall,
    receipt: Uuid,
    computer: Uuid,
    name: &str,
) -> Result<Option<ApiError>, ApiError> {
    let task = call.run().ok_or(crate::access::Error::Scope)?.0;
    let states: Vec<String> = sqlx::query_scalar("SELECT decision_state FROM assistant_tool_calls WHERE task_id=$1 AND actor_id=lumen_uid() AND name IN ('lumen_computer_run','lumen_files_transfer') AND jsonb_exists(confirmation,'device') AND decision_state IS NOT NULL")
        .bind(task)
        .fetch_all(call.request.connection())
        .await?;
    let any = |wanted: &str| states.iter().any(|state| state == wanted);
    if any("queued") {
        return Ok(None);
    }
    if any("declined") || any("expired") {
        return Ok(Some(REFUSED));
    }
    if !any("pending") {
        let english = crate::english::chosen(&mut call.request).await?;
        let say = |german: &str| crate::english::say(english, german);
        let (title, body) = if call.name == "lumen_files_transfer" {
            (
                say("Dateiübertragung auf deinem Rechner erlauben?"),
                crate::file_transfer::described(&call.arguments, english),
            )
        } else {
            (
                say("Befehl auf deinem Rechner erlauben?"),
                call.arguments["command"].clone(),
            )
        };
        let plan = json!({"title": title, "body": body, "code": true, "device": computer, "name": name,
            "lines": [{"label": say("Rechner"), "text": name}],
            "note": say("Niemand schaut zu, und Lumen hat Fremdes gelesen. Deine Erlaubnis gilt für alle weiteren Befehle und Dateiübertragungen dieses Auftrags, auch auf anderen deiner Rechner."),
            "notice": {"title": "Der Auftrag wartet auf deine Erlaubnis", "body": format!("Lumen möchte in diesem Auftrag Befehle auf „{name}“ ausführen oder Dateien dorthin oder von dort übertragen. Offen bis {until}; ohne deine Erlaubnis startet dort nichts. Sieh dir im Auftrag an, womit es beginnt: in Lumen im Browser oder am iPhone unter Einstellungen → Technische Aufträge.", until = "{until}")},
            "outcome": {"allowed": "she allowed commands and file transfers on her computer for this run. Her yes started nothing: if a call of lumen_computer_run or lumen_files_transfer asked and has not run since, make that same call again now; no command or file transfer of this run asks again",
                "declined": "she declined; nothing was started. Do not start a command on her computer and do not transfer a file to or from it in this run, and say that it was not done",
                "expired": "no answer arrived within seven days; nothing was started. Do not start a command on her computer and do not transfer a file to or from it in this run, and say that it was not done"}});
        ask(call, receipt, &plan).await?;
    }
    Ok(Some(ASKED))
}

/// The newest hand-over of the run of this call that was put to her: its receipt, her answer, and whether a call has
/// taken it since (`own_computer::hand_over`).
pub(crate) async fn handover(
    call: &mut ToolCall,
) -> Result<Option<(Uuid, String, bool)>, ApiError> {
    let task = call.run().ok_or(crate::access::Error::Scope)?.0;
    Ok(sqlx::query_as("SELECT id,decision_state,jsonb_exists(confirmation,'used') FROM assistant_tool_calls WHERE task_id=$1 AND actor_id=lumen_uid() AND name=$2 AND decision_state IS NOT NULL ORDER BY created DESC,id DESC LIMIT 1")
        .bind(task)
        .bind(crate::own_computer::HAND_OVER)
        .fetch_optional(call.request.connection())
        .await?)
}

/// Her „Fertig“ on `card` is taken by the call `by`: each one counts once.
pub(crate) async fn handed(
    tx: &mut RequestTransaction,
    card: Uuid,
    by: Uuid,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE assistant_tool_calls SET confirmation=confirmation||jsonb_build_object('used',$2::uuid) WHERE id=$1 AND actor_id=lumen_uid()")
        .bind(card)
        .bind(by)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Asks her to take over the browser at `url`: she operates it herself (`own_computer::view`) while the run waits.
/// `lost`: the browser of her last „Fertig“ runs no more.
pub(crate) async fn hand_over(
    call: &mut ToolCall,
    receipt: Uuid,
    url: &str,
    reason: &str,
    lost: bool,
) -> Result<(), ApiError> {
    let english = crate::english::chosen(&mut call.request).await?;
    let say = |german: &str| crate::english::say(english, german);
    let alone = "Nur du bedienst diesen Browser. Dein Passwort gibst du selbst ein; bis du „Fertig“ tippst, sieht Lumen nichts davon. Was du dort herunterlädst, liegt aber sofort bei Lumen. Nach „Fertig“ arbeitet Lumen darin weiter und kann dort alles, was du kannst. Mit dem Ende des Auftrags ist die Anmeldung wieder weg.";
    let note = if lost {
        format!(
            "{}\n{}",
            say("Der Browser von vorhin läuft nicht mehr, darum noch einmal."),
            say(alone)
        )
    } else {
        say(alone)
    };
    let plan = json!({"title": say("Lumen braucht deine Anmeldung"), "body": reason, "url": url,
        "lines": [{"label": say("Adresse"), "text": url},
            {"label": say("Browser"), "field": {"at":0, "name":"browser", "type":"browser", "label": say("Browser öffnen")}}],
        "note": note,
        "notice": {"title": "Lumen braucht deine Anmeldung", "body": "Eine Anmeldung oder Bestätigung kannst nur du erledigen. Öffne den Auftrag in Lumen im Browser. Offen bis {until}; ohne dich geschieht dort nichts."},
        "outcome": {"allowed": "she operated the browser herself and handed it back. Call lumen_computer_hand_over again with the same url now: it answers the port of that browser",
            "declined": "she did not hand the browser back; you got no access through this card, and a browser from an earlier hand-over is no longer yours. What she did there herself is unknown; files downloaded there may be in Downloads/. Do not ask again in this run and say what was not done. If she has a connected computer with a browser program, do it there",
            "expired": "no answer arrived within seven days; you got no access through this card. What she did there herself is unknown; files downloaded there may be in Downloads/. Do not ask again in this run and say what was not done"}});
    ask(call, receipt, &plan).await
}

/// A run that reaches no network (`acts::exposed`, nobody watching) gets none through a look either: her yes to
/// exactly this command and wake. A refusal still applies to the command, whatever the schedule.
pub(crate) async fn look(
    call: &mut ToolCall,
    receipt: Uuid,
    name: &str,
    command: &str,
    clock: &Value,
    until: Option<jiff::Timestamp>,
) -> Result<bool, ApiError> {
    let task = call.run().ok_or(crate::access::Error::Scope)?.0;
    let zone = clock["timezone"].as_str().ok_or_else(invalid)?;
    // A change can inherit a one-time wake whose next run moves while she decides.
    let inherited = clock["once"] == true && call.arguments["at"].is_null();
    let at = if clock["once"] == true {
        crate::automation_policy::time(clock, "next_run")?.or(crate::automation_policy::time(
            &clock["check_pending"],
            "due",
        )?)
    } else {
        None
    };
    let when = crate::wake::when(clock);
    let values = |english: bool, show_date: bool| {
        let date = |at| {
            let local = crate::wake::local(at, zone);
            let text = if english {
                crate::english::dated(&local)
            } else {
                local
            };
            format!("{text} ({zone})")
        };
        let mut timing = crate::english::say(english, &when);
        if let Some(at) = at.filter(|_| show_date) {
            timing += &format!(", {}", date(at));
        }
        let mut values = vec![name.to_owned(), timing];
        if let Some(until) = until {
            values.push(date(until));
        }
        values
    };
    // A change can inherit a different name or clock even with unchanged arguments. Match the
    // values she saw in either language, never the labels. Different calls can make separate wakes.
    // Older cards can have either just “once” or “once, <date>”. Keep the kind on both.
    let states: Vec<String> = sqlx::query_scalar(
        "SELECT decision_state FROM assistant_tool_calls
         WHERE task_id=$1 AND actor_id=lumen_uid() AND name='lumen_wake'
           AND confirmation->>'body'=$2 AND decision_state IS NOT NULL
           AND (decision_state<>'queued' OR (arguments=$3
                AND (CASE WHEN $6 THEN jsonb_set(jsonb_path_query_array(confirmation->'lines', '$[*].text'),
                    '{1}', to_jsonb(split_part(confirmation#>>'{lines,1,text}', ', ', 1)))
                    ELSE jsonb_path_query_array(confirmation->'lines', '$[*].text') END) IN ($4, $5)))",
    )
    .bind(task)
    .bind(command)
    .bind(SqlJson(&call.arguments))
    .bind(SqlJson(values(false, !inherited)))
    .bind(SqlJson(values(true, !inherited)))
    .bind(inherited)
    .fetch_all(call.request.connection())
    .await?;
    let any = |wanted: &str| states.iter().any(|state| state == wanted);
    if any("queued") {
        return Ok(true);
    }
    if any("declined") || any("expired") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nicht eingerichtet: Die Person hat diesen Befehl nicht erlaubt (abgelehnt oder nicht beantwortet). Frage nicht erneut und sag ihr, dass es nicht getan wurde.",
        ));
    }
    if !any("pending") {
        let english = crate::english::chosen(&mut call.request).await?;
        let say = |german: &str| crate::english::say(english, german);
        let lines: Vec<_> = ["Wecken", "Wann", "Bis"]
            .into_iter()
            .zip(values(english, true))
            .map(|(label, text)| json!({"label":say(label),"text":text}))
            .collect();
        let plan = json!({"title": say("Nachsehen mit Internet erlauben?"), "body": command, "code": true,
            "lines": lines,
            "note": say("Niemand schaut zu, und Lumen hat Privates und Fremdes gelesen. Mit deiner Erlaubnis läuft genau dieser Befehl vor jedem Start mit Internet auf Lumens Rechner, bis das Wecken endet."),
            "notice": {"title": "Ein Wecken wartet auf deine Erlaubnis", "body": format!("Lumen möchte mit „{name}“ regelmäßig auf Lumens Rechner nachsehen. Offen bis {until}; ohne deine Erlaubnis wird nichts eingerichtet. Sieh dir den Befehl im Auftrag an.", until = "{until}")},
            "outcome": {"allowed": "she allowed exactly this command. Nothing is set up yet: make the same lumen_wake call again",
                "declined": "she declined; the wake was not set or changed. Say so",
                "expired": "no answer arrived within seven days; the wake was not set or changed. Say so"}});
        ask(call, receipt, &plan).await?;
    }
    Ok(false)
}

/// Records on the call's own receipt that it asks the person: `plan` is what she is shown. The run then waits.
pub(crate) async fn ask(call: &mut ToolCall, receipt: Uuid, plan: &Value) -> Result<(), ApiError> {
    let (task, generation) = call.run().ok_or(crate::access::Error::Scope)?;
    request(&mut call.request, task, generation, receipt, plan).await
}

/// Whether the plan says everything the server reads of it later: the question, the Mitteilung and the three answers.
fn complete(plan: &Value) -> bool {
    let said = |text: &Value| text.as_str().is_some_and(|text| !text.is_empty());
    said(&plan["title"])
        && said(&plan["notice"]["title"])
        && said(&plan["notice"]["body"])
        && ["allowed", "declined", "expired"]
            .iter()
            .all(|answer| said(&plan["outcome"][answer]))
}

pub(crate) async fn request(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
    receipt: Uuid,
    plan: &Value,
) -> Result<(), ApiError> {
    if !complete(plan) {
        return Err(invalid());
    }
    let count=sqlx::query("UPDATE assistant_tool_calls SET confirmation=$1,decision_state='pending',decision_generation=$2,decision_expires=clock_timestamp()+make_interval(days=>$3) WHERE id=$4 AND task_id=$5 AND actor_id=lumen_uid() AND state='started' AND confirmation IS NULL")
        .bind(SqlJson(plan)).bind(generation).bind(crate::service_calls::RUN_WAITS_DAYS).bind(receipt).bind(task).execute(tx.connection()).await?.rows_affected();
    if count != 1 {
        return Err(CHANGED);
    }
    Ok(())
}

/// Records on the receipt what her yes did (`effect`), for the page of the run: whoever carries a yes out says it.
pub(crate) async fn effect(
    tx: &mut RequestTransaction,
    receipt: Uuid,
    done: Value,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE assistant_tool_calls SET confirmation=confirmation||jsonb_build_object('effect',$2::jsonb) WHERE id=$1 AND actor_id=lumen_uid()")
        .bind(receipt)
        .bind(SqlJson(done))
        .execute(tx.connection())
        .await?;
    Ok(())
}

pub(crate) async fn pending(
    tx: &mut RequestTransaction,
    task: Uuid,
    show_repeat: bool,
) -> Result<Vec<SqlJson<Value>>, ApiError> {
    // One at a time. For the computer one answer settles every request of the run, a message to a chat only itself.
    // What she is shown is what the plan says (`title`, `body`, `lines`, `note`); `together` says that her yes may be
    // given with the steps of the run, `code` how the body is to be read (a command, or Markdown); `chat` is read by the
    // installed desktop (`desktop_backend.tool_card`). A card with something to fill in (a line says `field`) is shown
    // only where it can be filled in.
    Ok(sqlx::query_scalar(concat!("SELECT jsonb_build_object('kind','tool','id',c.id,'tool',c.name,'title',confirmation->>'title',
        'body',CASE WHEN jsonb_exists(confirmation,'repeat') THEN c.arguments::text ELSE confirmation->>'body' END,
        'lines',coalesce(confirmation->'lines','[]'::jsonb),'note',confirmation->>'note','together',coalesce((confirmation->>'together')::boolean,false),'code',coalesce(confirmation->'code','false'::jsonb),
        'device',confirmation->>'device','device_name',confirmation->>'name','chat',confirmation->>'chat') || jsonb_strip_nulls(jsonb_build_object('renewed',confirmation->>'renewed')) || CASE WHEN jsonb_exists(confirmation,'repeat') THEN jsonb_build_object('repeat',confirmation->>'repeat') ELSE '{}'::jsonb END
        FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id
        WHERE c.task_id=$1 AND c.actor_id=lumen_uid() AND decision_state='pending' AND decision_expires>clock_timestamp() AND (t.state='waiting_approval' AND t.generation=decision_generation OR ", crate::access::outlives!("$3"), ") AND ($2 OR NOT jsonb_exists(confirmation,'repeat') AND NOT jsonb_path_exists(coalesce(confirmation->'lines','[]'::jsonb),'$[*].field')) ORDER BY c.created,c.id LIMIT 1")).bind(task).bind(show_repeat).bind(crate::tool_contract::on_yes()).fetch_all(tx.connection()).await?)
}

/// The one step the chat window of a device may see and answer (`proposal_api::begin_step`): a plan that says `window`, of a
/// run she asked in a chat. No command, file, service or other proposal.
async fn window_step(tx: &mut RequestTransaction, task: Uuid, id: Uuid) -> Result<bool, ApiError> {
    let says: Option<bool> = sqlx::query_scalar("SELECT coalesce((c.confirmation->>'window')::boolean,false) FROM assistant_tool_calls c JOIN chat_runs r ON r.task_id=c.task_id AND r.user_id=c.actor_id WHERE c.id=$1 AND c.task_id=$2 AND c.actor_id=lumen_uid()")
        .bind(id)
        .bind(task)
        .fetch_optional(tx.connection())
        .await?;
    Ok(says.unwrap_or(false))
}

/// The tool asks her again instead of carrying out her yes (`tool::carry`): `plan` is what she is shown now, in the place of
/// the card she saw. Her answer is refused and the new card stays, so the run still waits.
pub(crate) async fn ask_again(call: &mut ToolCall, plan: &Value) -> Result<(), ApiError> {
    let receipt = call.yes().ok_or_else(invalid)?.receipt;
    let (task, _) = call.run().ok_or(crate::access::Error::Scope)?;
    sqlx::query("UPDATE assistant_tool_calls SET confirmation=$1 WHERE id=$2 AND task_id=$3 AND actor_id=lumen_uid()")
        .bind(SqlJson(plan))
        .bind(receipt)
        .bind(task)
        .execute(call.request.connection())
        .await?;
    call.asked_again();
    Ok(())
}

pub async fn listing(
    State(db): State<Database>,
    Path(task): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, window) = crate::proposal_api::begin_step(&db, &headers, &Method::GET).await?;
    if !window {
        crate::task_read::result_area(&mut tx, task, db.origin(), "tasks").await?;
    }
    let show_repeat =
        uri.query() == Some("repeat=true") && tx.session.device == crate::access::Device::Browser;
    let mut list = pending(&mut tx, task, show_repeat).await?;
    if window
        && let Some(id) = list.first().and_then(|r| r.0["id"].as_str())
        && !window_step(&mut tx, task, id.parse().map_err(|_| invalid())?).await?
    {
        list.clear();
    }
    if let Some(row) = list.first().filter(|r| r.0["repeat"].is_string()) {
        let current:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND state='waiting_approval'")
            .bind(task).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?;
        crate::task_control::original(&db, &mut tx, task, &current.0, db.origin(), true).await?;
        crate::access::confirmation_authority(
            &mut tx,
            task,
            current.0["generation"].as_i64().ok_or(CHANGED)? as i32,
            row.0["tool"].as_str().ok_or(CHANGED)?,
        )
        .await?;
    }
    tx.commit().await?;
    Ok(Json(json!(
        list.into_iter().map(|x| x.0).collect::<Vec<_>>()
    )))
}

pub async fn reply(
    State(db): State<Database>,
    Path((task, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
    Json(answer): Json<Answer>,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, window) = if uri.path().starts_with("/bridge/") {
        let tx = crate::task_approvals::receiver(&db, &headers, &Method::POST, true).await?;
        (tx, false)
    } else {
        let (mut tx, window) =
            crate::proposal_api::begin_step(&db, &headers, &Method::POST).await?;
        // Her yes is hers, also here (`task_approvals::receiver`).
        crate::task_approvals::needs_key(&mut tx).await?;
        (tx, window)
    };
    if window && !window_step(&mut tx, task, id).await? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diesen Schritt erlaubst du in Lumen, nicht in diesem Fenster.",
        ));
    }
    // A paired desktop locks its own row for each of its requests and then reads her tasks, or answers this very
    // request. Every answer takes the row of the asked desktop first, before `result_area` shares the task, or the
    // two (or two answers) wait for each other. The recorded preview that names the desktop never changes.
    let target: Option<Option<Uuid>> = sqlx::query_scalar("SELECT (confirmation->>'device')::uuid FROM assistant_tool_calls WHERE id=$1 AND task_id=$2 AND actor_id=lumen_uid()")
        .bind(id).bind(task).fetch_optional(tx.connection()).await?;
    if let Some(target) = target.flatten() {
        let user = tx.session.id;
        sqlx::query("SELECT id FROM devices WHERE id=$1 AND user_id=$2 FOR UPDATE")
            .bind(target)
            .bind(user)
            .execute(tx.registry().await?)
            .await?;
        tx.actor_role().await?;
    }
    if !window {
        crate::task_read::result_area(&mut tx, task, db.origin(), "tasks").await?;
    }
    // Both replies can hold a shared lock on the task here. A second reply must not
    // wait on the receipt while the first one needs the task exclusively to resume.
    let (plan,generation,name,arguments):(SqlJson<Value>,i32,String,SqlJson<Value>)=sqlx::query_as("SELECT confirmation,decision_generation,name,arguments FROM assistant_tool_calls WHERE id=$1 AND task_id=$2 AND actor_id=lumen_uid() AND decision_state='pending' AND decision_expires>clock_timestamp() FOR UPDATE SKIP LOCKED")
        .bind(id).bind(task).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?;
    // A message stays hers to send after its run ended badly (`outlives!`): then nothing goes on, her yes is all of it.
    let runs = crate::tool_contract::runs_on_yes(&name);
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND (state='waiting_approval' AND generation=$2 OR $3 AND state IN ('failed','interrupted')) FOR UPDATE")
        .bind(task).bind(generation).bind(runs && plan.0.get("repeat").is_none()).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?;
    let ended = row.0["state"] != "waiting_approval";
    let generation = row.0["generation"]
        .as_i64()
        .and_then(|v| i32::try_from(v).ok())
        .ok_or(CHANGED)?;
    crate::task_control::original(&db, &mut tx, task, &row.0, db.origin(), true).await?;
    let repeat = plan.0.get("repeat");
    // The browser she signs in with is shown only where she can operate it (`pending`), and only there answered.
    let hers = plan.0["lines"]
        .as_array()
        .is_some_and(|lines| lines.iter().any(|line| line["field"]["type"] == "browser"));
    if repeat != answer.repeat.map(|v| json!(v)).as_ref()
        || ((repeat.is_some() || hers) && tx.session.device != crate::access::Device::Browser)
    {
        return Err(CHANGED);
    }
    let filled = crate::mcp_questions::answered(&plan.0, answer.allow, answer.values.as_ref())?;
    let mut result = json!({});
    let outcome = if let Some(filled) = filled {
        // What she filled in stays with the receipt. Nothing runs here: the call is made again by the run, under every
        // check of a call to a service.
        sqlx::query("UPDATE assistant_tool_calls SET confirmation=confirmation||jsonb_build_object('answer',$2::jsonb) WHERE id=$1 AND actor_id=lumen_uid()")
            .bind(id).bind(SqlJson(filled)).execute(tx.connection()).await?;
        "queued"
    } else if answer.allow {
        let source =
            crate::access::confirmation_authority(&mut tx, task, generation, &name).await?;
        if repeat.is_none() {
            if runs {
                // Her yes is the call itself, made once more as the tool with what she saw, in this answer: what it
                // refuses leaves the card open, and a card it asks again is kept as it wrote it.
                let yes = Yes {
                    plan: plan.0.clone(),
                    receipt: id,
                    renewed: answer.renewed.clone(),
                };
                let mut call =
                    ToolCall::on_yes(tx, name.clone(), arguments.0, (task, generation), yes)
                        .await?;
                let made = crate::tool::carry(&db, &mut call).await;
                let again = call.was_asked_again();
                tx = call.into_request();
                match made {
                    Ok(value) => {
                        if let Some(notice) = value["notice"].as_str() {
                            result["notice"] = json!(notice);
                        }
                    }
                    Err(error) => {
                        if again {
                            tx.commit().await?;
                        }
                        return Err(error);
                    }
                }
            } else if let Some(device) = plan.0.get("device") {
                // Only a card of a computer names one; a look (`look`) asks for a command of Lumen's own computer.
                let target = serde_json::from_value(device.clone()).map_err(|_| invalid())?;
                crate::ops_tools::permitted_target(&source, target)?;
                crate::ops_tools::permitted_target(&tx.session, target)?;
            }
        }
        // The stored word of a yes (migration 272).
        "queued"
    } else {
        "declined"
    };
    let stored = sqlx::query(
        "UPDATE assistant_tool_calls SET decision_state=$2 WHERE task_id=$1 AND actor_id=lumen_uid() AND decision_state='pending' AND decision_expires>clock_timestamp() AND CASE WHEN $4 THEN jsonb_exists(confirmation,'device') ELSE id=$3 END",
    )
    .bind(task)
    .bind(outcome)
    .bind(id)
    .bind(plan.0["device"].is_string())
    .execute(tx.connection())
    .await?;
    if stored.rows_affected() == 0 {
        return Err(CHANGED);
    }
    crate::service_decision::resume(
        &mut tx,
        &json!({"task_id":task,"task_generation":generation}),
    )
    .await?;
    if ended {
        crate::acts::over(&mut tx, Some(task)).await?;
    }
    let actor = tx.session.id;
    tx.commit().await?;
    if name == crate::own_computer::HAND_OVER && !answer.allow {
        crate::own_computer::close_browser(task, actor, &row.0["conversation_id"]).await;
    }
    result["state"] = json!(outcome);
    Ok(Json(result))
}

/// Closes the questions that ran out or whose run is over, and wakes the runs that wait for them. A run that still works
/// keeps its question, also one that ran out meanwhile (its thing was deleted): it waits on it once it is through
/// (`taskexec`), and closed before that nothing would wake it.
pub(crate) async fn expire(db: &Database) -> Result<usize, ApiError> {
    let mut worker = db.worker_transaction().await?;
    let due:Vec<(Uuid,Uuid)>=sqlx::query_as(concat!("SELECT c.id,c.actor_id FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id JOIN users u ON u.id=c.actor_id WHERE u.active AND decision_state='pending' AND (decision_expires<=clock_timestamp() AND t.state<>'running' OR t.state IN ('completed','failed','cancelled','interrupted') AND NOT (", crate::access::outlives!("$1"), ")) ORDER BY decision_expires,c.id LIMIT 100")).bind(crate::tool_contract::on_yes()).fetch_all(&mut *worker).await?;
    worker.commit().await?;
    let mut count = 0;
    for (id, actor) in due {
        let mut tx = db.mcp_actor(actor).await?;
        let closed:Option<(Uuid,i32,String,Uuid)>=sqlx::query_as(concat!("UPDATE assistant_tool_calls c SET decision_state='expired' FROM tasks t WHERE c.id=$1 AND t.id=c.task_id AND c.actor_id=lumen_uid() AND c.decision_state='pending' AND (c.decision_expires<=clock_timestamp() AND t.state<>'running' OR t.state IN ('completed','failed','cancelled','interrupted') AND NOT (", crate::access::outlives!("$2"), ")) RETURNING c.task_id,c.decision_generation,c.name,t.conversation_id"))
            .bind(id).bind(crate::tool_contract::on_yes()).fetch_optional(tx.connection()).await?;
        if let Some((task, generation, ..)) = closed {
            crate::service_decision::resume(
                &mut tx,
                &json!({"task_id":task,"task_generation":generation}),
            )
            .await?;
            count += 1;
        }
        tx.commit().await?;
        if let Some((task, _, name, conversation)) = closed
            && name == crate::own_computer::HAND_OVER
        {
            crate::own_computer::close_browser(task, actor, &json!(conversation)).await;
        }
    }
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_plan_says_the_question_the_notice_and_the_three_answers() {
        let plan = json!({"title":"Q?","notice":{"title":"T","body":"B"},
            "outcome":{"allowed":"a","declined":"d","expired":"e"}});
        assert!(complete(&plan));
        for gap in [
            json!({"title":"Q?","notice":{"title":"T","body":"B"},"outcome":{"allowed":"a","declined":"d"}}),
            json!({"title":"Q?","notice":{"title":"T"},"outcome":plan["outcome"]}),
            json!({"title":"Q?","notice":{"title":"T","body":""},"outcome":plan["outcome"]}),
            json!({"notice":plan["notice"],"outcome":plan["outcome"]}),
        ] {
            assert!(!complete(&gap), "{gap}");
        }
    }
}
