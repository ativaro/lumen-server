#[path = "../../rust/src/bridge_versions.rs"]
mod bridge_versions;
mod bridges;
mod cluster;
mod meetings;
mod model;
#[path = "../../rust/src/object_format.rs"]
mod object_format;
mod remote;
mod renewal;
mod runtime;
#[path = "../../rust/src/s3_origin.rs"]
mod s3_origin;
#[path = "../../rust/src/server_key.rs"]
mod server_key;
mod snapshot;
#[path = "../../rust/src/update_window.rs"]
mod update_window;
#[path = "../../rust/src/worker_memory.rs"]
mod worker_memory;

use anyhow::{Context, Result, bail, ensure};
use chrono::Utc;
use model::Mode;
use runtime::Runtime;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    fs,
    io::Read,
    os::unix::fs::{FileTypeExt, PermissionsExt, chown},
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader},
    net::{TcpListener, UnixListener, UnixStream},
    sync::OwnedMutexGuard,
};

#[derive(Deserialize, Serialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Remote {
        request: remote::Command,
    },
    Status,
    PauseBackups,
    Backup {
        request: Value,
    },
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
    Offer {
        release: model::Envelope,
    },
    Rollback {
        sequence: u64,
    },
    Policy {
        mode: Mode,
        hour: u8,
        zone: Option<String>,
    },
}

async fn perform(
    runtime: &Runtime,
    request: Request,
    seen: Option<BTreeSet<String>>,
) -> Result<()> {
    let lock = runtime.host_lock_synced(seen.as_ref())?;
    if matches!(request, Request::Install { .. } | Request::Rollback { .. }) {
        runtime.stop_backups().await?;
    }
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
            runtime.schedule(&offer, start)?;
            // Persistence is the acknowledgement. The tick retries draining
            // children before entering the window, independent of cleanup.
            if start.is_none() && runtime.stop_backups().await.is_err() {
                eprintln!("Serversicherung konnte noch nicht angehalten werden.");
            }
            Ok(())
        }
        Request::Cancel { id } => runtime.cancel(&id),
        Request::Offer { release } => runtime.hand_in(release, seen.as_ref()),
        Request::Install { sequence } => runtime.install(sequence).await,
        Request::Download => runtime.download().await,
        Request::Rollback { sequence } => runtime.rollback(sequence).await,
        Request::Policy { mode, hour, zone } => {
            ensure!(hour < 24, "Ungültiges Wartungsfenster.");
            runtime.change(|s| {
                // Nobody chose the hour of a daily installation: without that mode its miss says nothing. An hour
                // chosen by hand stays reported.
                if mode != Mode::Automatic && s.automatic_plan && s.outcome == "missed" {
                    s.last_plan = None;
                    s.outcome.clear();
                    s.reason = None;
                    if s.phase == "missed" {
                        s.phase = "ready".into();
                    }
                }
                s.mode = mode;
                s.hour = hour;
                s.zone = zone;
            })
        }
        Request::Remote { .. }
        | Request::Status
        | Request::Check
        | Request::PauseBackups
        | Request::Backup { .. } => Ok(()),
    }
}

async fn failure(runtime: &Runtime, error: anyhow::Error) {
    // A retry of the Deployment patch must not overwrite the rollout's own result.
    if runtime.cluster.is_some() && runtime.state.lock().unwrap().renewal.is_some() {
        let _ = runtime.diagnose("renewal_error", &error);
        return;
    }
    // A sentence written here is one for the page. Anything put together at runtime stays on this computer.
    let own = error
        .downcast_ref::<&'static str>()
        .copied()
        .or_else(|| error.downcast_ref::<runtime::NoRoom>().map(|room| &*room.0));
    let open = runtime.state.lock().unwrap().switch_pending();
    if let Some(own) = own {
        // During a switch it explains the way back; what the new version itself said comes first.
        let _ = runtime.change(|s| {
            if s.recovery.is_some() && s.reason.is_none() {
                s.reason = Some(update_window::Reason::new(own, ""));
            }
        });
    }
    let recovered = runtime.recover(false).await;
    if !open {
        let _ = runtime.diagnose("error", &error);
        let unknown = format!("{} {error:#}", runtime::UNFINISHED);
        let _ = runtime.phase("failed", own.unwrap_or(&unknown));
    }
    if let Err(recovery_error) = recovered {
        let _ = runtime.recovery_failure(&recovery_error);
    }
}

async fn answer(runtime: &Arc<Runtime>, request: Request) -> Value {
    if let Request::Remote { request } = request {
        return match runtime.remote_request(request).await {
            Ok(data) => json!({"ok":true,"data":data}),
            // Only fixed service text crosses the API. Never echo input, a
            // filesystem path or the output of the provider program.
            Err(e) => json!({"ok":false,"error":e.downcast_ref::<&'static str>().copied()
                .unwrap_or("Die Änderung konnte nicht gespeichert werden. Prüfe den freien Speicherplatz.")}),
        };
    }
    if matches!(request, Request::Status) {
        return json!({"ok": true, "data": runtime.status()});
    }
    // The caller waits ten seconds. Waiting for the operation and looking at what runs share this time: the service's
    // own look every minute holds the operation for a moment and turns no click away, and a way back the caller heard
    // no answer about must not begin behind its back.
    let until = tokio::time::Instant::now() + runtime.minute / 8;
    let free = tokio::time::timeout_at(until, runtime.operation.clone().lock_owned()).await;
    // Asked after the wait: what held the operation may just have ended there.
    if runtime.state.lock().unwrap().phase == "recovery_failed" {
        json!({"ok": false, "error": "Zuerst die Wiederherstellung am Host abschließen."})
    } else if let Ok(guard) = free {
        let look = tokio::time::timeout_at(until, runtime.observe()).await;
        let late = look.is_err();
        let seen = look.ok().flatten();
        if runtime.pending() {
            json!({"ok": false, "error": "Das letzte Update ist noch nicht abgeschlossen. Lumen versucht es von selbst weiter."})
        } else if !matches!(request, Request::Schedule { .. } | Request::Cancel { .. })
            && runtime.state.lock().unwrap().plan.is_some()
        {
            json!({"ok": false, "error":"Zuerst das geplante Update abbrechen."})
        } else if late && matches!(request, Request::Download | Request::Rollback { .. }) {
            json!({"ok": false, "error": "Updates sind gerade nicht erreichbar. Bitte später noch einmal versuchen."})
        } else if matches!(request, Request::Download | Request::Rollback { .. })
            && runtime.cluster_busy().is_some()
        {
            json!({"ok": false, "error":cluster::OCCUPIED})
        } else if matches!(
            request,
            Request::Schedule { .. }
                | Request::Cancel { .. }
                | Request::Offer { .. }
                | Request::Policy { .. }
        ) {
            // These end at once, and the caller learns why not.
            match perform(runtime, request, seen).await {
                Ok(()) => json!({"ok": true,"data":{"accepted":true}}),
                Err(err) => json!({"ok":false,"error":err.to_string()}),
            }
        } else {
            let worker = runtime.clone();
            tokio::spawn(async move {
                if let Err(error) = perform(&worker, request, seen).await {
                    failure(&worker, error).await;
                }
                drop(guard);
            });
            json!({"ok": true, "data": {"accepted": true}})
        }
    } else {
        json!({"ok": false, "error": "Ein Updatevorgang läuft bereits."})
    }
}

