//! A bounded line before a few places: who finds all of them taken waits for a turn instead of being refused. Used where
//! many people arrive at once: password checks (`passwords`) and file transfers (`access::upload`).
use std::{sync::Arc, time::Duration};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

/// A place of `places`, at once or after waiting at most `wait`; `None` when `line` is full or the wait ran out. Places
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
