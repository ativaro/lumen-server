//! Off-site backups of a running installation via the update service.
//! The only source of selectable runs is the repository.
use super::*;

use crate::snapshot::saved_id;
use std::io::Write;
pub(crate) mod child;
use child::Launch;
mod device;
mod inventory;
mod maintenance;
mod night;
mod ssh;
pub(crate) use night::night;
#[cfg(test)]
pub(crate) use night::{open_night, save_night};
mod objects;
mod restore;
mod schedule;
pub(crate) use schedule::Jobs;

const TREES: [&str; 4] = ["app", "keys", "backups", "caddy-data"];
const EXCLUDES: &[&str] = &[
    "app/.before-restore",
    "backups/.before-restore",
    "keys/.before-restore",
    "caddy-data/.before-restore",
    "app/code-runtime/engine",
    "app/code-runtime/token",
    "app/memory-index",
    "app/speech-models",
    "app/voice-models",
    "app/drive-uploads",
    "app/photo-jobs",
    "app/document-jobs",
    "app/meeting-recordings/*/making",
    "app/meeting-recordings/*/meta.new",
    "app/server-updates",
    "app/files/**/.upload-*",
    "app/engines/*/account/runtime/run-*",
    "app/engines/*/account/runtime/sealed-*",
    "backups/*/*/locks/*",
];
const KEYS: [&str; 2] = ["keys/key", "keys/meetings/key"];
const LOCKED: &str = "Die Sicherung ist noch gesperrt. Versuche es in einer halben Stunde erneut.";
const UNSUITABLE: &str =
    "Der Serverschlüssel lässt sich in dieser Docker-Installation nicht unverändert speichern.";
const BAD: &str = "Das Rettungsblatt ist unvollständig oder ungültig.";
const DIFFERENT: &str = "Der Stand gehört nicht zur angegebenen Sicherung oder ist unvollständig.";
const VERSION: &str =
    "Der signierte Versionsnachweis fehlt. Installiere das signierte Serverpaket.";
const NEWER: &str = "Dieser Stand ist neuer. Aktualisiere zuerst den Server.";
const NOT_EMPTY: &str = "Zurückholen geht nur in einer leeren Installation.";
const UNTIDY: &str = "Die Sicherung ist fertig. Lumen konnte alte Stände noch nicht aufräumen und versucht es wieder.";
const SECRET: &str = "LUMEN_SECRET_KEY";

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Action {
    Init { target: Target },
    Due,
    Save { sheet: Sheet },
    List { sheet: Sheet },
    Restore { sheet: Sheet, id: String },
    Cancel,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
#[derive(Clone)]
struct S3Target {
    endpoint: String,
    region: String,
    bucket: String,
    #[serde(default)]
    prefix: String,
    access: String,
    secret: String,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Sheet {
    format: u32,
    target: Target,
    host: String,
    key: String,
    repository: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    external: Vec<String>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Configuration {
    #[serde(default)]
    origin: String,
    format: u32,
    release: Envelope,
    secret: String,
    database_bytes: u64,
    contract: Value,
    #[serde(default)]
    missing: BTreeSet<String>,
    #[serde(default)]
    fallback: BTreeMap<String, u64>,
    /// Files of external storage lie in portions for this stand. A package that does not know the word refuses the
    /// stand instead of restoring it without them.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    outside: bool,
}

fn server_key(value: &str) -> Result<()> {
    ensure!(crate::server_key::valid(value), DIFFERENT);
    Ok(())
}

fn origin(address: &str) -> Result<String> {
    crate::s3_origin::origin(address).context(BAD)
}

fn nonce() -> Result<String> {
    let mut bytes = [0u8; 32];
    SystemRandom::new()
        .fill(&mut bytes)
        .ok()
        .context("Zufallsquelle fehlt.")?;
    Ok(bytes.iter().map(|v| format!("{v:02x}")).collect())
}

// Untagged to keep existing sheets, sealed credentials and requests byte-compatible.
#[derive(Clone, Deserialize, Serialize)]
#[serde(untagged)]
enum Target {
    S3(S3Target),
    Device(device::Device),
}

impl Sheet {
    fn export(&self) -> Result<Value> {
        let mut sheet = serde_json::to_value(self)?;
        if matches!(self.target, Target::Device(_)) {
            sheet["target"]
                .as_object_mut()
                .context(BAD)?
                .remove("secret");
        }
        Ok(sheet)
    }
}

impl Target {
    fn format(&self) -> u32 {
        match self {
            Self::S3(_) => 1,
            Self::Device(_) => 2,
        }
    }
    fn extension(&self) -> &'static str {
        match self {
            Self::S3(_) => "json",
            Self::Device(d) => d.extension(),
        }
    }
    fn credentials(&mut self, access: String, secret: String) {
        match self {
            Self::Device(d) => {
                d.access = access;
                d.secret = secret;
            }
            Self::S3(target) => {
                target.access = access;
                target.secret = secret;
            }
        }
    }

    fn location(&self) -> Result<String> {
        match self {
            Self::S3(target) => target.location(),
            Self::Device(d) => Ok(format!("rclone:{}", d.remote()?)),
        }
    }

    fn command(&self, cmd: &mut Command, pass: &str) {
        match self {
            Self::Device(d) => {
                d.environment(cmd, pass);
                cmd.args([
                    "-o",
                    &format!("rclone.program={}", device::program()),
                    "-o",
                    "rclone.args=serve restic --stdio",
                ]);
            }
            Self::S3(target) => {
                cmd.env("AWS_ACCESS_KEY_ID", &target.access)
                    .env("AWS_SECRET_ACCESS_KEY", &target.secret)
                    .args([
                        "-o",
                        "s3.bucket-lookup=path",
                        "-o",
                        &format!("s3.region={}", target.region),
                    ]);
            }
        }
    }

    fn allocate(&mut self) -> Result<()> {
        let target = match self {
            Self::Device(d) => {
                d.prefix = d.below(&nonce()?);
                return Ok(());
            }
            Self::S3(t) => t,
        };
        let prefix = target.prefix.trim_matches('/');
        target.prefix = if prefix.is_empty() {
            nonce()?
        } else {
            format!("{prefix}/{}", nonce()?)
        };
        Ok(())
    }
}

impl S3Target {
    fn location(&self) -> Result<String> {
        let safe = |v: &str| !v.trim().is_empty() && !v.chars().any(char::is_control);
        ensure!(
            safe(&self.access)
                && safe(&self.secret)
                && safe(&self.region)
                && safe(&self.bucket)
                && self
                    .bucket
                    .bytes()
                    .all(|x| x.is_ascii_alphanumeric() || b".-_".contains(&x))
                && !matches!(self.bucket.as_str(), "." | "..")
                && self.prefix.split('/').all(|p| safe(p)
                    && !matches!(p, "." | "..")
                    && !p.contains(['\\', '#', '?', '%'])),
            BAD
        );
        Ok(format!(
            "s3:{}/{}/{}",
            origin(&self.endpoint)?,
            self.bucket,
            self.prefix
        ))
    }
}

fn tag<'a>(row: &'a Value, prefix: &str) -> Option<&'a str> {
    let mut tags = row["tags"]
        .as_array()?
        .iter()
        .filter_map(|t| t.as_str()?.strip_prefix(prefix));
    let first = tags.next()?;
    (!first.is_empty() && tags.next().is_none()).then_some(first)
}
fn database_row<'a>(rows: &'a [Value], host: &str, id: &str) -> Result<&'a Value> {
    let selected = parts(rows, host, id)?;
    rows.iter()
        .find(|r| r["id"] == selected["db"])
        .context(DIFFERENT)
}

