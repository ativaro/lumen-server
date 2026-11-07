//! The PDF export abort contract depends on the actual installed HTTP runtime.
use axum::{Router, http::StatusCode, routing::get};
use std::{future::IntoFuture, sync::Arc, time::Duration};
use tokio::{
    io::AsyncWriteExt,
    net::{TcpListener, TcpStream},
    sync::Notify,
};

struct Dropped(Arc<Notify>);
impl Drop for Dropped {
    fn drop(&mut self) {
        self.0.notify_one();
    }
}

#[tokio::test]
async fn peer_disconnect_drops_an_unfinished_response_handler() {
    let entered = Arc::new(Notify::new());
    let dropped = Arc::new(Notify::new());
    let e = entered.clone();
    let d = dropped.clone();
    let router = Router::new().route(
        "/",
        get(move || {
            let entered = e.clone();
            let dropped = d.clone();
            async move {
                let _guard = Dropped(dropped);
                entered.notify_one();
                std::future::pending::<StatusCode>().await
            }
        }),
    );
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let server = tokio::spawn(axum::serve(listener, router).into_future());
    let mut client = TcpStream::connect(address).await.unwrap();
    client
        .write_all(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        .await
        .unwrap();
    tokio::time::timeout(Duration::from_secs(1), entered.notified())
        .await
        .unwrap();
    drop(client);
    let stopped = tokio::time::timeout(Duration::from_secs(1), dropped.notified())
        .await
        .is_ok();
    server.abort();
    let _ = server.await;
    assert!(
        stopped,
        "An explicit connection-close signal is required before migrating request-bound PDF export cancellation."
    );
}
