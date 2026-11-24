//! Infrastructure, changing a system. Lumen can only propose: one line that an approved guide of
//! the system marks as changing, with its checked values and a reason. Nothing runs until a
//! person says yes in the browser, and that yes is the execution of exactly this proposal: bound
//! to the system, the approved content of the guide, the line and its values, once, before it
//! expires. Every check of the proposal is made again at the yes. The server, not the model,
//! tells the owner that a proposal waits and writes the change log into the system's notes.
//!
//! A proposal is one changing line or a plan: up to twelve lines of approved guides in the order
//! they run, reading ones for the checks before and after. One yes holds for the whole plan. The
//! server sends the steps one after the other, asks the guard again before each, and ends the run
//! at the first step that does not end well; what follows is not sent.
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
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    infrastructure_guides::{self as guides, Outcome, Reach},
    notification_delivery::{self, Notice},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// A changing command over SSH gets ten minutes: a package update or a service restart takes
/// minutes, and work that takes longer belongs into a maintenance window, which this step does
/// not have. A call keeps the service broker's own 15 seconds.
const SECONDS: u64 = 600;
/// What of an output is kept with the proposal and written into the change log, in characters.
const EXCERPT: usize = 4000;
const LOG: &str = "Änderungsprotokoll";

const fn refused(text: &'static str) -> ApiError {
    ApiError(StatusCode::FORBIDDEN, text)
}
const OUTSIDE: ApiError =
    refused("Dieses Werkzeug gibt es nur in Aufträgen der Infrastruktur-App.");
const READ_ONLY: ApiError = refused(
    "Leitplanke Infrastruktur: Dieses System steht auf „nur lesen“. Ändern erlaubt nur der Besitzer, in der Infrastruktur-App. Nichts wurde vorgeschlagen oder ausgeführt.",
);
const STOPPED: ApiError = refused(
    "Leitplanke Infrastruktur: Der Not-Aus ist an. Solange er an ist, wird nichts Änderndes vorgeschlagen oder ausgeführt.",
);
const CROWDED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Für dieses System warten schon fünf Vorschläge auf den Besitzer. Warte auf seine Entscheidung.",
);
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
    "Leitplanke Infrastruktur: Ein Plan braucht mindestens eine ändernde Zeile. Lesende Zeilen führst du mit lumen_infrastructure_run aus. Nichts wurde vorgeschlagen.",
);
const SEEN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Zeile ist nicht mehr die, die du gesehen hast: Aufgabe oder Baustein wurden inzwischen geändert. Nichts wurde ausgeführt. Sieh sie dir noch einmal an.",
);
const NO_ACTION: ApiError = refused(
    "Leitplanke Infrastruktur: Für diese Aktion an dieser Art von Baustein steht keine Zeile in einer freigegebenen Aufgabe „Steuern“ des Systems, oder ihr fehlt die Zeile „Betrieb lesen“. Nichts wurde ausgeführt.",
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
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Propose {
    system_id: Uuid,
    /// One changing line, or …
    #[serde(default)]
    command: String,
    #[serde(default)]
    values: Map<String, Value>,
    /// … a plan: lines in the order they run.
    #[serde(default)]
    steps: Vec<Line>,
    /// The same short key for the plans of several systems that are to run one after the other
    /// after one yes.
    #[serde(default)]
    series: String,
    reason: String,
}

/// A step of a proposal as the guard found it at the yes.
struct Checked {
    resolved: guides::Resolved,
    reads: bool,
    command: String,
    values: Map<String, Value>,
    /// The check after an action: this step reads whether the part runs.
    verify: Option<Verify>,
}

/// What the line „Betrieb lesen“ must show after an action: the part, the two texts its task
/// gives for running and stopped, and which of the two the action leads to.
struct Verify {
    part: Uuid,
    running: String,
    stopped: String,
    expected: String,
}

/// `POST /api/infrastructure/actions`: an action at a part of the inventory.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Act {
    object_id: Uuid,
    action: String,
    /// The line and the content the owner saw. Without them the answer only shows what would
    /// run; with them the request is the yes for exactly that.
    #[serde(default)]
    line: String,
    #[serde(default)]
    hash: String,
}