async fn connection(stream: UnixStream, runtime: Arc<Runtime>) -> Result<()> {
    let peer = stream.peer_cred()?;
    ensure!(
        [0, 10001].contains(&peer.uid()),
        "Unzulässiger lokaler Benutzer."
    );
    exchange(stream, runtime, None, peer.uid() == 0).await
}

async fn line(read: &mut (impl AsyncBufReadExt + Unpin)) -> Result<String> {
    let mut line = String::new();
    let n = tokio::time::timeout(
        std::time::Duration::from_secs(10),
        read.take(65_537).read_line(&mut line),
    )
    .await??;
    ensure!(
        n <= 65_536 && line.ends_with('\n'),
        "Ungültige Anfragegröße."
    );
    Ok(line)
}

/// One request and its answer. Over the network (`token`) the first line is the access word; a wrong one is closed
/// without an answer.
async fn exchange(
    stream: impl AsyncRead + AsyncWrite,
    runtime: Arc<Runtime>,
    token: Option<&str>,
    host: bool,
) -> Result<()> {
    let (read, mut write) = tokio::io::split(stream);
    let mut read = BufReader::new(read);
    if let Some(token) = token {
        // Compared as sums, so that the time taken says nothing about the word.
        let sum = |word: &str| ring::digest::digest(&ring::digest::SHA256, word.as_bytes());
        ensure!(
            sum(line(&mut read).await?.trim_end()).as_ref() == sum(token).as_ref(),
            "Falsches Zugangswort."
        );
    }
    let request: Request = serde_json::from_str(&line(&mut read).await?)?;
    let reply = if let Request::Backup { request } = request {
        runtime.browser_backup(request).await
    } else if matches!(request, Request::PauseBackups) {
        // The host launcher holds operation.lock until compose is done.
        json!({"ok":host && runtime.cluster.is_none() && runtime.stop_backups().await.is_ok()})
    } else if !host && matches!(request, Request::Install { .. }) {
        json!({"ok":false,"error":"Bitte das Update bestätigen."})
    } else {
        answer(&runtime, request).await
    };
    write
        .write_all((serde_json::to_string(&reply)? + "\n").as_bytes())
        .await?;
    Ok(())
}

/// While a switch keeps Lumen closed, the cluster's web service points here. The sentence is the application's own.
const HELD: &str = "Lumen installiert gerade ein Update. Bitte gleich noch einmal versuchen.";
const HELD_PAGE: &str = concat!(
    "<!doctype html><meta charset=\"utf-8\"><meta http-equiv=\"refresh\" content=\"30\">",
    "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>Lumen</title>",
    "<body style=\"font-family: system-ui; max-width: 32rem; margin: 20vh auto; padding: 0 1rem\"><h1>Lumen</h1>"
);

/// The answer of the holding page to one path: what the page of the application tries again by itself for its API,
/// a sentence for a person everywhere else. `/updater/ready` is the cluster's probe of this service.
fn held(path: &str, ready: bool) -> String {
    let (status, kind, body) = match path {
        "/updater/ready" if ready => ("200 OK", "text/plain", "ready".into()),
        _ if path.starts_with("/api/") => (
            "503 Service Unavailable",
            "application/json",
            json!({"detail": HELD}).to_string(),
        ),
        _ => (
            "503 Service Unavailable",
            "text/html; charset=utf-8",
            format!(
                "{HELD_PAGE}<p>{HELD}</p><p lang=\"en\">Lumen is installing an update. Please try again in a moment.</p>"
            ),
        ),
    };
    format!(
        "HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {}\r\nRetry-After: 30\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n{body}",
        body.len()
    )
}

async fn hold_one(mut stream: tokio::net::TcpStream, ready: bool) -> Result<()> {
    let mut request = vec![];
    let mut part = [0; 2048];
    while !request.windows(4).any(|end| end == b"\r\n\r\n") {
        ensure!(request.len() < 32_768, "Anfrage zu groß.");
        let n = tokio::time::timeout(Duration::from_secs(10), stream.read(&mut part)).await??;
        ensure!(n > 0, "Anfrage abgebrochen.");
        request.extend_from_slice(&part[..n]);
    }
    let path = String::from_utf8_lossy(&request);
    let path = path.split_whitespace().nth(1).unwrap_or("/");
    stream.write_all(held(path, ready).as_bytes()).await?;
    stream.shutdown().await?;
    // What is still on its way is read: closing over it would take the answer with it.
    let _ = tokio::time::timeout(Duration::from_secs(10), async {
        while stream.read(&mut part).await.is_ok_and(|n| n > 0) {}
    })
    .await;
    Ok(())
}

async fn hold(listener: TcpListener, ready: Arc<AtomicBool>) {
    loop {
        let Ok((stream, _)) = listener.accept().await else {
            tokio::time::sleep(Duration::from_secs(1)).await;
            continue;
        };
        let ready = ready.load(Ordering::Relaxed);
        tokio::spawn(async move {
            let _ = hold_one(stream, ready).await;
        });
    }
}

/// The application of a cluster asks over the network; it knows the access word.
async fn network(listener: TcpListener, token: Arc<str>, runtime: Arc<Runtime>) {
    loop {
        let Ok((stream, _)) = listener.accept().await else {
            tokio::time::sleep(Duration::from_secs(1)).await;
            continue;
        };
        let (runtime, token) = (runtime.clone(), token.clone());
        tokio::spawn(async move {
            let _ = exchange(stream, runtime, Some(&token), false).await;
        });
    }
}

fn setting(name: &str, fallback: &str) -> String {
    std::env::var(name).unwrap_or_else(|_| fallback.to_owned())
}

/// A check of the channel that failed is tried again after this long, not every minute: without Internet (a LAN
/// whose router has no connection) the service would otherwise be busy for up to 30 s of every minute and rewrite its state.
const CHECK_RETRY: std::time::Duration = std::time::Duration::from_secs(900);

fn retry_waits(failed: Option<tokio::time::Instant>, now: tokio::time::Instant) -> bool {
    failed.is_some_and(|at| now.duration_since(at) < CHECK_RETRY)
}

