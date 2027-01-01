//! Infrastructure, changing a system. Lumen can only propose: a plan of up to twelve lines in the
//! order they run, reading ones for the checks before and after, at least one changing – or reading
//! ones only, for what a Lesezugang does not reach. A line that stands in an approved guide of the system is taken as the guide marks it; any other line is
//! the plan's own (`free`), of the kind Lumen gives; it names the page it read for it, or stands
//! „ohne Quelle“. Nothing runs until a person says yes in the browser or on their phone, and that one
//! yes is the execution of exactly this plan: bound to the system and its lines in their order (`plan_hash`),
//! for a line of a guide also to the guide's approved content, once, before it expires (after
//! seven days, like every run that waits for the person; a newer plan may replace it). Every
//! check of the proposal is made again at the yes. The server sends the steps one after the other
//! over the system's own access, asks the guard again before each, and ends the run at the first
//! step that does not end well; what follows is not sent. The server, not the model, tells the
//! owner that a proposal waits and writes the change log into the system's notes.
//!
//! An action at a part of the inventory (start, stop, restart) is such a proposal without a run of
//! the model: the owner clicks it in the browser, the server takes the line from the approved task
//! „Steuern“ of the system that carries the part, fills in the part's name from the inventory and
//! shows exactly that. The click on „Ausführen“ is the yes; every check of a yes holds, and the
//! line that reads the operation follows as the check afterwards.
//!
//! The states follow the service calls: `pending` until the owner decides or it expires,
//! `executing` once, then `completed`, `failed` or `uncertain`. Nothing is executed twice.
use crate::{
    access::{Database, Device, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    infrastructure_guides::{self as guides, Outcome, Reach},
    infrastructure_shares::{Need, Person},
    notification_delivery::{self, Notice},
    service_calls::RUN_WAITS_DAYS,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// A changing command over SSH gets ten minutes: a package update or a service restart takes
/// minutes, and work that takes longer belongs into a maintenance window, which this step does
/// not have. A call keeps the service broker's own 15 seconds.
const SECONDS: u64 = 600;
/// What of an output goes into the result and the change log, and of a changing line's also into its
/// step: half of this, in characters. A reading line's step keeps all that came.
const EXCERPT: usize = 4000;
const LOG: &str = "Änderungsprotokoll";

const fn refused(text: &'static str) -> ApiError {
    ApiError(StatusCode::FORBIDDEN, text)
}
const READ_ONLY: ApiError = refused(
    "Leitplanke Infrastruktur: Dieses System steht auf „nur lesen“. Ändern erlaubt nur der Besitzer, in der Infrastruktur-App. Nichts wurde vorgeschlagen oder ausgeführt.",
);
const STOPPED: ApiError = refused(
    "Leitplanke Infrastruktur: Der Not-Aus ist an. Solange er an ist, wird nichts Änderndes vorgeschlagen oder ausgeführt.",
);
const CROWDED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Für dieses System warten schon fünf Vorschläge auf den Besitzer. Warte auf seine Entscheidung oder nenne in replaces die offenen, die dein Plan ersetzt.",
);
const NOT_OPEN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Ersetzen kannst du nur offene Vorschläge für die Systeme dieses Plans. Lies den Stand mit lumen_infrastructure_read und „system“. Nichts wurde vorgeschlagen.",
);
/// What a replaced proposal says about its end.
pub(crate) const REPLACED: &str = "Durch einen neueren Vorschlag ersetzt.";
const DECIDED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Vorschlag ist abgelaufen, abgelehnt oder bereits entschieden.",
);
const BUSY: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Auf diesem System läuft gerade eine Änderung. Warte, bis sie beendet ist.",
);
const TWICE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "In diesem Lauf wartet für dieses System schon ein Plan. Ein Lauf hat je System einen Plan.",
);
const NO_CHANGE: ApiError = refused(
    "Leitplanke Infrastruktur: Ein Sicherungspunkt oder Rückweg gehört zu einer ändernden Zeile ohne Rolle. Nichts wurde vorgeschlagen.",
);
const SEEN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Zeile ist nicht mehr die, die du gesehen hast: Aufgabe oder Baustein wurden inzwischen geändert. Nichts wurde ausgeführt. Sieh sie dir noch einmal an.",
);
const NO_ACTION: ApiError = refused(
    "Leitplanke Infrastruktur: Für diese Aktion an dieser Art von Baustein steht keine Zeile in einer freigegebenen Aufgabe „Steuern“ des Systems, oder ihr fehlt die Zeile „Betrieb lesen“. Nichts wurde ausgeführt.",
);
const TAKEN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Auf diesem System steht schon ein Baustein mit diesem Namen im Bestand. Wähle einen anderen Namen.",
);
const SHOWN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Plan ist nicht mehr der, den du gesehen hast. Nichts wurde ausgeführt. Lade die Seite neu und sieh ihn dir noch einmal an.",
);
const UNREAD: ApiError = refused(
    "Leitplanke Infrastruktur: Ein Plan mit Zeilen, die in keiner freigegebenen Aufgabe stehen, ruht auf dem Stand des Systems, den du in diesem Gespräch gelesen hast. Lies das System zuerst mit lumen_infrastructure_run. Nichts wurde vorgeschlagen.",
);
const UNSAID: ApiError = refused(
    "Leitplanke Infrastruktur: Ein Plan mit Zeilen, die in keiner freigegebenen Aufgabe stehen, nennt risk (low, medium oder high) und rollback, den Rückweg in Worten. Nichts wurde vorgeschlagen.",
);
const UNCHECKED: ApiError = refused(
    "Leitplanke Infrastruktur: Ein Plan mit Zeilen, die in keiner freigegebenen Aufgabe stehen, endet mit mindestens einer lesenden Zeile nach der letzten ändernden: der Nachprüfung. Nichts wurde vorgeschlagen.",
);
const ORDER: ApiError = refused(
    "Leitplanke Infrastruktur: In einem Plan steht ein Sicherungspunkt (role before) als ändernde Zeile vor der ersten Änderung, der Rückweg (role back) aus ändernden Zeilen am Ende, und davor nach der letzten Änderung mindestens eine lesende Zeile: die Nachprüfung. Nichts wurde vorgeschlagen.",
);
const PLAN_ONLY: ApiError = refused(
    "Leitplanke Infrastruktur: Diese Zeile stand nur in einem Plan von Lumen, in keiner freigegebenen Aufgabe. Ohne Rückfrage geht nur eine Zeile einer freigegebenen Aufgabe. Übernimm den Plan als Aufgabe und gib sie frei.",
);
const MOVED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Aufgabe wurde seit dem Vorschlag geändert oder neu freigegeben. Nichts wurde ausgeführt.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Line {
    command: String,
    #[serde(default)]
    values: Map<String, Value>,
    /// For a line that stands in no approved task: `reads` or `changes`, and, if Lumen read a page
    /// for it, the address of that page among `sources`; without one the plan shows „ohne Quelle“.
    #[serde(default)]
    kind: Option<String>,
    #[serde(default)]
    source: Option<String>,
    /// `before` for a restore point before the change, `back` for a line of the way back, run only
    /// when a step from the change on did not end well; empty for any other line.
    #[serde(default)]
    role: String,
    /// The text a changing SSH line gets on its input, written as it goes out.
    #[serde(default)]
    input: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Propose {
    /// The system, or …
    #[serde(default)]
    system_id: Option<Uuid>,
    /// … the systems of one plan with the same lines at each, in the order they run.
    #[serde(default)]
    systems: Vec<Uuid>,
    /// One changing line, or …
    #[serde(default)]
    command: String,
    #[serde(default)]
    values: Map<String, Value>,
    /// … a plan: lines in the order they run.
    #[serde(default)]
    steps: Vec<Line>,
    /// Open proposals for these systems that this one replaces: they close with it.
    #[serde(default)]
    replaces: Vec<Uuid>,
    /// The same short key for the plans of several systems that are to run one after the other
    /// after one yes.
    #[serde(default)]
    series: String,
    reason: String,
    /// The finding of this system the proposal fixes; the app offers it right at the finding.
    #[serde(default)]
    finding: Option<Uuid>,
    /// The Wunsch the plan is for: proposed, it is prepared.
    #[serde(default)]
    wish: Option<Uuid>,
    /// The risk (`low`, `medium`, `high`) and the way back, in words for the user; both needed for
    /// a plan with a line that stands in no approved task. `sources`: pages read in this
    /// conversation that lines rest on, none needed.
    #[serde(default)]
    risk: String,
    #[serde(default)]
    rollback: String,
    #[serde(default)]
    sources: Vec<crate::infrastructure::Source>,
}

/// `POST /api/infrastructure/proposals/{id}/approve`: the plan as the owner saw it (`plan_hash`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Yes {
    plan: String,
}

/// `POST /api/infrastructure/proposals/{id}/approve-series`: every plan of the run as the owner
/// saw it, by proposal.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Yeses {
    plans: Map<String, Value>,
}

/// What the owner's yes is bound to: this system and exactly these lines, each with its kind and,
/// for a restore point or a line of the way back, that role, in this order. A plan that differs in
/// anything has another hash.
pub(crate) fn plan_hash(system: &Value, steps: &[Value]) -> String {
    lumen_outpost::plan_hash(system, steps)
}

/// A step of a proposal as the guard found it at the yes.
struct Checked {
    resolved: guides::Resolved,
    reads: bool,
    /// A line that stands in no approved task: checked again as such before it is sent.
    free: bool,
    command: String,
    values: Map<String, Value>,
    /// What the command reads on its input; empty for none.
    input: String,
    /// The check after an action: this step reads whether the part runs.
    verify: Option<Verify>,
    /// The way back of an action or a plan: sent only after a step before it did not end well.
    back: bool,
    /// A restore point made before the change („Sicherungspunkt vorher“); not the change itself.
    before: bool,
    /// The restore point this step makes at a part; kept there once the step succeeded.
    point: Option<(Uuid, String)>,
}

/// What the line „Betrieb lesen“ must show after an action: the part, the texts its task gives
/// for running, stopped and (for „Löschen“) not there, and what the action leads to.
struct Verify {
    /// `None` for a part that the action makes („Bereitstellen“).
    part: Option<Uuid>,
    running: String,
    stopped: String,
    missing: Option<String>,
    /// `running`, `stopped`, `present` (either of them: it is there and answers) or `absent`.
    expected: String,
    /// The kind and name of a part that „Bereitstellen“ makes.
    kind: String,
    name: String,
    /// The action was at the system itself: out of reach for a while, its operation is the system's.
    itself: bool,
}

/// `POST /api/infrastructure/actions`: an action at a part of the inventory, or „Bereitstellen“
/// of a new part on a system.
#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct Act {
    #[serde(default)]
    object_id: Option<Uuid>,
    action: String,
    /// „Bereitstellen“: the system, the kind and the name of the new part.
    #[serde(default)]
    system_id: Option<Uuid>,
    #[serde(default)]
    kind: String,
    #[serde(default)]
    name: String,
    /// What the owner fills in: `punkt` for a restore point, the further placeholders of the line
    /// „Bereitstellen“.
    #[serde(default)]
    values: Map<String, Value>,
    /// The name of a restore point made first, before „Auf Sicherungspunkt zurücksetzen“ and
    /// „Löschen“; empty for none.
    #[serde(default)]
    before: String,
    /// The line and the content the owner saw. Without them the answer only shows what would
    /// run; with them the request is the yes for exactly that.
    #[serde(default)]
    line: String,
    #[serde(default)]
    hash: String,
}

/// One part of a choice of several, as the owner saw its action.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Picked {
    /// A part, or an entered system itself (a device that restarts itself).
    #[serde(default)]
    object_id: Option<Uuid>,
    #[serde(default)]
    system_id: Option<Uuid>,
    line: String,
    hash: String,
}

/// `POST /api/infrastructure/actions/series`: one action at several parts, one after the other.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Several {
    action: String,
    parts: Vec<Picked>,
}

fn operation_word(operation: &str) -> &'static str {
    match operation {
        "running" => "läuft",
        "stopped" => "gestoppt",
        "present" => "vorhanden",
        "absent" => "nicht mehr vorhanden",
        _ => "unbekannt",
    }
}

