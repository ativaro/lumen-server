//! Signed internal observation jobs. Source I/O precedes every scheduler/row lock.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    automation_policy as policy,
};
use axum::{
    Json as ResponseJson,
    extract::{Request, State},
    http::StatusCode,
};
use jiff::{SignedDuration, Timestamp};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json;
use uuid::Uuid;

const UNAVAILABLE: &str =
    "Thema oder Quellen nicht mehr verfügbar. Auswahl prüfen und erneut aktivieren.";
const TEMPORARY: &str = "Eine Quelle ist vorübergehend nicht erreichbar. Die nächste Prüfung folgt im gewählten Intervall.";
const RETRIES: &str = "Prüfung nach drei Versuchen nicht abgeschlossen. Lumen prüft bei einer Quellenänderung oder nach erneutem Aktivieren weiter.";
pub(crate) static PUBLICATIONS: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    purpose: String,
    operation: String,
    id: Option<Uuid>,
    revision: Option<i32>,
    now: Option<String>,
    occurrence: Option<String>,
    task: Option<Uuid>,
    generation: Option<i32>,
    content_sha256: Option<String>,
    call: Option<Uuid>,
    feedback_guard: Option<String>,
}

pub(crate) async fn internal(
    State(db): State<Database>,
    request: Request,
) -> Result<ResponseJson<Value>, ApiError> {
    let denied = || ApiError(StatusCode::FORBIDDEN, "Ungültiger Beobachtungsauftrag.");
    let mut all = request.headers().get_all("authorization").iter();
    let token = all
        .next()
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .ok_or_else(denied)?;
    if all.next().is_some() {
        return Err(denied());
    }
    let input: Input =
        serde_json::from_value(crate::service_config::ticket(token, 60)?).map_err(|_| denied())?;
    if input.purpose != "routine-job" {
        return Err(denied());
    }
    let completion = matches!(input.operation.as_str(), "complete" | "fail");
    let valid = match input.operation.as_str() {
        "tick" | "polls" => {
            input.id.is_none() && input.revision.is_none() && input.occurrence.is_none()
        }
        "probe" => {
            input.id.is_some() && input.revision.is_some_and(|r| r > 0) && input.now.is_none()
        }
        "complete" | "fail" | "context" | "permissions" | "prepare" | "check" => {
            input.id.is_none()
                && input.revision.is_none()
                && input.now.is_none()
                && input.occurrence.is_none()
                && input.task.is_some()
                && input.generation.is_some_and(|g| g > 0)
                && if matches!(
                    input.operation.as_str(),
                    "context" | "permissions" | "check"
                ) {
                    input.content_sha256.is_none()
                } else {
                    input.content_sha256.as_ref().is_some_and(|h| {
                        h.len() == 64
                            && h.bytes()
                                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                    })
                }
        }
        _ => false,
    };
    if !valid
        || if input.operation == "prepare" {
            input.call.is_none()
                || input.feedback_guard.as_ref().is_none_or(|h| {
                    h.len() != 64
                        || !h
                            .bytes()
                            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                })
        } else {
            input.call.is_some() || input.feedback_guard.is_some()
        }
        || !completion
            && !matches!(
                input.operation.as_str(),
                "context" | "permissions" | "prepare" | "check"
            )
            && (input.task.is_some()
                || input.generation.is_some()
                || input.content_sha256.is_some())
    {
        return Err(denied());
    }
    let body = axum::body::to_bytes(request.into_body(), 512 * 1024)
        .await
        .map_err(|_| denied())?;
    let mut prepared = None;
    let result = if completion || input.operation == "prepare" {
        let digest: String = Sha256::digest(&body)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        if input.content_sha256.as_deref() != Some(digest.as_str()) {
            return Err(denied());
        }
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Completion {
            result: String,
        }
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Failure {
            error: String,
        }
        if input.operation == "prepare" {
            #[derive(Deserialize)]
            #[serde(deny_unknown_fields)]
            struct Preparation {
                name: String,
                arguments: Value,
            }
            let request = serde_json::from_slice::<Preparation>(&body).map_err(|_| denied())?;
            prepared = Some((request.name, request.arguments));
            None
        } else {
            Some(if input.operation == "complete" {
                serde_json::from_slice::<Completion>(&body)
                    .map_err(|_| denied())?
                    .result
            } else {
                serde_json::from_slice::<Failure>(&body)
                    .map_err(|_| denied())?
                    .error
            })
        }
    } else {
        if !body.is_empty() {
            return Err(denied());
        }
        None
    };
    let now = input
        .now
        .as_deref()
        .map(str::parse::<Timestamp>)
        .transpose()
        .map_err(|_| denied())?
        .unwrap_or_else(Timestamp::now);
    let occurrence = input
        .occurrence
        .as_deref()
        .map(str::parse::<Timestamp>)
        .transpose()
        .map_err(|_| denied())?;
    // The persistent process owns ephemeral Vault grants; a child process cannot carry them safely.
    crate::telemetry::owned_request(async move {
        tokio::time::timeout(std::time::Duration::from_secs(270), async {
            if input.operation == "polls" {
                return Ok(json!({"polling":crate::code_block_triggers::polling()}));
            }
            if input.operation == "tick" {
                let queued = tick(&db, now).await?;
                // Block triggers share this one clock; there is no second scheduler.
                crate::code_block_triggers::tick(&db, now).await?;
                return Ok(json!({"queued":queued}));
            }
            if input.operation == "check" {
                return crate::observation_context::check(
                    &db,
                    input.task.ok_or_else(invalid)?,
                    input.generation.ok_or_else(invalid)?,
                )
                .await;
            }
            if input.operation == "context" {
                return crate::observation_context::read(
                    &db,
                    input.task.ok_or_else(invalid)?,
                    input.generation.ok_or_else(invalid)?,
                )
                .await;
            }
            if input.operation == "permissions" {
                return crate::observation_context::permissions(
                    &db,
                    input.task.ok_or_else(invalid)?,
                    input.generation.ok_or_else(invalid)?,
                )
                .await;
            }
            if input.operation == "prepare" {
                let (name, arguments) = prepared.ok_or_else(invalid)?;
                return crate::observation_prepare::prepare(
                    &db,
                    input.task.ok_or_else(invalid)?,
                    input.generation.ok_or_else(invalid)?,
                    input.call.ok_or_else(invalid)?,
                    input.feedback_guard.as_deref().ok_or_else(invalid)?,
                    &name,
                    &arguments,
                )
                .await;
            }
            if let Some(result) = result {
                if input.operation == "fail" {
                    return crate::observation_complete::fail(
                        &db,
                        input.task.ok_or_else(invalid)?,
                        input.generation.ok_or_else(invalid)?,
                        &result,
                    )
                    .await;
                }
                return crate::observation_complete::complete(
                    &db,
                    input.task.ok_or_else(invalid)?,
                    input.generation.ok_or_else(invalid)?,
                    &result,
                )
                .await;
            }
            probe(
                &db,
                input.id.ok_or_else(invalid)?,
                input.revision.ok_or_else(invalid)?,
                occurrence,
            )
            .await
            .map(|task| json!({"task_id":task}))
        })
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::GATEWAY_TIMEOUT,
                "Die Quellen antworten nicht rechtzeitig.",
            )
        })?
    })
    .await
    .map(ResponseJson)
}