fn parts(rows: &[Value], host: &str, id: &str) -> Result<BTreeMap<String, String>> {
    validate_id(id)?;
    let row = rows.iter().find(|r| r["id"] == id).context(DIFFERENT)?;
    ensure!(
        row["hostname"] == host && tag(row, "part:") == Some("commit"),
        DIFFERENT
    );
    let run = tag(row, "run:").context(DIFFERENT)?;
    let mut found = BTreeMap::new();
    for r in rows
        .iter()
        .filter(|r| r["hostname"] == host && tag(r, "run:") == Some(run))
    {
        ensure!(
            r["tags"]
                .as_array()
                .is_some_and(|a| a.iter().any(|v| v == "lumen-server")),
            DIFFERENT
        );
        let part = tag(r, "part:").context(DIFFERENT)?;
        let full = r["id"].as_str().context(DIFFERENT)?;
        validate_id(full)?;
        ensure!(
            found.insert(part.to_owned(), full.to_owned()).is_none(),
            DIFFERENT
        );
    }
    ensure!(
        found
            .keys()
            .map(String::as_str)
            .eq(["after", "before", "commit", "db"]),
        DIFFERENT
    );
    Ok(found)
}

// The updater image supplies a private tmpfs. Only restic and its children inherit
// the credentials. Never forward its diagnostics (which can contain the S3 URL).
struct ResticRepo<'a> {
    runtime: &'a Runtime,
    sheet: &'a Sheet,
    location: String,
    pass: String,
    password: PathBuf,
    night: Option<String>,
    /// How long a run reads from external storage before its stand is due.
    patience: Duration,
}
impl Drop for ResticRepo<'_> {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.password);
    }
}
impl<'a> ResticRepo<'a> {
    fn notes(&self) -> PathBuf {
        if self.runtime.in_night_pod() {
            self.runtime.root.join("app/server-updates")
        } else {
            self.runtime.backup_dir()
        }
    }
    fn histories_note(&self) -> PathBuf {
        self.notes()
            .join(format!("{}.histories", self.sheet.repository))
    }

    /// The code histories an earlier night has proven, for a pass that may skip them: the save, and the test restore
    /// of a stand with a gap, which runs every night. The weekly test restore reads them all.
    fn known_histories(&self, skip: bool) -> BTreeMap<String, Value> {
        skip.then(|| fs::read(self.histories_note()).ok())
            .flatten()
            .and_then(|bytes| serde_json::from_slice(&bytes).ok())
            .unwrap_or_default()
    }

    fn new(runtime: &'a Runtime, sheet: &'a Sheet) -> Result<Self> {
        ensure!(sheet.format == sheet.target.format(), BAD);
        validate_id(&sheet.key)?;
        validate_id(sheet.host.strip_prefix("lumen-").context(BAD)?)?;
        let repo = Self {
            runtime,
            sheet,
            location: sheet.target.location()?,
            pass: match &sheet.target {
                Target::S3(_) => String::new(),
                Target::Device(d) => d.password()?,
            },
            night: None,
            // twelve hours, so a nightly stand stays younger than the default warning of 36; a setting in
            // `.env` like the work folder's, if a line should ever need another figure.
            patience: runtime.minute * 720,
            password: std::env::temp_dir().join(nonce()?),
        };
        fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(&repo.password)?
            .write_all(sheet.key.as_bytes())?;
        Ok(repo)
    }

    /// The storage as a first read opens it: restic reads nothing while the lock of a dead process stands.
    async fn open(runtime: &'a Runtime, sheet: &'a Sheet) -> Result<Self> {
        let repo = Self::new(runtime, sheet)?;
        let identity = match repo.identity().await {
            Err(e) if e.downcast_ref::<&str>() == Some(&LOCKED) => {
                // Only stale locks can be cleared. The second read also covers read-only access.
                let _ = repo.restic(&["unlock"]).await;
                repo.identity().await?
            }
            result => result?,
        };
        ensure!(identity == sheet.repository, DIFFERENT);
        Ok(repo)
    }

    fn command(&self, args: &[&str]) -> Command {
        let mut cmd = Command::new("restic");
        self.runtime
            .backup_environment(&mut cmd)
            .env("RESTIC_PROGRESS_FPS", "1")
            .env("RESTIC_REPOSITORY", &self.location)
            .env("RESTIC_PASSWORD_FILE", &self.password)
            .args(["--no-cache", "--json"]);
        self.sheet.target.command(&mut cmd, &self.pass);
        cmd.args(args);
        cmd
    }

    async fn identity(&self) -> Result<String> {
        let config: Value = serde_json::from_str(&self.restic(&["cat", "config"]).await?)?;
        let id = config["id"].as_str().context(BAD)?;
        validate_id(id)?;
        Ok(id.to_owned())
    }
    async fn rows(&self) -> Result<Vec<Value>> {
        Ok(serde_json::from_str(
            &self
                .restic(&[
                    "snapshots",
                    "--host",
                    &self.sheet.host,
                    "--tag",
                    "lumen-server",
                ])
                .await?,
        )?)
    }

    async fn backup(
        &self,
        run: &str,
        part: &str,
        paths: &[&str],
        input: Option<Vec<u8>>,
    ) -> Result<(String, u64)> {
        self.upload(Some(run), part, &self.runtime.root, paths, input)
            .await
    }

