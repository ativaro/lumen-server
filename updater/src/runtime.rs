pub(crate) mod server_backup;
use crate::snapshot::{Repository, validate_id};
use crate::{
    cluster::{self, Cluster, DUMP, Swap, UNKNOWN_CLUSTER},
    model::*,
    renewal::Itself,
    update_window::{Reason, Window},
};
use anyhow::{Context, Result, anyhow, bail, ensure};
use base64::{Engine, prelude::BASE64_STANDARD};
use chrono::{Timelike, Utc};
use ring::rand::{SecureRandom, SystemRandom};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt, chown},
    path::{Path, PathBuf},
    process::{Output, Stdio},
    sync::{Arc, Mutex, atomic::AtomicBool},
    time::Duration,
};
use tokio::{io::AsyncWriteExt, process::Command, sync::Mutex as AsyncMutex};

/// How the message of a failure starts whose cause the service has no sentence for.
pub const UNFINISHED: &str = "Vorgang nicht abgeschlossen:";
/// Said instead of an offer while the service does not know which release is installed: built here, or changed by
/// hand. Installing once from the host, on purpose, is the way out.
const UNKNOWN: &str = "Welche Version hier läuft, ist nicht bekannt. Damit nichts Älteres darüber kommt, bietet Lumen kein Update an. Wer den Server betreut, installiert die neue Version einmal am Server: sudo /srv/lumen/lumen updates download, danach sudo /srv/lumen/lumen updates install --sequence mit der Nummer, die updates status bei withheld nennt.";
const BUSY: &str = "Es läuft noch etwas. Versuch es danach noch einmal.";
const NO_CHANNEL: &str =
    "Dieser Server hat keinen Versionskanal. Neue Versionen reicht ihm ein, wer ihn betreut.";
/// The one failure of a way back that trying again cannot change.
pub const UNREADABLE: &str = "Die Sicherung lässt sich nicht lesen.";
const MISSING: &str =
    "Die gewählte Sicherung fehlt. Lumen ist mit den vorhandenen Daten wieder erreichbar.";
/// Where the servers keep the engine they fetched themselves (rust/src/engine_program.rs).
const ENGINE: &str = "app/code-runtime/engine";

fn read_diagnostic(path: &Path) -> Option<Value> {
    serde_json::from_slice(&fs::read(path).ok()?).ok()
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// Where the signed release is fetched from; empty, nothing is fetched and it is handed in (`offer`).
    #[serde(default)]
    pub channel: String,
    pub registry: String,
    /// Only a private channel needs a package login; the public one is read without.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub username: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub token: Option<String>,
    pub public_key: String,
}

impl Config {
    fn login(&self) -> Option<(&str, &str)> {
        Some((self.username.as_deref()?, self.token.as_deref()?))
    }
}

/// How long one call of a program may take before it counts as hung, in minutes. A limit ends a hang and does not
/// hurry work: loading and saving large data get the time a slow line or disk needs.
pub fn minutes(program: &str, args: &[&str]) -> u32 {
    let any = |words: &[&str]| args.iter().any(|arg| words.contains(arg));
    if program == "restic" && any(&["backup", "restore", "check"]) {
        48 * 60
    } else if any(&["pull", "engine-fetch", "psql"]) {
        12 * 60
    } else if any(&["up", "stop", "down"]) {
        // Starting waits for migrations, stopping for the last job of the worker.
        2 * 60
    } else {
        15
    }
}

/// Waits for a program no longer than `limit`: a call that hangs must not hold the service for ever. A program run
/// with `kill_on_drop` ends with that. What it did until then is unknown, so whoever goes on reads the state first.
pub async fn within<T>(
    limit: Duration,
    run: impl Future<Output = std::io::Result<T>>,
) -> Result<T> {
    let done = tokio::time::timeout(limit, run)
        .await
        .map_err(|_| anyhow!("keine Antwort nach {} Sekunden", limit.as_secs()))?;
    Ok(done?)
}

/// What `lumen-backend engine-fetch` prints: nothing, or one word for what was missing.
pub fn engine_said(said: &str) -> Result<()> {
    match said.trim() {
        "" => Ok(()),
        "network" => bail!(
            "Die neue Version ist noch nicht bereit, die bisherige läuft weiter: OpenCode ließ sich nicht herunterladen, weil die Verbindung zum Internet fehlt. Prüfe die Internetverbindung des Servers."
        ),
        "space" => bail!(
            "Die neue Version ist noch nicht bereit, die bisherige läuft weiter: Für OpenCode ist zu wenig Speicherplatz frei. Gib auf dem Server mindestens 500 MB frei."
        ),
        "folder" => bail!(
            "Die neue Version ist noch nicht bereit, die bisherige läuft weiter: OpenCode ließ sich im Datenordner nicht ablegen und starten. Prüfe, ob dort geschrieben und Programme ausgeführt werden dürfen."
        ),
        "file" => bail!(
            "Die neue Version ist noch nicht bereit, die bisherige läuft weiter: Die von Hand abgelegte Datei passt nicht zu dieser Fassung von OpenCode."
        ),
        _ => bail!(
            "Die neue Version ist noch nicht bereit, die bisherige läuft weiter: OpenCode ließ sich nicht von GitHub herunterladen."
        ),
    }
}

fn failed(program: &str) -> String {
    format!("{program} ist fehlgeschlagen. Speicher, Dienststatus und Zugang prüfen.")
}

/// A sentence for the page that is put together here: the download would not fit. The other sentences are fixed.
#[derive(Debug)]
pub struct NoRoom(pub String);
impl std::fmt::Display for NoRoom {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(&self.0)
    }
}
impl std::error::Error for NoRoom {}

/// What a release package brings for its updates: the file with the address of its channel and registry,
/// and the public key that every release has to be signed with. The one place for the three values.
pub const PACKAGE_SOURCE: &str = "update-source.json";
pub const PACKAGE_KEY: &str = "release.pub";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PackageSource {
    channel: String,
    registry: String,
}

/// What `configure` is told. A value that is missing comes from the release package.
#[derive(Default)]
pub struct Wanted {
    pub package: Option<PathBuf>,
    pub channel: Option<String>,
    pub registry: Option<String>,
    pub public_key: Option<PathBuf>,
    /// Package user and token of a private channel.
    pub login: Option<(String, String)>,
    /// In a cluster the service owns its volume alone and has no rights to give files away.
    pub cluster: bool,
}

/// The Ed25519 key of a PEM file as the 32 bytes the signature check needs, in base64.
pub fn public_key_from_pem(pem: &str) -> Result<String> {
    let der = BASE64_STANDARD.decode(
        pem.lines()
            .filter(|l| !l.starts_with("---"))
            .collect::<String>(),
    )?;
    ensure!(
        der.len() == 44 && der[..12] == [48, 42, 48, 5, 6, 3, 43, 101, 112, 3, 33, 0],
        "Ein öffentlicher Ed25519-PEM-Schlüssel wird benötigt."
    );
    Ok(BASE64_STANDARD.encode(&der[12..]))
}

#[cfg(test)]
tokio::task_local! {
    pub static WRITE_BOUNDARY: std::cell::Cell<(u64,u64)>;
}

pub struct Runtime {
    pub root: PathBuf,
    pub home: PathBuf,
    /// Where `docker` and `restic` are found; only the tests set another one.
    pub programs: String,
    pub config: Config,
    pub state: Mutex<State>,
    // Avoid starting a program in the API every minute while a release waits for its hour.
    next_hour: Mutex<Option<(String, u8, i64)>>,
    // What Docker last said it has, for the worker's default limit.
    memory: Mutex<Option<u64>>,
    #[cfg(test)]
    pub written: Mutex<Vec<State>>,
    pub operation: Arc<AsyncMutex<()>>,
    pub(crate) backups: server_backup::Jobs,
    probe: AsyncMutex<()>,
    reaping: Mutex<Vec<tokio::task::JoinHandle<()>>>,
    pub client: reqwest::Client,
    /// This service's container; without one (the tests) it never replaces itself.
    pub itself: Option<Itself>,
    /// The lock of the one running update service, held until it hands over to its successor.
    pub process: Mutex<Option<fs::File>>,
    /// Ends the process, so that Docker starts it again.
    pub restart: tokio::sync::Notify,
    /// One step of the waits of a renewal and of the meeting service; only the tests set a shorter one.
    pub tick: Duration,
    /// What a minute of a time limit lasts; only the tests set a shorter one.
    pub minute: Duration,
    pub remote: crate::remote::Jobs,
    pub meetings: Mutex<crate::meetings::Meetings>,
    /// Set in a Kubernetes cluster: the steps are taken with `kubectl` there.
    pub cluster: Option<Cluster>,
    /// Whether the last look found Proton services of this installation; see `has_proton`.
    pub(crate) proton: AtomicBool,
}

pub fn root_metadata(root: &Path) -> Result<Value> {
    ensure!(
        root.is_absolute() && root.components().count() >= 3 && fs::canonicalize(root)? == root,
        "Ungültiger Installationsordner."
    );
    let info: Value = serde_json::from_slice(&fs::read(root.join(".lumen-install.json"))?)?;
    ensure!(
        info["host_dir"].as_str() == root.to_str() && info["format"] == 1,
        "Der Installationsnachweis passt nicht zum Ordner."
    );
    let name = info["name"].as_str().context("Installationsname fehlt.")?;
    ensure!(
        !name.is_empty()
            && name
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c)),
        "Ungültiger Installationsname."
    );
    Ok(info)
}

/// The settings of the update service from what is given and what the package brings; nothing is written.
fn settings(wanted: Wanted) -> Result<Config> {
    let package = match &wanted.package {
        Some(folder) => match fs::read(folder.join(PACKAGE_SOURCE)) {
            Ok(data) => Some(serde_json::from_slice::<PackageSource>(&data)?),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
            Err(e) => return Err(e.into()),
        },
        None => None,
    };
    // `--channel none` turns off the channel a package names, for a server without Internet.
    let channel = wanted
        .channel
        .or(package.as_ref().map(|p| p.channel.clone()))
        .filter(|c| c != "none")
        .unwrap_or_default();
    let registry = wanted
        .registry
        .or(package.as_ref().map(|p| p.registry.clone()))
        .context("Keine Registry: dieses Paket nennt keine. Mit --registry angeben.")?;
    let key_file = wanted
        .public_key
        .or(wanted.package.map(|p| p.join(PACKAGE_KEY)).filter(|p| p.is_file()))
        .context("Kein Prüfschlüssel: dieses Paket bringt keinen mit. Mit --public-key die PEM-Datei des öffentlichen Ed25519-Schlüssels angeben.")?;
    let public_key = public_key_from_pem(&fs::read_to_string(key_file)?)?;
    let (username, token) = match wanted.login {
        Some((username, token)) => (Some(username), Some(token)),
        None => (None, None),
    };
    let url = (!channel.is_empty())
        .then(|| reqwest::Url::parse(&channel))
        .transpose()?;
    ensure!(
        url.as_ref().is_none_or(|url| url.scheme() == "https"
            && url.username().is_empty()
            && url.password().is_none()
            && url.fragment().is_none()
            && url.query().is_none()),
        "Eine HTTPS-Kanaladresse ohne Zugangsdaten verwenden."
    );
    ensure!(
        registry.split('/').count() == 2
            && registry
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b".-:/_".contains(&c))
            && reqwest::Url::parse(&format!("https://{registry}"))?
                .host_str()
                .is_some(),
        "Die Registry muss die Form Rechnername/Name haben."
    );
    if username.is_some() {
        // The login goes to both addresses; it must not reach a stranger.
        ensure!(
            url.is_none_or(|url| {
                reqwest::Url::parse(&format!("https://{registry}"))
                    .is_ok_and(|r| r.host_str() == url.host_str())
            }),
            "Mit Anmeldung müssen Registry und Kanal denselben Rechnernamen haben."
        );
        ensure!(
            username
                .as_ref()
                .is_some_and(|u| !u.is_empty() && u.len() < 256)
                && token
                    .as_ref()
                    .is_some_and(|t| !t.is_empty() && t.len() < 4096),
            "Paketbenutzer und Token fehlen."
        );
    }
    Ok(Config {
        channel,
        registry,
        username,
        token,
        public_key,
    })
}

pub fn configure(root: &Path, wanted: Wanted) -> Result<()> {
    let metadata = root_metadata(root)?;
    let cluster = wanted.cluster;
    let config = settings(wanted)?;
    let home = root.join("updater");
    fs::create_dir_all(&home)?;
    fs::set_permissions(&home, fs::Permissions::from_mode(0o700))?;
    if !home.join("config.json").try_exists()? && !home.join("state.json").try_exists()? {
        let initial = State {
            mode: Mode::Download,
            ..State::default()
        };
        atomic(&home.join("state.json"), &serde_json::to_vec(&initial)?)?;
    }
    atomic(&home.join("config.json"), &serde_json::to_vec(&config)?)?;
    registry_login(&home, &config)?;
    if !home.join("backup.key").exists() {
        let mut bytes = [0; 32];
        SystemRandom::new()
            .fill(&mut bytes)
            .map_err(|_| anyhow::anyhow!("Zufallsquelle nicht verfügbar."))?;
        atomic(
            &home.join("backup.key"),
            BASE64_STANDARD.encode(bytes).as_bytes(),
        )?;
    }
    let socket_dir = root.join("updater-api");
    fs::create_dir_all(&socket_dir)?;
    if !cluster {
        chown(&socket_dir, Some(0), Some(10001))?;
    }
    fs::set_permissions(&socket_dir, fs::Permissions::from_mode(0o755))?;
    let lock = socket_dir.join("operation.lock");
    fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .open(&lock)?;
    if cluster {
        return Ok(());
    }
    chown(
        &lock,
        Some(metadata["uid"].as_u64().context("Installer-UID fehlt.")? as u32),
        Some(metadata["gid"].as_u64().context("Installer-GID fehlt.")? as u32),
    )?;
    Ok(())
}

/// Docker's login for the registry of this update service. Without a login there is none: a public registry is
/// read without one, and a login left by an earlier setup goes.
fn registry_login(home: &Path, config: &Config) -> Result<()> {
    let file = home.join("docker/config.json");
    let Some((username, token)) = config.login() else {
        return match fs::remove_file(&file) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(e.into()),
            _ => Ok(()),
        };
    };
    fs::create_dir_all(home.join("docker"))?;
    let auth = BASE64_STANDARD.encode(format!("{username}:{token}"));
    let registry = config.registry.split('/').next().unwrap();
    atomic(
        &file,
        &serde_json::to_vec(&json!({"auths":{registry:{"auth":auth}}}))?,
    )
}

/// The host lock, held until it is dropped. Closing the file is not enough for that: a program started at that moment
/// has a copy of it until it begins, and would keep the lock.
pub struct HostLock(pub fs::File);

impl Drop for HostLock {
    fn drop(&mut self) {
        let _ = self.0.unlock();
    }
}

enum Booking<'a> {
    Manual(&'a str, Option<i64>),
    Daily(i64),
    Host,
}

enum Running {
    Files(Images),
    Digests(BTreeSet<String>),
}

impl Running {
    fn runs(&self, release: &Release) -> bool {
        match self {
            Running::Files(images) => *images == release.images,
            Running::Digests(found) => ROLES.iter().all(|role| {
                release
                    .images
                    .get(*role)
                    .and_then(|image| digest_of(image))
                    .is_some_and(|digest| found.contains(digest))
            }),
        }
    }
}

impl Runtime {
    pub fn host_lock(&self) -> Result<HostLock> {
        let file = fs::OpenOptions::new()
            .write(true)
            .open(self.root.join("updater-api/operation.lock"))?;
        file.try_lock()
            .context("Eine Installation am Host läuft bereits.")?;
        Ok(HostLock(file))
    }
    /// The host lock once the state agrees with what is installed. The lock is for what touches the installation,
    /// so a caller keeps it only that long: never across a wait for the network.
    /// `seen`: one look at a cluster (`observe`), which counts for this comparison only; nothing with Docker.
    pub fn host_lock_synced(&self, seen: Option<&BTreeSet<String>>) -> Result<HostLock> {
        let lock = self.host_lock()?;
        self.reconcile_images(seen, None)?;
        Ok(lock)
    }
    pub fn open(root: PathBuf) -> Result<Self> {
        root_metadata(&root)?;
        let home = root.join("updater");
        let config = serde_json::from_slice(&fs::read(home.join("config.json"))?)?;
        let state = match fs::read(home.join("state.json")) {
            Ok(data) => serde_json::from_slice(&data)?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => State::default(),
            Err(e) => return Err(e.into()),
        };
        let client = reqwest::Client::builder()
            .https_only(true)
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(std::time::Duration::from_secs(10))
            .timeout(std::time::Duration::from_secs(30))
            .build()?;
        Ok(Self {
            root,
            home,
            programs: "/usr/local/bin:/usr/bin:/bin".into(),
            config,
            state: Mutex::new(state),
            next_hour: Mutex::default(),
            memory: Mutex::default(),
            #[cfg(test)]
            written: Default::default(),
            operation: Arc::new(AsyncMutex::new(())),
            backups: Default::default(),
            probe: Default::default(),
            reaping: Default::default(),
            client,
            itself: None,
            process: Mutex::new(None),
            restart: tokio::sync::Notify::new(),
            tick: Duration::from_secs(1),
            minute: Duration::from_secs(60),
            remote: Default::default(),
            meetings: Default::default(),
            cluster: None,
            proton: AtomicBool::new(true),
        })
    }

    /// Run once under the process and host locks, after choosing the platform.
    /// An earlier read for a successor's readiness probe must never rewrite the state.
    pub fn adopt(&self) -> Result<()> {
        let mut s = self.state.lock().unwrap().clone();
        let candidate = s.candidate.as_ref().and_then(|e| self.signed(e));
        let mut changed = Self::discard_older_offer(&mut s, candidate.as_ref());
        if s.recovery.is_none()
            && s.switch_pending()
            && s.plan.is_none()
            && s.outcome == "started"
            && s.last_plan.is_some()
        {
            s.plan = s.last_plan.take();
            s.outcome.clear();
            s.reason = Some(Self::restarted());
            changed = true;
        }
        if self.cluster.is_none()
            && s.plan.is_some()
            && !s.automatic_plan
            && s.mode == Mode::Automatic
        {
            s.mode = Mode::Download;
            changed = true;
        }
        if changed {
            self.change(|state| *state = s)?;
        }
        Ok(())
    }

    fn restarted() -> Reason {
        Reason {
            wait: true,
            ..Reason::new(
                "Der Update-Dienst wurde neu gestartet.",
                "The update service restarted.",
            )
        }
    }

