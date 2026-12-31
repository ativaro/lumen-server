//! The sender of the commit hints (migration 307). The triggers of events, outbox and access leave their hint in a table
//! instead of notifying inside the commit, because a commit that notifies holds PostgreSQL's one notification lock
//! until its log flush is done and the commits behind it wait for it. This sender takes the committed hints every
//! few milliseconds and notifies them in one transaction that writes no log: the listeners (event streams, worker)
//! hear what they heard before, a little later. A hint that is never sent costs time only; the streams look every 15
//! seconds and the worker's clock finds new work by itself.
use crate::access::Database;
use sqlx::PgPool;
use std::time::Duration;
use tokio::sync::oneshot;

/// The pause between two passes, so the longest a committed hint waits to be sent.
// a fixed 20 ms is 50 statements a second that write nothing while nobody writes. Wake the sender from the
// API's own commits as well if the pause ever shows in the delivery of a message.
const PACE: Duration = Duration::from_millis(20);
/// A pass that takes longer is given up: the connection is wrong, not busy.
const PASS: Duration = Duration::from_secs(5);

/// One pass: send what is committed and waiting. False when the connection failed or hangs.
async fn pass(db: &Database, pool: &mut Option<PgPool>) -> bool {
    if pool.is_none() {
        match db.side_pool().await {
            Ok(opened) => *pool = Some(opened),
            Err(_) => return false,
        }
    }
    let sending = sqlx::query_scalar::<_, i32>("SELECT lumen_hints_send()")
        .fetch_one(pool.as_ref().expect("hint connection"));
    matches!(tokio::time::timeout(PASS, sending).await, Ok(Ok(_)))
}

/// The API owns this task and stops it before it closes its pool.
pub async fn run(db: Database, mut stopped: oneshot::Receiver<()>) {
    let mut pool = None;
    loop {
        tokio::select! {
            _ = &mut stopped => break,
            sent = pass(&db, &mut pool) => if !sent {
                eprintln!("lumen.hints.reconnecting");
                if let Some(old) = pool.take() {
                    crate::access::hang_up(old).await;
                }
                tokio::select! { _ = &mut stopped => break, _ = tokio::time::sleep(Duration::from_secs(2)) => {} }
            },
        }
        tokio::select! { _ = &mut stopped => break, _ = tokio::time::sleep(PACE) => {} }
    }
    if let Some(pool) = pool {
        pool.close().await;
    }
}
