//! The private update service. The status is a projection, never a TargetState or
//! a Sheet. Only the explicit sheet action may return repository credentials.
use super::*;

const UNTIDY_PAUSED: &str = "Die Sicherung ist fertig. Lumen konnte alte Stände noch nicht aufräumen und holt das bei der nächsten Sicherung nach.";
const UNAVAILABLE: &str =
    "Prüfe die Adresse, den Bucket und die Zugriffsrechte beim Speicheranbieter.";
// A device of one's own has neither a bucket nor a provider.
const DEVICE_UNAVAILABLE: &str =
    "Das Gerät ließ sich nicht prüfen. Prüfe Adresse, Anmeldung und Ordner.";
pub(super) const CHANGED: &str = "Das Ziel hat sich geändert. Bitte lade die Seite neu.";
const INTERRUPTED: &str = "Das Zurückholen wurde unterbrochen. Prüfe das Rettungsblatt und versuche es erneut. Bleibt es dabei, wähle einen anderen Stand.";
const DAMAGED_STAND: &str = "Dieser Stand ist beschädigt. Wähle einen anderen.";
const UNREACHABLE: &str = "Der Speicher antwortet nicht. Prüfe die Adresse, ob der Speicher läuft und ob sein Zertifikat gültig ist.";
const DENIED: &str = "Der Speicher lehnt den Zugang ab. Prüfe den Namen des Buckets, die Schlüssel, ihre Rechte und die Uhrzeit des Servers.";
const UNCONFIRMED: &str = "Nach dem Löschen sagt der Speicher nicht, dass die Datei weg ist. Ohne diese Antwort macht das Aufräumen nie wieder Platz frei. Prüfe, ob die Schlüssel die Dateien im ganzen Bucket auflisten dürfen, nicht nur in einem Ordner, oder nimm einen anderen Speicher.";