/// How the check after an action ended: the operation read is the one the action leads to, or not.
fn verified(read: &str, expected: &str) -> (&'static str, String) {
    let met = match expected {
        "present" => matches!(read, "running" | "stopped"),
        _ => read == expected,
    };
    if met {
        (
            "completed",
            format!("Nachprüfung bestanden: {}", operation_word(read)),
        )
    } else {
        (
            "failed",
            format!(
                "Nachprüfung nicht bestanden: Der Betrieb ist „{}“, erwartet war „{}“.",
                operation_word(read),
                operation_word(expected)
            ),
        )
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Stop {
    stopped: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Level {
    level: String,
}

fn key(id: &Value) -> String {
    format!(
        "infrastructure-proposal:{}",
        id.as_str().unwrap_or_default()
    )
}

/// A proposal that is no longer open needs the owner no more: its notice is settled.
async fn settle(tx: &mut RequestTransaction, ids: &[Value]) -> Result<(), ApiError> {
    for id in ids {
        sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1 AND NOT resolved")
            .bind(key(id))
            .execute(tx.connection())
            .await?;
        crate::infrastructure_shares::mirror(tx, &key(id)).await?;
    }
    Ok(())
}

/// Close open proposals of the caller with the reason given: all of them (`all`) or those past
/// their time; `system` narrows it to one system.
async fn close(
    tx: &mut RequestTransaction,
    all: bool,
    system: Option<Uuid>,
    reason: &'static str,
) -> Result<(), ApiError> {
    let closed: Vec<SqlJson<Value>> = sqlx::query_scalar("UPDATE infrastructure_proposals p SET state='expired',detail=$1 WHERE p.user_id=lumen_uid() AND p.state='pending' AND ($2::uuid IS NULL OR p.system_id=$2) AND ($3 OR p.expires<=clock_timestamp()) RETURNING to_jsonb(p.id)")
        .bind(reason)
        .bind(system)
        .bind(all)
        .fetch_all(tx.connection())
        .await?;
    let ids: Vec<Value> = closed.into_iter().map(|row| row.0).collect();
    settle(tx, &ids).await
}

/// An execution that never reported back: id, state, detail, the steps under a Dauerfreigabe, system and task.
type Unsettled = (Uuid, String, String, Option<SqlJson<Value>>, Uuid, String);

/// What time did on its own: an open proposal past its time has expired, and an execution that
/// did not report back within twelve minutes (two more than a command may take; the API was
/// restarted) is of unknown outcome, one of a plan that only reads failed. Called before proposals are shown or decided.
pub(crate) async fn expire(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    close(tx, false, None, "Nicht rechtzeitig entschieden.").await?;
    let unsettled: Vec<Unsettled> = sqlx::query_as("UPDATE infrastructure_proposals SET state=CASE WHEN steps @> '[{\"kind\":\"changes\"}]' THEN 'uncertain' ELSE 'failed' END,finished=now(),detail=CASE WHEN steps @> '[{\"kind\":\"changes\"}]' THEN $1 ELSE $2 END WHERE user_id=lumen_uid() AND state='executing' AND started<now()-interval '12 minutes' RETURNING id,state,detail,CASE WHEN standing_id IS NOT NULL THEN steps END,system_id,guide")
        .bind("Die Ausführung hat sich nicht zurückgemeldet. Ob der Befehl lief, ist unklar: Prüfe das System.")
        .bind("Die Ausführung hat sich nicht zurückgemeldet. Der Plan sollte nur lesen. Lass Lumen noch einmal nachsehen.")
        .fetch_all(tx.connection())
        .await?;
    // A run under a Dauerfreigabe that never reported back lets it rest, as one that did not end well.
    for (id, state, mut detail, steps, system, guide) in unsettled {
        if let Some(SqlJson(steps)) = steps {
            crate::infrastructure_standing::at_account(&mut detail, &steps);
            sqlx::query("UPDATE infrastructure_proposals SET detail=left($2,500) WHERE id=$1")
                .bind(id)
                .bind(&detail)
                .execute(tx.connection())
                .await?;
        }
        crate::infrastructure_standing::ended(tx, id, &state, &detail).await?;
        let entry = format!(
            "\n### {} UTC · {}\n\n- Ausgang: {}. {detail}\n",
            log_time(tx).await?,
            if guide.is_empty() {
                "Plan von Lumen"
            } else {
                &guide
            },
            if state == "failed" {
                "fehlgeschlagen"
            } else {
                "unklar"
            },
        );
        enter_log(tx, system, &entry, None).await?;
    }
    // A plan of a run that never got its turn (the API was restarted) was not sent.
    sqlx::query("UPDATE infrastructure_proposals SET state='expired',finished=now(),detail='Nicht ausgeführt: Der Lauf wurde unterbrochen, bevor dieser Plan an der Reihe war.' WHERE user_id=lumen_uid() AND state='executing' AND started IS NULL AND decided<now()-interval '4 hours'")
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The emergency stop of the caller's account.
pub(crate) async fn stopped(tx: &mut RequestTransaction) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT coalesce((SELECT stopped FROM infrastructure_settings WHERE user_id=lumen_uid()),false)")
        .fetch_one(tx.connection())
        .await?)
}

pub(crate) const NO_PROPOSAL: ApiError =
    ApiError(StatusCode::NOT_FOUND, "Vorschlag nicht gefunden.");

/// The proposals of the caller, newest first: every open one and what became of the latest others, of all systems or
/// of `system`; with `one` that proposal alone, however old. Of the newest only `latest` are
/// listed beside the open ones; without it every one. The line and the reason are shown as the data they are.
/// Of each output the start (`more`: there is more of it); with `one` all that is kept. Reads only: a proposal past its time counts as expired here even before
/// `expire` wrote it down.
pub(crate) async fn list(
    tx: &mut RequestTransaction,
    system: Option<Uuid>,
    one: Option<Uuid>,
    latest: Option<i64>,
) -> Result<Vec<Value>, ApiError> {
    let rows = listed(tx, system, one, latest).await?;
    // The hash of what the page shows: the owner's yes names it.
    Ok(rows
        .into_iter()
        .map(|mut row| {
            let steps = row["steps"].as_array().cloned().unwrap_or_default();
            row["plan"] = json!(plan_hash(&row["system_id"], &steps));
            row
        })
        .collect())
}

async fn listed(
    tx: &mut RequestTransaction,
    system: Option<Uuid>,
    one: Option<Uuid>,
    latest: Option<i64>,
) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'system_id',system_id,'guide',guide,'command',command,'values',values,'line',line,'steps',(SELECT coalesce(jsonb_agg(jsonb_build_object('kind',s.step->'kind','command',s.step->'command','hash',s.step->'hash','line',s.step->'line','input',s.step->'input','guide',s.step->'guide','state',s.step->'state','detail',s.step->'detail','output',left(s.step->>'output',CASE WHEN $2::uuid IS NULL THEN 600 ELSE 12288 END),'more',$2::uuid IS NULL AND length(s.step->>'output')>600,'truncated',s.step->'truncated','role',CASE WHEN s.step->'back'='true' THEN 'back' ELSE s.step->>'role' END,'free',coalesce(s.step->'free','false'::jsonb),'source',s.step->'source') ORDER BY s.position),'[]'::jsonb) FROM jsonb_array_elements(steps) WITH ORDINALITY AS s(step,position)),'reason',reason,'risk',risk,'rollback',rollback,'sources',sources,'action',action,'object_id',object_id,'part',CASE WHEN action<>'' THEN coalesce((SELECT string_agg(DISTINCT v->'values'->>'name',', ' ORDER BY v->'values'->>'name') FROM jsonb_array_elements(steps) v WHERE v->>'kind'='changes'),(SELECT name FROM infrastructure_systems WHERE id=system_id)) END,'series',series,'finding_id',finding_id,'unasked',unasked,'allowance_id',allowance_id,'standing_id',standing_id,'queued',state='executing' AND started IS NULL,'state',CASE WHEN state='pending' AND expires<=clock_timestamp() THEN 'expired' ELSE state END,'detail',detail,'decided_name',decided_name,'decided',decided,'finished',finished,'result',result,'created',created,'expires',expires) FROM infrastructure_proposals WHERE user_id=lumen_uid() AND CASE WHEN $2::uuid IS NOT NULL THEN id=$2 ELSE ($1::uuid IS NULL OR system_id=$1) AND (state='pending' AND expires>clock_timestamp() OR id IN (SELECT id FROM infrastructure_proposals WHERE user_id=lumen_uid() AND ($1::uuid IS NULL OR system_id=$1) ORDER BY created DESC,id LIMIT $3)) END ORDER BY created DESC,id")
        .bind(system)
        .bind(one)
        .bind(latest)
        .fetch_all(tx.connection())
        .await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

/// What never runs without the owner's yes: „Löschen“, „Bereitstellen“ and „Auf Sicherungspunkt
/// zurücksetzen“, whether clicked as an action or proposed as a line its task marks so.
const ASKED: [&str; 3] = ["delete", "create", "revert"];
const NEVER: ApiError = refused(
    "Leitplanke Infrastruktur: Diesen Schritt führt Lumen nie ohne Rückfrage aus. Ohne Rückfrage geht nur eine einzelne ändernde Zeile mit Nachprüfung danach; Löschen, Bereitstellen, Zurücksetzen und Serien gehen nie ohne Rückfrage.",
);
const NOT_PASSED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Ohne Rückfrage erlauben kannst du nur einen Schritt, der mit deiner Erlaubnis gelaufen ist und dessen Nachprüfung bestanden ist.",
);
const NO_ALLOWANCE: ApiError = ApiError(StatusCode::NOT_FOUND, "Erlaubnis nicht gefunden.");

/// The actions the approved tasks of the system mark this command with, with `changed` also those changed since
/// their approval: several may have the same line.
fn marks<'a>(notes: &'a [Value], command: &str, changed: bool) -> Vec<&'a str> {
    notes
        .iter()
        .filter(|note| note["state"] == "approved" || changed && note["state"] == "changed")
        .flat_map(|note| note["commands"].as_array().into_iter().flatten())
        .filter(|line| line["command"] == command)
        .filter_map(|line| line["action"].as_str())
        .collect()
}

/// Whether one of these tasks marks the command as one that never runs without a yes. A task changed or renamed
/// since its approval still says so. On the way `back`, returning to the restore point is what the line is there for.
pub(crate) fn asks(notes: &[Value], command: &str, back: bool) -> bool {
    marks(notes, command, true)
        .iter()
        .any(|mark| ASKED.contains(mark) && !(back && *mark == "revert"))
}

/// The one step of a proposal that may run without asking, by its position: its only changing
/// line, followed by at least one reading line, the check afterwards. A restore point is a change
/// like any other. Only where the person picks the line from a plan that ran with a yes
/// (`points_before`) may that plan have made restore points before it; what is allowed is still
/// that one line. `None` for an action or a line that always asks, for a series and for anything else.
pub(crate) fn unasked_step(
    action: &str,
    series: &str,
    steps: &[Value],
    notes: &[Value],
    points_before: bool,
) -> Option<usize> {
    if ASKED.contains(&action) || !series.is_empty() {
        return None;
    }
    // A plan with a line that stands in no approved task always waits for the yes.
    if steps.iter().any(|step| step["free"] == true) {
        return None;
    }
    let mut changes = Vec::new();
    for (index, step) in steps.iter().enumerate() {
        if step["kind"] != "changes" {
            continue;
        }
        let command = step["command"].as_str()?;
        if asks(notes, command, false) || step["back"] == true {
            return None;
        }
        changes.push((index, marks(notes, command, false).contains(&"snapshot")));
    }
    let change = match changes[..] {
        [(index, _)] => index,
        _ if points_before => {
            let mut others = changes.iter().filter(|(_, point)| !point);
            match (others.next(), others.next()) {
                (Some(&(index, _)), None)
                    if changes
                        .iter()
                        .all(|&(other, point)| !point || other < index) =>
                {
                    index
                }
                _ => return None,
            }
        }
        _ => return None,
    };
    steps[change + 1..]
        .iter()
        .any(|step| step["kind"] == "reads")
        .then_some(change)
}

/// The step of this proposal (as the page lists it) the person may allow to run without asking,
/// by its position: it ran with a yes and ended well, its check afterwards included.
pub(crate) fn allowable(row: &Value, notes: &[Value]) -> Option<usize> {
    if row["state"] != "completed" || row["unasked"] == true {
        return None;
    }
    unasked_step(
        row["action"].as_str().unwrap_or_default(),
        row["series"].as_str().unwrap_or_default(),
        row["steps"].as_array()?,
        notes,
        true,
    )
}

/// The allowance a new proposal runs under without asking, if every point holds: its one change is
/// exactly an allowed line of this system (the same approved content, the same line), it names an
/// open finding „Hinweis“ or „Wichtig“ of this system (or of the part the allowance names), the
/// system stands on „mit Erlaubnis ändern“ and is not locked, the emergency stop is off, the allowance does
/// not rest after a run that did not end well, it last ran an hour ago or longer, and no change runs
/// on the system. Otherwise the proposal waits for the yes as any other. In which run it was proposed plays no part.
async fn allowance(
    tx: &mut RequestTransaction,
    system: Uuid,
    finding: Option<Uuid>,
    series: &str,
    steps: &[Value],
) -> Result<Option<Uuid>, ApiError> {
    let Some(finding) = finding else {
        return Ok(None);
    };
    let notes = guides::notes(tx, Some(system)).await?;
    let Some(index) = unasked_step("", series, steps, &notes, false) else {
        return Ok(None);
    };
    let found: Option<(Uuid, Uuid, String)> = sqlx::query_as(concat!(
        "SELECT a.id,a.note_id,a.hash FROM infrastructure_allowances a JOIN infrastructure_systems s ON s.id=a.system_id WHERE a.user_id=lumen_uid() AND a.system_id=$1 AND a.line=$2",
        " AND s.level='confirm' AND NOT s.locked AND NOT coalesce((SELECT stopped FROM infrastructure_settings WHERE user_id=lumen_uid()),false)",
        " AND EXISTS(SELECT 1 FROM infrastructure_findings f WHERE f.id=$3 AND f.user_id=lumen_uid() AND f.system_id=a.system_id AND f.kind='finding' AND f.severity IN ('notice','important') AND (a.object_id IS NULL OR f.object_id IS NULL OR f.object_id=a.object_id) AND f.created>=",
        crate::infrastructure::baseline!(),
        ")",
        " AND coalesce((SELECT p.state NOT IN ('failed','uncertain') FROM infrastructure_proposals p WHERE p.allowance_id=a.id AND p.created>a.granted ORDER BY p.created DESC LIMIT 1),true)",
        " AND NOT EXISTS(SELECT 1 FROM infrastructure_proposals p WHERE p.allowance_id=a.id AND p.created>clock_timestamp()-interval '1 hour')",
        " AND NOT EXISTS(SELECT 1 FROM infrastructure_proposals p WHERE p.system_id=a.system_id AND p.state='executing')",
        " FOR UPDATE OF a"
    ))
    .bind(system)
    .bind(steps[index]["line"].as_str().unwrap_or_default())
    .bind(finding)
    .fetch_optional(tx.connection())
    .await?;
    // The task the line was allowed from, not the first of several that have it.
    Ok(found
        .filter(|(_, note, hash)| unchanged(&notes, *note, hash))
        .map(|(id, _, _)| id))
}

/// The task a kept step was read from.
fn task_of(step: &Value) -> Option<Uuid> {
    step["note_id"].as_str().and_then(|id| id.parse().ok())
}

/// Whether this task is still approved with exactly this content.
fn unchanged(notes: &[Value], note: Uuid, hash: &str) -> bool {
    notes
        .iter()
        .any(|row| row["id"] == json!(note) && row["state"] == "approved" && row["hash"] == hash)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Allow {
    proposal_id: Uuid,
    /// The line and the content of its task, as the person saw them.
    line: String,
    hash: String,
}

/// `POST /api/infrastructure/allowances`: the person allows one step that ran with a yes and
/// passed its check to run without asking from now on, on this system, exactly as it ran. The line
/// must still be the one its approved task gives.
pub async fn allow(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, uri, body): (_, _, Allow) = input(&db, request).await?;
    let (mut tx, person) = begin(&db, &headers, &Method::POST, &uri, Need::Manage).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p) FROM infrastructure_proposals p WHERE id=$1 AND user_id=lumen_uid() AND state='completed' AND NOT unasked AND decided_by IS NOT NULL")
        .bind(body.proposal_id)
        .fetch_optional(tx.connection())
        .await?;
    let SqlJson(row) = row.ok_or(NOT_PASSED)?;
    let system: Uuid = row["system_id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    let notes = guides::notes(&mut tx, Some(system)).await?;
    let steps = row["steps"].as_array().ok_or_else(invalid)?;
    if steps.iter().any(|step| step["free"] == true) {
        return Err(PLAN_ONLY);
    }
    let index = unasked_step(
        row["action"].as_str().unwrap_or_default(),
        row["series"].as_str().unwrap_or_default(),
        steps,
        &notes,
        true,
    )
    .ok_or(NEVER)?;
    let step = &steps[index];
    if step["line"] != body.line.as_str() || step["hash"] != body.hash.as_str() {
        return Err(SEEN);
    }
    let (command, values) = step["command"]
        .as_str()
        .zip(step["values"].as_object())
        .ok_or_else(invalid)?;
    let now = guides::resolve(&mut tx, system, command, values, false, task_of(step)).await?;
    if json!(now.note) != step["note_id"] || now.hash != body.hash || now.line != body.line {
        return Err(MOVED);
    }
    let name = tx.session.name.clone();
    let id: Uuid = sqlx::query_scalar("INSERT INTO infrastructure_allowances(id,user_id,system_id,object_id,proposal_id,note_id,hash,guide,line,granted_name,granted_by) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8,left($9,200),$10) ON CONFLICT(user_id,system_id,line) DO UPDATE SET object_id=excluded.object_id,proposal_id=excluded.proposal_id,note_id=excluded.note_id,hash=excluded.hash,guide=excluded.guide,granted=now(),granted_name=excluded.granted_name,granted_by=excluded.granted_by RETURNING id")
        .bind(Uuid::new_v4())
        .bind(system)
        .bind(row["object_id"].as_str().and_then(|id| id.parse::<Uuid>().ok()))
        .bind(body.proposal_id)
        .bind(now.note)
        .bind(&now.hash)
        .bind(&now.guide)
        .bind(&now.line)
        .bind(&name)
        .bind(person.id)
        .fetch_one(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"id":id})))
}

/// `POST /api/infrastructure/allowances/{id}/renew`: the person allows a resting allowance again,
/// after a run that did not end well. Only while its task still has the content it was allowed for.
pub async fn renew(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, person) = begin(&db, &headers, &Method::POST, &uri, Need::Manage).await?;
    let held: Option<(Uuid, Uuid, String)> = sqlx::query_as("SELECT system_id,note_id,hash FROM infrastructure_allowances WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let (system, note, hash) = held.ok_or(NO_ALLOWANCE)?;
    let notes = guides::notes(&mut tx, Some(system)).await?;
    if !unchanged(&notes, note, &hash) {
        return Err(MOVED);
    }
    let name = tx.session.name.clone();
    sqlx::query(
        "UPDATE infrastructure_allowances SET granted=now(),granted_name=left($2,200),granted_by=$3 WHERE id=$1",
    )
    .bind(id)
    .bind(&name)
    .bind(person.id)
    .execute(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"id":id})))
}

/// `DELETE /api/infrastructure/allowances/{id}`: the person takes an allowance back, at once.
pub async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, _) = begin(&db, &headers, &Method::DELETE, &uri, Need::Manage).await?;
    let removed =
        sqlx::query("DELETE FROM infrastructure_allowances WHERE id=$1 AND user_id=lumen_uid()")
            .bind(id)
            .execute(tx.connection())
            .await?
            .rows_affected();
    if removed != 1 {
        return Err(NO_ALLOWANCE);
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

/// The proposal turn can contain several plans for different systems. Keep its session
/// even if a quick decision has already settled a plan before the model finishes the turn.
pub(crate) async fn proposed(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_proposals WHERE task_id=$1 AND task_generation=$2)")
        .bind(task).bind(generation).fetch_one(tx.connection()).await?)
}

