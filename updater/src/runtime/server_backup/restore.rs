//! Recovery of a single, explicitly selected run into an empty package.
use super::objects::{Stored, Wanted, holds};
use super::*;
use tokio::io::{AsyncBufReadExt, BufReader};

// Moving only renames originals. Writing owns only the incoming copy. After
// Opening is committed, even a failed web restart may already have accepted
// writes: the only safe retry is to open again, never to restore or clear.
#[derive(Serialize, Deserialize, PartialEq, Eq)]
enum Phase {
    Closing,
    Moving,
    Returning,
    Writing,
    Cancelling,
    Opening,
    OpeningEmpty,
}
#[derive(Serialize, Deserialize)]
struct Restore {
    selection: String,
    phase: Phase,
    fresh_secret: String,
    #[serde(default)]
    saved: BTreeMap<String, String>,
    /// Host and key of the restored backup. They become this installation's own only once Opening is stored.
    #[serde(default)]
    identity: Option<(String, String)>,
    /// The files of external storage did not fit: their destinations stay as they were.
    #[serde(default)]
    outside_left: bool,
}
impl Restore {
    fn persist(&self, rt: &Runtime) -> Result<()> {
        atomic(&rt.journal(), &serde_json::to_vec(self)?)
    }
}

fn clear_partial(dir: &Path) -> Result<()> {
    for entry in fs::read_dir(dir)? {
        let item = entry?;
        if item.file_name() == BEFORE {
            continue;
        }
        if item.file_type()?.is_dir() {
            fs::remove_dir_all(item.path())?;
        } else {
            fs::remove_file(item.path())?;
        }
    }
    Ok(())
}

// Finished recordings waiting for Drive are the only copy. Filing them
// privately is safe even if the previous host already shared them in chat.
fn private_recordings(app: &Path) -> Result<()> {
    let root = app.join("meeting-recordings");
    if !root.try_exists()? {
        return Ok(());
    }
    for entry in fs::read_dir(folder(app, "meeting-recordings")?)? {
        let entry = entry?;
        ensure!(entry.file_type()?.is_dir(), DIFFERENT);
        let path = entry.path().join("meta.json");
        if !path.try_exists()? {
            continue;
        }
        let info = fs::symlink_metadata(&path)?;
        ensure!(info.is_file(), DIFFERENT);
        let mut metadata: Value = serde_json::from_slice(&fs::read(&path)?)?;
        ensure!(metadata["over"].is_boolean(), DIFFERENT);
        metadata["recovered"] = json!(true);
        metadata["over"] = json!(true);
        atomic(&path, &serde_json::to_vec(&metadata)?)?;
        chown(&path, Some(info.uid()), Some(info.gid()))?;
    }
    Ok(())
}

fn restore_tree_for(name: &str, source: &str, target: &str) -> bool {
    name != "caddy-data" || (!source.is_empty() && source == target)
}

const BEFORE: &str = ".before-restore";

#[derive(Debug)]
pub(super) struct Immovable(String);

/// Files a stand should hold and the repository no longer gives back.
#[derive(Debug)]
pub(super) struct Lost(Vec<String>);
impl std::fmt::Display for Lost {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "In der Sicherung fehlen Dateien dieses Stands ({}), zum Beispiel: {}. Versuche es noch einmal oder wähle einen anderen Stand.",
            self.0.len(),
            self.0[..self.0.len().min(3)].join(", ")
        )
    }
}
impl std::error::Error for Lost {}

#[derive(Debug)]
pub(super) struct MissingSpace(pub(super) u64);
impl std::fmt::Display for MissingSpace {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "Für das Zurückholen fehlen {} GB Speicherplatz. Gib Platz frei und versuche es erneut.",
            self.0.div_ceil(1_000_000_000)
        )
    }
}
impl std::error::Error for MissingSpace {}
impl std::fmt::Display for Immovable {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "„{}“ lässt sich nicht verschieben. Prüfe den Einhängepunkt.",
            self.0
        )
    }
}
impl std::error::Error for Immovable {}

// mountinfo quotes whitespace and backslashes, including in the package path.
// A whole tree may be mounted separately. Its descendants must move with it.
fn movable(dir: &Path, mounts: &str) -> Result<()> {
    let encoded = dir
        .to_string_lossy()
        .replace('\\', "\\134")
        .replace(' ', "\\040")
        .replace('\t', "\\011")
        .replace('\n', "\\012");
    for field in mounts
        .lines()
        .filter_map(|line| line.split_whitespace().nth(4))
    {
        if let Ok(relative) = Path::new(field).strip_prefix(&encoded)
            && !relative.as_os_str().is_empty()
        {
            return Err(Immovable(format!(
                "{}/{}",
                dir.file_name().unwrap().to_string_lossy(),
                relative.display()
            ))
            .into());
        }
    }
    Ok(())
}

fn move_entries(from: &Path, to: &Path, save: bool) -> Result<()> {
    for entry in fs::read_dir(from)? {
        let item = entry?;
        if save && item.file_name() == BEFORE {
            continue;
        }
        let target = to.join(item.file_name());
        let failure = || Immovable(item.file_name().to_string_lossy().into_owned());
        if fs::symlink_metadata(&target).is_ok() {
            return Err(failure().into());
        }
        fs::rename(item.path(), target).with_context(failure)?;
    }
    fs::File::open(to)?.sync_all()?;
    fs::File::open(from)?.sync_all()?;
    Ok(())
}

