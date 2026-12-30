// The routes and what only they use are compiled here, above the library, so that neither compiler needs
// the memory of both. `use lumen_backend::*` keeps their `crate::…` paths valid.
// r24: the task body, its tool listener and the tools share one deeply nested future type.
#![recursion_limit = "256"]
use lumen_backend::*;

mod api;
mod assistant_catalogue;
mod assistant_skills;
mod audio_note;
mod calendar_invitation_document;
mod calendar_invitations;
mod chart_init;
mod chat_forward;
mod chat_typing;
mod code_content_api;
mod code_content_extensions;
mod code_content_tasks;
mod code_preview_results;
mod code_service_events;
mod code_targets_mcp;
mod container_install;
mod context_api;
mod conversation_delete;
mod devices_bridge;
mod devices_lifecycle;
mod diagnostics;
mod drive_zip;
mod file_save;
mod hints;
mod http_probe;
mod inbox_download;
mod inbox_handoffs;
mod inbox_links;
mod inbox_oauth_confirm;
mod knowledge_permissions;
mod mcp_paired;
mod memory_context;
mod mobile_push;
mod mounted_sources;
mod native_context;
mod note_collections;
mod notification_actions;
mod paired_tasks;
mod photo_batches;
mod photo_discover;
mod photo_groups;
mod photo_labels;
mod photo_library;
mod photo_locked_upload;
mod photo_note;
mod photo_organize;
mod photo_raster;
mod photo_timeline;
mod project_capture;
mod project_members;
mod project_output_status;
mod project_question;
mod project_view;
mod service_directory;
mod task_claim;
mod task_device;
mod task_handoff;
mod task_library;
mod task_rerun;
mod vault_catalogue;
mod vault_shared;
mod vault_unlock;
mod worker_memory;

use std::{
    env, error::Error, ffi::OsStr, future::IntoFuture, net::SocketAddr, path::Path, time::Duration,
};

use axum::serve::ListenerExt;
use lumen_backend::access::Database;
use tokio::{
    net::TcpListener,
    signal::unix::{SignalKind, signal},
    sync::oneshot,
};

const USAGE: &str = "Usage: lumen-backend api | migrate | password-link [EMAIL] | worker [--once STEP|--health] | tool | isolate SPEC | tool-host | task-context | paired-tasks | note-create | photo-codec DIR PARENT MODE MIME | photo-raster DIR MIME MODE | speakers DIR MODEL RUNTIME | photo-publish | photo-import | pdf-codec DIR PARENT | pdf-export | text-transform | compose-pdf | memory-install DIR | engine-fetch | code-runtime [--health] | container-install ACTION | chart-init | probe URL --status CODE [--contains TEXT] | update-probe protocol|health|active|managed|bridges|capacity | diagnostics init PRIVATE_DIR HTTPS_ORIGIN LUMEN_ORIGIN | diagnostics serve PRIVATE_DIR\nLUMEN_RUST_LISTEN defaults to 127.0.0.1:8090.\nAPI and internal worker modes require LUMEN_DATABASE_URL and LUMEN_ORIGIN. The worker owns the clock and every queue. Diagnostics uses its own private configuration, without app database or model initialization.";