async fn probe(
    db: &Database,
    id: Uuid,
    revision: i32,
    occurrence: Option<Timestamp>,
) -> Result<Option<Uuid>, ApiError> {
    let Some(seed) = db.routine_seed(id, revision).await? else {
        return Ok(None);
    };
    if !seed["project_item_id"].is_null() {
        return project_probe(db, &seed, occurrence.ok_or_else(invalid)?).await;
    }
    if occurrence.is_some() {
        return Err(invalid());
    }
    let actor = policy::id(&seed, "user_id")?;
    let capture = crate::project_watch::capture_background(db, &seed).await;
    // Wait without occupying a pool connection; the active publisher needs a scoped one too.
    let _publication = PUBLICATIONS.lock().await;
    let _gate = db.routine_gate().await?;
    let mut tx = db.mcp_actor(actor).await?;
    if capture
        .as_ref()
        .is_err_and(|error| matches!(error.0, StatusCode::FORBIDDEN | StatusCode::NOT_FOUND))
        && tx.pause_revoked_project_routine(id, revision).await?
    {
        tx.commit().await?;
        return Ok(None);
    }
    // Editors lock the project/source first, then the routine. Preserve that order at publication.
    if let Ok((snapshot, _)) = &capture {
        let project = seed["project_id"]
            .as_str()
            .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
            .transpose()?;
        if let Err(error) =
            crate::project_watch::validate_snapshot(db, &mut tx, project, &seed, snapshot).await
        {
            if error.0.is_server_error() {
                return Err(error);
            }
            return Ok(None);
        }
    }
    let row:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE r.id=$1 AND r.revision=$2 AND r.enabled AND r.watch_project AND r.user_id=$3 AND lumen_data_role(r.data_owner) IN ('manager','editor') FOR UPDATE OF r")
        .bind(id).bind(revision).bind(actor).fetch_optional(tx.connection()).await?;
    let Some(row) = row.map(|v| v.0) else {
        return Ok(None);
    };
    let (snapshot, sources) = match capture {
        Ok(value) => value,
        Err(error) => {
            if error.0.is_server_error() || error.0 == axum::http::StatusCode::TOO_MANY_REQUESTS {
                sqlx::query("UPDATE routines SET project_error=$2 WHERE id=$1")
                    .bind(id)
                    .bind(TEMPORARY)
                    .execute(tx.connection())
                    .await?;
            } else {
                policy::pause(&mut tx, &row, UNAVAILABLE).await?;
            }
            tx.commit().await?;
            return Ok(None);
        }
    };
    let now = Timestamp::now();
    if policy::quiet(&mut tx, &row, now).await?.is_some() {
        return Ok(None);
    }
    let active: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM tasks WHERE routine_id=$1 AND state IN ('queued','running'))",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    if active {
        return Ok(None);
    }
    let latest = source_event(&mut tx, &row).await?;
    let result = enqueue(&mut tx, &row, &snapshot, &sources, latest, now).await?;
    tx.commit().await?;
    Ok(result)
}

