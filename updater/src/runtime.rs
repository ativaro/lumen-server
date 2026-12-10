use crate::{model::*, renewal::Itself};
use anyhow::{Context, Result, anyhow, ensure};
use base64::{Engine, prelude::BASE64_STANDARD};
use chrono::Utc;
use ring::rand::{SecureRandom, SystemRandom};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    fs,
    os::unix::fs::{OpenOptionsExt, PermissionsExt, chown},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{process::Command, sync::Mutex as AsyncMutex};

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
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

pub struct Runtime {
    pub root: PathBuf,
    pub home: PathBuf,
    /// Where `docker` and `restic` are found; only the tests set another one.
    pub programs: String,
    pub config: Config,
    pub state: Mutex<State>,
    pub operation: Arc<AsyncMutex<()>>,
    pub client: reqwest::Client,
    /// This service's container; without one (the tests) it never replaces itself.
    pub itself: Option<Itself>,
    /// The lock of the one running update service, held until it hands over to its successor.
    pub process: Mutex<Option<fs::File>>,
    /// Ends the process, so that Docker starts it again.
    pub restart: tokio::sync::Notify,
    /// One step of the waits of a renewal; only the tests set a shorter one.
    pub tick: Duration,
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
    let channel = wanted
        .channel
        .or(package.as_ref().map(|p| p.channel.clone()))
        .context("Kein Versionskanal: dieses Paket nennt keinen. Mit --channel angeben.")?;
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
    let url = reqwest::Url::parse(&channel)?;
    ensure!(
        url.scheme() == "https"
            && url.username().is_empty()
            && url.password().is_none()
            && url.fragment().is_none()
            && url.query().is_none(),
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
            reqwest::Url::parse(&format!("https://{registry}"))?.host_str() == url.host_str(),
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
    let config = settings(wanted)?;
    let home = root.join("updater");
    fs::create_dir_all(&home)?;
    fs::set_permissions(&home, fs::Permissions::from_mode(0o700))?;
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
    chown(&socket_dir, Some(0), Some(10001))?;
    fs::set_permissions(&socket_dir, fs::Permissions::from_mode(0o755))?;
    let lock = socket_dir.join("operation.lock");
    fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .open(&lock)?;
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

impl Runtime {
    pub fn host_lock(&self) -> Result<fs::File> {
        let file = fs::OpenOptions::new()
            .write(true)
            .open(self.root.join("updater-api/operation.lock"))?;
        file.try_lock()
            .context("Eine Installation am Host läuft bereits.")?;
        Ok(file)
    }
    /// The host lock once the state agrees with what is installed. The lock is for what touches the installation,
    /// so a caller keeps it only that long: never across a wait for the network.
    pub fn host_lock_synced(&self) -> Result<fs::File> {
        let lock = self.host_lock()?;
        self.reconcile_images()?;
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
            operation: Arc::new(AsyncMutex::new(())),
            client,
            itself: None,
            process: Mutex::new(None),
            restart: tokio::sync::Notify::new(),
            tick: Duration::from_secs(1),
        })
    }

    pub fn change(&self, update: impl FnOnce(&mut State)) -> Result<()> {
        let mut state = self.state.lock().unwrap();
        let mut next = state.clone();
        update(&mut next);
        atomic(&self.home.join("state.json"), &serde_json::to_vec(&next)?)?;
        *state = next;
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
        let env = s
            .candidate
            .as_ref()
            .context("Zuerst nach einer Version suchen.")?;
        verify(
            env,
            &BASE64_STANDARD.decode(&self.config.public_key)?,
            &self.config.registry,
            Utc::now().timestamp(),
        )
    }

