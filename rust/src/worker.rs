//! worker: the one native job owner. Clock, outbox dispatch, queue claims, heartbeat, abort and
//! crash recovery and every job body run here.
use crate::access::Database;
use std::{
    error::Error,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};
use tokio::{
    signal::unix::{SignalKind, signal},
    sync::{Notify, watch},
};

pub(crate) mod clock;
#[cfg(test)]
pub(crate) use jobs::queue_connections;
mod devices;
mod encoder;
pub(crate) mod jobs;
mod mail_watch;
mod photo_search;
mod storage;
#[cfg(test)]
mod tests;

/// One clock in the installation; a second worker replica stands by without ticking.
const CLOCK_LOCK: &str = "lumen-worker-clock";
/// Applied only when the queue tables are absent, exactly as the retired Python worker did.
const QUEUE_SCHEMA: &str = include_str!("worker/procrastinate_schema.sql");

pub(crate) struct Shared {
    pub(crate) db: Database,
    pub(crate) url: String,
    pub(crate) photos: Notify,
    /// New work waits in the outbox (`lumen_outbox`).
    pub(crate) outbox: Notify,
    /// The worker is stopping: a job that would go on as long as there is work ends now.
    pub(crate) stopping: AtomicBool,
}

fn required(name: &str) -> Result<String, Box<dyn Error>> {
    std::env::var(name).map_err(|_| format!("{name} is required").into())
}

pub(crate) fn log(event: &str, detail: &str) {
    eprintln!(
        "{}",
        serde_json::json!({"event":event,"detail":detail,"owner":"lumen-backend worker"})
    );
}

/// `log` with the step a failure happened at: a fixed name of the program, never content, names or addresses.
pub(crate) fn log_step(event: &str, detail: &str, step: &'static str) {
    eprintln!(
        "{}",
        serde_json::json!({"event":event,"detail":detail,"step":step,"owner":"lumen-backend worker"})
    );
}

async fn prepare(url: &str) -> Result<(), Box<dyn Error>> {
    use sqlx::Connection;
    let options = crate::access::connect_options(url)?;
    let mut connection = sqlx::PgConnection::connect_with(&options).await?;
    let mut tx = connection.begin().await?;
    // Concurrent first starts serialize here; the loser sees the committed schema.
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended('lumen-worker-schema',0))")
        .execute(&mut *tx)
        .await?;
    let present: bool = sqlx::query_scalar("SELECT to_regclass('procrastinate_jobs') IS NOT NULL")
        .fetch_one(&mut *tx)
        .await?;
    if !present {
        sqlx::raw_sql(QUEUE_SCHEMA).execute(&mut *tx).await?;
    }
    tx.commit().await?;
    connection.close().await?;
    Ok(())
}

/// `worker` runs until SIGTERM/SIGINT. `worker --once STEP` runs one clock step and exits;
async fn next_exit(
    tasks: &mut [tokio::task::JoinHandle<()>],
) -> (usize, Result<(), tokio::task::JoinError>) {
    let (result, index, _) = futures_util::future::select_all(tasks).await;
    (index, result)
}

/// `worker --health` checks the clock heartbeat for container health probes.
pub async fn run(arguments: &[String]) -> Result<(), Box<dyn Error>> {
    let url = required("LUMEN_DATABASE_URL")?;
    let origin = required("LUMEN_ORIGIN")?;
    if arguments == ["--health"] {
        let db = Database::connect(&url, &origin)
            .await
            .map_err(|_| "Database initialization failed")?;
        let fresh = clock::healthy(&db).await;
        db.close().await;
        return if fresh {
            Ok(())
        } else {
            Err("worker clock heartbeat is stale".into())
        };
    }
    if arguments.is_empty() {
        // r24: a worker that starts before the API still finds its schema.
        crate::migrate::run(&url).await?;
    }
    prepare(&url).await?;
    let db = Database::connect_worker(&url, &origin, jobs::places())
        .await
        .map_err(|_| "Database initialization failed")?;
    if let [flag, step] = arguments
        && flag == "--once"
    {
        let shared = Arc::new(Shared {
            db,
            url,
            photos: Notify::new(),
            outbox: Notify::new(),
            stopping: AtomicBool::new(false),
        });
        let result = clock::once(&shared, step).await;
        shared.db.close().await;
        println!("{}", result?);
        return Ok(());
    }
    if !arguments.is_empty() {
        return Err("Usage: lumen-backend worker [--once STEP|--health]".into());
    }
    // As process 1 of its container the worker reacts to a stop only with handlers of its own, also while it rests.
    let mut terminate = signal(SignalKind::terminate())?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    // An update candidate must become healthy without starting jobs before the update commits.
    while crate::server_updates::maintenance() {
        if let Err(error) = clock::heartbeat(&db).await {
            log("worker.maintenance_heartbeat", error.1);
        }
        tokio::select! {
            () = tokio::time::sleep(Duration::from_secs(2)) => {},
            _ = terminate.recv() => return Ok(()),
            _ = interrupt.recv() => return Ok(()),
        }
    }
    // Before the first tick. The API leaves this to the worker while Lumen has not opened after an update.
    crate::meeting_script::resumed(&db).await;
    let (stop, stopped) = watch::channel(false);
    let shared = Arc::new(Shared {
        db,
        url,
        photos: Notify::new(),
        outbox: Notify::new(),
        stopping: AtomicBool::new(false),
    });
    let mut running = vec![
        tokio::spawn(clock::run(shared.clone(), stopped.clone())),
        tokio::spawn(clock::dispatch(shared.clone(), stopped.clone())),
        tokio::spawn(clock::photos(shared.clone(), stopped.clone())),
        tokio::spawn(encoder::supervise(stopped.clone())),
        tokio::spawn(photo_search::supervise(stopped.clone())),
    ];
    running.extend(jobs::start(&shared, &stopped).await?);
    eprintln!("lumen-backend ready mode=worker places={}", jobs::places());
    let mut failed = false;
    tokio::select! {
        _ = terminate.recv() => {},
        _ = interrupt.recv() => {},
        (index, result) = next_exit(&mut running) => {
            drop(running.swap_remove(index));
            failed = true;
            log("worker.consumer_exited", &format!("consumer {index}: {result:?}"));
        },
    }
    // Stop claiming; running bodies may finish and acknowledge within the container grace period.
    shared.stopping.store(true, Ordering::Relaxed);
    let _ = stop.send(true);
    let drained = tokio::time::timeout(Duration::from_secs(25), async {
        for task in running {
            let _ = task.await;
        }
    })
    .await;
    shared.db.close().await;
    if drained.is_err() {
        log("worker.drain_timeout", "unfinished jobs stay recoverable");
    }
    eprintln!("lumen-backend stopped mode=worker");
    if failed {
        Err("worker consumer exited unexpectedly".into())
    } else {
        Ok(())
    }
}