async fn tick(db: &Database, now: Timestamp) -> Result<usize, ApiError> {
    let Ok(_publication) = PUBLICATIONS.try_lock() else {
        return Ok(0);
    };
    let Some(schedule) = db.routine_schedule(&now.to_string()).await? else {
        return Ok(0);
    };
    let mut count = 0;
    for seed in &schedule.rows {
        // One routine's failure (a withdrawn project role, a broken stored row) must not stop the clock
        // for every other account; it stays due and is reported once per tick.
        match due(db, seed, now).await {
            Ok(queued) => count += queued,
            Err(_) => eprintln!(
                "{}",
                json!({"event":"routine.tick_failed","routine":seed["id"]})
            ),
        }
    }
    // The scheduled tasks of the Infrastructure app share this clock and its one ticker.
    count += crate::infrastructure::due(db, now).await?;
    // The Messwerte of the app are read on the same clock; the lines go out beside it.
    match crate::infrastructure_metrics::due(db).await {
        Ok(claimed) => count += claimed,
        Err(error) => eprintln!(
            "{}",
            json!({"event":"infrastructure.metrics_failed","status":error.0.as_u16()})
        ),
    }
    // A round over several systems goes on system by system on the same clock.
    if let Err(error) = crate::infrastructure::rounds(db).await {
        eprintln!(
            "{}",
            json!({"event":"infrastructure.rounds_failed","status":error.0.as_u16()})
        );
    }
    // A Dauerfreigabe whose window has come begins its round on the same clock.
    match crate::infrastructure_standing::due(db, now).await {
        Ok(started) => count += started,
        Err(error) => eprintln!(
            "{}",
            json!({"event":"infrastructure.standing_failed","status":error.0.as_u16()})
        ),
    }
    // A Störfall not settled in 15 minutes wakes its owner where the owner asked for it.
    if let Err(error) = crate::infrastructure_incidents::wake(db).await {
        eprintln!(
            "{}",
            json!({"event":"infrastructure.wake_failed","status":error.0.as_u16()})
        );
    }
    // What the owner allowed to run without asking is sent on the same clock; it starts no task.
    if let Err(error) = crate::infrastructure_changes::unasked(db).await {
        eprintln!(
            "{}",
            json!({"event":"infrastructure.unasked_failed","status":error.0.as_u16()})
        );
    }
    Ok(count)
}

