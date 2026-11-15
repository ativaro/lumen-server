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
    let _lock = runtime.host_lock()?;
    runtime.reconcile_images()?;
    match request {
        Request::Check => runtime.check().await,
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
        Request::Status => Ok(()),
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
        let Ok(_host) = runtime.host_lock() else {
            continue;
        };
        if runtime.reconcile_images().is_err() {
            continue;
        }
        let state = runtime.state.lock().unwrap().clone();
        if matches!(state.phase.as_str(), "recovery_failed" | "opening_failed") {
            continue;
        }
        let now = Utc::now();
        if state
            .checked_at
            .is_none_or(|t| now.timestamp() - t >= 21_600)
            && let Err(e) = runtime.check().await
        {
            failure(&runtime, e).await;
            continue;
        }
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
            let channel = args.next().context("Kanal fehlt.")?;
            let registry = args.next().context("Registry fehlt.")?;
            let public_path = args.next().context("Öffentlicher Schlüssel fehlt.")?;
            use base64::{Engine, prelude::BASE64_STANDARD};
            let pem = fs::read_to_string(public_path)?;
            let der = BASE64_STANDARD.decode(
                pem.lines()
                    .filter(|l| !l.starts_with("---"))
                    .collect::<String>(),
            )?;
            ensure!(
                der.len() == 44 && der[..12] == [48, 42, 48, 5, 6, 3, 43, 101, 112, 3, 33, 0],
                "Ein öffentlicher Ed25519-PEM-Schlüssel wird benötigt."
            );
            let mut input = String::new();
            std::io::stdin().take(16_385).read_to_string(&mut input)?;
            ensure!(input.len() <= 16_384, "Konfiguration ist zu groß.");
            let mut lines = input.lines();
            let username = lines.next().context("Paketbenutzer fehlt.")?.to_owned();
            let token = lines.next().context("Paket-Token fehlt.")?.to_owned();
            ensure!(lines.next().is_none(), "Ungültige Zugangsdaten.");
            runtime::configure(
                &root,
                channel,
                registry,
                BASE64_STANDARD.encode(&der[12..]),
                username,
                token,
            )?;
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
            let compose = PathBuf::from(
                args.next()
                    .unwrap_or_else(|| "/opt/lumen/compose.yaml".into()),
            );
            let lock = fs::OpenOptions::new()
                .create(true)
                .truncate(false)
                .write(true)
                .mode(0o600)
                .open(root.join("updater/process.lock"))?;
            lock.try_lock().context("Ein Updater läuft bereits.")?;
            let runtime = Arc::new(Runtime::open(root.clone(), compose)?);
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
}
