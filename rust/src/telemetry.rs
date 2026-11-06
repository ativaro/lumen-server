use std::{cell::Cell, time::Duration};

tokio::task_local! {
    pub(crate) static POOL_MS: Cell<f64>;
}

pub(crate) fn pool_acquired(elapsed: Duration) {
    // Streaming rechecks can outlive the response-header measurement scope.
    let _ = POOL_MS.try_with(|value| value.set(value.get() + elapsed.as_secs_f64() * 1000.0));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn concurrent_requests_do_not_share_timings() {
        async fn request(ms: u64) -> f64 {
            POOL_MS
                .scope(Cell::new(0.0), async move {
                    pool_acquired(Duration::from_millis(ms));
                    tokio::task::yield_now().await;
                    pool_acquired(Duration::from_millis(ms));
                    POOL_MS.with(Cell::get)
                })
                .await
        }
        assert_eq!(tokio::join!(request(2), request(7)), (4.0, 14.0));
        pool_acquired(Duration::from_millis(99));
        assert_eq!(request(1).await, 2.0);
    }
}