async fn due(db: &Database, seed: &Value, now: Timestamp) -> Result<usize, ApiError> {
    let mut count = 0;
    let actor = policy::id(seed, "user_id")?;
    let id = policy::id(seed, "id")?;
    let mut tx = match db.mcp_actor(actor).await {
        Ok(tx) => tx,
        Err(crate::access::Error::Login) => return Ok(0),
        Err(error) => return Err(error.into()),
    };
    // Library editors take their row before the routine; a busy edit leaves this occurrence due.
    let entries=sqlx::query_scalar::<_,bool>("SELECT archived FROM code_library WHERE owner_id=$1 AND definition->>'routine_id'=$2 ORDER BY id FOR UPDATE NOWAIT")
        .bind(actor).bind(id.to_string()).fetch_all(tx.connection()).await;
    let entries = match entries {
        Ok(entries) => entries,
        Err(error) if busy(&error) => return Ok(0),
        Err(error) => return Err(error.into()),
    };
    let row:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE r.id=$1 AND r.enabled AND r.next_run<=$2::text::timestamptz AND r.user_id=$3 AND r.revision=$4 AND lumen_data_role(r.data_owner) IN ('manager','editor') FOR UPDATE SKIP LOCKED")
        .bind(id).bind(now.to_string()).bind(actor).bind(seed["revision"].as_i64().ok_or_else(invalid)?).fetch_optional(tx.connection()).await?;
    let Some(row) = row.map(|v| v.0) else {
        return Ok(0);
    };
    if entries.iter().any(|archived| *archived) {
        sqlx::query("UPDATE routines SET enabled=false,revision=revision+1 WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        return Ok(0);
    }
    if crate::routine_clock::schedule_unreadable(&row) {
        // The routine and its pattern stay as saved: it stays due, and the owner is told once
        // (the same notice under the same key is not published again) until they choose a new schedule.
        // such a routine is re-read every tick; give it a far next_run if many ever pile up.
        let name = row["name"].as_str().unwrap_or_default();
        let title = format!("Routine „{name}“ läuft nicht");
        let prefs = crate::notification_delivery::settings(&mut tx).await?;
        crate::notification_delivery::publish(
            &mut tx,
            crate::notification_delivery::Notice {
                task_id: None,
                title: &title,
                body: "Lumen kann den Zeitplan dieser Routine nicht lesen und startet sie deshalb nicht. Öffne sie unter Routinen und wähle den Zeitplan neu.",
                kind: "problem",
                key: &format!("routine.schedule:{id}"),
                origin: json!({"kind":"routine","id":id}),
                attention: true,
                proactive: false,
                visible: now,
            },
            &prefs,
        )
        .await?;
        tx.commit().await?;
        return Ok(0);
    }
    // A Vorhaben wakes at its own times and ends at its last day.
    if row["template"] == crate::initiatives::TEMPLATE {
        let queued = crate::initiatives::due(&mut tx, &row, now).await?;
        tx.commit().await?;
        return Ok(queued);
    }
    let next = crate::routine_clock::next(&row, now)?;
    sqlx::query("UPDATE routines SET next_run=$2::text::timestamptz WHERE id=$1")
        .bind(id)
        .bind(next.map(|t| t.to_string()))
        .execute(tx.connection())
        .await?;
    if let Some(wake) = policy::quiet(&mut tx, &row, now).await? {
        sqlx::query("UPDATE routines SET next_run=$2::text::timestamptz WHERE id=$1")
            .bind(id)
            .bind(wake.to_string())
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        return Ok(0);
    }
    // The Abendüberblick belongs before the quiet time. Inside it (a later quiet time, a run held
    // by the budget) that evening's overview is left out, not told the next morning: the next
    // Morgenüberblick reads from the last overview.
    if row["template"] == "evening_overview"
        && crate::notification_delivery::after_quiet(&mut tx, now)
            .await?
            .is_some()
    {
        tx.commit().await?;
        return Ok(0);
    }
    let active: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM tasks WHERE routine_id=$1 AND state IN ('queued','running'))",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    if active {
        tx.commit().await?;
        return Ok(0);
    }
    if row["watch_project"] == true || !row["project_item_id"].is_null() {
        if row["watch_project"] == true
            && row["source_ids"]
                .as_array()
                .is_some_and(|v| v.iter().all(Value::is_string))
        {
            let latest = source_event(&mut tx, &row).await?;
            let review = policy::time(&row, "next_review_at")?.is_some_and(|r| r <= now);
            let failed:bool=sqlx::query_scalar("SELECT coalesce((SELECT state IN ('failed','interrupted') FROM tasks WHERE routine_id=$1 AND routine_revision=$2 ORDER BY created DESC,id DESC LIMIT 1),false)")
                .bind(id).bind(row["revision"].as_i64().ok_or_else(invalid)?).fetch_one(tx.connection()).await?;
            if latest <= row["last_event"].as_i64().ok_or_else(invalid)? && !review && !failed {
                tx.commit().await?;
                return Ok(0);
            }
        }
        if !row["project_item_id"].is_null() && !policy::admitted(&mut tx, &row, now).await? {
            tx.commit().await?;
            return Ok(0);
        }
        let occurrence = if row["project_item_id"].is_null() {
            None
        } else {
            row["next_run"].as_str().map(str::to_owned)
        };
        if tx
            .enqueue_routine_capture(
                id,
                row["revision"].as_i64().ok_or_else(invalid)? as i32,
                occurrence,
            )
            .await?
        {
            count += 1;
        }
    } else {
        count += usize::from(ordinary(&mut tx, &row, now).await?);
    }
    tx.commit().await?;
    Ok(count)
}

fn busy(error: &sqlx::Error) -> bool {
    error
        .as_database_error()
        .and_then(|e| e.code())
        .is_some_and(|code| code == "55P03")
}