    pub fn change(&self, update: impl FnOnce(&mut State)) -> Result<()> {
        let mut state = self.state.lock().unwrap();
        let mut next = state.clone();
        update(&mut next);
        let path = self.home.join("state.json");
        publish(&path, &serde_json::to_vec(&next)?, 0o600)?;
        // The rename committed the decision. A durability warning cannot undo it.
        if let Err(error) = sync_parent(&path) {
            eprintln!("Lumen Updater: state.json: {error:#}");
        }
        #[cfg(test)]
        self.written.lock().unwrap().push(next.clone());
        *state = next;
        #[cfg(test)]
        let _ = WRITE_BOUNDARY.try_with(|at| {
            let (n, stop) = at.get();
            at.set((n + 1, stop));
            if n + 1 == stop {
                std::panic::panic_any(stop);
            }
        });
        Ok(())
    }

    pub fn phase(&self, phase: &str, message: &str) -> Result<()> {
        self.change(|s| {
            s.phase = phase.into();
            s.message = message.into();
        })
    }

    pub fn candidate(&self) -> Result<Release> {
        let s = self.state.lock().unwrap();
        ensure!(!s.invalid_offer, "Bitte die Version erneut prüfen.");
        let envelope = s
            .candidate
            .as_ref()
            .context("Zuerst nach einer Version suchen.")?;
        let release = self.verified(envelope)?;
        s.checked_sum(&release, envelope)?;
        if let Some(current) = &s.current {
            ensure!(
                release.sequence > current.sequence,
                if release.sequence == current.sequence {
                    "Diese Version ist bereits installiert."
                } else {
                    "Ein älterer Versionskanal wurde abgewiesen."
                }
            );
        }
        Ok(release)
    }

    /// A signed text that may be offered now.
    fn verified(&self, envelope: &Envelope) -> Result<Release> {
        verify(
            envelope,
            &BASE64_STANDARD.decode(&self.config.public_key)?,
            &self.config.registry,
            Utc::now().timestamp(),
        )
    }

    /// `handed`: a signed text given on the host, which may name what is installed like the package's one.
    pub fn reconcile_images(
        &self,
        seen: Option<&BTreeSet<String>>,
        handed: Option<&Envelope>,
    ) -> Result<()> {
        let state = self.state.lock().unwrap().clone();
        // With Docker a person may end an opening that does not succeed by naming other images.
        if state.recovery.is_some()
            || self.cluster.is_some() && (state.switch_pending() || state.renewal.is_some())
        {
            return Ok(());
        }
        let Some(running) = self.running(seen)? else {
            return Ok(());
        };
        if state.current.as_ref().is_some_and(|r| !running.runs(r)) {
            self.change(|s| {
                if s.plan.is_some() {
                    s.end_plan("changed");
                }
                s.current = None;
                s.installed_text=None;
                s.previous_text=None;
                s.previous = None;
                s.renewal = None;
                // A loaded offer was checked against what was installed; nothing installs it now.
                s.downloaded = None;
                s.mode = Mode::Notify;
                s.phase = "manual_change".into();
                s.message = "Am Server wurde von Hand etwas anderes installiert. Updates installieren sich erst wieder von selbst, wenn du das neu einschaltest.".into();
            })?;
        } else if state
            .current
            .as_ref()
            .is_none_or(|c| !state.texts.contains_key(&c.sequence))
        {
            // The package, or the channel, names releases: the one with exactly these images is installed. An
            // installation from before the sums were kept gets the sum of its release the same way.
            let found = [handed.cloned(), self.packaged(), state.candidate.clone()]
                .into_iter()
                .flatten()
                .filter_map(|e| Some((self.signed(&e)?, e)))
                .find(|(release, _)| match &state.current {
                    Some(current) => release == current,
                    None => running.runs(release),
                });
            if let Some((release, envelope)) = found {
                let sum = state.checked_sum(&release, &envelope)?;
                self.change(|s| {
                    s.highest_sequence = s.highest_sequence.max(release.sequence);
                    s.texts.insert(release.sequence, sum);
                    s.current = Some(release);
                    s.installed_text = Some(envelope);
                    let candidate = s.candidate.as_ref().and_then(|e| self.signed(e));
                    Self::discard_older_offer(s, candidate.as_ref());
                })?;
            }
        }
        Ok(())
    }

    // What was withheld may turn out to be older, even if it was already loaded.
    fn discard_older_offer(s: &mut State, candidate: Option<&Release>) -> bool {
        if candidate
            .zip(s.current.as_ref())
            .is_some_and(|(a, b)| a.sequence < b.sequence)
        {
            s.candidate = None;
            s.downloaded = None;
            s.invalid_offer = false;
            if matches!(s.phase.as_str(), "ready" | "downloaded") {
                s.phase = "ready".into();
                s.message = "Lumen ist aktuell.".into();
            }
            return true;
        }
        false
    }

    /// What is installed: the images Compose reads, or what one look at the cluster saw.
    fn running(&self, seen: Option<&BTreeSet<String>>) -> Result<Option<Running>> {
        Ok(match &self.cluster {
            Some(_) => seen.cloned().map(Running::Digests),
            None => Some(Running::Files(read_images(&self.root.join("images.env"))?)),
        })
    }

    /// The signed text the installation package left in the data folder.
    fn packaged(&self) -> Option<Envelope> {
        serde_json::from_slice(&fs::read(self.root.join("installed-release.json")).ok()?).ok()
    }

    /// The release a signed text names. Its expiry concerns offers only, not what is already installed.
    pub(crate) fn signed(&self, envelope: &Envelope) -> Option<Release> {
        verify(
            envelope,
            &BASE64_STANDARD.decode(&self.config.public_key).ok()?,
            &self.config.registry,
            0,
        )
        .ok()
    }

    fn offer(&self, s: &State, release: &Release) -> Result<String> {
        self.bridge_contract(s.current.as_ref(), release)?;
        ensure!(
            s.downloaded == Some(release.sequence)
                && s.current
                    .as_ref()
                    .is_some_and(|c| release.sequence > c.sequence && release.schema >= c.schema),
            "Diese Version ist noch nicht bereit zum Installieren."
        );
        let pin = serde_json::to_vec(&(&s.current, release))?;
        Ok(BASE64_STANDARD.encode(ring::digest::digest(&ring::digest::SHA256, &pin)))
    }

    // Only the confirmation supplied by the page expires. The booking keeps
    // the stable release pin that earlier services verify on every attempt.
    fn confirmation(state: &State, pin: &str) -> String {
        if state.offer_nonce.is_empty() {
            return pin.to_owned();
        }
        let bytes = [pin.as_bytes(), state.offer_nonce.as_bytes()].concat();
        BASE64_STANDARD.encode(ring::digest::digest(&ring::digest::SHA256, &bytes))
    }

    pub async fn daily(&self, sequence: u64, now: chrono::DateTime<Utc>) -> Result<Option<Window>> {
        let state = self.state.lock().unwrap().clone();
        let Some(start) = self.daily_start(&state, sequence, now).await? else {
            return Ok(None);
        };
        self.book(Booking::Daily(start)).map(Some)
    }

    pub(crate) async fn daily_start(
        &self,
        state: &State,
        sequence: u64,
        now: chrono::DateTime<Utc>,
    ) -> Result<Option<i64>> {
        if state.mode != Mode::Automatic
            || state.held_sequence == Some(sequence)
            || state.plan.is_some()
            || state.downloaded != Some(sequence)
        {
            return Ok(None);
        }
        let start = if let Some(zone) = &state.zone {
            let cached = self.next_hour.lock().unwrap().clone();
            if let Some((name, hour, start)) = cached
                && name == *zone
                && hour == state.hour
                && now.timestamp() < start + 3600
            {
                start
            } else {
                let start = match self.update_hour(zone, state.hour, now.timestamp()).await {
                    Ok(start) => start,
                    // The clock runs in the API, which may be stopped or still starting. Nothing was
                    // tried, so nothing failed: ask again at the next tick.
                    Err(error) => {
                        eprintln!("Lumen Updater: {error}");
                        return Ok(None);
                    }
                };
                *self.next_hour.lock().unwrap() = Some((zone.clone(), state.hour, start));
                start
            }
        } else {
            if now.hour() != u32::from(state.hour) {
                return Ok(None);
            }
            now.timestamp().div_euclid(3600) * 3600
        };
        if now.timestamp() < start
            || Utc::now().timestamp() >= start + 3600
            || state.attempted_day == Self::attempt(state, start)
        {
            return Ok(None);
        }
        Ok(Some(start))
    }

    fn attempt(state: &State, start: i64) -> String {
        // A civil night has a single start, even for a repeated hour. Keep legacy UTC dates intact.
        if state.zone.is_some() {
            start.to_string()
        } else {
            chrono::DateTime::from_timestamp_secs(start)
                .unwrap()
                .format("%Y-%m-%d")
                .to_string()
        }
    }

    pub fn schedule(&self, offer: &str, start: Option<i64>) -> Result<()> {
        self.book(Booking::Manual(offer, start)).map(drop)
    }

    fn book(&self, source: Booking<'_>) -> Result<Window> {
        let release = self.candidate()?;
        let state = self.state.lock().unwrap().clone();
        let pin = self.offer(&state, &release)?;
        let confirmed = match source {
            Booking::Manual(value, _) => Self::confirmation(&state, &pin) == value,
            _ => true,
        };
        ensure!(
            state.plan.is_none() && confirmed,
            "Die Auswahl ist nicht mehr aktuell. Bitte erneut prüfen."
        );
        let mut nonce = [0; 16];
        SystemRandom::new()
            .fill(&mut nonce)
            .map_err(|_| anyhow::anyhow!("Zufallsquelle nicht verfügbar."))?;
        let now = Utc::now();
        let (start, from) = match source {
            Booking::Manual(_, start) => (start, now.timestamp()),
            Booking::Host => (None, now.timestamp()),
            Booking::Daily(hour) => (None, hour),
        };
        let plan = Window::new(
            BASE64_STANDARD.encode(nonce),
            pin,
            start,
            from,
            release.expires,
        )
        .context("Das Zeitfenster muss in der Zukunft liegen und vor Ablauf der Version enden.")?;
        self.change(|s| {
            s.plan = Some(plan.clone());
            s.automatic_plan = matches!(source, Booking::Daily(_));
            s.timed_plan = matches!(source, Booking::Manual(_, Some(_)));
            if s.automatic_plan {
                s.attempted_day = Self::attempt(s, plan.start);
            } else if matches!(source, Booking::Manual(..)) && s.mode == Mode::Automatic {
                s.mode = Mode::Download;
            }
            s.phase = "scheduled".into();
            s.message.clear();
            s.reason = None;
        })?;
        Ok(plan)
    }

    pub fn cancel(&self, id: &str) -> Result<()> {
        ensure!(
            self.state
                .lock()
                .unwrap()
                .plan
                .as_ref()
                .is_some_and(|p| p.id == id),
            "Dieses Update kann nicht mehr abgebrochen werden."
        );
        self.finish_plan("cancelled")
    }

    fn saving() -> Reason {
        Reason::new(
            "Die Serversicherung läuft noch.",
            "Server backup is still running.",
        )
    }

    pub async fn wait_for_backup(&self) -> Result<bool> {
        let running = self.backup_running().await?;
        if (self.state.lock().unwrap().reason == Some(Self::saving())) != running {
            self.change(|s| {
                s.phase = if running { "waiting" } else { "scheduled" }.into();
                s.reason = running.then(Self::saving);
                s.message.clear();
            })?;
        }
        Ok(running)
    }

    pub fn finish_plan(&self, outcome: &str) -> Result<()> {
        self.change(|s| {
            // A failed reopening still owns the booking it put back.
            if s.plan.is_none() || s.switch_pending() {
                return;
            }
            if s.reason == Some(Self::saving()) {
                s.reason = (outcome == "missed").then(|| {
                    Reason::new(
                        "Die Serversicherung lief bis zum Ende der gewählten Zeit.",
                        "Server backup was still running at the end of the chosen time.",
                    )
                });
            }
            if outcome == "missed" && s.phase == "waiting" {
                s.reason.get_or_insert_with(Reason::busy);
            }
            s.end_plan(outcome);
            if self.cluster.is_some() {
                s.clear_renewal();
            }
            s.phase = outcome.into();
            s.message.clear();
        })
    }

    async fn idle(&self) -> Result<bool> {
        let result = if self.cluster.is_some() {
            self.cluster_probe("active").await?
        } else {
            self.compose(&[
                "exec",
                "-T",
                "api",
                "/usr/local/bin/lumen-backend",
                "update-probe",
                "active",
            ])
            .await?
        };
        Ok(result
            .trim()
            .parse::<u64>()
            .context("Laufende Arbeiten konnten nicht geprüft werden.")?
            == 0)
    }

    pub(crate) fn approved(&self, plan: &Window, now: i64) -> Result<Option<Release>> {
        let state = self.state.lock().unwrap().clone();
        ensure!(
            state.plan.as_ref() == Some(plan),
            "Die Auswahl ist nicht mehr aktuell. Bitte erneut prüfen."
        );
        if now < plan.start {
            return Ok(None);
        }
        if !plan.open(now) {
            self.finish_plan("missed")?;
            return Ok(None);
        }
        if self.cluster_busy().is_some() {
            return Ok(None);
        }
        let release = self.candidate()?;
        ensure!(
            self.offer(&state, &release)? == plan.offer
                && (!state.automatic_plan
                    || (state.mode == Mode::Automatic
                        && state.held_sequence != Some(release.sequence)
                        && if state.zone.is_some() {
                            state.attempted_day == plan.start.to_string()
                        } else {
                            now.div_euclid(3600).rem_euclid(24) == i64::from(state.hour)
                        })),
            "Die Auswahl ist nicht mehr aktuell. Bitte erneut prüfen."
        );
        Ok(Some(release))
    }

    pub async fn run_plan(&self, plan: &Window, now: i64) -> Result<()> {
        let Some(release) = self.approved(plan, now)? else {
            return Ok(());
        };
        // In a cluster the service renews itself first; the booking is carried out by the new one.
        if self.cluster.is_some()
            && let Some(image) = self.renewal_for(&release)
        {
            return self.cluster_renew(image).await;
        }
        self.exclusive("update", async {
            if self.plan_idle().await? {
                self.install(release.sequence).await?;
            }
            Ok(())
        })
        .await
    }

    pub(crate) async fn plan_idle(&self) -> Result<bool> {
        if !self.idle().await? {
            if self.state.lock().unwrap().phase != "waiting" {
                self.phase(
                    "waiting",
                    "Laufende Arbeiten werden vor der Sicherung geprüft.",
                )?;
            }
            return Ok(false);
        }
        Ok(true)
    }

    pub fn status(&self) -> Value {
        let mut s = self.state.lock().unwrap().clone();
        let mut candidate = s
            .candidate
            .as_ref()
            .filter(|_| !s.invalid_offer)
            .and_then(|e| self.verified(e).ok());
        if Self::discard_older_offer(&mut s, candidate.as_ref()) {
            candidate = None;
        }
        let candidate_sum = candidate
            .as_ref()
            .and(s.candidate.as_ref())
            .and_then(|e| text_sum(e).ok());
        // With the installed release unknown, what the channel names may be older: it is not offered.
        let withheld = if s.current.is_none() {
            candidate.take().map(|c| c.sequence)
        } else {
            None
        };
        // The page shows such a sentence with a version that failed; the pages of older releases do so too.
        let told = withheld.is_some()
            && matches!(s.phase.as_str(), "ready" | "downloaded" | "manual_change");
        let unknown = match self.cluster {
            Some(_) => UNKNOWN_CLUSTER,
            None => UNKNOWN,
        };
        let occupied = self.cluster_busy().filter(|_| {
            s.plan
                .as_ref()
                .is_some_and(|plan| plan.open(Utc::now().timestamp()))
        });
        let (phase, message, reason) = if let Some(reason) = &occupied {
            ("waiting", reason.de.as_str(), Some(reason.clone()))
        } else if told {
            ("failed", unknown, Some(Reason::new(unknown, "")))
        } else {
            (s.phase.as_str(), s.message.as_str(), Self::reason(&s))
        };
        let offer = candidate
            .as_ref()
            .and_then(|release| self.offer(&s, release).ok())
            .map(|pin| Self::confirmation(&s, &pin));
        let incompatible = candidate
            .as_ref()
            .is_some_and(|b| self.bridge_contract(s.current.as_ref(), b).is_err());
        let returnable = !incompatible
            && s.current
                .as_ref()
                .zip(candidate.as_ref())
                .is_some_and(|(a, b)| {
                    a.schema == b.schema
                        && a.images.get("db") == b.images.get("db")
                        && self.bridge_contract(Some(b), a).is_ok()
                });
        let rollback = s
            .current
            .as_ref()
            .zip(s.previous.as_ref())
            .is_some_and(|(a, b)| {
                a.schema == b.schema
                    && a.images.get("db") == b.images.get("db")
                    && self.bridge_contract(Some(a), b).is_ok()
            });
        json!({
            "available":true,"manager":if self.cluster.is_some() {"kubernetes"} else {"docker"},
            "renews":true,"planning":true,"remote":true,
            "reason":reason,"withheld":withheld,"channel":!self.config.channel.is_empty(),
            "current_sha256":s.current.as_ref().and_then(|c| s.texts.get(&c.sequence)),
            "candidate_sha256":candidate_sum,
            "offer":offer,"plan":s.plan,"last_plan":s.last_plan,"outcome":s.outcome,
            "returnable":returnable,"bridge_blocked":incompatible,"invalid":s.invalid_offer || s.candidate.is_some() && candidate.is_none() && withheld.is_none(),
            "phase":phase,"message":message,"current":s.current,"previous":s.previous,
            "candidate":candidate,"downloaded":s.downloaded,"checked_at":s.checked_at,
            "mode":s.mode,"hour":s.hour,"zone":s.zone,"rollback":rollback,"snapshot":s.snapshot,
            "held_sequence":s.held_sequence,"held_by_choice":s.held_by_choice,
            "busy":self.operation.try_lock().is_err() || self.pending()
        })
    }

    /// A switch, a way back or an opening that has not got to its end: it is tried again (`main::finish`) until it
    /// does. `recovery_failed` is left for a person: the backup cannot be read.
    pub fn pending(&self) -> bool {
        let s = self.state.lock().unwrap();
        s.phase != "recovery_failed"
            && (s.switch_pending()
                || (self.cluster.is_some() && (s.cluster_claim.is_some() || s.renewal.is_some())))
    }

    /// A check or a start that failed says its own sentence, without erasing what the last update left.
    fn reason(s: &State) -> Option<Reason> {
        if s.phase != "failed" {
            return s.reason.clone();
        }
        (!s.message.starts_with(UNFINISHED)).then(|| Reason::new(&s.message, ""))
    }

