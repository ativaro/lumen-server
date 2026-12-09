//! Queue owners. Every Procrastinate task name used by Lumen is claimed here; nothing else
//! consumes `procrastinate_jobs`. Every body is native.
use super::{Shared, log};
use crate::engine_process::ENGINES;
use crate::queue::{Claim, Error, Outcome, Queue};
use serde_json::{Value, json};
use std::{sync::Arc, time::Duration};
use tokio::sync::{Notify, OwnedSemaphorePermit, Semaphore, watch};
use uuid::Uuid;

pub(crate) struct Spec {
    pub(crate) queue: &'static str,
    pub(crate) tasks: &'static [&'static str],
    concurrency: usize,
    /// Housekeeping jobs are deleted after finishing, as the retired worker configured them.
    delete: bool,
}

/// Retries of an explicitly retryable job, and of jobs whose body never answered.
pub(crate) const ATTEMPTS: i32 = 3;

/// Runs at once at most (`LUMEN_JOB_CONCURRENCY`). Every place takes about half a GiB of the worker's memory and holds
/// two of the database's connections.
// a ceiling against a typo, not a capacity statement: above it PostgreSQL's 100 connections come first.
const PLACES: usize = 16;

pub(crate) fn specs() -> Vec<Spec> {
    let default = std::env::var("LUMEN_JOB_CONCURRENCY")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(1)
        .clamp(1, PLACES);
    vec![
        Spec {
            queue: "default",
            tasks: &["lumen.execute", "lumen.memory.learn"],
            concurrency: default,
            delete: false,
        },
        Spec {
            queue: "photo-previews",
            tasks: &["lumen.execute"],
            concurrency: 1,
            delete: false,
        },
        Spec {
            queue: "watch-sources",
            tasks: &["lumen.watch.capture"],
            concurrency: 2,
            delete: true,
        },
        Spec {
            queue: "inbox",
            tasks: &["lumen.inbox.process"],
            concurrency: 1,
            delete: true,
        },
        Spec {
            queue: "inbox-sync",
            tasks: &["lumen.inbox.sync"],
            concurrency: 1,
            delete: true,
        },
        Spec {
            queue: "calendar-sync",
            tasks: &["lumen.calendar.sync"],
            concurrency: 1,
            delete: true,
        },
        Spec {
            queue: "document-previews",
            tasks: &["lumen.document.prepare"],
            concurrency: 1,
            delete: true,
        },
    ]
}

/// A job's place among the jobs its queue answers at once. Dropping it lets the next one start.
struct Place {
    permit: Option<OwnedSemaphorePermit>,
    wake: Arc<Notify>,
}
impl Drop for Place {
    fn drop(&mut self) {
        self.permit = None;
        self.wake.notify_waiters();
    }
}

enum Result_ {
    Done,
    Failed,
    /// Retry only bodies that are safe to repeat: they fence on task state or are idempotent.
    Retry,
}

fn task_args(claim: &Claim) -> Option<(Uuid, i64)> {
    let args = claim.args();
    let id = Uuid::parse_str(args["task_id"].as_str()?).ok()?;
    let generation = match &args["generation"] {
        Value::Null => 1,
        value => value.as_i64().filter(|g| *g > 0)?,
    };
    Some((id, generation))
}