async fn ordinary(
    tx: &mut RequestTransaction,
    row: &Value,
    now: Timestamp,
) -> Result<bool, ApiError> {
    let id = policy::id(row, "id")?;
    let trigger = row["trigger"].as_str().ok_or_else(invalid)?;
    if trigger == "external" {
        // Only an authenticated event starts this routine; a policy pause merely woke the clock.
        return Ok(false);
    }
    let scheduled = matches!(trigger, "interval" | "schedule");
    let latest: i64 = sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events WHERE kind=$1")
        .bind(trigger)
        .fetch_one(tx.connection())
        .await?;
    if !scheduled && latest <= row["last_event"].as_i64().ok_or_else(invalid)? {
        return Ok(false);
    }
    if matches!(trigger, "document.changed" | "file.created") && policy::burst(tx, row, now).await?
    {
        return Ok(false);
    }
    let parent = if scheduled {
        vec![]
    } else {
        policy::event_origin(tx, latest).await?
    };
    let origin = match policy::origin(&parent, tx.session.id, id) {
        Ok(path) => path,
        Err(reason) => {
            policy::pause(tx, row, reason).await?;
            return Ok(false);
        }
    };
    // The Wachdienst first counts what is new without a model; only news starts a run.
    let watch = if row["template"] == crate::day_watch::TEMPLATE {
        match crate::day_watch::look(tx, row, now).await? {
            Some(found) => Some(found),
            None => return Ok(false),
        }
    } else {
        None
    };
    if watch.is_none() && row["kind"] == "assistant" && !policy::admitted(tx, row, now).await? {
        return Ok(false);
    }
    sqlx::query("UPDATE routines SET last_event=$2,project_error=CASE WHEN project_error=$3 THEN '' ELSE project_error END WHERE id=$1")
        .bind(id).bind(latest).bind(policy::BURST).execute(tx.connection()).await?;
    let occurrence = if scheduled {
        let old = policy::time(row, "next_run")?.ok_or_else(invalid)?;
        old.to_zoned_datetime(crate::routine_clock::zone(row)?)
            .strftime("%Y-%m-%dT%H:%M")
            .to_string()
    } else {
        latest.to_string()
    };
    let key = format!("{id}:{occurrence}");
    let input = watch
        .map(|(_, since)| crate::day_watch::request(since))
        .unwrap_or_default();
    let task = publish(tx, row, &key, &origin, &input).await?;
    if let Some((look, _)) = watch {
        crate::day_watch::started(tx, look, task).await?;
    }
    Ok(task.is_some())
}

/// One automatic run of a stored routine in the account's ordinary queue; `None` for a known key.
pub(crate) async fn publish(
    tx: &mut RequestTransaction,
    row: &Value,
    key: &str,
    origin: &[String],
    input: &str,
) -> Result<Option<Uuid>, ApiError> {
    let id = policy::id(row, "id")?;
    let task = Uuid::new_v4();
    let inserted:Option<Uuid>=sqlx::query_scalar("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,idempotency_key,request_hash,routine_id,routine_revision,context_ids,conversation_id,service_refs) SELECT $1,r.data_owner,r.user_id,r.name,coalesce(nullif(r.prompt,''),r.name)||$4,r.kind,$2,$2,r.id,r.revision,r.source_ids,$1,r.service_refs FROM routines r WHERE r.id=$3 ON CONFLICT(actor_id,idempotency_key) DO NOTHING RETURNING id")
        .bind(task).bind(key).bind(id).bind(input).fetch_optional(tx.connection()).await?;
    if inserted.is_some() {
        policy::bind(tx, task, origin).await?;
        if row["code_plan"].as_object().is_some_and(|v| !v.is_empty()) {
            sqlx::query("UPDATE code_library SET last_task=$1,last_used=now() WHERE owner_id=$2 AND kind='automation' AND NOT archived AND definition->>'routine_id'=$3").bind(task).bind(tx.session.id).bind(id.to_string()).execute(tx.connection()).await?;
        }
        sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
            .bind(task)
            .execute(tx.connection())
            .await?;
    }
    Ok(inserted)
}

/// What an authenticated external event did to its routine.
pub(crate) enum External {
    Started(Uuid),
    Duplicate,
    /// Paused, edited to another start, withdrawn or in the bin: nothing an event may learn.
    Closed,
    /// A short code for the owner's status view and the text answered to the sender.
    Deferred(&'static str, &'static str),
}

pub(crate) const EVENT_BUSY: &str =
    "Diese Routine läuft noch. Das Ereignis wurde nicht übernommen.";
pub(crate) const EVENT_BUDGET: &str =
    "Das KI-Budget für automatische Läufe ist ausgeschöpft. Das Ereignis wurde nicht übernommen.";

