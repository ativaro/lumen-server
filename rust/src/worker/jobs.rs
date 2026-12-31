//! Queue owners. Every Procrastinate task name used by Lumen is claimed here; nothing else
//! consumes `procrastinate_jobs`. Every body is native.
use super::{Shared, log};
use crate::{
    due_work::Work,
    queue::{Claim, Error, Outcome, Queue},
};
use serde_json::Value;
use std::{
    sync::{Arc, LazyLock},
    time::Duration,
};
use tokio::{
    sync::{Notify, Semaphore, watch},
    task::{JoinError, JoinSet},
};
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

const MIB: u64 = 1024 * 1024;
/// What one run takes of the worker's memory: its engine and what it holds of the answer. Measured with a stand-in
/// model and no tools: 130 to 150 MiB with 3 and 16 at once; the rest is room for tools and long conversations.
const RUN: u64 = 256 * MIB;
/// What the worker needs beside its runs: 420 MiB idle (measured), and 2 GiB for the one picture or speech model that
/// runs beside them (`clock::job_of`).
const BASE: u64 = 512 * MIB;
const BESIDE: u64 = BASE + 2048 * MIB;
/// The most places a worker takes on its own, however much memory it has: as many as were measured.
pub(super) const MOST: usize = 32;

/// Runs at once: what the worker's memory carries. `LUMEN_JOB_CONCURRENCY` names another number.
pub(crate) fn places() -> usize {
    static PLACES: LazyLock<usize> = LazyLock::new(|| {
        std::env::var("LUMEN_JOB_CONCURRENCY")
            .ok()
            .and_then(|v| v.parse::<usize>().ok())
            .map_or_else(|| carried(memory()), |named| named.max(1))
    });
    *PLACES
}

/// The places a worker with this much memory takes.
pub(super) fn carried(memory: u64) -> usize {
    usize::try_from(memory.saturating_sub(BESIDE) / RUN)
        .unwrap_or(MOST)
        .clamp(1, MOST)
}

/// The memory this process may use: its control group's limit. Without one it shares the machine and takes half.
fn memory() -> u64 {
    let machine = std::fs::read_to_string("/proc/meminfo")
        .ok()
        .and_then(|text| {
            let line = text
                .lines()
                .find_map(|line| line.strip_prefix("MemTotal:"))?;
            line.split_whitespace().next()?.parse::<u64>().ok()
        })
        .map_or(0, |kib| kib.saturating_mul(1024));
    // The second place is that of the older control groups, which write a number beyond every machine for no limit.
    [
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
    ]
    .iter()
    .find_map(|path| {
        let text = std::fs::read_to_string(path).ok()?;
        text.trim().parse::<u64>().ok()
    })
    .filter(|limit| *limit < machine)
    .unwrap_or(machine / 2)
}

/// The same budget as carried(): reserve the worker and every admitted
/// foreground run first. The remaining model allowance includes one shared
/// file cache. A lane holds a resident session plus either its load buffer
/// or the working raster, which are never needed together.
fn photo_capacity(memory: u64, runs: usize, models: u64) -> usize {
    let available = memory
        .saturating_sub(BASE)
        .saturating_sub((runs as u64).saturating_mul(RUN))
        .saturating_sub(models);
    let lane = models.saturating_add(models.max(RUN));
    usize::try_from(available / lane).unwrap_or(MOST)
}

#[test]
fn photos_leave_room_for_every_admitted_run() {
    let memory = 4096 * MIB;
    let runs = carried(memory);
    assert_eq!(runs, 6);
    let models = 385 * MIB;
    let lanes = photo_capacity(memory, runs, models);
    assert!(lanes > 0);
    // Even when every model process starts at the same time.
    assert!((runs as u64) * RUN + (lanes as u64) * 2 * models + models + 512 * MIB <= memory);
    assert!(photo_capacity(memory, runs + 2, models) < lanes);
}

fn model_bytes(root: &std::path::Path) -> u64 {
    std::fs::read_dir(root)
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|entry| entry.metadata().ok())
        .filter(|m| m.is_file())
        .fold(0u64, |sum, m| sum.saturating_add(m.len()))
}

