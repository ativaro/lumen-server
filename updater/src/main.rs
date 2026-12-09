mod model;
mod runtime;

use anyhow::{Context, Result, bail, ensure};
use chrono::{Timelike, Utc};
use model::Mode;
use runtime::Runtime;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    fs,
    io::Read,
    os::unix::fs::{FileTypeExt, OpenOptionsExt, PermissionsExt, chown},
    path::PathBuf,
    sync::Arc,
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
    Install { sequence: u64 },
    Rollback { sequence: u64 },
    Policy { mode: Mode, hour: u8 },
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
    if let Err(recovery_error) = runtime.recover().await {
        let _ = runtime.recovery_failure(&recovery_error);
    } else if runtime.state.lock().unwrap().phase != "recovered" {
        let _ = runtime.phase("failed", &format!("Vorgang nicht abgeschlossen: {error:#}"));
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
        let worker = runtime.clone();
        tokio::spawn(async move {
            if let Err(error) = perform(&worker, request).await {
                failure(&worker, error).await;
            }
            drop(guard);
        });
        json!({"ok": true, "data": {"accepted": true}})
    } else {
        json!({"ok": false, "error": "Ein Updatevorgang läuft bereits."})
    };
    write
        .write_all((serde_json::to_string(&reply)? + "\n").as_bytes())
        .await?;
    Ok(())
}

async fn scheduled(runtime: Arc<Runtime>) {
    let mut interval = tokio::time::interval(std::time::Duration::from_secs(60));
    loop {
        interval.tick().await;
        let Ok(_guard) = runtime.operation.try_lock() else {
            continue;
        };
        let Ok(host) = runtime.host_lock_synced() else {
            continue;
        };
        let state = runtime.state.lock().unwrap().clone();
        if matches!(state.phase.as_str(), "recovery_failed" | "opening_failed") {
            continue;
        }
        let now = Utc::now();
        // The check does not keep the host lock for the network (see `perform`); `_guard` keeps the operation single.
        drop(host);
        if state
            .checked_at
            .is_none_or(|t| now.timestamp() - t >= 21_600)
            && let Err(e) = runtime.check().await
        {
            failure(&runtime, e).await;
            continue;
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
        if state.held_sequence == Some(release.sequence) {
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
            let lock = fs::OpenOptions::new()
                .create(true)
                .truncate(false)
                .write(true)
                .mode(0o600)
                .open(root.join("updater/process.lock"))?;
            lock.try_lock().context("Ein Updater läuft bereits.")?;
            let runtime = Arc::new(Runtime::open(root.clone())?);
            runtime.verify_installation().await?;
            let recovery_lock = runtime.host_lock()?;
            if let Err(error) = runtime.recover().await {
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
            tokio::spawn(scheduled(runtime.clone()));
            loop {
                let (stream, _) = listener.accept().await?;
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

    /// A data folder as the installer leaves it, whose channel takes the connection and never answers: a check
    /// hangs in its request. The receiver holds the connections and tells when one comes.
    fn silent_channel(
        name: &str,
    ) -> (
        Arc<Runtime>,
        tokio::sync::mpsc::UnboundedReceiver<tokio::net::TcpStream>,
    ) {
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
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let config = runtime::Config {
            channel: format!(
                "https://127.0.0.1:{}/release.json",
                listener.local_addr().unwrap().port()
            ),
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
        let (held, asked) = tokio::sync::mpsc::unbounded_channel();
        let listener = tokio::net::TcpListener::from_std(listener).unwrap();
        tokio::spawn(async move {
            while let Ok((stream, _)) = listener.accept().await {
                let _ = held.send(stream);
            }
        });
        (Arc::new(Runtime::open(root).unwrap()), asked)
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
}