/// The external event start: the same locks, pauses and budget as a clock or change start, without
/// a queue of its own. `input` is the event as data below the routine's stored prompt.
// an event that meets a running routine or a pause is refused, not queued; add a pending
// table if events must survive that. The quiet time refuses none: only the run's notice waits.
pub(crate) async fn external(
    tx: &mut RequestTransaction,
    id: Uuid,
    key: &str,
    input: &str,
    now: Timestamp,
) -> Result<External, ApiError> {
    let actor = tx.session.id;
    // Library editors take their row before the routine, as on the clock.
    let entries=sqlx::query_scalar::<_,bool>("SELECT archived FROM code_library WHERE owner_id=$1 AND definition->>'routine_id'=$2 ORDER BY id FOR UPDATE NOWAIT")
        .bind(actor).bind(id.to_string()).fetch_all(tx.connection()).await;
    let entries = match entries {
        Ok(entries) => entries,
        Err(error) if busy(&error) => return Ok(External::Deferred("busy", EVENT_BUSY)),
        Err(error) => return Err(error.into()),
    };
    let row:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE r.id=$1 AND r.enabled AND r.trigger='external' AND r.user_id=$2 AND r.project_item_id IS NULL AND NOT r.watch_project AND lumen_data_role(r.data_owner) IN ('manager','editor') FOR UPDATE")
        .bind(id).bind(actor).fetch_optional(tx.connection()).await?;
    let Some(row) = row.map(|v| v.0) else {
        return Ok(External::Closed);
    };
    if entries.iter().any(|archived| *archived)
        || row["code_plan"].as_object().is_some_and(|v| !v.is_empty())
    {
        return Ok(External::Closed);
    }
    let key = format!("{id}:x:{key}");
    let known: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM tasks WHERE actor_id=$1 AND idempotency_key=$2)",
    )
    .bind(actor)
    .bind(&key)
    .fetch_one(tx.connection())
    .await?;
    if known {
        return Ok(External::Duplicate);
    }
    let active: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM tasks WHERE routine_id=$1 AND state IN ('queued','running'))",
    )
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    if active {
        return Ok(External::Deferred("busy", EVENT_BUSY));
    }
    if policy::burst(tx, &row, now).await? {
        return Ok(External::Deferred("burst", policy::BURST));
    }
    // An outside event carries no Lumen chain; the burst pause and the budget bound a loop through the house.
    let origin = policy::origin(&[], actor, id).map_err(|_| invalid())?;
    if row["kind"] == "assistant" && !policy::admitted(tx, &row, now).await? {
        return Ok(External::Deferred("budget", EVENT_BUDGET));
    }
    sqlx::query("UPDATE routines SET project_error='' WHERE id=$1 AND project_error=$2")
        .bind(id)
        .bind(policy::BURST)
        .execute(tx.connection())
        .await?;
    Ok(match publish(tx, &row, &key, &origin, input).await? {
        Some(task) => External::Started(task),
        None => External::Duplicate,
    })
}

async fn project_defer(db: &Database, seed: &Value, at: Timestamp) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(policy::id(seed, "user_id")?).await?;
    sqlx::query("UPDATE routines SET next_run=$3::text::timestamptz WHERE id=$1 AND revision=$2 AND enabled")
        .bind(policy::id(seed,"id")?).bind(seed["revision"].as_i64().ok_or_else(invalid)?).bind(at.to_string()).execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(())
}

