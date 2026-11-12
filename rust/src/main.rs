use std::{env, error::Error, future::IntoFuture, net::SocketAddr, time::Duration};

use axum::serve::ListenerExt;
use axum::{Router, http::StatusCode, routing::get};
use lumen_backend::{access::Database, api};
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    sync::oneshot,
};

const USAGE: &str = "Usage: lumen-backend api|worker|tool | engine-start | engine-response | tool-host | learning-session | memory-learning | inbox-sync | calendar-sync | task-context | observation-result | paired-tasks | note-create | photo-codec DIR PARENT MODE MIME | photo-produce | photo-publish | photo-import | document-index | document-read | pdf-codec DIR PARENT | pdf-export | text-transform | compose-pdf\nLUMEN_RUST_LISTEN defaults to 127.0.0.1:8090.\nAPI and internal worker modes require LUMEN_DATABASE_URL and LUMEN_ORIGIN. Worker has no queue handlers yet.";

#[tokio::main(worker_threads = 2)]
async fn main() -> Result<(), Box<dyn Error>> {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let arguments: Vec<_> = env::args().skip(1).collect();
    if arguments == ["inbox-sync"] {
        return lumen_backend::sync_job::run(false).await;
    }
    if arguments == ["calendar-sync"] {
        return lumen_backend::sync_job::run(true).await;
    }
    if arguments == ["inbox-send"] {
        return lumen_backend::inbox_send::run().await;
    }
    if arguments == ["inbox-draft"] {
        return lumen_backend::inbox_draft_tool::run().await;
    }
    if arguments == ["memory-learning"] {
        return lumen_backend::memory_learner::run().await;
    }
    if arguments == ["learning-session"] {
        return lumen_backend::learning_session::run();
    }
    if arguments == ["paired-tasks"] {
        return lumen_backend::paired_tasks::run().await;
    }
    if arguments == ["task-context"] {
        return lumen_backend::task_context::run().await;
    }
    if arguments == ["observation-result"] {
        return lumen_backend::observation_result::run();
    }
    if arguments == ["tool-host"] {
        return lumen_backend::tool_host::run().await;
    }
    if arguments == ["engine-response"] {
        return lumen_backend::engine_response::run().await;
    }
    if arguments == ["engine-start"] {
        return lumen_backend::engine_host::run().await;
    }
    if arguments == ["note-create"] {
        return lumen_backend::note_create::run().await;
    }
    if arguments == ["compose-pdf"] {
        return lumen_backend::compose_pdf::run().await;
    }
    if arguments == ["text-transform"] {
        return lumen_backend::translate::run().await;
    }
    if arguments == ["pdf-export"] {
        return lumen_backend::document_export::run().await;
    }
    if arguments.first().is_some_and(|s| s == "pdf-codec") {
        return lumen_backend::pdf_codec::run(&arguments[1..]).await;
    }
    if arguments == ["document-read"] {
        return lumen_backend::document_tool::run().await;
    }
    if arguments == ["document-index"] {
        return lumen_backend::document_jobs::run().await;
    }
    if arguments == ["photo-import"] {
        return lumen_backend::photo_import_job::run().await;
    }
    if arguments == ["photo-publish"] {
        return lumen_backend::photo_publish::run().await;
    }
    if arguments == ["photo-produce"] {
        return lumen_backend::photo_producer::run().await;
    }
    if arguments.first().is_some_and(|s| s == "photo-codec") {
        std::process::exit(
            lumen_backend::photo_codec::run(&arguments[1..])
                .await
                .err()
                .unwrap_or(0),
        );
    }
    if arguments == ["tool"] {
        return lumen_backend::tool::run().await.map_err(Into::into);
    }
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
    let listener = TcpListener::bind(address).await?.tap_io(|stream| {
        if stream.set_nodelay(true).is_err() {
            eprintln!("lumen-backend TCP_NODELAY could not be enabled");
        }
    });
    let database = if mode == "api" {
        let url = env::var("LUMEN_DATABASE_URL").map_err(|_| "LUMEN_DATABASE_URL is required")?;
        let origin = env::var("LUMEN_ORIGIN").map_err(|_| "LUMEN_ORIGIN is required")?;
        Some(
            Database::connect(&url, &origin)
                .await
                .map_err(|_| "Database initialization failed")?,
        )
    } else {
        None
    };
    let router = match &database {
        Some(database) => api::router(database.clone()),
        None => Router::new().route("/readyz", get(|| async { StatusCode::NO_CONTENT })),
    };
    let (stop, stopped) = oneshot::channel();
    let (push_stop, push_stopped) = oneshot::channel();
    let push = database.as_ref().map(|db| {
        tokio::spawn(lumen_backend::push_background::run(
            db.clone(),
            push_stopped,
        ))
    });
    // auth: the login budget keys on the TCP peer, or on the trusted gateway's client entry.
    if database.is_some() {
        lumen_backend::access::trust_forwarding_proxy();
    }
    let serving = axum::serve(
        listener,
        router.into_make_service_with_connect_info::<std::net::SocketAddr>(),
    )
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
    let _ = push_stop.send(());
    tokio::time::timeout(Duration::from_secs(10), async {
        (&mut serving).await?;
        if let Some(push) = push {
            push.await.map_err(std::io::Error::other)?;
        }
        if let Some(database) = database {
            database.close().await;
        }
        Ok::<(), std::io::Error>(())
    })
    .await
    .map_err(|_| "Shutdown drain exceeded 10 seconds")??;
    eprintln!("lumen-backend stopped mode={mode}");
    Ok(())
}