impl Restore {
    // Journal the exact destinations first. Never merge with an earlier copy.
    fn plan_moves(&mut self, rt: &Runtime, keep_proxy: bool) -> Result<()> {
        let mounts = fs::read_to_string("/proc/self/mountinfo")?;
        for name in TREES {
            if name == "caddy-data" && keep_proxy {
                continue;
            }
            let dir = folder(&rt.root, name)?;
            movable(&dir, &mounts)?;
            let destination = match fs::symlink_metadata(dir.join(BEFORE)) {
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => BEFORE.to_owned(),
                Ok(m) if m.is_dir() => format!("{BEFORE}/{}", nonce()?),
                _ => return Err(Immovable(format!("{name}/{BEFORE}")).into()),
            };
            self.saved.insert(name.into(), destination);
        }
        self.phase = Phase::Moving;
        self.persist(rt)
    }
    fn move_aside(&self, rt: &Runtime) -> Result<()> {
        use std::os::unix::fs::DirBuilderExt;
        for (name, rel) in &self.saved {
            let dir = folder(&rt.root, name)?;
            if let Err(err) = fs::DirBuilder::new().mode(0o700).create(dir.join(rel))
                && err.kind() != std::io::ErrorKind::AlreadyExists
            {
                return Err(err.into());
            }
            let dest = folder(&dir, rel)?;
            sync_parent(&dest)?;
            move_entries(&dir, &dest, true)?;
        }
        Ok(())
    }
    fn put_back(&self, rt: &Runtime) -> Result<()> {
        for (name, rel) in &self.saved {
            let dir = folder(&rt.root, name)?;
            if !dir.join(rel).try_exists()? {
                continue;
            }
            let dest = folder(&dir, rel)?;
            move_entries(&dest, &dir, false)?;
            fs::remove_dir(&dest)?;
            sync_parent(&dest)?;
        }
        Ok(())
    }
}

impl Runtime {
    pub(super) async fn restore_selected(&self, sheet: &Sheet, id: &str) -> Result<Value> {
        validate_id(id)?;
        if self.restoring()? {
            let job = self.restore_state()?;
            ensure!(
                job.selection == format!("{}/{}/{}", sheet.repository, sheet.host, id),
                DIFFERENT
            );
            if job.phase == Phase::Opening {
                return self.open_restore(&job).await;
            }
        }
        let repo = ResticRepo::open(self, sheet).await?;
        repo.restore_server(id).await
    }

    pub(in crate::runtime::server_backup) async fn finish_browser_restore(&self) -> Result<()> {
        let job = self.restore_state()?;
        if matches!(job.phase, Phase::Opening | Phase::OpeningEmpty) {
            self.open_restore(&job).await?;
        } else {
            self.cancel_restore().await?;
        }
        Ok(())
    }
    pub(crate) async fn resume_opening(&self) -> Result<()> {
        if self.browser_restoring() {
            if self.restoring()? {
                self.finish_browser_restore().await?;
            }
            return self.interrupted_restore();
        }
        if self.restoring()? {
            let job = self.restore_state()?;
            ensure!(
                matches!(job.phase, Phase::Opening | Phase::OpeningEmpty),
                "Die Serversicherung muss zuerst fertig zurückgeholt oder abgebrochen werden."
            );
            self.open_restore(&job).await?;
        }
        Ok(())
    }
    pub(super) fn installation_origin(&self) -> Result<String> {
        if let Some(cluster) = &self.cluster {
            return origin(&cluster.origin);
        }
        origin(
            root_metadata(&self.root)?["origin"]
                .as_str()
                .context(NOT_EMPTY)?,
        )
    }
    fn restore_state(&self) -> Result<Restore> {
        serde_json::from_slice(&fs::read(self.journal())?)
            .ok()
            .context("Die Wiederherstellungsphase fehlt.")
    }
    pub(super) async fn ensure_empty(&self) -> Result<()> {
        let empty = self
            .backup_sql(
                "SELECT NOT EXISTS(SELECT FROM users)
                AND NOT EXISTS(SELECT FROM files) AND NOT EXISTS(SELECT FROM storage_objects)",
            )
            .await?;
        ensure!(empty == "t", NOT_EMPTY);
        Ok(())
    }
    // Keep the installed API image, service key, volumes and database
    // configuration. This one-shot command has only the internal DB network.
    async fn migrate_restored(&self) -> Result<()> {
        let file = self.home.join("restore-migrate.yaml");
        atomic(
            &file,
            b"services:\n  api:\n    networks: !override [private]\n",
        )?;
        self.compose(&[
            "-f",
            file.to_str().context(BAD)?,
            "run",
            "--rm",
            "--no-deps",
            "--pull",
            "never",
            "-T",
            "--entrypoint",
            "/usr/local/bin/lumen-backend",
            "api",
            "migrate",
        ])
        .await?;
        Ok(())
    }

