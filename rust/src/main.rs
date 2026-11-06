use std::{env, error::Error, future::IntoFuture, net::SocketAddr, time::Duration};

use axum::{Router, http::StatusCode, routing::get};
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    sync::oneshot,
};

const USAGE: &str = "Usage: lumen-backend api|worker\nLUMEN_RUST_LISTEN defaults to 127.0.0.1:8090.\nFoundation only: no business routes or queue handlers yet.";

#[tokio::main(worker_threads = 2)]
async fn main() -> Result<(), Box<dyn Error>> {
    let arguments: Vec<_> = env::args().skip(1).collect();
    let mode = match arguments.as_slice() {
        [value] if value == "--help" => {
            println!("{USAGE}");
            return Ok(());
        }
        [value] if value == "api" || value == "worker" => value.as_str(),
        _ => return Err(USAGE.into()),
    };
    let address: SocketAddr = match env::var("LUMEN_RUST_LISTEN") {
        Ok(value) => value,
        Err(env::VarError::NotPresent) => "127.0.0.1:8090".to_owned(),
        Err(_) => return Err("LUMEN_RUST_LISTEN must be valid UTF-8".into()),
    }
    .parse()
    .map_err(|_| "LUMEN_RUST_LISTEN must be an IP address and port")?;
    let mut terminate = signal(SignalKind::terminate())?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    let listener = TcpListener::bind(address).await?;
    let router = Router::new().route("/readyz", get(|| async { StatusCode::NO_CONTENT }));
    let (stop, stopped) = oneshot::channel();
    let serving = axum::serve(listener, router)
        .with_graceful_shutdown(async {
            let _ = stopped.await;
        })
        .into_future();
    tokio::pin!(serving);
    eprintln!("lumen-backend ready mode={mode}");
    tokio::select! {
        result = &mut serving => return result.map_err(Into::into),
        _ = terminate.recv() => {},
        _ = interrupt.recv() => {},
    }
    let _ = stop.send(());
    tokio::time::timeout(Duration::from_secs(10), &mut serving)
        .await
        .map_err(|_| "Shutdown drain exceeded 10 seconds")??;
    eprintln!("lumen-backend stopped mode={mode}");
    Ok(())
}
