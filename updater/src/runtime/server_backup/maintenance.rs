//! Retention is by complete run. Use tag filters only for the dry run. The
//! actual forget accepts only the full IDs we just checked for our host.
use super::*;

pub(super) fn timestamp(row: &Value) -> Result<i64> {
    Ok(chrono::DateTime::parse_from_rfc3339(row["time"].as_str().context(DIFFERENT)?)?.timestamp())
}
fn expired(
    rows: &[Value],
    host: &str,
    keep: &BTreeSet<String>,
    until: i64,
) -> Result<BTreeMap<String, Vec<String>>> {
    let mut groups: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut protected = keep.clone();
    for row in rows.iter().filter(|v| v["hostname"] == host) {
        let Some(run) = tag(row, "run:") else {
            continue;
        };
        if validate_id(run).is_err() {
            continue;
        }
        if timestamp(row)? >= until
            || !matches!(
                tag(row, "part:"),
                Some("before" | "db" | "after" | "commit" | "seed-db" | "seed-keys")
            )
        {
            protected.insert(run.into());
        }
        let id = row["id"].as_str().context(DIFFERENT)?;
        validate_id(id)?;
        groups.entry(run.into()).or_default().push(id.into());
    }
    groups.retain(|key, _| !protected.contains(key));
    Ok(groups)
}
fn preview(rows: &[Value], host: &str, ids: &[String]) -> Result<()> {
    let mut expected: BTreeSet<_> = ids.iter().map(String::as_str).collect();
    ensure!(
        !expected.is_empty() && expected.len() == ids.len(),
        DIFFERENT
    );
    for row in rows {
        for remove in row["remove"].as_array().context(DIFFERENT)? {
            let id = remove["id"].as_str().context(DIFFERENT)?;
            validate_id(id)?;
            ensure!(remove["hostname"] == host && expected.remove(id), DIFFERENT);
        }
    }
    ensure!(expected.is_empty(), DIFFERENT);
    Ok(())
}
#[derive(Default)]
pub(super) struct Runs {
    pub latest: Option<(String, String, i64, bool)>,
    pub keep: BTreeSet<String>,
    pub booked: bool,
    pub damaged: bool,
    pub left: BTreeSet<String>,
    /// Known snapshots that the listing all of this was read from leaves out.
    pub unlisted: BTreeSet<String>,
}
impl ResticRepo<'_> {
    /// Every snapshot this service has made or seen listed at this target, one ID per line. A storage may leave one
    /// out of a listing; only `prune` takes an ID off, once the storage surely has the snapshot no more.
    fn known_file(&self) -> PathBuf {
        self.notes()
            .join(format!("{}.known.ids", self.sheet.repository))
    }
    pub(super) fn known(
        &self,
        change: impl FnOnce(&mut BTreeSet<String>),
    ) -> Result<BTreeSet<String>> {
        // A page view reads the listing while a run saves: without this one writer would undo the other's ID.
        static WRITING: std::sync::Mutex<()> = std::sync::Mutex::new(());
        let _writing = WRITING.lock().unwrap();
        let path = self.known_file();
        let mut ids: BTreeSet<String> = match fs::read_to_string(&path) {
            Ok(text) => text.lines().map(str::to_owned).collect(),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => BTreeSet::new(),
            Err(error) => return Err(error.into()),
        };
        change(&mut ids);
        let text: String = ids.iter().map(|id| format!("{id}\n")).collect();
        atomic(&path, text.as_bytes())?;
        Ok(ids)
    }
    /// The listing, and the known snapshots it leaves out.
    pub(super) async fn known_rows(&self) -> Result<(Vec<Value>, BTreeSet<String>)> {
        let rows = self.rows().await?;
        let listed = || rows.iter().filter_map(|row| row["id"].as_str());
        let mut unlisted = self.known(|ids| ids.extend(listed().map(str::to_owned)))?;
        for id in listed() {
            unlisted.remove(id);
        }
        Ok((rows, unlisted))
    }
    /// `prune` deletes what no snapshot uses, so it gets every known ID and loads those the storage leaves out: one
    /// that loads keeps its data, one the storage has no more is named and struck here, and any other failure removes
    /// nothing. Returns what is still known.
    async fn prune(&self) -> Result<BTreeSet<String>> {
        let file = self.known_file();
        let file = file.to_str().context(BAD)?;
        let out = self.restic(&["prune", "--expect-snapshots", file]).await?;
        self.known(|ids| {
            for gone in out.lines().filter_map(|line| line.strip_prefix("gone ")) {
                ids.remove(gone);
            }
        })
    }
    pub(super) async fn runs(&self, day: &str) -> Result<Runs> {
        let (rows, unlisted) = self.known_rows().await?;
        let mut result = Runs {
            unlisted,
            ..Runs::default()
        };
        let mut complete: Option<(&str, i64)> = None;
        for row in rows
            .iter()
            .filter(|r| r["hostname"] == self.sheet.host && tag(r, "part:") == Some("commit"))
        {
            let Some(run) = tag(row, "run:") else {
                result.damaged = true;
                continue;
            };
            let readable = async {
                let id = row["id"].as_str().context(DIFFERENT)?;
                let database = database_row(&rows, &self.sheet.host, id)?;
                let config = self.configuration(id).await?;
                Ok::<_, anyhow::Error>((id, timestamp(database)?, !config.missing.is_empty()))
            }
            .await;
            let Ok((id, at, gaps)) = readable else {
                result.damaged = true;
                result.keep.insert(run.into());
                continue;
            };
            if result.latest.as_ref().is_none_or(|latest| at > latest.2) {
                result.latest = Some((run.into(), id.into(), at, gaps));
                result.left = tag(row, "left:")
                    .into_iter()
                    .flat_map(|s| s.split('+'))
                    .map(str::to_owned)
                    .collect();
            }
            if !gaps && complete.is_none_or(|(_, t)| at > t) {
                complete = Some((run, at));
            }
            result.booked |= tag(row, "night:") == Some(day);
        }
        if let Some((run, _, _, _)) = &result.latest {
            result.keep.insert(run.clone());
        }
        if let Some((run, _)) = complete {
            result.keep.insert(run.to_owned());
        }
        Ok(result)
    }
    pub(super) async fn retain(&self, until: i64, proof: Option<&str>, runs: &Runs) -> Result<()> {
        let Some(proven) = proof else { return Ok(()) };
        validate_id(proven)?;
        self.runtime.check_sheet(self.sheet)?;
        let (rows, mut unlisted) = self.known_rows().await?;
        unlisted.extend(runs.unlisted.iter().cloned());
        let host = &self.sheet.host;
        let mut keep = runs.keep.clone();
        keep.insert(proven.into());
        // This is an operation marker, not a second catalog. If power
        // disappears after forget, the next pass must still reclaim space.
        let pending = self
            .runtime
            .home
            .join("server-backup")
            .join(format!("{}.prune", self.sheet.repository));
        // What a listing leaves out could be exactly what keeps a run. `prune` looks each one up; unless the storage
        // has them no more, nothing is chosen for removal in this pass.
        if !unlisted.is_empty() {
            atomic(&pending, b"prune")?;
            let known = self.prune().await?;
            ensure!(
                unlisted.is_disjoint(&known),
                "Der Speicher listet nicht alle Stände."
            );
        }
        // Without the proven stand in the listing nothing leaves and nothing is cleared. The note goes too: kept, it
        // would start a pass at every tick. The next `forget` writes it again, and `prune` then frees all that is unused.
        if !rows.iter().any(|row| {
            row["hostname"] == *host
                && tag(row, "run:") == Some(proven)
                && tag(row, "part:") == Some("commit")
        }) {
            if pending.try_exists()? {
                fs::remove_file(&pending)?;
                sync_parent(&pending)?;
            }
            return Ok(());
        }
        for (run, ids) in expired(&rows, host, &keep, until)? {
            let cmd = [
                "forget",
                "--host",
                host,
                "--tag",
                &format!("lumen-server,run:{run}"),
                "--dry-run",
                "--unsafe-allow-remove-all",
            ];
            let plan: Vec<Value> = serde_json::from_str(&self.restic(&cmd).await?)?;
            preview(&plan, host, &ids)?;
            atomic(&pending, b"prune")?;
            for commit in [true, false] {
                let mut cmd = vec!["forget", "--host", host];
                for id in &ids {
                    let row = rows.iter().find(|r| r["id"] == *id).context(DIFFERENT)?;
                    if (tag(row, "part:") == Some("commit")) == commit {
                        cmd.push(id);
                    }
                }
                if cmd.len() > 3 {
                    self.restic(&cmd).await?;
                }
            }
        }
        if pending.try_exists()? {
            self.prune().await?;
            fs::remove_file(&pending)?;
            sync_parent(&pending)?;
        }
        Ok(())
    }

    async fn monitored<T>(&self, work: impl Future<Output = Result<T>>) -> Result<T> {
        let monitor = async {
            loop {
                tokio::time::sleep(self.runtime.tick).await;
                self.runtime
                    .cluster_read(|| async {
                        tokio::time::timeout(
                            self.runtime.minute,
                            self.reserve(BTreeMap::from([("db", 0)])),
                        )
                        .await?
                    })
                    .await?;
            }
        };
        tokio::select! {result=work=>result,failed=monitor=>failed}
    }
    pub(super) async fn probe(&self, id: &str, record: &Path, week: i64) -> Result<()> {
        let selected = parts(&self.rows().await?, &self.sheet.host, id)?;
        let config = self.configuration(id).await?;
        self.restic(&[
            "check",
            "--read-data-subset",
            &format!("{}/52", week.rem_euclid(52) + 1),
        ])
        .await?;
        self.runtime
            .cluster_read(|| self.reserve(BTreeMap::from([("db", config.database_bytes)])))
            .await?;
        let name = format!("lumen_probe_{}", &nonce()?[..32]);
        let rt = self.runtime;
        atomic(record, name.as_bytes())?;
        let result = self
            .monitored(async {
                rt.database_tool(&["createdb", "-U", "lumen", "-T", "template0", &name])
                    .await?;
                self.load_database(&selected["db"], Some(&name)).await?;
                let actual: Value = serde_json::from_str(
                    &rt.sql_at(&name, include_str!("../../sql/backup-contract.sql"))
                        .await?,
                )?;
                for key in ["schema", "relations", "users", "files"] {
                    ensure!(actual[key] == config.contract[key], DIFFERENT);
                }
                let mut contract = config.contract.clone();
                let mut proven = self.known_histories(!config.missing.is_empty());
                let mut found = self.inventory(&selected["db"]).await?;
                if !found.external.is_empty() {
                    let stored = self.stored_objects().await?;
                    found.name_gaps(&stored, &config.missing);
                }
                let (missing, fallback) = self
                    .compare(
                        found,
                        &selected["before"],
                        &selected["after"],
                        &config.secret,
                        &mut contract,
                        &mut proven,
                    )
                    .await?;
                // No new gap. What an earlier version also named, storage outside and APNs, is no gap to this one, and
                // a later run may have brought what this stand's night could not read.
                ensure!(
                    missing.is_subset(&config.missing)
                        && fallback == config.fallback
                        && contract == config.contract,
                    DIFFERENT
                );
                Ok(())
            })
            .await;
        rt.clear_probe(record).await?;
        result
    }
}
impl Runtime {
    pub(super) async fn one_probe<T>(&self, work: impl Future<Output = Result<T>>) -> Result<T> {
        let _guard = self.probe.lock().await;
        work.await
    }
    pub(super) async fn clear_probe(&self, record: &Path) -> Result<()> {
        if !record.try_exists()? {
            return Ok(());
        }
        let name = fs::read_to_string(record)?;
        let id = name.strip_prefix("lumen_probe_").context(DIFFERENT)?;
        ensure!(
            id.len() == 32 && id.bytes().all(|b| b.is_ascii_hexdigit()),
            DIFFERENT
        );
        self.database_tool(&["dropdb", "-U", "lumen", "--if-exists", "--force", &name])
            .await?;
        fs::remove_file(record)?;
        sync_parent(record)
    }
}
#[cfg(test)]
mod tests {
    use super::super::schedule::due;
    use super::*;
    #[tokio::test]
    async fn cluster_monitor_retries_only_unanswered_reads() {
        let (mut rt, sheet) = schedule::tests::fixture("monitor");
        let service = Arc::get_mut(&mut rt).unwrap();
        service.cluster = Some(cluster::context("synthetic".into(), "test".into()));
        service.tick = Duration::from_millis(10);
        service.minute = Duration::from_millis(100);
        let file = rt.root.join("kubectl");
        fs::rename(rt.root.join("docker"), &file).unwrap();
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        fs::write(&file,"#!/bin/sh\nif [ ! -f missed ]; then touch missed; exit 1; fi\ntouch recovered; df -Pk .\n").unwrap();
        // The second read itself is waited for: under load two small programs take longer than any fixed pause.
        let recovered = rt.root.join("recovered");
        repo.monitored(async {
            tokio::time::timeout(Duration::from_secs(20), async {
                while !recovered.exists() {
                    tokio::time::sleep(Duration::from_millis(10)).await;
                }
            })
            .await
            .context("the read was not tried again")
        })
        .await
        .unwrap();
        fs::write(
            &file,
            "#!/bin/sh\necho header; echo 'disk 100 100 0 100% /'\n",
        )
        .unwrap();
        let wait = || std::future::pending::<Result<()>>();
        assert!(
            repo.monitored(wait())
                .await
                .unwrap_err()
                .is::<restore::MissingSpace>()
        );
        fs::write(&file, "#!/bin/sh\nexit 1\n").unwrap();
        let started = std::time::Instant::now();
        assert_eq!(
            repo.monitored(wait()).await.unwrap_err().to_string(),
            night::SILENT
        );
        assert!(started.elapsed() >= rt.minute * 5);
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn pausing_with_a_stopped_database_leaves_cleanup_for_later() {
        let mut rt = Arc::into_inner(crate::tests::data_folder("paused-db", 1)).unwrap();
        rt.programs = rt.root.display().to_string();
        let dir = rt.home.join("server-backup");
        fs::create_dir(&dir).unwrap();
        let record = dir.join(format!("{}.probe", "a".repeat(64)));
        fs::write(&record, format!("lumen_probe_{}", "1".repeat(32))).unwrap();
        let docker = rt.root.join("docker");
        fs::write(&docker, "#!/bin/sh\necho called >> calls;exit 1\n").unwrap();
        fs::set_permissions(&docker, fs::Permissions::from_mode(0o700)).unwrap();
        rt.stop_backups().await.unwrap();
        assert!(record.exists() && !rt.root.join("calls").exists());
        fs::write(&docker, "#!/bin/sh\ncase \"$*\" in *psql*) echo 1;; esac\n").unwrap();
        rt.clear_probes().await.unwrap();
        assert!(!record.exists());
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn a_hung_query_releases_the_shared_directory() {
        let mut rt = Arc::into_inner(crate::tests::data_folder("sql-wait", 1)).unwrap();
        rt.minute = Duration::from_millis(10);
        rt.programs = rt.root.display().to_string();
        let docker = rt.root.join("docker");
        fs::write(&docker, "#!/bin/sh\nexec /bin/sleep 3\n").unwrap();
        fs::set_permissions(&docker, fs::Permissions::from_mode(0o700)).unwrap();
        let writer = fs::File::open(&rt.root).unwrap();
        let query = async {
            let hold = fs::File::open(&rt.root).unwrap();
            hold.lock_shared().unwrap();
            rt.backup_sql("SELECT 1").await
        };
        assert!(
            tokio::time::timeout(Duration::from_secs(1), query)
                .await
                .unwrap()
                .is_err()
        );
        rt.stop_backups().await.unwrap();
        // Well before the hung one would have ended by itself.
        crate::tests::freed(&writer).await;
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn a_second_probe_waits_for_the_first() {
        let rt = crate::tests::data_folder("serial-probe", 1);
        let active = std::sync::atomic::AtomicBool::new(false);
        let step = || {
            rt.one_probe(async {
                assert!(!active.swap(true, std::sync::atomic::Ordering::SeqCst));
                tokio::task::yield_now().await;
                active.store(false, std::sync::atomic::Ordering::SeqCst);
                Ok(())
            })
        };
        tokio::try_join!(step(), step()).unwrap();
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[tokio::test]
    async fn low_reserve_interrupts_a_running_probe() {
        let (mut rt, sheet) = super::super::schedule::tests::fixture("probe-space");
        Arc::get_mut(&mut rt).unwrap().tick = Duration::from_millis(2);
        fs::create_dir(rt.root.join("db")).unwrap();
        fs::write(
            rt.root.join("docker"),
            "#!/bin/sh\necho header; echo '/dev/example 100000000 99999999 1 99% /install/db'\n",
        )
        .unwrap();
        let repo = ResticRepo::new(&rt, &sheet).unwrap();
        assert!(
            repo.monitored(async {
                tokio::time::sleep(Duration::from_millis(500)).await;
                Ok(())
            })
            .await
            .is_err()
        );
        fs::remove_dir_all(&rt.root).unwrap();
    }
    #[test]
    fn unfinished_nights_stay_due_and_backoff_is_per_target() {
        assert!(due(300, 100, 0, true));
        assert!(due(300000, 100, 120, true));
        assert!(!due(300, 100, 310, true));
        assert!(!due(300, 100, 0, false));
        assert!(!due(300, 301, 0, true));
    }
    #[test]
    fn only_expired_entire_own_runs_can_leave() {
        let mut rows = vec![];
        for i in 1..=4 {
            for (k, part) in ["db", "before", "after", "commit"].iter().enumerate() {
                rows.push(json!({"id":format!("{i:032x}{k:032x}"),"hostname":if i==1{"foreign"}else{"ours"},
             "time":if i==4&&k==3{"2026-01-01T00:00:00Z"}else{"2000-01-01T00:00:00Z"},
             "tags":["lumen-server",format!("run:{i:064x}"),format!("part:{part}")]}));
            }
        }
        let keep = BTreeSet::from([format!("{:064x}", 2)]);
        let out = expired(&rows, "ours", &keep, 1600000000).unwrap();
        assert_eq!(out.len(), 1);
        assert_eq!(out[&format!("{:064x}", 3)].len(), 4);
    }
    #[test]
    fn preview_rejects_extra_missing_and_foreign_snapshots() {
        let ids = ["a".repeat(64)];
        let rows = [json!({"remove":[{"hostname":"ours","id":ids[0]}]})];
        assert!(preview(&rows, "ours", &ids).is_ok());
        assert!(preview(&rows, "other", &ids).is_err());
        assert!(preview(&rows, "ours", &[]).is_err());
        assert!(preview(&[], "ours", &ids).is_err());
        assert!(preview(&rows, "ours", &["a".repeat(8)]).is_err());
    }
}