    async fn close_for_restore(&self, job: &mut Restore, keep_proxy: bool) -> Result<()> {
        if job.phase == Phase::Closing {
            // If power failed while stopping the old, still empty package, bring
            // up only what is needed to repeat the two probes under maintenance.
            self.compose(&["up", "-d", "--wait", "db", "api"]).await?;
            self.verify_maintenance_protocol().await?;
            self.ensure_empty().await?;
            ensure!(self.idle().await?, BUSY);
            atomic(&self.root.join("updater-api/maintenance"), b"restore\n")?;
            ensure!(self.idle().await?, BUSY);
            self.ensure_empty().await?;
        }
        self.stop_web().await?;
        self.compose(&[
            "stop",
            "--timeout",
            "-1",
            "worker",
            "code-runtime",
            "api",
            "rest",
        ])
        .await?;
        self.stop_meeting_service().await?;
        self.compose(&["up", "-d", "--wait", "db"]).await?;
        if job.phase == Phase::Closing {
            // A setup request could have won the last race. Recheck after stop.
            self.ensure_empty().await?;
            job.plan_moves(self, keep_proxy)?;
        }
        if job.phase == Phase::Moving {
            job.move_aside(self)?;
            job.phase = Phase::Writing;
            job.persist(self)?;
        }
        ensure!(
            self.root.join("updater-api/maintenance").try_exists()?,
            BUSY
        );
        self.compose(&[
            "exec",
            "-T",
            "db",
            "dropdb",
            "-U",
            "lumen",
            "--if-exists",
            "lumen",
        ])
        .await?;
        for tree in TREES {
            if !job.saved.contains_key(tree) && !job.saved.is_empty() {
                continue;
            }
            clear_partial(&folder(&self.root, tree)?)?;
        }
        Ok(())
    }
    async fn open_restore(&self, job: &Restore) -> Result<Value> {
        ensure!(
            matches!(job.phase, Phase::Opening | Phase::OpeningEmpty),
            BUSY
        );
        if let (Phase::Opening, Some((host, key))) = (&job.phase, &job.identity) {
            self.adopt_backup(host, key)?;
        }
        self.reopen().await?;
        fs::remove_file(self.journal())?;
        sync_parent(&self.journal())?;
        Ok(json!({"restored":job.phase==Phase::Opening,"cancelled":job.phase==Phase::OpeningEmpty}))
    }
    pub(super) async fn cancel_restore(&self) -> Result<Value> {
        let mut job = self.restore_state()?;
        ensure!(
            job.phase != Phase::Opening,
            "Der Stand ist schon übernommen."
        );
        if matches!(job.phase, Phase::Writing | Phase::Cancelling) {
            job.phase = Phase::Cancelling;
            job.persist(self)?;
            self.close_for_restore(&mut job, false).await?;
            self.compose(&["exec", "-T", "db", "createdb", "-U", "lumen", "lumen"])
                .await?;
            job.phase = Phase::Returning;
            job.persist(self)?;
        }
        if job.phase == Phase::Moving {
            job.phase = Phase::Returning;
            job.persist(self)?;
        }
        if job.phase == Phase::Returning {
            self.set_secret(&job.fresh_secret)?;
            job.put_back(self)?;
            // Compatibility with pre-journal recovery jobs.
            if job.saved.is_empty() {
                for name in ["app/code-projects", "app/code-runtime"] {
                    let dir = self.root.join(name);
                    fs::create_dir(&dir)?;
                    fs::set_permissions(&dir, fs::Permissions::from_mode(0o700))?;
                    chown(&dir, Some(10001), Some(10001))?;
                }
            }
            self.validate(false, false).await?;
            self.ensure_empty().await?;
        }
        job.phase = Phase::OpeningEmpty;
        job.persist(self)?;
        self.open_restore(&job).await
    }
}