/// On recovery, carry all outcomes of the interrupted turn along with any still-open plan.
pub(crate) async fn adopt(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
) -> Result<bool, ApiError> {
    Ok(sqlx::query("UPDATE infrastructure_proposals SET task_generation=$2 WHERE task_id=$1 AND task_generation IN (SELECT task_generation FROM infrastructure_proposals WHERE task_id=$1 AND task_generation IS NOT NULL AND state IN ('pending','executing'))")
        .bind(task).bind(generation).execute(tx.connection()).await?.rows_affected() > 0)
}

/// The clock's part: proposals taken without asking are checked again like at a yes, here in the
/// API, and sent over the same way. One that the guard refuses now has not run and ends; its
/// allowance rests. One whose system is busy waits for the next tick.
pub(crate) async fn unasked(db: &Database) -> Result<(), ApiError> {
    for (id, user) in db.infrastructure_unasked().await? {
        let mut tx = match db.mcp_actor(user).await {
            Ok(tx) => tx,
            Err(crate::access::Error::Login) => continue,
            Err(error) => return Err(error.into()),
        };
        let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p) FROM infrastructure_proposals p WHERE id=$1 AND unasked AND state='executing' AND started IS NULL FOR UPDATE SKIP LOCKED")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
        let Some(SqlJson(row)) = row else {
            continue;
        };
        let system: Uuid = row["system_id"]
            .as_str()
            .and_then(|id| id.parse().ok())
            .ok_or_else(invalid)?;
        let busy: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_proposals WHERE system_id=$1 AND state='executing' AND started IS NOT NULL)")
            .bind(system)
            .fetch_one(tx.connection())
            .await?;
        if busy {
            continue;
        }
        // Under a Dauerfreigabe: one system at a time, and only while it holds.
        let standing = row["standing_id"]
            .as_str()
            .and_then(|id| id.parse::<Uuid>().ok());
        if let Some(standing) = standing {
            let other: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_proposals WHERE standing_id=$1 AND state='executing' AND started IS NOT NULL AND id<>$2)")
                .bind(standing)
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
            if other {
                continue;
            }
            if let Some(reason) =
                crate::infrastructure_standing::held(&mut tx, standing, id).await?
            {
                sqlx::query("UPDATE infrastructure_proposals SET state='expired',finished=now(),detail=$2 WHERE id=$1")
                    .bind(id)
                    .bind(reason)
                    .execute(tx.connection())
                    .await?;
                tx.commit().await?;
                continue;
            }
        }
        // The allowance must still hold now: taken back or resting in the meantime, nothing is
        // sent. Held for this transaction, so that taking it back waits until the step is taken.
        let held: Option<bool> = if standing.is_some() {
            Some(true)
        } else {
            sqlx::query_scalar("SELECT coalesce((SELECT p.state NOT IN ('failed','uncertain') FROM infrastructure_proposals p WHERE p.allowance_id=a.id AND p.created>a.granted AND p.id<>$2 ORDER BY p.created DESC LIMIT 1),true) FROM infrastructure_allowances a WHERE a.id=$1 FOR SHARE")
            .bind(row["allowance_id"].as_str().and_then(|id| id.parse::<Uuid>().ok()))
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
        };
        if held != Some(true) {
            sqlx::query("UPDATE infrastructure_proposals SET state='expired',finished=now(),detail=$2 WHERE id=$1")
                .bind(id)
                .bind(if held.is_none() {
                    "Nicht ausgeführt: Die Erlaubnis wurde zurückgenommen."
                } else {
                    "Nicht ausgeführt: Die Erlaubnis ruht."
                })
                .execute(tx.connection())
                .await?;
            tx.commit().await?;
            continue;
        }
        match recheck(&mut tx, &row, true).await {
            Ok((steps, reach)) => {
                sqlx::query("UPDATE infrastructure_proposals SET started=now() WHERE id=$1")
                    .bind(id)
                    .execute(tx.connection())
                    .await?;
                tx.commit().await?;
                let db = db.clone();
                // Under a Dauerfreigabe the first step asks the guard again too.
                let later = standing.is_some();
                tokio::spawn(async move {
                    if let Err(error) =
                        execute(&db, user, system, id, "", steps, reach, later).await
                    {
                        eprintln!(
                            "{}",
                            json!({"event":"infrastructure.change.unsettled","proposal":id,"status":error.0.as_u16()})
                        );
                    }
                });
            }
            Err(error) if error.0.is_client_error() => {
                sqlx::query("UPDATE infrastructure_proposals SET state='failed',finished=now(),detail=left($2,500) WHERE id=$1")
                    .bind(id)
                    .bind(format!("Nicht ausgeführt: {}", error.1))
                    .execute(tx.connection())
                    .await?;
                if standing.is_some() {
                    crate::infrastructure_standing::ended(
                        &mut tx,
                        id,
                        "failed",
                        &format!("Nicht ausgeführt: {}", error.1),
                    )
                    .await?;
                } else {
                    announce(&mut tx, id, "refused", error.1).await?;
                }
                tx.commit().await?;
            }
            Err(error) => return Err(error),
        }
    }
    Ok(())
}

/// What became of a run without asking, said to the owner every time in the server's fixed words:
/// the result when it ended well, the problem otherwise. The app shows the lines.
async fn announce(
    tx: &mut RequestTransaction,
    id: Uuid,
    state: &str,
    detail: &str,
) -> Result<(), ApiError> {
    let names: Option<(String, String)> = sqlx::query_as("SELECT s.name,p.guide FROM infrastructure_proposals p JOIN infrastructure_systems s ON s.id=p.system_id WHERE p.id=$1")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let (system, guide) = names.ok_or_else(invalid)?;
    let detail = detail.trim().trim_end_matches('.');
    let (title, body, kind) = match state {
        "completed" => (
            "Infrastruktur: Ohne Rückfrage ausgeführt",
            format!(
                "Lumen hat an „{system}“ einen Schritt der Aufgabe „{guide}“ ohne Rückfrage ausgeführt. Ergebnis: {detail}."
            ),
            "result",
        ),
        "refused" => (
            "Infrastruktur: Ohne Rückfrage nicht ausgeführt",
            format!(
                "Lumen wollte an „{system}“ einen Schritt der Aufgabe „{guide}“ ohne Rückfrage ausführen. Problem: {detail}. Nichts wurde ausgeführt. Die Erlaubnis ruht, bis du sie wieder erlaubst."
            ),
            "problem",
        ),
        _ => (
            "Infrastruktur: Ohne Rückfrage fehlgeschlagen",
            format!(
                "Lumen hat an „{system}“ einen Schritt der Aufgabe „{guide}“ ohne Rückfrage ausgeführt. Problem: {detail}. Die Erlaubnis ruht, bis du sie wieder erlaubst."
            ),
            "problem",
        ),
    };
    let prefs = notification_delivery::settings(tx).await?;
    crate::infrastructure_shares::publish(
        tx,
        Notice {
            task_id: None,
            title,
            body: &body,
            kind,
            key: &format!("infrastructure-unasked:{id}"),
            origin: json!({"kind":"infrastructure","id":id}),
            attention: state != "completed",
            proactive: false,
            visible: jiff::Timestamp::now(),
        },
        &prefs,
        None,
        None,
    )
    .await?;
    Ok(())
}

/// `lumen_infrastructure_propose`: Lumen proposes a plan, or one changing line of an approved
/// guide, for one system, or one plan with the same lines for several systems. The same checks as
/// for reading for every line at every system, a line of the plan's own in the form of a line of a
/// guide; each system must stand on "mit Erlaubnis ändern" and the emergency stop must be off. A plan with
/// lines of its own rests on what this conversation read, at each of its systems. Nothing is
/// executed. The owner is told by a notice of the server.
pub(crate) async fn propose(
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    let (task, generation) = call.run().ok_or(crate::access::Error::Scope)?;
    let id = operation.ok_or_else(invalid)?;
    let body: Propose = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let reason = body.reason.trim();
    if !(1..=1000).contains(&reason.chars().count())
        || reason.chars().any(|c| c.is_control() && c != '\n')
    {
        return Err(invalid());
    }
    let tx = &mut call.request;
    expire(tx).await?;
    // One system, or one plan over several: the same lines at each, one after the other.
    let systems = match (body.system_id, body.systems.len()) {
        (Some(system), 0) => vec![system],
        (None, 2..=50) => {
            let mut seen = body.systems.clone();
            seen.sort();
            seen.dedup();
            if seen.len() != body.systems.len() {
                return Err(invalid());
            }
            body.systems.clone()
        }
        _ => return Err(invalid()),
    };
    let several = systems.len() > 1;
    // One line as before, or a plan; never both, and a plan has at most twelve steps.
    let single = !body.command.is_empty();
    if single != body.steps.is_empty()
        || single && several
        || several && body.finding.is_some()
        || body.steps.len() > 12
        || body.replaces.len() > 50
        || !single && !body.values.is_empty()
        || body.series.len() > 40
        || !body
            .series
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
    {
        return Err(invalid());
    }
    // A series belongs to the task that proposes it; a plan over several systems is one.
    let series = match (body.series.as_str(), several) {
        ("", false) => String::new(),
        ("", true) => format!("{task}:plan-{}", &id.simple().to_string()[..8]),
        (given, _) => format!("{task}:{given}"),
    };
    let asked = if single {
        vec![Line {
            command: body.command.clone(),
            values: body.values.clone(),
            kind: Some("changes".into()),
            source: None,
            role: String::new(),
            input: String::new(),
        }]
    } else {
        body.steps
    };
    if !matches!(body.risk.as_str(), "" | "low" | "medium" | "high")
        || !crate::infrastructure::plain(&body.rollback, 2000, false)
        || asked
            .iter()
            .any(|line| !matches!(line.role.as_str(), "" | "before" | "back"))
    {
        return Err(invalid());
    }
    if stopped(tx).await? {
        return Err(STOPPED);
    }
    let sources = crate::infrastructure::sources(tx, task, body.sources).await?;
    let urls: Vec<String> = sources
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|source| source["url"].as_str().map(str::to_owned))
        .collect();
    // Every system is checked before anything is kept: a plan over several systems is proposed
    // whole or not at all.
    let mut planned = Vec::new();
    for (index, system) in systems.iter().enumerate() {
        let (resolved, steps) = steps_at(
            tx,
            task,
            *system,
            &asked,
            single,
            &body.risk,
            &body.rollback,
            &urls,
        )
        .await
        .map_err(|error| {
            if several {
                at_system(error, index)
            } else {
                error
            }
        })?;
        // The target is asked now and again at the yes: a proposal for an unreachable system is none.
        guides::reach(tx, &resolved, false).await.map_err(|error| {
            if several {
                at_system(error, index)
            } else {
                error
            }
        })?;
        planned.push((*system, resolved, steps));
    }
    // Before the open ones are counted; a refusal below keeps them (one transaction).
    replace(tx, &systems, &body.replaces).await?;
    if let Some(wish) = body.wish {
        crate::infrastructure_wishes::planned(tx, wish, task).await?;
    }
    let mut made = Vec::new();
    for (index, (system, resolved, steps)) in planned.iter().enumerate() {
        // The first plan has the operation's id; the others ids drawn from it, the same on a retry.
        let proposal = if index == 0 {
            id
        } else {
            Uuid::new_v5(&id, system.as_bytes())
        };
        let open: i64 = sqlx::query_scalar("SELECT count(*) FROM infrastructure_proposals WHERE system_id=$1 AND user_id=lumen_uid() AND state='pending' AND id<>$2")
            .bind(system)
            .bind(proposal)
            .fetch_one(tx.connection())
            .await?;
        if open >= 5 {
            return Err(if several {
                at_system(CROWDED, index)
            } else {
                CROWDED
            });
        }
        if !series.is_empty() {
            let twice: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_proposals WHERE user_id=lumen_uid() AND series=$1 AND system_id=$2 AND state='pending' AND id<>$3)")
                .bind(&series)
                .bind(system)
                .bind(proposal)
                .fetch_one(tx.connection())
                .await?;
            if twice {
                return Err(if several {
                    at_system(TWICE, index)
                } else {
                    TWICE
                });
            }
        }
        // A finding is named only if it is one of this system's.
        if let Some(finding) = body.finding {
            let known: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_findings WHERE id=$1 AND system_id=$2 AND user_id=lumen_uid() AND kind='finding')")
                .bind(finding)
                .bind(system)
                .fetch_one(tx.connection())
                .await?;
            if !known {
                return Err(invalid());
            }
        }
        let first = headline(steps).ok_or(NO_CHANGE)?;
        // The order of a plan over several systems is the order they were made in: the clock, not the
        // transaction's one moment.
        let created = sqlx::query("INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,values,line,reason,steps,series,finding_id,risk,rollback,sources,created,task_generation) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,clock_timestamp(),$17) ON CONFLICT(id) DO NOTHING")
            .bind(proposal)
            .bind(system)
            .bind(task)
            .bind(resolved.note)
            .bind(&resolved.hash)
            .bind(&resolved.guide)
            .bind(first["command"].as_str().unwrap_or_default())
            .bind(SqlJson(&first["values"]))
            .bind(&resolved.line)
            .bind(reason)
            .bind(SqlJson(steps))
            .bind(&series)
            .bind(body.finding)
            .bind(&body.risk)
            .bind(body.rollback.trim())
            .bind(SqlJson(&sources))
            .bind(generation)
            .execute(tx.connection())
            .await?
            .rows_affected();
        made.push((proposal, created == 1));
    }
    let (_, resolved, steps) = &planned[0];
    let reading = only_reads(steps);
    let lines: Vec<Value> = steps.iter().map(|step| step["line"].clone()).collect();
    // A line the owner allowed to run without asking, for an open finding: taken at once, the
    // API sends it on its next tick over the same way as after a yes. Never for several systems.
    let unasked = if made[0].1 && !several {
        allowance(tx, systems[0], body.finding, &series, steps).await?
    } else {
        None
    };
    // A plan of a run the person gave a Dauerfreigabe for, within all its limits: taken at once like
    // a line without asking. Where a limit stops it, the plan says which, and a Störfall's Zeitleiste too.
    let standing = if unasked.is_none() && made[0].1 && !several {
        crate::infrastructure_standing::verdict(tx, task, systems[0], &series, steps).await?
    } else {
        crate::infrastructure_standing::Verdict::Nothing
    };
    let incident = crate::infrastructure_incidents::of_task(tx, task).await?;
    let (said, waits) = match &standing {
        crate::infrastructure_standing::Verdict::Take(_, said) => (said.clone(), String::new()),
        crate::infrastructure_standing::Verdict::Wait(why) => (
            format!("{why} Der Plan wartet auf deine Erlaubnis."),
            why.clone(),
        ),
        crate::infrastructure_standing::Verdict::Nothing => Default::default(),
    };
    if !waits.is_empty() {
        sqlx::query("UPDATE infrastructure_proposals SET detail=left($2,500) WHERE id=$1")
            .bind(id)
            .bind(&waits)
            .execute(tx.connection())
            .await?;
    }
    if !said.is_empty()
        && let Some(incident) = incident
    {
        crate::infrastructure_incidents::entry(tx, incident, "limits", &said, None, None).await?;
    }
    if let crate::infrastructure_standing::Verdict::Take(standing, _) = standing {
        // The plan and its steps belong to the granted task, also where another one has the same lines: a change
        // there stops it, and the card names it.
        let guide: String = sqlx::query_scalar("UPDATE infrastructure_proposals p SET standing_id=s.id,task_generation=NULL,unasked=true,state='executing',decided=now(),decided_name='',guide=s.guide,note_id=s.note_id,hash=s.content->>p.system_id::text,steps=(SELECT jsonb_agg(e||jsonb_build_object('guide',s.guide,'note_id',s.note_id,'hash',s.content->>p.system_id::text) ORDER BY n) FROM jsonb_array_elements(p.steps) WITH ORDINALITY x(e,n)) FROM infrastructure_standing s WHERE p.id=$1 AND s.id=$2 RETURNING p.guide")
            .bind(id)
            .bind(standing)
            .fetch_one(tx.connection())
            .await?;
        return Ok(
            json!({"id":id,"status":"running_under_standing","executed":false,"system":resolved.name,"guide":guide,"command":resolved.line,"steps":lines,
                "note":"The user gave a Dauerfreigabe for this task, and the plan lies within all its limits. The server runs it now, step by step with its checks, and tells the user; a step that does not end well takes the way back and stops it. lumen_infrastructure_read with this id as proposal shows what became of it; never say the change was made unless its state there is completed."}),
        );
    }
    if let Some(allowance) = unasked {
        sqlx::query("UPDATE infrastructure_proposals SET allowance_id=$2,task_generation=NULL,unasked=true,state='executing',decided=now(),decided_name='' WHERE id=$1")
            .bind(id)
            .bind(allowance)
            .execute(tx.connection())
            .await?;
        return Ok(
            json!({"id":id,"status":"running_without_asking","executed":false,"system":resolved.name,"guide":resolved.guide,"command":resolved.line,"steps":lines,
                "note":"The user allowed exactly this line to run without asking. The server runs the plan now, with its checks, and tells the user. lumen_infrastructure_read with this id as proposal shows what became of it; never say the change was made unless its state there is completed."}),
        );
    }
    // A plan of a run for a Störfall or a Messwert beyond its Schwelle is said in that notice
    // instead.
    let plan_name = if resolved.guide.is_empty() {
        "Plan von Lumen"
    } else {
        &resolved.guide
    };
    let created = made.iter().any(|(_, created)| *created);
    let names = planned
        .iter()
        .map(|(_, resolved, _)| resolved.name.as_str())
        .collect::<Vec<_>>();
    let names = crate::infrastructure_shares::systems_named(&names);
    let breach = created
        && (crate::infrastructure_incidents::proposed(tx, task, plan_name, &names).await?
            || crate::infrastructure_metrics::proposed(tx, task, plan_name, &names).await?);
    if created && !breach {
        // Said by the server in fixed words; the model's reason is shown only in the app.
        let prefs = notification_delivery::settings(tx).await?;
        crate::infrastructure_shares::publish(
            tx,
            Notice {
                task_id: Some(task),
                title: if several {
                    "Infrastruktur: Ein Plan über mehrere Systeme wartet auf deine Erlaubnis"
                } else if reading {
                    "Infrastruktur: Ein Plan zum Nachsehen wartet auf deine Erlaubnis"
                } else {
                    "Infrastruktur: Eine Änderung wartet auf deine Erlaubnis"
                },
                body: if reading {
                    "Lumen möchte etwas nachsehen. Öffne die Infrastruktur-App, sieh dir die genauen Zeilen an und entscheide. Bis dahin wird nichts ausgeführt; der Vorschlag verfällt nach sieben Tagen."
                } else {
                    "Lumen schlägt eine Änderung vor. Öffne die Infrastruktur-App, sieh dir die genauen Zeilen an und entscheide. Bis dahin wird nichts ausgeführt; der Vorschlag verfällt nach sieben Tagen."
                },
                kind: "decision",
                key: &key(&json!(id)),
                origin: json!({"kind":"infrastructure","id":id}),
                attention: true,
                proactive: false,
                visible: jiff::Timestamp::now(),
            },
            &prefs,
            None,
            Some(crate::infrastructure_shares::About::Plan(&systems)),
        )
        .await?;
    }
    if several {
        let names: Vec<Value> = planned
            .iter()
            .zip(&made)
            .map(|((_, resolved, _), (proposal, _))| json!({"id":proposal,"system":resolved.name}))
            .collect();
        return Ok(
            json!({"id":id,"status":"proposed","executed":false,"series":body.series,"plans":names,"steps":lines,"expires_in_days":RUN_WAITS_DAYS,
                "note":"Nothing was executed. When you finish proposing plans, end this turn. This session will continue with their recorded outcomes. Only the user can allow it, in the app, once for this plan at all its systems, with exactly these lines in this order at each. The systems run one after the other in the order given; one that does not end well stops the plan there. lumen_infrastructure_read with a plan's id as proposal shows what became of it; never say a change was made unless its state there is completed."}),
        );
    }
    let note = if reading {
        "Nothing was executed. When you finish proposing plans, end this turn. This session will continue after the user's answer. Only the user can allow it, in the app, for exactly these lines in this order. lumen_infrastructure_read with this id as proposal then shows what each line answered."
    } else {
        "Nothing was executed. When you finish proposing plans, end this turn. This session will continue with their recorded outcomes. Only the user can allow it, in the app, for exactly these lines in this order. lumen_infrastructure_read with this id as proposal shows what became of it; never say the change was made unless its state there is completed."
    };
    Ok(
        json!({"id":id,"status":"proposed","executed":false,"system":resolved.name,"guide":resolved.guide,"command":resolved.line,"steps":lines,"detail":waits,"expires_in_days":RUN_WAITS_DAYS,"note":note}),
    )
}