#[derive(Deserialize, Serialize, PartialEq, Eq)]
struct History {
    count: usize,
    oldest: Option<i64>,
    damaged: usize,
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Browser {
    Availability,
    List {
        sheet: Sheet,
    },
    Details {
        sheet: Sheet,
        id: String,
    },
    Restore {
        sheet: Sheet,
        id: String,
    },
    Status,
    HostKey {
        address: Option<String>,
        port: Option<u16>,
        id: Option<String>,
    },
    Check {
        target: Target,
    },
    Add {
        target: Target,
        name: String,
        policy: Policy,
        #[serde(default)]
        locations: bool,
    },
    Inspect {
        sheet: Sheet,
    },
    Reconnect {
        review: History,
        sheet: Sheet,
        name: String,
        policy: Policy,
        #[serde(default)]
        locations: bool,
    },
    Sheet {
        id: String,
    },
    Credentials {
        id: String,
        revision: u64,
        access: String,
        secret: String,
        host_key: Option<String>,
    },
    Confirm {
        id: String,
        revision: u64,
    },
    Cancel {
        id: String,
        revision: u64,
    },
    Run {
        id: String,
        revision: u64,
    },
    Policy {
        id: String,
        revision: u64,
        policy: Policy,
        /// Left out, the switch stays as it is.
        locations: Option<bool>,
    },
    Remove {
        id: String,
        revision: u64,
    },
}

impl Runtime {
    fn setup_marker(&self) -> PathBuf {
        self.root.join("updater-api/setup-restore")
    }
    fn setup_progress(&self, state: &str) -> Result<()> {
        replace(&self.setup_marker(), state.as_bytes(), 0o644)
    }
    pub(crate) fn browser_restoring(&self) -> bool {
        fs::read(self.setup_marker()).is_ok_and(|v| v == b"running")
    }
    pub(crate) fn interrupted_restore(&self) -> Result<()> {
        self.setup_progress(INTERRUPTED)
    }
    fn target_file(&self, id: &str) -> Result<PathBuf> {
        validate_id(id)?;
        for extension in DEVICES {
            let path = self.backup_dir().join(format!("{id}.{extension}"));
            if path.try_exists()? {
                return Ok(path);
            }
        }
        Ok(self.backup_dir().join(format!("{id}.json")))
    }
    async fn backup_status(&self) -> Result<Value> {
        let mut targets = Vec::new();
        let jobs = self.backups.lock().await;
        let mut paths = self.backup_files("json")?;
        paths.sort();
        let now = Utc::now().timestamp();
        for path in paths {
            let id = path.file_stem().and_then(|p| p.to_str()).context(BAD)?;
            let state = TargetState::read(&path)?;
            // "Finished, only the clean-up waits" is true of the last backup, not of one that is still to come.
            let failed = state.failed && !(state.error == UNTIDY && state.waiting(now));
            // Nothing tries again by itself while the nightly time is paused.
            let error = if state.error == UNTIDY && !state.policy.enabled {
                UNTIDY_PAUSED
            } else {
                &state.error
            };
            let kind = path
                .extension()
                .and_then(|e| e.to_str())
                .unwrap_or_default();
            let current: Value = fs::read(self.root.join(status_name(id, kind)))
                .ok()
                .and_then(|bytes| serde_json::from_slice(&bytes).ok())
                .unwrap_or_default();
            // While only the clean-up is tried again no backup is running, whatever step the service is at.
            let tidying = state.error == UNTIDY && !state.waiting(now);
            let phase = if tidying && current["phase"] != "probe" {
                json!("retention")
            } else {
                current["phase"].clone()
            };
            targets.push(json!({"id":id,"name":state.name,"revision":state.revision,"policy":state.policy,
                "confirmed":state.confirmed,"last":state.last,"last_probe":state.last_probe,"next":state.next,
                "failed":failed,"error":error,"probe_failed":state.probe_failed,"damaged":state.damaged,"missing":state.missing,"gaps":state.gaps,"left":state.left,
                "locations":state.locations,"kind":path.extension().and_then(|e|e.to_str()).filter(|e|DEVICES.contains(e)).unwrap_or("s3"),"retry":state.retry,
                "warn_at":state.warn_at,"enabled":state.policy.enabled,"untidy":state.failed&&state.error==UNTIDY,"late":state.warn_at<=now,"running":jobs.get(&path).is_some_and(|t|!t.is_finished()),
                "retrying":state.policy.enabled || state.manual.is_some(),"phase":phase,"bytes":current["bytes"],"files":current["files"]}));
        }
        // `storage_locations`: whether there are any is for the application to say, which has them. Named here so that
        // the page shows the switch only where this service knows it.
        Ok(
            json!({"available":true,"cluster":self.cluster.is_some(),"targets":targets,"devices":DEVICES,"storage_locations":null}),
        )
    }
    async fn check_target(&self, target: &mut Target, policy: &Policy) -> Result<Option<u64>> {
        let target = match target {
            Target::Device(d) => {
                return tokio::time::timeout(self.minute, d.check(self))
                    .await
                    .context(device::OFFLINE)?;
            }
            Target::S3(target) => target,
        };
        target.endpoint = origin(&target.endpoint)?;
        target.prefix = target.prefix.trim_matches('/').to_owned();
        // Validate the actual repository path including a placeholder for
        // the random directory that is allocated only when saving.
        let mut validated = target.clone();
        if validated.prefix.is_empty() {
            validated.prefix = "check".into();
        }
        validated.location()?;
        let result = self
            .backup_access(policy, Utc::now().timestamp(), json!({"check":target}))
            .await
            .context(UNAVAILABLE)?;
        ensure!(
            result["checked"] == true,
            match result["cause"].as_str() {
                Some("unreachable") => UNREACHABLE,
                Some("denied") => DENIED,
                Some("unconfirmed") => UNCONFIRMED,
                _ => UNAVAILABLE,
            }
        );
        Ok(None)
    }
    async fn stored_sheet(&self, id: &str) -> Result<Sheet> {
        let state = TargetState::read(&self.target_file(id)?)?;
        let data = self
            .backup_access(
                &state.policy,
                Utc::now().timestamp(),
                json!({"cipher":state.cipher}),
            )
            .await?;
        let sheet: Sheet = serde_json::from_value(data["sheet"].clone())
            .ok()
            .context(BAD)?;
        self.check_sheet(&sheet)?;
        ensure!(sheet.repository == id, DIFFERENT);
        Ok(sheet)
    }
    async fn history(&self, sheet: &Sheet) -> Result<History> {
        self.check_sheet(sheet)?;
        let repo = ResticRepo::open(self, sheet).await?;
        let (rows, _) = repo.known_rows().await?;
        let mut times = Vec::new();
        let mut damaged = 0;
        for row in rows
            .iter()
            .filter(|row| tag(row, "part:") == Some("commit"))
        {
            // As the maintenance does: an incomplete snapshot stays where it is and is reported.
            match row["id"]
                .as_str()
                .context(DIFFERENT)
                .and_then(|id| database_row(&rows, &sheet.host, id))
                .and_then(maintenance::timestamp)
            {
                Ok(at) => times.push(at),
                Err(_) => damaged += 1,
            }
        }
        Ok(History {
            count: times.len(),
            oldest: times.into_iter().min(),
            damaged,
        })
    }
    async fn edit_target(&self, request: Browser) -> Result<()> {
        let (id, revision) = match &request {
            Browser::Cancel { id, revision }
            | Browser::Run { id, revision }
            | Browser::Policy { id, revision, .. }
            | Browser::Credentials { id, revision, .. }
            | Browser::Confirm { id, revision }
            | Browser::Remove { id, revision } => (id, *revision),
            _ => bail!(BAD),
        };
        let path = self.target_file(id)?;
        let mut state = TargetState::read(&path)?;
        ensure!(state.revision == revision, CHANGED);
        if matches!(request, Browser::Cancel { .. }) {
            let mut jobs = self.backups.lock().await;
            ensure!(
                matches!(state.phase.as_str(), "checking" | "saving")
                    && jobs.get(&path).is_some_and(|job| !job.is_finished()),
                CHANGED
            );
            let task = jobs.remove(&path).context(CHANGED)?;
            task.abort();
            let _ = task.await;
            self.stop_night().await?;
            state = TargetState::read(&path)?;
            let now = Utc::now().timestamp();
            state.manual = None;
            if state.next <= now {
                state.next = self.backup_access(&state.policy, now, json!({})).await?["next"]
                    .as_i64()
                    .context(BAD)?;
            }
            if state.probe_due <= now {
                state.probe_due = state.next;
            }
            return state.publish(self, &path, "idle");
        }
        // A service restart loses the task but not a pod still writing to this destination.
        ensure!(self.cluster.is_none() || state.phase != "saving", BUSY);
        ensure!(
            self.backups
                .lock()
                .await
                .get(&path)
                .is_none_or(|t| t.is_finished()),
            BUSY
        );
        let now = Utc::now().timestamp();
        match request {
            Browser::Policy {
                policy, locations, ..
            } => {
                ensure!(
                    policy.hour < 24 && policy.retain_days > 0 && policy.warn_hours > 0,
                    BAD
                );
                let next = self.backup_access(&policy, now, json!({})).await?["next"]
                    .as_i64()
                    .context(BAD)?;
                state.warn_at +=
                    (i64::from(policy.warn_hours) - i64::from(state.policy.warn_hours)) * 3600;
                if state.next > now || !state.policy.enabled {
                    state.next = next;
                }
                // Pausing ends a backup still owed. The switch for storage locations pauses nothing.
                if !policy.enabled && locations.is_none() {
                    state.manual = None;
                }
                state.policy = policy;
                state.locations = locations.unwrap_or(state.locations);
            }
            Browser::Credentials {
                id,
                access,
                secret,
                host_key,
                ..
            } => {
                let mut sheet = self.stored_sheet(&id).await?;
                if let Some(key) = host_key {
                    let Target::Device(d) = &mut sheet.target else {
                        bail!(BAD)
                    };
                    d.fingerprint = lumen_ssh_host_key::fingerprint(&key);
                    d.host_key = key;
                }
                sheet.target.credentials(access, secret);
                self.check_target(&mut sheet.target, &state.policy).await?;
                ResticRepo::open(self, &sheet).await?;
                let sealed = self
                    .backup_access(&state.policy, now, json!({"sheet":sheet}))
                    .await?;
                state.cipher = sealed["cipher"].as_str().context(BAD)?.into();
                state.confirmed = false;
            }
            Browser::Confirm { .. } => state.confirmed = true,
            Browser::Run { .. } => {
                if state.manual.is_none() {
                    state.manual = Some(format!("manual-{}", nonce()?));
                }
                state.retry = 0;
            }
            Browser::Remove { .. } => {
                // Remove only the local booking and status. Never contact the repository.
                let kind = path
                    .extension()
                    .and_then(|e| e.to_str())
                    .unwrap_or_default();
                let status = self.root.join(status_name(id, kind));
                if status.try_exists()? {
                    fs::remove_file(&status)?;
                    sync_parent(&status)?;
                }
                let _ = fs::remove_file(path.with_extension("histories"));
                let _ = fs::remove_dir_all(path.with_extension("work"));
                fs::remove_file(&path)?;
                return sync_parent(&path);
            }
            _ => bail!(BAD),
        }
        state.publish(self, &path, "ready")
    }
    async fn dispatch_backup(self: &Arc<Self>, request: Browser) -> Result<Value> {
        match request {
            Browser::Availability if self.cluster.is_some() => {
                return Ok(json!({"available":false}));
            }
            Browser::Availability => {
                let marker = fs::read_to_string(self.setup_marker()).unwrap_or_default();
                let error = (!marker.is_empty() && marker != "running").then_some(&marker);
                return Ok(json!({"available":true,"running":marker=="running","error":error}));
            }
            Browser::Inspect { sheet } => return Ok(json!(self.history(&sheet).await?)),
            Browser::Status => return self.backup_status().await,
            Browser::Sheet { id } => {
                return self.stored_sheet(&id).await?.export();
            }
            Browser::List { sheet } => {
                self.ensure_empty().await?;
                let repo = ResticRepo::open(self, &sheet).await?;
                return repo.stands().await;
            }
            Browser::Details { sheet, id } => {
                self.ensure_empty().await?;
                let repo = ResticRepo::open(self, &sheet).await?;
                parts(&repo.rows().await?, &sheet.host, &id)?;
                let config = repo.of_stand(|| repo.configuration(&id)).await?;
                self.release_matches(&config.release)?;
                self.secret_files(&config.secret)?;
                return Ok(json!(config.missing));
            }
            Browser::HostKey {
                address: Some(address),
                port: Some(port),
                id: None,
            } => return ssh::offered(self, &address, port).await,
            Browser::HostKey {
                address: None,
                port: None,
                id: Some(id),
            } => {
                let Target::Device(d) = self.stored_sheet(&id).await?.target else {
                    bail!(BAD)
                };
                ensure!(!d.host_key.is_empty(), BAD);
                let mut offered = ssh::offered(self, &d.address, d.port).await?;
                offered["previous"] = json!(d.fingerprint);
                offered["address"] = json!(d.address);
                offered["port"] = json!(d.port);
                return Ok(offered);
            }
            Browser::HostKey { .. } => bail!(BAD),
            Browser::Check { mut target } => {
                self.proof()?;
                match self.check_target(&mut target, &Policy::default()).await {
                    Ok(Some(free)) => return Ok(json!({"checked":true,"free":free})),
                    Ok(None) => {}
                    Err(e) => {
                        if let Some(detail) = e.downcast_ref::<device::Diagnostic>() {
                            return Ok(
                                json!({"checked":false,"error":device::FAILED,"detail":detail.0}),
                            );
                        } else {
                            return Err(e);
                        }
                    }
                }
                return Ok(json!({"checked":true}));
            }
            _ => {}
        }
        // The updater briefly holds this lock on every tick, including
        // startup. Allow the observation to finish before reporting busy.
        let operation = tokio::time::timeout(self.minute / 8, self.operation.clone().lock_owned())
            .await
            .map_err(|_| anyhow!(BUSY))?;
        let host = self.host_lock_synced(None)?;
        ensure!(
            !self.restoring()? && !self.root.join("updater-api/maintenance").exists(),
            BUSY
        );
        {
            let state = self.state.lock().unwrap();
            ensure!(
                !state.switch_pending()
                    && state.renewal.is_none()
                    && state.phase != "recovery_failed",
                BUSY
            );
            ensure!(
                !state
                    .plan
                    .as_ref()
                    .is_some_and(|plan| plan.open(Utc::now().timestamp())),
                BUSY
            );
        }
        match request {
            Browser::Restore { sheet, id } => {
                ensure!(self.state.lock().unwrap().plan.is_none(), BUSY);
                validate_id(&id)?;
                self.verify_installation().await?;
                self.ensure_empty().await?;
                self.stop_backups().await?;
                self.setup_progress("running")?;
                let rt = self.clone();
                tokio::spawn(async move {
                    let _guards = (operation, host);
                    let result = Box::pin(rt.restore_selected(&sheet, &id)).await;
                    if let Err(error) = result {
                        // If the application is already down, no browser can
                        // press Cancel. Reopen the empty package on failure.
                        if rt.restoring().unwrap_or(true)
                            && rt.finish_browser_restore().await.is_err()
                        {
                            rt.restart.notify_one();
                            return;
                        }
                        let _ = rt.setup_progress(&public_error(&error, INTERRUPTED));
                    } else {
                        let _ = rt.setup_progress("");
                    }
                });
                return Ok(json!({"accepted":true}));
            }
            Browser::Add {
                mut target,
                name,
                policy,
                locations,
            } => {
                ensure!(
                    !name.trim().is_empty()
                        && !name.chars().any(char::is_control)
                        && policy.retain_days > 0
                        && policy.warn_hours > 0,
                    BAD
                );
                self.proof()?;
                self.check_target(&mut target, &policy).await?;
                let sheet = self.init_backup(target).await?;
                self.configure_backup(&sheet, name, policy, locations)
                    .await?;
            }
            Browser::Reconnect {
                review,
                sheet,
                name,
                policy,
                locations,
            } => {
                ensure!(!self.target_file(&sheet.repository)?.exists(), CHANGED);
                ensure!(review == self.history(&sheet).await?, CHANGED);
                self.proof()?;
                // As when adding: access that cannot write and delete would only fail at night.
                self.check_target(&mut sheet.target.clone(), &policy)
                    .await?;
                self.configure_backup(&sheet, name, policy, locations)
                    .await?;
            }
            other => self.edit_target(other).await?,
        }
        self.backup_tick(Utc::now().timestamp()).await?;
        self.backup_status().await
    }
    pub(crate) async fn browser_backup(self: &Arc<Self>, body: Value) -> Value {
        if body["action"] == "reconnect" && !body["policy"]["retain_days"].is_u64() {
            return json!({"ok":false,"error":BAD});
        }
        let named = body["id"].as_str().and_then(|id| self.target_file(id).ok());
        let reserve = if body["target"]["kind"].is_string()
            || body["sheet"]["target"]["kind"].is_string()
            || named.is_some_and(|path| path.extension().is_some_and(|e| e != "json"))
        {
            DEVICE_UNAVAILABLE
        } else {
            UNAVAILABLE
        };
        let Ok(request) = serde_json::from_value(body) else {
            return json!({"ok":false,"error":BAD});
        };
        match tokio::time::timeout(Duration::from_secs(115), self.dispatch_backup(request)).await {
            Ok(Ok(data)) => json!({"ok":true,"data":data}),
            Ok(Err(err)) => json!({"ok":false,"error":public_error(&err,reserve)}),
            Err(_) => json!({"ok":false,"error":reserve}),
        }
    }
}

/// The sentences of the service that a person may read.
const SENTENCES: &[&str] = &[
    device::NAME,
    device::OFFLINE,
    device::LOGIN,
    device::MISSING,
    device::FULL,
    device::KEY,
    device::HANDSHAKE,
    device::WEAK,
    device::RIGHTS,
    device::OLD,
    device::FAILED,
    LOCKED,
    UNSUITABLE,
    night::START,
    night::SOURCE,
    night::LEGACY,
    night::SILENT,
    night::MOUNT,
    BAD,
    DIFFERENT,
    NOT_EMPTY,
    VERSION,
    NEWER,
    BUSY,
    CHANGED,
    UNTIDY,
    DAMAGED_STAND,
    UNREACHABLE,
    DENIED,
    UNCONFIRMED,
];

// Do not interpolate storage errors, submitted JSON or child diagnostics.
fn public_error(error: &anyhow::Error, fallback: &'static str) -> String {
    if let Some(lost) = error.downcast_ref::<restore::Lost>() {
        return lost.to_string();
    }
    if let Some(missing) = error.downcast_ref::<restore::MissingSpace>() {
        return missing.to_string();
    }
    if let Some(path) = error.downcast_ref::<restore::Immovable>() {
        return path.to_string();
    }
    if error.is::<device::Diagnostic>() {
        return device::FAILED.into();
    }
    error
        .downcast_ref::<&'static str>()
        .copied()
        .filter(|s| SENTENCES.contains(s))
        .unwrap_or(fallback)
        .to_owned()
}

impl ResticRepo<'_> {
    /// A read of one chosen stand. It is the stand that is damaged where the read fails without a sentence of its
    /// own twice, and the store still opens after each try: a listing can come back empty or short once, and the
    /// store can return just after restic gave up. A store that says nothing for a minute is named as that.
    pub(in crate::runtime::server_backup) async fn of_stand<T, F>(
        &self,
        read: impl Fn() -> F,
    ) -> Result<T>
    where
        F: std::future::Future<Output = Result<T>>,
    {
        for _ in 0..2 {
            let result = read().await;
            if !result
                .as_ref()
                .is_err_and(|error| night_error(error).is_empty())
            {
                return result;
            }
            match tokio::time::timeout(self.runtime.minute, self.identity()).await {
                Ok(Ok(_)) => {}
                Ok(Err(_)) => return result,
                Err(_) => bail!(UNREACHABLE),
            }
        }
        bail!(DAMAGED_STAND)
    }
}