impl ResticRepo<'_> {
    // Account for each destination filesystem exactly once, including a separate
    // PostgreSQL disk. Stream the tree: a server can have millions of objects.
    // Refuses where the stand does not fit. `false` where only the files of external storage do not: they can stay
    // where they are, and the server comes back without them.
    async fn space(
        &self,
        id: &str,
        config: &Configuration,
        objects: &[(Wanted, String)],
    ) -> Result<bool> {
        let mut need = self.of_stand(|| self.tree_usage(id)).await?;
        need.insert("db", config.database_bytes);
        for (path, bytes) in &config.fallback {
            ensure!(inventory::safe_fallback(path), DIFFERENT);
            let total = need
                .get_mut(path.split('/').next().context(DIFFERENT)?)
                .context(DIFFERENT)?;
            *total = total.saturating_add(*bytes);
        }
        if !objects.is_empty() {
            let mut all = need.clone();
            if let Some(app) = all.get_mut("app") {
                *app = objects
                    .iter()
                    .fold(*app, |total, (o, _)| total.saturating_add(o.stored()));
            }
            match self.reserve(all).await {
                Ok(()) => return Ok(true),
                Err(error) if error.is::<MissingSpace>() => {}
                Err(error) => return Err(error),
            }
        }
        self.reserve(need).await?;
        Ok(objects.is_empty())
    }
    async fn tree_usage(&self, id: &str) -> Result<BTreeMap<&'static str, u64>> {
        let mut need = BTreeMap::new();
        for name in TREES {
            need.insert(name, 0u64);
        }
        let mut child = self
            .command(&["ls", id])
            .stdout(Stdio::piped())
            .start_for(self.runtime)?;
        let mut lines = BufReader::new(child.stdout.take().unwrap()).lines();
        let mut roots = BTreeSet::new();
        let mut keys = BTreeSet::new();
        while let Some(line) = lines.next_line().await? {
            let row: Value = serde_json::from_str(&line).ok().context(DIFFERENT)?;
            let Some(path) = row["path"].as_str() else {
                continue;
            };
            let path = path.strip_prefix('/').context(DIFFERENT)?;
            let name = path.split('/').next().context(DIFFERENT)?;
            ensure!(
                TREES.contains(&name) && path.split('/').nth(1) != Some(BEFORE),
                DIFFERENT
            );
            if name == path && row["type"] == "dir" {
                roots.insert(name.to_owned());
            }
            if KEYS.contains(&path) {
                ensure!(
                    row["type"] == "file" && row["size"].as_u64().is_some_and(|n| n > 0),
                    DIFFERENT
                );
                keys.insert(path.to_owned());
            }
            if row["type"] == "file" {
                let size = row["size"].as_u64().unwrap_or(0);
                let bytes = need.get_mut(name).context(DIFFERENT)?;
                *bytes = bytes.saturating_add(size);
            }
        }
        // A tree restic cannot read is not a stand with parts missing.
        ensure!(
            child.wait().await?.success(),
            "Die Serversicherung konnte nicht abgeschlossen werden."
        );
        ensure!(
            keys.contains(KEYS[0]) && roots.len() == TREES.len(),
            DIFFERENT
        );
        Ok(need)
    }

    pub(super) async fn reserve(&self, need: BTreeMap<&str, u64>) -> Result<()> {
        let rt = self.runtime;
        // The probe checks only the running database. It has no local directory in a cluster.
        let (output, required) = if need.len() == 1
            && (need.contains_key("db") || rt.cluster.is_some() && need.contains_key("updater"))
        {
            let (service, mount) = if need.contains_key("db") {
                ("db", "/var/lib/postgresql")
            } else {
                // Both disk-backed emptyDirs live on the application node. The updater image has no shell or df.
                ("api", "/tmp")
            };
            let child = rt
                .service_command(service, &["df", "-Pk", mount])?
                .stdout(Stdio::piped())
                .start_for(rt)?;
            (
                String::from_utf8(child.capture().await?)?,
                need.into_values().collect::<Vec<_>>(),
            )
        } else {
            let images = read_images(&rt.root.join("images.env"))?;
            let mut volumes: BTreeMap<u64, (String, u64)> = BTreeMap::new();
            for (name, bytes) in need {
                let path = folder(&rt.root, name)?;
                let entry = volumes
                    .entry(fs::metadata(path)?.dev())
                    .or_insert((format!("/install/{name}"), 0));
                entry.1 = entry.1.saturating_add(bytes);
            }
            let mount = format!("{}:/install:ro", rt.root.display());
            let mut args = vec![
                "run",
                "--rm",
                "--pull=never",
                "--network=none",
                "--read-only",
                "-v",
                &mount,
                "--entrypoint",
                "df",
                &images["db"],
                "-Pk",
            ];
            args.extend(volumes.values().map(|(dir, _)| dir.as_str()));
            (
                rt.docker(&args).await?,
                volumes.into_values().map(|(_, n)| n).collect(),
            )
        };
        let mut rows = output.lines().skip(1);
        let mut shortfall = 0u64;
        for required in required {
            let cols: Vec<_> = rows
                .next()
                .context("Platzprüfung fehlt.")?
                .split_whitespace()
                .collect();
            let bytes = |i: usize| -> Result<u64> {
                Ok(cols
                    .get(i)
                    .context("Platzprüfung fehlt.")?
                    .parse::<u64>()?
                    .saturating_mul(1024))
            };
            let floor = (bytes(1)? / 10).clamp(2 << 30, 10 << 30);
            let missing = required.saturating_add(floor).saturating_sub(bytes(3)?);
            shortfall = shortfall.saturating_add(missing);
        }
        ensure!(shortfall == 0, MissingSpace(shortfall));
        Ok(())
    }

    /// The files of external storage the stand's repository holds for its database, each with its snapshot. Refuses
    /// where one the stand does not name as missing is no longer there: before anything is emptied.
    async fn restorable(
        &self,
        database: &str,
        config: &Configuration,
    ) -> Result<(Vec<(Wanted, String)>, Stored)> {
        // The stand says it, not what the repository happens to list: portions that are gone are then noticed.
        if !config.outside {
            return Ok(Default::default());
        }
        let whole = &config.missing;
        let mut found = self.inventory(database).await?;
        found.leave(whole);
        let stored = if found.external.is_empty() {
            Default::default()
        } else {
            self.stored_objects().await?
        };
        let lost = found.lost(&stored, whole);
        ensure!(lost.is_empty(), Lost(lost));
        let wanted = found
            .external
            .into_iter()
            .filter(|object| holds(&stored, object))
            .map(|object| {
                let snapshot = stored[&object.path()].0.clone();
                (object, snapshot)
            })
            .collect();
        Ok((wanted, stored))
    }

    pub(super) async fn load_database(&self, id: &str, probe: Option<&str>) -> Result<()> {
        let mut dump = self
            .command(&["dump", id, "/database.dump"])
            .stdout(Stdio::piped())
            .start_for(self.runtime)?;
        let mut args = vec!["pg_restore", "-U", "lumen", "--exit-on-error"];
        if let Some(name) = probe {
            ensure!(name.starts_with("lumen_probe_"), DIFFERENT);
            args.extend(["-d", name]);
        } else {
            args.extend(["--create", "-d", "postgres"]);
        }
        let mut pg = self
            .runtime
            .database(&args)?
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .start_for(self.runtime)?;
        tokio::io::copy(
            &mut dump.stdout.take().unwrap(),
            &mut pg.stdin.take().unwrap(),
        )
        .await?;
        let (read, written) = tokio::try_join!(dump.wait(), pg.wait())?;
        ensure!(
            read.success() && written.success(),
            "Die Datenbank konnte nicht eingelesen werden."
        );
        Ok(())
    }

    pub(super) async fn restore_server(&self, id: &str) -> Result<Value> {
        validate_id(id)?;
        let rt = self.runtime;
        let selection = format!("{}/{}/{}", self.sheet.repository, self.sheet.host, id);
        let mut job = if rt.restoring()? {
            let existing = rt.restore_state()?;
            ensure!(existing.selection == selection, DIFFERENT);

            ensure!(
                matches!(
                    existing.phase,
                    Phase::Closing | Phase::Moving | Phase::Writing
                ),
                BUSY
            );
            existing
        } else {
            rt.ensure_empty().await?;
            ensure!(!rt.root.join("updater-api/maintenance").try_exists()?, BUSY);
            Restore {
                phase: Phase::Closing,
                selection,
                fresh_secret: rt.secret()?,
                saved: BTreeMap::new(),
                identity: None,
                outside_left: false,
            }
        };
        let selected = parts(&self.rows().await?, &self.sheet.host, id)?;
        let mut found = None;
        let config = self.of_stand(|| self.configuration(id)).await?;
        rt.release_matches(&config.release)?;
        rt.secret_files(&config.secret)?;
        if job.phase == Phase::Closing {
            // No pulling an image while the target is already emptying.
            let images = read_images(&rt.root.join("images.env"))?;
            let mut check = vec!["image", "inspect", "--format", "{{.Id}}"];
            check.extend(ROLES.iter().map(|r| images[*r].as_str()));
            rt.docker(&check).await.context(VERSION)?;
            ensure!(rt.proton_services().await?.is_empty(), NOT_EMPTY);
            let (mut objects, stored) = self.restorable(&selected["db"], &config).await?;
            job.outside_left = !self.space(&selected["after"], &config, &objects).await?;
            if job.outside_left {
                objects.clear();
            }
            found = Some((objects, stored));
        }
        let retry = job.phase == Phase::Writing;
        job.persist(rt)?;
        let target = rt.installation_origin()?;
        rt.close_for_restore(
            &mut job,
            !restore_tree_for("caddy-data", &config.origin, &target),
        )
        .await?;
        let (mut objects, stored) = match found {
            Some(found) => found,
            None if !job.outside_left => self.restorable(&selected["db"], &config).await?,
            None => Default::default(),
        };
        // Already checked before the first write. Do not count the partial
        // copy against itself on resumption.
        if retry && !self.space(&selected["after"], &config, &objects).await? {
            objects.clear();
            job.outside_left = true;
            job.persist(rt)?;
        }
        for name in TREES {
            if !restore_tree_for(name, &config.origin, &target) {
                continue;
            }
            self.restore_tree(
                &selected["after"],
                &Path::new("/").join(name),
                &folder(&rt.root, name)?,
            )
            .await?;
        }
        for path in config.fallback.keys() {
            ensure!(inventory::safe_fallback(path), DIFFERENT);
            let (tree, relative) = path.split_once('/').context(DIFFERENT)?;
            let target = folder(&rt.root, tree)?;
            self.restic(&[
                "restore",
                &format!("{}:/{tree}", selected["before"]),
                "--target",
                target.to_str().context(DIFFERENT)?,
                "--include",
                &format!("/{relative}"),
                "--verify",
                "--overwrite",
                "always",
            ])
            .await?;
            ensure!(
                fs::symlink_metadata(target.join(relative))?.is_file(),
                DIFFERENT
            );
        }
        self.restore_objects(&objects, &stored).await?;
        private_recordings(&rt.root.join("app"))?;
        // The cluster may have no meeting service. Keep the fresh key, including on retry.
        let meeting = rt.root.join(KEYS[1]);
        if !meeting.try_exists()? {
            let fresh = folder(&rt.root, "keys")?
                .join(job.saved.get("keys").context(DIFFERENT)?)
                .join("meetings/key");
            if fresh.try_exists()? {
                let dir = rt.root.join("keys/meetings");
                if !dir.try_exists()? {
                    fs::create_dir(&dir)?;
                }
                folder(&rt.root, "keys/meetings")?;
                let meta = fs::symlink_metadata(&fresh)?;
                ensure!(meta.is_file(), DIFFERENT);
                fs::set_permissions(&dir, fs::Permissions::from_mode(0o700))?;
                chown(&dir, Some(meta.uid()), Some(meta.gid()))?;
                atomic(&meeting, &fs::read(fresh)?)?;
                chown(&meeting, Some(meta.uid()), Some(meta.gid()))?;
            }
        }
        rt.check_keys()?;
        rt.set_secret(&config.secret)?;
        self.load_database(&selected["db"], None).await?;
        ensure!(
            rt.database_contract().await? == config.contract,
            "Schema, Rechte oder Bestand stimmen nicht überein."
        );
        rt.migrate_restored().await?;
        self.hold_targets(&objects).await?;
        rt.backup_sql(include_str!("../../sql/stop-delivery.sql"))
            .await
            .context("Der Versandstopp ist fehlgeschlagen.")?;
        rt.validate(false, false).await?;
        job.identity = Some((self.sheet.host.clone(), self.sheet.key.clone()));
        job.phase = Phase::Opening;
        job.persist(rt)?;
        rt.open_restore(&job).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture(name: &str) -> Runtime {
        let mut rt = Arc::into_inner(crate::tests::data_folder(name, 1)).unwrap();
        let mut meta = root_metadata(&rt.root).unwrap();
        meta["origin"] = json!("https://a");
        fs::write(rt.root.join(".lumen-install.json"), meta.to_string()).unwrap();
        let path = rt.root.join("docker");
        fs::write(
            &path,
            r#"#!/bin/sh
case "$*" in
*"psql "*) echo t;;
*"config --format json"*) echo '{"services":{}}';;
*" up "*) touch opened;;
esac
"#,
        )
        .unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o700)).unwrap();
        rt.programs = format!("{}:/usr/bin:/bin", rt.root.display());
        for tree in TREES {
            fs::create_dir_all(rt.root.join(tree)).unwrap();
        }
        rt
    }
    // A whole recovery with stand-ins for restic and Docker. `docker-calls` keeps every Docker command together
    // with the meeting key the folder held at that moment.
    fn recovery(name: &str) -> (Arc<Runtime>, Sheet, String) {
        let (mut rt, mut sheet) = crate::runtime::server_backup::schedule::tests::fixture(name);
        // The backup belongs to the server that is gone.
        (sheet.host, sheet.key) = (format!("lumen-{}", "f".repeat(64)), "f".repeat(64));
        let signed =
            crate::runtime::server_backup::tests::installed(Arc::get_mut(&mut rt).unwrap(), 7);
        let root = rt.root.clone();
        let secret = "d".repeat(64);
        fs::write(
            root.join(".lumen-install.json"),
            json!({"format":1,"host_dir":root,"name":"synthetic","origin":"https://a",
                "secrets":{"LUMEN_SECRET_KEY":secret}})
            .to_string(),
        )
        .unwrap();
        fs::write(
            root.join(".env"),
            format!("LUMEN_SECRET_KEY=\"{secret}\"\n"),
        )
        .unwrap();
        fs::write(root.join("compose.yaml"), "services:\n  lumen-meet:\n").unwrap();
        for tree in ["app", "keys/meetings", "backups", "caddy-data", "db"] {
            fs::create_dir_all(root.join(tree)).unwrap();
        }
        fs::write(root.join("keys/key"), "ours").unwrap();
        fs::write(root.join("keys/meetings/key"), "ours").unwrap();
        let rows: Vec<Value> = ["commit", "before", "db", "after"]
            .iter()
            .enumerate()
            .map(|(i, part)| {
                json!({"id":format!("{i:064x}"),"hostname":sheet.host,"time":"2026-01-01T00:00:00Z",
                    "tags":["lumen-server","run:one",format!("part:{part}")]})
            })
            .collect();
        fs::write(root.join("rows"), json!(rows).to_string()).unwrap();
        let stand = json!({"format":1,"release":signed(7),"secret":"Az_-".repeat(16),"database_bytes":1,"contract":{}});
        fs::write(root.join("stand"), stand.to_string()).unwrap();
        let listing: String = ["app", "keys", "backups", "caddy-data"]
            .iter()
            .map(|tree| json!({"path":format!("/{tree}"),"type":"dir"}).to_string() + "\n")
            .chain(KEYS.iter().map(|key| {
                json!({"path":format!("/{key}"),"type":"file","size":6}).to_string() + "\n"
            }))
            .collect();
        fs::write(root.join("listing"), listing).unwrap();
        let restic = r#"#!/bin/sh
case "$7" in
unlock) test ! -e no-delete && test "$#" = 7 && rm -f dead || exit 1;;
cat) if test -e dead || test -e fresh; then exit 11; fi; cat ROOT/repository;;
snapshots) cat ROOT/rows;;
dump) [ "$9" != /stand.json ] || cat ROOT/stand;;
ls) cat ROOT/listing;;
restore) case "$8" in *:/keys) mkdir -p "${10}/meetings"; echo theirs > "${10}/key"; if grep -q meetings ROOT/listing; then echo theirs > "${10}/meetings/key"; fi;; esac;;
esac
"#;
        let docker = r#"#!/bin/sh