    /// One snapshot from the folder `dir`; without a run it belongs to no stand.
    async fn upload(
        &self,
        run: Option<&str>,
        part: &str,
        dir: &Path,
        paths: &[&str],
        input: Option<Vec<u8>>,
    ) -> Result<(String, u64)> {
        self.runtime.check_sheet(self.sheet)?;
        self.progress(part, 0, 0)?;
        let part = format!("part:{part}");
        let mut args = vec![
            "backup",
            "--host",
            &self.sheet.host,
            "--tag",
            "lumen-server",
            "--tag",
            &part,
        ];
        if let Some(run) = run {
            args.splice(5..5, ["--tag", run]);
        }
        args.extend_from_slice(paths);
        if let Some(night) = &self.night
            && run.is_some()
        {
            args.splice(1..1, ["--tag", night.as_str()]);
        }
        let mut child = self
            .command(&args)
            .current_dir(dir)
            .stdin(if input.is_some() {
                Stdio::piped()
            } else {
                Stdio::null()
            })
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .start_for(self.runtime)?;
        use tokio::io::{AsyncBufReadExt, BufReader};
        let mut stdout = BufReader::new(child.stdout.take().unwrap()).lines();
        let mut stderr = BufReader::new(child.stderr.take().unwrap()).lines();
        let stdin = child.stdin.take();
        let write = async move {
            if let (Some(mut pipe), Some(input)) = (stdin, input) {
                pipe.write_all(&input).await?;
            }
            Ok::<_, anyhow::Error>(())
        };
        let errors = async move {
            let mut allowed = inventory::SourceErrors::default();
            let mut cause = None;
            while let Some(line) = stderr.next_line().await? {
                // rclone speaks of the line to the device, never of a source file.
                if line.starts_with("rclone: ") {
                    cause = device::error(&line).or(cause);
                } else {
                    allowed.push(&self.runtime.root, &line);
                }
            }
            Ok::<_, anyhow::Error>((allowed.vanished(), cause))
        };
        let summary = async {
            let mut id = None;
            let mut size = 0;
            let mut progress = (0, 0);
            let mut shown = tokio::time::Instant::now();
            // Only a stall expires. A progressing first pass may take days.
            let stall = self.runtime.minute * 360;
            let mut deadline = shown + stall;
            while let Some(line) = tokio::time::timeout_at(deadline, stdout.next_line())
                .await
                .context("Die Übertragung steht still.")??
            {
                let Ok(row) = serde_json::from_str::<Value>(&line) else {
                    continue;
                };
                if row["message_type"] == "status" {
                    let done = (
                        row["bytes_done"].as_u64().unwrap_or(0),
                        row["files_done"].as_u64().unwrap_or(0),
                    );
                    if done != progress {
                        progress = done;
                        deadline = tokio::time::Instant::now() + stall;
                        if shown.elapsed() >= self.runtime.minute {
                            self.progress(part.trim_start_matches("part:"), done.0, done.1)?;
                            shown = tokio::time::Instant::now();
                        }
                    }
                } else if row["message_type"] == "summary" {
                    id = Some(saved_id(&line)?);
                    size = row["total_bytes_processed"].as_u64().unwrap_or(0);
                }
            }
            Ok::<_, anyhow::Error>((id, size))
        };
        let ((), (vanished, cause), (id, size)) = tokio::try_join!(write, errors, summary)?;
        if let Some(id) = &id {
            self.known(|ids| {
                ids.insert(id.clone());
            })?;
        }
        let status = child.wait().await?;
        let saved = status.success()
            || (status.code() == Some(3)
                && vanished
                && matches!(part.as_str(), "part:before" | "part:after"));
        if let Some(cause) = cause.filter(|_| !saved) {
            bail!(cause)
        }
        let id = id.context("Sicherungsnachweis fehlt.")?;
        ensure!(saved, "Lesefehler bei der Serversicherung.");
        Ok((id, size))
    }

    async fn configuration(&self, id: &str) -> Result<Configuration> {
        let data = self.restic(&["dump", id, "/stand.json"]).await?;
        let config: Configuration = serde_json::from_str(&data).ok().context(DIFFERENT)?;
        ensure!(config.format == 1, DIFFERENT);
        server_key(&config.secret)?;
        ensure!(self.runtime.signed(&config.release).is_some(), VERSION);
        Ok(config)
    }

    // One call to the repository, however old or far away. What a row says only fills the list: the
    // selection proves signature, schema and content before anything is restored.
    async fn stands(&self) -> Result<Value> {
        let installed = self
            .runtime
            .signed(&self.runtime.proof()?)
            .context(VERSION)?;
        let rows = self.rows().await?;
        let mut list = Vec::new();
        for row in &rows {
            let Some(id) = row["id"].as_str() else {
                continue;
            };
            if tag(row, "part:") != Some("commit") {
                continue;
            }
            let number = |name| tag(row, name).and_then(|v| v.parse::<u64>().ok());
            let (Ok(database), Some(version), Some(schema), Some(gaps), Some(size)) = (
                database_row(&rows, &self.sheet.host, id),
                tag(row, "version:"),
                number("schema:"),
                number("gaps:"),
                number("size:"),
            ) else {
                continue;
            };
            let left: Vec<&str> =
                tag(row, "left:").map_or_else(Vec::new, |v| v.split('+').collect());
            list.push((
                maintenance::timestamp(database)?,
                json!({"id":id,"time":database["time"],"size":size,
              "version":version,"compatible":schema <= u64::from(installed.schema),"missing":gaps,"left":left}),
            ));
        }
        list.sort_by_key(|item| std::cmp::Reverse(item.0));
        Ok(Value::Array(list.into_iter().map(|(_, row)| row).collect()))
    }