fn main() -> Result<(), Box<dyn Error>> {
    // The library calls the routes in-process; they are built here.
    let _ = lumen_backend::api::ROUTES.set(api::router);
    // chromium and lumen-tool: the browser of Lumen's computer and the way of its commands to the tools of
    // their run are this program under these names.
    let mut called = env::args_os();
    let name = called.next().unwrap_or_default();
    match Path::new(&name).file_name().and_then(OsStr::to_str) {
        Some("chromium") => return Err(lumen_backend::own_computer::browser(called).into()),
        Some("lumen-tool") => std::process::exit(lumen_backend::own_computer::tool_call(called)),
        _ => {}
    }
    // Before creating any threads, so codec children inherit the background priority too.
    if let Some(level) = env::var("LUMEN_PHOTO_BACKGROUND")
        .ok()
        .and_then(|level| level.parse().ok())
    {
        let _ = rustix::process::nice(level);
    }
    // isolate: restrict this still single-threaded process, then become the helper program.
    let arguments: Vec<_> = env::args().skip(1).collect();
    if arguments.first().is_some_and(|mode| mode == "isolate") {
        std::process::exit(lumen_isolate::main(&arguments[1..]));
    }
    // photo-raster: one photo's working raster, single-threaded inside the job's sandbox.
    if arguments.first().is_some_and(|mode| mode == "photo-raster") {
        std::process::exit(photo_raster::main(&arguments[1..]));
    }
    // speakers: the speakers of one recording, inside the transcription job's sandbox.
    if arguments.first().is_some_and(|mode| mode == "speakers") {
        std::process::exit(lumen_backend::speakers::main(&arguments[1..]));
    }
    // A turn can revalidate the entire source chain inside an engine poll.
    // Use the stack budget exercised by the server gate on the runtime threads.
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .thread_stack_size(8 * 1024 * 1024)
        .enable_all()
        .build()?
        .block_on(serve(arguments))
}

/// Answers at the API's address that it is not ready, until the sender is dropped. Whoever it let in by then still gets
/// this answer; once the task has ended it lets nobody in any more.
fn say_not_ready(
    listener: &std::net::TcpListener,
) -> std::io::Result<(oneshot::Sender<()>, tokio::task::JoinHandle<()>)> {
    let (waiting, mut over) = oneshot::channel::<()>();
    let listener = TcpListener::from_std(listener.try_clone()?)?;
    let not_ready = hyper::service::service_fn(|_| async {
        let mut answer = axum::http::Response::new(axum::body::Body::empty());
        *answer.status_mut() = axum::http::StatusCode::SERVICE_UNAVAILABLE;
        Ok::<_, std::convert::Infallible>(answer)
    });
    let ended = tokio::spawn(async move {
        loop {
            let accepted = tokio::select! {
                biased;
                _ = &mut over => return,
                accepted = listener.accept() => accepted,
            };
            match accepted {
                Ok((stream, _)) => {
                    tokio::spawn(
                        hyper::server::conn::http1::Builder::new()
                            .keep_alive(false)
                            .serve_connection(hyper_util::rt::TokioIo::new(stream), not_ready),
                    );
                }
                Err(_) => tokio::time::sleep(Duration::from_millis(50)).await,
            }
        }
    });
    Ok((waiting, ended))
}

/// The database, brought up to date, as soon as it gives a connection. What no waiting mends still ends the start.
/// While the API has to wait, it says at its address that it is not ready; until then a request simply queues.
async fn open_database(
    url: &str,
    origin: &str,
    listener: &std::net::TcpListener,
) -> Result<Database, Box<dyn Error>> {
    let mut not_ready = None;
    loop {
        // r24: the native owner brings the schema and the runtime capability up to date itself.
        let why = match lumen_backend::migrate::run(url).await {
            Ok(_) => {
                lumen_backend::migrate::runtime_files()?;
                lumen_backend::prepare_meetings();
                match Database::connect_server(url, origin).await {
                    Ok(database) => {
                        // Two at one address would share out who asks: the API begins once the other has ended.
                        if let Some((waiting, ended)) = not_ready {
                            drop(waiting);
                            let _ = ended.await;
                        }
                        return Ok(database);
                    }
                    Err(_) => "no connection for the server".to_owned(),
                }
            }
            Err(error) if passing(error.as_ref()) => error.to_string(),
            Err(error) => return Err(error),
        };
        if not_ready.is_none() {
            eprintln!("lumen-backend waits for the database: {why}");
            not_ready = Some(say_not_ready(listener)?);
        }
        tokio::time::sleep(Duration::from_secs(1)).await;
    }
}