async fn execute_booking(runtime: &Runtime, plan: &update_window::Window, observed: bool) {
    let now = Utc::now().timestamp();
    if plan.open(now) {
        let timed = {
            let s = runtime.state.lock().unwrap();
            s.automatic_plan || s.timed_plan
        };
        // Do not interrupt an unobserved backup. Expiry is still checked on the next tick.
        if timed && !matches!(runtime.wait_for_backup().await, Ok(false)) {
            return;
        }
        if runtime.stop_backups().await.is_err() {
            return;
        }
    }
    // Expiry needs only the clock. The data contract needs a complete view of this installation.
    if plan.open(now) && runtime.cluster.is_some() && !observed {
        return;
    }
    if let Err(err) = Box::pin(runtime.run_plan(plan, now)).await {
        // An unfinished renewal has a durable continuation of its own.
        if runtime.state.lock().unwrap().renewal.is_none() {
            let _ = runtime.finish_plan("failed");
        }
        failure(runtime, err).await;
    }
}

async fn scheduled(runtime: Arc<Runtime>) {
    let mut interval = tokio::time::interval(runtime.minute);
    let mut check_failed: Option<tokio::time::Instant> = None;
    loop {
        interval.tick().await;
        let Ok(_guard) = runtime.operation.try_lock() else {
            continue;
        };
        // First what is installed, so that the status can name it: the meeting service may be downloading for minutes.
        let seen = runtime.observe().await;
        let _ = runtime.host_lock_synced(seen.as_ref());
        // In a cluster the meeting service is the chart's, and `observe` saw the Proton services.
        if runtime.cluster.is_none() {
            // For the page and the choice below, before the meeting service, which may take minutes.
            let _ = runtime.proton_services().await;
            // Never a matter of the update page: meetings have their own note, and their own failures.
            if let Err(error) = runtime.meetings().await {
                eprintln!("Lumen Updater: {error}");
            }
        }
        let Ok(host) = runtime.host_lock_synced(None) else {
            continue;
        };
        let state = runtime.state.lock().unwrap().clone();
        // What is open belongs to `finish`; a backup that cannot be read waits for a person.
        if state.recovery.is_some() || runtime.pending() {
            continue;
        }
        let now = Utc::now();
        if let Some(plan) = &state.plan
            && now.timestamp() >= plan.start
        {
            execute_booking(&runtime, plan, seen.is_some()).await;
            continue;
        }
        // After a missed hour give a ready update the next turn. Keep the normal channel
        // check and booking below. A failed check lets the backup go first on the next tick.
        let update_first = if state.automatic_plan
            && state.outcome == "missed"
            && check_failed.is_none()
            && let Ok(release) = runtime.candidate()
        {
            runtime
                .daily_start(&state, release.sequence, now)
                .await
                .is_ok_and(|start| start.is_some())
        } else {
            false
        };
        if !update_first && runtime.backup_tick(now.timestamp()).await.is_err() {
            eprintln!("Serversicherung konnte nicht gestartet werden.");
        }
        if state.plan.is_some() {
            continue;
        }
        // The check does not keep the host lock for the network (see `perform`); `_guard` keeps the operation single.
        drop(host);
        if !runtime.config.channel.is_empty()
            && state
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
        let Ok(_host) = runtime.host_lock_synced(None) else {
            continue;
        };
        let Ok(release) = runtime.candidate() else {
            continue;
        };
        let state = runtime.state.lock().unwrap().clone();
        // Only a person on the host may proceed when the installed release is unknown.
        if state.current.is_none() {
            continue;
        }
        if state.held_sequence == Some(release.sequence)
            || runtime
                .bridge_contract(state.current.as_ref(), &release)
                .is_err()
        {
            continue;
        }
        if state.mode != Mode::Notify && state.downloaded != Some(release.sequence) {
            // Only the loading: a booking made below waits by itself and says for whom.
            if runtime.cluster_busy().is_some() {
                continue;
            }
            if let Err(e) = runtime.download().await {
                failure(&runtime, e).await;
                continue;
            }
            if runtime.pending() {
                continue;
            }
        }
        // The channel check or the download may have taken hours.
        match runtime.daily(release.sequence, Utc::now()).await {
            Ok(Some(plan)) => execute_booking(&runtime, &plan, seen.is_some()).await,
            Ok(None) => (),
            Err(e) => failure(&runtime, e).await,
        }
    }
}

/// What did not get to its end is tried again while the service runs, further apart each time: a database, a registry
/// or Docker itself may be later than this service after a power cut. The host lock is held for an attempt only.
/// `held`: the operation, taken before anything could be asked, for a renewal that is open at the start and goes on at
/// once (the new service finishes it, the old one tries again after a power cut).
async fn finish(runtime: Arc<Runtime>, mut held: Option<OwnedMutexGuard<()>>) {
    const FIRST: u32 = 10;
    const LAST: u32 = 600;
    let mut pause = if held.is_some() { 0 } else { FIRST };
    loop {
        tokio::time::sleep(runtime.tick * pause).await;
        // A renewal is open too where the opening after its installation had to be tried again.
        let open = || runtime.pending() || runtime.state.lock().unwrap().renewal.is_some();
        if !open() {
            (held, pause) = (None, FIRST);
            continue;
        }
        let guard = match held.take() {
            Some(guard) => guard,
            None => runtime.operation.clone().lock_owned().await,
        };
        let Ok(_host) = runtime.host_lock() else {
            // Somebody has it for a moment; a pause of none would spin.
            (held, pause) = (Some(guard), pause.max(1));
            continue;
        };
        if !open() {
            continue;
        }
        if let Err(error) = runtime.recover(false).await {
            let _ = runtime.recovery_failure(&error);
            pause = (pause * 2).min(LAST);
            continue;
        }
        // A renewal of the service waited for this.
        pause = FIRST;
        if let Err(error) = runtime.renew().await {
            failure(&runtime, error).await;
        }
    }
}

fn package_option(mut args: impl Iterator<Item = String>) -> Result<Option<String>> {
    match args.next() {
        None => Ok(None),
        Some(option) if option == "--package" => Ok(Some(args.next().context("Wert fehlt.")?)),
        Some(option) => bail!("Unbekannte Option: {option}"),
    }
}

fn socket_path() -> PathBuf {
    PathBuf::from(
        std::env::var("LUMEN_UPDATER_SOCKET")
            .unwrap_or_else(|_| "/run/lumen-updater/control.sock".into()),
    )
}