    /// `locations`: the files of storage locations go along, as the person switched it for this destination.
    async fn save_server(&self, locations: bool) -> Result<Value> {
        let rt = self.runtime;
        let release = rt.proof()?;
        let address = rt.installation_origin()?;
        for tree in TREES {
            folder(&rt.root, tree)?;
        }
        let secret = rt.backup_secret().await?;
        let keys = rt.key_contents()?;
        let run = format!("run:{}", nonce()?);
        let excludes: Vec<&str> = EXCLUDES
            .iter()
            .flat_map(|exclude| ["--exclude", *exclude])
            .collect();
        let paths = [&excludes[..], &TREES].concat();
        let dump = rt.service_args(
            "db",
            &[
                "pg_dump", "-U", "lumen", "-d", "lumen", "-Fc", "-Z0", "--create",
            ],
        )?;
        let mut db = vec![
            "--stdin-from-command",
            "--stdin-filename",
            "database.dump",
            "--",
        ];
        db.extend(dump.iter().map(String::as_str));
        if self
            .rows()
            .await?
            .iter()
            .all(|r| tag(r, "part:") != Some("commit"))
        {
            let seed = format!("run:{}", nonce()?);
            // With the same exclusions: keys an earlier restore set aside do not belong in any copy.
            self.backup(
                &seed,
                "seed-keys",
                &[&excludes[..], &["keys"]].concat(),
                None,
            )
            .await
            .context("Erste Schlüsselkopie")?;
            self.backup(&seed, "seed-db", &db, None)
                .await
                .context("Erster Dump")?;
        }
        // What a run that was killed left in its work folder.
        if self.work().try_exists()? {
            fs::remove_dir_all(self.work())?;
        }
        // Before the lock, what external storage holds and the repository does not: a first pass may take hours.
        // What arrived meanwhile takes a second, much shorter pass, so that little is left for the locked one.
        let mut reading = objects::Reading::new(self.patience);
        // Destinations the first pass did not finish in time are named as a whole, like one that does not answer: a
        // restore of this stand then leaves them where they are instead of holding some of their files.
        let mut late = BTreeSet::new();
        // Switched off, nothing outside is read and no portion counts: each storage location is a gap as a whole.
        let passes = if locations { 2 } else { 0 };
        for pass in 0..passes {
            let live = self.live_objects().await?;
            if live.is_empty() {
                break;
            }
            let stored = self.stored_objects().await?;
            let asked = self.fetch(&live, &stored, &mut reading).await?;
            if pass == 0 {
                late.clone_from(&reading.late);
            }
            if asked == 0 {
                break;
            }
        }
        let before = self.backup(&run, "before", &paths, None).await?.0;
        let hold = fs::File::open(folder(&rt.root, "app")?)?;
        loop {
            match hold.try_lock_shared() {
                Ok(()) => break,
                Err(fs::TryLockError::WouldBlock) => tokio::time::sleep(rt.tick).await,
                Err(fs::TryLockError::Error(err)) => return Err(err.into()),
            }
        }
        let mut contract = rt.database_contract().await?;
        let database_bytes = rt
            .backup_sql("SELECT pg_database_size(current_database())")
            .await?
            .parse()?;
        let database = self.backup(&run, "db", &db, None).await?.0;
        // The lock ends with the second pass over the folders, whatever the storage outside still takes: a deletion
        // in Lumen waits no longer for it.
        let second = async {
            let saved = self.backup(&run, "after", &paths, None).await;
            drop(hold);
            saved
        };
        let rest = async {
            let found = self.inventory(&database).await?;
            let mut stored = objects::Stored::new();
            if locations && !found.external.is_empty() {
                stored = self.stored_objects().await?;
                if self.fetch(&found.external, &stored, &mut reading).await? > 0 {
                    stored = self.stored_objects().await?;
                }
            }
            Ok::<_, anyhow::Error>((found, stored))
        };
        let ((after, tree), (mut found, stored)) = tokio::try_join!(second, rest)?;
        self.progress("checking_files", 0, 0)?;
        // A destination given up on the way is named as a whole like a late one, or a restore would hold it with only
        // what an earlier night brought. The paths among them name no destination.
        late.extend(reading.given_up.iter().cloned());
        let whole = found.named(&late);
        found.name_gaps(&stored, &whole);
        let apns = found.apns;
        let in_portions = found
            .external
            .iter()
            .any(|object| objects::holds(&stored, object));
        let outside = found
            .external
            .iter()
            .filter(|object| objects::holds(&stored, object))
            .fold(0u64, |total, object| total.saturating_add(object.stored()));
        let mut proven = self.known_histories(true);
        let (missing, fallback) = self
            .compare(found, &before, &after, &secret, &mut contract, &mut proven)
            .await
            .context("Bestandsvergleich")?;
        // Without the note the next night only checks more.
        let _ = atomic(&self.histories_note(), &serde_json::to_vec(&proven)?);
        rt.release_matches(&release)?;
        rt.verify_running(&release).await?;
        ensure!(
            secret == rt.backup_secret().await? && {
                let current = rt.database_contract().await?;
                ["schema", "relations", "database"]
                    .iter()
                    .all(|k| current[k] == contract[k])
            },
            "Die Installation hat sich während der Sicherung geändert."
        );
        ensure!(keys == rt.key_contents()?, DIFFERENT);
        for (path, bytes) in KEYS.iter().zip(keys) {
            let data = self
                .command(&["dump", &after, &format!("/{path}")])
                .stdout(Stdio::piped())
                .start_for(rt)?
                .capture()
                .await?;
            ensure!(data == bytes, DIFFERENT);
        }
        // What no stand holds and the person sets up again after a restore. It is no gap. A separately mounted APNs
        // key is outside the package: never fetch it or print the settings, even if no phone has enrolled yet.
        let mut left = BTreeSet::new();
        if apns || !rt.service_command("api",&["/bin/sh","-c",r#"if [ -n "${LUMEN_APNS_KEY_FILE-}${LUMEN_APNS_TEAM_ID-}${LUMEN_APNS_KEY_ID-}${LUMEN_APNS_TOPIC-}" ]; then printf configured; fi"#])?
            .stdout(Stdio::piped()).start_for(rt)?.capture().await?.is_empty(){
            left.insert("apns");
        }
        if rt.cluster.is_none() {
            rt.proton_services().await?;
        }
        if rt.has_proton() {
            left.insert("proton");
        }
        let config = Configuration {
            origin: address,
            format: 1,
            secret,
            release,
            database_bytes,
            contract,
            missing,
            fallback,
            outside: in_portions,
        };
        let input = serde_json::to_vec(&config)?;
        // What the list shows. restic separates tags at commas.
        let release = rt.signed(&config.release).context(VERSION)?;
        let size = config.fallback.values().fold(
            tree.saturating_add(config.database_bytes)
                .saturating_add(outside),
            |total, n| total.saturating_add(*n),
        );
        let mut shown = vec![
            format!("version:{}", release.version.replace(',', " ")),
            format!("schema:{}", release.schema),
            format!("gaps:{}", config.missing.len()),
            format!("size:{size}"),
        ];
        if !left.is_empty() {
            let left: Vec<&str> = left.iter().copied().collect();
            shown.push(format!("left:{}", left.join("+")));
        }
        let mut commit: Vec<&str> = shown.iter().flat_map(|tag| ["--tag", tag]).collect();
        commit.extend(["--stdin", "--stdin-filename", "stand.json"]);
        let id = self.backup(&run, "commit", &commit, Some(input)).await?.0;
        let saved = parts(&self.rows().await?, &self.sheet.host, &id)?;
        ensure!(
            saved["before"] == before && saved["db"] == database && saved["after"] == after,
            DIFFERENT
        );
        self.configuration(&id).await?;
        Ok(json!({"id":id,"missing":config.missing,"left":left}))
    }
}
impl Repository for ResticRepo<'_> {
    async fn restic(&self, args: &[&str]) -> Result<String> {
        if args != ["unlock"]
            && !matches!(
                args.first(),
                Some(&("cat" | "snapshots" | "ls" | "find" | "dump" | "restore"))
            )
        {
            self.runtime.check_sheet(self.sheet)?;
        }
        let mut command = self.command(args);
        command.stdout(Stdio::piped());
        if args.first() == Some(&"restore") || !self.pass.is_empty() {
            command.stderr(Stdio::piped());
        }
        let mut child = command.start_for(self.runtime)?;
        child.ends_at_error = args.first() == Some(&"restore");
        let out = match child.capture().await {
            Err(e) if e.downcast_ref::<&str>() == Some(&LOCKED) => return Err(e),
            result => result
                .with_context(|| format!("Serversicherung fehlgeschlagen bei {}.", args[0]))?,
        };
        String::from_utf8(out).ok().context(DIFFERENT)
    }
}

// Preserve all settings of the fresh installation, including its setup link,
// database password and any operator additions. Atomic replacements may repeat.
fn replace_secret(env: &str, secret: &str) -> Result<String> {
    let assignment = crate::server_key::assignment(secret).context(UNSUITABLE)?;
    let mut replaced = false;
    let mut result = String::new();
    for line in env.split_inclusive('\n') {
        if crate::server_key::env_name(line) == SECRET {
            ensure!(!replaced, "Doppelter Serverschlüssel.");
            result.push_str(&assignment);
            result.push('\n');
            replaced = true;
        } else {
            result.push_str(line);
        }
    }
    ensure!(replaced, "Serverschlüssel fehlt.");
    Ok(result)
}

impl Runtime {
    fn release_matches(&self, envelope: &Envelope) -> Result<()> {
        let saved = self.signed(envelope).context(VERSION)?;
        let installed = self.signed(&self.proof()?).context(VERSION)?;
        ensure!(saved.schema <= installed.schema, NEWER);
        Ok(())
    }
    fn installed_matches(&self, envelope: &Envelope) -> Result<()> {
        let release = self.signed(envelope).context(VERSION)?;
        self.state.lock().unwrap().checked_sum(&release, envelope)?;
        ensure!(
            if self.cluster.is_some() {
                self.state.lock().unwrap().current.as_ref() == Some(&release)
            } else {
                release.images == read_images(&self.root.join("images.env"))?
            },
            VERSION
        );
        Ok(())
    }
    pub(super) fn proof(&self) -> Result<Envelope> {
        let (installed, candidate) = {
            let s = self.state.lock().unwrap();
            (s.installed_text.clone(), s.candidate.clone())
        };
        [installed, self.packaged(), candidate]
            .into_iter()
            .flatten()
            .find(|e| self.installed_matches(e).is_ok())
            .context(VERSION)
    }
    async fn api_variable(&self, name: &str) -> Result<String> {
        let bytes = self
            .service_command("api", &["printenv", name])?
            .stdout(Stdio::piped())
            .start_for(self)?
            .capture()
            .await?;
        let value = std::str::from_utf8(&bytes)?;
        Ok(value.strip_suffix('\n').unwrap_or(value).to_owned())
    }
    async fn backup_secret(&self) -> Result<String> {
        let value = if self.cluster.is_some() {
            self.api_variable(SECRET).await?
        } else {
            self.secret()?
        };
        server_key(&value)?;
        Ok(value)
    }
    fn secret(&self) -> Result<String> {
        let info = root_metadata(&self.root)?;
        let secret = info["secrets"][SECRET].as_str().context(BAD)?;
        let text = fs::read_to_string(self.root.join(".env"))?;
        ensure!(
            text.lines()
                .filter(|line| crate::server_key::env_name(line) == SECRET)
                .eq([crate::server_key::assignment(secret).context(UNSUITABLE)?]),
            "Die Servereinstellungen stimmen nicht überein."
        );
        Ok(secret.to_owned())
    }
    fn key_contents(&self) -> Result<Vec<Vec<u8>>> {
        self.check_keys()?
            .iter()
            .map(|key| Ok(fs::read(self.root.join(key))?))
            .collect()
    }
    fn check_keys(&self) -> Result<&'static [&'static str]> {
        let paths = if self.cluster.is_some() && !self.root.join(KEYS[1]).try_exists()? {
            &KEYS[..1]
        } else {
            &KEYS[..]
        };
        for path in paths {
            let meta = fs::symlink_metadata(self.root.join(path))?;
            ensure!(meta.is_file() && meta.len() > 0, "Dienstschlüssel fehlt.");
        }
        Ok(paths)
    }
    fn secret_files(&self, secret: &str) -> Result<(Vec<u8>, String)> {
        let mut info = root_metadata(&self.root)?;
        let updated = replace_secret(&fs::read_to_string(self.root.join(".env"))?, secret)?;
        info["secrets"][SECRET] = json!(secret);
        let bytes = serde_json::to_vec(&info)?;
        ensure!(
            bytes.len() as u64 <= crate::server_key::INSTALL_FILE_LIMIT,
            UNSUITABLE
        );
        Ok((bytes, updated))
    }
    fn set_secret(&self, secret: &str) -> Result<()> {
        let (info, updated) = self.secret_files(secret)?;
        atomic(&self.root.join(".lumen-install.json"), &info)?;
        atomic(&self.root.join(".env"), updated.as_bytes())
    }
    fn database(&self, cmd: &[&str]) -> Result<Command> {
        self.service_command("db", cmd)
    }
    // Used both directly (including binary pipes) and as restic's --stdin-from-command.
    fn service_args(&self, service: &str, cmd: &[&str]) -> Result<Vec<String>> {
        let mut args = if let Some(cluster) = &self.cluster {
            let (part, container) = match service {
                "api" => ("app", "api"),
                "db" => ("db", "postgres"),
                _ => bail!(BAD),
            };
            vec![
                "kubectl".into(),
                "exec".into(),
                format!("--namespace={}", cluster.namespace),
                "-i".into(),
                format!("{}-{part}-0", cluster.name),
                "-c".into(),
                container.into(),
                "--".into(),
            ]
        } else {
            let mut args = vec!["docker".to_owned()];
            args.extend(self.compose_command(&self.root, &["exec", "-T", service])?);
            args
        };
        args.extend(cmd.iter().map(|s| s.to_string()));
        Ok(args)
    }
    fn service_command(&self, service: &str, cmd: &[&str]) -> Result<Command> {
        let args = self.service_args(service, cmd)?;
        let mut command = Command::new(&args[0]);
        self.backup_environment(&mut command).args(&args[1..]);
        Ok(command)
    }
    fn backup_environment<'a>(&self, cmd: &'a mut Command) -> &'a mut Command {
        cmd.env_clear()
            .env("PATH", &self.programs)
            .env("HOME", &self.home)
            .env("DOCKER_HOST", "unix:///var/run/docker.sock")
            .env("DOCKER_CONFIG", self.home.join("docker"))
            .envs(std::env::vars().filter(|(name, _)| name.starts_with("KUBERNETES_SERVICE_")))
            .current_dir(&self.root)
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true)
    }
    async fn database_tool(&self, args: &[&str]) -> Result<()> {
        let command = self.service_args("db", args)?;
        let args: Vec<_> = command[1..].iter().map(String::as_str).collect();
        self.command(&command[0], &args).await?;
        Ok(())
    }
    async fn backup_sql(&self, query: &str) -> Result<String> {
        self.sql_at("lumen", query).await
    }
    async fn sql_at(&self, name: &str, query: &str) -> Result<String> {
        let limit = self.minute * 2;
        let result = tokio::time::timeout(
            limit,
            self.database(&[
                "psql",
                "-XqAt",
                "-U",
                "lumen",
                "-d",
                name,
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                &format!("SET statement_timeout = {}", limit.as_millis()),
                "-c",
                query,
            ])?
            .stdout(Stdio::piped())
            .start_for(self)?
            .capture(),
        )
        .await
        .context("Die Datenbankprüfung antwortet nicht.")?
        .context("Die Datenbankprüfung ist fehlgeschlagen.")?;
        Ok(String::from_utf8(result)?.trim().to_owned())
    }
    async fn database_contract(&self) -> Result<Value> {
        // No role dump. Compare the package schema, relation ownership, grants
        // and row security after loading it with the fresh installation's roles.
        let result = self
            .backup_sql(include_str!("../sql/backup-contract.sql"))
            .await?;
        Ok(serde_json::from_str(&result)?)
    }
    async fn init_backup(&self, mut target: Target) -> Result<Sheet> {
        target.allocate()?;
        let (host, key) = self.backup_identity()?;
        let mut sheet = Sheet {
            format: target.format(),
            target,
            host,
            key,
            // Sheets of earlier versions named the storage that was not saved.
            external: Vec::new(),
            repository: String::new(),
        };
        sheet.repository = {
            let repo = ResticRepo::new(self, &sheet)?;
            repo.restic(&["init"]).await?;
            repo.identity().await?
        };
        Ok(sheet)
    }
    fn journal(&self) -> PathBuf {
        self.home.join("server-restore.json")
    }
    pub(crate) fn restoring(&self) -> Result<bool> {
        Ok(self.journal().try_exists()?)
    }
}