/// Close the open proposals a newer plan replaces: each one of these systems, still open (or, on a
/// retry, already replaced). Their notices need the owner no more.
async fn replace(
    tx: &mut RequestTransaction,
    systems: &[Uuid],
    old: &[Uuid],
) -> Result<(), ApiError> {
    if old.is_empty() {
        return Ok(());
    }
    let closed: Vec<Uuid> = sqlx::query_scalar("UPDATE infrastructure_proposals SET state='expired',detail=$3 WHERE id=ANY($1) AND system_id=ANY($2) AND user_id=lumen_uid() AND (state='pending' OR state='expired' AND detail=$3) RETURNING id")
        .bind(old)
        .bind(systems)
        .bind(REPLACED)
        .fetch_all(tx.connection())
        .await?;
    if closed.len() != old.len() {
        return Err(NOT_OPEN);
    }
    settle(tx, &closed.iter().map(|id| json!(id)).collect::<Vec<_>>()).await
}

/// The step a proposal shows as its line: its first change, in a plan that only reads its first line.
fn headline(steps: &[Value]) -> Option<&Value> {
    steps
        .iter()
        .find(|step| step["kind"] == "changes" && step["role"] != "before")
        .or_else(|| steps.first())
}

/// A plan that changes nothing: it is there for what a Lesezugang does not reach.
pub(crate) fn only_reads(steps: &[Value]) -> bool {
    steps.iter().all(|step| step["kind"] == "reads")
}

/// A refusal for one system of a plan over several: which one, by its place in `systems`.
fn at_system(error: ApiError, index: usize) -> ApiError {
    crate::api::carried(
        error.0,
        &format!(
            "{} (systems[{index}]; nichts wurde vorgeschlagen, für keines der Systeme)",
            error.1
        ),
        error.1,
    )
}

/// The steps of a plan at one system, each line checked as its approved task marks it or as a line
/// of the plan's own, with the order a plan keeps: the restore point („before“) before the change,
/// the check afterwards after the last change, the way back („back“) at the end, run only when a
/// step from the change on did not end well. A plan of reading lines only has none of that: it is
/// for what a Lesezugang does not reach, behind the same yes. `(the line it shows, steps)`.
#[allow(clippy::too_many_arguments)]
async fn steps_at(
    tx: &mut RequestTransaction,
    task: Uuid,
    system: Uuid,
    asked: &[Line],
    single: bool,
    risk: &str,
    rollback: &str,
    urls: &[String],
) -> Result<(guides::Resolved, Vec<Value>), ApiError> {
    let mut steps = Vec::new();
    // The line the plan shows, and whether it is a change.
    let mut shown: Option<(bool, guides::Resolved)> = None;
    for line in asked {
        // Each line as an approved task of the system marks it, or, standing in none, as a line
        // of the plan's own of the kind Lumen gives. A single line must be a changing one. A
        // line with a text on its input is a changing line of the plan's own.
        let (resolved, reads, free) = if line.input.is_empty() {
            guides::plan_step(
                tx,
                system,
                &line.command,
                &line.values,
                line.kind.as_deref(),
                single,
            )
            .await?
        } else {
            let (command, values) = (&line.command, &line.values);
            let kind = line.kind.as_deref();
            let resolved = guides::fed(tx, system, command, values, &line.input, kind).await?;
            (resolved, false, true)
        };
        if resolved.level != "confirm" {
            return Err(READ_ONLY);
        }
        // A restore point and a way back change something; neither reads.
        if reads && !line.role.is_empty() {
            return Err(ORDER);
        }
        let mut step = json!({"kind":if reads { "reads" } else { "changes" },"command":line.command,"values":line.values,
            "line":resolved.line,"guide":resolved.guide,"note_id":resolved.note,"hash":resolved.hash,"state":"waiting"});
        if free {
            step["free"] = json!(true);
            // A page counts only if the plan names it among its sources; any other line stands „ohne Quelle“.
            step["source"] = json!(
                line.source
                    .as_deref()
                    .filter(|source| urls.iter().any(|url| url == source))
                    .unwrap_or_default()
            );
        }
        if !line.input.is_empty() {
            step["input"] = json!(line.input);
        }
        match line.role.as_str() {
            "before" => step["role"] = json!("before"),
            "back" => step["back"] = json!(true),
            _ => {}
        }
        let change = !reads && line.role.is_empty();
        if shown.as_ref().is_none_or(|(found, _)| change && !found) {
            shown = Some((change, resolved));
        }
        steps.push(step);
    }
    let reading = only_reads(&steps);
    let (_, resolved) = shown
        .filter(|(change, _)| *change || reading)
        .ok_or(NO_CHANGE)?;
    // The order of a plan: restore points before the first change, the way back after everything
    // else, and before the way back the check afterwards.
    let change = |step: &Value| {
        step["kind"] == "changes" && step["role"].is_null() && step["back"].is_null()
    };
    let first = steps.iter().position(change);
    let last = steps.iter().rposition(change);
    let backs = steps.iter().filter(|step| step["back"] == true).count();
    if steps
        .iter()
        .enumerate()
        .any(|(at, step)| step["role"] == "before" && first.is_some_and(|first| at > first))
        || steps[steps.len() - backs..]
            .iter()
            .any(|step| step["back"] != true)
        || backs > 0
            && !last.is_some_and(|last| {
                steps[last + 1..steps.len() - backs]
                    .iter()
                    .any(|step| step["kind"] == "reads")
            })
    {
        return Err(ORDER);
    }
    // A plan with lines of its own rests on what Lumen read: the state of this system in this
    // conversation (and its subtasks); it says its risk and its way back and ends with the check
    // afterwards. A vendor's page is no condition: the owner sees every line and, where no page
    // was read for it, „ohne Quelle“ (decision of 09.12.2026). A plan that only reads changes
    // nothing: it has no risk, no way back and nothing to check afterwards.
    if !reading && steps.iter().any(|step| step["free"] == true) {
        if risk.is_empty() || rollback.trim().is_empty() {
            return Err(UNSAID);
        }
        if !last.is_some_and(|last| steps[last + 1..].iter().any(|step| step["kind"] == "reads")) {
            return Err(UNCHECKED);
        }
        let read: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t JOIN assistant_tool_calls c ON c.task_id=t.id WHERE t.id IN (SELECT lumen_family($1)) AND c.name='lumen_infrastructure_run' AND c.state='completed' AND c.arguments->>'system_id'=($2::uuid)::text AND c.arguments->>'start_page' IS DISTINCT FROM 'true') OR EXISTS(SELECT 1 FROM infrastructure_proposals p WHERE p.task_id IN (SELECT lumen_family($1)) AND p.system_id=$2 AND p.state='completed' AND NOT p.steps @> '[{\"kind\":\"changes\"}]')")
            .bind(task)
            .bind(system)
            .fetch_one(tx.connection())
            .await?;
        if !read {
            return Err(UNREAD);
        }
    }
    Ok((resolved, steps))
}

/// A request of the app in the Bestand it names, by a person in the browser whose role there is
/// at least `need`.
async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
    need: Need,
) -> Result<(RequestTransaction, Person), ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("services")).await?;
    guides::person(&tx)?;
    let person = crate::infrastructure_shares::enter(&mut tx, uri, need).await?;
    Ok((tx, person))
}

/// The same for the yes or no to a plan and the Not-Aus switched on, which her phone may send too.
async fn decision(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
    need: Need,
) -> Result<(RequestTransaction, Person), ApiError> {
    let mut tx = db.begin(headers, method, Scope::Area("services")).await?;
    guides::decider(&tx)?;
    let person = crate::infrastructure_shares::enter(&mut tx, uri, need).await?;
    Ok((tx, person))
}

/// The change log's line for the yes to a plan: who gave it, and where.
fn yes_line(tx: &RequestTransaction) -> String {
    let name = tx.session.name.replace(['\n', '`'], " ");
    if matches!(tx.session.device, Device::Mobile(_)) {
        format!("Erlaubt: {name} (am Handy)")
    } else {
        format!("Erlaubt: {name} (im Browser)")
    }
}

/// Whether the owner saw exactly this plan: its hash is the one the page showed.
fn seen(row: &Value, shown: Option<&str>) -> bool {
    let steps = row["steps"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    !steps.is_empty() && shown == Some(plan_hash(&row["system_id"], steps).as_str())
}

async fn pending(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('valid',p.expires>clock_timestamp()) FROM infrastructure_proposals p WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let SqlJson(row) = row.ok_or(NO_PROPOSAL)?;
    if row["state"] != "pending" || row["valid"] != true {
        return Err(DECIDED);
    }
    Ok(row)
}

/// Everything the proposal was checked for, asked again at the yes for every step, plus what only
/// a yes needs: the content each step names is still the approved one and gives the same line.
async fn recheck(
    tx: &mut RequestTransaction,
    row: &Value,
    // The owner's own yes may use a web access the owner unlocked in the browser; a yes in a
    // Bestand shared with someone only one that is always on.
    own: bool,
) -> Result<(Vec<Checked>, Reach), ApiError> {
    if stopped(tx).await? {
        return Err(STOPPED);
    }
    let system = row["system_id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    let steps = row["steps"]
        .as_array()
        .filter(|steps| !steps.is_empty())
        .ok_or_else(invalid)?;
    let mut checked = Vec::new();
    for step in steps {
        let (command, values) = step["command"]
            .as_str()
            .zip(step["values"].as_object())
            .ok_or_else(invalid)?;
        let (reads, free) = (step["kind"] == "reads", step["free"] == true);
        let input = step["input"].as_str().unwrap_or_default();
        let resolved = guides::again(
            tx,
            system,
            command,
            values,
            reads,
            free,
            input,
            task_of(step),
        )
        .await?;
        if resolved.level != "confirm" {
            return Err(READ_ONLY);
        }
        if json!(resolved.note) != step["note_id"]
            || json!(resolved.hash) != step["hash"]
            || json!(resolved.line) != step["line"]
        {
            return Err(MOVED);
        }
        // The check after an action belongs to the part its step names (or the proposal, as in
        // the first round of actions); the server alone wrote these fields.
        let text = |name: &str| step["verify"][name].as_str().map(str::to_owned);
        let verify = text("running")
            .zip(text("stopped"))
            .zip(text("expected"))
            .map(|((running, stopped), expected)| Verify {
                part: step["verify"]["part"]
                    .as_str()
                    .or(row["object_id"].as_str())
                    .and_then(|id| id.parse().ok()),
                running,
                stopped,
                missing: text("missing"),
                expected,
                kind: text("kind").unwrap_or_default(),
                name: text("name").unwrap_or_default(),
                itself: step["verify"]["itself"] == true,
            });
        let point = step["point"]["part"]
            .as_str()
            .and_then(|id| id.parse().ok())
            .zip(step["point"]["name"].as_str().map(str::to_owned));
        checked.push(Checked {
            resolved,
            reads,
            free,
            command: command.to_owned(),
            values: values.clone(),
            input: input.to_owned(),
            verify,
            back: step["back"] == true,
            before: step["role"] == "before",
            point,
        });
    }
    // What the proposal shows as its line is its first change, word for word (a restore point made
    // before an action is not the action); in a plan that only reads, its first line.
    let shown = headline(steps).ok_or_else(invalid)?;
    if ["command", "values", "line", "note_id", "hash"]
        .iter()
        .any(|field| row[*field] != shown[*field])
    {
        return Err(MOVED);
    }
    // An Außenposten gets the plan the yes is for with each of its changing lines.
    let reach = guides::reach(tx, &checked[0].resolved, own)
        .await?
        .planned(&row["system_id"], steps);
    Ok((checked, reach))
}

/// `POST /api/infrastructure/proposals/{id}/approve`: the owner's yes, in the browser or on their
/// phone, for this one proposal. If anything it rests on no longer holds, the proposal is closed and
/// nothing runs. Otherwise it is taken once (`executing`) and sent; the answer does not wait for the
/// system, the page shows the outcome when it is there.
pub async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, body): (_, _, Yes) = input(&db, request).await?;
    let (mut tx, person) = decision(&db, &headers, &Method::POST, &uri, Need::Change).await?;
    expire(&mut tx).await?;
    let row = pending(&mut tx, id).await?;
    // The yes holds for the plan the owner saw, nothing else.
    if !seen(&row, Some(&body.plan)) {
        return Err(SHOWN);
    }
    let (steps, reach) = match recheck(&mut tx, &row, person.owner.is_none()).await {
        Ok(checked) => checked,
        // A reason of the guard closes the proposal for good; anything else is an error.
        Err(error) if error.0.is_client_error() => {
            sqlx::query("UPDATE infrastructure_proposals SET state='expired',detail=left($2,500) WHERE id=$1")
                .bind(id)
                .bind(error.1)
                .execute(tx.connection())
                .await?;
            settle(&mut tx, &[json!(id)]).await?;
            tx.commit().await?;
            return Err(error);
        }
        Err(error) => return Err(error),
    };
    let system = row["system_id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    take(db, tx, &person, id, system, steps, reach).await
}

/// The yes is given and every check held: the proposal is taken once (`executing`) and its steps
/// are sent. The answer does not wait for the system.
async fn take(
    db: Database,
    mut tx: RequestTransaction,
    person: &Person,
    id: Uuid,
    system: Uuid,
    steps: Vec<Checked>,
    reach: Reach,
) -> Result<Json<Value>, ApiError> {
    let running: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_proposals WHERE system_id=$1 AND state='executing')")
        .bind(system)
        .fetch_one(tx.connection())
        .await?;
    if running {
        return Err(BUSY);
    }
    let (owner, name, said) = (tx.session.id, tx.session.name.clone(), yes_line(&tx));
    let run: Option<Uuid> = sqlx::query_scalar("UPDATE infrastructure_proposals SET state='executing',detail='',decided_by=$3,decided_name=left($2,200),decided=now(),started=now() WHERE id=$1 RETURNING task_id")
        .bind(id)
        .bind(&name)
        .bind(person.id)
        .fetch_one(tx.connection())
        .await?;
    settle(&mut tx, &[json!(id)]).await?;
    if let Some(run) = run {
        crate::acts::allowed_itself(&mut tx, run).await?;
    }
    crate::infrastructure_incidents::taken(&mut tx, &[id], &name).await?;
    tx.commit().await?;
    // Taken once and committed: from here on the proposal can only end, never run again.
    tokio::spawn(async move {
        if let Err(error) = execute(&db, owner, system, id, &said, steps, reach, false).await {
            eprintln!(
                "{}",
                json!({"event":"infrastructure.change.unsettled","proposal":id,"status":error.0.as_u16()})
            );
        }
    });
    Ok(Json(json!({"id":id,"state":"executing"})))
}