    /// What the new version says about why it did not start, read before the way back removes its containers, and
    /// kept at once: a restart in between loses nothing. The end of its log goes into the diagnosis file.
    async fn keep_cause(&self, since: &str) {
        let logs = [
            "logs",
            "--no-color",
            "--no-log-prefix",
            "--since",
            since,
            "--tail",
            "500",
            "api",
        ];
        let logs = if self.cluster.is_some() {
            self.cluster_logs().await
        } else {
            let Ok(logs) = self.compose(&logs).await else {
                return;
            };
            logs
        };
        let said = logs
            .lines()
            .find_map(|line| line.strip_prefix(Reason::MARK).and_then(Reason::parse));
        if said.is_some() {
            let _ = self.change(|s| s.reason = said);
        }
        let logs = self.redact(logs);
        let end = logs.chars().count().saturating_sub(8192);
        let path = self.home.join("diagnostic.json");
        let mut diagnostic = read_diagnostic(&path).unwrap_or_else(|| json!({}));
        diagnostic["api"] = json!(logs.chars().skip(end).collect::<String>());
        if let Ok(bytes) = serde_json::to_vec(&diagnostic) {
            let _ = atomic(&path, &bytes);
        }
    }

    fn redact(&self, mut text: String) -> String {
        let mut secrets = vec![];
        if let Some((username, token)) = self.config.login() {
            secrets.push(token.to_owned());
            secrets.push(BASE64_STANDARD.encode(format!("{username}:{token}")));
        }
        if let Ok(metadata) = root_metadata(&self.root)
            && let Some(values) = metadata["secrets"].as_object()
        {
            secrets.extend(values.values().filter_map(Value::as_str).map(str::to_owned));
        }
        for secret in secrets {
            if !secret.is_empty() {
                text = text.replace(&secret, "[redacted]");
            }
        }
        text
    }

    /// Adds an error to the private diagnosis file.
    pub fn diagnose(&self, key: &str, error: &anyhow::Error) -> Result<()> {
        let path = self.home.join("diagnostic.json");
        let mut diagnostic = read_diagnostic(&path).unwrap_or_else(|| json!({}));
        // Command errors contain only our fixed message, never child output or arguments.
        diagnostic[key] = json!(format!("{error:#}"));
        atomic(&path, &serde_json::to_vec(&diagnostic)?)
    }

    pub fn recovery_failure(&self, error: &anyhow::Error) -> Result<()> {
        // A full disk must not keep back what is said below; the log of the service has the cause then.
        if let Err(unwritten) = self.diagnose("recovery_error", error) {
            eprintln!("Lumen Updater: diagnostic.json: {unwritten:#}; {error:#}");
        }
        // Retrying only the release of the annotation must never reopen or restart the application.
        if self.cluster.is_some() && !self.state.lock().unwrap().switch_pending() {
            return Ok(());
        }
        if error.downcast_ref::<&str>() == Some(&UNREADABLE) {
            return self.change(|s| {
                if s.outcome == "started" {
                    s.end_plan("failed");
                }
                s.phase = "recovery_failed".into();
                s.message =
                    "Lumen bleibt vorerst geschlossen. Jemand muss am Server nachsehen.".into();
            });
        }
        // Everything else may pass: it is tried again while the service runs, and the phase says what is still to do.
        let back = self.state.lock().unwrap().recovery.is_some();
        let phase = if back { "recovering" } else { "opening" };
        let said = "Noch nicht gelungen. Der Update-Dienst versucht es von selbst noch einmal.";
        if let Err(unwritten) = self.phase(phase, said) {
            // Nothing can be written: it is said from memory, and the file on disk stays as it is.
            eprintln!("Lumen Updater: state.json: {unwritten:#}");
            let mut state = self.state.lock().unwrap();
            (state.phase, state.message) = (phase.into(), said.into());
        }
        Ok(())
    }

    pub(crate) async fn command(&self, binary: &str, args: &[&str]) -> Result<String> {
        self.command_with(binary, args, &[]).await
    }

    /// `command` with variables of its own, as Compose reads them before its files.
    async fn command_with(
        &self,
        binary: &str,
        args: &[&str],
        set: &[(&str, &str)],
    ) -> Result<String> {
        let worker;
        let mut set = set.to_vec();
        // Only where it creates a container or is compared: the looks every few seconds ask nothing.
        if binary == "docker"
            && args.first() == Some(&"compose")
            && args.iter().any(|arg| matches!(*arg, "up" | "config"))
        {
            worker = self.worker_default().await;
            set.push(("LUMEN_WORKER_DEFAULT", &worker));
        }
        let output = self.output(binary, args, &set, None).await?;
        ensure!(output.status.success(), failed(binary));
        Ok(String::from_utf8(output.stdout)?)
    }

    /// The package's default for the worker's memory, from what Docker reports. Without an answer the last one
    /// stays: a passing failure must not shrink the worker on the next `up`.
    async fn worker_default(&self) -> String {
        let total = self
            .output("docker", &["info", "--format", "{{.MemTotal}}"], &[], None)
            .await
            .ok()
            .filter(|said| said.status.success())
            .and_then(|said| String::from_utf8_lossy(&said.stdout).trim().parse().ok());
        let mut known = self.memory.lock().unwrap();
        *known = total.or(*known);
        crate::worker_memory::worker_memory(*known)
    }

    /// Runs a program to its end and records a failure for the diagnosis; what it said stays on this computer.
    pub(crate) async fn output(
        &self,
        binary: &str,
        args: &[&str],
        set: &[(&str, &str)],
        input: Option<&[u8]>,
    ) -> Result<Output> {
        let mut command = Command::new(binary);
        command
            .args(args)
            // restic without its cache: the repository is on the same disk, and a cache that a power cut left half
            // written makes every later backup fail.
            .args((binary == "restic").then_some("--no-cache"))
            .env_clear()
            .env("PATH", &self.programs)
            .env("HOME", &self.home)
            .env("DOCKER_HOST", "unix:///var/run/docker.sock")
            .env("DOCKER_CONFIG", self.home.join("docker"))
            .env("RESTIC_PASSWORD_FILE", self.home.join("backup.key"))
            .env("RESTIC_REPOSITORY", self.home.join("backups"))
            .envs(set.iter().copied())
            // `kubectl` finds the API server and the service account of its pod through these.
            .envs(std::env::vars().filter(|(name, _)| name.starts_with("KUBERNETES_SERVICE_")))
            .current_dir(&self.root)
            // Nothing reads what this process was started with.
            .stdin(Stdio::null())
            .kill_on_drop(true);
        let limit = self.minute * minutes(binary, args);
        let run = async {
            let Some(input) = input else {
                return command.output().await;
            };
            let mut child = command
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()?;
            let mut stdin = child.stdin.take().expect("piped");
            // A program that ends without reading everything is judged by what it says.
            let _ = stdin.write_all(input).await;
            drop(stdin);
            child.wait_with_output().await
        };
        let output = match within(limit, run).await {
            Ok(output) => output,
            Err(error) => {
                self.record(binary, args, None, &format!("{error:#}"))?;
                return Err(error.context(failed(binary)));
            }
        };
        // Keep diagnostics private; never return child output through the control API.
        // A look at a container that is not there, or an image that is still used, is no fault to record.
        if !output.status.success()
            && !matches!(
                args.first(),
                Some(&"inspect" | &"image" | &"info" | &"logs" | &"manifest")
            )
        {
            let said = String::from_utf8_lossy(&output.stderr);
            self.record(binary, args, output.status.code(), &said)?;
        }
        Ok(output)
    }

    /// Notes a program that failed in the private diagnosis file.
    fn record(&self, binary: &str, args: &[&str], exit: Option<i32>, said: &str) -> Result<()> {
        let detail = self.redact(said.to_owned());
        // The image has no shell to read the file below with; in a cluster the log of the pod is where to look.
        if self.cluster.is_some() {
            // The end of what was said: `kubectl` puts the reason there.
            let before = detail.trim_end().chars().count().saturating_sub(500);
            let said: String = detail.trim_end().chars().skip(before).collect();
            let what = args.first().unwrap_or(&"");
            eprintln!("Lumen Updater: {binary} {what}: {said}");
        }
        let path = self.home.join("diagnostic.json");
        let failed = json!({
            "at": Utc::now().to_rfc3339(), "program": binary,
            "operation": args.first(), "exit": exit,
            "detail": detail.chars().take(8192).collect::<String>()
        });
        // What failed first in a switch stays: the way back runs further commands, theirs goes beside it.
        let switching = self.state.lock().unwrap().recovery.is_some();
        let first = read_diagnostic(&path).filter(|d| switching && !d["program"].is_null());
        let diagnostic = match first {
            Some(mut first) => {
                first["later"] = failed;
                first
            }
            None => failed,
        };
        let _ = atomic(&path, &serde_json::to_vec(&diagnostic)?);
        Ok(())
    }

    pub(crate) async fn docker(&self, args: &[&str]) -> Result<String> {
        self.command("docker", args).await
    }

    pub(crate) async fn has_image(&self, image: &str) -> bool {
        self.docker(&["image", "inspect", image]).await.is_ok()
    }

    /// Docker gives up on a download when one connection drops, but keeps what it already has: up to three attempts.
    pub(crate) async fn pull(&self, image: &str) -> Result<String> {
        for pause in [3, 10] {
            if let Ok(loaded) = self.docker(&["pull", image]).await {
                return Ok(loaded);
            }
            tokio::time::sleep(self.tick * pause).await;
        }
        self.docker(&["pull", image]).await
    }

    pub async fn verify_installation(&self) -> Result<()> {
        if self.cluster.is_some() {
            return self.cluster_verify().await.map(|_| ());
        }
        let metadata = root_metadata(&self.root)?;
        let filter = format!(
            "label=com.docker.compose.project={}",
            metadata["name"].as_str().unwrap()
        );
        let containers = self.docker(&["ps", "-aq", "--filter", &filter]).await?;
        // A power cut in the middle of a recovery can leave no container at all; the recovery brings them back.
        ensure!(
            !containers.trim().is_empty() || self.state.lock().unwrap().recovery.is_some(),
            "Für diese Installation wurden keine Container gefunden."
        );
        for id in containers.split_whitespace() {
            let directory = self
                .docker(&[
                    "inspect",
                    "--format",
                    "{{index .Config.Labels \"com.docker.compose.project.working_dir\"}}",
                    id,
                ])
                .await?;
            ensure!(
                directory.trim() == self.root.to_str().unwrap(),
                "Der Projektname gehört zu einer anderen Installation."
            );
        }
        Ok(())
    }

    async fn verify_maintenance_protocol(&self) -> Result<()> {
        let protocol = self
            .compose(&[
                "exec",
                "-T",
                "api",
                "/usr/local/bin/lumen-backend",
                "update-probe",
                "protocol",
            ])
            .await
            .context("Die Lumen-API muss die gemeinsame Update-Wartung unterstützen.")?;
        ensure!(
            protocol.trim() == "1",
            "Die Lumen-API muss die gemeinsame Update-Wartung unterstützen."
        );
        Ok(())
    }

    /// The gateway holds an event stream of every open browser and has an endless grace period of
    /// its own, so it gets a deadline. Work that must finish lives in the worker, which has none.
    async fn stop_web(&self) -> Result<()> {
        if self.cluster.is_some() {
            return self.cluster_access(false).await;
        }
        self.compose(&["stop", "--timeout", "10", "web"]).await?;
        Ok(())
    }

    /// The services every version has besides the gateway, stopped without a deadline: the job worker must finish its
    /// graceful shutdown. What a version or the operator adds stops with its own grace period, so that one that does
    /// not react cannot hold up a switch.
    async fn stop_core(&self) -> Result<()> {
        if self.cluster.is_some() {
            return self.cluster_stop().await;
        }
        self.compose(&[
            "stop",
            "--timeout",
            "-1",
            "worker",
            "api",
            "code-runtime",
            "rest",
            "db",
        ])
        .await?;
        Ok(())
    }

    /// One version, its `compose.yaml` and `images.env` in the folder `version`, plus the operator's `.env` and
    /// `compose.override.yaml`, as `./lumen` loads them. A release brings the first two (the data folder holds the
    /// installed ones); the other two are the operator's and are never written here.
    fn compose_command(&self, version: &Path, args: &[&str]) -> Result<Vec<String>> {
        let env = self.root.join(".env");
        let images = version.join("images.env");
        let settings = version.join("compose.yaml");
        let own = self.root.join("compose.override.yaml");
        let meta = root_metadata(&self.root)?;
        let mut command = vec![
            "compose",
            "--project-name",
            meta["name"].as_str().unwrap(),
            "--project-directory",
            self.root.to_str().unwrap(),
            "--env-file",
            env.to_str().unwrap(),
            "--env-file",
            images.to_str().unwrap(),
            "-f",
            settings.to_str().unwrap(),
        ];
        if let Ok(info) = fs::symlink_metadata(&own) {
            ensure!(info.is_file(), "Ungültige Betreiber-Konfiguration.");
            command.extend(["-f", own.to_str().unwrap()]);
        }
        command.extend(args);
        if args.first() == Some(&"up") && self.restoring()? {
            command.insert(command.len() - args.len() + 1, "--pull=never");
        }
        Ok(command.into_iter().map(str::to_owned).collect())
    }

    pub(crate) async fn compose_of(&self, version: &Path, args: &[&str]) -> Result<String> {
        let command = self.compose_command(version, args)?;
        self.docker(&command.iter().map(String::as_str).collect::<Vec<_>>())
            .await
    }

    pub(crate) async fn compose_with(&self, set: &[(&str, &str)], args: &[&str]) -> Result<String> {
        let command = self.compose_command(&self.root, args)?;
        let command: Vec<&str> = command.iter().map(String::as_str).collect();
        self.command_with("docker", &command, set).await
    }

    /// Compose with the installed version.
    pub(crate) async fn compose(&self, args: &[&str]) -> Result<String> {
        self.compose_of(&self.root, args).await
    }

    /// The settings a release brings: the `compose.yaml` inside its API image. The release signature covers that
    /// image's digest, so the file is signed with it.
    async fn release_settings(&self, release: &Release) -> Result<String> {
        self.docker(&[
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--entrypoint",
            "/bin/cat",
            &release.images["api"],
            "/app/compose.yaml",
        ])
        .await
        .context("Die Einstellungen dieser Version fehlen in ihrem API-Image.")
    }

    /// The request for the signed release list: with the package login of a private channel, else as it is.
    fn channel_request(&self) -> reqwest::RequestBuilder {
        let request = self.client.get(&self.config.channel);
        match self.config.login() {
            Some((username, token)) => request.basic_auth(username, Some(token)),
            None => request,
        }
    }

    pub async fn check(&self) -> Result<()> {
        ensure!(!self.pending(), "Ein Updatevorgang läuft bereits.");
        ensure!(!self.config.channel.is_empty(), NO_CHANNEL);
        self.phase("checking", "Freigegebene Version wird geprüft.")?;
        // Without Internet the request fails before there is an answer; the reason is the same for the person at the host.
        let mut response = self
            .channel_request()
            .send()
            .await
            .map_err(|_| anyhow!("Versionskanal ist nicht erreichbar."))?;
        let status = response.status();
        ensure!(
            status.is_success(),
            match (status.as_u16(), self.config.login().is_some()) {
                (401 | 403, true) => "Der Versionskanal hat die Anmeldung abgewiesen.",
                (401 | 403, false) =>
                    "Der Versionskanal verlangt eine Anmeldung. Am Server sudo /srv/lumen/lumen updates configure --login ausführen.",
                _ => "Versionskanal ist nicht erreichbar.",
            }
        );
        let mut bytes = Vec::new();
        while let Some(chunk) = response.chunk().await? {
            ensure!(
                bytes.len() + chunk.len() <= 65_536,
                "Versionsantwort ist zu groß."
            );
            bytes.extend_from_slice(&chunk);
        }
        let verified = (|| -> Result<_> {
            let envelope: Envelope = serde_json::from_slice(&bytes)?;
            let release = self.verified(&envelope)?;
            Ok((envelope, release))
        })();
        let (envelope, release) = match verified {
            Ok(pair) => pair,
            Err(e) => {
                self.change(|s| {
                    s.downloaded = None;
                    s.invalid_offer = true;
                })?;
                return Err(e);
            }
        };
        self.accept(envelope, release)
    }

    /// A signed text handed in on the host, for a server without Internet or without a channel.
    pub fn hand_in(&self, envelope: Envelope, seen: Option<&BTreeSet<String>>) -> Result<()> {
        ensure!(!self.pending(), "Ein Updatevorgang läuft bereits.");
        // The text of what is installed names it, however old it is and whatever newer one was seen before: a service
        // that knows nothing yet learns here. It is an offer only where it could be one anyway.
        self.reconcile_images(seen, Some(&envelope))?;
        let state = self.state.lock().unwrap().clone();
        let installed = state.current.is_some() && self.signed(&envelope) == state.current;
        if installed && let Some(current) = &state.current {
            state.checked_sum(current, &envelope)?;
        }
        match self
            .verified(&envelope)
            .and_then(|release| self.accept(envelope, release))
        {
            Err(_) if installed => Ok(()),
            said => said,
        }
    }

    /// Makes a checked release the candidate; fetched and handed in go this one way.
    fn accept(&self, envelope: Envelope, release: Release) -> Result<()> {
        let s = self.state.lock().unwrap().clone();
        ensure!(
            release.sequence >= s.highest_sequence,
            "Ein älterer Versionskanal wurde abgewiesen."
        );
        let sum = s.checked_sum(&release, &envelope)?;
        self.change(|s| {
            if s.candidate
                .as_ref()
                .is_none_or(|old| old.payload != envelope.payload)
            {
                s.downloaded = None;
                s.reason = None;
                if s.outcome == "missed" {
                    s.last_plan = None;
                    s.outcome.clear();
                }
            }
            s.invalid_offer = false;
            s.highest_sequence = release.sequence;
            s.texts.insert(release.sequence, sum);
            if s.installed_text.is_none() && s.current.is_some() {
                s.installed_text = s.candidate.clone().filter(|e| self.signed(e) == s.current);
            }
            s.candidate = Some(envelope);
            s.checked_at = Some(Utc::now().timestamp());
            s.phase = "ready".into();
            s.message = if s
                .current
                .as_ref()
                .is_some_and(|c| c.sequence == release.sequence)
            {
                "Lumen ist aktuell."
            } else {
                "Eine geprüfte Version ist verfügbar."
            }
            .into();
        })
    }

    pub async fn download(&self) -> Result<()> {
        self.exclusive("download", self.download_candidate()).await
    }

    async fn download_candidate(&self) -> Result<()> {
        let candidate = self.candidate()?;
        let installed = self.state.lock().unwrap().current.clone();
        self.bridge_contract(installed.as_ref(), &candidate)?;
        // Said before anything is loaded: what this cluster could not be switched to. A version that brings a new
        // update service is judged by that one.
        if self.cluster.is_some()
            && self.renewal_for(&candidate).is_none()
            && let Some(installed) = installed
        {
            self.swaps(&installed, &candidate, false).await?;
        }
        self.phase("downloading", "Die neue Version wird geladen.")?;
        if self.cluster.is_some() {
            self.cluster_pull(&candidate).await?;
        } else {
            self.load(&candidate).await?;
        }
        self.change(|s| {
            s.downloaded = Some(candidate.sequence);
            s.phase = "downloaded".into();
            s.message = "Version ist heruntergeladen und bereit zur Installation.".into();
        })
    }