pub(crate) async fn run(root: PathBuf, input: &[u8]) -> Result<Value> {
    let action: Action = serde_json::from_slice(input).ok().context(BAD)?;
    let process = crate::renewal::process_file(&root)?;
    process.try_lock().context(BUSY)?;
    let rt = Runtime::open(root)?;
    let _guard = rt.host_lock_synced(None)?;
    {
        let state = rt.state.lock().unwrap();
        ensure!(
            !state.switch_pending() && state.plan.is_none() && state.renewal.is_none(),
            BUSY
        );
    }
    rt.verify_installation().await?;
    if rt.restoring()? {
        ensure!(
            matches!(
                action,
                Action::Restore { .. } | Action::Cancel | Action::List { .. }
            ),
            BUSY
        );
    }
    match action {
        Action::Init { target } => {
            let sheet = rt.init_backup(target).await?;
            if matches!(&sheet.target,Target::S3(s3) if s3.endpoint.starts_with("http://")) {
                eprintln!(
                    "Die Sicherung ist verschlüsselt, die HTTP-Verbindung zum Speicher ist ungeschützt."
                );
            }
            sheet.export()
        }
        Action::Cancel => rt.cancel_restore().await,
        Action::Due => {
            drop(_guard);
            Arc::new(rt).once().await
        }
        Action::Restore { sheet, id } => rt.restore_selected(&sheet, &id).await,
        Action::List { ref sheet } => ResticRepo::open(&rt, sheet).await?.stands().await,
        Action::Save { ref sheet } => {
            rt.check_sheet(sheet)?;
            ResticRepo::open(&rt, sheet).await?.save_server(false).await
        }
    }
}