echo "$* key=$(cat ROOT/keys/meetings/key 2>/dev/null)" >> ROOT/docker-calls
case "$*" in
*"update-probe protocol"*) echo 1;;
*"update-probe active"*) echo 0;;
*"config --format json"*) echo '{"services":{}}';;
*"NOT EXISTS(SELECT FROM users)"*) echo t;;
*jsonb_build_object*) echo '{}';;
*"--entrypoint df"*) printf 'head\nfs 100000000 1 90000000 1%% /x\n';;
*pg_restore*) cat >/dev/null;;
*"inspect --format {{index"*) exit 1;;
*"--name synthetic-update-probe"*) [ ! -e ROOT/power-fails ] || { rm ROOT/updater/server-restore.json; mkdir -p ROOT/updater/server-restore.json/x; };;
esac
"#;
        for (program, script) in [("restic", restic), ("docker", docker)] {
            let script = script.replace("ROOT", root.to_str().unwrap());
            fs::write(root.join(program), script).unwrap();
        }
        (rt, sheet, format!("{:064x}", 0))
    }

    #[tokio::test]
    async fn cluster_keys_survive_recovery() {
        let (rt, sheet, id) = recovery("cluster-keys");
        let stand = rt.root.join("stand");
        let mut value: Value = serde_json::from_slice(&fs::read(&stand).unwrap()).unwrap();
        for bad in ["bad\0".repeat(10), "x".repeat(16384)] {
            value["secret"] = json!(bad);
            fs::write(&stand, value.to_string()).unwrap();
            let err = rt.restore_selected(&sheet, &id).await.unwrap_err();
            assert_eq!(err.to_string(), UNSUITABLE);
            assert!(!rt.journal().exists());
        }
        let key = r#" $host # \n \" ' "#.repeat(3);
        value["secret"] = json!(key);
        fs::write(stand, value.to_string()).unwrap();
        let listing = rt.root.join("listing");
        let rows = fs::read_to_string(&listing).unwrap();
        fs::write(listing, rows.replace("meetings/key", "other")).unwrap();
        rt.restore_selected(&sheet, &id).await.unwrap();
        assert_eq!(rt.secret().unwrap(), key);
        assert_eq!(fs::read(rt.root.join(KEYS[1])).unwrap(), b"ours");
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn recovery_unlocks_only_stale_locks_before_each_read() {
        let (rt, sheet, id) = recovery("old-host");
        for request in [
            json!({"action":"list","sheet":sheet}),
            json!({"action":"details","sheet":sheet,"id":id}),
        ] {
            fs::write(rt.root.join("dead"), "").unwrap();
            assert_eq!(rt.browser_backup(request.clone()).await["ok"], true);
            fs::write(rt.root.join("fresh"), "").unwrap();
            assert_eq!(rt.browser_backup(request).await["error"], LOCKED);
            let error = rt.restore_selected(&sheet, &id).await.unwrap_err();
            assert_eq!(error.to_string(), LOCKED);
            fs::remove_file(rt.root.join("fresh")).unwrap();
        }
        // An access that may not delete still brings a server back.
        fs::write(rt.root.join("no-delete"), "").unwrap();
        let details = json!({"action":"details","sheet":sheet,"id":id});
        assert_eq!(rt.browser_backup(details).await["ok"], true);
        fs::remove_file(rt.root.join("no-delete")).unwrap();
        fs::write(rt.root.join("dead"), "").unwrap();
        rt.restore_selected(&sheet, &id).await.unwrap();
        assert_eq!(rt.secret().unwrap(), "Az_-".repeat(16));
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn the_meeting_service_ends_before_its_key_moves_and_again_on_cancel() {
        const ENDS: &str = "--profile meet rm --stop --force lumen-meet";
        let (rt, sheet, id) = recovery("meet-recovery");
        assert_eq!(
            rt.restore_selected(&sheet, &id).await.unwrap()["restored"],
            true
        );
        let calls = fs::read_to_string(rt.root.join("docker-calls")).unwrap();
        let ends: Vec<&str> = calls.lines().filter(|line| line.contains(ENDS)).collect();
        assert_eq!(ends.len(), 1, "{calls}");
        assert!(ends[0].ends_with("key=ours"), "{}", ends[0]);
        // A cancelled write puts the first key back, under no running service either.
        fs::write(rt.root.join("docker-calls"), "").unwrap();
        Restore {
            phase: Phase::Writing,
            selection: "test".into(),
            fresh_secret: "d".repeat(64),
            saved: BTreeMap::from([("app".into(), BEFORE.into())]),
            identity: None,
            outside_left: false,
        }
        .persist(&rt)
        .unwrap();
        fs::write(rt.root.join("updater-api/maintenance"), "restore\n").unwrap();
        assert_eq!(rt.cancel_restore().await.unwrap()["cancelled"], true);
        let calls = fs::read_to_string(rt.root.join("docker-calls")).unwrap();
        assert!(calls.contains(ENDS), "{calls}");
        // A version without the service: Docker is asked nothing about meetings.
        fs::write(rt.root.join("compose.yaml"), "services:\n  api:\n").unwrap();
        fs::write(rt.root.join("docker-calls"), "").unwrap();
        rt.stop_meeting_service().await.unwrap();
        assert!(
            fs::read_to_string(rt.root.join("docker-calls"))
                .unwrap()
                .is_empty()
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn a_restore_of_an_unreadable_stand_says_so_before_anything_is_closed() {
        const DAMAGED_STAND: &str = "Dieser Stand ist beschädigt. Wähle einen anderen.";
        let (rt, sheet, id) = recovery("damaged-restore");
        // The description of the stand, then its file tree; last with a store that goes away meanwhile.
        for (broken, damaged) in [
            ("dump) exit 1", true),
            ("ls) exit 1", true),
            ("ls) touch gone; exit 1", false),
        ] {
            let restic = format!(
                "#!/bin/sh\ncase \"$7\" in {broken};; cat) [ ! -e gone ] && cat repository;; snapshots) cat rows;; dump) cat stand;; ls) cat listing;; esac\n"
            );
            fs::write(rt.root.join("restic"), restic).unwrap();
            let error = rt.restore_selected(&sheet, &id).await.unwrap_err();
            assert_eq!(
                error.to_string() == DAMAGED_STAND,
                damaged,
                "{broken}: {error:#}"
            );
            assert!(!rt.restoring().unwrap());
        }
        let calls = fs::read_to_string(rt.root.join("docker-calls")).unwrap();
        assert!(!calls.contains(" stop "), "{calls}");
        fs::remove_dir_all(&rt.root).unwrap();
    }

    // A listing that comes back empty once makes `ls` or `dump` miss the tree; the next run lists again.
    #[tokio::test]
    async fn a_read_that_fails_only_once_is_not_a_damaged_stand() {
        let (rt, sheet, id) = recovery("failed-once");
        let restic = r#"#!/bin/sh
once() { [ -e "$1" ] || { : > "$1"; exit 1; }; }
case "$7" in
restore) case "$8" in *:/keys) mkdir -p "${10}/meetings"; echo theirs > "${10}/key"; echo theirs > "${10}/meetings/key";; esac;;
cat) cat repository;; snapshots) cat rows;;
dump) [ "$9" != /stand.json ] || { once dumped; cat stand; };;
ls) once listed; cat listing;;
esac
"#;
        fs::write(rt.root.join("restic"), restic).unwrap();
        assert_eq!(
            rt.restore_selected(&sheet, &id).await.unwrap()["restored"],
            true
        );
        assert!(rt.root.join("dumped").exists() && rt.root.join("listed").exists());
        fs::remove_dir_all(&rt.root).unwrap();
    }

    // restic goes on after a file it gave up on, each next one after minutes of retries of its own.
    #[tokio::test]
    async fn the_first_file_restic_gives_up_on_ends_the_restore() {
        let (rt, sheet, id) = recovery("storage-gone");
        // The lines as restic 0.19.1 writes them: a retry is text, a file it gave up on is a JSON line.
        let restic = r#"#!/bin/sh
case "$7" in
restore) echo 'Load(<data/c179be00a1>, 17130854, 0) returned error, retrying after 1s: gone' >&2
  [ ! -e gives-up ] || { echo '{"message_type":"error","error":{"message":"gone"},"during":"restore","item":"/f10"}' >&2; exec sleep 600; }
  case "$8" in *:/keys) mkdir -p "${10}/meetings"; echo theirs > "${10}/key"; echo theirs > "${10}/meetings/key";; esac;;
