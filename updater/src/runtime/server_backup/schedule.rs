//! Driven solely by the update service's existing tick. The durable cursor
//! advances only after reading a commit tagged with this civil night. A crash
//! between publication and the cursor write therefore needs no second copy.
use super::*;
mod browser;
use std::os::unix::fs::DirBuilderExt;
use tokio::task::JoinHandle;

pub(super) fn due(now: i64, next: i64, retry: i64, enabled: bool) -> bool {
    enabled && now >= next && now >= retry
}

#[derive(Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub(super) struct Policy {
    enabled: bool,
    hour: u8,
    zone: String,
    retain_days: u32,
    warn_hours: u32,
}
impl Default for Policy {
    fn default() -> Self {
        Self {
            enabled: true,
            hour: 3,
            zone: "UTC".into(),
            retain_days: 30,
            warn_hours: 36,
        }
    }
}

#[derive(Deserialize, Serialize)]
struct TargetState {
    format: u32,
    name: String,
    cipher: String,
    policy: Policy,
    next: i64,
    retry: i64,
    probe_due: i64,
    warn_at: i64,
    phase: String,
    failed: bool,
    /// The sentence the person may see about the last failure; empty where there is none.
    #[serde(default)]
    error: String,
    gaps: bool,
    probe_failed: bool,
    #[serde(default)]
    damaged: bool,
    // Only the local probe knows this fact. The rest of the catalogue lives in restic.
    #[serde(default)]
    verified: Option<String>,
    #[serde(default)]
    revision: u64,
    #[serde(default)]
    confirmed: bool,
    #[serde(default)]
    last: Option<i64>,
    #[serde(default)]
    last_probe: Option<i64>,
    #[serde(default)]
    manual: Option<String>,
    #[serde(default)]
    missing: BTreeSet<String>,
}
impl TargetState {
    fn read(path: &Path) -> Result<Self> {
        let state: Self = serde_json::from_slice(&fs::read(path)?).ok().context(BAD)?;
        ensure!(state.format == 1, BAD);
        Ok(state)
    }
    fn publish(&mut self, rt: &Runtime, path: &Path, phase: &str) -> Result<()> {
        self.phase = phase.into();
        self.revision += 1;
        atomic(path, &serde_json::to_vec(self)?)?;
        let id = path.file_stem().and_then(|s| s.to_str()).context(BAD)?;
        let status = json!({"name":self.name,"enabled":self.policy.enabled,"phase":phase,"next":self.next,
        "warn_at":self.warn_at,"failed":self.failed,"gaps":self.gaps,"probe_failed":self.probe_failed,"damaged":self.damaged});
        replace(
            &rt.root.join(format!("updater-api/backup-{id}.json")),
            &serde_json::to_vec(&status)?,
            0o644,
        )
    }
    fn proof(&self) -> Option<&str> {
        self.verified
            .as_deref()
            .filter(|_| !self.probe_failed && !self.gaps)
    }
    fn finish_probe(&mut self, run: String, now: i64, failed: bool) {
        self.last_probe = Some(now);
        self.probe_failed = failed;
        if failed {
            self.probe_due = now + 3600;
        } else if self.gaps {
            // Require a complete rehearsal before retention resumes.
            self.probe_due = self.next;
        } else {
            self.probe_due = now + 604800;
            self.verified = Some(run);
        }
    }
    fn eligible(&self, now: i64) -> bool {
        (self.manual.is_some() && now >= self.retry)
            || due(
                now,
                self.next.min(self.probe_due),
                self.retry,
                self.policy.enabled,
            )
    }
    async fn attempt(&mut self, rt: &Runtime, path: &Path, now: i64) -> Result<()> {
        if self.next == 0 {
            self.next = now;
        }
        self.publish(rt, path, "checking")?;
        let stamp = if self.next > 0 && self.next <= now {
            self.next
        } else {
            now
        };
        let answer = rt
            .backup_access(&self.policy, stamp, json!({"cipher":self.cipher}))
            .await?;
        let day = self
            .manual
            .as_deref()
            .or(answer["day"].as_str())
            .context(BAD)?
            .to_owned();
        let sheet: Sheet = serde_json::from_value(answer["sheet"].clone())
            .ok()
            .context(BAD)?;
        ensure!(
            path.file_stem() == Some(std::ffi::OsStr::new(&sheet.repository)),
            BAD
        );
        rt.check_sheet(&sheet)?;
        let mut repo = S3::new(rt, &sheet)?;
        ensure!(repo.identity().await? == sheet.repository, DIFFERENT);
        repo.restic(&["unlock"]).await?;
        let mut runs = repo.runs(&day).await?;
        self.damaged = runs.damaged;
        let until = now - i64::from(self.policy.retain_days) * 86400;
        if self.failed && now >= self.next && !runs.booked {
            // This only makes room. If it fails, the night still saves, and the clean-up at the end reports it.
            let _ = repo.retain(until, self.proof(), &runs).await;
        }
        if now >= self.next || self.manual.is_some() {
            if !runs.booked {
                repo.night = Some(format!("night:{day}"));
                self.publish(rt, path, "saving")?;
                let saved = repo.save_server().await?;
                let id = saved["id"].as_str().context(DIFFERENT)?;
                let rows = repo.rows().await?;
                let row = rows.iter().find(|r| r["id"] == id).context(DIFFERENT)?;
                ensure!(tag(row, "night:") == Some(day.as_str()), DIFFERENT);
                let run = tag(row, "run:").context(DIFFERENT)?.to_owned();
                runs.keep.insert(run.clone());
                runs.latest = Some((
                    run,
                    id.into(),
                    maintenance::timestamp(database_row(&rows, &sheet.host, id)?)?,
                    !saved["missing"].as_array().context(DIFFERENT)?.is_empty(),
                ));
            }
            self.manual = None;
            if now >= self.next {
                self.next = answer["next"]
                    .as_i64()
                    .filter(|t| *t > stamp)
                    .context(BAD)?;
            }
        }
        let (run, id, at, gaps) = runs.latest.take().context(DIFFERENT)?;
        self.last = Some(at);
        self.missing = if gaps {
            repo.configuration(&id).await?.missing
        } else {
            BTreeSet::new()
        };
        self.gaps = gaps;
        // A run with a gap succeeded: overdue means that none did. The gap is named on its own and stops retention.
        self.warn_at = at + i64::from(self.policy.warn_hours) * 3600;
        if now >= self.probe_due {
            self.publish(rt, path, "probe")?;
            let result = rt
                .one_probe(async {
                    rt.clear_probes().await?;
                    repo.probe(&id, &path.with_extension("probe"), now.div_euclid(604800))
                        .await
                })
                .await;
            self.finish_probe(run, now, result.is_err());
        }
        self.publish(rt, path, "retention")?;
        repo.retain(until, self.proof(), &runs)
            .await
            .context(UNTIDY)?;
        // Only now: a failure that comes back every quarter of an hour must not look solved in between.
        self.retry = 0;
        self.failed = false;
        self.error.clear();
        self.publish(rt, path, "idle")
    }
}

