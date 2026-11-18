use std::{
    cell::{Cell, RefCell},
    time::{Duration, Instant},
};

tokio::task_local! {
    pub(crate) static POOL_MS: Cell<f64>;
    /// Database round trips of the current request; counted only in debug builds.
    pub(crate) static SQL_COUNT: Cell<u32>;
    pub(crate) static PHOTO_PHASES: RefCell<Vec<(&'static str, f64)>>;
}

// Fixed internal phase names and durations only; source contents and provider data never enter this trace.
pub(crate) fn photo_phase(name: &'static str, previous: &mut Instant) {
    let now = Instant::now();
    let elapsed = now.duration_since(*previous).as_secs_f64() * 1000.0;
    *previous = now;
    let _ = PHOTO_PHASES.try_with(|values| {
        let mut values = values.borrow_mut();
        if values.len() < 64 {
            values.push((name, elapsed));
        }
    });
}

pub(crate) fn pool_acquired(elapsed: Duration) {
    // Streaming rechecks can outlive the response-header measurement scope.
    let _ = POOL_MS.try_with(|value| value.set(value.get() + elapsed.as_secs_f64() * 1000.0));
}

/// Debug builds count every SQLx statement or batch (one round trip each) of the request that
/// runs it; tests read the count from the Server-Timing header. Release builds keep SQLx
/// statement logging off and install nothing.
#[cfg(debug_assertions)]
pub(crate) fn install_statement_counter() {
    use tracing::{Metadata, Subscriber, span, subscriber::Interest};
    struct Counter;
    impl Subscriber for Counter {
        fn register_callsite(&self, metadata: &'static Metadata<'static>) -> Interest {
            if metadata.target() == "sqlx::query" {
                Interest::always()
            } else {
                Interest::never()
            }
        }
        fn enabled(&self, metadata: &Metadata<'_>) -> bool {
            metadata.target() == "sqlx::query"
        }
        fn new_span(&self, _: &span::Attributes<'_>) -> span::Id {
            span::Id::from_u64(1)
        }
        fn record(&self, _: &span::Id, _: &span::Record<'_>) {}
        fn record_follows_from(&self, _: &span::Id, _: &span::Id) {}
        fn event(&self, _: &tracing::Event<'_>) {
            let _ = SQL_COUNT.try_with(|count| count.set(count.get() + 1));
        }
        fn enter(&self, _: &span::Id) {}
        fn exit(&self, _: &span::Id) {}
    }
    let _ = tracing::subscriber::set_global_default(Counter);
}

pub(crate) fn database_failure(error: &sqlx::Error) {
    // Driver messages can contain SQL, credentials or personal data; record only the category/code.
    let code = error.as_database_error().and_then(|e| e.code());
    let kind = match error {
        sqlx::Error::PoolTimedOut => "pool_timeout",
        sqlx::Error::PoolClosed => "pool_closed",
        sqlx::Error::Database(_) => "database",
        _ => "driver",
    };
    eprintln!(
        "{}",
        serde_json::json!({"event":"database.failed","kind":kind,"sqlstate":code})
    );
    // Test builds name the driver error itself; release builds keep only category and code.
    #[cfg(debug_assertions)]
    eprintln!("database error: {error}");
}

/// A new pool connection's setup runs inside the request that happens to open it; its statements
/// are the pool's, not the request path's, and stay out of the request's round-trip count.
pub(crate) async fn uncounted<F: std::future::Future>(future: F) -> F::Output {
    SQL_COUNT.scope(Cell::new(0), future).await
}

/// Writes continue after HTTP disconnect; their pool timing belongs to the originating request.
pub(crate) async fn owned_request<T, F>(future: F) -> Result<T, crate::api::ApiError>
where
    T: Send + 'static,
    F: std::future::Future<Output = Result<T, crate::api::ApiError>> + Send + 'static,
{
    let (result, ms, statements) = tokio::spawn(POOL_MS.scope(
        Cell::new(0.0),
        SQL_COUNT.scope(Cell::new(0), async move {
            let result = future.await;
            (result, POOL_MS.with(Cell::get), SQL_COUNT.with(Cell::get))
        }),
    ))
    .await
    .map_err(|_| crate::api::ApiError::from(crate::access::Error::Database))?;
    pool_acquired(Duration::from_secs_f64(ms / 1000.0));
    let _ = SQL_COUNT.try_with(|count| count.set(count.get() + statements));
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn photo_phases_are_bounded_and_isolated() {
        async fn sample(name: &'static str) -> Vec<(&'static str, f64)> {
            PHOTO_PHASES
                .scope(RefCell::new(Vec::new()), async move {
                    let mut previous = Instant::now();
                    for _ in 0..100 {
                        photo_phase(name, &mut previous);
                        tokio::task::yield_now().await;
                    }
                    PHOTO_PHASES.with(|v| v.borrow().clone())
                })
                .await
        }
        let (first, second) = tokio::join!(sample("first"), sample("second"));
        assert_eq!(first.len(), 64);
        assert_eq!(second.len(), 64);
        assert!(first.iter().all(|v| v.0 == "first" && v.1 >= 0.0));
        assert!(second.iter().all(|v| v.0 == "second" && v.1 >= 0.0));
        photo_phase("outside", &mut Instant::now());
    }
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