fn operation_word(operation: &str) -> &'static str {
    match operation {
        "running" => "läuft",
        "stopped" => "gestoppt",
        _ => "unbekannt",
    }
}

/// How the check after an action ended: the operation read is the one the action leads to, or not.
fn verified(read: &str, expected: &str) -> (&'static str, String) {
    if read == expected {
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

/// What time did on its own: an open proposal past its time has expired, and an execution that
/// did not report back within twelve minutes (two more than a command may take; the API was
/// restarted) is of unknown outcome. Called before proposals are shown or decided.
pub(crate) async fn expire(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    close(tx, false, None, "Nicht rechtzeitig entschieden.").await?;
    sqlx::query("UPDATE infrastructure_proposals SET state='uncertain',finished=now(),detail='Die Ausführung hat sich nicht zurückgemeldet. Ob der Befehl lief, ist unklar: Prüfe das System.' WHERE user_id=lumen_uid() AND state='executing' AND started<now()-interval '12 minutes'")
        .execute(tx.connection())
        .await?;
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

/// The proposals of the caller, newest first: the open ones and what became of the others. The
/// line and the reason are shown as the data they are. No output beyond the kept excerpt. Reads
/// only: a proposal past its time counts as expired here even before `expire` wrote it down.
pub(crate) async fn list(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'system_id',system_id,'guide',guide,'command',command,'values',values,'line',line,'steps',(SELECT coalesce(jsonb_agg(jsonb_build_object('kind',s.step->'kind','line',s.step->'line','guide',s.step->'guide','state',s.step->'state','detail',s.step->'detail','output',left(s.step->>'output',600)) ORDER BY s.position),'[]'::jsonb) FROM jsonb_array_elements(steps) WITH ORDINALITY AS s(step,position)),'reason',reason,'action',action,'object_id',object_id,'part',(SELECT o.name FROM infrastructure_objects o WHERE o.id=object_id),'series',series,'queued',state='executing' AND started IS NULL,'state',CASE WHEN state='pending' AND expires<=clock_timestamp() THEN 'expired' ELSE state END,'detail',detail,'decided_name',decided_name,'decided',decided,'finished',finished,'result',result,'created',created,'expires',expires) FROM infrastructure_proposals WHERE user_id=lumen_uid() ORDER BY created DESC,id LIMIT 40")
        .fetch_all(tx.connection())
        .await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

/// `lumen_infrastructure_propose`: Lumen proposes one changing line of an approved guide. The
/// same checks as for reading, for a line the guide marks as changing; the system must stand on
/// "mit Ja ändern" and the emergency stop must be off. Nothing is executed. The owner is told by
/// a notice of the server.
pub(crate) async fn propose(
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    let task = call.task_id().ok_or(OUTSIDE)?;
    let id = operation.ok_or_else(invalid)?;
    let body: Propose = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let reason = body.reason.trim();
    if !(1..=1000).contains(&reason.chars().count())
        || reason.chars().any(|c| c.is_control() && c != '\n')
    {
        return Err(invalid());
    }
    let tx = &mut call.request;
    if !crate::infrastructure::run(tx, task).await? {
        return Err(OUTSIDE);
    }
    expire(tx).await?;
    // One line as before, or a plan; never both, and a plan has at most twelve steps.
    let single = !body.command.is_empty();
    if single != body.steps.is_empty()
        || body.steps.len() > 12
        || !single && !body.values.is_empty()
        || body.series.len() > 40
        || !body
            .series
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
    {
        return Err(invalid());
    }
    // A series belongs to the task that proposes it.
    let series = if body.series.is_empty() {
        String::new()
    } else {
        format!("{task}:{}", body.series)
    };
    let asked = if single {
        vec![Line {
            command: body.command.clone(),
            values: body.values.clone(),
        }]
    } else {
        body.steps
    };
    let mut steps = Vec::new();
    let mut changing = None;
    for line in &asked {
        // A single line must be a changing one; in a plan each line is taken as its guide marks it.
        let (resolved, reads) = if single {
            let resolved =
                guides::resolve(tx, body.system_id, &line.command, &line.values, false).await?;
            (resolved, false)
        } else {
            guides::resolve_step(tx, body.system_id, &line.command, &line.values).await?
        };
        if resolved.level != "confirm" {
            return Err(READ_ONLY);
        }
        steps.push(json!({"kind":if reads { "reads" } else { "changes" },"command":line.command,"values":line.values,
            "line":resolved.line,"guide":resolved.guide,"note_id":resolved.note,"hash":resolved.hash,"state":"waiting"}));
        if !reads && changing.is_none() {
            changing = Some((resolved, line));
        }
    }
    let (resolved, first) = changing.ok_or(NO_CHANGE)?;
    if stopped(tx).await? {
        return Err(STOPPED);
    }
    // The target is asked now and again at the yes: a proposal for an unreachable system is none.
    guides::reach(tx, &resolved, false).await?;
    let open: i64 = sqlx::query_scalar("SELECT count(*) FROM infrastructure_proposals WHERE system_id=$1 AND user_id=lumen_uid() AND state='pending' AND id<>$2")
        .bind(body.system_id)
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    if open >= 5 {
        return Err(CROWDED);
    }
    if !series.is_empty() {
        let twice: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_proposals WHERE user_id=lumen_uid() AND series=$1 AND system_id=$2 AND state='pending' AND id<>$3)")
            .bind(&series)
            .bind(body.system_id)
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
        if twice {
            return Err(TWICE);
        }
    }
    let lines: Vec<Value> = steps.iter().map(|step| step["line"].clone()).collect();
    let created = sqlx::query("INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,values,line,reason,steps,series) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) ON CONFLICT(id) DO NOTHING")
        .bind(id)
        .bind(body.system_id)
        .bind(task)
        .bind(resolved.note)
        .bind(&resolved.hash)
        .bind(&resolved.guide)
        .bind(&first.command)
        .bind(SqlJson(&first.values))
        .bind(&resolved.line)
        .bind(reason)
        .bind(SqlJson(&steps))
        .bind(&series)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if created == 1 {
        // Said by the server in fixed words; the model's reason is shown only in the app.
        let prefs = notification_delivery::settings(tx).await?;
        notification_delivery::publish(
            tx,
            Notice {
                task_id: Some(task),
                title: "Infrastruktur: Eine Änderung wartet auf dein Ja",
                body: "Lumen schlägt einen ändernden Befehl aus einer freigegebenen Aufgabe vor. Öffne die Infrastruktur-App, sieh dir den genauen Befehl an und entscheide. Bis dahin wird nichts ausgeführt; der Vorschlag verfällt nach 15 Minuten.",
                kind: "decision",
                key: &key(&json!(id)),
                origin: json!({"kind":"infrastructure","id":id}),
                attention: true,
                proactive: false,
                visible: jiff::Timestamp::now(),
            },
            &prefs,
        )
        .await?;
    }
    Ok(
        json!({"id":id,"status":"proposed","executed":false,"system":resolved.name,"guide":resolved.guide,"command":resolved.line,"steps":lines,"expires_in_minutes":15,
            "note":"Nothing was executed. Only the user can say yes, in the app, for exactly this line. lumen_infrastructure_read shows what became of the proposal; never say the change was made unless its state there is completed."}),
    )
}

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("services")).await?)
}