    async fn load(&self, candidate: &Release) -> Result<()> {
        registry_login(&self.home, &self.config)?;
        // One that is here already is not asked of the registry: a server without Internet loads its images.
        let mut missing = Vec::new();
        for image in candidate.images.values() {
            if !self.has_image(image).await {
                missing.push(image.as_str());
            }
        }
        if !missing.is_empty() {
            self.check_room(&missing).await?;
        }
        for image in missing {
            self.pull(image).await.context(
                "Die neue Version ließ sich nicht herunterladen. Prüfe die Internetverbindung und den freien Speicher.",
            )?;
        }
        self.fetch_engine(candidate).await
    }

    /// Is there room for the images that are missing? The signed release cannot say how large they are (an update
    /// service that is installed refuses a field it does not know), so the registry is asked for their layers, and
    /// what runs here says what a loaded byte comes to on this disk. Where any of it cannot be found out, nothing is
    /// said: the download then speaks for itself.
    async fn check_room(&self, missing: &[&str]) -> Result<()> {
        let Ok(running) = read_images(&self.root.join("images.env")) else {
            return Ok(());
        };
        let mut coming = BTreeMap::new();
        for image in missing {
            let Some(layers) = self.layers(image).await else {
                return Ok(());
            };
            coming.extend(layers);
        }
        // The layers of what runs are not loaded again. Its size here against its size in the registry is the factor
        // (packed or unpacked too, as this Docker keeps them).
        let (mut here, mut packed) = (0u128, 0u128);
        for image in running.values() {
            let size = self
                .docker(&["image", "inspect", "--format", "{{.Size}}", image])
                .await;
            let Some(size) = size.ok().and_then(|said| said.trim().parse::<u64>().ok()) else {
                return Ok(());
            };
            let Some(layers) = self.layers(image).await else {
                return Ok(());
            };
            here += u128::from(size);
            for (layer, bytes) in layers {
                packed += u128::from(bytes);
                coming.remove(&layer);
            }
        }
        let loaded: u128 = coming.values().copied().map(u128::from).sum();
        let need = (loaded * here).checked_div(packed).unwrap_or(loaded);
        // A container's own root lies on the disk the images are kept on, wherever that is.
        let Some(api) = running.get("api") else {
            return Ok(());
        };
        let listed = self
            .docker(&[
                "run",
                "--rm",
                "--pull=never",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--entrypoint",
                "/bin/df",
                api,
                "-Pk",
                "/",
            ])
            .await;
        let free = listed.ok().and_then(|said| {
            let line = said.lines().nth(1)?;
            line.split_whitespace().nth(3)?.parse::<u64>().ok()
        });
        let Some(free) = free.map(|blocks| u128::from(blocks) * 1024) else {
            return Ok(());
        };
        if need <= free {
            return Ok(());
        }
        let docker = self
            .docker(&[
                "info",
                "--format",
                "{{.DockerRootDir}} {{json .DriverStatus}}",
            ])
            .await
            .unwrap_or_default();
        let folder = if docker.contains("io.containerd.snapshotter") {
            "/var/lib/containerd"
        } else {
            docker
                .split_whitespace()
                .next()
                .unwrap_or("/var/lib/docker")
        };
        let gigabytes = (need - free).div_ceil(1_000_000_000);
        Err(NoRoom(format!(
            "Für das Update fehlen noch etwa {gigabytes} GB Speicherplatz auf der Festplatte mit {folder}. Gib dort Platz frei und versuche es noch einmal."
        ))
        .into())
    }

    /// The layers of an image with their sizes in the registry; of an image for several processors those for this one.
    async fn layers(&self, image: &str) -> Option<Vec<(String, u64)>> {
        let ask = async |image: String| {
            let said = self.docker(&["manifest", "inspect", &image]).await.ok()?;
            serde_json::from_str::<Value>(&said).ok()
        };
        let mut manifest = ask(image.to_owned()).await?;
        if let Some(list) = manifest["manifests"].as_array() {
            let ours = list.iter().find(|m| {
                m["platform"]["os"] == "linux" && m["platform"]["architecture"] == "amd64"
            })?;
            let digest = ours["digest"].as_str()?;
            manifest = ask(format!("{}@{digest}", image.split_once('@')?.0)).await?;
        }
        manifest["layers"]
            .as_array()?
            .iter()
            .map(|layer| {
                Some((
                    layer["digest"].as_str()?.to_owned(),
                    layer["size"].as_u64()?,
                ))
            })
            .collect()
    }

    /// A version whose images come without the engine fetches it into the installation before anything is switched,
    /// so that no run waits for it afterwards. The new API image does it with this one folder, without database and
    /// keys; one that carries the engine says nothing.
    async fn fetch_engine(&self, release: &Release) -> Result<()> {
        let folder = self.root.join(ENGINE);
        // The application writes beside this folder: no link of its making is followed.
        let data = folder.parent().context("Datenordner fehlt.")?;
        let owner = fs::symlink_metadata(data).context("Datenordner fehlt.")?;
        ensure!(owner.is_dir(), "Der Datenordner ist kein Ordner.");
        match fs::create_dir(&folder) {
            // It is the application's, like the folder it stands in: the servers write it too.
            Ok(()) => chown(&folder, Some(owner.uid()), Some(owner.gid()))?,
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => ensure!(
                fs::symlink_metadata(&folder)?.is_dir(),
                "Der Datenordner ist kein Ordner."
            ),
            Err(error) => return Err(error.into()),
        }
        let mount = format!(
            "type=bind,source={},target=/data/code-runtime/engine",
            folder.display()
        );
        let said = self
            .docker(&[
                "run",
                "--rm",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--mount",
                &mount,
                "--entrypoint",
                "/usr/local/bin/lumen-backend",
                &release.images["api"],
                "engine-fetch",
            ])
            .await
            .context("Die neue Version ist noch nicht bereit, die bisherige läuft weiter: OpenCode ließ sich nicht herunterladen. Prüfe die Internetverbindung und den freien Speicher.")?;
        engine_said(&said)
    }

    /// A restic that was cut off (power cut, restart of the server) leaves its lock in the repository, and restic never
    /// removes it by itself: every later backup and every restore would fail. Only this service uses the repository,
    /// one operation at a time, so a lock that is there when an operation begins is such a leftover.
    async fn unlock_backups(&self) -> Result<()> {
        self.command("restic", &["unlock", "--remove-all"]).await?;
        Ok(())
    }

    async fn backup(&self) -> Result<String> {
        if self.cluster.is_some() {
            let booking = self
                .state
                .lock()
                .unwrap()
                .recovery
                .as_ref()
                .map(|r| r.booking.clone());
            return self.cluster_copy(&booking.context("Vorgang fehlt.")?).await;
        }
        let repository = self.home.join("backups");
        if !repository.join("config").exists() {
            // An `init` that was cut off left keys without a config, and restic then refuses to try again. Without a
            // config there never was a backup; the leftover is moved aside, not deleted.
            if repository.exists() {
                let aside = format!("backups.unfinished-{}", Utc::now().timestamp());
                fs::rename(&repository, self.home.join(aside))?;
            }
            self.command("restic", &["init"]).await?;
        }
        self.unlock_backups().await?;
        // The engine is loaded again from its makers: it is no part of a backup.
        let engine = self.root.join(ENGINE);
        self.save(
            &self.root,
            &[&self.home, &self.root.join("updater-api"), &engine],
        )
        .await
    }

    /// `all`: also the worker and every further service of this version, the gateway excepted, so that one that cannot
    /// start undoes the switch. A recovery proves the core only; `reopen` starts the rest.
    /// `proton`: this switch changed a Proton image, so the start waits for those services to be ready too.
    async fn validate(&self, all: bool, proton: bool) -> Result<()> {
        if self.cluster.is_some() {
            return self.cluster_validate(all).await;
        }
        let services = [
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "300",
            "db",
            "rest",
            "api",
            "code-runtime",
        ];
        self.compose(&services).await?;
        self.verify_maintenance_protocol().await?;
        let health = self
            .compose(&[
                "exec",
                "-T",
                "api",
                "/usr/local/bin/lumen-backend",
                "update-probe",
                "health",
            ])
            .await?;
        if all {
            let unasked = match proton {
                true => BTreeMap::new(),
                false => self.proton_services().await?,
            };
            let names = self.compose(&["config", "--services"]).await?;
            let mut up = vec!["up", "-d", "--wait", "--wait-timeout", "300"];
            up.extend(
                names
                    .split_whitespace()
                    .filter(|name| *name != "web" && !unasked.contains_key(*name)),
            );
            self.compose(&up).await?;
        }
        let meta = root_metadata(&self.root)?;
        let name = meta["name"].as_str().unwrap();
        let probe = format!("{name}-update-probe");
        let network = format!("{name}_proxy");
        let images = read_images(&self.root.join("images.env"))?;
        if let Ok(label) = self
            .docker(&[
                "inspect",
                "--format",
                "{{index .Config.Labels \"org.lumen.update-probe\"}}",
                &probe,
            ])
            .await
        {
            ensure!(
                label.trim() == name,
                "Ein fremder Container verwendet den Namen des Prüfcontainers."
            );
            self.docker(&["rm", "-f", &probe]).await?;
        }
        // No service uses this image, so `docker image prune` removes it: Docker fetches it again if it is missing.
        self.docker(&["run", "--rm", "--name", &probe, "--label", &format!("org.lumen.update-probe={name}"), "--network", &network,
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/data", "--tmpfs", "/config", "--tmpfs", "/tmp",
            "--env", "LUMEN_ORIGIN=http://localhost:8080", "--entrypoint", "/bin/sh", &images["web"], "-ec",
            "/usr/local/bin/lumen-web run --config /etc/caddy/Caddyfile --adapter caddyfile >/tmp/web.log 2>&1 & pid=$!; trap 'kill $pid 2>/dev/null || true' EXIT; for n in 1 2 3 4 5 6 7 8 9 10; do if wget -q -O /tmp/page http://localhost:8080/ && grep -q 'id=\"root\"' /tmp/page && wget -q -O /dev/null http://localhost:8080/api/status; then exit 0; fi; sleep 1; done; exit 1"
        ]).await?;
        // Last: a way back that fails before this leaves the connections on.
        self.check_remote_support(&health).await
    }

    async fn reopen(&self) -> Result<()> {
        if self.cluster.is_some() {
            return self.cluster_open().await;
        }
        let maintenance = self.root.join("updater-api/maintenance");
        if maintenance.exists() {
            fs::remove_file(maintenance)?;
        }
        // Every service of the installed version; a service only the version left behind had goes. The Proton
        // services are started and not waited for: an expired sign-in must not keep Lumen closed.
        let wait = ["up", "-d", "--wait", "--wait-timeout", "180"];
        let proton = self.proton_services().await?;
        if proton.is_empty() {
            self.compose(&[&wait[..], &["--remove-orphans"]].concat())
                .await?;
            return Ok(());
        }
        self.compose(&["up", "-d", "--remove-orphans"]).await?;
        let names = self.compose(&["config", "--services"]).await?;
        let mut up = wait.to_vec();
        up.extend(
            names
                .split_whitespace()
                .filter(|name| !proton.contains_key(*name)),
        );
        self.compose(&up).await?;
        Ok(())
    }

    pub async fn install(&self, sequence: u64) -> Result<()> {
        let release = self.candidate()?;
        let s = self.state.lock().unwrap().clone();
        ensure!(
            release.sequence == sequence && s.downloaded == Some(sequence),
            "Die ausgewählte Version muss zuerst heruntergeladen werden."
        );
        ensure!(
            s.current
                .as_ref()
                .is_none_or(|c| release.schema >= c.schema),
            "Ein älterer Datenvertrag benötigt eine geplante Wiederherstellung."
        );
        // In a cluster the service renews itself first, which only a booking carries over.
        if self.cluster.is_some() && s.plan.is_none() {
            return self.book(Booking::Host).map(drop);
        }
        self.switch_release(release, None).await?;
        if self.cluster.is_some() {
            return Ok(());
        }
        // Only an installation renews the update service: going back never brings an older one.
        self.renew().await
    }

    async fn prepare(&self, release: &Release) -> Result<Prepared> {
        self.verify_installation().await?;
        let installed = self.state.lock().unwrap().current.clone();
        // The version's settings, tried with its images and the operator's two files while everything still runs: a
        // file this service cannot read, or one that does not fit these settings, says so without an outage.
        let next = self.home.join("next");
        fs::create_dir_all(&next)?;
        let settings = self.release_settings(release).await?;
        atomic(&next.join("compose.yaml"), settings.as_bytes())?;
        write_images(&next.join("images.env"), &release.images)?;
        self.compose_of(&next, &["config", "--quiet"])
            .await
            .context("Der Update-Dienst kann die Einstellungen dieser Version nicht mit .env und compose.override.yaml verwenden.")?;
        self.verify_maintenance_protocol().await?;
        // A fresh look: what the data contract asks depends on it.
        let running = self.proton_services().await?;
        self.bridge_contract(installed.as_ref(), release)?;
        let before = read_images(&self.root.join("images.env"))?;
        let coming = self.proton_of(&next).await?;
        let named = installed.filter(|c| c.bridges.is_some());
        match &named {
            Some(old) => ensure!(
                before == old.images,
                "Die installierten Abbilder haben sich geändert."
            ),
            // No installed version says what the services run, so there is no data format to compare with: each keeps
            // its image, or the new version names that very one.
            None => ensure!(
                running
                    .iter()
                    .all(|(name, image)| coming.get(name) == Some(image)),
                "Die laufenden Proton-Dienste nutzen andere Abbilder, als diese Version vorgibt. Die erste Version, die sie nennt, muss genau die laufenden Abbilder nennen."
            ),
        }
        // What there is of Proton services keeps its data where the backup has it.
        if release.bridges.is_some() {
            let services = self.bridge_services(&next, release).await?;
            if let Some(old) = &named {
                ensure!(
                    self.bridge_services(&self.root, old).await? == services,
                    "Die Zuordnung der Bridge-Dienste hat sich geändert."
                );
            }
        }
        let before_settings = fs::read_to_string(self.root.join("compose.yaml")).context(
            "compose.yaml fehlt im Datenordner. Am Server sudo /srv/lumen/lumen install ausführen.",
        )?;
        Ok(Prepared {
            settings,
            before_settings,
            proton: running != coming,
            before,
            ..Prepared::default()
        })
    }

    /// Not now: Lumen opens again as it is, and a booked update stays and has not used up its day.
    async fn put_off(&self, plan: Option<Window>, reason: Option<Reason>) -> Result<()> {
        let reopen = self.state.lock().unwrap().recovery.is_some();
        self.change(|s| {
            if let Some(plan) = plan {
                s.plan = Some(plan);
                s.last_plan = None;
                s.outcome.clear();
                s.reason = reason;
            }
            if reopen {
                s.recovery = None;
                s.phase = "opening".into();
                s.message.clear();
            }
        })?;
        if reopen {
            self.reopen().await?;
        }
        self.postponed()
    }

    fn postponed(&self) -> Result<()> {
        if self.state.lock().unwrap().plan.is_some() {
            self.phase("waiting", "")
        } else {
            self.phase(
                "deferred",
                "Es läuft noch etwas. Die Installation wurde verschoben.",
            )
        }
    }