fn folder(root: &Path, name: &str) -> Result<PathBuf> {
    let dir = root.join(name);
    ensure!(
        fs::symlink_metadata(&dir)?.is_dir() && fs::canonicalize(&dir)? == dir,
        "Ungültiger Datenordner."
    );
    Ok(dir)
}

#[cfg(test)]
pub(super) mod tests {
    use super::*;

    /// Gives the fixture a signing key, makes a signed release of `schema` the installed one and returns
    /// the signer.
    pub(in crate::runtime::server_backup) fn installed(
        rt: &mut Runtime,
        schema: u32,
    ) -> impl Fn(u32) -> Envelope + use<> {
        use ring::signature::{Ed25519KeyPair, KeyPair};
        let key = Ed25519KeyPair::from_seed_unchecked(&[4; 32]).unwrap();
        rt.config.public_key = BASE64_STANDARD.encode(key.public_key().as_ref());
        let images: crate::model::Images = ROLES
            .into_iter()
            .map(|role| {
                let image = format!("example.test/lumen/{role}@sha256:{}", "b".repeat(64));
                (role.to_owned(), image)
            })
            .collect();
        crate::model::write_images(&rt.root.join("images.env"), &images).unwrap();
        let signed = move |schema: u32| {
            let bytes = serde_json::to_vec(&json!({"images":images,"format":2,"sequence":schema,"version":schema.to_string(),"revision":"a".repeat(40),"schema":schema,"expires":1,"notes":""})).unwrap();
            Envelope {
                payload: BASE64_STANDARD.encode(&bytes),
                signature: BASE64_STANDARD.encode(key.sign(&bytes).as_ref()),
            }
        };
        let text = serde_json::to_vec(&signed(schema)).unwrap();
        atomic(&rt.root.join("installed-release.json"), &text).unwrap();
        signed
    }