async fn pending(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('valid',p.expires>clock_timestamp()) FROM infrastructure_proposals p WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let SqlJson(row) = row.ok_or(ApiError(StatusCode::NOT_FOUND, "Vorschlag nicht gefunden."))?;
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
        let reads = step["kind"] == "reads";
        let resolved = guides::resolve(tx, system, command, values, reads).await?;
        if resolved.level != "confirm" {
            return Err(READ_ONLY);
        }
        if json!(resolved.note) != step["note_id"]
            || json!(resolved.hash) != step["hash"]
            || json!(resolved.line) != step["line"]
        {
            return Err(MOVED);
        }
        // The check after an action belongs to the part the proposal names.
        let text = |name: &str| step["verify"][name].as_str().map(str::to_owned);
        let verify = row["object_id"]
            .as_str()
            .and_then(|id| id.parse().ok())
            .zip(text("running"))
            .zip(text("stopped").zip(text("expected")))
            .map(|((part, running), (stopped, expected))| Verify {
                part,
                running,
                stopped,
                expected,
            });
        checked.push(Checked {
            resolved,
            reads,
            command: command.to_owned(),
            values: values.clone(),
            verify,
        });
    }
    // What the proposal shows as its line is the first changing step, word for word.
    let shown = steps
        .iter()
        .find(|step| step["kind"] == "changes")
        .ok_or_else(invalid)?;
    if ["command", "values", "line", "note_id", "hash"]
        .iter()
        .any(|field| row[*field] != shown[*field])
    {
        return Err(MOVED);
    }
    let reach = guides::reach(tx, &checked[0].resolved, true).await?;
    Ok((checked, reach))
}

