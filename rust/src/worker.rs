//! worker: the one native job owner. Clock, outbox dispatch, queue claims, heartbeat, abort and
//! crash recovery run here. Python stays only the documented body of model tasks, started as
//! the supervised `server/task_execution.py` child (`executor`), and the resident ONNX encoder.
use crate::access::Database;
use std::{error::Error, sync::Arc, time::Duration};
use tokio::{
    signal::unix::{SignalKind, signal},
    sync::{Notify, watch},
};

pub(crate) mod clock; // r24: the signed routine call also serves observation runs
mod devices;
mod encoder;
mod executor;
mod jobs;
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
    pub(crate) executor: executor::Executor,
    pub(crate) photos: Notify,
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

async fn prepare(url: &str) -> Result<(), Box<dyn Error>> {
    use sqlx::Connection;
    let mut connection = sqlx::PgConnection::connect(url).await?;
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
    prepare(&url).await?;
    let db = Database::connect(&url, &origin)
        .await
        .map_err(|_| "Database initialization failed")?;
    if let [flag, step] = arguments
        && flag == "--once"
    {
        let shared = Arc::new(Shared {
            db,
            url,
            executor: executor::Executor::disabled(),
            photos: Notify::new(),
        });
        let result = clock::once(&shared, step).await;
        shared.db.close().await;
        println!("{}", result?);
        return Ok(());
    }
    if !arguments.is_empty() {
        return Err("Usage: lumen-backend worker [--once STEP|--health]".into());
    }
    let (stop, stopped) = watch::channel(false);
    let executor = executor::Executor::start();
    let shared = Arc::new(Shared {
        db,
        url,
        executor,
        photos: Notify::new(),
    });
    let mut running = vec![
        tokio::spawn(clock::run(shared.clone(), stopped.clone())),
        tokio::spawn(clock::photos(shared.clone(), stopped.clone())),
        tokio::spawn(encoder::supervise(stopped.clone())),
    ];
    running.extend(jobs::start(&shared, &stopped).await?);
    let mut terminate = signal(SignalKind::terminate())?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    eprintln!("lumen-backend ready mode=worker");
    tokio::select! {
        _ = terminate.recv() => {},
        _ = interrupt.recv() => {},
    }
    // Stop claiming; running bodies may finish and acknowledge within the container grace period.
    let _ = stop.send(true);
    let drained = tokio::time::timeout(Duration::from_secs(25), async {
        for task in running {
            let _ = task.await;
        }
    })
    .await;
    shared.executor.shutdown().await;
    shared.db.close().await;
    if drained.is_err() {
        log("worker.drain_timeout", "unfinished jobs stay recoverable");
    }
    eprintln!("lumen-backend stopped mode=worker");
    Ok(())
}