    /// `Some` says why nothing was switched this time; what was booked stays.
    async fn switch_release(
        &self,
        release: Release,
        held_sequence: Option<u64>,
    ) -> Result<Option<&'static str>> {
        let plan = self.state.lock().unwrap().plan.clone();
        // Everything that can say no, asked while Lumen still runs.
        let next = if self.cluster.is_some() {
            let back = held_sequence.is_some();
            let Some((plan, booking)) = self.cluster_prepare(&release, back).await? else {
                return Ok(Some(cluster::DUMP.0));
            };
            Prepared {
                swaps: plan.swaps,
                before_settings: serde_json::to_string(&plan.before)?,
                booking,
                ..Prepared::default()
            }
        } else {
            self.prepare(&release).await?
        };
        // Asked before the marker too: with it, an upload that still runs loses its next part.
        if !self.idle().await? {
            self.put_off(plan, None).await?;
            return Ok(Some(BUSY));
        }
        if let Some(p) = &plan {
            let Some(approved) = self.approved(p, Utc::now().timestamp())? else {
                return Ok(None);
            };
            ensure!(approved == release, "Die Version hat sich geändert.");
        }
        self.change(|s| {
            if s.plan.is_some() {
                s.last_plan = s.plan.take();
                s.outcome = "started".into();
            }
            s.reason = None;
            s.recovery = Some(Recovery {
                images: next.before,
                settings: next.before_settings,
                current: s.current.clone(),
                snapshot: None,
                changed: false,
                target_sequence: release.sequence,
                restored: false,
                interrupted: None,
                swaps: next.swaps.clone(),
                booking: next.booking.clone(),
            });
        })?;
        // The diagnosis file is this switch's from here on.
        let _ = fs::remove_file(self.home.join("diagnostic.json"));
        if self.cluster.is_some() {
            self.cluster_marker(true).await?;
        } else {
            atomic(&self.root.join("updater-api/maintenance"), b"update\n")?;
        }
        self.phase(
            "waiting",
            "Laufende Arbeiten werden vor der Sicherung geprüft.",
        )?;
        // The marker now holds new work. Do not close the gateway if a job
        // arrived during preflight. Its completion must not need an outage.
        if !self.idle().await?
            || plan
                .as_ref()
                .is_some_and(|p| !p.open(Utc::now().timestamp()))
        {
            self.put_off(plan, None).await?;
            return Ok(Some(BUSY));
        }
        self.stop_web().await?;
        self.phase(
            "backing_up",
            if self.cluster.is_some() {
                "Lumen kopiert die Datenbank auf demselben Datenbankserver. Dateien werden nicht mitgesichert."
            } else {
                "Dienste werden beendet und Daten verschlüsselt gesichert."
            },
        )?;
        // The gateway already stopped above. After the core, whatever else runs.
        self.stop_core().await?;
        if self.cluster.is_none() {
            self.compose(&["stop"]).await?;
        }
        let snapshot = match self.backup().await {
            // A backup of the database that began after the look: nothing is changed yet.
            Err(error) if error.downcast_ref::<&str>() == Some(&DUMP.0) => {
                self.put_off(plan, Some(cluster::dump_runs())).await?;
                return Ok(Some(DUMP.0));
            }
            snapshot => snapshot?,
        };
        self.change(|s| {
            let r = s.recovery.as_mut().unwrap();
            r.snapshot = Some(snapshot.clone());
            r.changed = true;
            s.snapshot = Some(snapshot);
        })?;
        self.phase("installing", "Neue Version wird gestartet und geprüft.")?;
        if self.cluster.is_some() {
            self.cluster_apply(&next.swaps, None).await?;
        } else {
            atomic(&self.root.join("compose.yaml"), next.settings.as_bytes())?;
            write_images(&self.root.join("images.env"), &release.images)?;
        }
        let started = Utc::now().to_rfc3339();
        if let Err(error) = self.validate(true, next.proton).await {
            self.keep_cause(&started).await;
            return Err(error);
        }
        // Persist commitment before opening writes; crash recovery must never rewind accepted data.
        let renewal = (held_sequence.is_none() && self.cluster.is_none())
            .then(|| self.renewal_for(&release))
            .flatten();
        let renews = renewal.is_some();
        let mut dropped = None;
        self.change(|s| {
            dropped = s.previous.take();
            s.previous = s.current.clone();
            let next = if held_sequence.is_some() {
                s.previous_text.take()
            } else {
                s.candidate.clone()
            };
            s.previous_text = s.installed_text.take();
            s.installed_text = next.filter(|e| self.signed(e).as_ref() == Some(&release));
            s.current = Some(release);
            if s.outcome == "started" {
                s.end_plan("complete");
            }
            if let Some(left) = held_sequence {
                s.hold(left, true);
            } else {
                s.held_sequence = None;
                s.held_by_choice = false;
            }
            s.renewal = renewal;
            s.recovery = None;
            s.phase = "opening".into();
            s.message = "Version geprüft. Zugang wird geöffnet.".into();
        })?;
        self.reopen().await?;
        if let Some(dropped) = dropped {
            self.remove_images(dropped).await;
        }
        if !renews {
            // Otherwise `renew` says what happens next.
            self.phase(
                "complete",
                "Das Update ist installiert und Lumen ist bereit.",
            )?;
        }
        Ok(None)
    }

    /// The images that neither the running nor the previous version uses go, so that updates do not fill the disk.
    /// Docker itself keeps what a container still uses.
    async fn remove_images(&self, old: Release) {
        let kept: Vec<String> = {
            let s = self.state.lock().unwrap();
            [&s.current, &s.previous]
                .into_iter()
                .flatten()
                .flat_map(|release| release.images.values().cloned())
                .collect()
        };
        for image in old.images.values().filter(|image| !kept.contains(image)) {
            let _ = self.docker(&["image", "rm", image]).await;
        }
    }

    /// `interrupted`: the service has just started, so a restart cut off whatever is open. Every step is one that can
    /// be taken again; bringing the backup back is taken only until it has succeeded once.
    pub async fn recover(&self, interrupted: bool) -> Result<()> {
        if self.cluster.is_some() && !self.state.lock().unwrap().switch_pending() {
            return self.release_if_done().await;
        }
        let saved = self.state.lock().unwrap().recovery.clone();
        if let Some(r) = saved {
            // Persist the first cause before any fallible check. It may only answer a later attempt.
            self.change(|s| {
                if let Some(r) = s.recovery.as_mut() {
                    r.interrupted.get_or_insert(interrupted);
                }
                s.phase = "recovering".into();
                s.message = "Die vorige Version wird wiederhergestellt.".into();
            })?;
            // Before the first change even to Compose, the present installation is still intact.
            // A previous restore may already have removed data. Never open it halfway through.
            if self.cluster.is_none() && r.changed && !r.restored && !self.check_restore(&r).await?
            {
                // restic ran well, so nothing else notes why: the sentences send a person to this file.
                let stand = r.snapshot.as_deref().unwrap_or_default();
                let _ = self.diagnose("backup", &anyhow!("restic lists no snapshot {stand}"));
                // A changed image cohort may already have migrated data. Neither
                // a forward nor a backward switch can be accepted on a core probe.
                let images = read_images(&self.root.join("images.env")).context(UNREADABLE)?;
                ensure!(r.interrupted.is_none() && r.images == images, UNREADABLE);
                atomic(&self.root.join("compose.yaml"), r.settings.as_bytes())?;
                self.validate(false, false).await.context(UNREADABLE)?;
                self.change(|s| {
                    s.current = r.current.filter(|c| c.images == images);
                    s.recovery = None;
                    s.snapshot = None;
                    if s.outcome == "started" {
                        s.end_plan("failed");
                    }
                    if r.target_sequence != 0 {
                        s.hold(r.target_sequence, false);
                    }
                    s.reason = Some(Reason::new(MISSING, ""));
                    s.phase = "opening".into();
                })?;
                self.reopen().await?;
                return self.phase("failed", MISSING);
            }
        }
        self.exclusive("recovery", self.resume_switch(interrupted))
            .await
    }

    async fn resume_switch(&self, interrupted: bool) -> Result<()> {
        let saved = self.state.lock().unwrap().clone();
        let Some(recovery) = saved.recovery else {
            if matches!(saved.phase.as_str(), "opening" | "opening_failed") {
                if saved.plan.is_none() {
                    self.phase("opening", "Version geprüft. Zugang wird geöffnet.")?;
                }
                // Only reopen the accepted release; never rewind data written after commitment. Web and worker are
                // made anew after a restart, and whenever web is not running; a web that runs is left alone.
                let web = ["ps", "--status", "running", "-q", "web"];
                if self.cluster.is_none()
                    && (interrupted || self.compose(&web).await?.trim().is_empty())
                {
                    self.stop_web().await?;
                    self.compose(&["stop", "--timeout", "-1", "worker"]).await?;
                    self.compose(&["rm", "--force", "worker", "web"]).await?;
                }
                self.reopen().await?;
                if saved.plan.is_some() {
                    return self.postponed();
                }
                if saved.reason.as_ref().is_some_and(|why| why.de == MISSING) {
                    return self.phase("failed", MISSING);
                }
                self.phase("complete", "Lumen ist wieder erreichbar.")?;
            }
            return Ok(());
        };
        let cut_off = recovery.interrupted.unwrap_or(interrupted);
        // A restart before the copy was confirmed left the original data untouched.
        if self.cluster.is_some()
            && cut_off
            && !recovery.changed
            && saved.outcome == "started"
            && let Some(plan) = saved.last_plan
        {
            let reason = Self::restarted();
            return self.put_off(Some(plan), Some(reason)).await;
        }
        // The previous version comes back before `down`: the failed one's file may need values the previous images do
        // not have, and what only it had goes as an orphan.
        if self.cluster.is_none() {
            atomic(
                &self.root.join("compose.yaml"),
                recovery.settings.as_bytes(),
            )?;
            write_images(&self.root.join("images.env"), &recovery.images)?;
        }
        // An interrupted Compose replacement leaves stale container identities and bindings.
        // Remove the project's containers and networks, preserving all bind-mounted data. Once the data is back, a
        // later attempt leaves what has started to get ready.
        if recovery.changed && (interrupted || !recovery.restored) {
            self.stop_web().await?;
            self.stop_core().await?;
            if self.cluster.is_none() {
                self.compose(&["down", "--remove-orphans"]).await?;
            }
        }
        if recovery.changed && !recovery.restored {
            if self.cluster.is_some() {
                self.cluster_restore(&recovery).await?;
            } else {
                self.restore_files(&recovery).await?;
            }
            self.change(|s| {
                if let Some(r) = s.recovery.as_mut() {
                    r.restored = true;
                }
            })?;
        }
        // The data of the version that failed goes before the previous one starts (see `cluster_forget_failed`); a way
        // back that is repeated after a restart does it again.
        if recovery.changed && self.cluster.is_some() {
            self.cluster_forget_failed().await?;
        }
        // Only the core is checked, what else there is may have been broken before; `reopen` starts it.
        self.validate(false, false).await?;
        self.change(|s| {
            s.current = recovery.current;
            let booked = s.outcome == "started";
            if booked {
                s.end_plan("recovered");
            }
            s.recovery = None;
            s.phase = "opening".into();
            if recovery.target_sequence != 0 {
                s.hold(recovery.target_sequence, false);
            }
        })?;
        self.reopen().await?;
        self.phase(
            "recovered",
            if cut_off {
                "Die vorige Version läuft wieder. Die neue Version wurde nicht installiert, weil ein Neustart dazwischenkam."
            } else if recovery.changed {
                "Die vorige Version läuft wieder. Die neue Version wurde nicht installiert, weil sie nicht richtig gestartet ist."
            } else {
                "Die vorige Version läuft wieder. Die neue Version wurde nicht installiert, weil die Sicherung davor nicht gelungen ist. Meist fehlt Speicherplatz auf dem Server: Platz schaffen und noch einmal installieren."
            },
        )
    }

    async fn check_restore(&self, recovery: &Recovery) -> Result<bool> {
        let snapshot = recovery
            .snapshot
            .as_deref()
            .filter(|id| validate_id(id).is_ok())
            .context(UNREADABLE)?;
        // Asked before anything is deleted: a backup that cannot be read must not cost the data that is there.
        // The restore that this one repeats may have been cut off itself, hence `unlock` first.
        for question in [&["unlock", "--remove-all"][..], &["check", "--read-data"]] {
            let answer = self.output("restic", question, &[], None).await?;
            // restic 0.19: 10 there is no repository, 12 its key does not fit; `check` says when it is damaged.
            ensure!(
                !matches!(answer.status.code(), Some(10 | 12))
                    && !String::from_utf8_lossy(&answer.stderr)
                        .contains("repository contains errors"),
                UNREADABLE
            );
            ensure!(answer.status.success(), failed("restic"));
        }
        // A missing full ID can yield exit status zero and an empty JSON list.
        let list = self.restic(&["snapshots", "--json", snapshot]).await?;
        let matches: Vec<Value> = serde_json::from_str(&list).context(UNREADABLE)?;
        Ok(matches.len() == 1 && matches[0]["id"] == snapshot)
    }

    /// Brings the data folder back from the backup of this switch.
    async fn restore_files(&self, recovery: &Recovery) -> Result<()> {
        let snapshot = recovery.snapshot.as_deref().context(UNREADABLE)?;
        root_metadata(&self.root)?;
        let folders = vec!["app", "db", "keys", "backups", "caddy-data", "caddy-config"];
        // The Proton services ran under the version that failed, whether or not their images changed.
        self.quarantine_bridges(snapshot)?;
        // The fetched engine is in no backup: it steps aside while the data folder is brought back, so that the
        // way back does not wait for a download. Where this fails, the servers load it again.
        let (engine, aside) = (self.root.join(ENGINE), self.home.join("engine.aside"));
        if !aside.exists() {
            let _ = fs::rename(&engine, &aside);
        }
        for name in folders {
            let path = self.root.join(name);
            match fs::symlink_metadata(&path) {
                Ok(metadata) => {
                    ensure!(
                        metadata.is_dir() && !metadata.file_type().is_symlink(),
                        "Ungültiges Wiederherstellungsziel."
                    );
                    fs::remove_dir_all(path)?;
                }
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => (),
                Err(error) => return Err(error.into()),
            }
        }
        self.restore_verified(snapshot, &self.root).await?;
        let _ = fs::rename(&aside, &engine);
        Ok(())
    }

    pub async fn rollback(&self, sequence: u64) -> Result<()> {
        self.exclusive("rollback", self.return_to(sequence)).await
    }

    async fn return_to(&self, sequence: u64) -> Result<()> {
        let s = self.state.lock().unwrap().clone();
        let (current, previous) = s
            .current
            .as_ref()
            .zip(s.previous.as_ref())
            .context("Keine geprüfte vorige Version vorhanden.")?;
        ensure!(
            previous.sequence == sequence,
            "Die vorherige Version hat sich geändert. Bitte erneut prüfen."
        );
        ensure!(
            current.schema == previous.schema
                && current.images.get("db") == previous.images.get("db"),
            "Die vorige Version kann die heutigen Daten nicht lesen. Dafür ist eine Wiederherstellung aus der Sicherung nötig."
        );
        if let Some(why) = self
            .switch_release(previous.clone(), Some(current.sequence))
            .await?
        {
            // Put off: nothing went back, which must not read as if it had.
            bail!(why);
        }
        self.phase("complete", "Die vorige Version läuft mit den heutigen Daten. Die verlassene Version wird nicht von selbst noch einmal installiert.")
    }
}