/// `POST /api/infrastructure/proposals/{id}/approve`: the owner's yes, in the browser, for this
/// one proposal. If anything it rests on no longer holds, the proposal is closed and nothing
/// runs. Otherwise it is taken once (`executing`) and sent; the answer does not wait for the
/// system, the page shows the outcome when it is there.
pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    guides::person(&tx)?;
    expire(&mut tx).await?;
    let row = pending(&mut tx, id).await?;
    let (steps, reach) = match recheck(&mut tx, &row).await {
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
    take(db, tx, id, system, steps, reach).await
}

/// The yes is given and every check held: the proposal is taken once (`executing`) and its steps
/// are sent. The answer does not wait for the system.
async fn take(
    db: Database,
    mut tx: RequestTransaction,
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
    let (owner, name) = (tx.session.id, tx.session.name.clone());
    sqlx::query("UPDATE infrastructure_proposals SET state='executing',decided_by=lumen_uid(),decided_name=left($2,200),decided=now(),started=now() WHERE id=$1")
        .bind(id)
        .bind(&name)
        .execute(tx.connection())
        .await?;
    settle(&mut tx, &[json!(id)]).await?;
    tx.commit().await?;
    // Taken once and committed: from here on the proposal can only end, never run again.
    tokio::spawn(async move {
        if let Err(error) = execute(&db, owner, system, id, &name, steps, reach, false).await {
            eprintln!(
                "{}",
                json!({"event":"infrastructure.change.unsettled","proposal":id,"status":error.0.as_u16()})
            );
        }
    });
    Ok(Json(json!({"id":id,"state":"executing"})))
}