async fn project_probe(
    db: &Database,
    seed: &Value,
    occurrence: Timestamp,
) -> Result<Option<Uuid>, ApiError> {
    let captured = crate::project_runs::capture_background(db, seed).await;
    let _publication = PUBLICATIONS.lock().await;
    let _gate = db.routine_gate().await?;
    let id = policy::id(seed, "id")?;
    let project = policy::id(seed, "project_id")?;
    if captured
        .as_ref()
        .is_err_and(|error| error.0 == StatusCode::LOCKED)
    {
        project_defer(db, seed, occurrence).await?;
        return Ok(None);
    }
    let mut tx = db.mcp_actor(policy::id(seed, "user_id")?).await?;
    let verification = match captured {
        Err(error) => Err(error),
        Ok(prepared) => {
            let acquired: bool =
                sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,0))")
                    .bind(format!("project:{project}"))
                    .fetch_one(tx.connection())
                    .await?;
            if !acquired {
                drop(tx);
                project_defer(db, seed, Timestamp::now() + SignedDuration::from_secs(15)).await?;
                return Ok(None);
            }
            if let Err(error) =
                sqlx::query("SELECT id FROM project_collections WHERE id=$1 FOR UPDATE NOWAIT")
                    .bind(project)
                    .execute(tx.connection())
                    .await
            {
                if busy(&error) {
                    drop(tx);
                    project_defer(db, seed, occurrence).await?;
                    return Ok(None);
                }
                return Err(error.into());
            }
            match crate::project_collections::writable(&mut tx, project).await {
                Err(error) => Err(error),
                Ok(access) if access["archived"] == true => Err(ApiError(
                    StatusCode::CONFLICT,
                    "Eintrag oder Vorhaben ist archiviert.",
                )),
                Ok(_) => {
                    match crate::project_runs::verify_background(&mut tx, seed, &prepared).await {
                        Ok(()) => Ok(prepared),
                        Err(error) => Err(error),
                    }
                }
            }
        }
    };
    if verification
        .as_ref()
        .is_err_and(|error| matches!(error.0, StatusCode::FORBIDDEN | StatusCode::NOT_FOUND))
        && tx
            .pause_revoked_project_routine(
                id,
                i32::try_from(seed["revision"].as_i64().ok_or_else(invalid)?)
                    .map_err(|_| invalid())?,
            )
            .await?
    {
        tx.commit().await?;
        return Ok(None);
    }
    let row:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE r.id=$1 AND r.revision=$2 AND r.enabled AND r.user_id=$3 AND r.project_item_id IS NOT NULL FOR UPDATE")
        .bind(id).bind(seed["revision"].as_i64().ok_or_else(invalid)?).bind(tx.session.id).fetch_optional(tx.connection()).await?;
    let Some(row) = row.map(|v| v.0) else {
        return Ok(None);
    };
    let prepared = match verification {
        Ok(prepared) => prepared,
        Err(error) => {
            if error.0.is_server_error() {
                return Err(error);
            }
            if matches!(
                error.1,
                "Die Aufgabe läuft noch. Zuerst den Auftrag beenden."
                    | "Zuerst die abhängigen Aufgaben erledigen."
            ) {
                sqlx::query("UPDATE routines SET project_error=$2 WHERE id=$1")
                    .bind(id)
                    .bind(error.1)
                    .execute(tx.connection())
                    .await?;
            } else {
                policy::pause(&mut tx, &row, error.1).await?;
            }
            tx.commit().await?;
            return Ok(None);
        }
    };
    let now = Timestamp::now();
    if !policy::admitted(&mut tx, &row, now).await? {
        tx.commit().await?;
        return Ok(None);
    }
    sqlx::query("SAVEPOINT project_publish")
        .execute(tx.connection())
        .await?;
    let task = match crate::project_runs::publish_background(
        db, &mut tx, &row, prepared, occurrence,
    )
    .await
    {
        Ok(task) => task,
        Err(error) if !error.0.is_server_error() => {
            sqlx::query("ROLLBACK TO SAVEPOINT project_publish")
                .execute(tx.connection())
                .await?;
            policy::pause(&mut tx, &row, error.1).await?;
            tx.commit().await?;
            return Ok(None);
        }
        Err(error) => return Err(error),
    };
    sqlx::query("RELEASE SAVEPOINT project_publish")
        .execute(tx.connection())
        .await?;
    let origin = policy::origin(&[], tx.session.id, id).map_err(|_| invalid())?;
    policy::bind(&mut tx, task, &origin).await?;
    sqlx::query("UPDATE routines SET project_error='' WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Some(task))
}

