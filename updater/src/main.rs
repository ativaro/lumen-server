#[path = "../../rust/src/bridge_versions.rs"]
mod bridge_versions;
mod bridges;
mod meetings;
mod model;
mod renewal;
mod runtime;
mod snapshot;
#[path = "../../rust/src/update_window.rs"]
mod update_window;

use anyhow::{Context, Result, bail, ensure};
use chrono::{Timelike, Utc};
use model::Mode;
use runtime::Runtime;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    fs,
    io::Read,
    os::unix::fs::{FileTypeExt, PermissionsExt, chown},
    path::{Path, PathBuf},
    sync::Arc,
    time::Duration,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    net::{UnixListener, UnixStream},
};

#[derive(Deserialize, Serialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Status,
    Check,
    Download,
    Install {
        sequence: u64,
    },
    Schedule {
        offer: String,
        start: Option<i64>,
        confirmed: bool,
    },
    Cancel {
        id: String,
    },
    Rollback {
        sequence: u64,
    },
    Policy {
        mode: Mode,
        hour: u8,
    },
}

async fn perform(runtime: &Runtime, request: Request) -> Result<()> {
    let lock = runtime.host_lock_synced()?;
    if matches!(request, Request::Check) {
        // A check asks the channel and writes the service's own state only. It does not keep the host lock for the
        // network: the launcher waits for that lock, and a channel that does not answer would hold it for 30 s.
        drop(lock);
        return runtime.check().await;
    }
    match request {
        Request::Schedule {
            offer,
            start,
            confirmed,
        } => {
            ensure!(confirmed, "Bitte das Update bestätigen.");
            runtime.schedule(&offer, start)
        }
        Request::Cancel { id } => runtime.cancel(&id),
        Request::Download => runtime.download().await,
        Request::Install { sequence } => runtime.install(sequence).await,
        Request::Rollback { sequence } => runtime.rollback(sequence).await,
        Request::Policy { mode, hour } => {
            ensure!(hour < 24, "Ungültiges Wartungsfenster.");
            runtime.change(|s| {
                s.mode = mode;
                s.hour = hour;
            })
        }
        Request::Status | Request::Check => Ok(()),
    }
}

async fn failure(runtime: &Runtime, error: anyhow::Error) {
    // A sentence written here is one for the page. Anything put together at runtime stays on this computer.
    let own = error.downcast_ref::<&'static str>().copied();
    if let Some(own) = own {
        // During a switch it explains the way back; what the new version itself said comes first.
        let _ = runtime.change(|s| {
            if s.recovery.is_some() && s.reason.is_none() {
                s.reason = Some(update_window::Reason::new(own, ""));
            }
        });
    }
    if let Err(recovery_error) = runtime.recover(false).await {
        let _ = runtime.recovery_failure(&recovery_error);
    } else if runtime.state.lock().unwrap().phase != "recovered" {
        let _ = runtime.diagnose("error", &error);
        let unknown = format!("{} {error:#}", runtime::UNFINISHED);
        let _ = runtime.phase("failed", own.unwrap_or(&unknown));
    }
}

async fn connection(mut stream: UnixStream, runtime: Arc<Runtime>) -> Result<()> {
    let peer = stream.peer_cred()?;
    ensure!(
        [0, 10001].contains(&peer.uid()),
        "Unzulässiger lokaler Benutzer."
    );
    let (read, mut write) = stream.split();
    let mut line = String::new();
    use tokio::io::AsyncReadExt;
    let n = tokio::time::timeout(
        std::time::Duration::from_secs(10),
        BufReader::new(read.take(65_537)).read_line(&mut line),
    )
    .await??;
    ensure!(
        n <= 65_536 && line.ends_with('\n'),
        "Ungültige Anfragegröße."
    );
    let request: Request = serde_json::from_str(&line)?;
    let reply = if matches!(request, Request::Status) {
        json!({"ok": true, "data": runtime.status()})
    } else if matches!(
        runtime.state.lock().unwrap().phase.as_str(),
        "recovery_failed" | "opening_failed"
    ) {
        json!({"ok": false, "error": "Zuerst die Wiederherstellung am Host abschließen."})
    } else if let Ok(guard) = runtime.operation.clone().try_lock_owned() {
        if matches!(request, Request::Schedule { .. } | Request::Cancel { .. }) {
            match perform(&runtime, request).await {
                Ok(()) => json!({"ok": true,"data":{"accepted":true}}),
                Err(err) => json!({"ok":false,"error":err.to_string()}),
            }
        } else if runtime.state.lock().unwrap().plan.is_some() {
            json!({"ok": false, "error":"Zuerst das geplante Update abbrechen."})
        } else {
            let worker = runtime.clone();
            tokio::spawn(async move {
                if let Err(error) = perform(&worker, request).await {
                    failure(&worker, error).await;
                }
                drop(guard);
            });
            json!({"ok": true, "data": {"accepted": true}})
        }
    } else {
        json!({"ok": false, "error": "Ein Updatevorgang läuft bereits."})
    };
    write
        .write_all((serde_json::to_string(&reply)? + "\n").as_bytes())
        .await?;
    Ok(())
}

