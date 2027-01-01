//! The one native clock: outbox dispatch, lease recovery, housekeeping enqueues and periodic
//! ticks. Each step uses its own short transaction; a failing step never blocks the others.
use super::{CLOCK_LOCK, Shared, jobs, log, mail_watch};
use crate::held::Watched as _;
use crate::{access::Database, api::ApiError};
use serde_json::{Value, json};
use sqlx::{Connection, PgConnection, Postgres, Row, Transaction, types::Json};
use std::{
    path::Path,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::sync::watch;
use uuid::Uuid;

type Tx = Transaction<'static, Postgres>;

/// Keep resource lanes and Code entries ordered; interactive conversations are independent. While the engine's program
/// is still being fetched (`$1` false), runs of the engine's kinds (`$2`) stay here, counted as no start, and stand in
/// nobody's way.
const PENDING_TASKS: &str =
    "SELECT o.task_id,t.generation FROM outbox o JOIN tasks t ON t.id=o.task_id
    LEFT JOIN code_native_turns code ON code.task_id=t.id
    WHERE NOT o.queued AND t.state='queued'
    AND coalesce((t.engine_trace#>>'{waited,until}')::timestamptz<=clock_timestamp(),true)
    AND ($1 OR t.kind<>ALL($2) OR t.target<>'server')
    AND NOT EXISTS(SELECT 1 FROM tasks active JOIN outbox sent ON sent.task_id=active.id
      LEFT JOIN code_native_turns active_code ON active_code.task_id=active.id
      WHERE active.actor_id=t.actor_id AND active.photo_background=t.photo_background
      AND sent.queued AND active.state IN ('queued','running','waiting_approval')
      AND CASE WHEN code.entry_id IS NULL THEN active_code.entry_id IS NULL
        AND active.conversation_id IS NOT DISTINCT FROM t.conversation_id
        ELSE active_code.entry_id=code.entry_id END)
    AND NOT EXISTS(SELECT 1 FROM tasks earlier JOIN outbox waiting ON waiting.task_id=earlier.id
      LEFT JOIN code_native_turns earlier_code ON earlier_code.task_id=earlier.id
      WHERE earlier.actor_id=t.actor_id AND earlier.photo_background=t.photo_background
      AND NOT waiting.queued AND earlier.state='queued'
      AND ($1 OR earlier.kind<>ALL($2) OR earlier.target<>'server')
      AND CASE WHEN code.entry_id IS NULL THEN earlier_code.entry_id IS NULL
        AND earlier.conversation_id IS NOT DISTINCT FROM t.conversation_id
        ELSE earlier_code.entry_id=code.entry_id END
      AND (earlier.created,earlier.id)<(t.created,t.id))
    ORDER BY t.created,t.id FOR UPDATE OF o SKIP LOCKED LIMIT 20";

const SCRATCH: [&str; 7] = [
    "photo_edit",
    "photo_import",
    "photo_process",
    "photo_analyze",
    "photo_ocr",
    "speech",
    "transcription",
];

fn flag(name: &str) -> bool {
    std::env::var(name).unwrap_or_else(|_| "true".into()) == "true"
}

/// Serialized per recipient like every other event writer, so the account cursor never skips.
pub(crate) async fn task_changed(
    connection: &mut PgConnection,
    owner: &str,
    id: Uuid,
) -> Result<(), sqlx::Error> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner)
        .execute(&mut *connection)
        .await?;
    sqlx::query(
        "INSERT INTO events(data_owner,kind,payload) VALUES($1::text::lumen_data_owner,'task.changed',$2)",
    )
    .bind(owner)
    .bind(Json(json!({"id": id.to_string()})))
    .execute(&mut *connection)
    .await?;
    Ok(())
}

/// Procrastinate `defer`; `false` when the queueing lock already holds an unfinished job. A queue hands out the higher
/// `priority` first, and among equals the one that came first.
pub(crate) async fn defer(
    tx: &mut Tx,
    queue: &str,
    task: &str,
    lock: Option<String>,
    queueing_lock: &str,
    args: Value,
    priority: i32,
) -> Result<bool, sqlx::Error> {
    sqlx::query("SAVEPOINT worker_defer")
        .execute(&mut **tx)
        .await?;
    let result = sqlx::query("SELECT unnest(procrastinate_defer_jobs_v1(ARRAY[ROW($1,$2,$6::int,$3,$4,$5::jsonb,NULL)::procrastinate_job_to_defer_v1]))")
        .bind(queue).bind(task).bind(lock).bind(queueing_lock).bind(Json(args)).bind(priority)
        .execute(&mut **tx).await;
    let deferred = match result {
        Ok(_) => true,
        Err(sqlx::Error::Database(error))
            if error.code().as_deref() == Some("23505")
                && error.constraint() == Some("procrastinate_jobs_queueing_lock_idx_v1") =>
        {
            sqlx::query("ROLLBACK TO SAVEPOINT worker_defer")
                .execute(&mut **tx)
                .await?;
            false
        }
        Err(error) => return Err(error),
    };
    sqlx::query("RELEASE SAVEPOINT worker_defer")
        .execute(&mut **tx)
        .await?;
    Ok(deferred)
}

/// `Some(true)`: this generation is queued; `Some(false)`: an unknown or newer job holds the
/// lock; `None`: nothing queued yet.
async fn receipt(
    tx: &mut Tx,
    task: Uuid,
    generation: i32,
    queue: &str,
    name: &str,
) -> Result<Option<bool>, sqlx::Error> {
    let key = format!("{task}:{generation}");
    let rows = sqlx::query("SELECT task_name,queue_name,queueing_lock,args FROM procrastinate_jobs WHERE status='todo' AND queueing_lock IN ($1,$2) ORDER BY id FOR UPDATE")
        .bind(&key).bind(task.to_string()).fetch_all(&mut **tx).await?;
    let mut matched = false;
    for job in rows {
        let args: Json<Value> = job.try_get("args")?;
        let lock: String = job.try_get("queueing_lock")?;
        let Some(fields) = args.0.as_object() else {
            return Ok(Some(false));
        };
        let generation_field = fields.get("generation");
        let job_generation = match generation_field {
            None => Some(1),
            Some(value) if value.is_i64() || value.is_u64() => value.as_i64(),
            Some(_) => None,
        };
        let known = job.try_get::<String, _>("task_name")? == name
            && job.try_get::<String, _>("queue_name")? == queue
            && fields.get("task_id").and_then(Value::as_str) == Some(task.to_string().as_str())
            && fields.keys().all(|k| k == "task_id" || k == "generation")
            && job_generation.is_some_and(|g| g > 0)
            && (generation_field.is_some() || lock == task.to_string());
        let job_generation = job_generation.unwrap_or(i64::MAX);
        if known && job_generation == i64::from(generation) {
            matched = true;
        } else if lock == key || !known || job_generation >= i64::from(generation) {
            return Ok(Some(false));
        }
    }
    Ok(matched.then_some(true))
}

/// The job a kind of task becomes and the lock it runs under. A lock holds the next job back, so that it waits visibly
/// and takes no place: one task at a time for each of Lumen's own speech models, and for the picture editing models
/// (cutout, upscale and restore load a model of 2 GiB beside the other jobs of a worker with 4 GiB). The other edits
/// load no model and wait for nobody. A project output that is spoken at its end (`project_output_media::render`) is a
/// synthesis too.
// the speech lock holds from the start, so other speech also waits while the model still writes such an
// output; giving the place back while the rendering waits for its turn is the way if that is felt.
pub(super) fn job_of(
    kind: &str,
    spoken: bool,
    operation: Option<&str>,
) -> (&'static str, Option<String>) {
    match kind {
        "transcription" => ("lumen.execute", Some("speech-recognition".to_owned())),
        "speech" => ("lumen.execute", Some("speech-synthesis".to_owned())),
        "photo_edit" if crate::photo_recipe::loads_model(operation) => {
            ("lumen.execute", Some("photo-editing".to_owned()))
        }
        _ if spoken => ("lumen.execute", Some("speech-synthesis".to_owned())),
        _ => ("lumen.execute", None),
    }
}

/// Above any number of jobs one person can have waiting: what she is waiting for always goes first.
const AWAITED: i32 = 1_000_000;

async fn person(tx: &mut Tx, actor: Uuid, awaited: bool) -> Result<(String, i32), sqlx::Error> {
    let hers = format!("person:{actor}:");
    let lowest: Option<i32> = sqlx::query_scalar(
            "SELECT min(priority) FROM procrastinate_jobs WHERE status IN ('todo','doing') AND lock LIKE $1||'%' AND (priority>0)=$2",
        )
        .bind(&hers)
        .bind(awaited)
        .fetch_one(&mut **tx)
        .await?;
    Ok((
        hers,
        lowest.map_or(i32::from(awaited) * AWAITED, |lowest| lowest - 1),
    ))
}

/// The same queue and per-person locks as runs. The pending id is the durable work item.
/// A worker that died before recording its result can safely ask after the same command.
async fn checks(tx: &mut Tx) -> Result<(), sqlx::Error> {
    let rows:Vec<(Uuid,Uuid,String,bool)>=sqlx::query_as("SELECT r.id,r.user_id,r.check_pending->>'id',r.check_pending ? 'hand'
        FROM routines r JOIN users u ON u.id=r.user_id
        WHERE r.check_rule IS NOT NULL AND r.check_pending IS NOT NULL AND u.active
        AND coalesce((r.check_pending->>'after')::timestamptz,now())<=now()
        AND NOT EXISTS (SELECT 1 FROM procrastinate_jobs j WHERE j.queueing_lock='look:'||(r.check_pending->>'id') AND j.status IN ('todo','doing'))
        ORDER BY r.check_pending->>'since',r.id")
        .fetch_all(&mut **tx).await?;
    for (id, actor, key, manual) in rows {
        let (hers, priority) = person(tx, actor, manual).await?;
        let lock = format!("look:{key}");
        defer(
            tx,
            "default",
            "lumen.look",
            Some(format!("{hers}look:{id}")),
            &lock,
            json!({"id":id,"user_id":actor,"pending":{"id":key}}),
            priority,
        )
        .await?;
    }
    Ok(())
}

async fn enqueue(tx: &mut Tx, task: Uuid, generation: i32) -> Result<(), sqlx::Error> {
    let Some(row) = sqlx::query("SELECT kind,actor_id,photo_background,photo_recipe->>'operation' AS operation,(SELECT metadata->>'format' FROM project_chat_contexts WHERE task_id=tasks.id) AS format,(SELECT r.asked OR r.manual_run FROM tasks r WHERE r.id=lumen_root(tasks.id)) AS awaited_by_person FROM tasks WHERE id=$1 AND generation=$2 AND state='queued'")
        .bind(task).bind(generation).fetch_optional(&mut **tx).await? else {
        return Ok(());
    };
    let kind: String = row.try_get("kind")?;
    let queue = if kind == "photo_import" || row.try_get::<bool, _>("photo_background")? {
        "photo-previews"
    } else {
        "default"
    };
    let spoken = matches!(
        row.try_get::<Option<String>, _>("format")?.as_deref(),
        Some("audio" | "podcast" | "debate_audio" | "video")
    );
    let operation: Option<String> = row.try_get("operation")?;
    let (name, lock) = job_of(&kind, spoken, operation.as_deref());
    // One rule of the one queue, for every run: what a person began, or started by hand, goes before what Lumen began on
    // its own (routines, wakes). A part of a run goes as its main run does.
    // no ageing: while people keep asking, Lumen's own work waits.
    let awaited = row.try_get::<bool, _>("awaited_by_person")?;
    let mut priority = i32::from(awaited) * AWAITED;
    let mut queued = receipt(tx, task, generation, queue, name).await?;
    let mut lock = lock;
    if queued.is_none() && queue == "default" && lock.is_none() {
        // Nobody's backlog stands in front of the others: each further job of one person stands one lower than the one
        // before, so that everybody's first comes before anybody's second. The lock names whose it is; the claimer
        // lets no person have more than her share in work (`queue::Queue::per_person`, `jobs::share`).
        let actor: Uuid = row.try_get("actor_id")?;
        let (hers, place) = person(tx, actor, awaited).await?;
        priority = place;
        // One lock for each generation: a run that goes on never waits behind the job it was before.
        lock = Some(format!("{hers}{task}:{generation}"));
    }
    if queued.is_none() {
        // Queue INSERT and outbox ACK commit together; a racing duplicate re-reads the receipt.
        let args = json!({"task_id": task.to_string(), "generation": generation});
        let key = format!("{task}:{generation}");
        queued = if defer(tx, queue, name, lock, &key, args, priority).await? {
            Some(true)
        } else {
            receipt(tx, task, generation, queue, name).await?
        };
    }
    if queued != Some(true) {
        log("queue.receipt_mismatch", &format!("{task}:{generation}"));
        return Ok(());
    }
    sqlx::query("UPDATE outbox SET queued=true WHERE task_id=$1")
        .bind(task)
        .execute(&mut **tx)
        .await?;
    Ok(())
}

pub(crate) async fn dispatch_outbox(db: &Database) -> Result<usize, ApiError> {
    let mut tx = db.worker_transaction().await?;
    let rows: Vec<(Uuid, i32)> = sqlx::query_as(PENDING_TASKS)
        .bind(crate::engine_program::binary().is_some())
        .bind(crate::engine_program::KINDS.as_slice())
        .fetch_all(&mut *tx)
        .await?;
    let mut count = 0;
    for (task, generation) in rows {
        sqlx::query("SAVEPOINT worker_enqueue")
            .execute(&mut *tx)
            .await?;
        match enqueue(&mut tx, task, generation).await {
            Ok(()) => count += 1,
            Err(_) => {
                log("queue.enqueue_failed", &task.to_string());
                sqlx::query("ROLLBACK TO SAVEPOINT worker_enqueue")
                    .execute(&mut *tx)
                    .await?;
            }
        }
        sqlx::query("RELEASE SAVEPOINT worker_enqueue")
            .execute(&mut *tx)
            .await?;
    }
    checks(&mut tx).await?;
    tx.commit().await?;
    Ok(count)
}

/// Probe without taking row locks on healthy tasks. A prior generation's folder
/// can be free while its successor is still starting up and importing history.
async fn released_runs(tx: &mut Tx) -> Result<(Vec<Uuid>, Vec<i32>), ApiError> {
    let active: Vec<(Uuid, Uuid, i32, String)> = sqlx::query_as(
        "SELECT id,actor_id,generation,engine_trace#>>'{checkpoint,folder}' FROM tasks
         WHERE state='running' AND target='server' AND lease_until>=now()
         AND engine_session IS NOT NULL AND engine_trace#>>'{checkpoint,folder}' IS NOT NULL
         AND engine_trace#>>'{checkpoint,generation}'=generation::text
         AND (engine_trace->'resume'->>'count')::int<$1",
    )
    .bind(crate::taskexec_resume::RESTARTS)
    .fetch_all(&mut **tx)
    .await?;
    Ok(active
        .into_iter()
        .filter_map(|(id, actor, generation, expected)| {
            let path = crate::engine_process::run_folder(actor, id)?;
            crate::engine_process::released(&path, &expected).then_some((id, generation))
        })
        .unzip())
}

/// A task that was handed to the queue and waits, though its job is over: the run was never begun. Only what the
/// server starts itself, as `taskexec::execute` claims it.
macro_rules! unstarted {
    () => {
        "o.queued AND t.state='queued' AND t.target='server' AND t.kind<>'memory_learning'
           AND t.updated<now()-interval '1 minute' AND NOT EXISTS(SELECT 1 FROM procrastinate_jobs j
           WHERE j.status IN ('todo','doing') AND j.args->>'task_id'=t.id::text)"
    };
}
/// How often this generation of the task was handed out again (`engine_trace.start`).
macro_rules! handed_again {
    () => {
        "CASE WHEN (t.engine_trace#>>'{start,generation}')::int=t.generation THEN (t.engine_trace#>>'{start,count}')::int ELSE 0 END"
    };
}

/// A Code turn whose worker or runtime is gone goes on like any run, in the same generation and up to
/// `taskexec_resume::RESTARTS` ($1) times in a row: it has no engine folder, its claim begins it again.
macro_rules! turn_goes_on {
    () => {
        "t.state='running' AND t.lease_until<now() AND coalesce((t.engine_trace#>>'{resume,count}')::int,0)<$1
           AND EXISTS(SELECT 1 FROM code_native_turns n WHERE n.task_id=t.id)"
    };
}

/// A turn whose worker lives and no longer renews it: a call to the runtime that never answers holds it, and no time
/// limit ends such a call. The job was taken before the lease ran out (one handed out again after it does nothing),
/// and a worker that is gone has stopped its heartbeat by the time the lease is half a minute over.
macro_rules! hangs {
    () => {
        "t.lease_until<now()-interval '30 seconds' AND EXISTS(
           SELECT 1 FROM procrastinate_jobs j JOIN procrastinate_workers w ON w.id=j.worker_id
           WHERE j.status='doing' AND j.args->>'task_id'=t.id::text AND w.last_heartbeat>now()-interval '30 seconds'
             AND (SELECT max(e.at) FROM procrastinate_events e WHERE e.job_id=j.id AND e.type='started')<t.lease_until)"
    };
}

/// Either the worker released the current run's lock or the lease expired.
/// Both use the same generation fence, receipts and transactional outbox.
pub(crate) async fn recover(db: &Database) -> Result<Vec<(Uuid, String)>, ApiError> {
    let mut tx = db.worker_transaction().await?;
    // Handed to the queue, but its job is over without having begun it (no database at that moment, an engine that was
    // not up in time): once more, at most once a minute, and `jobs::ATTEMPTS` starts in all.
    sqlx::query(concat!(
        "WITH again AS (UPDATE outbox o SET queued=false FROM tasks t WHERE t.id=o.task_id AND ",
        unstarted!(),
        " AND ",
        handed_again!(),
        "<$1 RETURNING o.task_id)
         UPDATE tasks t SET updated=now(),engine_trace=jsonb_set(coalesce(t.engine_trace,'{}'::jsonb),'{start}',
           jsonb_build_object('generation',t.generation,'count',",
        handed_again!(),
        "+1)) WHERE t.id IN (SELECT task_id FROM again)"
    ))
    .bind(jobs::ATTEMPTS - 1)
    .execute(&mut *tx)
    .await?;
    let (released, generations) = released_runs(&mut tx).await?;
    // A run with tools whose worker died continues in its engine session and folder: the next
    // generation is queued like the answer to a request is. It is held after three restarts in a
    // row (`crate::taskexec_resume::RESTARTS`); a run that cannot continue is interrupted below.
    let continuing: Vec<(Uuid, Uuid, String, i32)> = sqlx::query_as(
        "SELECT id,actor_id,data_owner::text,(engine_trace->'resume'->>'count')::int FROM tasks
      WHERE state='running' AND (lease_until<now() OR (id,generation) IN
         (SELECT * FROM unnest($2::uuid[], $3::int[])))
      AND (engine_trace->'resume'->>'count')::int<$1 FOR UPDATE",
    )
    .bind(crate::taskexec_resume::RESTARTS)
    .bind(released)
    .bind(generations)
    .fetch_all(&mut *tx)
    .await?;
    for (id, actor, owner, count) in continuing {
        if !crate::engine_process::run_folder(actor, id).is_some_and(|folder| folder.is_dir()) {
            continue;
        }
        sqlx::query("UPDATE tasks SET state='queued',generation=generation+1,lease_until=NULL,revision=revision+1,updated=now(),
          engine_trace=jsonb_set(jsonb_set(engine_trace,'{resume,count}',to_jsonb($2::int)),
            '{resume,before_restart}', coalesce((SELECT jsonb_agg(c.id) FROM assistant_tool_calls c
                WHERE c.task_id=tasks.id AND c.actor_id=tasks.actor_id AND c.data_owner=tasks.data_owner
                  AND c.state='completed'), '[]'::jsonb)) WHERE id=$1")
            .bind(id).bind(count + 1).execute(&mut *tx).await?;
        sqlx::query("UPDATE outbox SET queued=false WHERE task_id=$1")
            .bind(id)
            .execute(&mut *tx)
            .await?;
        task_changed(&mut tx, &owner, id).await?;
    }
    // Only once the job of the lost worker is gone (`stalled` takes it away): until then it stands beside the new one.
    let turns: Vec<(Uuid, String)> = sqlx::query_as(concat!(
        "UPDATE tasks t SET state='queued',lease_until=NULL,result='',revision=revision+1,updated=now(),
           engine_trace=coalesce(t.engine_trace,'{}'::jsonb)||jsonb_build_object('resume',coalesce(t.engine_trace->'resume','{}'::jsonb)
             ||jsonb_build_object('count',coalesce((t.engine_trace#>>'{resume,count}')::int,0)+1))
         WHERE ",
        turn_goes_on!(),
        " AND NOT EXISTS(SELECT 1 FROM procrastinate_jobs j WHERE j.status IN ('todo','doing') AND j.args->>'task_id'=t.id::text)
         RETURNING t.id,t.data_owner::text"
    ))
    .bind(crate::taskexec_resume::RESTARTS)
    .fetch_all(&mut *tx)
    .await?;
    for (id, owner) in turns {
        sqlx::query("UPDATE outbox SET queued=false WHERE task_id=$1")
            .bind(id)
            .execute(&mut *tx)
            .await?;
        task_changed(&mut tx, &owner, id).await?;
    }
    // A transcription keeps what it has heard (`engine_trace.heard`): it is queued again and goes on behind that. Only
    // restarts in a row that brought it no further count; after `RESTARTS` of them it is held like any run.
    let heard: Vec<(Uuid, String)> = sqlx::query_as(
        "UPDATE tasks SET state='queued',generation=generation+1,lease_until=NULL,revision=revision+1,updated=now(),
          engine_trace=coalesce(engine_trace,'{}'::jsonb)||jsonb_build_object('resume',jsonb_build_object(
            'count',CASE WHEN (engine_trace#>>'{heard,at}')::bigint>coalesce((engine_trace#>>'{resume,heard}')::bigint,0)
              THEN 1 ELSE coalesce((engine_trace#>>'{resume,count}')::int,0)+1 END,
            'heard',coalesce((engine_trace#>>'{heard,at}')::bigint,0)))
         WHERE kind='transcription' AND state='running' AND lease_until<now()
          AND (coalesce((engine_trace#>>'{resume,count}')::int,0)<$1
            OR (engine_trace#>>'{heard,at}')::bigint>coalesce((engine_trace#>>'{resume,heard}')::bigint,0))
         RETURNING id,data_owner::text",
    )
    .bind(crate::taskexec_resume::RESTARTS)
    .fetch_all(&mut *tx)
    .await?;
    for (id, owner) in &heard {
        sqlx::query("UPDATE outbox SET queued=false WHERE task_id=$1")
            .bind(id)
            .execute(&mut *tx)
            .await?;
        task_changed(&mut tx, owner, *id).await?;
    }
    let rows: Vec<(Uuid, String, String)> = sqlx::query_as(concat!("UPDATE tasks t SET state='interrupted',
      error=CASE WHEN (engine_trace->'resume'->>'count')::int>=$1 THEN $2
        ELSE 'Ausführung unterbrochen. Ergebnis prüfen und bei Bedarf neu starten.' END,revision=revision+1
      WHERE state IN ('running','device_running','pause_requested') AND lease_until<now() AND NOT (",
        turn_goes_on!(), " AND NOT (", hangs!(), ")) RETURNING id,data_owner::text,kind"))
        .bind(crate::taskexec_resume::RESTARTS).bind(crate::taskexec_resume::HELD)
        .fetch_all(&mut *tx).await?;
    if !rows.is_empty() {
        let ids: Vec<Uuid> = rows.iter().map(|r| r.0).collect();
        let stopped: Vec<(Uuid, String)> = sqlx::query_as("UPDATE tasks t SET state='interrupted',
            error='Vorheriger Code-Beitrag unterbrochen. Prüfe den Stand vor einer ausdrücklichen Fortsetzung.',
            revision=t.revision+1,updated=now() FROM code_native_turns pending
            WHERE pending.task_id=t.id AND t.state='queued' AND EXISTS(
                SELECT 1 FROM code_native_turns previous WHERE previous.task_id=ANY($1)
                AND previous.entry_id=pending.entry_id AND previous.session_id=pending.session_id)
            RETURNING t.id,t.data_owner::text")
            .bind(&ids).fetch_all(&mut *tx).await?;
        for (id, owner) in stopped {
            task_changed(&mut tx, &owner, id).await?;
        }
        for (id, owner, _) in &rows {
            task_changed(&mut tx, owner, *id).await?;
        }
    }
    tx.commit().await?;
    // What an ended run had on Lumen's computer ends with it, also where its worker is gone: that computer runs on.
    futures_util::future::join_all(
        rows.iter()
            .map(|(id, ..)| crate::own_computer::over(*id, true)),
    )
    .await;
    for (id, _, _) in &rows {
        if crate::taskexec::interrupted(db, *id).await.is_err() {
            log("task.interrupted_notice_failed", &id.to_string());
        }
    }
    // No further start: it ends and says so. Each on its own, so that one that cannot be settled holds up nothing else.
    let mut tx = db.worker_transaction().await?;
    let never: Vec<Uuid> = sqlx::query_scalar(concat!(
        "SELECT t.id FROM tasks t JOIN outbox o ON o.task_id=t.id WHERE ",
        unstarted!(),
        " AND ",
        handed_again!(),
        ">=$1"
    ))
    .bind(jobs::ATTEMPTS - 1)
    .fetch_all(&mut *tx)
    .await?;
    drop(tx);
    for id in never {
        if crate::taskexec::never_started(db, id).await.is_err() {
            log("task.never_started_failed", &id.to_string());
        }
    }
    // The scratch of the lost worker goes too where the task goes on: it makes its own again.
    Ok(rows
        .into_iter()
        .filter(|r| SCRATCH.contains(&r.2.as_str()))
        .map(|r| (r.0, r.2))
        .chain(
            heard
                .into_iter()
                .map(|(id, _)| (id, "transcription".to_owned())),
        )
        .collect())
}

/// The sign of life that the health check reads.
async fn alive(connection: &mut PgConnection) -> Result<(), sqlx::Error> {
    let photos = if flag("LUMEN_PHOTO_PREVIEWS") {
        "photos-producer-enabled"
    } else {
        "photos-producer-paused"
    };
    let code = if flag("LUMEN_CODE_EVENTS") {
        "code-events-producer-enabled"
    } else {
        "code-events-producer-paused"
    };
    let voice = match crate::media_catalog::worker_voice_lacks() {
        Some(crate::media_catalog::VOICE_MEMORY_SHORT) => "voice-memory-short",
        Some(_) => "voice-host-small",
        None => "voice-memory-ready",
    };
    sqlx::query("INSERT INTO service_health(name) VALUES ('worker'),($1),($2),($3) ON CONFLICT(name) DO UPDATE SET seen=now()")
        .bind(photos).bind(code).bind(voice).execute(connection).await?;
    Ok(())
}

/// How long one step of the clock may take before it counts as hanging: the sign of life stops, and the health check
/// restarts the worker.
const HANGING: Duration = Duration::from_secs(600);

/// Runs one step of the clock and says meanwhile that the clock lives, on the clock's own connection: it never waits
/// for a place of the pool that the work holds, and a step that waits for one does not look like a dead worker.
async fn saying_it_lives(connection: &mut PgConnection, work: impl Future<Output = ()>) {
    let began = Instant::now();
    tokio::pin!(work);
    loop {
        // Not inside the `select`: a query given up halfway would leave its answer on the connection.
        if began.elapsed() < HANGING
            && !matches!(
                tokio::time::timeout(Duration::from_secs(5), alive(connection)).await,
                Ok(Ok(()))
            )
        {
            log("worker.step_failed", "heartbeat");
        }
        tokio::select! {
            () = &mut work => return,
            _ = tokio::time::sleep(Duration::from_secs(2)) => {}
        }
    }
}

pub(crate) async fn heartbeat(db: &Database) -> Result<(), ApiError> {
    // Its own transaction: the row is free again at once, whatever the expiry below waits for.
    let mut tx = db.worker_transaction().await?;
    alive(&mut tx).await?;
    tx.commit().await?;
    let mut tx = db.worker_transaction().await?;
    sqlx::query("UPDATE tasks SET state='interrupted',error='Die Frist für die Desktop-Übergabe ist abgelaufen.',revision=revision+1 WHERE state='waiting_device' AND expires<now()")
        .execute(&mut *tx).await?;
    // Remote Vault unlock relays: the native API owns the lifecycle, the clock only expires them.
    sqlx::query("UPDATE vault_unlock_requests SET state='expired',ciphertext=NULL WHERE expires<=clock_timestamp() AND state IN ('pending','approved')")
        .execute(&mut *tx).await?;
    sqlx::query(
        "DELETE FROM vault_unlock_requests WHERE expires<clock_timestamp()-interval '8 minutes'",
    )
    .execute(&mut *tx)
    .await?;
    tx.commit().await?;
    Ok(())
}

async fn singleton(db: &Database, queue: &str, task: &str, lock: &str) -> Result<(), ApiError> {
    let mut tx = db.worker_transaction().await?;
    let busy = sqlx::query("SELECT 1 FROM procrastinate_jobs WHERE task_name=$1 AND status IN ('todo','doing') LIMIT 1")
        .bind(task).fetch_optional(&mut *tx).await?.is_some();
    if !busy {
        defer(&mut tx, queue, task, None, lock, json!({}), 0).await?;
    }
    tx.commit().await?;
    Ok(())
}

/// The mail sync, queued where a mailbox is due: by the clock's tick, and at once by a watch.
pub(super) async fn mail_due(db: &Database) -> Result<(), ApiError> {
    if db.inbox_sync_enqueue().await? {
        singleton(db, "inbox-sync", "lumen.inbox.sync", "lumen-inbox-sync").await?;
    }
    Ok(())
}

/// The pace of a look over all files, which takes as long as there are many. It gets a tenth of the time while there
/// is work or a file was added since, otherwise a hundredth, and never comes more often than the clock ticks.
#[derive(Default)]
pub(crate) struct Pace {
    began: Option<Instant>,
    took: Duration,
    pub(crate) busy: bool,
}

impl Pace {
    /// Also after a look that failed: one that takes too long would otherwise start over at every tick.
    pub(crate) fn after(began: Instant, busy: bool) -> Self {
        Self {
            began: Some(began),
            took: began.elapsed(),
            busy,
        }
    }

    pub(crate) async fn due(&self, db: &Database) -> Result<bool, ApiError> {
        let Some(since) = self.began.map(|began| began.elapsed()) else {
            return Ok(true);
        };
        match self.at(since) {
            Some(due) => Ok(due),
            None => Ok(db.file_added(since).await?),
        }
    }

    /// This long after the last look began. `None`: only if a file was added.
    fn at(&self, since: Duration) -> Option<bool> {
        if since >= self.took * if self.busy { 10 } else { 100 } {
            Some(true)
        } else if since < self.took * 10 {
            Some(false)
        } else {
            None
        }
    }
}

/// Scheduled sends, Inbox notices, mail and calendar refresh, document portions.
async fn housekeeping(db: &Database, documents: &mut Pace) -> Result<(), ApiError> {
    crate::account_sign_in::tell_moved(db).await?;
    let mut tx = db.worker_transaction().await?;
    let due: bool = sqlx::query_scalar(concat!("SELECT EXISTS(SELECT 1 FROM mail_drafts d WHERE ", crate::inbox_send::due!(), ")
        OR EXISTS(SELECT 1 FROM inbox_preferences p WHERE (processed_at IS NULL OR processed_at<now()-interval '1 minute'
          OR ", crate::taskexec_inbox::new_mail!(), ")
          AND (coalesce((payload->>'notify_mail')::boolean,false) OR coalesce((payload->>'notify_calendar')::boolean,false)
          OR coalesce((payload->>'notify_followup')::boolean,false) OR coalesce((payload->>'auto_analyze')::boolean,false)))"))
        .fetch_one(&mut *tx).await?;
    tx.commit().await?;
    if due {
        singleton(db, "inbox", "lumen.inbox.process", "lumen-inbox-process").await?;
    }
    mail_due(db).await?;
    if crate::calendar_sync::enqueue(db).await? {
        singleton(
            db,
            "calendar-sync",
            "lumen.calendar.sync",
            "lumen-calendar-sync",
        )
        .await?;
    }
    if flag("LUMEN_DOCUMENT_PREPARATION") && documents.due(db).await? {
        let began = Instant::now();
        let found = db.document_enqueue().await;
        *documents = Pace::after(began, found.as_ref().is_ok_and(|(_, work)| *work));
        found?;
    }
    Ok(())
}

/// The kinds of event that only say that something happened: once the routines that wait for them have seen them,
/// nothing reads them again. Every other kind is read later (the history of a file or a run, the device sync of files
/// and memory, the trail of a project) and stays.
const PASSING: [&str; 9] = [
    "chat.message",
    "meeting.ended",
    "chat.changed",
    "mail.received",
    "inbox.changed",
    "calendar.changed",
    "notification.created",
    "notification.changed",
    "photos.changed",
];
/// How many events one step looks at: a large stock goes in many short statements.
const PORTION: i64 = 2000;

/// One portion of the events after `after`: those of a passing kind that are older than 14 days and processed go.
/// Processed: no routine that is switched on still has it ahead of it (`routines.last_event`; switching one on starts
/// at that moment) or in the range its last start has not finished (`engine_trace.arrived`). The newest event of an owner stays, so that no reader's place is ever ahead of the server.
/// Returns where the next portion begins (0: no old event is left to look at) and how many went.
async fn forget_events(db: &Database, after: i64) -> Result<(i64, i64), ApiError> {
    let mut tx = db.worker_transaction().await?;
    let done: (i64, i64) = sqlx::query_as("WITH page AS MATERIALIZED (SELECT id,created<now()-interval '14 days' AS old FROM events WHERE id>$1 ORDER BY id LIMIT $2),
        gone AS (DELETE FROM events e WHERE e.id=ANY(ARRAY(SELECT id FROM page WHERE old)) AND e.kind=ANY($3)
          AND (SELECT n.id FROM events n WHERE n.data_owner=e.data_owner ORDER BY n.id DESC LIMIT 1)>e.id
          AND NOT EXISTS(SELECT 1 FROM routines r WHERE r.enabled AND r.ended IS NULL
            AND least(r.last_event,(SELECT CASE WHEN t.state<>'completed' THEN (t.engine_trace#>>'{arrived,from}')::bigint END
              FROM tasks t WHERE t.routine_id=r.id AND NOT t.manual_run ORDER BY t.created DESC,t.id DESC LIMIT 1))<e.id
            AND (r.trigger=e.kind OR r.only_new AND r.trigger IN ('interval','schedule') AND e.kind=ANY($4))
            AND (e.kind NOT IN ('chat.message','meeting.ended') OR e.payload->>'routine'=r.id::text)
            AND (r.user_id=e.owner_user_id OR e.owner_project_id IS NOT NULL AND lumen_data_actor_role(e.data_owner,r.user_id) IS NOT NULL))
          RETURNING 1)
        SELECT CASE WHEN count(*)=$2 AND bool_or(old) THEN max(id) ELSE 0 END,(SELECT count(*) FROM gone) FROM page")
        .bind(after)
        .bind(PORTION)
        .bind(&PASSING[..])
        .bind(&crate::routine_jobs::NEWS[..])
        .fetch_one(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(done)
}

/// Jobs of a pruned worker were cut off mid-body. Bodies fence on task state or are
/// idempotent, so a bounded retry finishes them; repeated crashes end as failed.
pub(crate) async fn stalled(db: &Database) -> Result<usize, ApiError> {
    let mut tx = db.worker_transaction().await?;
    sqlx::query("SELECT procrastinate_prune_stalled_workers_v1(30)")
        .execute(&mut *tx)
        .await?;
    // Every queue, like Procrastinate's stalled-job query: the row returns to its own owner.
    let rows: Vec<(i64, i32)> = sqlx::query_as("SELECT id,attempts FROM procrastinate_jobs WHERE status='doing' AND worker_id IS NULL ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 50")
        .fetch_all(&mut *tx).await?;
    for (id, attempts) in &rows {
        if *attempts < jobs::ATTEMPTS {
            sqlx::query("SELECT procrastinate_retry_job_v2($1,NULL,NULL,NULL,NULL)")
                .bind(id)
                .execute(&mut *tx)
                .await?;
        } else {
            sqlx::query("SELECT procrastinate_finish_job_v1($1,'failed',false)")
                .bind(id)
                .execute(&mut *tx)
                .await?;
        }
    }
    tx.commit().await?;
    Ok(rows.len())
}

fn connector_base() -> Option<String> {
    let base = std::env::var("LUMEN_VAULT_CONNECTOR_URL")
        .unwrap_or_else(|_| "http://127.0.0.1:8090".into())
        .trim_end_matches('/')
        .to_owned();
    let url = reqwest::Url::parse(&base).ok()?;
    (matches!(url.scheme(), "http" | "https")
        && url.host_str().is_some()
        && url.username().is_empty()
        && url.password().is_none()
        && url.path() == "/"
        && url.query().is_none()
        && url.fragment().is_none())
    .then_some(base)
}

fn client() -> Option<reqwest::Client> {
    static CLIENT: std::sync::OnceLock<Option<reqwest::Client>> = std::sync::OnceLock::new();
    CLIENT
        .get_or_init(|| {
            reqwest::Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .retry(reqwest::retry::never())
                .build()
                .ok()
        })
        .clone()
}

/// Signed internal routine operation on the API process, which owns ephemeral Vault grants.
/// The error is the HTTP status (0 when the native API was unreachable).
pub(crate) async fn routine_job(mut operation: Value, seconds: u64) -> Result<Value, u16> {
    operation["purpose"] = json!("routine-job");
    let ticket = crate::service_config::encrypt(&operation).map_err(|_| 0u16)?;
    let base = connector_base().ok_or(0u16)?;
    let response = client()
        .ok_or(0u16)?
        .post(base + "/api/internal/routine-job")
        .bearer_auth(ticket)
        .timeout(Duration::from_secs(seconds))
        .watched()
        .send()
        .await
        .map_err(|_| 0u16)?;
    let status = response.status().as_u16();
    let body = response.bytes().await.map_err(|_| 0u16)?;
    if body.len() > 1024 * 1024 {
        return Err(502);
    }
    let value: Value = serde_json::from_slice(&body).map_err(|_| 0u16)?;
    if status != 200 || !value.is_object() {
        return Err(if status == 200 { 502 } else { status });
    }
    Ok(value)
}

/// One signed operation on the API's internal route `purpose`, which holds in-memory grants
/// (Vault sessions) that this process does not have.
pub(crate) async fn internal(
    mut operation: Value,
    seconds: u64,
    down: &'static str,
) -> Result<Value, ApiError> {
    let gone = || ApiError(axum::http::StatusCode::SERVICE_UNAVAILABLE, down);
    // The API gives up after `seconds` and says so; this side waits a little longer for that.
    operation["purpose"] = json!("source-proposal");
    operation["seconds"] = json!(seconds);
    let ticket = crate::service_config::encrypt(&operation)?;
    let response = client()
        .ok_or_else(gone)?
        .post(connector_base().ok_or_else(gone)? + "/api/internal/source-proposal")
        .bearer_auth(ticket)
        .timeout(Duration::from_secs(seconds + 2))
        .watched()
        .send()
        .await
        .map_err(|_| gone())?;
    let status = response.status();
    let raw = response.bytes().await.map_err(|_| gone())?;
    if raw.len() > 1024 * 1024 {
        return Err(gone());
    }
    let value: Value = serde_json::from_slice(&raw).map_err(|_| gone())?;
    if status != axum::http::StatusCode::OK || !value.is_object() {
        let status = if status.is_client_error() || status.is_server_error() {
            status
        } else {
            axum::http::StatusCode::SERVICE_UNAVAILABLE
        };
        return Err(crate::api::carried(
            status,
            value["detail"]
                .as_str()
                .filter(|d| d.chars().count() <= 500)
                .unwrap_or(""),
            down,
        ));
    }
    Ok(value)
}

/// Archived entries and inactive accounts lose their private Code runtime processes; an entry deleted for good its
/// project folder too, and then the row that still named it.
pub(crate) async fn reconcile(db: &Database) -> Result<usize, ApiError> {
    let token = crate::code_preview::runtime_token();
    if token.len() < 32 {
        return Ok(0);
    }
    let mut tx = db.worker_transaction().await?;
    let rows: Vec<(Uuid, Uuid, bool)> = sqlx::query_as(
        "SELECT p.owner_id,p.entry_id,e.purged IS NOT NULL FROM code_native_projects p
        JOIN code_library e ON e.id=p.entry_id JOIN users u ON u.id=p.owner_id
        WHERE e.archived OR NOT u.active FOR SHARE OF e,u",
    )
    .fetch_all(&mut *tx)
    .await?;
    if !rows.is_empty() {
        let stop: Vec<[String; 2]> = rows
            .iter()
            .map(|(owner, entry, _)| [owner.to_string(), entry.to_string()])
            .collect();
        let gone: Vec<Uuid> = rows.iter().filter(|r| r.2).map(|r| r.1).collect();
        let remove: Vec<[String; 2]> = rows
            .iter()
            .filter(|r| r.2)
            .map(|(owner, entry, _)| [owner.to_string(), entry.to_string()])
            .collect();
        let sent = match client() {
            Some(client) => client
                .post(crate::code_preview::runtime_url("/reconcile"))
                .bearer_auth(&token)
                .timeout(Duration::from_secs(10))
                .header("content-type", "application/json")
                .body(json!({ "stop": stop, "remove": remove }).to_string())
                .watched()
                .send()
                .await
                .ok()
                .filter(|r| r.status().is_success()),
            None => None,
        };
        match sent {
            None => log("code.runtime.cleanup_unavailable", ""),
            Some(answer) => {
                let removed = answer
                    .bytes()
                    .await
                    .ok()
                    .and_then(|body| serde_json::from_slice::<Value>(&body).ok())
                    .is_some_and(|body| body["removed"] == true);
                if removed && !gone.is_empty() {
                    sqlx::query("DELETE FROM code_native_projects WHERE entry_id=ANY($1)")
                        .bind(&gone)
                        .execute(&mut *tx)
                        .await?;
                }
            }
        }
    }
    tx.commit().await?;
    Ok(rows.len())
}

fn executable(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    path.metadata()
        .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
}

fn env_path(name: &str, fallback: &str) -> std::path::PathBuf {
    std::env::var_os(name)
        .unwrap_or_else(|| fallback.into())
        .into()
}

/// Automatic Photos work for enabled libraries, independent of open clients.
pub(crate) async fn photo_tick(
    db: &Database,
    open: &mut crate::photo_producer::Open,
) -> Result<bool, ApiError> {
    if !flag("LUMEN_PHOTO_PREVIEWS")
        || !executable(&env_path("LUMEN_PHOTO_BIN", "/usr/local/bin/lumen-media"))
    {
        return Ok(false);
    }
    crate::photo_producer::produce(db, crate::photo_catalog::models_ready(false), open).await
}

async fn cleanup(shared: &Shared, rows: Vec<(Uuid, String)>) {
    // r24: every body that keeps scratch is native; nothing is left to the bridged body.
    for (id, kind) in &rows {
        // Formatted project turns use the ordinary assistant queue.
        if kind == "assistant" {
            crate::taskexec_audio::cleanup("project-output-jobs", *id);
            crate::taskexec_audio::cleanup("voice-jobs", *id);
        }
        match kind.as_str() {
            "transcription" => crate::taskexec_audio::cleanup("speech-jobs", *id),
            "speech" => crate::taskexec_audio::cleanup("voice-jobs", *id),
            kind if kind.starts_with("photo_") => {
                report(
                    "cleanup",
                    crate::taskexec_photo::cleanup(&shared.db, *id).await,
                );
            }
            _ => {}
        }
    }
    report(
        "cleanup",
        crate::taskexec_photo::cleanup_finished(&shared.db).await,
    );
}

pub(crate) fn report<T>(step: &str, result: Result<T, ApiError>) -> Option<T> {
    result
        .map_err(|error| {
            log(
                "worker.step_failed",
                &format!("{step}: {}", error.0.as_u16()),
            )
        })
        .ok()
}

/// Everything the retired `_dispatch_pending` did, as separate steps.
async fn pending(shared: &Shared, documents: &mut Pace) {
    let db = &shared.db;
    report("heartbeat", heartbeat(db).await);
    report("outbox", dispatch_outbox(db).await);
    if let Some(rows) = report("recover", recover(db).await) {
        cleanup(shared, rows).await;
    }
    report("subtasks", crate::subtask::tick(db).await);
    report("housekeeping", housekeeping(db, documents).await);
}

/// The clock's order for the routines: with the places runs have here, which looks share (`look`).
fn tick_order() -> Value {
    json!({"operation":"tick","places":super::jobs::places()})
}

async fn routines() {
    if let Err(status) = routine_job(tick_order(), 275).await {
        log("routine_clock_unavailable", &status.to_string());
    }
}

#[derive(Default)]
struct CatchUp {
    rereading: bool,
    collecting: Option<tokio::task::JoinHandle<bool>>,
}

async fn tick(
    shared: &Arc<Shared>,
    count: u64,
    runtime: &mut Option<tokio::task::JoinHandle<()>>,
    routine: &mut Option<tokio::task::JoinHandle<()>>,
    forgotten: &mut i64,
    backlog: &mut CatchUp,
    documents: &mut Pace,
) {
    pending(shared, documents).await;
    // Beside the clock, one at a time: the routine tick may wait (for Lumen's computer, for a source), and jobs
    // keep being handed out meanwhile.
    if routine.as_ref().is_none_or(|t| t.is_finished()) {
        *routine = Some(tokio::spawn(routines()));
    }
    report("devices", super::devices::tick(&shared.db).await);
    // A meeting set for a time comes to it.
    report("meetings", crate::chat_meetings::begin(&shared.db).await);
    // Old events: once an hour from the front, then one portion with every tick until through.
    if (*forgotten > 0 || count % 1800 == 1)
        && let Some((next, _)) = report("events", forget_events(&shared.db, *forgotten).await)
    {
        *forgotten = next;
    }
    if count % 1800 == 1 {
        report("versions", crate::notes::thin_versions(&shared.db).await);
    }
    if count.is_multiple_of(5) {
        report("requests", crate::service_calls::lapse(&shared.db).await);
        report("stalled", stalled(&shared.db).await);
        if runtime.as_ref().is_none_or(|t| t.is_finished()) {
            let shared = shared.clone();
            *runtime = Some(tokio::spawn(async move {
                report("reconcile", reconcile(&shared.db).await);
            }));
        }
    }
    // Languages changed or an old reading of a format: at the start and once a minute, and at the
    // next tick again while there was a whole portion of them.
    if (backlog.rereading || count % 30 == 1) && flag("LUMEN_DOCUMENT_PREPARATION") {
        let reread = shared.db.document_reread().await;
        backlog.rereading = report("housekeeping", reread.map_err(ApiError::from)) == Some(true);
    }
    // Beside the clock too: a slow storage place must not hold up the rest. After a whole portion the next at once.
    if (backlog.collecting.as_ref()).is_none_or(|run| run.is_finished()) {
        let whole = match backlog.collecting.take() {
            Some(run) => run.await.unwrap_or_default(),
            None => false,
        };
        if whole || count.is_multiple_of(30) {
            let shared = shared.clone();
            backlog.collecting = Some(tokio::spawn(async move {
                report("storage", super::storage::collect(&shared.db).await)
                    == Some(super::storage::BATCH)
            }));
        }
    }
    if count.is_multiple_of(30) {
        report(
            "dates",
            crate::taskexec_inbox::dates(&shared.db, jiff::Timestamp::now()).await,
        );
        report("engines", crate::engine_process::sweep(&shared.db).await);
        report(
            "updates",
            crate::server_updates::notify_administrators(&shared.db).await,
        );
    }
}

pub(super) async fn leader(url: &str) -> Option<PgConnection> {
    let options = crate::access::connect_options(url).ok()?;
    let mut connection = PgConnection::connect_with(&options).await.ok()?;
    let acquired: bool = sqlx::query_scalar("SELECT pg_try_advisory_lock(hashtextextended($1,0))")
        .bind(CLOCK_LOCK)
        .fetch_one(&mut connection)
        .await
        .ok()?;
    acquired.then_some(connection)
}

/// Ticks every two seconds while this process holds the session-level clock lock.
pub(crate) async fn run(shared: Arc<Shared>, mut stopped: watch::Receiver<bool>) {
    let mut count = 0u64;
    let mut runtime = None;
    let mut routine = None;
    let mut forgotten = 0;
    let mut backlog = CatchUp::default();
    let mut documents = Pace::default();
    let mut lock: Option<PgConnection> = None;
    // The watches of the mailboxes go with the clock: one worker holds them, and they end when it stops.
    let mut watches = mail_watch::Watches::default();
    while !*stopped.borrow() {
        // Given up well before the database gives up a silent session (`access::connect_options`, about a minute):
        // cut off between two steps, this clock stops before the next one can lead.
        if let Some(connection) = lock.as_mut()
            && !matches!(
                tokio::time::timeout(
                    Duration::from_secs(20),
                    sqlx::query("SELECT 1").execute(&mut *connection)
                )
                .await,
                Ok(Ok(_))
            )
        {
            lock = None;
        }
        if lock.is_none() {
            // Bounded too: where packets are dropped a connect hangs for minutes, and the mail watches would go on.
            lock = tokio::time::timeout(Duration::from_secs(10), leader(&shared.url))
                .await
                .ok()
                .flatten();
        }
        if let Some(connection) = lock.as_mut() {
            count += 1;
            let work = tick(
                &shared,
                count,
                &mut runtime,
                &mut routine,
                &mut forgotten,
                &mut backlog,
                &mut documents,
            );
            saying_it_lives(connection, work).await;
            report("mail_watch", watches.keep(&shared.db).await);
        } else {
            watches.stop();
        }
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(2)) => {}
            _ = stopped.wait_for(|stop| *stop) => break,
        }
    }
    drop(watches);
    for running in [runtime, routine].into_iter().flatten() {
        let _ = running.await;
    }
    if let Some(running) = backlog.collecting {
        let _ = running.await;
    }
    if let Some(connection) = lock {
        let _ = connection.close().await;
    }
}

/// Hands out new work the moment it is entered (`lumen_outbox`, migration 289); the clock's tick finds the same work
/// without a notification. The row locks of the dispatch keep both from handing out one task twice.
pub(crate) async fn dispatch(shared: Arc<Shared>, mut stopped: watch::Receiver<bool>) {
    loop {
        tokio::select! {
            _ = shared.outbox.notified() => {}
            _ = stopped.wait_for(|stop| *stop) => break,
        }
        report("outbox", dispatch_outbox(&shared.db).await);
    }
}

/// Discover uploads even if nobody has opened Photos; a finished photo job wakes it early.
pub(crate) async fn photos(shared: Arc<Shared>, mut stopped: watch::Receiver<bool>) {
    let mut open = crate::photo_producer::Open::default();
    while !*stopped.borrow() {
        let began = Instant::now();
        if report("photos", photo_tick(&shared.db, &mut open).await) == Some(true) {
            report("outbox", dispatch_outbox(&shared.db).await);
        }
        tokio::select! {
            _ = shared.photos.notified() => {}
            // One reader. Rest at least as long as the read, including the copy and database work.
            _ = tokio::time::sleep(if open.refreshing {began.elapsed()} else {Duration::from_secs(2)}) => {}
            _ = stopped.wait_for(|stop| *stop) => break,
        }
    }
}

pub(crate) async fn healthy(db: &Database) -> bool {
    let Ok(mut tx) = db.worker_transaction().await else {
        return false;
    };
    sqlx::query_scalar::<_, bool>(
        "SELECT seen>now()-interval '45 seconds' FROM service_health WHERE name='worker'",
    )
    .fetch_optional(&mut *tx)
    .await
    .ok()
    .flatten()
    .unwrap_or(false)
}

/// One explicit step without the clock lock; row locks keep parallel steps exclusive.
pub(crate) async fn once(shared: &Shared, step: &str) -> Result<Value, Box<dyn std::error::Error>> {
    let db = &shared.db;
    let failed = |e: ApiError| format!("{step} failed: {} {}", e.0.as_u16(), e.1);
    Ok(match step {
        "tick" => {
            pending(shared, &mut Pace::default()).await;
            json!({"step": step})
        }
        "heartbeat" => {
            heartbeat(db).await.map_err(failed)?;
            json!({"step": step})
        }
        "outbox" => json!({"dispatched": dispatch_outbox(db).await.map_err(failed)?}),
        "recover" => {
            let rows = recover(db).await.map_err(failed)?;
            let listed = rows
                .iter()
                .map(|(id, kind)| json!({"id": id.to_string(), "kind": kind}))
                .collect::<Vec<_>>();
            // As in a running worker: the scratch of interrupted bodies goes with their recovery.
            cleanup(shared, rows).await;
            json!({"recovered": listed})
        }
        "housekeeping" => {
            housekeeping(db, &mut Pace::default())
                .await
                .map_err(failed)?;
            json!({"step": step})
        }
        "subtasks" => {
            let (stopped, continued) = crate::subtask::tick(db).await.map_err(failed)?;
            json!({"stopped": stopped, "continued": continued})
        }
        "devices" => json!({"scheduled": super::devices::tick(db).await.map_err(failed)?}),
        "meetings" => json!({"begun": crate::chat_meetings::begin(db).await.map_err(failed)?}),
        "dates" => {
            crate::taskexec_inbox::dates(db, jiff::Timestamp::now())
                .await
                .map_err(failed)?;
            json!({"step": step})
        }
        // taskexec: one `lumen.inbox.process` body run.
        "inbox" => {
            crate::taskexec_inbox::process(db, &Default::default())
                .await
                .map_err(failed)?;
            json!({"step": step})
        }
        // taskexec: one `lumen.execute` body run without its queue job.
        #[cfg(debug_assertions)]
        step if step.starts_with("execute:") => {
            let mut parts = step[8..].split(':');
            let task = parts
                .next()
                .and_then(|v| Uuid::parse_str(v).ok())
                .ok_or("Invalid task step")?;
            let generation = parts
                .next()
                .and_then(|v| v.parse().ok())
                .ok_or("Invalid task step")?;
            crate::taskexec::execute(db, task, generation)
                .await
                .map_err(failed)?;
            json!({"ran": "native"})
        }
        "photos" => {
            json!({"created": photo_tick(db, &mut Default::default()).await.map_err(failed)?, "places": jobs::photo_places()})
        }
        step if step.starts_with("events:") => {
            let after = step[7..].parse().map_err(|_| "Invalid events step")?;
            let (next, deleted) = forget_events(db, after).await.map_err(failed)?;
            json!({"next": next, "deleted": deleted})
        }
        "versions" => json!({"deleted": crate::notes::thin_versions(db).await.map_err(failed)?}),
        "storage" => json!({"collected": super::storage::collect(db).await.map_err(failed)?}),
        "engines" => json!({"removed": crate::engine_process::sweep(db).await.map_err(failed)?}),
        "requests" => {
            let (declined, unclear) = crate::service_calls::lapse(db).await.map_err(failed)?;
            json!({"declined": declined, "unclear": unclear})
        }
        "updates" => {
            crate::server_updates::notify_administrators(db)
                .await
                .map_err(failed)?;
            json!({"notified": true})
        }
        "reconcile" => json!({"stopped": reconcile(db).await.map_err(failed)?}),
        "stalled" => json!({"recovered": stalled(db).await.map_err(failed)?}),
        "routines" => match routine_job(tick_order(), 275).await {
            Ok(value) => value,
            Err(status) => return Err(format!("routines failed: {status}").into()),
        },
        "mail-due" => {
            json!({"result": db.inbox_sync_enqueue().await.map_err(ApiError::from).map_err(failed)?})
        }
        "calendar-due" => {
            json!({"result": crate::calendar_sync::enqueue(db).await.map_err(failed)?})
        }
        step if step == "mail"
            || step.starts_with("mail:")
            || step == "calendar"
            || step.starts_with("calendar:") =>
        {
            let (name, account) = step
                .split_once(':')
                .map_or((step, None), |(n, a)| (n, Some(a)));
            let account = account
                .map(Uuid::parse_str)
                .transpose()
                .map_err(|_| "Invalid account step")?;
            let work = if name == "mail" {
                crate::due_work::Work::Mail
            } else {
                crate::due_work::Work::Calendar
            };
            json!({"result": crate::due_work::one(db, work, account).await.map_err(failed)?})
        }
        "documents" => {
            db.document_reread()
                .await
                .map_err(ApiError::from)
                .map_err(failed)?;
            json!({"enqueued": db.document_enqueue().await.map_err(ApiError::from).map_err(failed)?.0})
        }
        step if step.starts_with("document:") => {
            let mut parts = step["document:".len()..].splitn(2, ':');
            let file = parts.next().and_then(|v| Uuid::parse_str(v).ok());
            let offset = parts.next().map_or(Ok(0), str::parse::<i32>);
            let (Some(file), Ok(offset)) = (file, offset) else {
                return Err("Invalid document step".into());
            };
            crate::document_jobs::prepare(db, file, offset)
                .await
                .map_err(failed)?
        }
        step if step.starts_with("drain:") => {
            json!({"processed": jobs::drain(shared, &step["drain:".len()..]).await?})
        }
        _ => return Err("Unknown worker step".into()),
    })
}

#[test]
fn a_look_over_all_files_rests_in_proportion_to_what_it_took() {
    let took = Duration::from_millis(400);
    let look = |busy| Pace {
        began: Some(Instant::now()),
        took,
        busy,
    };
    for (since, idle, busy) in [
        (took * 9, Some(false), Some(false)),
        (took * 10, None, Some(true)),
        (took * 99, None, Some(true)),
        (took * 100, Some(true), Some(true)),
    ] {
        assert_eq!(look(false).at(since), idle);
        assert_eq!(look(true).at(since), busy);
    }
}