/// The database is not there yet, or has no connection to give.
fn passing(error: &(dyn Error + 'static)) -> bool {
    match error.downcast_ref::<sqlx::Error>() {
        Some(sqlx::Error::Io(_) | sqlx::Error::PoolTimedOut) => true,
        // No connection (class 08), too many of them, or the server shuts down or starts up.
        Some(sqlx::Error::Database(error)) => error.code().is_some_and(|code| {
            code.starts_with("08") || ["53300", "57P01", "57P02", "57P03"].contains(&code.as_ref())
        }),
        _ => false,
    }
}

async fn serve(arguments: Vec<String>) -> Result<(), Box<dyn Error>> {
    let _ = rustls::crypto::ring::default_provider().install_default();
    if arguments.first().is_some_and(|mode| mode == "diagnostics") {
        return diagnostics::server::run(&arguments[1..]).await;
    }
    if arguments == ["inbox-draft"] {
        return lumen_backend::inbox_draft_tool::run().await;
    }
    if arguments == ["paired-tasks"] {
        return paired_tasks::run().await;
    }
    if arguments == ["task-context"] {
        return lumen_backend::task_context::run().await;
    }
    #[cfg(debug_assertions)]
    if arguments == ["service-call"] {
        return lumen_backend::service_call_seam().await;
    }
    #[cfg(debug_assertions)]
    if arguments == ["paired-mcp-call"] {
        return mcp_paired::call_seam().await;
    }
    #[cfg(debug_assertions)]
    if arguments == ["tool-dispatch"] {
        return lumen_backend::tool_dispatch_seam().await;
    }
    if arguments == ["tool-host"] {
        return lumen_backend::tool_host::run().await;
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
    if arguments == ["photo-import"] {
        return lumen_backend::photo_import_job::run().await;
    }
    if arguments == ["photo-publish"] {
        return lumen_backend::photo_publish::run().await;
    }
    if arguments.first().is_some_and(|s| s == "photo-codec") {
        std::process::exit(photo_codec::run(&arguments[1..]).await.err().unwrap_or(0));
    }
    if arguments == ["migrate"] {
        let url = env::var("LUMEN_DATABASE_URL").map_err(|_| "LUMEN_DATABASE_URL is required")?;
        println!("{}", lumen_backend::migrate::run(&url).await?);
        lumen_backend::migrate::runtime_files()?;
        return Ok(());
    }
    if let [mode, email @ ..] = arguments.as_slice()
        && mode == "password-link"
        && email.len() <= 1
    {
        let url = env::var("LUMEN_DATABASE_URL").map_err(|_| "LUMEN_DATABASE_URL is required")?;
        let origin = env::var("LUMEN_ORIGIN").map_err(|_| "LUMEN_ORIGIN is required")?;
        let english = env::var("LUMEN_LANG").as_deref() != Ok("de");
        let email = email.first().map(String::as_str);
        match lumen_backend::access::password_link(&url, &origin, email, english).await {
            Ok(said) => println!("{said}"),
            Err(why) => {
                eprintln!("Lumen: {why}");
                std::process::exit(1);
            }
        }
        return Ok(());
    }
    if arguments.first().is_some_and(|s| s == "worker") {
        return lumen_backend::worker::run(&arguments[1..]).await;
    }
    // encoder: bundle the memory search model and runtime at image build time.
    if let [mode, target] = arguments.as_slice()
        && mode == "memory-install"
    {
        return lumen_backend::memory_install::run(target).await;
    }
    if arguments == ["engine-fetch"] {
        lumen_backend::engine_program::fetch().await;
        return Ok(());
    }
    // code-runtime: bound a Git child's heap, then become it.
    if arguments
        .first()
        .is_some_and(|mode| mode == "code-git-exec")
    {
        return Err(lumen_backend::coderun::git_exec(&arguments[1..]).into());
    }
    if let [mode, command] = arguments.as_slice()
        && mode == "code-ssh-command"
    {
        std::process::exit(lumen_backend::coderun::ssh_command(command.clone()).await);
    }
    // code-runtime: one command on Lumen's computer; without an argument it comes on standard input.
    if let [mode, command @ ..] = arguments.as_slice()
        && mode == "computer-command"
        && command.len() <= 1
    {
        std::process::exit(lumen_backend::own_computer::command(command.first().cloned()).await);
    }
    if arguments.first().is_some_and(|a| a == "update-probe") {
        return lumen_backend::server_updates::probe(&arguments[1..]).await;
    }
    if arguments == ["chart-init"] {
        std::process::exit(chart_init::run().await);
    }
    if arguments.first().is_some_and(|a| a == "probe") {
        std::process::exit(http_probe::run(&arguments[1..]).await);
    }
    if arguments.first().is_some_and(|a| a == "container-install") {
        // Its web probe brings its own runtime, which a thread driving this one may not start.
        let rest = arguments[1..].to_vec();
        let installer = move || container_install::main(&rest);
        std::process::exit(tokio::task::spawn_blocking(installer).await?);
    }
    if arguments == ["code-runtime"] {
        return lumen_backend::coderun::serve().await;
    }
    if arguments == ["code-runtime", "--health"] {
        return lumen_backend::coderun::health().await;
    }
    if arguments == ["tool"] {
        return lumen_backend::tool::run().await.map_err(Into::into);
    }
    let mode = match arguments.as_slice() {
        [value] if value == "--help" => {
            println!("{USAGE}");
            return Ok(());
        }
        [value] if value == "api" => value.as_str(),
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
    let listener = TcpListener::bind(address).await?.into_std()?;
    let url = env::var("LUMEN_DATABASE_URL").map_err(|_| "LUMEN_DATABASE_URL is required")?;
    let origin = env::var("LUMEN_ORIGIN").map_err(|_| "LUMEN_ORIGIN is required")?;
    let database = tokio::select! {
        database = open_database(&url, &origin, &listener) => database?,
        _ = terminate.recv() => return Ok(()),
        _ = interrupt.recv() => return Ok(()),
    };
    let listener = TcpListener::from_std(listener)?.tap_io(|stream| {
        if stream.set_nodelay(true).is_err() {
            eprintln!("lumen-backend TCP_NODELAY could not be enabled");
        }
    });
    lumen_backend::resume_meetings(&database).await;
    tokio::spawn(lumen_backend::engine_program::keep());
    let router = api::router(database.clone());
    let (stop, stopped) = oneshot::channel();
    let (push_stop, push_stopped) = oneshot::channel();
    let push = tokio::spawn(lumen_backend::push_background::run(
        database.clone(),
        push_stopped,
    ));
    let (hints_stop, hints_stopped) = oneshot::channel();
    let hints = tokio::spawn(hints::run(database.clone(), hints_stopped));
    let (recordings_stop, recordings_stopped) = oneshot::channel();
    let recordings = tokio::spawn(lumen_backend::meeting_recording::run(
        database.clone(),
        recordings_stopped,
    ));
    let (said_stop, said_stopped) = oneshot::channel();
    let said = tokio::spawn(lumen_backend::chat_said::run(
        database.clone(),
        said_stopped,
    ));
    // auth: the login budget keys on the TCP peer, or on the trusted gateway's client entry.
    lumen_backend::access::trust_forwarding_proxy();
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
    // A computer's open question for work is answered now; the server would otherwise wait for it.
    lumen_backend::close_programs();
    let _ = stop.send(());
    let _ = push_stop.send(());
    let _ = hints_stop.send(());
    let _ = recordings_stop.send(());
    let _ = said_stop.send(());
    tokio::time::timeout(Duration::from_secs(10), async {
        // What a meeting still waits to have written is noted before the database goes.
        lumen_backend::close_meetings().await;
        (&mut serving).await?;
        push.await.map_err(std::io::Error::other)?;
        hints.await.map_err(std::io::Error::other)?;
        recordings.await.map_err(std::io::Error::other)?;
        said.await.map_err(std::io::Error::other)?;
        database.close().await;
        Ok::<(), std::io::Error>(())
    })
    .await
    .map_err(|_| "Shutdown drain exceeded 10 seconds")??;
    eprintln!("lumen-backend stopped mode={mode}");
    Ok(())
}

/// The routes call `crate::code_runtime::router`, and tests quote both that call and the library's declaration.
mod code_runtime {
    pub use lumen_backend::code_runtime::routes as router;
}