/// The process affinity and the container's CPU quota, whichever is smaller.
/// Some runtimes mount a private cgroup root, some expose the host tree
/// (which available_parallelism walks from /proc/self/cgroup).
pub(crate) fn photo_places() -> usize {
    static PHOTO: LazyLock<usize> = LazyLock::new(|| {
        let cores = std::thread::available_parallelism().map_or(1, usize::from);
        let quota = std::fs::read_to_string("/sys/fs/cgroup/cpu.max")
            .ok()
            .and_then(|line| {
                let mut fields = line.split_whitespace();
                fields
                    .next()?
                    .parse::<usize>()
                    .ok()?
                    .checked_div(fields.next()?.parse().ok()?)
            });
        let root = std::env::var_os("LUMEN_PHOTO_MODELS")
            .map_or_else(|| std::path::PathBuf::from("/opt/photo-models"), Into::into);
        let models = model_bytes(&root);
        let fits = photo_capacity(memory(), places(), models);
        cores.min(quota.unwrap_or(cores)).min(fits).clamp(1, MOST)
    });
    *PHOTO
}

/// The places one person's runs hold at once: all but a quarter, so that whoever asks next finds one free. Below four
/// places nothing is held back: the next free place still goes to whoever has fewer waiting (`clock::enqueue`).
pub(crate) fn share(places: usize) -> usize {
    (places - places / 4).max(1)
}