#[derive(Default)]
struct Prepared {
    settings: String,
    before_settings: String,
    before: Images,
    proton: bool,
    swaps: Vec<Swap>,
    booking: String,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn remote_stays_on_when_the_way_back_fails() {
        let rt = crate::remote_tests::connected("remote-kept").await;
        // The version gone back to has no such page, and then its gateway does not answer.
        for mark in ["previous", "broken"] {
            fs::write(rt.root.join(mark), "").unwrap();
        }
        assert!(rt.validate(false, false).await.is_err());
        let state = fs::read(rt.home.join("remote/tailscale.json")).unwrap();
        assert_eq!(
            serde_json::from_slice::<Value>(&state).unwrap()["state"],
            "online"
        );
        assert!(
            !fs::read_to_string(rt.root.join("calls"))
                .unwrap()
                .contains("rm -f")
        );
        rt.remote.lock().unwrap().values().for_each(|j| j.abort());
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn remote_rollback_closes_both_pairs_only_when_the_page_is_missing() {
        let rt = crate::remote_tests::connected("remote-return").await;
        let action=serde_json::from_value(json!({"action":"remote","request":{"op":"enable","provider":"netbird","revision":0,"key":"test"}})).unwrap();
        assert_eq!(crate::answer(&rt, action).await["ok"], true);
        let dirs = ["netbird", "tailscale"];
        let status = |id: &str| {
            serde_json::from_slice::<Value>(
                &fs::read(rt.home.join(format!("remote/{id}.json"))).unwrap(),
            )
            .unwrap()
        };
        tokio::time::timeout(rt.minute * 4, async {
            while status("netbird")["state"] != "online" {
                tokio::time::sleep(rt.tick).await;
            }
        })
        .await
        .unwrap();
        for id in dirs {
            fs::write(
                rt.home.join(format!("remote/{id}/identity/device")),
                "saved",
            )
            .unwrap();
        }
        rt.validate(false, false).await.unwrap();
        for id in dirs {
            assert_eq!(status(id)["state"], "online");
        }
        fs::write(rt.root.join("previous"), "").unwrap();
        rt.validate(false, false).await.unwrap();
        for id in dirs {
            let row = status(id);
            assert_eq!(row["state"], "off");
            assert_eq!(row["retained"], true);
            assert!(
                rt.home
                    .join(format!("remote/{id}/identity/device"))
                    .exists()
            );
        }
        assert!(rt.remote.lock().unwrap().is_empty());
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn failed_commands_keep_private_redacted_diagnostics() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root =
            std::env::temp_dir().join(format!("lumen-update-diagnostic-{}", std::process::id()));
        fs::create_dir_all(root.join("updater")).unwrap();
        fs::write(root.join(".lumen-install.json"), serde_json::to_vec(&json!({
            "format":1,"host_dir":root,"name":"synthetic","secrets":{"password":"private-password"}
        })).unwrap()).unwrap();
        fs::write(
            root.join("updater/config.json"),
            serde_json::to_vec(&Config {
                channel: "https://example.test/release.json".into(),
                registry: "example.test/lumen".into(),
                username: Some("user".into()),
                token: Some("private-token".into()),
                public_key: BASE64_STANDARD.encode([0; 32]),
            })
            .unwrap(),
        )
        .unwrap();
        let runtime = Runtime::open(root.clone()).unwrap();
        let error = runtime.command("/bin/sh", &["-c", "echo 'private-token private-password dXNlcjpwcml2YXRlLXRva2Vu useful-error' >&2; exit 7"]).await.unwrap_err();
        assert!(!error.to_string().contains("useful-error"));
        let path = root.join("updater/diagnostic.json");
        let diagnostic = fs::read_to_string(&path).unwrap();
        assert!(diagnostic.contains("useful-error"));
        for secret in [
            "private-token",
            "private-password",
            "dXNlcjpwcml2YXRlLXRva2Vu",
        ] {
            assert!(!diagnostic.contains(secret));
        }
        assert_eq!(
            fs::metadata(path).unwrap().permissions().mode() & 0o777,
            0o600
        );
        runtime.phase("opening", "").unwrap();
        runtime
            .recovery_failure(&anyhow::anyhow!("synthetic failure"))
            .unwrap();
        assert_eq!(runtime.state.lock().unwrap().phase, "opening");
        fs::remove_dir_all(root).unwrap();
    }

    #[tokio::test]
    async fn a_program_that_hangs_is_stopped_after_its_time() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root = std::env::temp_dir().join(format!("lumen-update-hang-{}", std::process::id()));
        fs::create_dir_all(root.join("updater")).unwrap();
        fs::create_dir_all(root.join("bin")).unwrap();
        fs::write(
            root.join(".lumen-install.json"),
            serde_json::to_vec(&json!({"format":1,"host_dir":root,"name":"synthetic"})).unwrap(),
        )
        .unwrap();
        let config = json!({"channel": "", "registry": "example.test/lumen", "public_key": ""});
        fs::write(root.join("updater/config.json"), config.to_string()).unwrap();
        fs::write(root.join("bin/docker"), "#!/bin/sh\nexec sleep 60\n").unwrap();
        fs::set_permissions(root.join("bin/docker"), fs::Permissions::from_mode(0o755)).unwrap();
        let mut runtime = Runtime::open(root.clone()).unwrap();
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        runtime.minute = Duration::from_millis(20);
        let answer = tokio::time::timeout(Duration::from_secs(10), runtime.docker(&["ps"]))
            .await
            .expect("the call ends by itself");
        assert!(answer.is_err());
        let diagnosis = fs::read_to_string(root.join("updater/diagnostic.json")).unwrap();
        assert!(diagnosis.contains("keine Antwort"), "{diagnosis}");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn what_loads_or_saves_data_gets_its_time() {
        let day = 24 * 60;
        for args in [&["backup"][..], &["check", "--read-data"], &["restore"]] {
            assert!(minutes("restic", args) >= day, "{args:?}");
        }
        assert!(minutes("docker", &["pull", "image"]) >= 6 * 60);
        for args in [
            &["compose", "-f", "x", "up", "-d"][..],
            &["compose", "stop", "--timeout", "-1"],
        ] {
            assert!(minutes("docker", args) >= 60, "{args:?}");
        }
        // Questions and small steps end within the hour.
        for args in [
            &["ps"][..],
            &["inspect", "x"],
            &["compose", "exec", "-T", "api", "active"],
        ] {
            assert!(minutes("docker", args) < 60, "{args:?}");
        }
        assert!(minutes("restic", &["unlock"]) < 60);
    }

    /// A power cut leaves restic's lock, or half an `init`, behind. The next backup has to work all the same. The
    /// stand-in behaves like restic 0.19: `check` refuses while a lock is there, `init` refuses where keys are.
    #[tokio::test]
    async fn a_backup_works_after_a_power_cut_left_a_lock_or_half_a_repository() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root = std::env::temp_dir().join(format!("lumen-update-lock-{}", std::process::id()));
        let repository = root.join("updater/backups");
        fs::create_dir_all(repository.join("keys")).unwrap();
        fs::create_dir_all(root.join("bin")).unwrap();
        fs::write(
            root.join(".lumen-install.json"),
            serde_json::to_vec(&json!({"format":1,"host_dir":root,"name":"synthetic"})).unwrap(),
        )
        .unwrap();
        fs::write(
            root.join("updater/config.json"),
            serde_json::to_vec(&Config {
                channel: "https://example.test/release.json".into(),
                registry: "example.test/lumen".into(),
                username: None,
                token: None,
                public_key: String::new(),
            })
            .unwrap(),
        )
        .unwrap();
        let restic = r#"#!/bin/sh
case "$1" in
init) [ ! -e REPO/keys ] || exit 1; mkdir -p REPO/keys; : > REPO/config;;
unlock) rm -f REPO/lock;;
check) [ ! -e REPO/lock ] || exit 11;;
backup) echo '{"snapshot_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}';;
esac
"#
        .replace("REPO", repository.to_str().unwrap());
        fs::write(root.join("bin/restic"), restic).unwrap();
        fs::set_permissions(root.join("bin/restic"), fs::Permissions::from_mode(0o755)).unwrap();
        let mut runtime = Runtime::open(root.clone()).unwrap();
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        // Half an `init`: keys, no config.
        assert_eq!(runtime.backup().await.unwrap(), "a".repeat(64));
        // A lock left behind.
        fs::write(repository.join("lock"), "").unwrap();
        assert_eq!(runtime.backup().await.unwrap(), "a".repeat(64));
        // What was there is moved aside, not deleted.
        assert!(fs::read_dir(root.join("updater")).unwrap().any(|entry| {
            let name = entry.unwrap().file_name();
            name.to_string_lossy().starts_with("backups.unfinished-")
        }));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn the_operators_compose_file_is_loaded_like_the_launcher_loads_it() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root =
            std::env::temp_dir().join(format!("lumen-update-override-{}", std::process::id()));
        fs::create_dir_all(root.join("updater")).unwrap();
        fs::write(
            root.join(".lumen-install.json"),
            serde_json::to_vec(&json!({"format":1,"host_dir":root,"name":"synthetic"})).unwrap(),
        )
        .unwrap();
        fs::write(
            root.join("updater/config.json"),
            serde_json::to_vec(&Config {
                channel: "https://example.test/release.json".into(),
                registry: "example.test/lumen".into(),
                username: None,
                token: None,
                public_key: BASE64_STANDARD.encode([0; 32]),
            })
            .unwrap(),
        )
        .unwrap();
        let runtime = Runtime::open(root.clone()).unwrap();
        let settings = root.join("compose.yaml");
        let files = |command: Vec<String>| {
            command
                .windows(2)
                .filter(|pair| pair[0] == "-f")
                .map(|pair| pair[1].clone())
                .collect::<Vec<_>>()
        };
        assert_eq!(
            files(runtime.compose_command(&root, &["config"]).unwrap()),
            [settings.to_str().unwrap()]
        );
        let own = root.join("compose.override.yaml");
        fs::write(&own, "services: {}\n").unwrap();
        let command = runtime.compose_command(&root, &["up", "-d"]).unwrap();
        // The operator's file comes after the version's, so it adds to it; the subcommand stays last.
        assert_eq!(
            files(command.clone()),
            [settings.to_str().unwrap(), own.to_str().unwrap()]
        );
        assert_eq!(command[command.len() - 2..], ["up", "-d"]);
        // Same rule as the launcher: a link or a folder is not an operator's file.
        fs::remove_file(&own).unwrap();
        std::os::unix::fs::symlink(root.join(".lumen-install.json"), &own).unwrap();
        assert!(runtime.compose_command(&root, &["config"]).is_err());
        fs::remove_file(&own).unwrap();
        fs::create_dir(&own).unwrap();
        assert!(runtime.compose_command(&root, &["config"]).is_err());
        fs::remove_dir_all(root).unwrap();
    }

    #[tokio::test]
    async fn manual_source_build_cannot_keep_a_false_release_claim_or_auto_policy() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root = std::env::temp_dir().join(format!("lumen-update-drift-{}", std::process::id()));
        fs::create_dir_all(root.join("updater")).unwrap();
        fs::write(
            root.join(".lumen-install.json"),
            serde_json::to_vec(&json!({"format":1,"host_dir":root,"name":"synthetic"})).unwrap(),
        )
        .unwrap();
        let config = Config {
            channel: "https://example.test/release.json".into(),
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
        let mut images: Images = ROLES
            .into_iter()
            .map(|name| (name.into(), "example.test/lumen/image:source".into()))
            .collect();
        write_images(&root.join("images.env"), &images).unwrap();
        let release = Release {
            bridges: None,
            format: 2,
            sequence: 7,
            version: "7".into(),
            revision: "a".repeat(40),
            expires: Utc::now().timestamp() + 3600,
            schema: 1,
            notes: String::new(),
            images: images.clone(),
        };
        let state = State {
            current: Some(release),
            highest_sequence: 7,
            mode: Mode::Automatic,
            ..State::default()
        };
        fs::write(
            root.join("updater/state.json"),
            serde_json::to_vec(&state).unwrap(),
        )
        .unwrap();
        let runtime = Runtime::open(root.clone()).unwrap();
        runtime.reconcile_images(None, None).unwrap();
        assert!(runtime.state.lock().unwrap().current.is_some());
        images.insert("api".into(), "example.test/lumen/image:manual".into());
        write_images(&root.join("images.env"), &images).unwrap();
        // Also where an opening did not succeed: this is how a person ends it, and with it the renewal that was to follow.
        runtime
            .change(|s| {
                s.phase = "opening_failed".into();
                s.renewal = Some("example.test/lumen/updater:new".into());
                // An offer that was already loaded belongs to what was installed then.
                s.downloaded = Some(8);
            })
            .unwrap();
        runtime.reconcile_images(None, None).unwrap();
        let state = runtime.state.lock().unwrap().clone();
        assert_eq!(state.phase, "manual_change");
        assert!(state.current.is_none() && state.renewal.is_none() && state.downloaded.is_none());
        assert_eq!(state.mode, Mode::Notify);
        assert_eq!(state.highest_sequence, 7);
        assert_eq!(read_images(&root.join("images.env")).unwrap(), images);
        fs::remove_dir_all(root).unwrap();
    }

    #[tokio::test]
    async fn the_package_names_the_installed_release_only_for_its_own_images() {
        use ring::signature::{Ed25519KeyPair, KeyPair};
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root =
            std::env::temp_dir().join(format!("lumen-update-identity-{}", std::process::id()));
        fs::create_dir_all(root.join("updater")).unwrap();
        fs::write(
            root.join(".lumen-install.json"),
            serde_json::to_vec(&json!({"format":1,"host_dir":root,"name":"synthetic"})).unwrap(),
        )
        .unwrap();
        let random = SystemRandom::new();
        let key =
            Ed25519KeyPair::from_pkcs8(Ed25519KeyPair::generate_pkcs8(&random).unwrap().as_ref())
                .unwrap();
        let config = Config {
            channel: "https://example.test/release.json".into(),
            registry: "example.test/lumen".into(),
            username: None,
            token: None,
            public_key: BASE64_STANDARD.encode(key.public_key().as_ref()),
        };
        fs::write(
            root.join("updater/config.json"),
            serde_json::to_vec(&config).unwrap(),
        )
        .unwrap();
        let mut images: Images = ROLES
            .into_iter()
            .map(|name| {
                (
                    name.into(),
                    format!("example.test/lumen/{name}@sha256:{}", "b".repeat(64)),
                )
            })
            .collect();
        // Long expired as an offer; it is what the package installed.
        let release = Release {
            bridges: None,
            format: 2,
            sequence: 3,
            version: "3".into(),
            revision: "a".repeat(40),
            expires: 1,
            schema: 1,
            notes: String::new(),
            images: images.clone(),
        };
        let bytes = serde_json::to_vec(&release).unwrap();
        let envelope = Envelope {
            payload: BASE64_STANDARD.encode(&bytes),
            signature: BASE64_STANDARD.encode(key.sign(&bytes).as_ref()),
        };
        fs::write(
            root.join("installed-release.json"),
            serde_json::to_vec(&envelope).unwrap(),
        )
        .unwrap();
        let mut runtime = Runtime::open(root.clone()).unwrap();

        images.insert("api".into(), "example.test/lumen/api:source".into());
        write_images(&root.join("images.env"), &images).unwrap();
        runtime.reconcile_images(None, None).unwrap();
        assert!(runtime.state.lock().unwrap().current.is_none());

        // What a self-built installation runs is not known: nothing that could be older is offered.
        let mut newer = Release {
            sequence: 4,
            expires: 4_000_000_000,
            ..release.clone()
        };
        newer.images.insert(
            "web".into(),
            format!("example.test/lumen/web@sha256:{}", "c".repeat(64)),
        );
        let bytes = serde_json::to_vec(&newer).unwrap();
        let candidate = Envelope {
            payload: BASE64_STANDARD.encode(&bytes),
            signature: BASE64_STANDARD.encode(key.sign(&bytes).as_ref()),
        };
        runtime
            .change(|s| {
                s.candidate = Some(candidate);
                s.downloaded = Some(4);
                s.phase = "downloaded".into();
            })
            .unwrap();
        let status = runtime.status();
        assert_eq!(status["candidate"], Value::Null);
        assert_eq!(status["offer"], Value::Null);
        assert_eq!(status["invalid"], false);
        assert_eq!(status["withheld"], 4);
        assert_eq!(status["phase"], "failed");
        assert_eq!(status["reason"]["de"], UNKNOWN);
        // The signed text of what runs makes it known again.
        write_images(&root.join("images.env"), &newer.images).unwrap();
        runtime.reconcile_images(None, None).unwrap();
        assert_eq!(runtime.status()["current"]["sequence"], 4);
        let offered = runtime.state.lock().unwrap().candidate.clone();
        runtime.change(|s| s.candidate = None).unwrap();
        assert!(
            runtime.proof().is_ok(),
            "a channel change must not lose the running signature"
        );
        runtime.change(|s| s.candidate = offered).unwrap();
        assert_eq!(runtime.status()["candidate"]["sequence"], 4);
        runtime.change(|s| *s = State::default()).unwrap();

        write_images(&root.join("images.env"), &release.images).unwrap();
        runtime.reconcile_images(None, None).unwrap();
        let state = runtime.state.lock().unwrap().clone();
        assert_eq!(state.current, Some(release.clone()));
        assert_eq!(state.highest_sequence, 3);

        // After a new installation the service first downloads the meeting service. Its Docker never answers that, and
        // the status names the installed version all the same.
        runtime.state.lock().unwrap().current = None;
        fs::write(root.join("compose.yaml"), "services:\n  lumen-meet:\n").unwrap();
        fs::create_dir_all(root.join("updater-api")).unwrap();
        fs::write(root.join("updater-api/operation.lock"), "").unwrap();
        fs::create_dir_all(root.join("bin")).unwrap();
        fs::write(
            root.join("bin/docker"),
            format!(
                "#!/bin/sh\ncase \"$*\" in *\"config --format json\") echo '{{\"services\":{{}}}}';; *) touch {}/asked; exec sleep 60;; esac\n",
                root.display()
            ),
        )
        .unwrap();
        fs::set_permissions(root.join("bin/docker"), fs::Permissions::from_mode(0o755)).unwrap();
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        let runtime = Arc::new(runtime);
        let service = tokio::spawn(crate::scheduled(runtime.clone()));
        tokio::time::timeout(Duration::from_secs(10), async {
            while !root.join("asked").exists() {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("the meeting service is looked after");
        assert_eq!(runtime.state.lock().unwrap().current, Some(release));
        service.abort();
        let _ = service.await;
        fs::remove_dir_all(root).unwrap();
    }

    #[tokio::test]
    async fn a_download_that_breaks_off_is_tried_again_and_a_lasting_fault_ends_it() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root = std::env::temp_dir().join(format!("lumen-update-pull-{}", std::process::id()));
        fs::create_dir_all(root.join("updater")).unwrap();
        fs::create_dir_all(root.join("bin")).unwrap();
        fs::write(
            root.join(".lumen-install.json"),
            serde_json::to_vec(&json!({"format":1,"host_dir":root,"name":"synthetic"})).unwrap(),
        )
        .unwrap();
        let config = Config {
            channel: "https://example.test/release.json".into(),
            registry: "example.test/lumen".into(),
            username: None,
            token: None,
            public_key: String::new(),
        };
        fs::write(
            root.join("updater/config.json"),
            serde_json::to_vec(&config).unwrap(),
        )
        .unwrap();
        // It fails as often as the file `broken` has lines.
        let docker = "#!/bin/sh\necho \"$*\" >> ROOT/calls\n[ \"$(wc -l < ROOT/calls)\" -gt \"$(wc -l < ROOT/broken)\" ]\n"
            .replace("ROOT", root.to_str().unwrap());
        fs::write(root.join("bin/docker"), docker).unwrap();
        fs::set_permissions(root.join("bin/docker"), fs::Permissions::from_mode(0o755)).unwrap();
        let mut runtime = Runtime::open(root.clone()).unwrap();
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        runtime.tick = Duration::from_millis(1);
        for (broken, attempts, loaded) in [(0, 1, true), (2, 3, true), (9, 3, false)] {
            fs::write(root.join("broken"), "\n".repeat(broken)).unwrap();
            let _ = fs::remove_file(root.join("calls"));
            assert_eq!(runtime.pull("example.test/image").await.is_ok(), loaded);
            assert_eq!(
                fs::read_to_string(root.join("calls")).unwrap(),
                "pull example.test/image\n".repeat(attempts)
            );
        }
        fs::remove_dir_all(root).unwrap();
    }

    /// The room a new version needs is what its missing layers come to on this disk; only a sure answer holds a
    /// download back.
    #[tokio::test]
    async fn a_download_that_will_not_fit_says_how_much_is_missing_before_it_starts() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root = std::env::temp_dir().join(format!("lumen-download-room-{}", std::process::id()));
        for folder in ["updater", "bin", "manifest", "app/code-runtime"] {
            fs::create_dir_all(root.join(folder)).unwrap();
        }
        let write = |name: &str, text: &str| fs::write(root.join(name), text).unwrap();
        write(
            ".lumen-install.json",
            &json!({"format":1,"host_dir":root,"name":"synthetic"}).to_string(),
        );
        write(
            "updater/config.json",
            &serde_json::to_string(&Config {
                channel: "https://example.test/release.json".into(),
                registry: "example.test/lumen".into(),
                username: None,
                token: None,
                public_key: String::new(),
            })
            .unwrap(),
        );
        let image = |role: &str, digest: char| {
            format!(
                "example.test/lumen/{role}@sha256:{}",
                digest.to_string().repeat(64)
            )
        };
        // What runs: five images of 600 MB on this disk each, packed 200 MB, 100 MB of which is a base all share.
        let layers = |own: &str, size: u64| {
            json!({"layers":[{"digest":"sha256:base","size":100_000_000},{"digest":own,"size":size}]})
                .to_string()
        };
        for role in ["api", "web", "code_runtime", "rest"] {
            write(
                &format!("manifest/{role}-b"),
                &layers(&format!("sha256:{role}"), 100_000_000),
            );
        }
        // The database image is one for several processors.
        write(
            "manifest/db-b",
            &json!({"manifests":[
                {"digest":"sha256:arm","platform":{"os":"linux","architecture":"arm64"}},
                {"digest":format!("sha256:{}", "e".repeat(64)),"platform":{"os":"linux","architecture":"amd64"}}]})
            .to_string(),
        );
        write("manifest/db-e", &layers("sha256:db", 100_000_000));
        // New in the coming version: 1 GB each for two images, so 6 GB on this disk.
        for role in ["api", "web"] {
            write(
                &format!("manifest/{role}-c"),
                &layers(&format!("sha256:new-{role}"), 1_000_000_000),
            );
        }
        let docker = r#"#!/bin/sh
printf '%s\n' "$*" >> ROOT/calls
of() { role=${1%%@*}; role=${role##*/}; digest=${1##*sha256:}; echo "$role-$(printf %.1s "$digest")"; }
case "$*" in
 "image inspect --format "*) case "$5" in */rest@*) cat ROOT/size;; *) echo 600000000;; esac;;
 "image inspect "*) case "$3" in *@sha256:c*) exit 1;; esac;;
 "manifest inspect "*) cat "ROOT/manifest/$(of "$3")";;
 "run --rm --pull=never "*) test -s ROOT/free || exit 1; printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\noverlay 100000000 1 %s 1%% /\n' "$(cat ROOT/free)";;
 "info --format "*) echo '/var/lib/docker [["driver-type","io.containerd.snapshotter.v1"]]';;