    pub fn reconcile_images(&self) -> Result<()> {
        let state = self.state.lock().unwrap().clone();
        let images = read_images(&self.root.join("images.env"))?;
        if state.recovery.is_none() && state.current.as_ref().is_some_and(|r| images != r.images) {
            self.change(|s| {
                s.current = None;
                s.previous = None;
                s.mode = Mode::Notify;
                s.phase = "manual_change".into();
                s.message = "Ein manueller Image-Wechsel wurde erkannt. Automatische Installation ist bis zur erneuten Auswahl ausgeschaltet.".into();
            })?;
        } else if state.recovery.is_none()
            && state.current.is_none()
            && let Some(release) = self.packaged().filter(|r| images == r.images)
        {
            // The package names the release it installed: the first update then has a way back.
            self.change(|s| {
                s.highest_sequence = s.highest_sequence.max(release.sequence);
                s.current = Some(release);
            })?;
        }
        Ok(())
    }

    /// The signed release the installation package left in the data folder. Its expiry concerns
    /// offers only, not what is already installed.
    fn packaged(&self) -> Option<Release> {
        let data = fs::read(self.root.join("installed-release.json")).ok()?;
        verify(
            &serde_json::from_slice(&data).ok()?,
            &BASE64_STANDARD.decode(&self.config.public_key).ok()?,
            &self.config.registry,
            0,
        )
        .ok()
    }

    pub fn status(&self) -> Value {
        let s = self.state.lock().unwrap();
        let candidate = s
            .candidate
            .as_ref()
            .and_then(|e| BASE64_STANDARD.decode(&e.payload).ok())
            .and_then(|b| serde_json::from_slice::<Release>(&b).ok());
        let rollback = s
            .current
            .as_ref()
            .zip(s.previous.as_ref())
            .is_some_and(|(a, b)| a.schema == b.schema && a.images.get("db") == b.images.get("db"));
        json!({"available":true,"manager":"docker","renews":true,"phase":s.phase,"message":s.message,"current":s.current,"previous":s.previous,"candidate":candidate,"downloaded":s.downloaded,"checked_at":s.checked_at,"mode":s.mode,"hour":s.hour,"rollback":rollback,"snapshot":s.snapshot,"held_sequence":s.held_sequence,"held_by_choice":s.held_by_choice,"busy":self.operation.try_lock().is_err()})
    }

