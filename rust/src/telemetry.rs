use std::{cell::Cell, time::Duration};

tokio::task_local! {
    pub(crate) static POOL_MS: Cell<f64>;
}

pub(crate) fn pool_acquired(elapsed: Duration) {
    // Streaming rechecks can outlive the response-header measurement scope.
    let _ = POOL_MS.try_with(|value| value.set(value.get() + elapsed.as_secs_f64() * 1000.0));
}

/// Writes continue after HTTP disconnect; their pool timing belongs to the originating request.
pub(crate) async fn owned_request<T, F>(future: F) -> Result<T, crate::api::ApiError>
where
    T: Send + 'static,
    F: std::future::Future<Output = Result<T, crate::api::ApiError>> + Send + 'static,
{
    let (result, ms) = tokio::spawn(POOL_MS.scope(Cell::new(0.0), async move {
        let result = future.await;
        (result, POOL_MS.with(Cell::get))
    }))
    .await
    .map_err(|_| crate::api::ApiError::from(crate::access::Error::Database))?;
    pool_acquired(Duration::from_secs_f64(ms / 1000.0));
    result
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
    #[tokio::test]
    async fn owned_requests_keep_child_timings_isolated_on_success_and_error() {
        async fn request(ms: u64, fail: bool) -> f64 {
            POOL_MS
                .scope(Cell::new(0.0), async move {
                    pool_acquired(Duration::from_millis(1));
                    let result = owned_request(async move {
                        pool_acquired(Duration::from_millis(ms));
                        if fail {
                            Err(crate::api::ApiError::from(crate::access::Error::Database))
                        } else {
                            Ok(())
                        }
                    })
                    .await;
                    assert_eq!(result.is_err(), fail);
                    POOL_MS.with(Cell::get)
                })
                .await
        }
        assert_eq!(
            tokio::join!(request(2, false), request(8, true)),
            (3.0, 9.0)
        );
    }
}