esac
"#;
        write(
            "bin/docker",
            &docker.replace("ROOT", root.to_str().unwrap()),
        );
        fs::set_permissions(root.join("bin/docker"), fs::Permissions::from_mode(0o755)).unwrap();
        write("size", "600000000");
        let running: Images = ROLES.map(|role| (role.to_owned(), image(role, 'b'))).into();
        write_images(&root.join("images.env"), &running).unwrap();
        let mut runtime = Runtime::open(root.clone()).unwrap();
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        runtime.tick = Duration::from_millis(1);
        let mut images = running.clone();
        images.insert("api".into(), image("api", 'c'));
        images.insert("web".into(), image("web", 'c'));
        let coming = Release {
            bridges: None,
            format: 2,
            sequence: 4,
            version: "4".into(),
            revision: "a".repeat(40),
            expires: 4_000_000_000,
            schema: 1,
            notes: String::new(),
            images,
        };
        let pulled = || {
            let calls = fs::read_to_string(root.join("calls")).unwrap();
            fs::remove_file(root.join("calls")).unwrap();
            calls.lines().any(|call| call.starts_with("pull "))
        };
        // 1 GiB free of the 6 GB needed: 5 GB are missing, and nothing is loaded.
        write("free", "1048576");
        let error = runtime.load(&coming).await.unwrap_err();
        let said = error.to_string();
        assert_eq!(
            said,
            "Für das Update fehlen noch etwa 5 GB Speicherplatz auf der Festplatte mit /var/lib/containerd. Gib dort Platz frei und versuche es noch einmal."
        );
        assert!(!pulled());
        // It is the sentence of the updates page, not one that stays on the server.
        crate::failure(&runtime, error).await;
        assert_eq!(runtime.status()["reason"]["de"], said);
        fs::write(root.join("calls"), "").unwrap();
        // Enough, and whatever cannot be found out: the download runs.
        write("free", "5859375");
        runtime.load(&coming).await.unwrap();
        assert!(pulled());
        write("free", "");
        runtime.load(&coming).await.unwrap();
        assert!(pulled());
        write("free", "1");
        // Nor where the layers or the size of an image that runs cannot be had: what of it is not loaded again is open.
        fs::remove_file(root.join("manifest/rest-b")).unwrap();
        runtime.load(&coming).await.unwrap();
        assert!(pulled());
        write("manifest/rest-b", &layers("sha256:rest", 100_000_000));
        write("size", "");
        runtime.load(&coming).await.unwrap();
        assert!(pulled());
        write("size", "600000000");
        fs::remove_file(root.join("manifest/web-c")).unwrap();
        runtime.load(&coming).await.unwrap();
        assert!(pulled());
        // A server without Internet that was handed its images asks no registry.
        runtime
            .load(&Release {
                images: running,
                ..coming
            })
            .await
            .unwrap();
        assert!(
            !fs::read_to_string(root.join("calls"))
                .unwrap()
                .contains("manifest")
        );
        fs::remove_dir_all(root).unwrap();
    }

    /// Update, way back and recovery against a stand-in `docker` and `restic`: each version brings its settings, the
    /// operator's two files stay as they are, and a version that cannot be used changes nothing.
    #[tokio::test]
    async fn a_release_brings_its_settings_and_takes_them_back() {
        exercise_release(false, false).await;
    }
    #[tokio::test]
    async fn bridge_upgrade_restore_and_return() {
        exercise_release(true, false).await;
    }
    /// Versions name the Proton services from the second on; this server has none of them.
    #[tokio::test]
    async fn a_server_without_proton_services_takes_the_versions_that_name_them() {
        exercise_release(false, true).await;
    }
    /// Proton services set up by hand, before any installed version named them.
    #[tokio::test]
    async fn the_first_version_that_names_proton_services_names_the_running_ones() {
        exercise_release(true, true).await;
    }
    /// `paired`: this server has Proton services. `gains`: versions name them from the second on; without it `paired`
    /// says whether every version does.
    async fn exercise_release(paired: bool, gains: bool) {
        use ring::signature::{Ed25519KeyPair, KeyPair};
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root = std::env::temp_dir().join(format!(
            "lumen-update-settings-{paired}-{gains}-{}",
            std::process::id()
        ));
        for folder in [
            "updater",
            "updater-api",
            "bin",
            "in-image",
            "app/code-runtime",
        ] {
            fs::create_dir_all(root.join(folder)).unwrap();
        }
        let write = |name: &str, text: &str| fs::write(root.join(name), text).unwrap();
        let read = |name: &str| fs::read_to_string(root.join(name)).unwrap();
        let docker = r#"#!/bin/sh
printf '%s\n' "$*" >> ROOT/calls
for a; do case "$a" in */.env|*/images.env) . "$a";; esac; done
case "$*" in
 *"config --format json")
   test -d ROOT/bridges/mail || { echo '{"services":{}}'; exit 0; }
   echo "{\"services\":{\"mail\":{\"image\":\"$LUMEN_PROTON_MAIL_IMAGE\",\"labels\":{\"org.lumen.bridge\":\"proton_mail\"},\"volumes\":[{\"type\":\"bind\",\"source\":\"ROOT/bridges/mail\"}],\"healthcheck\":{\"test\":[\"CMD\",\"ok\"]}},\"dav\":{\"image\":\"$LUMEN_PROTON_DAV_IMAGE\",\"labels\":{\"org.lumen.bridge\":\"proton_dav\"},\"volumes\":[{\"type\":\"bind\",\"source\":\"ROOT/bridges/dav\"}],\"healthcheck\":{\"test\":[\"CMD\",\"ok\"]}}}}";;
 *"update-probe bridges") exit 1;;
 *"/bin/cat"*) for a; do case "$a" in *@sha256:*) digest=${a##*:};; esac; done; exec cat "ROOT/in-image/$digest";;
 "ps "*) echo c1;;
 inspect*working_dir*) echo ROOT;;
 inspect*) exit 1;;
 *"config --quiet"*) ! grep -q UNUSABLE ROOT/updater/next/compose.yaml;;
 *"config --services"*) printf 'db\napi\nweb\nworker\nextra\n'; test ! -d ROOT/bridges/mail || printf 'mail\ndav\n';;
 *"update-probe protocol"*) echo 1;;
 *"update-probe active"*) if test -f ROOT/activity; then cat ROOT/activity; else echo 0; fi;;
 *" down "*) cp ROOT/compose.yaml ROOT/at-down; test ! -e ROOT/down-fails || { echo second-cause >&2; exit 1; };;
 *" logs "*) printf '%s\n' 'a line of another program' 'Lumen-Update-Reason: {"de":"Nur deutsch."}' 'Lumen-Update-Reason: {"de":"Aus dem Protokoll.","en":"From the log."}' 'Lumen-Update-Reason: {"de":"Später.","en":"Later."}';;
 *" up "*)
   if test -f ROOT/updater/offline; then case "$*" in *" up -d --wait "*) case "$*" in *" mail"*|*" dav"*|*--remove-orphans|*"--wait-timeout "[0-9][0-9][0-9]) exit 1;; esac;; esac; fi
   ! grep -q BROKEN ROOT/compose.yaml || { test ! -d ROOT/bridges/mail || touch ROOT/bridges/mail/introduced; echo first-cause >&2; exit 1; };;
 *" engine-fetch") if test -f ROOT/engine-says; then cat ROOT/engine-says; fi;;
esac
"#;
        let restic = r#"#!/bin/sh
case "$1" in
 backup) echo "$*" > ROOT/backup-args; test ! -e ROOT/no-backup || exit 1; if test -d ROOT/bridges; then rm -rf ROOT/updater/bridges; cp -r ROOT/bridges ROOT/updater/; fi; cp ROOT/compose.yaml ROOT/images.env ROOT/updater/; printf '{"snapshot_id":"%064d"}\n' 1;;
 snapshots) printf '[{"id":"%s"}]\n' "$3";;
 restore) if test -e ROOT/restore-fails; then rm ROOT/restore-fails; if test -d ROOT/updater/bridges; then mkdir -p ROOT/bridges/mail; touch ROOT/bridges/mail/partial; fi; exit 1; fi; mkdir -p ROOT/app/code-runtime; if test -d ROOT/updater/bridges; then cp -r ROOT/updater/bridges ROOT/; fi; cp ROOT/updater/compose.yaml ROOT/updater/images.env ROOT/;;