cat) cat repository;; snapshots) cat rows;; dump) [ "$9" != /stand.json ] || cat stand;; ls) cat listing;;
esac
"#;
        fs::write(rt.root.join("restic"), restic).unwrap();
        fs::write(rt.root.join("gives-up"), "").unwrap();
        let ended = tokio::time::timeout(
            std::time::Duration::from_secs(60),
            rt.restore_selected(&sheet, &id),
        )
        .await
        .expect("still waiting for the other files");
        assert!(ended.is_err());
        // The same way back as after a power cut: the empty server opens again.
        rt.finish_browser_restore().await.unwrap();
        assert!(!rt.restoring().unwrap());
        assert_eq!(
            fs::read_to_string(rt.root.join("keys/key")).unwrap(),
            "ours"
        );
        // Where the service was cut off instead, the page advises another stand as well.
        rt.interrupted_restore().unwrap();
        assert_eq!(
            rt.browser_backup(json!({"action":"availability"})).await["data"]["error"],
            "Das Zurückholen wurde unterbrochen. Prüfe das Rettungsblatt und versuche es erneut. Bleibt es dabei, wähle einen anderen Stand."
        );
        fs::remove_file(rt.root.join("updater-api/setup-restore")).unwrap();
        // A retry alone ends nothing.
        fs::remove_file(rt.root.join("gives-up")).unwrap();
        assert_eq!(
            rt.restore_selected(&sheet, &id).await.unwrap()["restored"],
            true
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn the_backup_identity_follows_only_a_stored_decision() {
        let (rt, sheet, id) = recovery("adopt-after-phase");
        let own = rt.backup_identity().unwrap();
        // The power fails where Opening would be stored. The person cancels and the server stays itself.
        fs::write(rt.root.join("power-fails"), "").unwrap();
        assert!(rt.restore_selected(&sheet, &id).await.is_err());
        assert!(rt.backup_identity().unwrap() == own);
        fs::remove_dir_all(rt.journal()).unwrap();
        let theirs = (sheet.host.clone(), sheet.key.clone());
        let job = Restore {
            phase: Phase::Opening,
            selection: "test".into(),
            fresh_secret: String::new(),
            saved: BTreeMap::new(),
            identity: Some(theirs.clone()),
            outside_left: false,
        };
        // Stored: opening after a restart takes it over, as often as it is cut off.
        for _ in 0..2 {
            job.persist(&rt).unwrap();
            rt.resume_opening().await.unwrap();
            assert!(rt.backup_identity().unwrap() == theirs);
        }
        fs::remove_dir_all(&rt.root).unwrap();
    }

    #[tokio::test]
    async fn a_public_installation_can_recover_without_losing_local_data() {
        let rt = fixture("occupied-trees");
        let files = [
            "app/code-runtime/engine/1.2.3/opencode",
            "app/code-runtime/engine/used",
            "caddy-data/caddy/certificates/acme.example.test/app.example.test/app.example.test.key",
            "keys/key",
            "backups/snapshot",
            "app/unrelated",
        ];
        for name in files {
            let path = rt.root.join(name);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, "untouched").unwrap();
        }
        rt.ensure_empty().await.unwrap();
        assert!(EXCLUDES.contains(&"app/.before-restore"));
        let mut job = Restore {
            selection: "test".into(),
            phase: Phase::Closing,
            fresh_secret: String::new(),
            saved: BTreeMap::new(),
            identity: None,
            outside_left: false,
        };
        job.plan_moves(&rt, false).unwrap();
        job.move_aside(&rt).unwrap();
        let staged = rt.restore_state().unwrap();
        staged.move_aside(&rt).unwrap();
        for name in files {
            let (tree, path) = name.split_once('/').unwrap();
            let target = rt.root.join(tree).join(BEFORE).join(path);
            assert_eq!(fs::read_to_string(target).unwrap(), "untouched");
        }
        fs::write(rt.root.join("keys/key"), "incoming").unwrap();
        clear_partial(&rt.root.join("keys")).unwrap();
        staged.put_back(&rt).unwrap();
        staged.put_back(&rt).unwrap();
        for name in files {
            assert_eq!(fs::read_to_string(rt.root.join(name)).unwrap(), "untouched");
        }
        let mounts = "1 1 0:1 / /root/app rw
2 1 0:1 / /root/app/code-runtime/engine rw";
        let err = movable(Path::new("/root/app"), mounts).unwrap_err();
        assert!(err.to_string().contains("app/code-runtime/engine"));
        assert!(movable(Path::new("/root/app/code-runtime/engine"), mounts).is_ok());
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn opening_needs_no_repository() {
        let rt = fixture("local-opening");
        let sheet:Sheet=serde_json::from_value(json!({"format":1,"target":{"endpoint":"","bucket":"","prefix":"","access":"","secret":"","region":""},"host":"local","key":"","repository":"repo"})).unwrap();
        let id = "a".repeat(64);
        Restore {
            phase: Phase::Opening,
            selection: format!("repo/local/{id}"),
            fresh_secret: String::new(),
            saved: BTreeMap::new(),
            identity: None,
            outside_left: false,
        }
        .persist(&rt)
        .unwrap();
        assert!(rt.restore_selected(&sheet, &"b".repeat(64)).await.is_err());
        assert_eq!(
            rt.restore_selected(&sheet, &id).await.unwrap()["restored"],
            true
        );
        assert!(rt.root.join("opened").exists() && !rt.restoring().unwrap());
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[test]
    fn authority_belongs_to_the_original_address() {
        assert!(restore_tree_for("caddy-data", "https://a", "https://a"));
        assert!(!restore_tree_for("caddy-data", "https://a", "https://b"));
        assert!(!restore_tree_for("caddy-data", "", "https://a"));
        assert!(restore_tree_for("app", "https://a", "https://b"));
    }
}