/// `POST /api/infrastructure/actions`: the owner, in the browser, starts, stops or restarts a part
/// of the inventory. The line is the one the approved task „Steuern“ of the part's system gives
/// for this action and this kind of part; for `<name>` the server fills in the name the inventory
/// holds for this part of this system, nothing else. Without `line` the answer shows what would
/// run. With the line and the content the owner saw, the request is the yes: the proposal is made
/// from the click, checked like every yes and sent at once, followed by the line that reads the
/// operation. No model is asked on the way.
pub(crate) async fn act(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body): (_, Act) = input(&db, request).await?;
    let word = guides::ACTIONS[..3]
        .iter()
        .find(|(action, _)| *action == body.action)
        .ok_or_else(invalid)?
        .1;
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    guides::person(&tx)?;
    expire(&mut tx).await?;
    let part: Option<(Uuid, String, String)> = sqlx::query_as("SELECT system_id,kind,name FROM infrastructure_objects WHERE id=$1 AND user_id=lumen_uid()")
        .bind(body.object_id)
        .fetch_optional(tx.connection())
        .await?;
    let (system, kind, name) =
        part.ok_or(ApiError(StatusCode::NOT_FOUND, "Baustein nicht gefunden."))?;
    let notes = guides::notes(&mut tx, Some(system)).await?;
    let line = |action: &str| {
        guides::action_line(&notes, action, &kind)
            .and_then(|line| line["command"].as_str().map(|command| (line, command)))
    };
    let ((_, change), (check, read)) = line(&body.action).zip(line("status")).ok_or(NO_ACTION)?;
    // The only value: the name of this part, as the inventory holds it for this system.
    let mut values = Map::new();
    values.insert("name".into(), json!(name));
    let changed = guides::resolve(&mut tx, system, change, &values, false).await?;
    if changed.level != "confirm" {
        return Err(READ_ONLY);
    }
    let checked = guides::resolve(&mut tx, system, read, &values, true).await?;
    let expected = if body.action == "stop" {
        "stopped"
    } else {
        "running"
    };
    if body.line.is_empty() {
        guides::reach(&mut tx, &changed, true).await?;
        let approved = notes
            .iter()
            .find(|note| note["id"] == json!(changed.note))
            .map(|note| note["approved"].clone());
        return Ok(Json(
            json!({"object_id":body.object_id,"action":body.action,"name":name,"kind":kind,"system_id":system,"system":changed.name,
                "guide":changed.guide,"approved":approved,"line":changed.line,"check":checked.line,"hash":changed.hash,
                "expected":expected,"stopped":stopped(&mut tx).await?}),
        ));
    }
    if body.line != changed.line || body.hash != changed.hash {
        return Err(SEEN);
    }
    let step = |kind: &str, command: &str, resolved: &guides::Resolved| {
        json!({"kind":kind,"command":command,"values":values,"line":resolved.line,"guide":resolved.guide,
            "note_id":resolved.note,"hash":resolved.hash,"state":"waiting"})
    };
    let mut steps = vec![
        step("changes", change, &changed),
        step("reads", read, &checked),
    ];
    // The two texts may name the part the way the line does: `<name>` stands for its name there too.
    let shown = |text: &Value| text.as_str().map(|text| text.replace("<name>", &name));
    steps[1]["verify"] = json!({"running":shown(&check["running"]),"stopped":shown(&check["stopped"]),"expected":expected});
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO infrastructure_proposals(id,user_id,system_id,note_id,hash,guide,command,values,line,reason,steps,object_id,action) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)")
        .bind(id)
        .bind(system)
        .bind(changed.note)
        .bind(&changed.hash)
        .bind(&changed.guide)
        .bind(change)
        .bind(SqlJson(&values))
        .bind(&changed.line)
        .bind(format!("Dein Klick im Bestand: {word} an „{name}“."))
        .bind(SqlJson(&steps))
        .bind(body.object_id)
        .bind(&body.action)
        .execute(tx.connection())
        .await?;
    // From here on the click is a yes like any other: every check again, on the stored proposal.
    // A refusal leaves nothing behind: the transaction ends with it.
    let row = pending(&mut tx, id).await?;
    let (steps, reach) = recheck(&mut tx, &row).await?;
    take(db, tx, id, system, steps, reach).await
}