/// An action as it would run: its steps and what the owner sees before the yes.
struct Planned {
    system: Uuid,
    part: Option<Uuid>,
    name: String,
    change: guides::Resolved,
    steps: Vec<Value>,
    preview: Value,
}

/// The steps of an action at a part, or of „Bereitstellen“ on a system, from the approved tasks
/// of that system: a restore point first if the owner wants one (before „Auf Sicherungspunkt
/// zurücksetzen“ and „Löschen“), the action, the line „Betrieb lesen“ as the check afterwards,
/// and after „Auf Sicherungspunkt zurücksetzen“ the way back to that first restore point, sent
/// only if the check fails. For `<name>` the server fills in the name the inventory holds for
/// this part of this system (for a new part: the name given, which no part of the system has);
/// the owner gives only `<punkt>` and the further placeholders of „Bereitstellen“. Every line is
/// resolved like any line of a yes. Nothing is sent here.
async fn plan(tx: &mut RequestTransaction, body: &Act) -> Result<Planned, ApiError> {
    let action = body.action.as_str();
    let word = guides::ACTIONS[..7]
        .iter()
        .find(|(known, _)| *known == action)
        .ok_or_else(invalid)?
        .1;
    let (system, kind, name, part, points) = if action == "create" {
        let system = body
            .system_id
            .filter(|_| body.object_id.is_none() && !body.kind.is_empty())
            .ok_or_else(invalid)?;
        let name = body.name.trim().to_owned();
        let taken: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_objects WHERE user_id=lumen_uid() AND system_id=$1 AND name=$2)")
            .bind(system)
            .bind(&name)
            .fetch_one(tx.connection())
            .await?;
        if taken {
            return Err(TAKEN);
        }
        (system, body.kind.clone(), name, None, json!([]))
    } else if let Some(system) = body.system_id {
        // The system itself („Gerät → es selbst“): it starts, stops or restarts by the lines of
        // kind „System“ in its own task „Steuern“, under its own name.
        if body.object_id.is_some()
            || !body.kind.is_empty()
            || !body.name.is_empty()
            || !body.before.is_empty()
            || !matches!(action, "start" | "stop" | "restart")
        {
            return Err(invalid());
        }
        let name: Option<String> = sqlx::query_scalar(
            "SELECT name FROM infrastructure_systems WHERE id=$1 AND user_id=lumen_uid()",
        )
        .bind(system)
        .fetch_optional(tx.connection())
        .await?;
        let name = name.ok_or(ApiError(StatusCode::NOT_FOUND, "System nicht gefunden."))?;
        (system, guides::ITSELF.to_owned(), name, None, json!([]))
    } else {
        if !body.kind.is_empty() || !body.name.is_empty() {
            return Err(invalid());
        }
        let found: Option<(Uuid, String, String, SqlJson<Value>)> = sqlx::query_as("SELECT system_id,kind,name,restore_points FROM infrastructure_objects WHERE id=$1 AND user_id=lumen_uid()")
            .bind(body.object_id.ok_or_else(invalid)?)
            .fetch_optional(tx.connection())
            .await?;
        let (system, kind, name, SqlJson(points)) =
            found.ok_or(ApiError(StatusCode::NOT_FOUND, "Baustein nicht gefunden."))?;
        (system, kind, name, body.object_id, points)
    };
    let notes = guides::notes(tx, Some(system)).await?;
    let line = |action: &str| {
        guides::action_line(&notes, action, &kind)
            .and_then(|line| line["command"].as_str().map(|command| (line, command)))
    };
    let ((_, change), (check, read)) = line(action).zip(line("status")).ok_or(NO_ACTION)?;
    if action == "delete" && !check["missing"].is_string() {
        return Err(NO_ACTION);
    }
    // The name of the part, as the inventory holds it for this system, and nothing else …
    let mut named = Map::new();
    named.insert("name".into(), json!(name));
    // … and for the action itself what the owner filled in; a value its line has no
    // placeholder for is refused when the line is resolved.
    if body.values.contains_key("name") {
        return Err(invalid());
    }
    let mut values = named.clone();
    values.extend(body.values.clone());
    // A line of the system itself may leave out its name; it then gets no value for it.
    let fit = |command: &str, values: &Map<String, Value>| {
        let mut values = values.clone();
        if !command.contains("<name>") {
            values.remove("name");
        }
        values
    };
    let values = fit(change, &values);
    let reading = fit(read, &named);
    let changed = guides::resolve(tx, system, change, &values, false, None).await?;
    if changed.level != "confirm" {
        return Err(READ_ONLY);
    }
    let checked = guides::resolve(tx, system, read, &reading, true, None).await?;
    let step = |kind: &str,
                command: &str,
                values: &Map<String, Value>,
                resolved: &guides::Resolved| {
        json!({"kind":kind,"command":command,"values":values,"line":resolved.line,"guide":resolved.guide,
            "note_id":resolved.note,"hash":resolved.hash,"state":"waiting"})
    };
    let mut steps = Vec::new();
    // A restore point first, under the name the owner was shown.
    let mut saved = named.clone();
    saved.insert("punkt".into(), json!(body.before));
    let snapshot = line("snapshot");
    if !body.before.is_empty() {
        let (_, command) = snapshot
            .filter(|_| matches!(action, "revert" | "delete"))
            .ok_or_else(invalid)?;
        let resolved = guides::resolve(tx, system, command, &saved, false, None).await?;
        let mut first = step("changes", command, &saved, &resolved);
        first["role"] = json!("before");
        first["point"] = json!({"part":part,"name":body.before});
        steps.push(first);
    }
    let mut main = step("changes", change, &values, &changed);
    if action == "snapshot" {
        main["point"] = json!({"part":part,"name":values.get("punkt")});
    }
    steps.push(main);
    let expected = match action {
        "stop" => "stopped",
        "start" | "restart" => "running",
        "delete" => "absent",
        _ => "present",
    };
    // The texts may name the part the way the line does: `<name>` stands for its name there too.
    let shown = |text: &Value| text.as_str().map(|text| text.replace("<name>", &name));
    let mut after = step("reads", read, &reading, &checked);
    let itself = action != "create" && part.is_none();
    after["verify"] = json!({"part":part,"running":shown(&check["running"]),"stopped":shown(&check["stopped"]).unwrap_or_default(),
        "missing":shown(&check["missing"]),"expected":expected,"kind":kind,"name":name,"itself":itself});
    steps.push(after);
    if action == "revert" && !body.before.is_empty() {
        let resolved = guides::resolve(tx, system, change, &saved, false, None).await?;
        let mut back = step("changes", change, &saved, &resolved);
        back["back"] = json!(true);
        steps.push(back);
    }
    // What the owner saw is every line with the content it comes from: the yes holds for that.
    let seen = guides::hash(
        action,
        &steps
            .iter()
            .map(|step| format!("{}|{}", step["line"], step["hash"]))
            .collect::<Vec<_>>()
            .join("\n"),
    );
    let approved = notes
        .iter()
        .find(|note| note["id"] == json!(changed.note))
        .map(|note| note["approved"].clone());
    let preview = json!({"object_id":part,"itself":itself,"action":action,"word":word,"name":name,"kind":kind,"system_id":system,"system":changed.name,
        "guide":changed.guide,"approved":approved,"line":changed.line,"check":checked.line,"hash":seen,"expected":expected,
        "steps":steps.iter().map(|step| json!({"kind":step["kind"],"line":step["line"],"guide":step["guide"],
            "role":if step["back"] == true { "back" } else if step["role"] == "before" { "before" } else if step["kind"] == "reads" { "check" } else { "action" }})).collect::<Vec<_>>(),
        "points":points,"can_save":snapshot.is_some() && matches!(action, "revert" | "delete"),"before":body.before});
    Ok(Planned {
        system,
        part,
        name,
        change: changed,
        steps,
        preview,
    })
}

/// A proposal made from the owner's click, with its steps; nothing runs until it is taken.
async fn insert(
    tx: &mut RequestTransaction,
    system: Uuid,
    steps: &[Value],
    (part, action, reason, series): (Option<Uuid>, &str, String, &str),
) -> Result<Uuid, ApiError> {
    let shown = steps
        .iter()
        .find(|step| step["kind"] == "changes" && step["role"] != "before")
        .ok_or_else(invalid)?;
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO infrastructure_proposals(id,user_id,system_id,note_id,hash,guide,command,values,line,reason,steps,object_id,action,series) VALUES($1,lumen_uid(),$2,($3->>'note_id')::uuid,$3->>'hash',$3->>'guide',$3->>'command',$3->'values',$3->>'line',left($4,1000),$5,$6,$7,$8)")
        .bind(id)
        .bind(system)
        .bind(SqlJson(shown))
        .bind(reason)
        .bind(SqlJson(steps))
        .bind(part)
        .bind(action)
        .bind(series)
        .execute(tx.connection())
        .await?;
    Ok(id)
}

/// `POST /api/infrastructure/actions`: the owner, in the browser, tells a part of the inventory
/// to do something („Starten“ … „Löschen“), or makes a new part on a system („Bereitstellen“).
/// The lines come from the approved tasks „Steuern“ and „Bereitstellen“ of that system (`plan`).
/// Without `line` the answer shows what would run. With the line and the content the owner saw,
/// the request is the yes: the proposal is made from the click, checked like every yes and sent
/// at once. No model is asked on the way.
pub async fn act(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, uri, body): (_, _, Act) = input(&db, request).await?;
    let (mut tx, person) = begin(&db, &headers, &Method::POST, &uri, Need::Change).await?;
    expire(&mut tx).await?;
    let planned = plan(&mut tx, &body).await?;
    if body.line.is_empty() {
        guides::reach(&mut tx, &planned.change, person.owner.is_none()).await?;
        let mut preview = planned.preview;
        preview["stopped"] = json!(stopped(&mut tx).await?);
        return Ok(Json(preview));
    }
    if body.line != planned.change.line || body.hash != planned.preview["hash"] {
        return Err(SEEN);
    }
    let word = planned.preview["word"].as_str().unwrap_or_default();
    let reason = if body.action == "create" {
        format!("Dein Klick im Bestand: {word} von „{}“.", planned.name)
    } else {
        format!("Dein Klick im Bestand: {word} an „{}“.", planned.name)
    };
    let id = insert(
        &mut tx,
        planned.system,
        &planned.steps,
        (planned.part, &body.action, reason, ""),
    )
    .await?;
    // From here on the click is a yes like any other: every check again, on the stored proposal.
    // A refusal leaves nothing behind: the transaction ends with it.
    let row = pending(&mut tx, id).await?;
    let (steps, reach) = recheck(&mut tx, &row, person.owner.is_none()).await?;
    take(db, tx, &person, id, planned.system, steps, reach).await
}

/// `POST /api/infrastructure/actions/series`: one action („Starten“, „Stoppen“, „Neu starten“) at
/// several parts, each as the owner saw it, one after the other. The parts of one system are one
/// plan; the plans of several systems are one run, as after an „approve-series“. The first step
/// that does not end well ends it all: what follows is not sent.
pub async fn act_series(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, body): (_, _, Several) = input(&db, request).await?;
    let word = guides::ACTIONS[..3]
        .iter()
        .find(|(action, _)| *action == body.action)
        .ok_or_else(invalid)?
        .1;
    // Each part or system once; a part by its id, a system itself by the system's.
    let mut ids: Vec<Uuid> = Vec::new();
    for part in &body.parts {
        match (part.object_id, part.system_id) {
            (Some(id), None) | (None, Some(id)) => ids.push(id),
            _ => return Err(invalid()),
        }
    }
    ids.sort();
    ids.dedup();
    if ids.len() != body.parts.len() || !(2..=20).contains(&ids.len()) {
        return Err(invalid());
    }
    let (mut tx, person) = begin(&db, &headers, &Method::POST, &uri, Need::Change).await?;
    expire(&mut tx).await?;
    let mut plans: Vec<(Uuid, Vec<Value>, Vec<String>)> = Vec::new();
    for picked in &body.parts {
        let ask = Act {
            object_id: picked.object_id,
            system_id: picked.system_id,
            action: body.action.clone(),
            ..Act::default()
        };
        let planned = plan(&mut tx, &ask).await?;
        if picked.line != planned.change.line || picked.hash != planned.preview["hash"] {
            return Err(SEEN);
        }
        match plans.iter_mut().find(|row| row.0 == planned.system) {
            Some(row) => {
                row.1.extend(planned.steps);
                row.2.push(planned.name);
            }
            None => plans.push((planned.system, planned.steps, vec![planned.name])),
        }
    }
    let series = format!("aktion-{}", &Uuid::new_v4().simple().to_string()[..12]);
    let mut run = Vec::new();
    for (system, steps, names) in plans {
        let reason = format!(
            "Dein Klick im Bestand: {word} an {} nacheinander: {}.",
            if names.len() == 1 {
                "1 Baustein".into()
            } else {
                format!("{} Bausteinen", names.len())
            },
            names.join(", ")
        );
        let id = insert(
            &mut tx,
            system,
            &steps,
            (None, &body.action, reason, &series),
        )
        .await?;
        let row = pending(&mut tx, id).await?;
        let (steps, reach) = recheck(&mut tx, &row, person.owner.is_none()).await?;
        run.push((id, system, steps, reach));
    }
    take_all(db, tx, &person, run).await
}