async fn body(shared: &Shared, claim: &Claim, place: impl Send) -> Result_ {
    match claim.task() {
        "lumen.execute" => {
            let Some((task, generation)) = task_args(claim) else {
                return Result_::Failed;
            };
            let Ok(generation) = i32::try_from(generation) else {
                return Result_::Failed;
            };
            match crate::taskexec::execute(&shared.db, task, generation).await {
                Ok(()) => Result_::Done,
                Err(_) => Result_::Failed,
            }
        }
        // taskexec: the pass settles its own outcome on the task; it is never repeated.
        "lumen.memory.learn" => {
            let Some((task, Ok(generation))) =
                task_args(claim).map(|(task, generation)| (task, i32::try_from(generation)))
            else {
                return Result_::Failed;
            };
            match crate::taskexec_learning::job(&shared.db, task, generation, place).await {
                Ok(()) => Result_::Done,
                Err(_) => Result_::Failed,
            }
        }
        // taskexec: the queue keeps one run at a time; failures were not retried before either.
        "lumen.inbox.process" => match crate::taskexec_inbox::process(&shared.db).await {
            Ok(()) => Result_::Done,
            Err(error) => {
                log("inbox.process_failed", &error.0.as_u16().to_string());
                Result_::Failed
            }
        },
        "lumen.watch.capture" => {
            let args = claim.args();
            let (Some(id), Some(revision)) =
                (args["routine_id"].as_str(), args["revision"].as_i64())
            else {
                return Result_::Failed;
            };
            let mut operation = json!({"operation":"probe","id":id,"revision":revision});
            if let Some(occurrence) = args["occurrence"].as_str() {
                operation["occurrence"] = json!(occurrence);
            }
            match super::clock::routine_job(operation, 275).await {
                Ok(_) => Result_::Done,
                // Every native refusal or transport failure was retryable (`HTTPException`).
                Err(_) => Result_::Retry,
            }
        }
        "lumen.inbox.sync" => match crate::inbox_sync_job::process(&shared.db, None).await {
            Ok(_) => Result_::Done,
            Err(_) => Result_::Failed,
        },
        "lumen.calendar.sync" => match crate::calendar_sync::process(&shared.db, None).await {
            Ok(_) => Result_::Done,
            Err(_) => Result_::Failed,
        },
        "lumen.document.prepare" => {
            let args = claim.args();
            let Some(file) = args["file_id"]
                .as_str()
                .and_then(|v| Uuid::parse_str(v).ok())
            else {
                return Result_::Failed;
            };
            let offset = args["offset"].as_i64().unwrap_or(0);
            let Ok(offset) = i32::try_from(offset) else {
                return Result_::Failed;
            };
            match crate::document_jobs::prepare(&shared.db, file, offset).await {
                Ok(_) => Result_::Done,
                Err(_) => Result_::Failed,
            }
        }
        _ => Result_::Failed,
    }
}

async fn acknowledge(queue: &Queue, claim: &Claim, result: Result_, delete: bool) {
    let checkpoint = match queue.checkpoint(claim).await {
        Ok(checkpoint) => checkpoint,
        Err(error) => {
            // A pruned owner leaves the row to stalled-job recovery; never acknowledge twice.
            log("queue.acknowledge_lost", &format!("{error:?}"));
            return;
        }
    };
    let outcome = if checkpoint.cancelled() {
        checkpoint.finish_with(Outcome::Aborted, delete).await
    } else {
        match result {
            Result_::Done => checkpoint.finish_with(Outcome::Succeeded, delete).await,
            Result_::Retry if claim.attempt() < ATTEMPTS => checkpoint.retry_after(2).await,
            Result_::Retry | Result_::Failed => {
                checkpoint.finish_with(Outcome::Failed, delete).await
            }
        }
    };
    if let Err(error) = outcome {
        log("queue.acknowledge_failed", &format!("{error:?}"));
    }
}

/// One claim: abort before the body if requested, heartbeat while it runs, then acknowledge.
pub(crate) async fn process(
    shared: &Shared,
    queue: &Queue,
    claim: Claim,
    delete: bool,
    place: impl Send,
) {
    match queue.checkpoint(&claim).await {
        Ok(checkpoint) if checkpoint.cancelled() => {
            if let Err(error) = checkpoint.finish_with(Outcome::Aborted, delete).await {
                log("queue.abort_failed", &format!("{error:?}"));
            }
            return;
        }
        Ok(checkpoint) => drop(checkpoint),
        Err(error) => {
            log("queue.claim_lost", &format!("{error:?}"));
            return;
        }
    }
    let work = body(shared, &claim, place);
    tokio::pin!(work);
    let result = loop {
        tokio::select! {
            result = &mut work => break result,
            _ = tokio::time::sleep(Duration::from_secs(10)) => {
                if queue.heartbeat().await.is_err() {
                    log("queue.heartbeat_failed", claim.task());
                }
            }
        }
    };
    acknowledge(queue, &claim, result, delete).await;
}

