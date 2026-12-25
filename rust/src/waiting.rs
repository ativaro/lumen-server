//! A bounded line before a few places: who finds all of them taken waits for a turn instead of being refused. Used where
//! many people arrive at once: password checks (`passwords`) and file transfers (`access::upload`).
use std::{sync::Arc, time::Duration};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

/// The longest anyone waits in a line or for a lock. Below what the apps wait for an answer (iPhone: 20 s without a
/// byte, desktop service: 15 s, web: 30 s), with room for a second wait in one request: whoever is not served in time
/// gets "ausgelastet" instead of a time error, and the server never works for a call nobody expects any more.
pub(crate) const WAIT: Duration = Duration::from_secs(6);

/// How long a tool of a run waits for a place of the document reader (`access::DocumentPlace`): one slice of a long
/// reading, and with the reader's own 150 s still within the 180 s the tool host gives a call.
pub(crate) const RUN_WAIT: Duration = Duration::from_secs(20);

/// What a call of a tool waits for such a place. Without a task it comes from a program on a paired device, which
/// gives up sooner: it waits like a page.
pub(crate) fn of_a_tool(task: Option<uuid::Uuid>) -> Duration {
    task.map_or(WAIT, |_| RUN_WAIT)
}

/// `SET` (or `SET LOCAL`) that lets a lock wait last `WAIT` instead of the pool's 2 s, and no statement timeout cut it.
pub(crate) fn wait_for_locks(set: &str) -> sqlx::AssertSqlSafe<String> {
    sqlx::AssertSqlSafe(format!(
        "{set} statement_timeout=0; {set} lock_timeout='{}ms'",
        WAIT.as_millis()
    ))
}

/// A place of `places`, at once or after waiting at most `wait` (`WAIT`); `None` when `line` is full or the wait ran out. Places
/// go to the waiting in the order they came (`tokio`'s semaphore is fair).
pub(crate) async fn turn(
    places: &Arc<Semaphore>,
    line: &Semaphore,
    wait: Duration,
) -> Option<OwnedSemaphorePermit> {
    if let Ok(place) = places.clone().try_acquire_owned() {
        return Some(place);
    }
    let _standing = line.try_acquire().ok()?;
    tokio::time::timeout(wait, places.clone().acquire_owned())
        .await
        .ok()?
        .ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn a_full_house_makes_wait_and_a_full_line_refuses() {
        let places = Arc::new(Semaphore::new(1));
        let line = Semaphore::new(1);
        let long = Duration::from_secs(5);
        let held = turn(&places, &line, long).await.unwrap();
        // `join!` polls in this order: the first takes the one place in the line, the second finds it full.
        let (waited, ()) = tokio::join!(turn(&places, &line, long), async {
            assert!(turn(&places, &line, long).await.is_none());
            drop(held);
        });
        assert!(waited.is_some());
        // A wait that runs out leaves the line again.
        let short = Duration::from_millis(10);
        assert!(turn(&places, &line, short).await.is_none());
        assert_eq!(line.available_permits(), 1);
    }
}