/// How one step ended: `completed`, `failed` (it ran and ended with an error, or surely nothing
/// was sent) or `uncertain`.
fn outcome_of(outcome: &Outcome, api: bool, reading: bool) -> (&'static str, String) {
    let done = match outcome.ended {
        Some(code) if api => (200..300).contains(&code),
        Some(code) => code == 0,
        None => false,
    };
    match (&outcome.failure, outcome.ended) {
        (None, Some(code)) if done && api => ("completed", format!("HTTP {code}")),
        (None, Some(code)) if done => ("completed", format!("beendet mit {code}")),
        // A call that did not answer with success may have changed something all the same.
        (None, Some(code)) if api && reading => ("failed", format!("HTTP {code}")),
        (None, Some(code)) if api => (
            "uncertain",
            format!("HTTP {code}. Ob etwas geändert wurde, ist unklar: Prüfe das System."),
        ),
        (None, Some(code)) => ("failed", format!("beendet mit {code}")),
        // A reading line is cut off once more came than is kept. In a plan that only reads it ran, and
        // what came is there; before or after a change its missing end still counts as unclear.
        (None, None) if reading && outcome.truncated => ("completed", "Ausgabe gekürzt".to_owned()),
        (Some(failure), _) if !outcome.sent => ("failed", failure.1.to_owned()),
        // A plan that only reads changed nothing, whatever became of its line: nothing is unclear.
        (failure, _) if reading => (
            "failed",
            failure
                .as_ref()
                .map_or("Kein Ergebnis.", |failure| failure.1)
                .to_owned(),
        ),
        (failure, _) => (
            "uncertain",
            format!(
                "{} Ob der Befehl lief, ist unklar: Prüfe das System.",
                failure
                    .as_ref()
                    .map_or("Kein Ergebnis.", |failure| failure.1)
            ),
        ),
    }
}

/// What a step became, written down as soon as it is known; the page shows it while the run goes on.
async fn mark(
    db: &Database,
    owner: Uuid,
    id: Uuid,
    index: usize,
    change: Value,
) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(owner).await?;
    sqlx::query("UPDATE infrastructure_proposals SET steps=jsonb_set(steps,ARRAY[$2],(steps->($2::int))||$3),started=now() WHERE id=$1 AND state='executing'")
        .bind(id)
        .bind(index.to_string())
        .bind(SqlJson(change))
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(())
}

/// Whether the plan runs under a Dauerfreigabe, without a yes of its own.
async fn under_standing(db: &Database, owner: Uuid, id: Uuid) -> Result<bool, ApiError> {
    let mut tx = db.mcp_actor(owner).await?;
    let found = sqlx::query_scalar(
        "SELECT standing_id IS NOT NULL FROM infrastructure_proposals WHERE id=$1",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(found)
}

/// The steps of an approved proposal, one after the other, over the way the yes settled. Before
/// each further step the guard is asked again: emergency stop, lock, level and the content of
/// the guide. The first step that does not end well ends the run; what follows is not sent.
#[allow(clippy::too_many_arguments)]
async fn execute(
    db: &Database,
    owner: Uuid,
    system: Uuid,
    id: Uuid,
    // The change log's line for the yes (`yes_line`); a run without one names its own.
    said: &str,
    steps: Vec<Checked>,
    reach: Reach,
    // In a run over several systems: a later plan, whose first step asks the guard again too.
    later: bool,
) -> Result<&'static str, ApiError> {
    let total = steps.len();
    let reading = steps.iter().all(|step| step.reads);
    let mut end = (
        "completed",
        if total == 1 {
            String::new()
        } else {
            format!("alle {total} Schritte ausgeführt")
        },
    );
    let (mut result, mut report) = (json!(null), Vec::new());
    // Whether a line that changes something went out, a restore point or a way back included.
    let mut went_out = false;
    // Whether the way back is due: a check after an action read something else than expected.
    let mut back = false;
    // Under a Dauerfreigabe the way back leaves accounts alone: whether one was there, locked or in the group before is
    // not known, so it could open an account that was to stay shut. The result says what stands there (`at_account`).
    let standing = under_standing(db, owner, id).await?;
    let left = |step: &Checked| {
        standing
            && step.back
            && !step.reads
            && crate::infrastructure_accounts::line(&step.resolved.line).is_some()
    };
    for (index, step) in steps.iter().enumerate() {
        let api = step.resolved.way == guides::Way::Api;
        let position = |detail: &str| {
            if total == 1 {
                detail.to_owned()
            } else {
                format!("Schritt {} von {total}: {detail}", index + 1)
            }
        };
        // The way back of an action runs only after its check failed; otherwise there is nothing
        // to take back.
        if step.back && !back {
            mark(
                db,
                owner,
                id,
                index,
                json!({"state":"skipped","detail":"Nicht nötig: Die Nachprüfung ist bestanden."}),
            )
            .await?;
            continue;
        }
        // Once the way back is due, only its lines are sent: the checks between the step that did
        // not end well and the way back would read a change that never happened.
        if back && !step.back || left(step) {
            mark(db, owner, id, index, json!({"state":"skipped"})).await?;
            continue;
        }
        if index > 0 || later {
            let mut tx = db.mcp_actor(owner).await?;
            let still = if stopped(&mut tx).await? {
                Err(STOPPED)
            } else if let Err(error) =
                crate::infrastructure_standing::still(&mut tx, id, back && step.back).await
            {
                Err(error)
            } else {
                match guides::again(
                    &mut tx,
                    system,
                    &step.command,
                    &step.values,
                    step.reads,
                    step.free,
                    &step.input,
                    Some(step.resolved.note),
                )
                .await
                {
                    Ok(now) if now.level != "confirm" => Err(READ_ONLY),
                    Ok(now)
                        if now.note != step.resolved.note
                            || now.hash != step.resolved.hash
                            || now.line != step.resolved.line =>
                    {
                        Err(MOVED)
                    }
                    Ok(_) => Ok(()),
                    Err(error) => Err(error),
                }
            };
            tx.commit().await?;
            if let Err(error) = still {
                mark(
                    db,
                    owner,
                    id,
                    index,
                    json!({"state":"failed","detail":error.1}),
                )
                .await?;
                end = if back {
                    (
                        "failed",
                        format!("{} Rückweg nicht gesendet: {}", end.1, error.1),
                    )
                } else {
                    ("failed", position(error.1))
                };
                break;
            }
        }
        mark(db, owner, id, index, json!({"state":"running"})).await?;
        // What the check after an action read; `None` until it read.
        let mut read = None;
        let mut tries = 0;
        // An action at the system itself: the system may be out of reach for a while.
        let itself = step.verify.as_ref().is_some_and(|verify| verify.itself);
        let mut away = false;
        // A system that was told to restart or stop itself needs a moment before it does: the first
        // read would otherwise still see it as it was.
        // ten seconds for every system; a wait of its own in the task when one needs longer.
        if itself {
            tokio::time::sleep(std::time::Duration::from_secs(10)).await;
        }
        let begun = std::time::Instant::now();
        let outcome = loop {
            let outcome = guides::send(
                reach.clone(),
                owner,
                &step.resolved.line,
                &step.input,
                if step.reads { 30 } else { SECONDS },
                !step.reads,
            )
            .await;
            let Some(verify) = step.verify.as_ref() else {
                break outcome;
            };
            // A part needs a moment to get where an action sends it: the line is read again
            // until it shows that.
            // twelve reads in a minute for a part, five minutes for a system that
            // restarts itself, the same for every system; a wait of its own in the task when a
            // system needs longer. Never past ten minutes, however long a try takes: a plan that has not
            // moved for twelve counts as silent (`expire`).
            tries += 1;
            let enough = tries == if itself { 60 } else { 12 } || begun.elapsed().as_secs() >= 600;
            if let Some(failure) = &outcome.failure {
                // A system that stops stays out of reach; one that restarts comes back. A sign-in that is
                // busy for a moment says nothing about either: the line is read again, and what an earlier
                // read showed is no longer what the check found.
                away = itself && guides::out_of_reach(&outcome);
                let busy = failure.1 == crate::service_login::AWAY.1;
                if busy {
                    read = None;
                }
                if enough || !(busy || away && verify.expected != "stopped") {
                    break outcome;
                }
            } else {
                away = false;
                let now = guides::operation(
                    &outcome.output,
                    &verify.running,
                    &verify.stopped,
                    verify.missing.as_deref(),
                );
                read = Some(now);
                if verified(now, &verify.expected).0 == "completed" || enough {
                    break outcome;
                }
            }
            tokio::time::sleep(std::time::Duration::from_secs(5)).await;
        };
        went_out |= outcome.sent && !step.reads;
        // The check after an action is judged by what its output shows, not by how it ended:
        // a line that reads the operation may well end with an error for a stopped part. A system
        // that stopped itself and no longer answers counts as stopped, and says so.
        let (state, detail) = match (&step.verify, read) {
            (Some(verify), _) if away && verify.expected == "stopped" => {
                read = Some("stopped");
                (
                    "completed",
                    "nicht mehr erreichbar, gilt als gestoppt".to_owned(),
                )
            }
            (Some(verify), Some(now)) => verified(now, &verify.expected),
            _ => outcome_of(&outcome, api, reading),
        };
        let excerpt: String = outcome.output.chars().take(EXCERPT / 2).collect();
        let truncated = outcome.truncated || excerpt.len() < outcome.output.len();
        // What a reading line answered is what it was run for: its step keeps all that came.
        let kept = if step.reads {
            &outcome.output
        } else {
            &excerpt
        };
        mark(
            db,
            owner,
            id,
            index,
            json!({"state":state,"detail":detail,"sent":outcome.sent,"output":kept,"truncated":outcome.truncated || kept.len() < outcome.output.len()}),
        )
        .await?;
        result = json!({"ended":outcome.ended,"output":excerpt,"truncated":truncated});
        report.push(format!(
            "- {} · {}: `{}` · {} · {}",
            if step.free {
                "Aus keiner Aufgabe".to_owned()
            } else {
                format!("Aufgabe: „{}“", step.resolved.guide)
            },
            if api { "Aufruf" } else { "Befehl" },
            step.resolved.line,
            // That a line of the plan's own only reads is Lumen's statement, not a checked fact.
            match (step.reads, step.free) {
                (true, true) => "laut Lumen nur lesend",
                (true, false) => "liest",
                _ => "ändert",
            },
            match state {
                "completed" => format!("ausgeführt, {detail}"),
                "failed" => format!("fehlgeschlagen, {detail}"),
                _ => format!("unklar. {detail}"),
            },
        ));
        if !step.input.is_empty() {
            report.push("\nText für den Befehl:".to_owned());
            report.push(format!(
                "\n```\n{}\n```\n",
                step.input.replace("```", "'''").trim_end()
            ));
        }
        if !excerpt.trim().is_empty() {
            report.push(format!(
                "\n```\n{}\n```\n",
                excerpt.replace("```", "'''").trim_end()
            ));
        }
        // The part shows what the check read: it runs, it is stopped, it is new, it is gone.
        if let Some(verify) = &step.verify {
            settle_part(db, owner, (system, id), verify, read, state == "completed").await?;
        }
        if let Some((part, point)) = step.point.as_ref().filter(|_| state == "completed") {
            let mut tx = db.mcp_actor(owner).await?;
            // the latest twenty restore points per part; older ones stay on the system.
            sqlx::query("UPDATE infrastructure_objects SET restore_points=(CASE WHEN jsonb_array_length(restore_points)>=20 THEN restore_points-0 ELSE restore_points END)||jsonb_build_array(jsonb_build_object('name',$2::text,'at',now())) WHERE id=$1")
                .bind(part)
                .bind(point)
                .execute(tx.connection())
                .await?;
            tx.commit().await?;
        }
        if back {
            // A way back of several lines runs whole, unless one of them does not end well.
            if state == "completed"
                && steps[index + 1..]
                    .iter()
                    .any(|next| next.back && !left(next))
            {
                continue;
            }
            // After the way back the part shows what it is now: the check's line, read once more.
            if let Some((check, verify)) = steps[..index]
                .iter()
                .rev()
                .find_map(|earlier| earlier.verify.as_ref().map(|verify| (earlier, verify)))
                .filter(|_| state == "completed")
            {
                let again =
                    guides::send(reach.clone(), owner, &check.resolved.line, "", 30, false).await;
                let now = again.failure.is_none().then(|| {
                    guides::operation(
                        &again.output,
                        &verify.running,
                        &verify.stopped,
                        verify.missing.as_deref(),
                    )
                });
                settle_part(db, owner, (system, id), verify, now, false).await?;
            }
            // An action goes back to the restore point it made; a plan by the lines of its way back.
            let point = steps.iter().any(|earlier| earlier.verify.is_some());
            end = (
                "failed",
                if state == "completed" && point {
                    format!(
                        "{} Rückweg: zurückgenommen auf den Sicherungspunkt davor.",
                        end.1
                    )
                } else if state == "completed" {
                    format!("{} Rückweg: zurückgenommen.", end.1)
                } else {
                    format!("{} Rückweg: {detail}", end.1)
                },
            );
            break;
        }
        // Restarting or stopping itself, a system may drop the connection that sent the line:
        // whether it did what it was told, its check afterwards says.
        if state == "uncertain"
            && !step.reads
            && steps
                .get(index + 1)
                .and_then(|next| next.verify.as_ref())
                .is_some_and(|verify| verify.itself)
        {
            continue;
        }
        if state != "completed" {
            end = (state, position(&detail));
            // A step that does not end well takes back what has a way back: an action after its
            // failed check, a plan anywhere from its first change on. A step of which nothing was sent
            // changed nothing.
            let action = steps.iter().any(|any| any.verify.is_some());
            let changes = |step: &Checked| !step.reads && !step.before && !step.back;
            let changed = steps[..index].iter().any(changes) || outcome.sent && changes(step);
            let due = step.verify.is_some() && read.is_some() || !action && changed;
            let after = &steps[index + 1..];
            if due && after.iter().any(|next| next.back && !left(next)) {
                back = true;
                continue;
            }
            // An action that was sent but did not end well leaves its part's operation unknown.
            if let Some(verify) = steps
                .get(index + 1)
                .and_then(|next| next.verify.as_ref())
                .filter(|_| !step.reads && outcome.sent)
            {
                settle_part(db, owner, (system, id), verify, None, false).await?;
            }
            break;
        }
        if total == 1 || step.verify.is_some() {
            end.1 = detail;
        }
    }
    let ended = end.0;
    // Kept with a plan of which no change went out: it is not written, and may be proposed again.
    if !went_out {
        result[crate::service_decision::NOT_SENT] = json!(end.1);
    }
    finish(db, owner, id, said, end, result, total, report).await?;
    Ok(ended)
}

/// What a check after an action leaves at the inventory: the operation it read at the part; a
/// part that „Löschen“ removed leaves it; a part that „Bereitstellen“ made joins it, with the
/// area and role of the parts of that kind on that system. Without a reading the operation is
/// unknown.
async fn settle_part(
    db: &Database,
    owner: Uuid,
    (system, proposal): (Uuid, Uuid),
    verify: &Verify,
    read: Option<&str>,
    passed: bool,
) -> Result<(), ApiError> {
    let operation = read
        .filter(|read| matches!(*read, "running" | "stopped"))
        .unwrap_or("unknown");
    let mut tx = db.mcp_actor(owner).await?;
    match verify.part {
        // The system itself: its own operation, as read (or out of reach after „Stoppen“).
        None if verify.itself => {
            sqlx::query("UPDATE infrastructure_systems SET operation=$2 WHERE id=$1")
                .bind(system)
                .bind(operation)
                .execute(tx.connection())
                .await?;
        }
        Some(part) if passed && verify.expected == "absent" => {
            sqlx::query("DELETE FROM infrastructure_objects WHERE id=$1")
                .bind(part)
                .execute(tx.connection())
                .await?;
        }
        Some(part) => {
            sqlx::query("UPDATE infrastructure_objects SET operation=$2 WHERE id=$1")
                .bind(part)
                .bind(operation)
                .execute(tx.connection())
                .await?;
        }
        None if passed => {
            let made: Uuid = sqlx::query_scalar("INSERT INTO infrastructure_objects(id,user_id,system_id,area,kind,name,role,operation) VALUES($1,lumen_uid(),$2,coalesce((SELECT area FROM infrastructure_objects WHERE user_id=lumen_uid() AND system_id=$2 AND lower(kind)=lower($3) LIMIT 1),'compute'),coalesce((SELECT kind FROM infrastructure_objects WHERE user_id=lumen_uid() AND system_id=$2 AND lower(kind)=lower($3) LIMIT 1),$3),$4,coalesce((SELECT role FROM infrastructure_objects WHERE user_id=lumen_uid() AND system_id=$2 AND lower(kind)=lower($3) LIMIT 1),'system'),$5) ON CONFLICT(user_id,system_id,kind,name) DO UPDATE SET operation=excluded.operation,seen=now() RETURNING id")
                .bind(Uuid::new_v4())
                .bind(system)
                .bind(&verify.kind)
                .bind(&verify.name)
                .bind(operation)
                .fetch_one(tx.connection())
                .await?;
            sqlx::query("UPDATE infrastructure_proposals SET object_id=$2 WHERE id=$1")
                .bind(proposal)
                .bind(made)
                .execute(tx.connection())
                .await?;
        }
        None => {}
    }
    tx.commit().await?;
    Ok(())
}