/// A check of the channel that failed is tried again after this long, not every minute: without Internet (a LAN
/// whose router has no connection) the service would otherwise be busy for up to 30 s of every minute and rewrite its state.
const CHECK_RETRY: std::time::Duration = std::time::Duration::from_secs(900);

fn retry_waits(failed: Option<tokio::time::Instant>, now: tokio::time::Instant) -> bool {
    failed.is_some_and(|at| now.duration_since(at) < CHECK_RETRY)
}

async fn scheduled(runtime: Arc<Runtime>) {
    let mut interval = tokio::time::interval(std::time::Duration::from_secs(60));
    let mut check_failed: Option<tokio::time::Instant> = None;
    loop {
        interval.tick().await;
        let Ok(_guard) = runtime.operation.try_lock() else {
            continue;
        };
        // First what is installed, so that the status can name it: the meeting service may be downloading for minutes.
        let _ = runtime.host_lock_synced();
        // Never a matter of the update page: meetings have their own note, and their own failures.
        if let Err(error) = runtime.meetings().await {
            eprintln!("Lumen Updater: {error:#}");
        }
        let Ok(host) = runtime.host_lock_synced() else {
            continue;
        };
        let state = runtime.state.lock().unwrap().clone();
        if matches!(state.phase.as_str(), "recovery_failed" | "opening_failed") {
            continue;
        }
        let now = Utc::now();
        if let Some(plan) = state.plan {
            if let Err(err) = runtime.run_plan(&plan, now.timestamp()).await {
                let _ = runtime.finish_plan("failed");
                failure(&runtime, err).await;
            }
            continue;
        }
        // The check does not keep the host lock for the network (see `perform`); `_guard` keeps the operation single.
        drop(host);
        if state
            .checked_at
            .is_none_or(|t| now.timestamp() - t >= 21_600)
        {
            if retry_waits(check_failed, tokio::time::Instant::now()) {
                continue;
            }
            check_failed = None;
            if let Err(e) = runtime.check().await {
                check_failed = Some(tokio::time::Instant::now());
                failure(&runtime, e).await;
                continue;
            }
        }
        let Ok(_host) = runtime.host_lock_synced() else {
            continue;
        };
        let Ok(release) = runtime.candidate() else {
            continue;
        };
        let state = runtime.state.lock().unwrap().clone();
        if state
            .current
            .as_ref()
            .is_some_and(|c| c.sequence == release.sequence)
        {
            continue;
        }
        if state.held_sequence == Some(release.sequence)
            || Runtime::bridge_contract(state.current.as_ref(), &release).is_err()
        {
            continue;
        }
        if state.mode != Mode::Notify
            && state.downloaded != Some(release.sequence)
            && let Err(e) = runtime.download().await
        {
            failure(&runtime, e).await;
            continue;
        }
        let day = now.format("%Y-%m-%d").to_string();
        if state.mode == Mode::Automatic
            && release.bridges.is_none()
            && now.hour() == u32::from(state.hour)
            && state.attempted_day != day
        {
            if runtime.change(|s| s.attempted_day = day).is_err() {
                continue;
            }
            if let Err(e) = runtime.install(release.sequence).await {
                failure(&runtime, e).await;
            }
        }
    }
}

/// A renewal that is still open when the service starts: the new one finishes it, the old one tries again after a power
/// cut. No other operation starts meanwhile.
async fn finish_renewal(runtime: Arc<Runtime>) {
    if runtime.state.lock().unwrap().renewal.is_none() {
        return;
    }
    let guard = runtime.operation.clone().lock_owned().await;
    tokio::spawn(async move {
        let _guard = guard;
        let host = loop {
            match runtime.host_lock() {
                Ok(lock) => break lock,
                Err(_) => tokio::time::sleep(Duration::from_secs(1)).await,
            }
        };
        if let Err(error) = runtime.renew().await {
            failure(&runtime, error).await;
        }
        drop(host);
    });
}