async fn source_event(tx: &mut RequestTransaction, row: &Value) -> Result<i64, ApiError> {
    let ids = row["source_ids"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .filter_map(Value::as_str)
        .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
        .collect::<Result<Vec<_>, _>>()?;
    let strings = ids.iter().map(ToString::to_string).collect::<Vec<_>>();
    let project = row["project_id"]
        .as_str()
        .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    Ok(sqlx::query_scalar("SELECT coalesce(max(e.id),0) FROM events e WHERE (e.project_id=$1 AND e.kind='project.changed') OR (e.kind='document.changed' AND e.subject=ANY($2::text[])) OR (e.kind LIKE 'file.%' AND EXISTS(SELECT 1 FROM files f WHERE f.id=ANY($3::uuid[]) AND (e.family=f.family::text OR e.subject=f.id::text)))")
        .bind(project).bind(strings).bind(ids).fetch_one(tx.connection()).await?)
}

async fn cursor(
    tx: &mut RequestTransaction,
    id: Uuid,
    latest: i64,
    error: &str,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE routines SET last_event=$2,project_error=$3 WHERE id=$1")
        .bind(id)
        .bind(latest)
        .bind(error)
        .execute(tx.connection())
        .await?;
    Ok(())
}

async fn enqueue(
    tx: &mut RequestTransaction,
    row: &Value,
    snapshot: &Value,
    sources: &[Value],
    latest: i64,
    now: Timestamp,
) -> Result<Option<Uuid>, ApiError> {
    let id = policy::id(row, "id")?;
    let previous:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('state',state,'watch_snapshot',watch_snapshot,'watch_review_at',watch_review_at,'idempotency_key',idempotency_key) FROM tasks WHERE routine_id=$1 AND routine_revision=$2 ORDER BY created DESC,id DESC LIMIT 1")
        .bind(id).bind(row["revision"].as_i64().ok_or_else(invalid)?).fetch_optional(tx.connection()).await?;
    let mut review = policy::time(row, "next_review_at")?.filter(|v| *v <= now);
    if previous
        .as_ref()
        .is_some_and(|p| p.0["state"] == "completed" && p.0["watch_snapshot"] == *snapshot)
        && review.is_none()
    {
        cursor(tx, id, latest, "").await?;
        return Ok(None);
    }
    let parent = if previous.is_some() && latest > row["last_event"].as_i64().ok_or_else(invalid)? {
        policy::event_origin(tx, latest).await?
    } else {
        vec![]
    };
    let origin = match policy::origin(&parent, tx.session.id, id) {
        Ok(path) => path,
        Err(reason) => {
            policy::pause(tx, row, reason).await?;
            return Ok(None);
        }
    };
    if review.is_some() && policy::repeated_review(tx, row, snapshot, now).await? {
        policy::pause(tx, row, policy::REVIEW_LOOP).await?;
        return Ok(None);
    }
    if policy::burst(tx, row, now).await? || !policy::admitted(tx, row, now).await? {
        return Ok(None);
    }
    let external = row["source_ids"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .any(Value::is_object);
    let version = if external {
        crate::file_upload::python_digest(&crate::file_upload::python_ascii(
            &crate::file_upload::python_json(snapshot),
        ))[..32]
            .to_owned()
    } else {
        latest.to_string()
    };
    let mut occurrence = format!("watch:{id}:{}:{version}", row["revision"]);
    if let Some(time) = review {
        occurrence.push_str(&format!(
            ":review:{}",
            crate::project_watch::timestamp(time, jiff::tz::TimeZone::UTC)
        ));
    } else if let Some(previous) = previous.filter(|p| {
        matches!(p.0["state"].as_str(), Some("failed" | "interrupted"))
            && p.0["watch_snapshot"] == *snapshot
    }) {
        let key = previous.0["idempotency_key"].as_str().ok_or_else(invalid)?;
        let (base, attempt) = match key.split_once(":retry:") {
            Some((base, attempt)) => (base, attempt.parse::<u32>().map_err(|_| invalid())?),
            None => (key, 1),
        };
        if attempt >= 3 {
            cursor(tx, id, latest, RETRIES).await?;
            return Ok(None);
        }
        occurrence = format!("{base}:retry:{}", attempt + 1);
        review = policy::time(&previous.0, "watch_review_at")?;
    }
    let task = Uuid::new_v4();
    let actor = tx.session.id;
    let notes = sources
        .iter()
        .filter(|s| s["kind"] == "note")
        .map(|s| s["id"].clone())
        .collect::<Vec<_>>();
    let tools = row["preparation"]["mail_drafts"] == true
        || !row["preparation"]["note_collection"].is_null();
    let inserted:Option<Uuid>=sqlx::query_scalar("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,idempotency_key,request_hash,routine_id,routine_revision,context_ids,conversation_id,watch_snapshot,watch_review_at,tools_enabled) VALUES($1,$2::text::lumen_data_owner,$3,'Lumen Mitdenken',$4,'assistant',$5,$5,$6,$7,$8,$1,$9,$10::text::timestamptz,$11) ON CONFLICT(actor_id,idempotency_key) DO NOTHING RETURNING id")
        .bind(task).bind(crate::file_upload::Owner(actor,None).sql()).bind(actor).bind(row["prompt"].as_str().ok_or_else(invalid)?).bind(occurrence).bind(id).bind(row["revision"].as_i64().ok_or_else(invalid)? as i32).bind(Json(notes)).bind(Json(snapshot)).bind(review.map(|v|v.to_string())).bind(tools).fetch_optional(tx.connection()).await?;
    if inserted.is_some() {
        policy::bind(tx, task, &origin).await?;
        sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
            .bind(task)
            .execute(tx.connection())
            .await?;
        if let Some(review) = review {
            sqlx::query("UPDATE routines SET next_review_at=NULL WHERE id=$1 AND next_review_at=$2::text::timestamptz").bind(id).bind(review.to_string()).execute(tx.connection()).await?;
        }
    }
    cursor(tx, id, latest, "").await?;
    Ok(inserted)
}