// Never copy a diagnostic from a container into the page. A mount name comes only from
// the local manifest builder, never from a log line.
pub(in crate::runtime::server_backup) fn pod_sentence(text: &str) -> &'static str {
    SENTENCES
        .iter()
        .copied()
        .find(|s| *s == text && *s != BAD)
        .unwrap_or(night::FAILED)
}

/// What a failed night may say: the night names its steps around the cause, and the sentence sits below them.
pub(in crate::runtime::server_backup) fn night_error(error: &anyhow::Error) -> String {
    error
        .chain()
        .map(ToString::to_string)
        .find(|text| {
            SENTENCES.contains(&text.as_str())
                || text
                    .strip_prefix(night::MOUNT)
                    .is_some_and(|p| p.starts_with(" /"))
        })
        .unwrap_or_default()
}

#[cfg(test)]
#[test]
fn the_night_keeps_the_sentence_below_the_named_step() {
    let error = anyhow!(DIFFERENT)
        .context("Zuordnung")
        .context("Bestandsvergleich");
    assert_eq!(night_error(&error), DIFFERENT);
    assert_eq!(night_error(&anyhow!("storage detail")), "");
}

#[cfg(test)]
#[tokio::test]
async fn names_prerequisites_before_saving() {
    let (rt, sheet) = super::tests::fixture("prerequisites");
    fs::write(rt.root.join("reply"), r#"{"checked":true,"services":{}}"#).unwrap();
    let check = json!({"action":"check","target":sheet.target});
    assert_eq!(rt.browser_backup(check).await["error"], VERSION);
    assert!(rt.backup_files("json").unwrap().is_empty());
    fs::remove_dir_all(&rt.root).unwrap();
}

#[cfg(test)]
#[tokio::test]
async fn proton_services_are_no_reason_to_refuse_a_backup() {
    let (mut rt, sheet) = super::tests::fixture("proton-precheck");
    let _ = crate::runtime::server_backup::tests::installed(Arc::get_mut(&mut rt).unwrap(), 1);
    fs::write(
        rt.root.join("reply"),
        r#"{"checked":true,"services":{"bridge":{"labels":{"org.lumen.bridge":"proton_mail"}}}}"#,
    )
    .unwrap();
    let check = json!({"action":"check","target":sheet.target});
    let reply = rt.browser_backup(check).await;
    assert!(!reply.to_string().contains("Proton"), "{reply}");
    fs::remove_dir_all(&rt.root).unwrap();
}

#[cfg(test)]
#[tokio::test]
async fn names_missing_gigabytes_without_leaking_the_internal_path() {
    let (rt, sheet) = super::tests::fixture("space");
    fs::create_dir_all(rt.root.join("app")).unwrap();
    fs::write(
        rt.root.join("reply"),
        "fs size used available\nroot 5000000 5000000 0",
    )
    .unwrap();
    let repo = ResticRepo::new(&rt, &sheet).unwrap();
    let error = repo
        .reserve(BTreeMap::from([("app", 0)]))
        .await
        .unwrap_err();
    assert_eq!(
        public_error(&error, UNAVAILABLE),
        "Für das Zurückholen fehlen 3 GB Speicherplatz. Gib Platz frei und versuche es erneut."
    );
    fs::remove_dir_all(&rt.root).unwrap();
}

#[cfg(test)]
#[tokio::test]
async fn an_unreadable_stand_is_damaged_only_while_the_store_still_opens() {
    let (mut rt, sheet) = super::tests::fixture("damaged-stand");
    std::sync::Arc::get_mut(&mut rt).unwrap().minute = Duration::from_secs(5);
    let rows: Vec<Value> = ["commit", "before", "db", "after"]
        .iter()
        .enumerate()
        .map(|(i, part)| {
            json!({"id":format!("{i:064x}"),"hostname":sheet.host,
                "tags":["lumen-server","run:one",format!("part:{part}")]})
        })
        .collect();
    fs::write(rt.root.join("rows"), json!(rows).to_string()).unwrap();
    fs::write(rt.root.join("reply"), "t").unwrap(); // an empty installation
    let details = json!({"action":"details","sheet":sheet,"id":format!("{:064x}", 0)});
    // `gone`: the store goes away with the failing read, or with the second one.
    for (dump, said) in [
        (
            "exit 1",
            "Dieser Stand ist beschädigt. Wähle einen anderen.",
        ),
        ("touch gone; exit 1", UNAVAILABLE),
        (
            "[ -e again ] && touch gone; touch again; exit 1",
            UNAVAILABLE,
        ),
    ] {
        let _ = fs::remove_file(rt.root.join("gone"));
        let restic = format!(
            "#!/bin/sh\ncase \"$7\" in cat) [ ! -e gone ] && cat repository;; snapshots) cat rows;; dump) {dump};; esac\n"
        );
        fs::write(rt.root.join("restic"), restic).unwrap();
        assert_eq!(rt.browser_backup(details.clone()).await["error"], said);
    }
    // The store opens no more and says nothing: restic keeps trying, past the minute.
    fs::remove_file(rt.root.join("gone")).unwrap();
    let restic = "#!/bin/sh\ncase \"$7\" in cat) [ ! -e gone ] || exec sleep 600; cat repository;; snapshots) cat rows;; dump) touch gone; exit 1;; esac\n";
    fs::write(rt.root.join("restic"), restic).unwrap();
    assert_eq!(
        rt.browser_backup(details).await["error"],
        "Der Speicher antwortet nicht. Prüfe die Adresse, ob der Speicher läuft und ob sein Zertifikat gültig ist."
    );
    fs::remove_dir_all(&rt.root).unwrap();
}

#[cfg(test)]
#[tokio::test]
async fn names_why_a_target_fails_only_where_the_check_knows_it() {
    let (mut rt, sheet) = super::tests::fixture("check-cause");
    let _ = crate::runtime::server_backup::tests::installed(
        std::sync::Arc::get_mut(&mut rt).unwrap(),
        1,
    );
    let check = json!({"action":"check","target":sheet.target});
    for (answer, said) in [
        (
            r#""checked":false,"cause":"unreachable""#,
            "Der Speicher antwortet nicht. Prüfe die Adresse, ob der Speicher läuft und ob sein Zertifikat gültig ist.",
        ),
        (
            r#""checked":false,"cause":"denied""#,
            "Der Speicher lehnt den Zugang ab. Prüfe den Namen des Buckets, die Schlüssel, ihre Rechte und die Uhrzeit des Servers.",
        ),
        (
            r#""checked":false,"cause":"unconfirmed""#,
            "Nach dem Löschen sagt der Speicher nicht, dass die Datei weg ist. Ohne diese Antwort macht das Aufräumen nie wieder Platz frei. Prüfe, ob die Schlüssel die Dateien im ganzen Bucket auflisten dürfen, nicht nur in einem Ordner, oder nimm einen anderen Speicher.",
        ),
        (r#""checked":false,"cause":"""#, UNAVAILABLE),
        (r#""checked":false"#, UNAVAILABLE),
    ] {
        let reply = format!(r#"{{"services":{{}},{answer}}}"#);
        fs::write(rt.root.join("reply"), reply).unwrap();
        assert_eq!(rt.browser_backup(check.clone()).await["error"], said);
    }
    fs::remove_dir_all(&rt.root).unwrap();
}