/// Asks the running service; its reply is printed, and a refusal is a failure.
async fn call(request: &Request) -> Result<()> {
    ensure!(
        !matches!(request, Request::Backup { .. }),
        "Nur über den Browser."
    );
    let mut stream = UnixStream::connect(socket_path()).await?;
    stream
        .write_all((serde_json::to_string(request)? + "\n").as_bytes())
        .await?;
    let mut reply = String::new();
    BufReader::new(stream).read_line(&mut reply).await?;
    print!("{reply}");
    let parsed: Value = serde_json::from_str(&reply)?;
    ensure!(parsed["ok"] == true, "Update-Anfrage wurde abgewiesen.");
    Ok(())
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
        "forward-web" => return remote::forward::run(&args.collect::<Vec<_>>()).await,
        "night" => return runtime::server_backup::night().await,
        "snapshot" => return snapshot::run(&args.collect::<Vec<_>>()).await,
        "spawn" => {
            let mut value = || args.next().context("Wert fehlt.");
            let (root, name, image) = (value()?, value()?, value()?);
            return renewal::spawn(&root, &name, &image, package_option(args)?.as_deref()).await;
        }
        "status" => return call(&Request::Status).await,
        "offer" => {
            let mut text = String::new();
            std::io::stdin().take(65_537).read_to_string(&mut text)?;
            let release = serde_json::from_str(&text)
                .context("Das ist kein unterschriebener Versionstext.")?;
            return call(&Request::Offer { release }).await;
        }
        "host-files" => {
            let mut value = || args.next().context("Wert fehlt.");
            let (folder, image) = (value()?, value()?);
            return renewal::host_files(Path::new(&folder), &image);
        }
        _ => (),
    }
    let root = PathBuf::from(args.next().context("Installationsordner fehlt.")?);
    let socket = socket_path();
    // `serve` checks the folder when it opens it; in a cluster it writes the proof itself on an empty volume.
    if command != "serve" {
        runtime::root_metadata(&root)?;
    }
    match command.as_str() {
        // Private, one-shot operation under the same process and host locks as serve.
        "server-backup" => {
            let mut input = Vec::new();
            std::io::stdin().read_to_end(&mut input)?;
            let result = runtime::server_backup::run(root, &input).await?;
            println!("{result}");
        }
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
            call(&serde_json::from_str(
                &args.next().context("Anfrage fehlt.")?,
            )?)
            .await?
        }
        "serve" => {
            // The same detection as the server's.
            let in_cluster = std::env::var_os("KUBERNETES_SERVICE_HOST").is_some();
            let package = package_option(args)?;
            let mut network_access = None;
            let runtime = if in_cluster {
                let token = server_key::updater_token()
                    .context("LUMEN_SECRET_KEY oder LUMEN_UPDATER_TOKEN fehlt.")?;
                // Kubernetes ends a pod with this signal; every step is one that can be taken again.
                let mut end =
                    tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
                tokio::spawn(async move {
                    end.recv().await;
                    std::process::exit(0);
                });
                // Answers before anything else: after a restart in the middle of a switch Lumen is still closed.
                let ready = Arc::new(AtomicBool::new(false));
                let page = TcpListener::bind(setting("LUMEN_UPDATER_HOLD", "0.0.0.0:8080")).await?;
                tokio::spawn(hold(page, ready.clone()));
                let runtime = cluster::take_over(&root, package, &ready).await?;
                network_access = Some((TcpListener::bind("0.0.0.0:8097").await?, token));
                runtime
            } else {
                renewal::take_over(&root, package).await?
            };
            let runtime = Arc::new(runtime);
            let recovery_lock = runtime.host_lock()?;
            if runtime.cluster.is_none() {
                runtime.resume_opening().await?;
            }
            runtime.adopt()?;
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
            if !in_cluster {
                chown(&socket, Some(0), Some(10001))?;
            }
            fs::set_permissions(&socket, fs::Permissions::from_mode(0o660))?;
            let renewing = {
                let state = runtime.state.lock().unwrap();
                state.renewal.is_some() && !state.switch_pending()
            };
            let held = renewing
                .then(|| runtime.operation.clone().try_lock_owned().ok())
                .flatten();
            if let Some((tcp, token)) = network_access {
                tokio::spawn(network(tcp, token.into(), runtime.clone()));
            }
            tokio::spawn(finish(runtime.clone(), held));
            runtime.resume_remote();
            tokio::spawn(scheduled(runtime.clone()));
            let mut end =
                tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
            loop {
                let (stream, _) = tokio::select! {
                    accepted = listener.accept() => accepted?,
                    _=end.recv(), if !in_cluster=>{runtime.stop_backups().await?;return Ok(());},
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
    pub(crate) fn data_folder(name: &str, port: u16) -> Arc<Runtime> {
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

    #[test]
    fn two_targets_keep_one_server_identity_even_after_restart() {
        let rt = data_folder("night-identity", 1);
        let identity = rt.backup_identity().unwrap();
        let reopened = Runtime::open(rt.root.clone()).unwrap();
        assert!(identity == reopened.backup_identity().unwrap());
        fs::remove_dir_all(&rt.root).unwrap();
    }

    /// A program another test starts at this very moment holds a copy of the lock until it runs.
    pub(crate) async fn freed(folder: &fs::File) {
        tokio::time::timeout(Duration::from_secs(2), async {
            while folder.try_lock().is_err() {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
    }

    #[tokio::test]
    async fn update_drains_a_live_backup_child_and_releases_the_directory() {
        let runtime = data_folder("yield-night", 1);
        let app = runtime.root.join("app");
        fs::create_dir(&app).unwrap();
        let writer = fs::File::open(&app).unwrap();
        let (ready, started) = tokio::sync::oneshot::channel();
        let rt = runtime.clone();
        let task = tokio::spawn(async move {
            let hold = fs::File::open(app).unwrap();
            hold.lock_shared().unwrap();
            let mut command = tokio::process::Command::new("/bin/sleep");
            command.arg("3");
            let mut child = runtime::server_backup::child::launch(&rt, &mut command).unwrap();
            ready.send(child.id().unwrap()).unwrap();
            let _ = child.wait().await;
        });
        runtime
            .backups
            .lock()
            .await
            .insert(runtime.home.join("test"), task);
        let pid = started.await.unwrap();
        assert!(writer.try_lock().is_err());
        assert!(runtime.operation.try_lock().is_ok());
        assert!(runtime.host_lock().is_ok());
        let now = Utc::now().timestamp();
        let plan = update_window::Window::new(
            "future".into(),
            "signed".into(),
            Some(now + 300),
            now,
            now + 7200,
        )
        .unwrap();
        runtime.change(|s| s.plan = Some(plan.clone())).unwrap();
        execute_booking(&runtime, &plan, true).await;
        assert_eq!(
            Runtime::open(runtime.root.clone())
                .unwrap()
                .state
                .lock()
                .unwrap()
                .plan,
            Some(plan)
        );
        assert!(writer.try_lock().is_err());
        assert!(Path::new(&format!("/proc/{pid}")).exists());
        let current =
            update_window::Window::new("now".into(), "signed".into(), None, now, now + 7200)
                .unwrap();
        runtime.change(|s| s.plan = Some(current.clone())).unwrap();
        execute_booking(&runtime, &current, true).await;
        freed(&writer).await;
        assert!(!Path::new(&format!("/proc/{pid}")).exists());
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn a_docker_booking_keeps_a_live_backup_and_blocks_another_start() {
        let rt = data_folder("docker-timed", 1);
        let now = Utc::now().timestamp();
        let plan = update_window::Window::new(
            "later".into(),
            "signed".into(),
            Some(now),
            now - 60,
            now + 7200,
        )
        .unwrap();
        rt.change(|s| {
            s.plan = Some(plan.clone());
            s.timed_plan = true;
        })
        .unwrap();
        let (done, wait) = tokio::sync::oneshot::channel::<()>();
        rt.backups.lock().await.insert(
            rt.home.join("first"),
            tokio::spawn(async move {
                let _ = wait.await;
            }),
        );
        execute_booking(&rt, &plan, true).await;
        assert!(!done.is_closed());
        assert_eq!(rt.status()["phase"], "waiting");
        assert_eq!(
            rt.status()["reason"]["en"],
            "Server backup is still running."
        );
        let request = json!({"action":"run","id":"a".repeat(64),"revision":0});
        let answer = rt.browser_backup(request).await;
        assert_eq!(answer["ok"], false);
        assert_eq!(
            answer["error"],
            "Es läuft noch etwas. Versuch es danach noch einmal."
        );
        done.send(()).unwrap();
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn an_update_clock_keeps_its_zone_and_old_settings_keep_utc() {
        let rt = data_folder("update-zone", 1);
        for zone in [Some("Asia/Kathmandu"), None] {
            let mut policy = json!({"action":"policy","mode":"automatic","hour":3});
            if let Some(zone) = zone {
                policy["zone"] = json!(zone);
            }
            let request = serde_json::from_value(policy).unwrap();
            assert_eq!(answer(&rt, request).await["ok"], true);
            let status = Runtime::open(rt.root.clone()).unwrap().status();
            assert_eq!(status["hour"], 3);
            assert_eq!(status["zone"], json!(zone));
        }
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn a_clock_that_does_not_answer_is_no_failed_update() {
        let mut rt = data_folder("update-clock-down", 1);
        // The clock is a program in the API; with Lumen stopped there is nobody to ask.
        let nowhere = rt.root.display().to_string();
        Arc::get_mut(&mut rt).unwrap().programs = nowhere;
        rt.change(|s| {
            s.mode = Mode::Automatic;
            s.zone = Some("Europe/Zurich".into());
            s.downloaded = Some(5);
        })
        .unwrap();
        // An error here would be shown as a failed update although nothing was tried.
        assert!(matches!(rt.daily(5, Utc::now()).await, Ok(None)));
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn a_policy_change_only_succeeds_after_the_write() {
        let runtime = data_folder("policy-write", 1);
        fs::create_dir(runtime.home.join("state.new")).unwrap();
        let policy = || Request::Policy {
            mode: Mode::Download,
            hour: 4,
            zone: None,
        };
        assert_eq!(answer(&runtime, policy()).await["ok"], false);
        fs::remove_dir(runtime.home.join("state.new")).unwrap();
        assert_eq!(answer(&runtime, policy()).await["ok"], true);
        assert_eq!(
            Runtime::open(runtime.root.clone()).unwrap().status()["mode"],
            "download"
        );
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn leaving_the_daily_mode_takes_its_missed_hour_back() {
        let runtime = data_folder("missed-daily", 1);
        let missed = |daily: bool| {
            runtime
                .change(|s| {
                    s.mode = if daily {
                        Mode::Automatic
                    } else {
                        Mode::Download
                    };
                    s.automatic_plan = daily;
                    s.plan = update_window::Window::new("p".into(), "offer".into(), None, 1, 4000);
                })
                .unwrap();
            runtime.finish_plan("missed").unwrap();
        };
        let choose = async |mode| {
            let request = Request::Policy {
                mode,
                hour: 4,
                zone: None,
            };
            assert_eq!(answer(&runtime, request).await["ok"], true);
            let status = runtime.status();
            (
                status["outcome"].clone(),
                status["phase"].clone(),
                status["last_plan"].is_null(),
            )
        };
        missed(true);
        assert_eq!(
            choose(Mode::Download).await,
            (json!(""), json!("ready"), true)
        );
        // An hour somebody chose stays reported, also after a detour over the daily mode.
        missed(false);
        for mode in [Mode::Notify, Mode::Automatic, Mode::Notify] {
            assert_eq!(
                choose(mode).await,
                (json!("missed"), json!("missed"), false)
            );
        }
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[test]
    fn rename_commits_the_booking_even_when_the_directory_sync_fails() {
        let runtime = data_folder("directory-sync", 1);
        runtime.change(|s| s.mode = Mode::Automatic).unwrap();
        model::FAIL_DIRECTORY_SYNC.set(true);
        runtime
            .change(|s| {
                s.mode = Mode::Download;
                s.plan = update_window::Window::new("p".into(), "offer".into(), None, 1, 4000);
            })
            .unwrap();
        let reopened = Runtime::open(runtime.root.clone()).unwrap();
        for status in [runtime.status(), reopened.status()] {
            assert_eq!(status["plan"]["id"], "p");
            assert_eq!(status["mode"], "download");
        }
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[test]
    fn a_shipped_docker_booking_cannot_leave_daily_installation_on() {
        let runtime = data_folder("old-daily", 1);
        let path = runtime.home.join("state.json");
        let state = json!({"plan":{"id":"booked","offer":"pin","start":1,"end":3601},
            "phase":"scheduled","mode":"automatic","hour":5});
        fs::write(&path, state.to_string()).unwrap();
        let service = Runtime::open(runtime.root.clone()).unwrap();
        service.adopt().unwrap();
        let saved: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(saved["mode"], "download");
        service.cancel("booked").unwrap();
        assert_eq!(
            Runtime::open(runtime.root.clone()).unwrap().status()["mode"],
            "download"
        );
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[test]
    fn a_failed_docker_preflight_holds_the_download_too() {
        let runtime = data_folder("docker-hold", 1);
        runtime
            .change(|s| {
                s.plan = Some(
                    update_window::Window::new("p".into(), "pin".into(), None, 1, 4000).unwrap(),
                );
                s.downloaded = Some(8);
            })
            .unwrap();
        runtime.finish_plan("failed").unwrap();
        assert_eq!(
            Runtime::open(runtime.root.clone()).unwrap().status()["held_sequence"],
            8
        );
        fs::remove_dir_all(&runtime.root).unwrap();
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
            tokio::spawn(async move { perform(&runtime, Request::Check, None).await })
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

    /// A click that meets the service's own look every minute waits for it. Behind an operation that goes on it is
    /// turned away within the ten seconds its caller waits, and nothing of it happens afterwards.
    #[tokio::test]
    async fn a_click_waits_for_the_look_and_is_turned_away_behind_an_operation() {
        let mut runtime = data_folder("click-waits", 1);
        // A click waits an eighth of a minute, here one second.
        Arc::get_mut(&mut runtime).unwrap().minute = Duration::from_secs(8);
        let click = |mode| Request::Policy {
            mode,
            hour: 3,
            zone: None,
        };
        let mode = || runtime.state.lock().unwrap().mode.clone();
        let look = runtime.operation.clone().lock_owned().await;
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(200)).await;
            drop(look);
        });
        let answered = answer(&runtime, click(Mode::Automatic)).await;
        assert_eq!(answered["ok"], true, "{answered}");
        assert!(mode() == Mode::Automatic);
        let operation = runtime.operation.clone().lock_owned().await;
        let began = std::time::Instant::now();
        let refused = tokio::spawn({
            let (runtime, request) = (runtime.clone(), click(Mode::Notify));
            async move { answer(&runtime, request).await }
        });
        let status = tokio::time::timeout(
            Duration::from_millis(500),
            answer(&runtime, Request::Status),
        )
        .await
        .expect("the status never waits");
        assert_eq!(status["data"]["busy"], true);
        let refused = refused.await.unwrap();
        assert_eq!(refused["error"], "Ein Updatevorgang läuft bereits.");
        assert!(began.elapsed() < Duration::from_secs(5));
        drop(operation);
        tokio::time::sleep(Duration::from_millis(100)).await;
        assert!(mode() == Mode::Automatic);
        // What happened while the click waited counts.
        let look = runtime.operation.clone().lock_owned().await;
        let other = runtime.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(200)).await;
            other.state.lock().unwrap().phase = "recovery_failed".into();
            drop(look);
        });
        let answered = answer(&runtime, click(Mode::Notify)).await;
        assert_eq!(
            answered["error"],
            "Zuerst die Wiederherstellung am Host abschließen."
        );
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
                zone: None,
            },
        ] {
            assert!(perform(&runtime, request, None).await.is_err());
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

    /// A switch that a failure left open, on a stand-in installation: `docker` fails every `up` while the file
    /// `up-fails` is there, and `restic check` fails with what the file `check-says` holds.
    fn left_open(name: &str, state: Value) -> Arc<Runtime> {
        let mut runtime = Arc::into_inner(data_folder(name, 1)).unwrap();
        let root = runtime.root.clone();
        fs::create_dir_all(root.join("bin")).unwrap();
        fs::write(root.join("compose.yaml"), "new\n").unwrap();
        for (program, script) in [
            (
                "docker",
                r#"#!/bin/sh
echo "$*" >> ROOT/calls
case "$*" in
 *"update-probe protocol"*) echo 1;;
 *"config --format json") echo '{"services":{}}';;
 inspect*) exit 1;;
 *" ps --status running -q web") [ ! -e ROOT/web-runs ] || echo abc;;
 *" up "*) [ ! -e ROOT/up-fails ];;
esac
"#,
            ),
            (
                "restic",
                r#"#!/bin/sh
echo "restic $*" >> ROOT/calls
if [ "$1" = snapshots ]; then
  if [ -e ROOT/list ]; then cat ROOT/list; else printf '[{"id":"%s"}]\n' "$3"; fi
fi
if [ "$1" = check ] && [ -e ROOT/check-says ]; then cat ROOT/check-says >&2; exit 1; fi
"#,
            ),
        ] {
            let path = root.join("bin").join(program);
            fs::write(&path, script.replace("ROOT", root.to_str().unwrap())).unwrap();
            fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
        }
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        runtime.tick = Duration::from_millis(1);
        runtime
            .change(|s| *s = serde_json::from_value(state).unwrap())
            .unwrap();
        Arc::new(runtime)
    }

    /// The state an update leaves that failed after its backup, as every version of the service writes it.
    fn after_the_backup() -> Value {
        let images: model::Images = model::ROLES
            .into_iter()
            .map(|role| (role.into(), "example.test/lumen/image:old".into()))
            .collect();
        json!({"phase": "installing", "recovery": {"images": images, "settings": "old\n", "current": null,
            "snapshot": "1".repeat(64), "changed": true, "target_sequence": 5}})
    }

    fn calls(runtime: &Runtime) -> String {
        fs::read_to_string(runtime.root.join("calls")).unwrap_or_default()
    }

    async fn until(done: impl Fn() -> bool) {
        tokio::time::timeout(Duration::from_secs(20), async {
            while !done() {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        })
        .await
        .expect("it gets there");
    }

    async fn fails(runtime: &Runtime, interrupted: bool) {
        let error = runtime.recover(interrupted).await.unwrap_err();
        runtime.recovery_failure(&error).unwrap();
    }

    #[tokio::test]
    async fn only_the_exact_snapshot_allows_a_restore() {
        let id = "1".repeat(64);
        for (name, list) in [
            ("missing", json!([])),
            ("different", json!([{"id": "2".repeat(64)}])),
            ("several", json!([{"id":id},{"id":id}])),
        ] {
            let runtime = left_open(name, after_the_backup());
            // The switch did not reach the image file yet.
            let before = runtime
                .state
                .lock()
                .unwrap()
                .recovery
                .clone()
                .unwrap()
                .images;
            model::write_images(&runtime.root.join("images.env"), &before).unwrap();
            let root = &runtime.root;
            let marker = root.join("updater-api/maintenance");
            let data = root.join("db/data");
            fs::write(root.join("list"), list.to_string()).unwrap();
            fs::write(&marker, "").unwrap();
            fs::create_dir(root.join("db")).unwrap();
            fs::write(&data, "original").unwrap();
            runtime.recover(true).await.unwrap();
            let log = calls(&runtime);
            assert!(log.contains(&format!("restic snapshots --json {id}")));
            assert!(!log.contains("restic restore") && !log.contains(" down "));
            assert_eq!(fs::read_to_string(data).unwrap(), "original");
            assert_eq!(
                fs::read_to_string(root.join("compose.yaml")).unwrap(),
                "old\n"
            );
            assert!(log.contains(" up ") && !marker.exists());
            let saved = Runtime::open(root.clone()).unwrap();
            assert!(!saved.pending());
            let status = saved.status();
            assert!(
                status["message"]
                    .as_str()
                    .unwrap()
                    .contains("Sicherung fehlt")
            );
            assert_eq!(status["held_sequence"], 5);
            fs::remove_dir_all(root).unwrap();
        }
    }

    #[tokio::test]
    async fn changed_images_and_a_missing_backup_keep_the_installation_closed_in_both_directions() {
        for (current, target) in [(3, 2), (2, 3)] {
            let mut state = after_the_backup();
            let release = json!({"format":2,"sequence":current,"version":current.to_string(),
                "revision":"a".repeat(40),"expires":1,"schema":1,"notes":"",
                "images":state["recovery"]["images"]});
            state["current"] = release.clone();
            state["recovery"]["current"] = release;
            state["recovery"]["target_sequence"] = json!(target);
            let runtime = left_open("switched-missing", state);
            let marker = runtime.root.join("updater-api/maintenance");
            fs::write(&marker, "").unwrap();
            fs::write(runtime.root.join("list"), "[]").unwrap();
            fails(&runtime, true).await;
            assert_eq!(runtime.status()["phase"], "recovery_failed");
            assert!(marker.exists() && !calls(&runtime).contains(" up "));
            // restic ran well here, so nothing else notes why.
            let diagnosis =
                fs::read_to_string(runtime.root.join("updater/diagnostic.json")).unwrap();
            let missing = format!("restic lists no snapshot {}", "1".repeat(64));
            assert!(diagnosis.contains(&missing), "{diagnosis}");
            assert!(
                Runtime::open(runtime.root.clone())
                    .unwrap()
                    .state
                    .lock()
                    .unwrap()
                    .recovery
                    .is_some()
            );
            fs::remove_dir_all(&runtime.root).unwrap();
        }
    }

    #[tokio::test]
    async fn a_temporary_backup_check_failure_preserves_the_restart_reason() {
        let runtime = left_open("check-after-restart", after_the_backup());
        let error = runtime.root.join("check-says");
        fs::write(&error, "try later").unwrap();
        fails(&runtime, true).await;
        fs::remove_file(error).unwrap();
        runtime.recover(false).await.unwrap();
        assert!(
            runtime.status()["message"]
                .as_str()
                .unwrap()
                .contains("Neustart")
        );
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn a_lost_snapshot_during_a_partial_restore_never_opens_incomplete_data() {
        let mut state = after_the_backup();
        state["recovery"]["interrupted"] = json!(false);
        let runtime = left_open("partial-restore", state);
        fs::write(runtime.root.join("list"), "[]").unwrap();
        fails(&runtime, true).await;
        assert_eq!(runtime.status()["phase"], "recovery_failed");
        assert!(!calls(&runtime).contains(" up "));
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn a_way_back_that_fails_is_tried_again_until_it_works() {
        let runtime = left_open("again", after_the_backup());
        fs::write(runtime.root.join("up-fails"), "").unwrap();
        fails(&runtime, true).await;
        assert_eq!(runtime.status()["phase"], "recovering");
        assert_eq!(runtime.status()["busy"], true);
        assert_eq!(answer(&runtime, Request::Check).await["ok"], false);
        let worker = tokio::spawn(finish(runtime.clone(), None));
        until(|| calls(&runtime).matches(" up ").count() >= 3).await;
        fs::remove_file(runtime.root.join("up-fails")).unwrap();
        until(|| runtime.status()["phase"] == "recovered").await;
        worker.abort();
        let calls = calls(&runtime);
        // The backup came back once; only the start was tried again.
        assert_eq!(calls.matches("restic restore").count(), 1, "{calls}");
        assert!(
            calls.find("restic check --read-data").unwrap() < calls.find("restic restore").unwrap()
        );
        assert_eq!(runtime.status()["busy"], false);
        // Why it ended is what the first attempt knew.
        assert!(
            runtime.status()["message"]
                .as_str()
                .unwrap()
                .ends_with("weil ein Neustart dazwischenkam.")
        );
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn a_full_disk_does_not_swallow_that_the_way_back_is_tried_again() {
        let runtime = left_open("full-disk", after_the_backup());
        // Neither the diagnosis nor the state can be written.
        for name in ["diagnostic.new", "state.new"] {
            fs::create_dir(runtime.root.join("updater").join(name)).unwrap();
        }
        runtime
            .recovery_failure(&anyhow::anyhow!("no space left"))
            .unwrap();
        let status = runtime.status();
        assert_eq!(status["phase"], "recovering");
        assert!(
            status["message"]
                .as_str()
                .unwrap()
                .starts_with("Noch nicht gelungen.")
        );
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn only_a_backup_that_cannot_be_read_stops_the_way_back() {
        let runtime = left_open("unreadable", after_the_backup());
        fs::create_dir_all(runtime.root.join("db")).unwrap();
        let says = |text: &str| fs::write(runtime.root.join("check-says"), text).unwrap();
        says("Fatal: unable to create lock: no space left on device\n");
        fails(&runtime, false).await;
        assert_eq!(runtime.status()["phase"], "recovering");
        // A damaged repository does not get better: nothing is deleted, and nothing is tried again.
        says("Fatal: repository contains errors\n");
        fails(&runtime, false).await;
        assert_eq!(runtime.status()["phase"], "recovery_failed");
        assert!(runtime.root.join("db").is_dir());
        // The updates command sends a person to this file: what restic said is in it.
        let diagnosis = fs::read_to_string(runtime.root.join("updater/diagnostic.json")).unwrap();
        assert!(
            diagnosis.contains("repository contains errors"),
            "{diagnosis}"
        );
        let worker = tokio::spawn(finish(runtime.clone(), None));
        tokio::time::sleep(Duration::from_millis(200)).await;
        worker.abort();
        assert_eq!(calls(&runtime).matches("restic check").count(), 2);
        assert_eq!(answer(&runtime, Request::Check).await["ok"], false);
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn opening_is_tried_again_and_a_web_that_runs_is_left_running() {
        let runtime = left_open("opening", json!({"phase": "opening_failed"}));
        for file in ["up-fails", "web-runs"] {
            fs::write(runtime.root.join(file), "").unwrap();
        }
        fails(&runtime, false).await;
        assert_eq!(runtime.status()["phase"], "opening");
        let worker = tokio::spawn(finish(runtime.clone(), None));
        until(|| calls(&runtime).matches(" up ").count() >= 3).await;
        fs::remove_file(runtime.root.join("up-fails")).unwrap();
        until(|| runtime.status()["phase"] == "complete").await;
        worker.abort();
        let said = calls(&runtime);
        assert!(!said.contains(" stop ") && !said.contains(" rm "), "{said}");
        // After a restart web and worker are made anew.
        runtime.phase("opening", "").unwrap();
        runtime.recover(true).await.unwrap();
        assert!(calls(&runtime).contains(" rm --force worker web"));
        fs::remove_dir_all(&runtime.root).unwrap();
    }

    #[tokio::test]
    async fn a_signed_text_handed_in_goes_the_way_of_a_fetched_one() {
        use base64::{Engine, prelude::BASE64_STANDARD};
        use ring::signature::{Ed25519KeyPair, KeyPair};
        let mut runtime = Arc::into_inner(data_folder("offer", 1)).unwrap();
        let random = ring::rand::SystemRandom::new();
        let key =
            Ed25519KeyPair::from_pkcs8(Ed25519KeyPair::generate_pkcs8(&random).unwrap().as_ref())
                .unwrap();
        runtime.config.public_key = BASE64_STANDARD.encode(key.public_key().as_ref());
        // No channel: nothing is fetched.
        runtime.config.channel.clear();
        let runtime = Arc::new(runtime);
        let signed = |sequence: u64, expires: i64| {
            let release = model::Release {
                bridges: None,
                format: 2,
                sequence,
                version: format!("{sequence}"),
                revision: "a".repeat(40),
                expires,
                schema: 1,
                notes: String::new(),
                images: model::ROLES
                    .into_iter()
                    .map(|role| {
                        let digest = "b".repeat(64);
                        (
                            role.into(),
                            format!("example.test/lumen/{role}@sha256:{digest}"),
                        )
                    })
                    .collect(),
            };
            let bytes = serde_json::to_vec(&release).unwrap();
            model::Envelope {
                payload: BASE64_STANDARD.encode(&bytes),
                signature: BASE64_STANDARD.encode(key.sign(&bytes).as_ref()),
            }
        };
        let later = 4_000_000_000;
        let hand_in = |release| answer(&runtime, Request::Offer { release });
        assert_eq!(runtime.status()["manager"], "docker");
        assert_eq!(runtime.status()["channel"], false);
        let error = runtime.check().await.unwrap_err();
        assert!(
            error.to_string().contains("keinen Versionskanal"),
            "{error}"
        );

        let text = signed(7, later);
        let sum: String = ring::digest::digest(
            &ring::digest::SHA256,
            &BASE64_STANDARD.decode(&text.payload).unwrap(),
        )
        .as_ref()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
        assert_eq!(hand_in(text.clone()).await["ok"], true);
        assert_eq!(runtime.status()["withheld"], 7);
        assert_eq!(runtime.status()["candidate_sha256"], sum);
        assert_eq!(runtime.status()["current_sha256"], Value::Null);

        let mut forged = signed(8, later);
        forged.payload = signed(9, later).payload;
        for (release, reason) in [
            (forged, "Die Signatur ist ungültig."),
            (signed(8, 1), "Die Veröffentlichung ist abgelaufen."),
            (
                signed(6, later),
                "Ein älterer Versionskanal wurde abgewiesen.",
            ),
            (
                signed(7, later + 1),
                "Dieselbe Versionsnummer wurde nachträglich verändert.",
            ),
        ] {
            let reply = hand_in(release).await;
            assert_eq!(reply, json!({"ok": false, "error": reason}));
        }
        // What was refused changed nothing.
        assert_eq!(runtime.status()["candidate_sha256"], sum);
        assert_eq!(runtime.status()["invalid"], false);
        // The signed text of what runs: installed and offered are then the same bytes.
        let installed: model::Release =
            serde_json::from_slice(&BASE64_STANDARD.decode(&text.payload).unwrap()).unwrap();
        model::write_images(&runtime.root.join("images.env"), &installed.images).unwrap();
        runtime.reconcile_images(None, None).unwrap();
        assert_eq!(runtime.status()["current_sha256"], sum);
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

    #[tokio::test]
    async fn over_the_network_only_the_access_word_gets_an_answer() {
        let runtime = data_folder("network", 9);
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        tokio::spawn(network(listener, "open sesame".into(), runtime));
        for (word, answered) in [("wrong", false), ("", false), ("open sesame", true)] {
            let mut stream = tokio::net::TcpStream::connect(address).await.unwrap();
            let request = format!("{word}\n{{\"action\":\"status\"}}\n");
            stream.write_all(request.as_bytes()).await.unwrap();
            let mut reply = String::new();
            let _ = stream.read_to_string(&mut reply).await;
            assert_eq!(reply.starts_with("{\"data\""), answered, "{word}: {reply}");
            assert_eq!(reply.is_empty(), !answered, "{word}: {reply}");
        }
    }

    #[tokio::test]
    async fn the_network_cannot_install_without_a_confirmation() {
        let runtime = data_folder("confirmation", 9);
        let (mut client, server) = tokio::io::duplex(1024);
        let worker =
            tokio::spawn(async move { exchange(server, runtime, Some("test"), false).await });
        client
            .write_all(b"test\n{\"action\":\"install\",\"sequence\":1}\n")
            .await
            .unwrap();
        let mut reply = String::new();
        client.read_to_string(&mut reply).await.unwrap();
        worker.await.unwrap().unwrap();
        assert_eq!(serde_json::from_str::<Value>(&reply).unwrap()["ok"], false);
    }

    #[tokio::test]
    async fn the_holding_page_answers_api_calls_so_that_the_page_tries_again() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let ready = Arc::new(AtomicBool::new(false));
        tokio::spawn(hold(listener, ready.clone()));
        let ask = async |request: String| {
            let mut stream = tokio::net::TcpStream::connect(address).await.unwrap();
            stream.write_all(request.as_bytes()).await.unwrap();
            let mut reply = String::new();
            stream.read_to_string(&mut reply).await.unwrap();
            reply
        };
        // A body that is still on its way must not cost the answer.
        let body = "x".repeat(200_000);
        let api = ask(format!(
            "POST /api/notes HTTP/1.1\r\nHost: x\r\nContent-Length: {}\r\n\r\n{body}",
            body.len()
        ))
        .await;
        for part in [
            "503 Service Unavailable",
            "Retry-After: 30",
            "application/json",
            HELD,
        ] {
            assert!(api.contains(part), "{part}: {api}");
        }
        assert!(
            api.ends_with(&format!("{{\"detail\":\"{HELD}\"}}")),
            "{api}"
        );
        let page = ask("GET /notes HTTP/1.1\r\n\r\n".into()).await;
        assert!(page.contains("503") && page.contains("text/html"), "{page}");
        assert!(
            page.contains(HELD) && page.contains("Lumen is installing an update."),
            "{page}"
        );
        let probe = "GET /updater/ready HTTP/1.1\r\n\r\n";
        assert!(ask(probe.into()).await.contains("503"));
        ready.store(true, Ordering::Relaxed);
        assert!(ask(probe.into()).await.starts_with("HTTP/1.1 200"));
    }
}

#[cfg(test)]
mod remote_tests;