/// How one step ended: `completed`, `failed` (it ran and ended with an error, or surely nothing
/// was sent) or `uncertain`.
fn outcome_of(outcome: &Outcome, api: bool) -> (&'static str, String) {
    let done = match outcome.ended {
        Some(code) if api => (200..300).contains(&code),
        Some(code) => code == 0,
        None => false,
    };
    match (&outcome.failure, outcome.ended) {
        (None, Some(code)) if done && api => ("completed", format!("HTTP {code}")),
        (None, Some(code)) if done => ("completed", format!("beendet mit {code}")),
        // A call that did not answer with success may have changed something all the same.
        (None, Some(code)) if api => (
            "uncertain",
            format!("HTTP {code}. Ob etwas geändert wurde, ist unklar: Prüfe das System."),
        ),
        (None, Some(code)) => ("failed", format!("beendet mit {code}")),
        (Some(failure), _) if !outcome.sent => ("failed", failure.1.to_owned()),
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

/// The steps of an approved proposal, one after the other, over the way the yes settled. Before
/// each further step the guard is asked again: emergency stop, lock, level and the content of
/// the guide. The first step that does not end well ends the run; what follows is not sent.
#[allow(clippy::too_many_arguments)]
async fn execute(
    db: &Database,
    owner: Uuid,
    system: Uuid,
    id: Uuid,
    name: &str,
    steps: Vec<Checked>,
    reach: Reach,
    // In a run over several systems: a later plan, whose first step asks the guard again too.
    later: bool,
) -> Result<&'static str, ApiError> {
    let total = steps.len();
    let mut end = (
        "completed",
        if total == 1 {
            String::new()
        } else {
            format!("alle {total} Schritte ausgeführt")
        },
    );
    let (mut result, mut report) = (json!(null), Vec::new());
    // What the check after an action read; `None` until that step ran.
    let mut read = None;
    for (index, step) in steps.iter().enumerate() {
        let api = step.resolved.way == guides::Way::Api;
        let position = |detail: &str| {
            if total == 1 {
                detail.to_owned()
            } else {
                format!("Schritt {} von {total}: {detail}", index + 1)
            }
        };
        if index > 0 || later {
            let mut tx = db.mcp_actor(owner).await?;
            let still = if stopped(&mut tx).await? {
                Err(STOPPED)
            } else {
                match guides::resolve(&mut tx, system, &step.command, &step.values, step.reads)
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
                end = ("failed", position(error.1));
                break;
            }
        }
        mark(db, owner, id, index, json!({"state":"running"})).await?;
        let mut tries = 0;
        let outcome = loop {
            let outcome = guides::send(
                reach.clone(),
                owner,
                &step.resolved.line,
                if step.reads { 30 } else { SECONDS },
                !step.reads,
            )
            .await;
            let Some(verify) = step.verify.as_ref().filter(|_| outcome.failure.is_none()) else {
                break outcome;
            };
            // A part needs a moment to get where an action sends it: the line is read again
            // until it shows that.
            // twelve reads in a minute, the same for every system; a wait of its own
            // in the task when a system needs longer.
            let now = guides::operation(&outcome.output, &verify.running, &verify.stopped);
            tries += 1;
            read = Some(now);
            if now == verify.expected || tries == 12 {
                break outcome;
            }
            tokio::time::sleep(std::time::Duration::from_secs(5)).await;
        };
        // The check after an action is judged by what its output shows, not by how it ended:
        // a line that reads the operation may well end with an error for a stopped part.
        let (state, detail) = match (&step.verify, read) {
            (Some(verify), Some(now)) => verified(now, &verify.expected),
            _ => outcome_of(&outcome, api),
        };
        let excerpt: String = outcome.output.chars().take(EXCERPT / 2).collect();
        let truncated = outcome.truncated || excerpt.len() < outcome.output.len();
        mark(
            db,
            owner,
            id,
            index,
            json!({"state":state,"detail":detail,"output":excerpt,"truncated":truncated}),
        )
        .await?;
        result = json!({"ended":outcome.ended,"output":excerpt,"truncated":truncated});
        report.push(format!(
            "- Aufgabe: „{}“ · {}: `{}` · {} · {}",
            step.resolved.guide,
            if api { "Aufruf" } else { "Befehl" },
            step.resolved.line,
            if step.reads { "liest" } else { "ändert" },
            match state {
                "completed" => format!("ausgeführt, {detail}"),
                "failed" => format!("fehlgeschlagen, {detail}"),
                _ => format!("unklar. {detail}"),
            },
        ));
        if !excerpt.trim().is_empty() {
            report.push(format!(
                "\n```\n{}\n```\n",
                excerpt.replace("```", "'''").trim_end()
            ));
        }
        if state != "completed" {
            end = (state, position(&detail));
            break;
        }
        if total == 1 || step.verify.is_some() {
            end.1 = detail;
        }
    }
    // The part shows what the check read; an action whose check never ran leaves it unknown.
    if let Some(verify) = steps.iter().find_map(|step| step.verify.as_ref()) {
        let mut tx = db.mcp_actor(owner).await?;
        sqlx::query("UPDATE infrastructure_objects SET operation=$2 WHERE id=$1")
            .bind(verify.part)
            .bind(read.unwrap_or("unknown"))
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
    }
    let ended = end.0;
    finish(db, owner, id, name, end, result, total, report).await?;
    Ok(ended)
}

/// `POST /api/infrastructure/proposals/{id}/approve-series`: one yes for the plans Lumen proposed
/// as one run over several systems. Every open plan of the run is checked like a single one; if
/// the guard refuses one, nothing runs. Then the plans run one after the other in the order they
/// were proposed. A plan that does not end well ends the run: the following ones are not sent.
pub(crate) async fn approve_series(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    guides::person(&tx)?;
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
        match recheck(&mut tx, row).await {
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
    let ids: Vec<Uuid> = run.iter().map(|plan| plan.0).collect();
    let systems: Vec<Uuid> = run.iter().map(|plan| plan.1).collect();
    let running: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM infrastructure_proposals WHERE system_id=ANY($1) AND state='executing')")
        .bind(&systems)
        .fetch_one(tx.connection())
        .await?;
    if running {
        return Err(BUSY);
    }
    let (owner, name) = (tx.session.id, tx.session.name.clone());
    // All are taken at once; only the first has begun. The others wait for their turn.
    sqlx::query("UPDATE infrastructure_proposals SET state='executing',decided_by=lumen_uid(),decided_name=left($2,200),decided=now(),started=CASE WHEN id=$3 THEN now() END WHERE id=ANY($1)")
        .bind(&ids)
        .bind(&name)
        .bind(ids[0])
        .execute(tx.connection())
        .await?;
    let notices: Vec<Value> = ids.iter().map(|id| json!(id)).collect();
    settle(&mut tx, &notices).await?;
    tx.commit().await?;
    let plans = ids.len();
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
                execute(&db, owner, system, proposal, &name, steps, reach, index > 0).await
            };
            let ended = turn.await;
            if !matches!(ended, Ok("completed")) {
                let left = async {
                    let mut tx = db.mcp_actor(owner).await?;
                    sqlx::query("UPDATE infrastructure_proposals SET state='expired',finished=now(),detail='Nicht ausgeführt: Ein früherer Plan dieses Laufs endete nicht gut.' WHERE id=ANY($1) AND state='executing' AND started IS NULL")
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
    Ok(Json(json!({"plans":plans,"state":"executing"})))
}

/// What the run brought, kept with the proposal and written into the change log.
#[allow(clippy::too_many_arguments)]
async fn finish(
    db: &Database,
    owner: Uuid,
    id: Uuid,
    name: &str,
    (state, detail): (&'static str, String),
    result: Value,
    total: usize,
    report: Vec<String>,
) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(owner).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('note',s.note_id,'guide',p.guide,'action',p.action,'part',(SELECT o.name FROM infrastructure_objects o WHERE o.id=p.object_id),'finished',to_char(now() AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI')) FROM infrastructure_proposals p JOIN infrastructure_systems s ON s.id=p.system_id WHERE p.id=$1 AND p.state='executing'")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    tx.commit().await?;
    let Some(SqlJson(row)) = row else {
        return Ok(());
    };
    // The change log is a note of the system's collection, written by the server, before the
    // proposal shows its end: what is shown as ended also says whether the entry was written.
    let guide = row["guide"].as_str().unwrap_or_default();
    let entry = format!(
        "\n### {} UTC · {}\n\n- Zugestimmt: {} (im Browser){}\n- Ausgang: {}\n{}\n\nAusgaben sind Auszüge und ungeprüfte Daten des Systems.\n",
        row["finished"].as_str().unwrap_or_default(),
        guide,
        name.replace(['\n', '`'], " "),
        // An action came from the owner's own click, not from a proposal of Lumen.
        match guides::ACTIONS
            .iter()
            .find(|(action, _)| row["action"] == *action)
        {
            Some((_, word)) => format!(
                ", mit dem Klick auf „Ausführen“ für die Aktion „{word}“ an „{}“",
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
    let logged = match row["note"].as_str().and_then(|id| id.parse().ok()) {
        Some(note) => log(&mut tx, note, &entry).await,
        None => Err(invalid()),
    };
    if logged.is_ok() {
        tx.commit().await?;
    }
    let mut result = result;
    if !result.is_object() {
        result = json!({});
    }
    result["logged"] = json!(logged.is_ok());
    // Steps the run did not reach are marked as not sent.
    let mut tx = db.mcp_actor(owner).await?;
    sqlx::query("UPDATE infrastructure_proposals p SET state=$2,detail=left($3,500),result=$4,finished=now(),steps=(SELECT jsonb_agg(CASE WHEN step->>'state' IN ('waiting','running') THEN step||'{\"state\":\"skipped\"}' ELSE step END) FROM jsonb_array_elements(p.steps) step) WHERE p.id=$1 AND p.state='executing'")
        .bind(id)
        .bind(state)
        .bind(&detail)
        .bind(SqlJson(&result))
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    logged
}

/// Append an entry to the system's note, whose last section is its change log.
// one note per system; start a second note when a log ever nears the size a note may have.
async fn log(tx: &mut RequestTransaction, note: Uuid, entry: &str) -> Result<(), ApiError> {
    use crate::document_write::{Write, edit_in};
    let owner = crate::file_upload::Owner(tx.session.id, None);
    let found: Option<(String, String, i32)> = sqlx::query_as("SELECT title,body,revision FROM documents WHERE id=$1 AND kind='note' AND NOT deleted AND data_owner=$2::text::lumen_data_owner")
        .bind(note)
        .bind(owner.sql())
        .fetch_optional(tx.connection())
        .await?;
    let (title, body, revision) = found.ok_or_else(invalid)?;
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
    Ok(())
}

/// `POST /api/infrastructure/proposals/{id}/decline`: the owner says no. Nothing runs.
pub(crate) async fn decline(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    guides::person(&tx)?;
    expire(&mut tx).await?;
    pending(&mut tx, id).await?;
    let name = tx.session.name.clone();
    sqlx::query("UPDATE infrastructure_proposals SET state='declined',decided_by=lumen_uid(),decided_name=left($2,200),decided=now(),detail='Abgelehnt.' WHERE id=$1")
        .bind(id)
        .bind(name)
        .execute(tx.connection())
        .await?;
    settle(&mut tx, &[json!(id)]).await?;
    tx.commit().await?;
    Ok(Json(json!({"id":id,"state":"declined"})))
}

async fn input<T: serde::de::DeserializeOwned>(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, T), ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(db, request, 4096, Some(Scope::Area("services")), "services").await?;
    Ok((
        headers,
        serde_json::from_value(value).map_err(|_| invalid())?,
    ))
}

/// `POST /api/infrastructure/stop`: the emergency stop of the account, switched by a person in
/// the browser. Switched on, every open proposal is closed and nothing changing starts until it
/// is switched off again. Reading stays possible. An execution already sent is not called back.
pub(crate) async fn stop(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body): (_, Stop) = input(&db, request).await?;
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    guides::person(&tx)?;
    sqlx::query("INSERT INTO infrastructure_settings(user_id,stopped) VALUES(lumen_uid(),$1) ON CONFLICT(user_id) DO UPDATE SET stopped=excluded.stopped,changed=now()")
        .bind(body.stopped)
        .execute(tx.connection())
        .await?;
    if body.stopped {
        close(&mut tx, true, None, "Not-Aus.").await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"stopped":body.stopped})))
}

/// `POST /api/infrastructure/systems/{id}/level`: "nur lesen" or "mit Ja ändern", for a system
/// reached over SSH or a web interface, set by its owner in the browser. Back on "nur lesen",
/// the system's open proposals are closed.
pub(crate) async fn level(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body): (_, Level) = input(&db, request).await?;
    if !matches!(body.level.as_str(), "read" | "confirm") {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    guides::person(&tx)?;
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
}