pub(crate) fn specs() -> Vec<Spec> {
    vec![
        Spec {
            queue: "default",
            tasks: &["lumen.execute", "lumen.look"],
            concurrency: places(),
            delete: false,
        },
        Spec {
            queue: "photo-previews",
            tasks: &["lumen.execute"],
            concurrency: photo_places(),
            delete: false,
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

/// The most database connections of one queue's claimer and its jobs.
fn connections(concurrency: usize) -> u32 {
    if concurrency > 1 { 6 } else { 2 }
}

/// Of all queues together, with more than one run at once (`database_budget`).
#[cfg(test)]
pub(crate) fn queue_connections() -> u32 {
    specs()
        .iter()
        .map(|spec| {
            connections(if matches!(spec.queue, "default" | "photo-previews") {
                2
            } else {
                spec.concurrency
            })
        })
        .sum()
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

/// The one job of a kind of account work reads until nothing is due (`crate::due_work`).
async fn synced(shared: &Shared, work: Work) -> Outcome {
    match crate::due_work::all(&shared.db, work, &shared.stopping).await {
        Ok(()) => Outcome::Succeeded,
        Err(_) => Outcome::Failed,
    }
}

async fn body(shared: &Shared, claim: &Claim) -> Outcome {
    match claim.task() {
        "lumen.look" => match crate::look::work(&shared.db, claim.args()).await {
            Ok(()) => Outcome::Succeeded,
            Err(error) => {
                log("routine.look_failed", &error.0.as_u16().to_string());
                Outcome::Failed
            }
        },
        "lumen.execute" => {
            let Some((task, generation)) = task_args(claim) else {
                return Outcome::Failed;
            };
            let Ok(generation) = i32::try_from(generation) else {
                return Outcome::Failed;
            };
            match crate::taskexec::execute(&shared.db, task, generation).await {
                Ok(()) => Outcome::Succeeded,
                Err(_) => Outcome::Failed,
            }
        }
        // taskexec: the queue keeps one run at a time; failures were not retried before either.
        "lumen.inbox.process" => {
            match crate::taskexec_inbox::process(&shared.db, &shared.stopping).await {
                Ok(()) => Outcome::Succeeded,
                Err(error) => {
                    log("inbox.process_failed", &error.0.as_u16().to_string());
                    Outcome::Failed
                }
            }
        }
        "lumen.inbox.sync" => synced(shared, Work::Mail).await,
        "lumen.calendar.sync" => synced(shared, Work::Calendar).await,
        "lumen.document.prepare" => {
            let args = claim.args();
            let Some(file) = args["file_id"]
                .as_str()
                .and_then(|v| Uuid::parse_str(v).ok())
            else {
                return Outcome::Failed;
            };
            let offset = args["offset"].as_i64().unwrap_or(0);
            let Ok(offset) = i32::try_from(offset) else {
                return Outcome::Failed;
            };
            match crate::document_jobs::prepare(&shared.db, file, offset).await {
                Ok(_) => Outcome::Succeeded,
                Err(_) => Outcome::Failed,
            }
        }
        _ => Outcome::Failed,
    }
}

async fn run_with_heartbeat(shared: &Shared, queue: &Queue, claim: &Claim) -> Outcome {
    let work = body(shared, claim);
    tokio::pin!(work);
    loop {
        tokio::select! {
            result = &mut work => break result,
            _ = tokio::time::sleep(Duration::from_secs(10)) => {
                if queue.heartbeat().await.is_err() {
                    log("queue.heartbeat_failed", claim.task());
                }
            }
        }
    }
}

/// A lost reply to a commit is safe: the next checkpoint locks only this worker's
/// still-running claim at this exact attempt. Never repeat the body for a failed write.
pub(crate) async fn process(shared: &Shared, queue: &Queue, claim: Claim, delete: bool) {
    let delete = delete || claim.task() == "lumen.look";
    let mut result = None;
    loop {
        let error = match queue.checkpoint(&claim).await {
            Ok(checkpoint) => {
                if checkpoint.cancelled() {
                    result = Some(Outcome::Aborted);
                }
                let Some(outcome) = result else {
                    drop(checkpoint);
                    result = Some(run_with_heartbeat(shared, queue, &claim).await);
                    continue;
                };
                match checkpoint.finish_with(outcome, delete).await {
                    Ok(()) => return,
                    Err(error) => error,
                }
            }
            Err(error) => error,
        };
        if error != Error::Database || shared.stopping.load(std::sync::atomic::Ordering::Relaxed) {
            log("queue.claim_lost", &format!("{error:?}"));
            return;
        }
        log("queue.acknowledge_failed", claim.task());
        tokio::time::sleep(Duration::from_secs(2)).await;
        // A full queue has no free claimer to keep its worker registered.
        if queue.heartbeat().await == Err(Error::LostOwnership) {
            return;
        }
    }
}

/// A job's panic, to be the consumer's own once the other jobs had their time: the worker treats that as its end.
fn panicked(job: Result<(), JoinError>) -> Option<Box<dyn std::any::Any + Send>> {
    job.err()
        .filter(JoinError::is_panic)
        .map(JoinError::into_panic)
}

// A manual photo uses the default queue. Only automatic photos wait here,
// including jobs the clock dispatched before the update's window opened.
async fn claim(queue: &Queue, name: &str) -> Result<Option<Claim>, Error> {
    if name == "photo-previews" && crate::server_updates::hold_photos().await {
        return Ok(None);
    }
    queue.claim().await
}

/// The one claimer of a queue: it claims while a place is free and runs the job beside the others. One connection pool
/// and one worker registration for all of them.
async fn consume(
    shared: Arc<Shared>,
    spec: &'static Spec,
    wake: Arc<Notify>,
    mut stopped: watch::Receiver<bool>,
) {
    let places = Arc::new(Semaphore::new(spec.concurrency));
    let mut running = JoinSet::new();
    let mut queue: Option<Arc<Queue>> = None;
    let mut beat = std::time::Instant::now();
    let connections = connections(spec.concurrency);
    let mut broken = None;
    while !*stopped.borrow() {
        while let Some(job) = running.try_join_next() {
            broken = broken.or(panicked(job));
        }
        if broken.is_some() {
            break;
        }
        let place = tokio::select! {
            place = places.clone().acquire_owned() => place.expect("places stay open"),
            _ = stopped.wait_for(|stop| *stop) => break,
        };
        if queue.is_none() {
            match Queue::connect_tasks(&shared.url, spec.queue, spec.tasks, connections).await {
                Ok(value) => queue = Some(Arc::new(value.per_person(share(spec.concurrency)))),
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
        // Also between jobs that follow each other without a pause: the clock takes the jobs of a worker that was
        // silent for 30 s away from it.
        if beat.elapsed() >= Duration::from_secs(10) {
            beat = std::time::Instant::now();
            if current.heartbeat().await == Err(Error::LostOwnership) {
                queue = None;
                continue;
            }
        }
        // Created before the look into the queue: what arrives during it still wakes this consumer.
        let woken = wake.notified();
        let idle = match claim(current, spec.queue).await {
            Ok(Some(claim)) => {
                let (shared, current) = (shared.clone(), current.clone());
                running.spawn(async move {
                    process(&shared, &current, claim, spec.delete).await;
                    if spec.queue == "photo-previews" {
                        shared.photos.notify_one();
                    }
                    drop(place);
                });
                false
            }
            Ok(None) => true,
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
                // A job's end frees what a waiting one was held back by (`lock`): look again at once.
                Some(job) = running.join_next() => broken = broken.or(panicked(job)),
                _ = tokio::time::sleep(Duration::from_secs(2)) => {}
                _ = stopped.wait_for(|stop| *stop) => break,
            }
        }
    }
    let rest = async {
        while let Some(job) = running.join_next().await {
            broken = broken.take().or(panicked(job));
        }
    };
    // Told to stop, the worker keeps its own time for the rest. After a panic nobody else does yet.
    let told = *stopped.borrow();
    if told {
        rest.await;
    } else {
        drop(tokio::time::timeout(Duration::from_secs(25), rest).await);
    }
    if let Some(panic) = broken {
        std::panic::resume_unwind(panic);
    }
    if let Some(queue) = queue.and_then(Arc::into_inner) {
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
    while let Some(claim) = claim(&queue, name).await.map_err(|e| format!("{e:?}"))? {
        process(shared, &queue, claim, spec.delete).await;
        processed += 1;
    }
    queue.close().await.map_err(|e| format!("{e:?}"))?;
    Ok(processed)
}

/// The worker's one listener: queued jobs wake the consumers, new work in the outbox its dispatch.
async fn listen(shared: Arc<Shared>, wake: Arc<Notify>, mut stopped: watch::Receiver<bool>) {
    while !*stopped.borrow() {
        if let Ok((_pool, mut listener)) = shared.db.push_listener().await
            && listener
                .listen_all(["procrastinate_any_queue_v1", "lumen_outbox"])
                .await
                .is_ok()
        {
            loop {
                tokio::select! {
                    notice = crate::access::heard(&mut listener) => match notice {
                        Ok(Some(notice)) if notice.channel() == "lumen_outbox" => shared.outbox.notify_one(),
                        Ok(Some(_)) => wake.notify_waiters(),
                        _ => break,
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
        if spec.queue == "default" {
            crate::engine_process::widen(spec.concurrency);
        }
        // Each place handles one claim through acknowledgement before the next is taken for it.
        running.push(tokio::spawn(consume(
            shared.clone(),
            spec,
            wake.clone(),
            stopped.clone(),
        )));
    }
    Ok(running)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn search_models_do_not_take_a_photo_lane() {
        let pins = include_str!("../../../deploy/photo-models.sha256");
        let search = pins
            .lines()
            .filter_map(|line| line.split_once("  ").map(|(_, path)| path))
            .filter(|path| {
                path.ends_with("token_table.bin")
                    || path.ends_with("text_model_n8b32.onnx")
                    || path.ends_with("tokenizer.json")
            })
            .collect::<Vec<_>>();
        assert_eq!(search.len(), 3);
        let root = tempfile::tempdir().unwrap();
        let photos = root.path().join("opt/photo-models");
        std::fs::create_dir_all(&photos).unwrap();
        std::fs::File::create(photos.join("vision"))
            .unwrap()
            .set_len(385 * MIB)
            .unwrap();
        let capacity = || photo_capacity(4096 * MIB, 6, model_bytes(&photos));
        let before = capacity();
        for path in search {
            let path = root.path().join(path);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::File::create(path)
                .unwrap()
                .set_len(100 * MIB)
                .unwrap();
        }
        assert_eq!(capacity(), before);
    }
}