impl S3<'_> {
    // Only aggregate progress may leave the service, never the source paths.
    pub(super) fn progress(&self, part: &str, bytes: u64, files: u64) -> Result<()> {
        if self.night.is_none() {
            return Ok(());
        }
        let id = &self.sheet.repository;
        let path = self
            .runtime
            .root
            .join(format!("updater-api/backup-{id}.json"));
        let mut state: Value = serde_json::from_slice(&fs::read(&path)?)?;
        state["phase"] = json!(part);
        state["bytes"] = json!(bytes);
        state["files"] = json!(files);
        replace(&path, &serde_json::to_vec(&state)?, 0o644)
    }
}

pub(crate) type Jobs = AsyncMutex<BTreeMap<PathBuf, JoinHandle<()>>>;
impl Runtime {
    pub(super) fn backup_dir(&self) -> PathBuf {
        self.home.join("server-backup")
    }
    fn private_backup_dir(&self) -> Result<PathBuf> {
        let dir = self.backup_dir();
        if !dir.try_exists()? {
            fs::DirBuilder::new().mode(0o700).create(&dir)?;
        }
        ensure!(
            fs::symlink_metadata(&dir)?.is_dir() && fs::metadata(&dir)?.mode() & 0o077 == 0,
            BAD
        );
        Ok(dir)
    }
    pub(crate) fn backup_identity(&self) -> Result<(String, String)> {
        let path = self.private_backup_dir()?.join("identity");
        if !path.try_exists()? {
            let pair = (format!("lumen-{}", nonce()?), nonce()?);
            atomic(&path, &serde_json::to_vec(&pair)?)?;
        }
        self.local_identity()
    }
    fn local_identity(&self) -> Result<(String, String)> {
        let path = self.private_backup_dir()?.join("identity");
        let meta = fs::symlink_metadata(&path)?;
        ensure!(meta.is_file() && meta.mode() & 0o077 == 0, BAD);
        serde_json::from_slice(&fs::read(path)?).ok().context(BAD)
    }
    pub(super) fn check_sheet(&self, sheet: &Sheet) -> Result<()> {
        let (host, key) = self.local_identity()?;
        ensure!(host == sheet.host && key == sheet.key, DIFFERENT);
        Ok(())
    }
    pub(super) fn adopt_backup(&self, host: &str, key: &str) -> Result<()> {
        // Restore never transfers an active schedule or a destination password.
        for path in self.backup_files("json")? {
            let mut state = TargetState::read(&path)?;
            state.policy.enabled = false;
            state.manual = None;
            state.publish(self, &path, "disabled")?;
        }
        atomic(
            &self.private_backup_dir()?.join("identity"),
            &serde_json::to_vec(&(host, key))?,
        )
    }
    async fn backup_access(&self, policy: &Policy, at: i64, mut data: Value) -> Result<Value> {
        data["hour"] = json!(policy.hour);
        data["zone"] = json!(policy.zone);
        data["now"] = json!(at);
        let mut child = self
            .service_command(
                "api",
                &[
                    "/usr/local/bin/lumen-backend",
                    "update-probe",
                    "server-backup",
                ],
            )?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .start_for(self)?;
        child
            .stdin
            .take()
            .unwrap()
            .write_all(&serde_json::to_vec(&data)?)
            .await?;
        let out = child
            .capture()
            .await
            .context("Dienstzugang oder Zeitzone ungültig.")?;
        serde_json::from_slice(&out).ok().context(BAD)
    }
    pub(super) async fn configure_backup(
        &self,
        sheet: &Sheet,
        name: String,
        policy: Policy,
    ) -> Result<()> {
        ensure!(
            !name.trim().is_empty()
                && !name.chars().any(char::is_control)
                && policy.hour < 24
                && policy.warn_hours > 0
                && policy.retain_days > 0,
            BAD
        );
        self.check_sheet(sheet)?;
        let repo = S3::new(self, sheet)?;
        ensure!(repo.identity().await? == sheet.repository, DIFFERENT);
        let now = Utc::now().timestamp();
        let access = self
            .backup_access(&policy, now, json!({"sheet":sheet}))
            .await?;
        let dir = self.private_backup_dir()?;
        let path = dir.join(format!("{}.json", sheet.repository));
        let mut state = TargetState {
            format: 1,
            name,
            cipher: access["cipher"].as_str().context(BAD)?.into(),
            next: now,
            retry: 0,
            probe_due: 0,
            warn_at: now + i64::from(policy.warn_hours) * 3600,
            policy,
            phase: String::new(),
            failed: false,
            error: String::new(),
            gaps: !sheet.external.is_empty(),
            probe_failed: false,
            verified: None,
            // Not from 1 again: a form still open on an earlier setup of this repository must not match.
            revision: Utc::now().timestamp_millis().unsigned_abs(),
            confirmed: false,
            last: None,
            last_probe: None,
            manual: None,
            missing: sheet.external.iter().cloned().collect(),
            damaged: false,
        };
        state.publish(self, &path, "ready")
    }
    fn backup_files(&self, extension: &str) -> Result<Vec<PathBuf>> {
        let dir = self.backup_dir();
        if self.cluster.is_some() || !dir.try_exists()? {
            return Ok(vec![]);
        }
        let mut files = vec![];
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let path = entry.path();
            if entry.file_type()?.is_file()
                && path.extension().is_some_and(|e| e == extension)
                && path
                    .file_stem()
                    .and_then(|v| v.to_str())
                    .is_some_and(|id| validate_id(id).is_ok())
            {
                files.push(path);
            }
        }
        Ok(files)
    }
    pub(crate) async fn clear_probes(&self) -> Result<()> {
        let files = self.backup_files("probe")?;
        if !files.is_empty() {
            ensure!(self.backup_sql("SELECT 1").await? == "1", BUSY);
        }
        for file in files {
            self.clear_probe(&file).await?;
        }
        Ok(())
    }
    pub(crate) async fn stop_backups(&self) -> Result<()> {
        let mut jobs = self.backups.lock().await;
        for task in jobs.values() {
            task.abort();
        }
        for (path, task) in std::mem::take(&mut *jobs) {
            if task.await.is_err()
                && let Ok(mut state) = TargetState::read(&path)
            {
                let _ = state.publish(self, &path, "deferred");
            }
        }
        let pending = std::mem::take(&mut *self.reaping.lock().unwrap());
        for task in pending {
            task.await?;
        }
        Ok(())
    }
    pub(crate) async fn backup_tick(self: &Arc<Self>, now: i64) -> Result<()> {
        {
            let state = self.state.lock().unwrap();
            if state.switch_pending()
                || state.plan.as_ref().is_some_and(|plan| plan.open(now))
                || state.renewal.is_some()
                || state.phase == "recovery_failed"
            {
                return Ok(());
            }
        }
        if self.cluster.is_some()
            || self.restoring()?
            || self.root.join("updater-api/maintenance").try_exists()?
        {
            return Ok(());
        }
        let mut jobs = self.backups.lock().await;
        jobs.retain(|_, task| !task.is_finished());
        // A host start can precede PostgreSQL. Retry abandoned work here,
        // never on the host's pause path, and never touch a live probe.
        if !self.backup_files("probe")?.is_empty() && !jobs.contains_key(&self.backup_dir()) {
            let rt = self.clone();
            jobs.insert(
                self.backup_dir(),
                tokio::spawn(async move {
                    if let Ok(_guard) = rt.probe.try_lock()
                        && rt.clear_probes().await.is_err()
                    {
                        eprintln!("Sicherungsprobe konnte noch nicht entfernt werden.");
                    }
                }),
            );
        }
        for path in self.backup_files("json")? {
            if jobs.contains_key(&path) {
                continue;
            }
            let Ok(mut target) = TargetState::read(&path) else {
                continue;
            };
            if !target.eligible(now)
                && !(target.policy.enabled
                    && now >= target.retry
                    && path.with_extension("prune").exists()
                    && target.proof().is_some())
            {
                continue;
            }
            let rt = self.clone();
            jobs.insert(
                path.clone(),
                tokio::spawn(async move {
                    if let Err(err) = target.attempt(&rt, &path, now).await {
                        target.failed = true;
                        target.error = browser::night_error(&err);
                        target.retry = Utc::now().timestamp() + 900;
                        let _ = target.publish(&rt, &path, "failed");
                    }
                }),
            );
        }
        Ok(())
    }
    pub(super) async fn once(self: Arc<Self>) -> Result<Value> {
        self.backup_tick(Utc::now().timestamp()).await?;
        let tasks = std::mem::take(&mut *self.backups.lock().await);
        let count = tasks
            .keys()
            .filter(|p| p.extension().is_some_and(|e| e == "json"))
            .count();
        for task in tasks.into_values() {
            task.await?;
        }
        Ok(json!({"attempts":count}))
    }
}