    #[test]
    fn legacy_sheet_and_s3_arguments_are_stable() {
        let (rt, sheet) = schedule::tests::fixture("legacy-sheet");
        let original = json!({"endpoint":"http://local","bucket":"test","prefix":"ours","access":"a","secret":"s","region":"local"});
        assert!(matches!(sheet.target, Target::S3(_)));
        assert_eq!(serde_json::to_value(&sheet).unwrap()["target"], original);
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        let command = repo.command(&["snapshots"]);
        let cmd = command.as_std();
        assert!(cmd.get_args().eq([
            "--no-cache",
            "--json",
            "-o",
            "s3.bucket-lookup=path",
            "-o",
            "s3.region=local",
            "snapshots"
        ]));
        for (name, value) in [
            ("RESTIC_REPOSITORY", "s3:http://local/test/ours"),
            ("AWS_ACCESS_KEY_ID", "a"),
            ("AWS_SECRET_ACCESS_KEY", "s"),
        ] {
            assert!(
                cmd.get_envs()
                    .any(|(k, v)| k == name && v == Some(value.as_ref()))
            );
        }
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn sftp_probe_pins_before_login_and_sheet_has_no_password() {
        let Some(address) = std::env::var_os("LUMEN_TEST_SFTP") else {
            return;
        };
        let (address, port) = address.to_str().unwrap().rsplit_once(':').unwrap();
        let port = port.parse::<u16>().unwrap();
        let (mut rt, _) = schedule::tests::fixture("sftp-sheet");
        let restic = std::env::var("LUMEN_TEST_RESTIC").unwrap();
        fs::remove_file(rt.root.join("restic")).unwrap();
        std::os::unix::fs::symlink(restic, rt.root.join("restic")).unwrap();
        Arc::get_mut(&mut rt).unwrap().minute = Duration::from_secs(60);
        let _ = installed(Arc::get_mut(&mut rt).unwrap(), 1);
        let pin = rt
            .browser_backup(json!({"action":"host_key","address":address,"port":port}))
            .await;
        assert_eq!(pin["ok"], true, "{pin}");
        let mut target = json!({"kind":"sftp","address":address,"port":port,"prefix":"/","access":"fixture","secret":" synthetic access ","host_key":pin["data"]["host_key"],"fingerprint":pin["data"]["fingerprint"]});
        let check = |t: Value| rt.browser_backup(json!({"action":"check","target":t}));
        let result = check(target.clone()).await;
        assert_eq!(result["data"]["checked"], true, "{result}");
        let sheet = rt
            .init_backup(serde_json::from_value(target.clone()).unwrap())
            .await
            .unwrap();
        let exported = sheet.export().unwrap();
        assert_eq!(exported["format"], 2);
        assert!(exported["target"].get("secret").is_none());
        assert!(!exported.to_string().contains("synthetic"));
        assert!(
            exported["target"]["prefix"]
                .as_str()
                .unwrap()
                .starts_with('/')
        );
        assert!(
            ResticRepo::open(&rt, &sheet)
                .await
                .unwrap()
                .stands()
                .await
                .unwrap()
                .as_array()
                .unwrap()
                .is_empty()
        );
        target["prefix"] = json!("gone");
        assert_eq!(check(target.clone()).await["error"], device::MISSING);
        target["prefix"] = json!("");
        target["secret"] = json!("wrong");
        assert_eq!(check(target.clone()).await["error"], device::LOGIN);
        let wrong = format!(
            "ssh-ed25519 {}",
            BASE64_STANDARD
                .encode([b"\0\0\0\x0bssh-ed25519\0\0\0\x20".as_slice(), &[2; 32]].concat())
        );
        target["host_key"] = json!(wrong);
        target["fingerprint"] = json!(lumen_ssh_host_key::fingerprint(&wrong));
        assert_eq!(check(target).await["error"], device::KEY);
        fs::remove_dir_all(&rt.root).unwrap();
    }
    // restic repeats what a lost line interrupted: what rclone says on the way ends no run, and only names the cause of
    // one that restic gives up.
    #[tokio::test]
    async fn what_rclone_says_ends_a_run_only_when_restic_fails() {
        let (rt, sheet) = schedule::tests::fixture("lost-line");
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        let said = "echo 'rclone: 2026/01/01 ERROR : index/x: connection lost' >&2\nsleep 0.2";
        let restic = |end: String| {
            fs::write(
                rt.root.join("restic"),
                format!("#!/bin/sh\n{said}\n{end}\n"),
            )
            .unwrap()
        };
        restic(format!(
            r#"echo '{{"message_type":"summary","snapshot_id":"{}"}}'"#,
            "b".repeat(64)
        ));
        repo.restic(&["restore", "latest"]).await.unwrap();
        repo.backup("run:x", "db", &["x"], None).await.unwrap();
        for end in [
            "exit 1",
            r#"echo '{"message_type":"error"}' >&2; sleep 0.2; exit 1"#,
        ] {
            restic(end.into());
            for error in [
                repo.restic(&["restore", "latest"]).await.unwrap_err(),
                repo.backup("run:x", "db", &["x"], None).await.unwrap_err(),
            ] {
                assert_eq!(
                    error.downcast_ref::<&str>(),
                    Some(&device::OFFLINE),
                    "{error:#}"
                );
            }
        }
        // rclone's notice on every start is no error of a source file: one that vanished while it was saved stays that.
        let file = rt.root.join("app/gone");
        let row = json!({"message_type":"error","item":file,
            "error":{"message":format!("lstat {}: no such file or directory", file.display())}});
        let notice = r#"rclone: 2026/01/01 NOTICE: Config file "/x" not found - using defaults"#;
        fs::write(
            rt.root.join("restic"),
            format!(
                "#!/bin/sh\necho '{notice}' >&2\necho '{row}' >&2\necho '{{\"message_type\":\"summary\",\"snapshot_id\":\"{}\"}}'\nexit 3\n",
                "c".repeat(64)
            ),
        )
        .unwrap();
        repo.backup("run:x", "before", &["x"], None).await.unwrap();
        fs::remove_dir_all(&rt.root).unwrap();
    }

    // A rehearsal with a gap runs every night and reads only what the save has not proven; the weekly one reads all.
    #[test]
    fn only_a_rehearsal_with_a_gap_skips_proven_histories() {
        let (rt, sheet) = crate::runtime::server_backup::schedule::tests::fixture("rehearsal-note");
        fs::create_dir_all(rt.backup_dir()).unwrap();
        let note = rt
            .backup_dir()
            .join(format!("{}.histories", sheet.repository));
        fs::write(note, r#"{"app/engines/u/history":1}"#).unwrap();
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        assert!(repo.known_histories(false).is_empty());
        assert_eq!(repo.known_histories(true).len(), 1);
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[test]
    fn recovery_accepts_signed_older_schemas_but_not_newer_or_forged() {
        let mut rt = Arc::into_inner(crate::tests::data_folder("recovery-schema", 1)).unwrap();
        let signed = installed(&mut rt, 480);
        rt.release_matches(&signed(480)).unwrap();
        let mut older = signed(479);
        rt.release_matches(&older).unwrap();
        assert!(rt.release_matches(&signed(481)).is_err());
        older.signature = signed(480).signature;
        assert!(rt.release_matches(&older).is_err());
        fs::remove_dir_all(rt.root).unwrap();
    }

    #[tokio::test]
    async fn the_list_is_one_call_and_names_a_missing_proof_of_this_server() {
        let (mut rt, sheet) = schedule::tests::fixture("one-call-list");
        let rows: Vec<Value> = [(1, 7), (2, 9)]
            .into_iter()
            .flat_map(|(run, schema)| {
                let host = sheet.host.clone();
                ["commit", "before", "db", "after"].into_iter().enumerate().map(move |(i, part)| {
                    let mut tags = vec!["lumen-server".into(), format!("run:{run}"), format!("part:{part}")];
                    if part == "commit" {
                        tags.extend([format!("version:{schema}.0"), format!("schema:{schema}"), "gaps:2".into(), "size:4096".into()]);
                    }
                    json!({"id":format!("{:064x}", run * 10 + i),"hostname":host,"time":format!("2026-01-0{run}T00:00:00Z"),"tags":tags})
                })
            })
            .collect();
        fs::write(rt.root.join("rows"), json!(rows).to_string()).unwrap();
        // Without this server's own proof no snapshot can be judged, so none is called newer.
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        assert_eq!(repo.stands().await.unwrap_err().to_string(), VERSION);
        drop(repo);
        let _ = installed(Arc::get_mut(&mut rt).unwrap(), 8);
        fs::write(rt.root.join("calls"), "").unwrap();
        let list = ResticRepo::new(&rt, &sheet)
            .unwrap()
            .stands()
            .await
            .unwrap();
        assert_eq!(
            fs::read_to_string(rt.root.join("calls")).unwrap(),
            "snapshots\n"
        );
        assert_eq!(
            list,
            json!([
                {"id":format!("{:064x}", 20),"time":"2026-01-02T00:00:00Z","size":4096,"version":"9.0","compatible":false,"missing":2,"left":[]},
                {"id":format!("{:064x}", 10),"time":"2026-01-01T00:00:00Z","size":4096,"version":"7.0","compatible":true,"missing":2,"left":[]},
            ])
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn the_first_key_copy_leaves_out_what_was_set_aside() {
        let (mut rt, sheet) = schedule::tests::fixture("seed-excludes");
        let _ = installed(Arc::get_mut(&mut rt).unwrap(), 1);
        for tree in TREES {
            fs::create_dir_all(rt.root.join(tree)).unwrap();
        }
        for (file, content) in [
            ("keys/key", "current"),
            ("keys/meetings/key", "current"),
            (".env", &format!("{SECRET}=\"{}\"\n", "c".repeat(64))),
            (
                ".lumen-install.json",
                &json!({"format":1,"host_dir":rt.root,"name":"test","secrets":{SECRET:"c".repeat(64)}})
                    .to_string(),
            ),
            ("rows", "[]"),
            ("reply", r#"{"services":{}}"#),
            // The first backup call ends the run.
            ("restic", "#!/bin/sh\necho \"$@\" >> calls\ncase \"$7\" in cat) cat repository;; snapshots) cat rows;; backup) exit 1;; esac\n"),
        ] {
            fs::create_dir_all(rt.root.join(file).parent().unwrap()).unwrap();
            fs::write(rt.root.join(file), content).unwrap();
        }
        // An incomplete installation must be rejected before transferring the key seed.
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        assert!(repo.save_server(false).await.is_err());
        assert!(!rt.root.join("calls").exists());
        let marker = rt.root.join(".lumen-install.json");
        let mut metadata = root_metadata(&rt.root).unwrap();
        metadata["origin"] = json!("https://server.example.test");
        fs::write(marker, metadata.to_string()).unwrap();
        let error = repo.save_server(false).await.unwrap_err();
        let calls = fs::read_to_string(rt.root.join("calls")).unwrap_or_default();
        let seed = calls
            .lines()
            .find(|line| line.contains("part:seed-keys"))
            .unwrap_or_else(|| panic!("{error:#}"));
        assert!(
            seed.contains("--exclude keys/.before-restore") && seed.ends_with(" keys"),
            "{seed}"
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[test]
    fn only_the_page_configures_a_target() {
        let (rt, sheet) = schedule::tests::fixture("no-inner-configure");
        // It connected a sheet without the retention review.
        let request = json!({"action":"configure","sheet":sheet,"name":"test"});
        assert!(serde_json::from_value::<Action>(request).is_err());
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[test]
    fn local_http_is_allowed_but_credentials_and_paths_are_not() {
        assert_eq!(origin("http://nas:9000/").unwrap(), "http://nas:9000");
        assert_eq!(origin("https://s3.test").unwrap(), "https://s3.test");
        assert_eq!(origin("HTTPS://NAS:443/").unwrap(), "https://nas");
        assert_eq!(origin("http://[::1]:9000/").unwrap(), "http://[::1]:9000");
        for s in [
            "http://user@host",
            "https://name:p@host",
            "file:///tmp",
            "http://host/bucket",
            "https://host?secret",
            "https://host/bucket/..",
            "https:///missing",
            "https://host/%2e",
            "http://host:invalid",
            "https://host:",
            "https:host://other",
            "http:user:password@host://other",
            "https:host?query://other",
            "https:/path://host",
        ] {
            assert!(origin(s).is_err());
        }
    }

    #[test]
    fn only_the_selected_complete_run_on_the_sheet_host_counts() {
        let id = "a".repeat(64);
        let mut rows:Vec<_>=["commit","before","db","after"].iter().enumerate().map(|(i,part)|
            json!({"id":format!("{:x}",10+i).repeat(64),"hostname":"ours","time":"2026-01-01T00:00:00Z","tags":["lumen-server","run:one",format!("part:{part}")]})).collect();
        assert!(parts(&rows, "foreign", &id).is_err());
        assert!(parts(&rows, "ours", &"b".repeat(64)).is_err());
        assert_eq!(parts(&rows, "ours", &id).unwrap()["db"], "c".repeat(64));
        rows[2]["time"] = json!("2025-12-01T00:00:00Z");
        assert_eq!(
            database_row(&rows, "ours", &id).unwrap()["time"],
            "2025-12-01T00:00:00Z"
        );
        rows[3]["tags"][1] = json!("run:two");
        assert!(parts(&rows, "ours", &id).is_err());
        rows[3]["tags"][1] = json!("run:one");
        rows.push(rows[3].clone());
        assert!(parts(&rows, "ours", &id).is_err());
    }

    #[tokio::test]
    async fn both_installations_preserve_the_server_key() {
        let (rt, _) = schedule::tests::fixture("server-keys");
        let path = rt.root.join(".lumen-install.json");
        let mut metadata = root_metadata(&rt.root).unwrap();
        for key in [
            "a".repeat(31),
            "a".repeat(32),
            BASE64_STANDARD.encode([255; 32]),
            "Az_-".repeat(16),
        ] {
            metadata["secrets"][SECRET] = json!(key);
            fs::write(&path, metadata.to_string()).unwrap();
            fs::write(rt.root.join(".env"), format!("{SECRET}=\"{key}\"\n")).unwrap();
            let result = rt.backup_secret().await;
            if key.len() < 32 {
                assert!(result.is_err());
            } else {
                assert!(result.unwrap() == key);
            }
        }
        fs::write(rt.root.join("docker"), "#!/bin/sh\nprintf 'line\\n\\n'\n").unwrap();
        assert_eq!(rt.api_variable(SECRET).await.unwrap(), "line\n");
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[test]
    fn only_the_server_key_moves_to_the_new_host() {
        let text = format!(
            "LUMEN_SECRET_KEY=\"{}\"\nLUMEN_SETUP_TOKEN=\"local\"\nEXTRA=yes\n",
            "a".repeat(64)
        );
        let key = "b".repeat(64);
        let changed = replace_secret(&text, &key).unwrap();
        assert_eq!(changed, text.replace(&"a".repeat(64), &key));
        assert_eq!(replace_secret(&changed, &key).unwrap(), changed);
        assert!(replace_secret(&text, "bad\nline").is_err());
        assert!(replace_secret(&(text.clone() + &text), &key).is_err());
    }
}
