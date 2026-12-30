use std::{
    cell::{Cell, RefCell},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering::SeqCst},
    },
    time::{Duration, Instant},
};

tokio::task_local! {
    pub static POOL_MS: Cell<f64>;
    /// Database round trips of the current request; counted only in debug builds.
    pub static SQL_COUNT: Cell<u32>;
    pub(crate) static PHOTO_PHASES: RefCell<Vec<(&'static str, f64)>>;
    /// Of a request that `owned_writes` runs on its own: becomes true when the page that sent it has gone.
    static PAGE: tokio::sync::watch::Receiver<bool>;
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
pub fn install_statement_counter() {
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
pub async fn owned_request<T, F>(future: F) -> Result<T, crate::api::ApiError>
where
    T: Send + 'static,
    F: std::future::Future<Output = Result<T, crate::api::ApiError>> + Send + 'static,
{
    let tool = crate::mail_folders::IN_TOOL_RUN.try_with(|s| *s).ok();
    let (result, ms, statements) = tokio::spawn(POOL_MS.scope(
        Cell::new(0.0),
        SQL_COUNT.scope(Cell::new(0), async move {
            let result = match tool {
                Some(wait) => crate::mail_folders::IN_TOOL_RUN.scope(wait, future).await,
                None => future.await,
            };
            (result, POOL_MS.with(Cell::get), SQL_COUNT.with(Cell::get))
        }),
    ))
    .await
    .map_err(|_| crate::api::ApiError::from(crate::access::Error::Database))?;
    pool_acquired(Duration::from_secs_f64(ms / 1000.0));
    let _ = SQL_COUNT.try_with(|count| count.set(count.get() + statements));
    result
}

/// The log line of one request (`request.completed`), written once, where its work ends: for a write that is in the task
/// `owned_writes` runs it in, which ends whether the page waits or has gone; for the rest where the answer is made.
pub struct RequestLine {
    id: String,
    route: String,
    method: &'static str,
    started: Instant,
    written: AtomicBool,
}

impl RequestLine {
    pub fn new(id: String, route: String, method: &'static str) -> Self {
        Self {
            id,
            route,
            method,
            started: Instant::now(),
            written: AtomicBool::new(false),
        }
    }

    /// The first call writes the line; later ones (the answer, once the task has written it) do not.
    pub fn finish(&self, status: u16, pool_ms: f64) {
        if !self.written.swap(true, SeqCst) {
            let duration_ms = self.started.elapsed().as_secs_f64() * 1000.0;
            eprintln!(
                "{}",
                serde_json::json!({"event":"request.completed","request_id":self.id,"route":self.route,"method":self.method,"status":status,"duration_ms":duration_ms,"db_pool_ms":pool_ms})
            );
        }
    }
}

/// Where the writes of a person are made hers, not the connection's: a request that changes something (POST, PUT,
/// PATCH, DELETE) runs to its end in a task of its own, whether the page waits or has gone (closed, reloaded, put to
/// sleep), and its answer goes to the page if the page is still there. A read (GET, HEAD, OPTIONS) stays with the
/// connection: a page that has gone no longer wants it. A streaming answer streams on: the task ends with the headers,
/// the connection reads the body. Built on `owned_request`, so the same task, the same panic answer, the same timings.
/// The layer names no route: a way that must go with its caller says so itself (`with_the_page`), and hears of it
/// from here.
pub async fn owned_writes(
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> axum::response::Response {
    use axum::{http::Method, response::IntoResponse};
    if !matches!(
        *request.method(),
        Method::POST | Method::PUT | Method::PATCH | Method::DELETE
    ) {
        return next.run(request).await;
    }
    let (sender, page) = tokio::sync::watch::channel(false);
    let mut left = Left(Some(sender));
    let line = request.extensions().get::<Arc<RequestLine>>().cloned();
    let answer = owned_request(PAGE.scope(page, async move {
        let answer = next.run(request).await;
        if let Some(line) = line {
            line.finish(answer.status().as_u16(), POOL_MS.with(Cell::get));
        }
        Ok(answer)
    }))
    .await
    .unwrap_or_else(IntoResponse::into_response);
    left.0 = None;
    answer
}

/// Resolves when the page of this request has gone. Never for a request that stays with its connection (a read, a
/// run, a worker), nor once its answer is on the way.
async fn page_gone() {
    if let Ok(mut page) = PAGE.try_with(Clone::clone) {
        let gone = page.wait_for(|gone| *gone).await.is_ok();
        if gone {
            return;
        }
    }
    std::future::pending().await
}

/// A way that goes with its caller although the layer runs the writes of a page to their end: it stops, and drops
/// what it holds, when the page (or the machine) that sent the request has gone. For the ways that wait for their
/// caller alone, hand out something once, or take something back when the caller leaves.
pub async fn with_the_page<T>(
    future: impl std::future::Future<Output = Result<T, crate::api::ApiError>>,
) -> Result<T, crate::api::ApiError> {
    tokio::select! {
        biased;
        result = future => result,
        () = page_gone() => Err(crate::api::ApiError(axum::http::StatusCode::REQUEST_TIMEOUT, "Übertragung unterbrochen.")),
    }
}

/// Tells the way of a request that its page has gone: dropped with the request while it waits, not once it is answered.
struct Left(Option<tokio::sync::watch::Sender<bool>>);
impl Drop for Left {
    fn drop(&mut self) {
        if let Some(page) = self.0.take() {
            page.send_replace(true);
        }
    }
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

/// The page that has gone, over a real socket: what `owned_writes` is for, and what a handler does without it.
#[cfg(test)]
mod writes {
    use super::*;
    use axum::{
        Router,
        body::{Body, Bytes},
        extract::State,
        middleware::from_fn,
        routing::{get, post},
    };
    use std::{
        future::IntoFuture,
        net::SocketAddr,
        sync::{
            Arc,
            atomic::{AtomicBool, Ordering::SeqCst},
        },
    };
    use tokio::{
        io::{AsyncReadExt, AsyncWriteExt},
        net::{TcpListener, TcpStream},
        sync::Notify,
        time::{sleep, timeout},
    };

    const SLOW: Duration = Duration::from_millis(300);
    const LONG: Duration = Duration::from_secs(2);
    const WAIT: Duration = Duration::from_secs(3);

    #[derive(Clone, Default)]
    struct Marks {
        entered: Arc<Notify>,
        released: Arc<Notify>,
        written: Arc<AtomicBool>,
        read: Arc<AtomicBool>,
        retracted: Arc<AtomicBool>,
    }

    async fn write(State(marks): State<Marks>) -> &'static str {
        marks.entered.notify_one();
        sleep(SLOW).await;
        marks.written.store(true, SeqCst);
        "done"
    }

    async fn read(State(marks): State<Marks>) -> &'static str {
        marks.entered.notify_one();
        sleep(SLOW).await;
        marks.read.store(true, SeqCst);
        "done"
    }

    async fn stream(State(marks): State<Marks>) -> Body {
        let (send, receive) = tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(1);
        tokio::spawn(async move {
            let _ = send.send(Ok("first".into())).await;
            marks.released.notified().await;
            let _ = send.send(Ok("second".into())).await;
        });
        Body::from_stream(tokio_stream::wrappers::ReceiverStream::new(receive))
    }

    async fn length(body: Body) -> String {
        let bytes = axum::body::to_bytes(body, usize::MAX).await.unwrap();
        bytes.len().to_string()
    }

    fn routes(marks: &Marks) -> Router {
        Router::new()
            .route("/write", post(write).put(write).patch(write).delete(write))
            .route("/read", get(read))
            .route("/leaving", post(leaving))
            .route("/card", post(card))
            .route("/stream", post(stream))
            .route("/length", post(length))
            .with_state(marks.clone())
    }

    async fn serve(router: Router) -> SocketAddr {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        tokio::spawn(axum::serve(listener, router).into_future());
        address
    }

    fn request(method: &str, path: &str) -> String {
        format!("{method} {path} HTTP/1.1\r\nHost: test\r\nContent-Length: 0\r\n\r\n")
    }

    /// The page sends its request and goes away as soon as the handler is at work.
    async fn gone(router: Router, marks: &Marks, method: &str, path: &str) {
        let mut page = TcpStream::connect(serve(router).await).await.unwrap();
        page.write_all(request(method, path).as_bytes())
            .await
            .unwrap();
        timeout(WAIT, marks.entered.notified()).await.unwrap();
        drop(page);
    }

    async fn until(done: impl Fn() -> bool) -> bool {
        for _ in 0..60 {
            if done() {
                return true;
            }
            sleep(Duration::from_millis(100)).await;
        }
        done()
    }

    #[tokio::test]
    async fn every_method_that_changes_something_ends_when_the_page_has_gone() {
        for method in ["POST", "PUT", "PATCH", "DELETE"] {
            let marks = Marks::default();
            let router = routes(&marks).layer(from_fn(owned_writes));
            gone(router, &marks, method, "/write").await;
            assert!(
                until(|| marks.written.load(SeqCst)).await,
                "{method}: her write was lost"
            );
        }
    }

    #[tokio::test]
    async fn without_the_layer_the_write_goes_with_the_page() {
        let marks = Marks::default();
        gone(routes(&marks), &marks, "POST", "/write").await;
        sleep(SLOW * 3).await;
        assert!(
            !marks.written.load(SeqCst),
            "the test does not see an abort"
        );
    }

    #[tokio::test]
    async fn a_read_still_goes_with_the_page() {
        let marks = Marks::default();
        gone(
            routes(&marks).layer(from_fn(owned_writes)),
            &marks,
            "GET",
            "/read",
        )
        .await;
        sleep(SLOW * 3).await;
        assert!(
            !marks.read.load(SeqCst),
            "a read of a page that has gone was made to its end"
        );
    }

    #[tokio::test]
    async fn a_streaming_answer_streams_and_a_streamed_request_body_arrives() {
        let marks = Marks::default();
        let address = serve(routes(&marks).layer(from_fn(owned_writes))).await;
        let mut page = TcpStream::connect(address).await.unwrap();
        page.write_all(request("POST", "/stream").as_bytes())
            .await
            .unwrap();
        let mut heard = Vec::new();
        let mut chunk = [0u8; 1024];
        while !String::from_utf8_lossy(&heard).contains("first") {
            let n = timeout(WAIT, page.read(&mut chunk))
                .await
                .expect("the first part waits for the second")
                .unwrap();
            assert!(n > 0, "the answer ended before its first part");
            heard.extend_from_slice(&chunk[..n]);
        }
        assert!(!String::from_utf8_lossy(&heard).contains("second"));
        marks.released.notify_one();
        while !String::from_utf8_lossy(&heard).contains("second") {
            let n = timeout(WAIT, page.read(&mut chunk)).await.unwrap().unwrap();
            assert!(n > 0, "the answer ended before its second part");
            heard.extend_from_slice(&chunk[..n]);
        }

        let mut page = TcpStream::connect(address).await.unwrap();
        let head = "POST /length HTTP/1.1\r\nHost: test\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n";
        page.write_all(head.as_bytes()).await.unwrap();
        sleep(Duration::from_millis(100)).await;
        page.write_all(b"3\r\nabc\r\n0\r\n\r\n").await.unwrap();
        let mut answer = String::new();
        timeout(WAIT, async {
            while !answer.contains("\r\n\r\n8") {
                let n = page.read(&mut chunk).await.unwrap();
                assert!(n > 0, "the answer ended without the length");
                answer.push_str(&String::from_utf8_lossy(&chunk[..n]));
            }
        })
        .await
        .unwrap();
    }

    /// A way that has a take-back of its own (a drop guard) and says it goes with its caller.
    struct Retract(Arc<AtomicBool>);
    impl Drop for Retract {
        fn drop(&mut self) {
            self.0.store(true, SeqCst);
        }
    }

    async fn leaving(State(marks): State<Marks>) -> Result<&'static str, crate::api::ApiError> {
        with_the_page(async move {
            let _taken_back = Retract(marks.retracted.clone());
            marks.entered.notify_one();
            sleep(LONG).await;
            marks.written.store(true, SeqCst);
            Ok("done")
        })
        .await
    }

    #[tokio::test]
    async fn a_way_that_goes_with_its_page_is_taken_back_when_the_page_has_gone() {
        let marks = Marks::default();
        let router = routes(&marks).layer(from_fn(owned_writes));
        gone(router, &marks, "POST", "/leaving").await;
        assert!(
            until(|| marks.retracted.load(SeqCst)).await,
            "the way went on for a page that has gone"
        );
        assert!(!marks.written.load(SeqCst));
    }

    #[tokio::test]
    async fn a_way_that_goes_with_its_page_runs_to_its_end_while_the_page_stays() {
        let marks = Marks::default();
        let address = serve(routes(&marks).layer(from_fn(owned_writes))).await;
        let mut page = TcpStream::connect(address).await.unwrap();
        page.write_all(request("POST", "/leaving").as_bytes())
            .await
            .unwrap();
        let mut answer = String::new();
        let mut chunk = [0u8; 1024];
        timeout(LONG * 4, async {
            while !answer.contains("done") {
                let n = page.read(&mut chunk).await.unwrap();
                assert!(n > 0, "the answer ended without its text");
                answer.push_str(&String::from_utf8_lossy(&chunk[..n]));
            }
        })
        .await
        .unwrap();
        assert!(marks.written.load(SeqCst));
    }

    /// A way that runs its steps in a task of its own inside the request, as a card of several steps does
    /// (`acts::decide_card`): the signal "the caller has gone" is the request task's, not that task's.
    async fn card(State(marks): State<Marks>) -> Result<&'static str, crate::api::ApiError> {
        owned_request(async move {
            with_the_page(async move {
                marks.entered.notify_one();
                sleep(LONG).await;
                marks.written.store(true, SeqCst);
                Ok("done")
            })
            .await
        })
        .await
    }

    #[tokio::test]
    async fn a_task_of_its_own_inside_a_written_request_runs_to_its_end_when_the_page_has_gone() {
        let marks = Marks::default();
        let router = routes(&marks).layer(from_fn(owned_writes));
        gone(router, &marks, "POST", "/card").await;
        assert!(
            until(|| marks.written.load(SeqCst)).await,
            "the steps of the card went with the page"
        );
    }

    #[tokio::test]
    async fn outside_a_request_that_runs_on_for_its_page_nothing_is_waited_for() {
        let written = Arc::new(AtomicBool::new(false));
        let marks = written.clone();
        let answer = with_the_page(async move {
            sleep(SLOW).await;
            marks.store(true, SeqCst);
            Ok(1)
        })
        .await;
        assert_eq!(answer.ok(), Some(1));
        assert!(written.load(SeqCst));
    }
}