/// `POST /api/infrastructure/proposals/{id}/approve-series`: one yes for the plans Lumen proposed
/// as one run over several systems. Every open plan of the run is checked like a single one; if
/// the guard refuses one, nothing runs. Then the plans run one after the other in the order they
/// were proposed. A plan that does not end well ends the run: the following ones are not sent.
pub async fn approve_series(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, body): (_, _, Yeses) = input(&db, request).await?;
    let (mut tx, person) = decision(&db, &headers, &Method::POST, &uri, Need::Change).await?;
    expire(&mut tx).await?;
    let asked = pending(&mut tx, id).await?;
    let series = asked["series"]
        .as_str()
        .filter(|series| !series.is_empty())
        .ok_or_else(invalid)?
        .to_owned();
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p) FROM infrastructure_proposals p WHERE user_id=lumen_uid() AND series=$1 AND state='pending' AND expires>clock_timestamp() ORDER BY created,id FOR UPDATE")
        .bind(&series)
        .fetch_all(tx.connection())
        .await?;
    // The yes holds for exactly the plans the owner saw: each of them, and no other.
    if rows.len() != body.plans.len()
        || rows.iter().any(|SqlJson(row)| {
            let shown = row["id"].as_str().and_then(|id| body.plans.get(id));
            !seen(row, shown.and_then(Value::as_str))
        })
    {
        return Err(SHOWN);
    }
    let mut run = Vec::new();
    for SqlJson(row) in &rows {
        let ids = row["id"]
            .as_str()
            .and_then(|id| id.parse::<Uuid>().ok())
            .zip(
                row["system_id"]
                    .as_str()
                    .and_then(|id| id.parse::<Uuid>().ok()),
            );
        let (proposal, system) = ids.ok_or_else(invalid)?;
        match recheck(&mut tx, row, person.owner.is_none()).await {
            Ok((steps, reach)) => run.push((proposal, system, steps, reach)),
            // A reason of the guard closes that plan for good, and the run does not start.
            Err(error) if error.0.is_client_error() => {
                sqlx::query("UPDATE infrastructure_proposals SET state='expired',detail=left($2,500) WHERE id=$1")
                    .bind(proposal)
                    .bind(error.1)
                    .execute(tx.connection())
                    .await?;
                settle(&mut tx, &[json!(proposal)]).await?;
                tx.commit().await?;
                return Err(error);
            }
            Err(error) => return Err(error),
        }
    }
    take_all(db, tx, &person, run).await
}

/// Plans of a run, every one checked: all are taken at once and run one after the other. A plan
/// that does not end well ends the run; the following ones are not sent.
async fn take_all(
    db: Database,
    mut tx: RequestTransaction,
    person: &Person,
    run: Vec<(Uuid, Uuid, Vec<Checked>, Reach)>,
) -> Result<Json<Value>, ApiError> {
    let ids: Vec<Uuid> = run.iter().map(|plan| plan.0).collect();
    let systems: Vec<Uuid> = run.iter().map(|plan| plan.1).collect();
    let running: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_proposals WHERE system_id=ANY($1) AND state='executing')")
        .bind(&systems)
        .fetch_one(tx.connection())
        .await?;
    if running {
        return Err(BUSY);
    }
    let (owner, name, said) = (tx.session.id, tx.session.name.clone(), yes_line(&tx));
    // All are taken at once; only the first has begun. The others wait for their turn.
    let runs: Vec<Option<Uuid>> = sqlx::query_scalar("UPDATE infrastructure_proposals SET state='executing',detail='',decided_by=$4,decided_name=left($2,200),decided=now(),started=CASE WHEN id=$3 THEN now() END WHERE id=ANY($1) RETURNING task_id")
        .bind(&ids)
        .bind(&name)
        .bind(ids[0])
        .bind(person.id)
        .fetch_all(tx.connection())
        .await?;
    let notices: Vec<Value> = ids.iter().map(|id| json!(id)).collect();
    settle(&mut tx, &notices).await?;
    for run in runs
        .into_iter()
        .flatten()
        .collect::<std::collections::BTreeSet<_>>()
    {
        crate::acts::allowed_itself(&mut tx, run).await?;
    }
    crate::infrastructure_incidents::taken(&mut tx, &ids, &name).await?;
    tx.commit().await?;
    let (plans, first) = (ids.len(), ids[0]);
    tokio::spawn(async move {
        let mut waiting = ids.clone();
        for (index, (proposal, system, steps, reach)) in run.into_iter().enumerate() {
            waiting.retain(|id| *id != proposal);
            let turn = async {
                if index > 0 {
                    let mut tx = db.mcp_actor(owner).await?;
                    sqlx::query("UPDATE infrastructure_proposals SET started=now() WHERE id=$1 AND state='executing'")
                        .bind(proposal)
                        .execute(tx.connection())
                        .await?;
                    tx.commit().await?;
                }
                execute(&db, owner, system, proposal, &said, steps, reach, index > 0).await
            };
            let ended = turn.await;
            if !matches!(ended, Ok("completed")) {
                let left = async {
                    let mut tx = db.mcp_actor(owner).await?;
                    sqlx::query("UPDATE infrastructure_proposals SET state='expired',finished=now(),detail='Nicht ausgeführt: Ein System davor endete nicht gut.' WHERE id=ANY($1) AND state='executing' AND started IS NULL")
                        .bind(&waiting)
                        .execute(tx.connection())
                        .await?;
                    tx.commit().await?;
                    Ok::<(), ApiError>(())
                };
                if left.await.is_err() || ended.is_err() {
                    eprintln!(
                        "{}",
                        json!({"event":"infrastructure.change.unsettled","proposal":proposal})
                    );
                }
                break;
            }
        }
    });
    Ok(Json(json!({"id":first,"plans":plans,"state":"executing"})))
}

/// What the run brought, kept with the proposal and written into the change log.
#[allow(clippy::too_many_arguments)]
async fn finish(
    db: &Database,
    owner: Uuid,
    id: Uuid,
    said: &str,
    (state, mut detail): (&'static str, String),
    result: Value,
    total: usize,
    report: Vec<String>,
) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(owner).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('system',s.id,'guide',p.guide,'action',p.action,'part',coalesce((SELECT string_agg(DISTINCT v->'values'->>'name',', ' ORDER BY v->'values'->>'name') FROM jsonb_array_elements(p.steps) v WHERE v->>'kind'='changes'),CASE WHEN p.action<>'' THEN s.name END),'finished',to_char(now() AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI'),'unasked',p.unasked,'granted_name',coalesce(d.granted_name,a.granted_name),'granted',to_char(coalesce(d.granted,a.granted) AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI'),'standing',d.guide,'task',p.task_id,'steps',p.steps) FROM infrastructure_proposals p JOIN infrastructure_systems s ON s.id=p.system_id LEFT JOIN infrastructure_allowances a ON a.id=p.allowance_id LEFT JOIN infrastructure_standing d ON d.id=p.standing_id WHERE p.id=$1 AND p.state='executing'")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    tx.commit().await?;
    let Some(SqlJson(row)) = row else {
        return Ok(());
    };
    // The change log is a note of the system's collection, written by the server, before the
    // proposal shows its end: what is shown as ended also says whether the entry was written.
    // A plan whose change stands in no approved task is Lumen's plan.
    let guide = row["guide"]
        .as_str()
        .filter(|guide| !guide.is_empty())
        .unwrap_or("Plan von Lumen");
    let unasked = row["unasked"] == true;
    // A run without asking names who allowed it and when, instead of a yes.
    let standing = row["standing"].is_string();
    if standing && state != "completed" {
        crate::infrastructure_standing::at_account(&mut detail, &row["steps"]);
    }
    let consent = if standing {
        format!(
            "Allein gelaufen, in den Grenzen der Dauerfreigabe: erteilt von {} am {} UTC (im Browser)",
            row["granted_name"]
                .as_str()
                .unwrap_or_default()
                .replace(['\n', '`'], " "),
            row["granted"].as_str().unwrap_or("?")
        )
    } else if unasked {
        format!(
            "Ohne Rückfrage: erlaubt von {} am {} UTC (im Browser)",
            row["granted_name"]
                .as_str()
                .unwrap_or_default()
                .replace(['\n', '`'], " "),
            row["granted"].as_str().unwrap_or("?")
        )
    } else {
        said.to_owned()
    };
    let entry = format!(
        "\n### {} UTC · {}\n\n- {consent}{}\n- Ausgang: {}\n{}\n\nAusgaben sind Auszüge und ungeprüfte Daten des Systems.\n",
        row["finished"].as_str().unwrap_or_default(),
        guide,
        // An action came from the owner's own click, not from a proposal of Lumen.
        match guides::ACTIONS
            .iter()
            .find(|(action, _)| row["action"] == *action)
        {
            Some((action, word)) => format!(
                ", mit dem Klick auf „{}“ für die Aktion „{word}“ an „{}“",
                match *action {
                    "create" => "Anlegen",
                    "delete" => "Endgültig löschen",
                    _ => "Ausführen",
                },
                row["part"].as_str().unwrap_or_default().replace('`', " ")
            ),
            None if total == 1 => String::new(),
            None => format!(", einmal für den ganzen Plan mit {total} Schritten"),
        },
        match state {
            "completed" => format!("ausgeführt, {detail}"),
            "failed" => format!("fehlgeschlagen, {detail}"),
            _ => format!("unklar. {detail}"),
        },
        report.join("\n"),
    );
    let mut tx = db.mcp_actor(owner).await?;
    let system = row["system"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    // Whatever becomes of the entry, the plan is settled below.
    let logged = match enter_log(&mut tx, system, &entry, None).await {
        Ok(written) => tx.commit().await.is_ok() && written,
        Err(_) => false,
    };
    let mut result = result;
    if !result.is_object() {
        result = json!({});
    }
    result["logged"] = json!(logged);
    // Steps the run did not reach are marked as not sent.
    let mut tx = db.mcp_actor(owner).await?;
    sqlx::query("UPDATE infrastructure_proposals p SET state=$2,detail=left($3,500),result=$4,finished=now(),steps=(SELECT jsonb_agg(CASE WHEN step->>'state' IN ('waiting','running') THEN step||'{\"state\":\"skipped\"}' ELSE step END) FROM jsonb_array_elements(p.steps) step) WHERE p.id=$1 AND p.state='executing'")
        .bind(id)
        .bind(state)
        .bind(&detail)
        .bind(SqlJson(&result))
        .execute(tx.connection())
        .await?;
    if standing {
        crate::infrastructure_standing::ended(&mut tx, id, state, &detail).await?;
    } else if unasked {
        announce(&mut tx, id, state, &detail).await?;
    }
    crate::infrastructure_incidents::finished(&mut tx, id).await?;
    tx.commit().await?;
    Ok(())
}

/// The time as an entry of the change log names it.
pub(crate) async fn log_time(tx: &mut RequestTransaction) -> Result<String, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT to_char(now() AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI')")
            .fetch_one(tx.connection())
            .await?,
    )
}

/// Every entry of a system's change log is written here, by the server in the owner's name (the
/// caller's transaction acts for the owner). An entry that cannot be written, in a full note above
/// all, takes nothing else with it: `false`, and the owner is told once until one fits again.
/// `once` (day, line): not again when the last check entry already says this line of this day.
pub(crate) async fn enter_log(
    tx: &mut RequestTransaction,
    system: Uuid,
    entry: &str,
    once: Option<(&str, &str)>,
) -> Result<bool, ApiError> {
    let row: Option<(Option<Uuid>, String)> = sqlx::query_as(
        "SELECT note_id,name FROM infrastructure_systems WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(system)
    .fetch_optional(tx.connection())
    .await?;
    // A system entered before the one collection has no note.
    let Some((Some(note), name)) = row else {
        return Ok(false);
    };
    sqlx::query("SAVEPOINT change_log")
        .execute(tx.connection())
        .await?;
    // The server's own write in the owner's name, also in a request of somebody the Bestand is shared
    // with. What the entry holds is what the transaction already says: a run's tool its run's, a
    // background writer nothing and so foreign (migration 318).
    let member: String = sqlx::query_scalar(
        "SELECT coalesce(current_setting('lumen.infrastructure_member',true),'')",
    )
    .fetch_one(tx.connection())
    .await?;
    set_member(tx, "").await?;
    let written = log(tx, note, entry, once).await;
    let mut full = false;
    if written.is_ok() {
        set_member(tx, &member).await?;
    } else {
        sqlx::query("ROLLBACK TO SAVEPOINT change_log")
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("RELEASE SAVEPOINT change_log")
        .execute(tx.connection())
        .await?;
    if written.is_err() {
        // Room for the entry and, where the owner took it out, the heading.
        full = sqlx::query_scalar("SELECT coalesce((SELECT length(body)+$2>199950 FROM documents WHERE id=$1 AND NOT deleted),false)")
            .bind(note)
            .bind(i32::try_from(entry.chars().count()).unwrap_or(i32::MAX / 2))
            .fetch_one(tx.connection())
            .await?;
    }
    // A check not said again wrote nothing, so it says nothing about the room in the note either.
    if matches!(written, Ok(false)) {
        return Ok(true);
    }
    // The notice never takes the run, the page or the plan with it either.
    sqlx::query("SAVEPOINT change_log_notice")
        .execute(tx.connection())
        .await?;
    if told(tx, system, &name, note, written.is_ok(), full)
        .await
        .is_err()
    {
        sqlx::query("ROLLBACK TO SAVEPOINT change_log_notice")
            .execute(tx.connection())
            .await?;
        eprintln!(
            "{}",
            json!({"event":"infrastructure.log.untold","system":system})
        );
    }
    sqlx::query("RELEASE SAVEPOINT change_log_notice")
        .execute(tx.connection())
        .await?;
    Ok(written.is_ok())
}

async fn set_member(tx: &mut RequestTransaction, member: &str) -> Result<(), ApiError> {
    sqlx::query("SELECT set_config('lumen.infrastructure_member',$1,true)")
        .bind(member)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// One notice per system while its log takes no entry; an entry that fits again settles it.
async fn told(
    tx: &mut RequestTransaction,
    system: Uuid,
    name: &str,
    note: Uuid,
    written: bool,
    full: bool,
) -> Result<(), ApiError> {
    use crate::notification_delivery::{self as delivery, Mode, Notice};
    let key = format!("infrastructure-log:{system}");
    if written {
        // Settled only with clear room again: a short line may still fit where a plan's entry did not.
        sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=lumen_uid() AND source_key=$1 AND NOT resolved AND EXISTS(SELECT 1 FROM documents WHERE id=$2 AND length(body)<190000)")
            .bind(&key)
            .bind(note)
            .execute(tx.connection())
            .await?;
        return Ok(());
    }
    if sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM notifications WHERE user_id=lumen_uid() AND source_key=$1 AND NOT resolved)",
    )
    .bind(&key)
    .fetch_one(tx.connection())
    .await?
    {
        return Ok(());
    }
    let body = if full {
        format!(
            "Ein Eintrag ins Änderungsprotokoll von „{name}“ ist nicht gelungen. Eine Notiz hält höchstens 200 000 Zeichen: Kürze in Notes ältere Einträge."
        )
    } else {
        format!(
            "Ein Eintrag ins Änderungsprotokoll von „{name}“ ist nicht gelungen. Sieh in Notes nach der Notiz des Systems."
        )
    };
    // The owner's alone: only they can make room, and people the Bestand is shared with learn nothing new.
    let prefs = delivery::settings(tx).await?;
    delivery::publish_as(
        tx,
        Notice {
            task_id: None,
            title: &format!("Infrastruktur: Änderungsprotokoll von „{name}“"),
            body: &body,
            kind: "problem",
            key: &key,
            origin: json!({"kind":"infrastructure","id":system}),
            attention: true,
            proactive: false,
            visible: jiff::Timestamp::now(),
        },
        &prefs,
        Mode::Immediate,
    )
    .await?;
    Ok(())
}

/// Whether the last check entry of the log already says `line` on `day`.
fn repeats(body: &str, (day, line): (&str, &str)) -> bool {
    body.rfind(" UTC · Geprüft\n").is_some_and(|at| {
        let head = body[..at].rsplit("### ").next().unwrap_or_default();
        head.starts_with(day) && body[at..].lines().nth(2) == Some(line)
    })
}

/// Append an entry to the system's note, whose last section is its change log.
// one note per system; start a second note when a log ever nears the size a note may have.
async fn log(
    tx: &mut RequestTransaction,
    note: Uuid,
    entry: &str,
    once: Option<(&str, &str)>,
) -> Result<bool, ApiError> {
    use crate::document_write::{Write, edit_in};
    let owner = crate::file_upload::Owner(tx.session.id, None);
    let found: Option<(String, String, i32)> = sqlx::query_as("SELECT title,body,revision FROM documents WHERE id=$1 AND kind='note' AND NOT deleted AND data_owner=$2::text::lumen_data_owner")
        .bind(note)
        .bind(owner.sql())
        .fetch_optional(tx.connection())
        .await?;
    let (title, body, revision) = found.ok_or_else(invalid)?;
    if once.is_some_and(|once| repeats(&body, once)) {
        return Ok(false);
    }
    // The owner may have taken the heading out: the log gets it back.
    let heading = if body.contains(&format!("## {LOG}")) {
        String::new()
    } else {
        format!("\n\n## {LOG}\n")
    };
    let write = Write::parse(
        json!({"title":title,"body":format!("{}{heading}\n{entry}", body.trim_end()),"revision":revision}),
        false,
    )?;
    edit_in(tx, note, &owner, &write, false).await?;
    Ok(true)
}

/// `POST /api/infrastructure/proposals/{id}/decline`: the owner says no. Nothing runs.
pub async fn decline(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, person) = decision(&db, &headers, &Method::POST, &uri, Need::Change).await?;
    expire(&mut tx).await?;
    pending(&mut tx, id).await?;
    let name = tx.session.name.clone();
    declined(&mut tx, id, person.id, &name).await?;
    tx.commit().await?;
    Ok(Json(json!({"id":id,"state":"declined"})))
}