esac
"#;
        for (name, script) in [("bin/docker", docker), ("bin/restic", restic)] {
            write(name, &script.replace("ROOT", root.to_str().unwrap()));
            fs::set_permissions(root.join(name), fs::Permissions::from_mode(0o755)).unwrap();
        }
        if paired {
            for name in ["mail", "dav"] {
                fs::create_dir_all(root.join("bridges").join(name)).unwrap();
            }
            write("bridges/mail/initial", "one");
            if let Some(path) = std::env::var_os("LUMEN_TEST_RESTIC") {
                write("updater/backup.key", "isolated-test-key");
                fs::copy(path, root.join("bin/restic")).unwrap();
            }
        }
        let key = Ed25519KeyPair::from_pkcs8(
            Ed25519KeyPair::generate_pkcs8(&SystemRandom::new())
                .unwrap()
                .as_ref(),
        )
        .unwrap();
        let sign = |release: Release| {
            let bytes = serde_json::to_vec(&release).unwrap();
            let envelope = Envelope {
                payload: BASE64_STANDARD.encode(&bytes),
                signature: BASE64_STANDARD.encode(key.sign(&bytes).as_ref()),
            };
            (release, envelope)
        };
        // Release `n` is built from images with the digest `n`; its API image holds `settings`. From 5 on a release
        // also names an update service.
        let release = |n: u64, settings: &str| {
            let digest = n.to_string().repeat(64);
            write(&format!("in-image/{digest}"), settings);
            let named = if gains { n > 1 } else { paired };
            let release = Release {
                bridges: named.then(||serde_json::from_value(json!({
                "proton_mail":{"version":n.to_string(),"storage":if settings=="FORMAT"{2}else{1},"protocol":1},
                "proton_dav":{"version":"1","storage":1,"protocol":1}
            })).unwrap()),
                format: 2,
                sequence: n,
                version: n.to_string(),
                revision: "a".repeat(40),
                expires: Utc::now().timestamp() + 7200,
                schema: 1,
                notes: String::new(),
                // The database image stays the same, as the way back requires.
                images: ROLES
                    .into_iter()
                    .chain(["proton_mail","proton_dav"].into_iter().filter(|_|named))
                    .chain((n >= 5).then_some("updater"))
                    .map(|r| {
                        let digest = if r == "db" {
                            "d".repeat(64)
                        } else {
                            digest.clone()
                        };
                        (r.into(), format!("example.test/lumen/{r}@sha256:{digest}"))
                    })
                    .collect(),
            };
            sign(release)
        };
        let (installed, _) = release(1, "small\n");
        write(
            ".lumen-install.json",
            &json!({"format":1,"host_dir":root,"name":"synthetic"}).to_string(),
        );
        write(".env", "OWN_LINE=1\n");
        write("compose.override.yaml", "own file\n");
        write("compose.yaml", "small\n");
        write_images(&root.join("images.env"), &installed.images).unwrap();
        write(
            "updater/config.json",
            &serde_json::to_string(&Config {
                channel: "https://example.test/release.json".into(),
                registry: "example.test/lumen".into(),
                username: None,
                token: None,
                public_key: BASE64_STANDARD.encode(key.public_key().as_ref()),
            })
            .unwrap(),
        );
        let mut runtime = Runtime::open(root.clone()).unwrap();
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        runtime
            .change(|s| s.current = Some(installed.clone()))
            .unwrap();
        let offer = |(release, envelope): &(Release, Envelope)| {
            runtime
                .change(|s| {
                    s.candidate = Some(envelope.clone());
                    s.downloaded = Some(release.sequence);
                })
                .unwrap();
            fs::write(root.join("calls"), "").unwrap();
        };
        let own_files = || (read(".env"), read("compose.override.yaml"));
        let own = own_files();
        if paired && gains {
            // The services run the images that release 4 names; `.env` says so, no version did yet.
            let running = ["PROTON_MAIL", "PROTON_DAV"].map(|role| {
                let repository = role.to_lowercase();
                let digest = "4".repeat(64);
                format!("LUMEN_{role}_IMAGE=example.test/lumen/{repository}@sha256:{digest}\n")
            });
            write(".env", &format!("OWN_LINE=1\n{}", running.concat()));
            let own = own_files();
            // As the clock does.
            runtime.proton_services().await.unwrap();
            // Another image of a service is refused while everything still runs, with or without a new data format.
            for settings in ["small\n", "FORMAT"] {
                offer(&release(3, settings));
                assert_eq!(runtime.status()["returnable"], false, "{settings}");
                let refused = runtime.install(3).await.unwrap_err();
                let said = refused.downcast_ref::<&str>().copied().unwrap_or_default();
                assert!(
                    said.starts_with("Die laufenden Proton-Dienste nutzen andere Abbilder"),
                    "{settings}: {refused:#}"
                );
                assert!(!read("calls").contains(" stop "));
                assert!(runtime.state.lock().unwrap().recovery.is_none());
            }
            let unwaited = "up -d --wait --wait-timeout 300 db api worker extra\n";
            // A version that names no service goes as before.
            let (mut plain, _) = release(2, "small\n");
            plain.bridges = None;
            plain.images.retain(|role, _| !role.starts_with("proton_"));
            offer(&sign(plain));
            runtime.install(2).await.unwrap();
            assert!(read("calls").contains(unwaited));
            // The first version that names them names what runs; there is no way back to before it.
            offer(&release(4, "small\n"));
            assert_eq!(runtime.status()["returnable"], false);
            runtime.install(4).await.unwrap();
            assert!(read("calls").contains(unwaited));
            assert_eq!(runtime.status()["rollback"], false);
            assert_eq!(own_files(), own);
            fs::remove_dir_all(&root).unwrap();
            return;
        }
        if gains {
            // Automatic installation takes the first version that names Proton like any other, and the next one too.
            let by_itself = async |runtime: &Arc<Runtime>, n: u64, settings: &str| {
                let (_, envelope) = release(n, settings);
                runtime
                    .change(|s| {
                        s.candidate = Some(envelope);
                        s.downloaded = None;
                        s.mode = Mode::Automatic;
                        s.hour = chrono::Timelike::hour(&Utc::now()) as u8;
                        s.attempted_day.clear();
                        s.checked_at = Some(Utc::now().timestamp());
                    })
                    .unwrap();
                let service = tokio::spawn(crate::scheduled(runtime.clone()));
                let done = tokio::time::timeout(Duration::from_secs(20), async {
                    while runtime.status()["current"]["sequence"] != n
                        || runtime.status()["phase"] != "complete"
                    {
                        tokio::time::sleep(Duration::from_millis(10)).await;
                    }
                })
                .await;
                service.abort();
                let _ = service.await;
                assert!(done.is_ok(), "{n}: {}", runtime.status());
            };
            write("updater-api/operation.lock", "");
            let runtime = Arc::new(runtime);
            by_itself(&runtime, 2, "small\n").await;
            // The version before names no Proton service; without one here, the way back to it stays.
            assert_eq!(runtime.status()["rollback"], true);
            runtime.rollback(1).await.unwrap();
            assert_eq!(runtime.status()["current"]["sequence"], 1);
            // A folder left behind is no service: the installed version names none.
            fs::create_dir_all(root.join("bridges/left")).unwrap();
            runtime.proton_services().await.unwrap();
            assert!(!runtime.has_proton());
            fs::remove_dir_all(root.join("bridges")).unwrap();
            by_itself(&runtime, 3, "small\n").await;
            // From a version that names Proton to the next one, still without any service: with no data of theirs, a new
            // data format holds nothing back either.
            by_itself(&runtime, 4, "FORMAT").await;
            assert!(!read("calls").contains("update-probe bridges"));
            fs::remove_dir_all(&root).unwrap();
            return;
        }
        if paired {
            offer(&release(2, "FORMAT"));
            assert_eq!(runtime.status()["bridge_blocked"], true);
            assert!(runtime.status()["offer"].is_null());
            // With the services here, a version without them does not replace one that names them.
            let (mut plain, _) = release(2, "small\n");
            plain.bridges = None;
            plain.images.retain(|role, _| !role.starts_with("proton_"));
            offer(&sign(plain));
            assert_eq!(runtime.status()["bridge_blocked"], true);
            assert!(runtime.status()["offer"].is_null());
            let plan = || {
                let token = runtime.status()["offer"].as_str().unwrap().to_owned();
                runtime.schedule(&token, None).unwrap();
                runtime.state.lock().unwrap().plan.clone().unwrap()
            };
            // No account is connected to the services: the stand-in refuses the sign-in probe every time. A version
            // that does not start is undone all the same, and no time has to be chosen for either.
            offer(&release(2, "BROKEN\n"));
            assert!(runtime.install(2).await.is_err());
            assert!(root.join("bridges/mail/introduced").exists());
            // The way back does not wait for the sign-in either.
            write("updater/offline", "1");
            runtime.recover(true).await.unwrap();
            fs::remove_file(root.join("updater/offline")).unwrap();
            assert!(!root.join("updater-api/maintenance").exists());
            assert!(!root.join("bridges/mail/introduced").exists());
            assert_eq!(read("bridges/mail/initial"), "one");
            assert_eq!(read("compose.yaml"), "small\n");
            offer(&release(3, "good"));
            runtime.install(3).await.unwrap();
            assert_eq!(
                runtime.status()["current"]["bridges"]["proton_mail"]["version"],
                "3"
            );
            // Another image of a service is waited for until it is ready.
            assert!(
                read("calls")
                    .contains("up -d --wait --wait-timeout 300 db api worker extra mail dav\n")
            );
            // No service uses the image of the web probe, so a clean-up removes it: the probe may fetch it again.
            assert!(read("calls").lines().any(
                |line| line.starts_with("run --rm --name ") && line.contains("-update-probe ")
            ));
            write("bridges/dav/after", "two");
            runtime.rollback(1).await.unwrap();
            assert_eq!(read("bridges/dav/after"), "two");
            assert_eq!(runtime.status()["current"]["sequence"], 1);
            assert_eq!(own_files(), own);

            // A version that leaves both Proton images alone asks Proton nothing: not before the switch, not after it,
            // not on the way back. Here no sign-in works and every such question would fail.
            write("updater/offline", "1");
            let keeping = |n, settings| {
                let (mut kept, _) = release(n, settings);
                for role in ["proton_mail", "proton_dav"] {
                    kept.images
                        .insert(role.into(), installed.images[role].clone());
                }
                kept.bridges = installed.bridges.clone();
                sign(kept)
            };
            offer(&keeping(6, "BROKEN\n"));
            let p = plan();
            assert!(runtime.run_plan(&p, p.start).await.is_err());
            // What the version that failed wrote beside a service's data does not stay.
            write("bridges/mail/introduced", "new");
            runtime.recover(false).await.unwrap();
            assert_eq!(runtime.state.lock().unwrap().phase, "recovered");
            assert!(!root.join("bridges/mail/introduced").exists());
            assert_eq!(read("bridges/mail/initial"), "one");
            assert!(!read("calls").contains("update-probe bridges"));
            offer(&keeping(7, "small\n"));
            let p = plan();
            runtime.run_plan(&p, p.start).await.unwrap();
            assert_eq!(runtime.status()["current"]["sequence"], 7);
            assert!(
                read("calls").contains("up -d --wait --wait-timeout 300 db api worker extra\n")
            );
            // They are started all the same.
            assert!(read("calls").contains(" up -d --remove-orphans\n"));
            runtime.rollback(1).await.unwrap();
            assert_eq!(runtime.status()["current"]["sequence"], 1);
            assert!(!read("calls").contains("update-probe bridges"));
            fs::remove_file(root.join("updater/offline")).unwrap();
            fs::remove_dir_all(&root).unwrap();
            return;
        }
        let mut forged = release(2, "small");
        forged.1.signature.clear();
        offer(&forged);
        assert_eq!(runtime.status()["invalid"], true);
        assert!(runtime.status()["offer"].is_null());
        assert!(runtime.schedule("any", None).is_err());
        assert!(runtime.install(2).await.is_err());
        assert!(read("calls").is_empty());

        // Settings that do not fit the operator's files: refused while everything still runs.
        offer(&release(2, "UNUSABLE\n"));
        assert!(runtime.install(2).await.is_err());
        assert!(!read("calls").contains(" stop "));
        assert_eq!(read("compose.yaml"), "small\n");
        assert!(runtime.state.lock().unwrap().recovery.is_none());

        // A failed backup must leave the selected release and user configuration intact.
        offer(&release(2, "small\n"));
        let pin = runtime.status()["offer"].as_str().unwrap().to_owned();
        runtime.schedule(&pin, None).unwrap();
        let plan = runtime.state.lock().unwrap().plan.clone().unwrap();
        write("activity", "0");
        write("no-backup", "");
        assert!(runtime.run_plan(&plan, plan.start).await.is_err());
        fs::remove_file(root.join("no-backup")).unwrap();
        runtime.recover(false).await.unwrap();
        assert_eq!(runtime.status()["held_sequence"], 2);
        assert_eq!(runtime.status()["current"]["sequence"], installed.sequence);
        assert!(runtime.status()["plan"].is_null());
        assert_eq!(
            read_images(&root.join("images.env")).unwrap(),
            installed.images
        );
        assert_eq!(own_files(), own);

        let larger = release(3, "larger\n");
        offer(&larger);
        // Images without the engine: the new version fetches it first, and nothing is switched while it cannot.
        runtime.change(|s| s.downloaded = None).unwrap();
        write("engine-says", "network\n");
        let failed = runtime.download().await.unwrap_err();
        let said = failed.downcast_ref::<&str>().unwrap();
        assert!(
            said.ends_with("Prüfe die Internetverbindung des Servers."),
            "{said}"
        );
        assert!(runtime.state.lock().unwrap().downloaded.is_none());
        assert!(!read("calls").contains(" stop "));
        assert_eq!(read("compose.yaml"), "small\n");
        fs::remove_file(root.join("engine-says")).unwrap();
        runtime.download().await.unwrap();
        assert_eq!(runtime.state.lock().unwrap().downloaded, Some(3));
        let fetched = format!(
            "--mount type=bind,source={}/app/code-runtime/engine,target=/data/code-runtime/engine --entrypoint /usr/local/bin/lumen-backend {} engine-fetch\n",
            root.display(),
            larger.0.images["api"]
        );
        assert!(read("calls").contains(&fetched), "{}", read("calls"));
        assert!(root.join("app/code-runtime/engine").is_dir());
        let pin = runtime.status()["offer"].as_str().unwrap().to_owned();
        assert!(runtime.schedule("stale", None).is_err());
        assert!(runtime.schedule(&pin, Some(1)).is_err());
        write("updater-api/operation.lock", "");
        let record = root.join(format!("updater/server-backup/{}.probe", "a".repeat(64)));
        fs::create_dir_all(record.parent().unwrap()).unwrap();
        fs::write(&record, "invalid").unwrap();
        let accepted = crate::perform(
            &runtime,
            crate::Request::Schedule {
                offer: pin.clone(),
                start: None,
                confirmed: true,
            },
            None,
        )
        .await;
        let p = runtime.state.lock().unwrap().plan.clone().unwrap();
        assert!(accepted.is_ok(), "saved booking reported failure");
        fs::remove_file(record).unwrap();
        assert!(runtime.schedule(&pin, None).is_err());
        assert!(runtime.cancel("old").is_err());
        assert_eq!(
            Runtime::open(root.clone())
                .unwrap()
                .state
                .lock()
                .unwrap()
                .plan,
            Some(p.clone())
        );
        write("activity", "1");
        runtime.run_plan(&p, p.start).await.unwrap();
        assert!(!read("calls").contains(" stop "));
        assert!(!root.join("updater-api/maintenance").exists());
        runtime.run_plan(&p, p.end).await.unwrap();
        assert_eq!(runtime.status()["outcome"], "missed");
        assert_eq!(runtime.status()["reason"]["de"], Reason::busy().de);
        assert!(runtime.status()["plan"].is_null());
        assert!(runtime.schedule(&pin, None).is_err());
        let pin = runtime.status()["offer"].as_str().unwrap().to_owned();
        runtime.schedule(&pin, None).unwrap();
        let p = runtime.state.lock().unwrap().plan.clone().unwrap();
        runtime.cancel(&p.id).unwrap();
        assert_eq!(runtime.status()["outcome"], "cancelled");
        runtime.change(|s| s.mode = Mode::Automatic).unwrap();
        write("activity", "0");
        assert!(runtime.schedule(&pin, None).is_err());
        let pin = runtime.status()["offer"].as_str().unwrap().to_owned();
        runtime.schedule(&pin, None).unwrap();
        let p = runtime.state.lock().unwrap().plan.clone().unwrap();
        runtime.run_plan(&p, p.start).await.unwrap();
        assert!(runtime.status()["plan"].is_null());
        assert_eq!(runtime.status()["outcome"], "complete");
        assert_eq!(runtime.status()["mode"], "download");
        runtime.finish_plan("failed").unwrap();
        assert_eq!(runtime.status()["outcome"], "complete");
        assert!(runtime.run_plan(&p, p.start).await.is_err());
        assert_eq!(read("compose.yaml"), "larger\n");
        assert_eq!(
            read_images(&root.join("images.env")).unwrap(),
            larger.0.images
        );
        let calls = read("calls");
        // The core stops without a deadline, then everything else with its own; before the switch is committed all but
        // the gateway start; then all of them.
        let files = format!(
            "-f {0}/compose.yaml -f {0}/compose.override.yaml",
            root.display()
        );
        let core = calls
            .find(&format!(
                "{files} stop --timeout -1 worker api code-runtime rest db\n"
            ))
            .unwrap();
        assert!(core < calls.find(&format!("{files} stop\n")).unwrap());
        assert!(calls.contains("up -d --wait --wait-timeout 300 db api worker extra\n"));
        assert!(calls.contains("up -d --wait --wait-timeout 180 --remove-orphans\n"));
        assert_eq!(own_files(), own);

        // The way back takes the settings out of the previous version's image.
        fs::write(root.join("calls"), "").unwrap();
        runtime.rollback(1).await.unwrap();
        assert_eq!(read("compose.yaml"), "small\n");
        assert_eq!(
            read_images(&root.join("images.env")).unwrap(),
            installed.images
        );

        // A version that cannot start: its settings are gone again before `down` and stay gone.
        // The fetched engine is in no backup, and the way back keeps it.
        assert!(read("backup-args").contains(&format!(
            "--exclude {}/app/code-runtime/engine",
            root.display()
        )));
        fs::create_dir_all(root.join("app/code-runtime/engine/1")).unwrap();
        write("app/code-runtime/engine/1/opencode", "kept");
        offer(&release(4, "BROKEN\n"));
        assert!(runtime.install(4).await.is_err());
        assert_eq!(read("compose.yaml"), "BROKEN\n");
        // What the new version said of itself, kept before anything removes its containers.
        assert_eq!(runtime.status()["reason"]["en"], "From the log.");
        // A way back that fails on the way does not write over the first cause.
        let diagnosis = || serde_json::from_str::<Value>(&read("updater/diagnostic.json")).unwrap();
        write("down-fails", "");
        assert!(runtime.recover(false).await.is_err());
        fs::remove_file(root.join("down-fails")).unwrap();
        assert_eq!(diagnosis()["detail"], "first-cause\n");
        assert_eq!(diagnosis()["later"]["detail"], "second-cause\n");
        assert!(
            diagnosis()["api"]
                .as_str()
                .unwrap()
                .contains("a line of another program")
        );
        // The stand-in gives every backup the same name: what earlier ways back set aside goes first.
        let set_aside = || {
            fs::read_dir(root.join("updater"))
                .unwrap()
                .map(|entry| entry.unwrap().path())
                .filter(|path| path.to_str().unwrap().contains("bridges.failed-"))
                .collect::<Vec<_>>()
        };
        for path in set_aside() {
            fs::remove_dir_all(path).unwrap();
        }
        if paired {
            write("bridges/mail/newer", "kept");
        }
        // A restore that dies halfway is done again from the start. What the failed version had stored is set aside
        // once, and the engine waits for the restore that works.
        write("restore-fails", "");
        assert!(runtime.recover(false).await.is_err());
        assert!(root.join("updater/engine.aside").exists());
        fs::write(root.join("calls"), "").unwrap();
        runtime.recover(false).await.unwrap();
        // What only the failed version had goes as an orphan, with its own grace period.
        assert!(read("calls").contains(" down --remove-orphans\n"));
        assert_eq!(read("at-down"), "small\n");
        assert_eq!(read("compose.yaml"), "small\n");
        assert_eq!(
            read_images(&root.join("images.env")).unwrap(),
            installed.images
        );
        assert_eq!(runtime.state.lock().unwrap().phase, "recovered");
        assert_eq!(read("app/code-runtime/engine/1/opencode"), "kept");
        assert!(!root.join("updater/engine.aside").exists());
        if paired {
            let kept = set_aside();
            assert_eq!(kept.len(), 1);
            assert!(kept[0].join("mail/newer").exists() && !kept[0].join("mail/partial").exists());
            assert!(!root.join("bridges/mail/partial").exists());
        }
        assert!(
            runtime
                .state
                .lock()
                .unwrap()
                .message
                .ends_with("nicht richtig gestartet ist.")
        );
        assert_eq!(runtime.status()["reason"]["de"], "Aus dem Protokoll.");
        assert_eq!(own_files(), own);

        // An installation renews the update service. This stand-in never gets ready: the app is on the new version, the
        // old service stays and says so. What neither this nor the previous version uses is removed.
        runtime.tick = std::time::Duration::from_millis(1);
        runtime.itself = Some(Itself {
            id: "old".into(),
            name: "synthetic-updater".into(),
            image: format!("example.test/lumen/updater@sha256:{}", "0".repeat(64)),
            package: None,
        });
        let (renewing, envelope) = release(5, "small\n");
        runtime
            .change(|s| {
                s.candidate = Some(envelope);
                s.downloaded = Some(5);
            })
            .unwrap();
        fs::write(root.join("calls"), "").unwrap();
        runtime.install(5).await.unwrap();
        let state = runtime.state.lock().unwrap().clone();
        assert_eq!(state.current, Some(renewing));
        assert!(state.renewal.is_none() && state.phase == "complete");
        assert!(
            state
                .message
                .contains("Der Update-Dienst ließ sich nicht erneuern")
        );
        let calls = read("calls");
        assert!(calls.contains(" spawn ") && calls.contains("rm -f synthetic-updater-next\n"));
        let removed = |role: &str, digit: &str| {
            calls.contains(&format!(
                "image rm example.test/lumen/{role}@sha256:{}\n",
                digit.repeat(64)
            ))
        };
        assert!(removed("api", "3") && removed("web", "3"));
        assert!(!removed("db", "d") && !removed("api", "1") && !removed("api", "5"));

        // Going back never brings another update service.
        fs::write(root.join("calls"), "").unwrap();
        runtime.rollback(1).await.unwrap();
        assert!(!read("calls").contains(" spawn "));

        // A power cut in the middle of a recovery can leave no container at all; the service still starts and recovers.
        write("bin/docker", "#!/bin/sh\n");
        assert!(runtime.verify_installation().await.is_err());
        runtime
            .change(|s| {
                s.recovery = Some(Recovery {
                    images: installed.images.clone(),
                    settings: "small\n".into(),
                    current: None,
                    snapshot: None,
                    changed: false,
                    target_sequence: 5,
                    restored: false,
                    interrupted: None,
                    swaps: vec![],
                    booking: String::new(),
                })
            })
            .unwrap();
        runtime.verify_installation().await.unwrap();
        fs::remove_dir_all(root).unwrap();
    }
    /// A public key as the package keeps it: the PEM file of the key a release is signed with.
    fn public_pem() -> (String, [u8; 32]) {
        use ring::signature::{Ed25519KeyPair, KeyPair};
        let key = Ed25519KeyPair::from_pkcs8(
            Ed25519KeyPair::generate_pkcs8(&SystemRandom::new())
                .unwrap()
                .as_ref(),
        )
        .unwrap();
        let raw: [u8; 32] = key.public_key().as_ref().try_into().unwrap();
        let der = [&[48, 42, 48, 5, 6, 3, 43, 101, 112, 3, 33, 0][..], &raw[..]].concat();
        let pem = format!(
            "-----BEGIN PUBLIC KEY-----\n{}\n-----END PUBLIC KEY-----\n",
            BASE64_STANDARD.encode(der)
        );
        (pem, raw)
    }

    fn package(name: &str, source: Option<&str>, key: Option<&str>) -> PathBuf {
        let folder = std::env::temp_dir().join(format!(
            "lumen-update-package-{name}-{}",
            std::process::id()
        ));
        fs::create_dir_all(&folder).unwrap();
        if let Some(source) = source {
            fs::write(folder.join(PACKAGE_SOURCE), source).unwrap();
        }
        if let Some(key) = key {
            fs::write(folder.join(PACKAGE_KEY), key).unwrap();
        }
        folder
    }

    const PUBLIC_SOURCE: &str = r#"{"channel":"https://updates.example.test/release.json","registry":"images.example.test/lumen"}"#;

    #[test]
    fn a_package_brings_channel_registry_and_key_and_needs_no_login() {
        let (pem, raw) = public_pem();
        let folder = package("public", Some(PUBLIC_SOURCE), Some(&pem));
        let config = settings(Wanted {
            package: Some(folder.clone()),
            ..Wanted::default()
        })
        .unwrap();
        assert_eq!(config.channel, "https://updates.example.test/release.json");
        // Channel and registry may be on different hosts: nothing secret goes to either.
        assert_eq!(config.registry, "images.example.test/lumen");
        assert_eq!(BASE64_STANDARD.decode(&config.public_key).unwrap(), raw);
        assert!(config.login().is_none());
        // What is stored for an anonymous setup names no login, and a stored private setup still reads.
        let stored = serde_json::to_string(&config).unwrap();
        assert!(!stored.contains("username") && !stored.contains("token"));
        let old = format!(
            r#"{{"channel":"https://git.example.test/r.json","registry":"git.example.test/lumen","username":"u","token":"t","public_key":"{}"}}"#,
            config.public_key
        );
        assert_eq!(
            serde_json::from_str::<Config>(&old).unwrap().login(),
            Some(("u", "t"))
        );
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn what_the_operator_names_wins_over_the_package_and_nothing_replaces_the_key() {
        let (pem, _) = public_pem();
        let (own_pem, own_raw) = public_pem();
        let folder = package("override", Some(PUBLIC_SOURCE), Some(&pem));
        let own = folder.join("own.pub");
        fs::write(&own, &own_pem).unwrap();
        let config = settings(Wanted {
            package: Some(folder.clone()),
            channel: Some("https://own.example.test/stable/release.json".into()),
            registry: Some("own.example.test/team".into()),
            public_key: Some(own),
            login: Some(("reader".into(), "secret".into())),
            cluster: false,
        })
        .unwrap();
        assert_eq!(
            config.channel,
            "https://own.example.test/stable/release.json"
        );
        assert_eq!(config.registry, "own.example.test/team");
        assert_eq!(BASE64_STANDARD.decode(&config.public_key).unwrap(), own_raw);
        assert_eq!(config.login(), Some(("reader", "secret")));

        // Without a key file there is no setup: the signature stays the one thing that is trusted.
        let keyless = package("keyless", Some(PUBLIC_SOURCE), None);
        let error = settings(Wanted {
            package: Some(keyless.clone()),
            ..Wanted::default()
        })
        .err()
        .unwrap();
        assert!(error.to_string().contains("Prüfschlüssel"));
        // A key that is not an Ed25519 key is refused, not skipped.
        fs::write(
            keyless.join(PACKAGE_KEY),
            "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n",
        )
        .unwrap();
        assert!(
            settings(Wanted {
                package: Some(keyless.clone()),
                ..Wanted::default()
            })
            .is_err()
        );
        for folder in [folder, keyless] {
            fs::remove_dir_all(folder).unwrap();
        }
    }

    #[test]
    fn a_source_tree_has_no_defaults_and_the_login_stays_with_its_own_platform() {
        let (pem, _) = public_pem();
        let key = package("tree", None, Some(&pem));
        let given = |channel: &str, registry: &str, login: bool| Wanted {
            package: Some(key.clone()),
            channel: Some(channel.into()),
            registry: Some(registry.into()),
            login: login.then(|| ("reader".into(), "secret".into())),
            ..Wanted::default()
        };
        // No update-source.json: the registry has to be named, a channel is voluntary.
        let without = |channel: Option<&str>, registry: Option<&str>| {
            settings(Wanted {
                package: Some(key.clone()),
                channel: channel.map(Into::into),
                registry: registry.map(Into::into),
                ..Wanted::default()
            })
        };
        let error = without(None, None).err().unwrap();
        assert!(error.to_string().contains("--registry"));
        for channel in [None, Some("none")] {
            let config = without(channel, Some("git.example.test/lumen")).unwrap();
            assert!(config.channel.is_empty());
        }
        assert!(
            settings(given(
                "https://git.example.test/r.json",
                "git.example.test/lumen",
                true
            ))
            .is_ok()
        );
        // A login for a channel on one host and a registry on another would send it to a stranger.
        let error = settings(given(
            "https://git.example.test/r.json",
            "images.example.test/lumen",
            true,
        ))
        .err()
        .unwrap();
        assert!(error.to_string().contains("denselben Rechnernamen"));
        assert!(
            settings(given(
                "https://git.example.test/r.json",
                "images.example.test/lumen",
                false
            ))
            .is_ok()
        );
        // The channel is read over HTTPS, without credentials in the address.
        for channel in [
            "http://git.example.test/r.json",
            "https://user:pw@git.example.test/r.json",
            "https://git.example.test/r.json?token=1",
        ] {
            assert!(
                settings(given(channel, "git.example.test/lumen", false)).is_err(),
                "{channel}"
            );
        }
        assert!(
            settings(given(
                "https://git.example.test/r.json",
                "git.example.test",
                false
            ))
            .is_err()
        );
        assert!(
            settings(given(
                "https://git.example.test/r.json",
                "git.example.test/a/b",
                false
            ))
            .is_err()
        );
        fs::remove_dir_all(key).unwrap();
    }

    #[tokio::test]
    async fn a_public_channel_is_asked_and_pulled_from_without_a_login() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root =
            std::env::temp_dir().join(format!("lumen-update-anonymous-{}", std::process::id()));
        fs::create_dir_all(root.join("updater/docker")).unwrap();
        fs::write(
            root.join(".lumen-install.json"),
            serde_json::to_vec(&json!({"format":1,"host_dir":root,"name":"synthetic"})).unwrap(),
        )
        .unwrap();
        let mut config = Config {
            channel: "https://updates.example.test/release.json".into(),
            registry: "images.example.test/lumen".into(),
            username: Some("reader".into()),
            token: Some("secret".into()),
            public_key: BASE64_STANDARD.encode([0; 32]),
        };
        let write = |config: &Config| {
            fs::write(
                root.join("updater/config.json"),
                serde_json::to_vec(config).unwrap(),
            )
            .unwrap()
        };
        let header = |runtime: &Runtime| {
            let request = runtime.channel_request().build().unwrap();
            request
                .headers()
                .get("authorization")
                .map(|v| v.to_str().unwrap().to_owned())
        };
        write(&config);
        let private = Runtime::open(root.clone()).unwrap();
        assert!(header(&private).unwrap().starts_with("Basic "));
        // Docker's login is written for the registry host, and goes again when the setup has none.
        let login = root.join("updater/docker/config.json");
        registry_login(&private.home, &private.config).unwrap();
        let written = fs::read_to_string(&login).unwrap();
        assert!(
            written.contains("images.example.test")
                && !written.contains("images.example.test/lumen")
        );
        config.username = None;
        config.token = None;
        write(&config);
        let public = Runtime::open(root.clone()).unwrap();
        assert!(header(&public).is_none());
        registry_login(&public.home, &public.config).unwrap();
        assert!(!login.exists());
        registry_login(&public.home, &public.config).unwrap();
        fs::remove_dir_all(root).unwrap();
    }
}