async fn consume(
    shared: Arc<Shared>,
    spec: &'static Spec,
    places: Arc<Semaphore>,
    wake: Arc<Notify>,
    mut stopped: watch::Receiver<bool>,
) {
    let mut queue = None;
    let mut beat = std::time::Instant::now();
    while !*stopped.borrow() {
        if queue.is_none() {
            match Queue::connect_tasks(&shared.url, spec.queue, spec.tasks, 2).await {
                Ok(value) => queue = Some(value),
                Err(_) => {
                    tokio::select! {
                        _ = tokio::time::sleep(Duration::from_secs(5)) => {}
                        _ = stopped.wait_for(|stop| *stop) => break,
                    }
                    continue;
                }
            }
        }
        let current = queue.as_ref().expect("connected queue");
        // Created before the look into the queue: what arrives during it still wakes this consumer.
        let woken = wake.notified();
        // Without a free place nothing is claimed; the consumer only keeps its registration.
        let claimed = match places.clone().try_acquire_owned() {
            Ok(permit) => current.claim().await.map(|claim| {
                claim.map(|claim| {
                    let place = Place {
                        permit: Some(permit),
                        wake: wake.clone(),
                    };
                    (claim, place)
                })
            }),
            Err(_) => Ok(None),
        };
        let idle = match claimed {
            Ok(Some((claim, place))) => {
                process(&shared, current, claim, spec.delete, place).await;
                if spec.queue == "photo-previews" {
                    shared.photos.notify_one();
                }
                false
            }
            Ok(None) => {
                if beat.elapsed() >= Duration::from_secs(10) {
                    beat = std::time::Instant::now();
                    if current.heartbeat().await == Err(Error::LostOwnership) {
                        queue = None;
                    }
                }
                true
            }
            Err(Error::LostOwnership) => {
                queue = None;
                true
            }
            Err(error) => {
                log("queue.claim_failed", &format!("{}: {error:?}", spec.queue));
                true
            }
        };
        if idle {
            tokio::select! {
                _ = woken => {}
                _ = tokio::time::sleep(Duration::from_secs(2)) => {}
                _ = stopped.wait_for(|stop| *stop) => break,
            }
        }
    }
    if let Some(queue) = queue {
        let _ = queue.close().await;
    }
}

/// `--once drain:QUEUE`: claim and finish every available job of one queue, then stop.
pub(crate) async fn drain(
    shared: &Shared,
    name: &str,
) -> Result<usize, Box<dyn std::error::Error>> {
    let spec = specs()
        .into_iter()
        .find(|s| s.queue == name)
        .ok_or("Unknown queue")?;
    let queue = Queue::connect_tasks(&shared.url, spec.queue, spec.tasks, 2)
        .await
        .map_err(|e| format!("{e:?}"))?;
    let mut processed = 0;
    while let Some(claim) = queue.claim().await.map_err(|e| format!("{e:?}"))? {
        process(shared, &queue, claim, spec.delete, ()).await;
        processed += 1;
    }
    queue.close().await.map_err(|e| format!("{e:?}"))?;
    Ok(processed)
}

/// The worker's one listener: queued jobs wake the consumers, new work in the outbox its dispatch.
async fn listen(shared: Arc<Shared>, wake: Arc<Notify>, mut stopped: watch::Receiver<bool>) {
    while !*stopped.borrow() {
        if let Ok(mut listener) = sqlx::postgres::PgListener::connect(&shared.url).await
            && listener
                .listen_all(["procrastinate_any_queue_v1", "lumen_outbox"])
                .await
                .is_ok()
        {
            loop {
                tokio::select! {
                    notice = listener.recv() => match notice {
                        Ok(notice) if notice.channel() == "lumen_outbox" => shared.outbox.notify_one(),
                        Ok(_) => wake.notify_waiters(),
                        Err(_) => break,
                    },
                    _ = stopped.wait_for(|stop| *stop) => return,
                }
            }
        }
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(5)) => {}
            _ = stopped.wait_for(|stop| *stop) => return,
        }
    }
}

pub(crate) async fn start(
    shared: &Arc<Shared>,
    stopped: &watch::Receiver<bool>,
) -> Result<Vec<tokio::task::JoinHandle<()>>, Box<dyn std::error::Error>> {
    let wake = Arc::new(Notify::new());
    let mut running = vec![tokio::spawn(listen(
        shared.clone(),
        wake.clone(),
        stopped.clone(),
    ))];
    let specs: &'static [Spec] = Box::leak(specs().into_boxed_slice());
    for spec in specs {
        let places = Arc::new(Semaphore::new(spec.concurrency));
        // The queue of conversations has one consumer more than places: while one runs a learning pass, which holds no
        // place, another answers the next question. Never more jobs than there are engines.
        // from ENGINES places on learning keeps its place, as before.
        if spec.queue == "default" {
            crate::engine_process::widen(spec.concurrency);
        }
        let spare = usize::from(spec.queue == "default" && spec.concurrency < ENGINES);
        for _ in 0..spec.concurrency + spare {
            running.push(tokio::spawn(consume(
                shared.clone(),
                spec,
                places.clone(),
                wake.clone(),
                stopped.clone(),
            )));
        }
    }
    Ok(running)
}