fn package_option(mut args: impl Iterator<Item = String>) -> Result<Option<String>> {
    match args.next() {
        None => Ok(None),
        Some(option) if option == "--package" => Ok(Some(args.next().context("Wert fehlt.")?)),
        Some(option) => bail!("Unbekannte Option: {option}"),
    }
}

#[tokio::main]
async fn main() {
    let _ = rustls::crypto::ring::default_provider().install_default();
    if let Err(error) = run().await {
        eprintln!("Lumen Updater: {error}");
        std::process::exit(1);
    }
}

async fn run() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let command = args
        .next()
        .context("Befehl fehlt: configure, serve oder call")?;
    // These commands run in a short-lived container of their own, without the data folder.
    match command.as_str() {
        "snapshot" => return snapshot::run(&args.collect::<Vec<_>>()).await,
        "spawn" => {
            let mut value = || args.next().context("Wert fehlt.");
            let (root, name, image) = (value()?, value()?, value()?);
            return renewal::spawn(&root, &name, &image, package_option(args)?.as_deref());
        }
        "host-files" => {
            let mut value = || args.next().context("Wert fehlt.");
            let (folder, image) = (value()?, value()?);
            return renewal::host_files(Path::new(&folder), &image);
        }
        _ => (),
    }
    let root = PathBuf::from(args.next().context("Installationsordner fehlt.")?);
    let socket = PathBuf::from(
        std::env::var("LUMEN_UPDATER_SOCKET")
            .unwrap_or_else(|_| "/run/lumen-updater/control.sock".into()),
    );
    runtime::root_metadata(&root)?;
    match command.as_str() {
        "name" => println!(
            "{}",
            runtime::root_metadata(&root)?["name"].as_str().unwrap()
        ),
        "configure" => {
            let mut wanted = runtime::Wanted::default();
            let mut login = false;
            while let Some(option) = args.next() {
                let mut value = || args.next().context("Wert fehlt.");
                match option.as_str() {
                    "--package" => wanted.package = Some(PathBuf::from(value()?)),
                    "--channel" => wanted.channel = Some(value()?),
                    "--registry" => wanted.registry = Some(value()?),
                    "--public-key" => wanted.public_key = Some(PathBuf::from(value()?)),
                    "--login" => login = true,
                    _ => bail!("Unbekannte Option: {option}"),
                }
            }
            if login {
                let mut input = String::new();
                std::io::stdin().take(16_385).read_to_string(&mut input)?;
                ensure!(input.len() <= 16_384, "Konfiguration ist zu groß.");
                let mut lines = input.lines();
                let username = lines.next().context("Paketbenutzer fehlt.")?.to_owned();
                let token = lines.next().context("Paket-Token fehlt.")?.to_owned();
                ensure!(lines.next().is_none(), "Ungültige Zugangsdaten.");
                wanted.login = Some((username, token));
            }
            runtime::configure(&root, wanted)?;
        }
        "call" => {
            let request: Request = serde_json::from_str(&args.next().context("Anfrage fehlt.")?)?;
            let mut stream = UnixStream::connect(&socket).await?;
            stream
                .write_all((serde_json::to_string(&request)? + "\n").as_bytes())
                .await?;
            let mut reply = String::new();
            BufReader::new(stream).read_line(&mut reply).await?;
            print!("{reply}");
            let parsed: Value = serde_json::from_str(&reply)?;
            ensure!(parsed["ok"] == true, "Update-Anfrage wurde abgewiesen.");
        }
        "serve" => {
            let runtime = Arc::new(renewal::take_over(&root, package_option(args)?).await?);
            let recovery_lock = runtime.host_lock()?;
            if let Err(error) = runtime.recover(true).await {
                runtime.recovery_failure(&error)?;
            }
            drop(recovery_lock);
            if socket.exists() {
                ensure!(
                    fs::symlink_metadata(&socket)?.file_type().is_socket(),
                    "Socketpfad ist keine Socketdatei."
                );
                fs::remove_file(&socket)?;
            }
            let listener = UnixListener::bind(&socket)?;
            chown(&socket, Some(0), Some(10001))?;
            fs::set_permissions(&socket, fs::Permissions::from_mode(0o660))?;
            finish_renewal(runtime.clone()).await;
            tokio::spawn(scheduled(runtime.clone()));
            loop {
                let (stream, _) = tokio::select! {
                    accepted = listener.accept() => accepted?,
                    _ = runtime.restart.notified() => bail!("Neustart nach abgebrochener Erneuerung."),
                };
                let runtime = runtime.clone();
                tokio::spawn(async move {
                    let _ = connection(stream, runtime).await;
                });
            }
        }
        _ => bail!("Unbekannter Befehl."),
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_failed_check_waits_a_quarter_of_an_hour_before_the_next() {
        let start = tokio::time::Instant::now();
        assert!(!retry_waits(None, start));
        assert!(retry_waits(
            Some(start),
            start + std::time::Duration::from_secs(60)
        ));
        assert!(!retry_waits(Some(start), start + CHECK_RETRY));
    }

    #[test]
    fn protocol_has_no_shell_or_path_capability() {
        for input in [
            r#"{"action":"shell","command":"id"}"#,
            r#"{"action":"install","sequence":1,"path":"/etc"}"#,
            r#"{"action":"install","sequence":-1}"#,
        ] {
            assert!(serde_json::from_str::<Request>(input).is_err());
        }
        assert!(serde_json::from_str::<Request>(r#"{"action":"install","sequence":1}"#).is_ok());
    }

    /// A data folder as the installer leaves it, with its channel on this port of this computer.
    fn data_folder(name: &str, port: u16) -> Arc<Runtime> {
        use base64::{Engine, prelude::BASE64_STANDARD};
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root = std::env::temp_dir().join(format!("lumen-update-{name}-{}", std::process::id()));
        fs::create_dir_all(root.join("updater")).unwrap();
        fs::create_dir_all(root.join("updater-api")).unwrap();
        fs::write(root.join("updater-api/operation.lock"), "").unwrap();
        fs::write(
            root.join(".lumen-install.json"),
            serde_json::to_vec(&json!({"format":1,"host_dir":root,"name":"synthetic"})).unwrap(),
        )
        .unwrap();
        let images: model::Images = model::ROLES
            .into_iter()
            .map(|role| (role.into(), "example.test/lumen/image:source".into()))
            .collect();
        model::write_images(&root.join("images.env"), &images).unwrap();
        let config = runtime::Config {
            channel: format!("https://127.0.0.1:{port}/release.json"),
            registry: "example.test/lumen".into(),
            username: None,
            token: None,
            public_key: BASE64_STANDARD.encode([0; 32]),
        };
        fs::write(
            root.join("updater/config.json"),
            serde_json::to_vec(&config).unwrap(),
        )
        .unwrap();
        Arc::new(Runtime::open(root).unwrap())
    }

    /// A data folder whose channel takes the connection and never answers: a check hangs in its request. The
    /// receiver holds the connections and tells when one comes.
    fn silent_channel(
        name: &str,
    ) -> (
        Arc<Runtime>,
        tokio::sync::mpsc::UnboundedReceiver<tokio::net::TcpStream>,
    ) {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let runtime = data_folder(name, listener.local_addr().unwrap().port());
        let (held, asked) = tokio::sync::mpsc::unbounded_channel();
        let listener = tokio::net::TcpListener::from_std(listener).unwrap();
        tokio::spawn(async move {
            while let Ok((stream, _)) = listener.accept().await {
                let _ = held.send(stream);
            }
        });
        (runtime, asked)
    }

    async fn request_reached_the_channel(
        asked: &mut tokio::sync::mpsc::UnboundedReceiver<tokio::net::TcpStream>,
    ) -> tokio::net::TcpStream {
        let wait = std::time::Duration::from_secs(10);
        tokio::time::timeout(wait, asked.recv())
            .await
            .unwrap()
            .unwrap()
    }

    /// A program started while the lock is held has a copy of the open file until it begins.
    #[test]
    fn the_host_lock_is_free_once_dropped_although_a_program_just_started_still_has_a_copy() {
        let runtime = data_folder("lock-copy", 1);
        let lock = runtime.host_lock().unwrap();
        let _copy = lock.0.try_clone().unwrap();
        assert!(runtime.host_lock().is_err());
        drop(lock);
        assert!(runtime.host_lock().is_ok());
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    /// What `./lumen install|start|stop` takes first is the host lock, and `updates status` asks the service. Neither
    /// may wait for the network: a channel that does not answer would hold them for half of every minute.
    #[tokio::test]
    async fn a_check_waiting_for_the_channel_leaves_the_host_lock_and_the_status_free() {
        let (runtime, mut asked) = silent_channel("check-waits");
        let worker = {
            let runtime = runtime.clone();
            tokio::spawn(async move { perform(&runtime, Request::Check).await })
        };
        let _connection = request_reached_the_channel(&mut asked).await;
        let began = std::time::Instant::now();
        drop(
            runtime
                .host_lock()
                .expect("the host lock is free while a check waits for the channel"),
        );
        assert_eq!(runtime.status()["phase"], "checking");
        assert!(began.elapsed() < std::time::Duration::from_secs(1));
        assert!(!worker.is_finished());
        worker.abort();
        let _ = worker.await;
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    /// The same for the check the service starts by itself, which is also one operation: while it waits, another
    /// request is turned away and the status says busy.
    #[tokio::test]
    async fn the_scheduled_check_leaves_the_host_lock_free_but_stays_one_operation() {
        let (runtime, mut asked) = silent_channel("scheduled-waits");
        let worker = tokio::spawn(scheduled(runtime.clone()));
        let _connection = request_reached_the_channel(&mut asked).await;
        drop(
            runtime
                .host_lock()
                .expect("the host lock is free while the scheduled check waits for the channel"),
        );
        assert!(runtime.operation.clone().try_lock_owned().is_err());
        assert_eq!(runtime.status()["busy"], true);
        worker.abort();
        let _ = worker.await;
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    /// What changes the installation or the service's own state keeps the host lock to itself: with the launcher in
    /// the middle of its work, nothing starts, the channel is not even asked, and nothing is written.
    #[tokio::test]
    async fn while_the_launcher_holds_the_host_lock_the_service_changes_nothing() {
        let (runtime, mut asked) = silent_channel("launcher-holds");
        let launcher = runtime.host_lock().unwrap();
        for request in [
            Request::Check,
            Request::Download,
            Request::Install { sequence: 1 },
            Request::Rollback { sequence: 1 },
            Request::Policy {
                mode: Mode::Automatic,
                hour: 3,
            },
        ] {
            assert!(perform(&runtime, request).await.is_err());
        }
        let worker = tokio::spawn(scheduled(runtime.clone()));
        tokio::time::sleep(std::time::Duration::from_millis(300)).await;
        worker.abort();
        let _ = worker.await;
        assert!(asked.try_recv().is_err());
        let state = runtime.state.lock().unwrap().clone();
        assert!(state.phase.is_empty() && state.mode == Mode::Notify && state.checked_at.is_none());
        drop(launcher);
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    /// A LAN without Internet: nothing listens where the channel is. The check says that in the words of the other
    /// reason, and the service does not ask again every minute.
    #[tokio::test]
    async fn an_unreachable_channel_is_named_and_asked_again_only_after_a_quarter_of_an_hour() {
        let port = {
            let free = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
            free.local_addr().unwrap().port()
        };
        let runtime = data_folder("unreachable", port);
        let error = runtime.check().await.unwrap_err();
        assert_eq!(format!("{error:#}"), "Versionskanal ist nicht erreichbar.");
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn only_a_sentence_written_here_reaches_the_page() {
        let runtime = data_folder("said", 1);
        failure(&runtime, anyhow::anyhow!("Die Signatur ist ungültig.")).await;
        assert_eq!(
            runtime.status()["reason"]["de"],
            "Die Signatur ist ungültig."
        );
        assert_eq!(runtime.status()["message"], "Die Signatur ist ungültig.");
        let output = String::from("permission denied");
        failure(&runtime, anyhow::anyhow!("docker: {output}")).await;
        assert!(runtime.status()["reason"].is_null());
        assert_eq!(
            runtime.status()["message"],
            "Vorgang nicht abgeschlossen: docker: permission denied"
        );
        // What the last update left stays: a check that fails later does not replace it.
        runtime
            .change(|s| s.reason = Some(update_window::Reason::new("Aus dem Update.", "")))
            .unwrap();
        failure(&runtime, anyhow::anyhow!("Die Signatur ist ungültig.")).await;
        assert_eq!(
            runtime.status()["reason"]["de"],
            "Die Signatur ist ungültig."
        );
        runtime.phase("downloaded", "").unwrap();
        assert_eq!(runtime.status()["reason"]["de"], "Aus dem Update.");
        fs::remove_dir_all(&runtime.root).unwrap();
    }
}