#[cfg(test)]
pub(super) mod tests {
    use super::*;
    pub(in crate::runtime::server_backup) fn fixture(name: &str) -> (Arc<Runtime>, Sheet) {
        let mut rt = crate::tests::data_folder(name, 1);
        let (host, key) = rt.backup_identity().unwrap();
        let sheet:Sheet=serde_json::from_value(json!({"format":1,"target":{"endpoint":"http://local","bucket":"test","prefix":"ours","access":"a","secret":"s","region":"local"},"host":host,"key":key,"repository":"a".repeat(64)})).unwrap();
        let root = rt.root.clone();
        for (command, script) in [
            (
                "restic",
                r#"echo "$7" >> calls
case "$7" in
cat) cat repository;;
snapshots) cat rows;;
dump) echo broken;;
esac"#,
            ),
            ("docker", "cat >/dev/null; cat reply"),
        ] {
            let path = root.join(command);
            fs::write(&path, format!("#!/bin/sh\n{script}\n")).unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
        }
        Arc::get_mut(&mut rt).unwrap().programs = format!("{}:/usr/bin:/bin", root.display());
        fs::write(
            root.join("repository"),
            json!({"id":sheet.repository}).to_string(),
        )
        .unwrap();
        fs::write(
            root.join("reply"),
            json!({"sheet":sheet,"day":"today","next":2100000000}).to_string(),
        )
        .unwrap();
        (rt, sheet)
    }
    #[tokio::test]
    async fn swapped_sheet_is_read_only_even_if_repository_opens() {
        let (rt, mut sheet) = fixture("swapped");
        for key in [false, true] {
            (sheet.host, sheet.key) = rt.backup_identity().unwrap();
            if key {
                sheet.key = "b".repeat(64)
            } else {
                sheet.host = format!("lumen-{}", "b".repeat(64))
            }
            let repo = S3::new(&rt, &sheet).unwrap();
            assert_eq!(repo.identity().await.unwrap(), sheet.repository);
            for action in ["unlock", "forget", "prune"] {
                assert!(repo.restic(&[action]).await.is_err());
            }
            assert!(
                repo.backup("run:test", "before", &["app"], None)
                    .await
                    .is_err()
            );
        }
        assert!(
            !fs::read_to_string(rt.root.join("calls"))
                .unwrap()
                .lines()
                .any(|l| l != "cat")
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }
    /// A storage that already holds the whole snapshot of the night "today".
    fn saved_night(name: &str, missing: &[&str]) -> (Arc<Runtime>, PathBuf, TargetState) {
        let (mut rt, sheet) = fixture(name);
        let signer =
            crate::runtime::server_backup::tests::installed(Arc::get_mut(&mut rt).unwrap(), 1);
        let rows: Vec<Value> = ["commit", "db", "before", "after"]
            .into_iter()
            .enumerate()
            .map(|(i, part)| {
                json!({"id":format!("{i:064x}"),"hostname":sheet.host,"time":"2026-01-01T00:00:00Z",
                    "tags":["lumen-server",format!("run:{}", "a".repeat(64)),format!("part:{part}"),"night:today"]})
            })
            .collect();
        let restic = "#!/bin/sh\ncase \"$7\" in cat) cat repository;; snapshots) cat rows;; dump) cat stand.json;; prune) exit 1;; esac\n";
        for (name, content) in [
            ("restic", restic.to_owned()),
            ("rows", json!(rows).to_string()),
            (
                "stand.json",
                json!({"format":1,"release":signer(1),"secret":"c".repeat(64),"database_bytes":0,"contract":{},"missing":missing})
                    .to_string(),
            ),
        ] {
            fs::write(rt.root.join(name), content).unwrap();
        }
        let path = rt.backup_dir().join(format!("{}.json", sheet.repository));
        let state: TargetState = serde_json::from_value(json!({"format":1,"name":"test","cipher":"test","policy":{},"next":1,"retry":0,"probe_due":2100000000,"warn_at":0,"phase":"ready","failed":false,"gaps":false,"probe_failed":false,"verified":"a".repeat(64)})).unwrap();
        atomic(&path, &serde_json::to_vec(&state).unwrap()).unwrap();
        (rt, path, state)
    }
    #[tokio::test]
    async fn a_clean_up_that_keeps_failing_says_so_and_the_next_night_still_goes_on_to_save() {
        let (rt, path, mut state) = saved_night("clean-up-fails", &[]);
        fs::write(path.with_extension("prune"), "prune").unwrap();
        let now = 1_767_300_000;
        state.failed = true;
        let error = state.attempt(&rt, &path, now).await.unwrap_err();
        // What the page and the notice read never said in between that all is well.
        assert!(state.failed);
        assert_eq!(browser::night_error(&error), UNTIDY);
        assert_eq!(state.last, Some(1_767_225_600));
        // The next night, with nothing saved for it yet.
        let rows = fs::read_to_string(rt.root.join("rows")).unwrap();
        fs::write(
            rt.root.join("rows"),
            rows.replace("night:today", "night:yesterday"),
        )
        .unwrap();
        state.next = now;
        assert!(state.attempt(&rt, &path, now).await.is_err());
        assert_eq!(state.phase, "saving");
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn a_night_with_a_gap_is_not_overdue() {
        let (rt, path, mut state) = saved_night("gap-night", &["External store"]);
        state.attempt(&rt, &path, 1_767_300_000).await.unwrap();
        assert!(state.gaps);
        // The run succeeded: overdue counts from it, not from the last one without a gap.
        assert_eq!(state.warn_at, 1_767_225_600 + 36 * 3600);
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn a_failed_night_says_why() {
        // No installed release in this fixture, so the save itself fails.
        let (rt, sheet) = fixture("failed-why");
        fs::write(rt.root.join("rows"), "[]").unwrap();
        let reply = json!({"sheet":sheet,"day":"today","next":2100000000,"services":{}});
        fs::write(rt.root.join("reply"), reply.to_string()).unwrap();
        let path = rt.backup_dir().join(format!("{}.json", sheet.repository));
        let state: TargetState = serde_json::from_value(json!({"format":1,"name":"test","cipher":"test","policy":{},"next":1,"retry":0,"probe_due":0,"warn_at":0,"phase":"ready","failed":false,"gaps":false,"probe_failed":false})).unwrap();
        atomic(&path, &serde_json::to_vec(&state).unwrap()).unwrap();
        rt.clone().once().await.unwrap();
        let status = rt.browser_backup(json!({"action":"status"})).await;
        assert_eq!(status["data"]["targets"][0]["failed"], true);
        assert_eq!(
            status["data"]["targets"][0]["error"],
            crate::runtime::server_backup::VERSION
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn damaged_night_starts_another_attempt() {
        let (rt, sheet) = fixture("damaged-night");
        let path = rt.backup_dir().join(format!("{}.json", sheet.repository));
        let mut state:TargetState=serde_json::from_value(json!({"format":1,"name":"test","cipher":"test","policy":{},"next":1,"retry":0,"probe_due":0,"warn_at":0,"phase":"ready","failed":false,"gaps":false,"probe_failed":false})).unwrap();
        let mut rows = vec![];
        for (i, part) in ["commit", "db", "before", "after"].into_iter().enumerate() {
            rows.push(json!({"id":format!("{i:064x}"),"hostname":sheet.host,"time":"2000-01-01T00:00:00Z","tags":["lumen-server",format!("run:{}", "a".repeat(64)),format!("part:{part}"),"night:today"]}));
        }
        for len in [3, 4] {
            fs::write(
                rt.root.join("rows"),
                serde_json::to_vec(&rows[..len]).unwrap(),
            )
            .unwrap();
            // No installed release in this fixture. Failure is expected *inside* save.
            assert!(state.attempt(&rt, &path, 2_000_000_000).await.is_err());
            assert_eq!(state.phase, "saving");
            let status: Value = serde_json::from_slice(
                &fs::read(
                    rt.root
                        .join(format!("updater-api/backup-{}.json", sheet.repository)),
                )
                .unwrap(),
            )
            .unwrap();
            assert_eq!(status["damaged"], true);
            let repo = S3::new(&rt, &sheet).unwrap();
            let runs = repo.runs("today").await.unwrap();
            assert!(!runs.booked && runs.keep.contains(&"a".repeat(64)));
        }
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[test]
    fn proof_survives_restart_and_is_not_public() {
        let (rt, sheet) = fixture("night-proof");
        let path = rt.backup_dir().join(format!("{}.json", sheet.repository));
        let run = "1".repeat(64);
        let mut state:TargetState=serde_json::from_value(json!({"format":1,"name":"test","cipher":"test","policy":{},"next":1,"retry":0,"probe_due":0,"warn_at":0,"phase":"ready","failed":false,"gaps":false,"probe_failed":true,"verified":run})).unwrap();
        state.publish(&rt, &path, "idle").unwrap();
        let saved = serde_json::to_value(TargetState::read(&path).unwrap()).unwrap();
        assert_eq!(saved["verified"], run);
        assert!(state.proof().is_none());
        state.probe_failed = false;
        assert_eq!(state.proof(), Some(run.as_str()));
        state.gaps = true;
        state.next = 86400;
        state.finish_probe("2".repeat(64), 1, false);
        assert!(state.proof().is_none());
        assert_eq!(state.verified.as_ref(), Some(&run));
        assert_eq!(state.probe_due, state.next);
        state.gaps = false;
        state.finish_probe("3".repeat(64), 86400, false);
        assert_eq!(state.verified, Some("3".repeat(64)));
        assert!(
            !fs::read_to_string(
                rt.root
                    .join(format!("updater-api/backup-{}.json", sheet.repository))
            )
            .unwrap()
            .contains(&run)
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }
}

#[cfg(test)]
mod browser_tests {
    #[tokio::test]
    async fn reconnection_requires_review_of_the_current_repository() {
        let (rt, sheet) = tests::fixture("retention-review");
        fs::write(rt.root.join("rows"), "[]").unwrap();
        let inspect = request(&rt, json!({"action":"inspect","sheet":sheet})).await;
        assert_eq!(
            inspect["data"],
            json!({"count":0,"oldest":null,"damaged":0})
        );
        let mut link = json!({"action":"reconnect","sheet":sheet,"name":"test","policy":{"enabled":false,"retain_days":365}});
        assert_eq!(request(&rt, link.clone()).await["ok"], false);
        link["review"] = json!({"count":1,"oldest":0,"damaged":0});
        assert_eq!(request(&rt, link).await["ok"], false);
        assert!(rt.backup_files("json").unwrap().is_empty());
        assert!(
            !fs::read_to_string(rt.root.join("calls"))
                .unwrap()
                .contains("forget")
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn reconnecting_old_snapshots_skips_a_damaged_one_and_deletes_only_after_proof() {
        let (mut rt, sheet) = tests::fixture("reconnect-old");
        let signer =
            crate::runtime::server_backup::tests::installed(Arc::get_mut(&mut rt).unwrap(), 1);
        let run = |n: u8| format!("{n:064x}");
        let id = |n: u8, i: usize| format!("{n:032x}{i:032x}");
        // Two whole snapshots and, oldest of all, one whose database is gone.
        let rows: Vec<Value> = [(1, 2020, 4), (2, 2019, 3), (3, 2021, 4)]
            .into_iter()
            .flat_map(|(n, year, parts)| {
                let host = sheet.host.clone();
                ["commit", "before", "after", "db"][..parts].iter().enumerate().map(move |(i, part)| {
                    json!({"id":id(n, i),"hostname":host,"time":format!("{year}-01-01T00:00:00Z"),
                        "tags":["lumen-server",format!("run:{}", run(n)),format!("part:{part}")]})
                })
            })
            .collect();
        let remove: Vec<Value> = (0..4)
            .map(|i| json!({"id":id(1, i),"hostname":sheet.host}))
            .collect();
        let restic = r#"#!/bin/sh
echo "$7" >> calls
case "$7" in
cat) cat repository;;
snapshots) cat rows;;
dump) cat stand.json;;
forget) case "$*" in *--dry-run*) cat plan;; *) echo "$*" >> forgotten;; esac;;
prune) echo "$*" >> pruned; [ -e listed ];;
esac
"#;
        for (name, content) in [
            ("restic", restic.to_owned()),
            ("rows", json!(rows).to_string()),
            ("plan", json!([{"remove":remove}]).to_string()),
            (
                "stand.json",
                json!({"format":1,"release":signer(1),"secret":"c".repeat(64),"database_bytes":0,"contract":{}})
                    .to_string(),
            ),
        ] {
            fs::write(rt.root.join(name), content).unwrap();
        }
        let answer = |checked: bool| {
            // One answer for the service and for Compose, which names no Proton service.
            let reply = json!({"sheet":sheet,"day":"today","next":2100000000,"cipher":"sealed","checked":checked,"services":{}});
            fs::write(rt.root.join("reply"), reply.to_string()).unwrap();
        };
        answer(false);
        let inspect = request(&rt, json!({"action":"inspect","sheet":sheet})).await;
        assert_eq!(
            inspect["data"],
            json!({"count":2,"oldest":1577836800,"damaged":1})
        );
        let link = json!({"action":"reconnect","sheet":sheet,"name":"test","review":inspect["data"],
            "policy":{"enabled":false,"retain_days":365}});
        // Access that fails the write and delete trial is not taken.
        assert_eq!(request(&rt, link.clone()).await["ok"], false);
        assert!(rt.backup_files("json").unwrap().is_empty());
        answer(true);
        let first = request(&rt, link.clone()).await;
        assert_eq!(first["ok"], true, "{first}");
        let old = json!({"action":"remove","id":sheet.repository,"revision":first["data"]["targets"][0]["revision"]});
        assert_eq!(request(&rt, old.clone()).await["ok"], true);
        let second = request(&rt, link).await;
        assert_eq!(second["ok"], true, "{second}");
        // A form still open on the first setup cannot touch the second one.
        assert_eq!(request(&rt, old).await["error"], browser::CHANGED);
        assert!(!rt.root.join("forgotten").exists());
        // Retention: nothing before a successful proof, then only what expired whole.
        let repo = S3::new(&rt, &sheet).unwrap();
        let runs = repo.runs("today").await.unwrap();
        assert!(runs.damaged);
        let until = Utc::now().timestamp() - 365 * 86400;
        repo.retain(until, None, &runs).await.unwrap();
        assert!(!rt.root.join("forgotten").exists());
        // The storage lists too few snapshots for once: nothing is cleaned up, and the next pass does it.
        let pending = rt.backup_dir().join(format!("{}.prune", sheet.repository));
        assert!(repo.retain(until, Some(&run(3)), &runs).await.is_err());
        assert!(pending.exists());
        fs::write(rt.root.join("listed"), "").unwrap();
        repo.retain(until, Some(&run(3)), &runs).await.unwrap();
        assert!(!pending.exists());
        let gone = fs::read_to_string(rt.root.join("forgotten")).unwrap();
        for i in 0..4 {
            assert!(gone.contains(&id(1, i)));
            assert!(!gone.contains(&id(2, i)) && !gone.contains(&id(3, i)));
        }
        // Of eleven parts, four were forgotten. A storage that lists fewer than the other seven must not cost them.
        let pruned = fs::read_to_string(rt.root.join("pruned")).unwrap();
        assert!(pruned.trim_end().ends_with("prune --expect-snapshots 7"));
        drop(repo);
        fs::remove_dir_all(&rt.root).unwrap();
    }
    use super::*;
    use tokio::io::AsyncReadExt;
    async fn request(rt: &Arc<Runtime>, data: Value) -> Value {
        let (mut client, server) = tokio::io::duplex(65536);
        let worker = tokio::spawn(crate::exchange(server, rt.clone(), None, false));
        client
            .write_all(format!("{}\n", json!({"action":"backup","request":data})).as_bytes())
            .await
            .unwrap();
        let mut out = String::new();
        client.read_to_string(&mut out).await.unwrap();
        worker.await.unwrap().unwrap();
        serde_json::from_str(&out).unwrap()
    }
    #[tokio::test]
    async fn browser_status_contains_no_access_and_rejects_stale_manual_starts() {
        let (rt, sheet) = tests::fixture("browser-status");
        let path = rt.backup_dir().join(format!("{}.json", sheet.repository));
        let value = json!({"format":1,"name":"safe","cipher":"sensitive-value","policy":{"enabled":false},"next":9000,"retry":0,"probe_due":1,"warn_at":3,"phase":"ready","failed":false,"gaps":false,"probe_failed":false});
        atomic(&path, &serde_json::to_vec(&value).unwrap()).unwrap();
        let status = request(&rt, json!({"action":"status"})).await;
        assert_eq!(status["data"]["available"], true);
        assert!(!status.to_string().contains("sensitive-value"));
        let id = &sheet.repository;
        assert_eq!(
            request(&rt, json!({"action":"run","id":id,"revision":1})).await["ok"],
            false
        );
        let rev = &status["data"]["targets"][0]["revision"];
        assert_eq!(
            request(&rt, json!({"action":"confirm","id":id,"revision":rev})).await["ok"],
            true
        );
        assert_eq!(
            request(&rt, json!({"action":"remove","id":id,"revision":rev})).await["ok"],
            false
        );
        assert!(path.exists());
        assert_eq!(
            request(&rt, json!({"action":"sheet","id":"../outside"})).await["ok"],
            false
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn browser_rotates_only_the_access_of_the_same_repository() {
        let (rt, sheet) = tests::fixture("browser-credentials");
        let path = rt.backup_dir().join(format!("{}.json", sheet.repository));
        let value = json!({"format":1,"name":"safe","cipher":"old","confirmed":true,"policy":{"enabled":false,"retain_days":365},"next":9000,"retry":42,"probe_due":1,"warn_at":3,"phase":"ready","failed":false,"gaps":false,"probe_failed":false,"verified":"trusted","last_probe":123});
        atomic(&path, &serde_json::to_vec(&value).unwrap()).unwrap();
        fs::write(
            rt.root.join("reply"),
            json!({"sheet":sheet,"checked":true,"cipher":"new"}).to_string(),
        )
        .unwrap();
        let edit = json!({"action":"credentials","id":sheet.repository,"revision":0,"access":"another","secret":"new secret"});
        fs::write(
            rt.root.join("repository"),
            json!({"id":"b".repeat(64)}).to_string(),
        )
        .unwrap();
        assert_eq!(request(&rt, edit.clone()).await["error"], DIFFERENT);
        assert_eq!(TargetState::read(&path).unwrap().cipher, "old");
        fs::write(
            rt.root.join("repository"),
            json!({"id":sheet.repository}).to_string(),
        )
        .unwrap();
        let reply = request(&rt, edit.clone()).await;
        assert_eq!(reply["ok"], true);
        assert!(!reply.to_string().contains("new secret"));
        let state = TargetState::read(&path).unwrap();
        assert_eq!(state.cipher, "new");
        assert!(!state.confirmed);
        assert_eq!(state.policy.retain_days, 365);
        assert_eq!(
            (state.next, state.retry, state.last_probe),
            (9000, 42, Some(123))
        );
        assert_eq!(state.verified.as_deref(), Some("trusted"));
        assert_eq!(
            request(&rt, edit).await["error"],
            "Das Ziel hat sich geändert. Bitte lade die Seite neu."
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn browser_recovery_never_selects_a_different_sheet() {
        let (mut rt, sheet) = tests::fixture("browser-setup");
        let rt_mut = Arc::get_mut(&mut rt).unwrap();
        let _ = crate::runtime::server_backup::tests::installed(rt_mut, 1);
        assert_eq!(
            request(&rt, json!({"action":"availability"})).await["data"]["available"],
            true
        );
        fs::write(rt.root.join("reply"), "t").unwrap();
        fs::write(rt.root.join("rows"), "[]").unwrap();
        let list = request(&rt, json!({"action":"list","sheet":sheet})).await;
        assert_eq!(list["data"], json!([]));
        let mut wrong = serde_json::to_value(sheet).unwrap();
        wrong["repository"] = json!("b".repeat(64));
        let error = request(&rt, json!({"action":"list","sheet":wrong})).await;
        assert_eq!(error["ok"], false);
        assert_eq!(error["error"], DIFFERENT);
        assert!(!error.to_string().contains(wrong["key"].as_str().unwrap()));
        assert!(!rt.restoring().unwrap());
        fs::remove_dir_all(&rt.root).unwrap();
    }
}