    /// Adds an error to the private diagnosis file.
    pub fn diagnose(&self, key: &str, error: &anyhow::Error) -> Result<()> {
        let path = self.home.join("diagnostic.json");
        let mut diagnostic = fs::read(&path)
            .ok()
            .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok())
            .unwrap_or_else(|| json!({}));
        // Command errors contain only our fixed message, never child output or arguments.
        diagnostic[key] = json!(format!("{error:#}"));
        atomic(&path, &serde_json::to_vec(&diagnostic)?)
    }

    pub fn recovery_failure(&self, error: &anyhow::Error) -> Result<()> {
        self.diagnose("recovery_error", error)?;
        let opening = matches!(
            self.state.lock().unwrap().phase.as_str(),
            "opening" | "opening_failed"
        );
        self.phase(
            if opening { "opening_failed" } else { "recovery_failed" },
            if opening { "Version übernommen. Wiederanlauf benötigt Hilfe am Host; vorhandene Daten bleiben erhalten." }
            else { "Wiederherstellung benötigt Hilfe am Host. Zugang bleibt geschlossen; Sicherung und Daten erhalten." },
        )
    }

    pub(crate) async fn command(&self, binary: &str, args: &[&str]) -> Result<String> {
        let output = Command::new(binary)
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
            .current_dir(&self.root)
            .kill_on_drop(true)
            .output()
            .await?;
        // Keep diagnostics private; never return child output through the control API.
        // A look at a container that is not there, or an image that is still used, is no fault to record.
        if !output.status.success() && !matches!(args.first(), Some(&"inspect" | &"image")) {
            let mut diagnostic = String::from_utf8_lossy(&output.stderr).into_owned();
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
                    diagnostic = diagnostic.replace(&secret, "[redacted]");
                }
            }
            let _ = atomic(
                &self.home.join("diagnostic.json"),
                &serde_json::to_vec(&json!({
                    "at": Utc::now().to_rfc3339(), "program": binary,
                    "operation": args.first(), "exit": output.status.code(),
                    "detail": diagnostic.chars().take(8192).collect::<String>()
                }))?,
            );
        }
        ensure!(
            output.status.success(),
            "{binary} ist fehlgeschlagen. Speicher, Dienststatus und Zugang prüfen."
        );
        Ok(String::from_utf8(output.stdout)?)
    }

    pub(crate) async fn docker(&self, args: &[&str]) -> Result<String> {
        self.command("docker", args).await
    }

    pub async fn verify_installation(&self) -> Result<()> {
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
        self.compose(&["stop", "--timeout", "10", "web"]).await?;
        Ok(())
    }

    /// The services every version has besides the gateway, stopped without a deadline: the job worker must finish its
    /// graceful shutdown. What a version or the operator adds stops with its own grace period, so that one that does
    /// not react cannot hold up a switch.
    async fn stop_core(&self) -> Result<()> {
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
        Ok(command.into_iter().map(str::to_owned).collect())
    }

    async fn compose_of(&self, version: &Path, args: &[&str]) -> Result<String> {
        let command = self.compose_command(version, args)?;
        self.docker(&command.iter().map(String::as_str).collect::<Vec<_>>())
            .await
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
            "{}",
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
        let envelope: Envelope = serde_json::from_slice(&bytes)?;
        let release = verify(
            &envelope,
            &BASE64_STANDARD.decode(&self.config.public_key)?,
            &self.config.registry,
            Utc::now().timestamp(),
        )?;
        let s = self.state.lock().unwrap().clone();
        ensure!(
            release.sequence >= s.highest_sequence,
            "Ein älterer Versionskanal wurde abgewiesen."
        );
        if release.sequence == s.highest_sequence
            && let Some(old) = &s.candidate
        {
            ensure!(
                old.payload == envelope.payload,
                "Dieselbe Versionsnummer wurde nachträglich verändert."
            );
        }
        self.change(|s| {
            if s.candidate
                .as_ref()
                .is_none_or(|old| old.payload != envelope.payload)
            {
                s.downloaded = None;
            }
            s.highest_sequence = release.sequence;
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
        let candidate = self.candidate()?;
        self.phase("downloading", "Images werden geladen.")?;
        registry_login(&self.home, &self.config)?;
        for image in candidate.images.values() {
            self.docker(&["pull", image]).await?;
        }
        self.change(|s| {
            s.downloaded = Some(candidate.sequence);
            s.phase = "downloaded".into();
            s.message = "Version ist heruntergeladen und bereit zur Installation.".into();
        })
    }

    /// A restic that was cut off (power cut, restart of the server) leaves its lock in the repository, and restic never
    /// removes it by itself: every later backup and every restore would fail. Only this service uses the repository,
    /// one operation at a time, so a lock that is there when an operation begins is such a leftover.
    async fn unlock_backups(&self) -> Result<()> {
        self.command("restic", &["unlock", "--remove-all"]).await?;
        Ok(())
    }

    async fn backup(&self) -> Result<String> {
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
        self.command("restic", &["snapshots", "--json"]).await?;
        let excluded = self.home.to_str().unwrap();
        let socket = self.root.join("updater-api");
        let output = self
            .command(
                "restic",
                &[
                    "backup",
                    "--json",
                    "--tag",
                    "lumen-server-update",
                    "--exclude",
                    excluded,
                    "--exclude",
                    socket.to_str().unwrap(),
                    self.root.to_str().unwrap(),
                ],
            )
            .await?;
        self.command("restic", &["check", "--read-data"]).await?;
        output
            .lines()
            .filter_map(|line| serde_json::from_str::<Value>(line).ok())
            .find_map(|row| row["snapshot_id"].as_str().map(str::to_owned))
            .context("Sicherungsnachweis fehlt.")
    }

    /// `all`: also the worker and every further service of this version, the gateway excepted, so that one that cannot
    /// start undoes the switch. A recovery proves the core only; `reopen` starts the rest.
    async fn validate(&self, all: bool) -> Result<()> {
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
        self.compose(&[
            "exec",
            "-T",
            "api",
            "/usr/local/bin/lumen-backend",
            "update-probe",
            "health",
        ])
        .await?;
        if all {
            let names = self.compose(&["config", "--services"]).await?;
            let mut up = vec!["up", "-d", "--wait", "--wait-timeout", "300"];
            up.extend(names.split_whitespace().filter(|name| *name != "web"));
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
        self.docker(&["run", "--rm", "--name", &probe, "--label", &format!("org.lumen.update-probe={name}"), "--network", &network,
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/data", "--tmpfs", "/config", "--tmpfs", "/tmp",
            "--env", "LUMEN_ORIGIN=http://localhost:8080", "--entrypoint", "/bin/sh", &images["web"], "-ec",
            "/usr/local/bin/lumen-web run --config /etc/caddy/Caddyfile --adapter caddyfile >/tmp/web.log 2>&1 & pid=$!; trap 'kill $pid 2>/dev/null || true' EXIT; for n in 1 2 3 4 5 6 7 8 9 10; do if wget -q -O /tmp/page http://localhost:8080/ && grep -q 'id=\"root\"' /tmp/page && wget -q -O /dev/null http://localhost:8080/api/status; then exit 0; fi; sleep 1; done; exit 1"
        ]).await?;
        Ok(())
    }

    async fn reopen(&self) -> Result<()> {
        let maintenance = self.root.join("updater-api/maintenance");
        if maintenance.exists() {
            fs::remove_file(maintenance)?;
        }
        // Every service of the installed version; a service only the version left behind had goes.
        self.compose(&[
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "180",
            "--remove-orphans",
        ])
        .await?;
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
            s.current.as_ref().is_none_or(|c| c.sequence != sequence),
            "Diese Version ist bereits installiert."
        );
        ensure!(
            s.current
                .as_ref()
                .is_none_or(|c| release.schema >= c.schema),
            "Ein älterer Datenvertrag benötigt eine geplante Wiederherstellung."
        );
        self.switch_release(release, None).await?;
        // Only an installation renews the update service: going back never brings an older one.
        self.renew().await
    }

    async fn switch_release(&self, release: Release, held_sequence: Option<u64>) -> Result<()> {
        self.verify_installation().await?;
        // The version's settings, tried with its images and the operator's two files while everything still runs: a
        // file this service cannot read, or one that does not fit these settings, says so without an outage.
        let next = self.home.join("next");
        fs::create_dir_all(&next)?;
        let settings = self.release_settings(&release).await?;
        atomic(&next.join("compose.yaml"), settings.as_bytes())?;
        write_images(&next.join("images.env"), &release.images)?;
        self.compose_of(&next, &["config", "--quiet"])
            .await
            .context("Der Update-Dienst kann die Einstellungen dieser Version nicht mit .env und compose.override.yaml verwenden.")?;
        self.verify_maintenance_protocol().await?;
        let before = read_images(&self.root.join("images.env"))?;
        let before_settings = fs::read_to_string(self.root.join("compose.yaml")).context(
            "compose.yaml fehlt im Datenordner. Am Server sudo /srv/lumen/lumen install ausführen.",
        )?;
        self.change(|s| {
            s.recovery = Some(Recovery {
                images: before.clone(),
                settings: before_settings,
                current: s.current.clone(),
                snapshot: None,
                changed: false,
                target_sequence: release.sequence,
            });
        })?;
        atomic(&self.root.join("updater-api/maintenance"), b"update\n")?;
        self.phase(
            "waiting",
            "Laufende Arbeiten werden vor der Sicherung geprüft.",
        )?;
        self.stop_web().await?;
        let active = self
            .compose(&[
                "exec",
                "-T",
                "api",
                "/usr/local/bin/lumen-backend",
                "update-probe",
                "active",
            ])
            .await?;
        if active.trim() != "0" {
            self.change(|s| {
                s.recovery = None;
                s.phase = "opening".into();
                s.attempted_day.clear();
            })?;
            self.reopen().await?;
            return self.phase(
                "deferred",
                "Es laufen noch Aufgaben. Die Installation wurde verschoben.",
            );
        }
        self.phase(
            "backing_up",
            "Dienste werden beendet und Daten verschlüsselt gesichert.",
        )?;
        // The gateway already stopped above. After the core, whatever else runs.
        self.stop_core().await?;
        self.compose(&["stop"]).await?;
        let snapshot = self.backup().await?;
        self.change(|s| {
            let r = s.recovery.as_mut().unwrap();
            r.snapshot = Some(snapshot.clone());
            r.changed = true;
            s.snapshot = Some(snapshot);
        })?;
        self.phase("installing", "Neue Version wird gestartet und geprüft.")?;
        atomic(&self.root.join("compose.yaml"), settings.as_bytes())?;
        write_images(&self.root.join("images.env"), &release.images)?;
        self.validate(true).await?;
        // Persist commitment before opening writes; crash recovery must never rewind accepted data.
        let renewal = held_sequence
            .is_none()
            .then(|| self.renewal_for(&release))
            .flatten();
        let renews = renewal.is_some();
        let mut dropped = None;
        self.change(|s| {
            dropped = s.previous.take();
            s.previous = s.current.clone();
            s.current = Some(release);
            s.held_sequence = held_sequence;
            s.held_by_choice = held_sequence.is_some();
            s.renewal = renewal;
            s.recovery = None;
            s.phase = "opening".into();
            s.message = "Version geprüft. Zugang wird geöffnet.".into();
        })?;
        self.reopen().await?;
        if let Some(dropped) = dropped {
            self.remove_images(dropped).await;
        }
        if renews {
            // `renew` says what happens next.
            return Ok(());
        }
        self.phase("complete", "Lumen wurde aktualisiert und ist bereit.")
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

    /// `interrupted`: the switch was cut off by a restart, not by an error of its own.
    pub async fn recover(&self, interrupted: bool) -> Result<()> {
        let saved = self.state.lock().unwrap().clone();
        let Some(recovery) = saved.recovery else {
            if matches!(saved.phase.as_str(), "opening" | "opening_failed") {
                // Only reopen the accepted release; never rewind data written after commitment.
                self.stop_web().await?;
                self.compose(&["stop", "--timeout", "-1", "worker"]).await?;
                self.compose(&["rm", "--force", "worker", "web"]).await?;
                self.reopen().await?;
                self.phase("complete", "Lumen ist wieder erreichbar.")?;
            }
            return Ok(());
        };
        self.phase("recovering", "Bisheriger Stand wird wiederhergestellt.")?;
        // The previous version comes back before `down`: the failed one's file may need values the previous images do
        // not have, and what only it had goes as an orphan.
        atomic(
            &self.root.join("compose.yaml"),
            recovery.settings.as_bytes(),
        )?;
        write_images(&self.root.join("images.env"), &recovery.images)?;
        if recovery.changed {
            // An interrupted Compose replacement leaves stale container identities and bindings.
            // Remove the project's containers and networks, preserving all bind-mounted data.
            self.stop_web().await?;
            self.stop_core().await?;
            self.compose(&["down", "--remove-orphans"]).await?;
            let snapshot = recovery
                .snapshot
                .context("Sicherungsnachweis fehlt. Zugang bleibt geschlossen.")?;
            ensure!(
                snapshot.len() == 64 && snapshot.bytes().all(|c| c.is_ascii_hexdigit()),
                "Ungültiger Sicherungsnachweis."
            );
            // The restore that this one repeats may have been cut off itself.
            self.unlock_backups().await?;
            self.command("restic", &["check"]).await?;
            root_metadata(&self.root)?;
            for name in ["app", "db", "keys", "backups", "caddy-data", "caddy-config"] {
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
            self.command(
                "restic",
                &[
                    "restore",
                    &format!("{snapshot}:{}", self.root.display()),
                    "--target",
                    self.root.to_str().unwrap(),
                    "--verify",
                ],
            )
            .await?;
        }
        self.validate(false).await?;
        self.change(|s| {
            s.current = recovery.current;
            s.recovery = None;
            s.phase = "opening".into();
            if recovery.changed {
                s.held_sequence = Some(recovery.target_sequence);
                s.held_by_choice = false;
            }
        })?;
        self.reopen().await?;
        self.phase(
            "recovered",
            if interrupted {
                "Bisheriger Stand ist wieder aktiv. Die neue Version wurde nicht übernommen, weil ein Neustart die Installation unterbrochen hat."
            } else if recovery.changed {
                "Bisheriger Stand ist wieder aktiv. Die neue Version wurde nicht übernommen, weil sie nicht gesund gestartet ist."
            } else {
                "Bisheriger Stand ist wieder aktiv. Die neue Version wurde nicht übernommen, weil die Sicherung davor nicht gelungen ist. Meist fehlt Speicherplatz auf dem Server: Platz schaffen und noch einmal installieren."
            },
        )
    }

    pub async fn rollback(&self, sequence: u64) -> Result<()> {
        let s = self.state.lock().unwrap().clone();
        let (current, previous) = s
            .current
            .as_ref()
            .zip(s.previous.as_ref())
            .context("Kein geprüfter vorheriger Stand verfügbar.")?;
        ensure!(
            previous.sequence == sequence,
            "Die vorherige Version hat sich geändert. Bitte erneut prüfen."
        );
        ensure!(
            current.schema == previous.schema
                && current.images.get("db") == previous.images.get("db"),
            "Datenstand ist nicht rückwärtskompatibel. Eine geplante Wiederherstellung ist erforderlich."
        );
        self.switch_release(previous.clone(), Some(current.sequence))
            .await?;
        self.phase("complete", "Vorherige Version läuft mit aktuellem Datenstand. Automatische Wiederinstallation dieser Version ist angehalten.")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
        assert_eq!(runtime.state.lock().unwrap().phase, "opening_failed");
        fs::remove_dir_all(root).unwrap();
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
backup) echo '{"snapshot_id":"abc"}';;
esac
"#
        .replace("REPO", repository.to_str().unwrap());
        fs::write(root.join("bin/restic"), restic).unwrap();
        fs::set_permissions(root.join("bin/restic"), fs::Permissions::from_mode(0o755)).unwrap();
        let mut runtime = Runtime::open(root.clone()).unwrap();
        runtime.programs = format!("{}:/usr/bin:/bin", root.join("bin").display());
        // Half an `init`: keys, no config.
        assert_eq!(runtime.backup().await.unwrap(), "abc");
        // A lock left behind.
        fs::write(repository.join("lock"), "").unwrap();
        assert_eq!(runtime.backup().await.unwrap(), "abc");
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
        runtime.reconcile_images().unwrap();
        assert!(runtime.state.lock().unwrap().current.is_some());
        images.insert("api".into(), "example.test/lumen/image:manual".into());
        write_images(&root.join("images.env"), &images).unwrap();
        runtime.reconcile_images().unwrap();
        let state = runtime.state.lock().unwrap().clone();
        assert!(state.current.is_none());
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
        let runtime = Runtime::open(root.clone()).unwrap();

        images.insert("api".into(), "example.test/lumen/api:source".into());
        write_images(&root.join("images.env"), &images).unwrap();
        runtime.reconcile_images().unwrap();
        assert!(runtime.state.lock().unwrap().current.is_none());

        write_images(&root.join("images.env"), &release.images).unwrap();
        runtime.reconcile_images().unwrap();
        let state = runtime.state.lock().unwrap().clone();
        assert_eq!(state.current, Some(release));
        assert_eq!(state.highest_sequence, 3);
        fs::remove_dir_all(root).unwrap();
    }

    /// Update, way back and recovery against a stand-in `docker` and `restic`: each version brings its settings, the
    /// operator's two files stay as they are, and a version that cannot be used changes nothing.
    #[tokio::test]
    async fn a_release_brings_its_settings_and_takes_them_back() {
        use ring::signature::{Ed25519KeyPair, KeyPair};
        let _ = rustls::crypto::ring::default_provider().install_default();
        let root =
            std::env::temp_dir().join(format!("lumen-update-settings-{}", std::process::id()));
        for folder in ["updater", "updater-api", "bin", "in-image"] {
            fs::create_dir_all(root.join(folder)).unwrap();
        }
        let write = |name: &str, text: &str| fs::write(root.join(name), text).unwrap();
        let read = |name: &str| fs::read_to_string(root.join(name)).unwrap();
        let docker = r#"#!/bin/sh
printf '%s\n' "$*" >> ROOT/calls
case "$*" in
 *"/bin/cat"*) for a; do case "$a" in *@sha256:*) digest=${a##*:};; esac; done; exec cat "ROOT/in-image/$digest";;
 "ps "*) echo c1;;
 inspect*working_dir*) echo ROOT;;
 inspect*) exit 1;;
 *"config --quiet"*) ! grep -q UNUSABLE ROOT/updater/next/compose.yaml;;
 *"config --services"*) printf 'db\napi\nweb\nworker\nextra\n';;
 *"update-probe protocol"*) echo 1;;
 *"update-probe active"*) echo 0;;
 *" down "*) cp ROOT/compose.yaml ROOT/at-down;;
 *" up "*) ! grep -q BROKEN ROOT/compose.yaml;;