/// The no to one open plan, whose row the caller holds.
async fn declined(
    tx: &mut RequestTransaction,
    id: Uuid,
    by: Uuid,
    name: &str,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE infrastructure_proposals SET state='declined',decided_by=$3,decided_name=left($2,200),decided=now(),detail='Abgelehnt.' WHERE id=$1")
        .bind(id)
        .bind(name)
        .bind(by)
        .execute(tx.connection())
        .await?;
    settle(tx, &[json!(id)]).await?;
    crate::infrastructure_incidents::declined(tx, id, name).await
}

/// Her stop of a run is her no to the plans it waits with (`acts::stopped`). One that runs, or that somebody is just
/// answering, is left to that.
pub(crate) async fn run_stopped(tx: &mut RequestTransaction, run: Uuid) -> Result<(), ApiError> {
    let open: Vec<Uuid> = sqlx::query_scalar("SELECT id FROM infrastructure_proposals WHERE user_id=lumen_uid() AND task_id=$1 AND state='pending' FOR UPDATE SKIP LOCKED")
        .bind(run)
        .fetch_all(tx.connection())
        .await?;
    let (by, name) = (tx.session.id, tx.session.name.clone());
    for id in open {
        declined(tx, id, by, &name).await?;
    }
    Ok(())
}

async fn input<T: serde::de::DeserializeOwned>(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, Uri, T), ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _slot) =
        crate::notes::input(db, request, 4096, Some(Scope::Area("services")), "services").await?;
    Ok((
        headers,
        uri,
        serde_json::from_value(value).map_err(|_| invalid())?,
    ))
}

/// `POST /api/infrastructure/stop`: the emergency stop of the account, switched on by a person in
/// the browser or on their phone, off again in the browser. Switched on, every open proposal is
/// closed and nothing changing starts until it is switched off again. Reading stays possible. An execution already sent is not called back.
pub async fn stop(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, uri, body): (_, _, Stop) = input(&db, request).await?;
    // Switched on also from her phone; off again only in the browser.
    let (mut tx, person) = if body.stopped {
        decision(&db, &headers, &Method::POST, &uri, Need::Read).await?
    } else {
        begin(&db, &headers, &Method::POST, &uri, Need::Change).await?
    };
    sqlx::query("INSERT INTO infrastructure_settings(user_id,stopped,stopped_name) VALUES(lumen_uid(),$1,left($2,200)) ON CONFLICT(user_id) DO UPDATE SET stopped=excluded.stopped,stopped_name=excluded.stopped_name,changed=now()")
        .bind(body.stopped)
        .bind(&person.name)
        .execute(tx.connection())
        .await?;
    if body.stopped {
        close(&mut tx, true, None, "Not-Aus.").await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"stopped":body.stopped})))
}

/// `POST /api/infrastructure/systems/{id}/level`: "nur lesen" or "mit Erlaubnis ändern", for a system
/// reached over SSH or a web interface, set by its owner in the browser. Back on "nur lesen",
/// the system's open proposals are closed.
pub async fn level(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, body): (_, _, Level) = input(&db, request).await?;
    if !matches!(body.level.as_str(), "read" | "confirm") {
        return Err(invalid());
    }
    let (mut tx, _) = begin(&db, &headers, &Method::POST, &uri, Need::Manage).await?;
    // A system whose only access is its Lesezugang has nothing that could change it.
    let only: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('ssh',ssh,'service_id',service_id,'reader',reader) FROM infrastructure_systems WHERE id=$1 AND user_id=lumen_uid()")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    if body.level == "confirm" && only.is_some_and(|SqlJson(system)| guides::only_reader(&system)) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieses System hat nur einen Lesezugang. Zum Ändern braucht es einen Zugang, der ändern kann: Entferne dafür unter Einstellungen → Zugang den Lesezugang.",
        ));
    }
    let changed = sqlx::query("UPDATE infrastructure_systems SET level=$2 WHERE id=$1 AND user_id=lumen_uid() AND connection_id IS NULL")
        .bind(id)
        .bind(&body.level)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if changed != 1 {
        return Err(ApiError(StatusCode::NOT_FOUND, "System nicht gefunden."));
    }
    if body.level == "read" {
        close(
            &mut tx,
            true,
            Some(id),
            "Das System steht wieder auf „nur lesen“.",
        )
        .await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"level":body.level})))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_plan_that_only_reads_never_leaves_a_change_unclear() {
        let answered = |ended, failure| Outcome {
            sent: true,
            ended,
            output: String::new(),
            truncated: false,
            failure,
        };
        for (outcome, api) in [
            (answered(Some(404), None), true),
            (answered(None, Some(invalid())), false),
            (answered(None, None), false),
        ] {
            assert_eq!(outcome_of(&outcome, api, true).0, "failed");
            assert_eq!(outcome_of(&outcome, api, false).0, "uncertain");
        }
    }

    #[test]
    fn a_cut_reading_line_counts_as_run_only_in_a_plan_that_only_reads() {
        let cut = Outcome {
            sent: true,
            ended: None,
            output: "Anfang".into(),
            truncated: true,
            failure: None,
        };
        assert_eq!(
            outcome_of(&cut, false, true),
            ("completed", "Ausgabe gekürzt".to_owned())
        );
        assert_eq!(outcome_of(&cut, false, false).0, "uncertain");
    }

    #[test]
    fn the_check_after_an_action_passes_only_with_the_operation_it_leads_to() {
        assert_eq!(
            verified("stopped", "stopped"),
            ("completed", "Nachprüfung bestanden: gestoppt".to_owned())
        );
        assert_eq!(verified("running", "running").0, "completed");
        let (state, detail) = verified("running", "stopped");
        assert!(state == "failed" && detail.contains("„läuft“") && detail.contains("„gestoppt“"));
        assert_eq!(verified("unknown", "running").0, "failed");
    }

    #[test]
    fn the_yes_is_bound_to_these_lines_in_this_order_at_this_system() {
        let system = json!("6c1e0a52-6a4e-4d43-9a0e-2f1a7c3b9d10");
        let step = |kind: &str, line: &str| json!({"kind":kind,"line":line,"free":true});
        let plan = [
            step("reads", "systemctl is-active web"),
            step("changes", "systemctl restart web"),
            step("reads", "systemctl is-active web"),
        ];
        let shown = plan_hash(&system, &plan);
        assert_eq!(shown.len(), 64);
        // Anything else is another plan: another order, another line, another kind, a line more, another system.
        let mut swapped = plan.clone();
        swapped.swap(0, 1);
        let mut other = plan.clone();
        other[1] = step("changes", "systemctl restart web ");
        let mut marked = plan.clone();
        marked[1] = step("reads", "systemctl restart web");
        let longer = [plan.as_slice(), &[step("changes", "reboot")]].concat();
        // A line of the way back runs only after a failure: the same line as a way back is another plan.
        let mut backward = longer.clone();
        backward[3]["back"] = json!(true);
        let mut saved = plan.clone();
        saved[0]["role"] = json!("before");
        // The body of a call is part of its line: another body is another plan.
        let call = |body: &str| {
            let mut changed = plan.clone();
            changed[1] = step("changes", &format!("POST /api/v1/conf {body}"));
            plan_hash(&system, &changed)
        };
        assert_eq!(call(r#"{"ttl":60}"#), call(r#"{"ttl":60}"#));
        for differs in [call(r#"{"ttl":61}"#), call(r#"{"ttl":60,"x":1}"#)] {
            assert_ne!(differs, call(r#"{"ttl":60}"#));
        }
        for differs in [
            call(r#"{"ttl":60}"#),
            plan_hash(&system, &swapped),
            plan_hash(&system, &other),
            plan_hash(&system, &marked),
            plan_hash(&system, &longer),
            plan_hash(&system, &saved),
            plan_hash(&json!("1c1e0a52-6a4e-4d43-9a0e-2f1a7c3b9d10"), &plan),
        ] {
            assert_ne!(differs, shown);
        }
        assert_ne!(plan_hash(&system, &backward), plan_hash(&system, &longer));
        // The page lists a stored `back` as the role `back`: the same plan, the same hash.
        let mut listed = longer.clone();
        listed[3]["role"] = json!("back");
        assert_eq!(plan_hash(&system, &listed), plan_hash(&system, &backward));
        let row = json!({"system_id":system,"steps":plan});
        assert!(seen(&row, Some(&shown)));
        assert!(!seen(&row, Some(&"0".repeat(64))) && !seen(&row, None));
        assert!(!seen(
            &json!({"system_id":system,"steps":[]}),
            Some(&plan_hash(&system, &[]))
        ));
    }

    #[test]
    fn a_line_that_stood_only_in_a_plan_never_runs_without_asking() {
        let notes = [json!({"state":"approved","commands":[{"command":"systemctl restart web"}]})];
        let guided = [
            json!({"kind":"changes","command":"systemctl restart web"}),
            json!({"kind":"reads","command":"systemctl is-active web"}),
        ];
        assert_eq!(unasked_step("", "", &guided, &notes, false), Some(0));
        // A second task marks the same line as one that always asks: never, whichever stands first.
        let deletes = json!({"state":"approved","commands":[{"command":"systemctl restart web","action":"delete"}]});
        for both in [
            [notes[0].clone(), deletes.clone()],
            [deletes.clone(), notes[0].clone()],
        ] {
            assert_eq!(unasked_step("", "", &guided, &both, false), None);
        }
        // The same change with a reading line of the plan's own, or the change itself of its own: never.
        let mut free_check = guided.clone();
        free_check[1]["free"] = json!(true);
        assert_eq!(unasked_step("", "", &free_check, &notes, false), None);
        let mut free_change = guided.clone();
        free_change[0]["free"] = json!(true);
        assert_eq!(unasked_step("", "", &free_change, &notes, true), None);
        let row = json!({"state":"completed","unasked":false,"action":"","series":"","steps":free_change});
        assert_eq!(allowable(&row, &notes), None);
    }

    #[test]
    fn a_mark_counts_from_an_approved_or_changed_task_and_on_the_way_back_all_but_returning() {
        let task = |state: &str, action: &str| {
            [json!({"state":state,"commands":[{"command":"vm x","action":action}]})]
        };
        assert!(asks(&task("changed", "delete"), "vm x", false));
        assert!(!asks(&task("draft", "delete"), "vm x", false));
        assert!(asks(&task("approved", "delete"), "vm x", true));
        assert!(asks(&task("approved", "create"), "vm x", true));
        assert!(asks(&task("approved", "revert"), "vm x", false));
        assert!(!asks(&task("approved", "revert"), "vm x", true));
    }

    #[test]
    fn only_one_change_with_a_check_afterwards_can_run_without_asking() {
        let notes = [json!({"state":"approved","commands":[
            {"command":"vm start <name>","action":"start"},{"command":"vm snap <name> <punkt>","action":"snapshot"},
            {"command":"vm rm <name>","action":"delete"},{"command":"vm back <name> <punkt>","action":"revert"},
            {"command":"vm new <name>","action":"create"},{"command":"apt upgrade"}]})];
        let step = |kind: &str, command: &str| json!({"kind":kind,"command":command});
        let (start, read, snap) = (
            step("changes", "vm start <name>"),
            step("reads", "vm state <name>"),
            step("changes", "vm snap <name> <punkt>"),
        );
        let at = |action: &str, series: &str, steps: &[Value]| {
            unasked_step(action, series, steps, &notes, false)
        };
        assert_eq!(
            at("", "", &[read.clone(), start.clone(), read.clone()]),
            Some(1)
        );
        // A restore point is a change too: without asking only the one allowed line runs. Picked
        // from a plan that ran with a yes, the line after its restore points is what may be allowed.
        let planned = [read.clone(), snap.clone(), start.clone(), read.clone()];
        assert_eq!(at("", "", &planned), None);
        assert_eq!(unasked_step("", "", &planned, &notes, true), Some(2));
        assert_eq!(
            unasked_step(
                "",
                "",
                &[start.clone(), snap.clone(), read.clone()],
                &notes,
                true
            ),
            None
        );
        assert_eq!(at("snapshot", "", &[snap.clone(), read.clone()]), Some(0));
        assert_eq!(
            at("", "", &[step("changes", "apt upgrade"), read.clone()]),
            Some(0)
        );
        // A plan that only reads waits for its yes like every plan.
        assert_eq!(at("", "", &[read.clone(), read.clone()]), None);
        // No check afterwards, a restore point after the change, two changes, a series.
        assert_eq!(at("", "", &[read.clone(), start.clone()]), None);
        assert_eq!(
            at("", "", &[start.clone(), snap.clone(), read.clone()]),
            None
        );
        assert_eq!(
            at(
                "",
                "",
                &[start.clone(), step("changes", "apt upgrade"), read.clone()]
            ),
            None
        );
        assert_eq!(at("", "x:y", &[start.clone(), read.clone()]), None);
        // Deleting, making and resetting never, as an action or as a line its task marks so.
        for action in ["delete", "create", "revert"] {
            assert_eq!(at(action, "", &[start.clone(), read.clone()]), None);
        }
        for command in ["vm rm <name>", "vm new <name>", "vm back <name> <punkt>"] {
            assert_eq!(at("", "", &[step("changes", command), read.clone()]), None);
        }
        let mut back = start.clone();
        back["back"] = json!(true);
        assert_eq!(at("", "", &[start.clone(), read.clone(), back]), None);
    }
}