esac
"#;
        let restic = r#"#!/bin/sh
case "$1" in
 backup) cp ROOT/compose.yaml ROOT/images.env ROOT/updater/; printf '{"snapshot_id":"%064d"}\n' 1;;
 restore) cp ROOT/updater/compose.yaml ROOT/updater/images.env ROOT/;;
esac
"#;
        for (name, script) in [("bin/docker", docker), ("bin/restic", restic)] {
            write(name, &script.replace("ROOT", root.to_str().unwrap()));
            fs::set_permissions(root.join(name), fs::Permissions::from_mode(0o755)).unwrap();
        }
        let key = Ed25519KeyPair::from_pkcs8(
            Ed25519KeyPair::generate_pkcs8(&SystemRandom::new())
                .unwrap()
                .as_ref(),
        )
        .unwrap();
        // Release `n` is built from images with the digest `n`; its API image holds `settings`. From 5 on a release
        // also names an update service.
        let release = |n: u64, settings: &str| {
            let digest = n.to_string().repeat(64);
            write(&format!("in-image/{digest}"), settings);
            let release = Release {
                format: 2,
                sequence: n,
                version: n.to_string(),
                revision: "a".repeat(40),
                expires: Utc::now().timestamp() + 3600,
                schema: 1,
                notes: String::new(),
                // The database image stays the same, as the way back requires.
                images: ROLES
                    .into_iter()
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
            let bytes = serde_json::to_vec(&release).unwrap();
            let envelope = Envelope {
                payload: BASE64_STANDARD.encode(&bytes),
                signature: BASE64_STANDARD.encode(key.sign(&bytes).as_ref()),
            };
            (release, envelope)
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

        // Settings that do not fit the operator's files: refused while everything still runs.
        offer(&release(2, "UNUSABLE\n"));
        assert!(runtime.install(2).await.is_err());
        assert!(!read("calls").contains(" stop "));
        assert_eq!(read("compose.yaml"), "small\n");
        assert!(runtime.state.lock().unwrap().recovery.is_none());

        let larger = release(3, "larger\n");
        offer(&larger);
        runtime.install(3).await.unwrap();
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
        offer(&release(4, "BROKEN\n"));
        assert!(runtime.install(4).await.is_err());
        assert_eq!(read("compose.yaml"), "BROKEN\n");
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
        assert!(
            runtime
                .state
                .lock()
                .unwrap()
                .message
                .ends_with("nicht gesund gestartet ist.")
        );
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
        // No update-source.json: channel and registry have to be named.
        let error = settings(Wanted {
            package: Some(key.clone()),
            ..Wanted::default()
        })
        .err()
        .unwrap();
        assert!(error.to_string().contains("--channel"));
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
