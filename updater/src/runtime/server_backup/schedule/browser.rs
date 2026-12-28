//! Private Docker socket. The status is a projection, never a TargetState or
//! a Sheet. Only the explicit sheet action may return repository credentials.
use super::*;

const UNAVAILABLE: &str =
    "Prüfe die Adresse, den Bucket und die Zugriffsrechte beim Speicheranbieter.";
pub(super) const CHANGED: &str = "Das Ziel hat sich geändert. Bitte lade die Seite neu.";
const INTERRUPTED: &str =
    "Das Zurückholen wurde unterbrochen. Prüfe das Rettungsblatt und versuche es erneut.";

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
    Check {
        target: Target,
    },
    Add {
        target: Target,
        name: String,
        policy: Policy,
    },
    Inspect {
        sheet: Sheet,
    },
    Reconnect {
        review: History,
        sheet: Sheet,
        name: String,
        policy: Policy,
    },
    Sheet {
        id: String,
    },
    Credentials {
        id: String,
        revision: u64,
        access: String,
        secret: String,
    },
    Confirm {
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
        Ok(self.backup_dir().join(format!("{id}.json")))
    }
    async fn backup_status(&self) -> Result<Value> {
        let mut targets = Vec::new();
        let jobs = self.backups.lock().await;
        let mut paths = self.backup_files("json")?;
        paths.sort();
        for path in paths {
            let id = path.file_stem().and_then(|p| p.to_str()).context(BAD)?;
            let state = TargetState::read(&path)?;
            let current: Value = fs::read(self.root.join(format!("updater-api/backup-{id}.json")))
                .ok()
                .and_then(|bytes| serde_json::from_slice(&bytes).ok())
                .unwrap_or_default();
            targets.push(json!({"id":id,"name":state.name,"revision":state.revision,"policy":state.policy,
                "confirmed":state.confirmed,"last":state.last,"last_probe":state.last_probe,"next":state.next,
                "failed":state.failed,"error":state.error,"probe_failed":state.probe_failed,"damaged":state.damaged,"missing":state.missing,"gaps":state.gaps,
                "late":state.warn_at<=Utc::now().timestamp(),"running":jobs.get(&path).is_some_and(|t|!t.is_finished()),
                "phase":current["phase"],"bytes":current["bytes"],"files":current["files"]}));
        }
        Ok(json!({"available":true,"targets":targets}))
    }
    async fn check_target(&self, target: &mut Target, policy: &Policy) -> Result<()> {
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
        ensure!(result["checked"] == true, UNAVAILABLE);
        Ok(())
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
        let repo = S3::new(self, sheet)?;
        ensure!(repo.identity().await? == sheet.repository, DIFFERENT);
        let rows = repo.rows().await?;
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
            Browser::Run { id, revision }
            | Browser::Policy { id, revision, .. }
            | Browser::Credentials { id, revision, .. }
            | Browser::Confirm { id, revision }
            | Browser::Remove { id, revision } => (id, *revision),
            _ => bail!(BAD),
        };
        let path = self.target_file(id)?;
        let mut state = TargetState::read(&path)?;
        ensure!(state.revision == revision, CHANGED);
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
            Browser::Policy { policy, .. } => {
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
                if !policy.enabled {
                    state.manual = None;
                }
                state.policy = policy;
            }
            Browser::Credentials {
                id, access, secret, ..
            } => {
                let mut sheet = self.stored_sheet(&id).await?;
                sheet.target.access = access;
                sheet.target.secret = secret;
                self.check_target(&mut sheet.target, &state.policy).await?;
                ensure!(S3::new(self, &sheet)?.identity().await? == id, DIFFERENT);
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
                // Remove only the local booking and status. Never contact S3.
                let status = self.root.join(format!("updater-api/backup-{id}.json"));
                if status.try_exists()? {
                    fs::remove_file(&status)?;
                    sync_parent(&status)?;
                }
                let _ = fs::remove_file(path.with_extension("histories"));
                fs::remove_file(&path)?;
                return sync_parent(&path);
            }
            _ => bail!(BAD),
        }
        state.publish(self, &path, "ready")
    }
    async fn dispatch_backup(self: &Arc<Self>, request: Browser) -> Result<Value> {
        match request {
            Browser::Availability => {
                let marker = fs::read_to_string(self.setup_marker()).unwrap_or_default();
                let error = (!marker.is_empty() && marker != "running").then_some(&marker);
                return Ok(json!({"available":true,"running":marker=="running","error":error}));
            }
            Browser::Inspect { sheet } => return Ok(json!(self.history(&sheet).await?)),
            Browser::Status => return self.backup_status().await,
            Browser::Sheet { id } => {
                return Ok(serde_json::to_value(self.stored_sheet(&id).await?)?);
            }
            Browser::List { sheet } => {
                self.ensure_empty().await?;
                let repo = S3::new(self, &sheet)?;
                ensure!(repo.identity().await? == sheet.repository, DIFFERENT);
                return repo.stands().await;
            }
            Browser::Details { sheet, id } => {
                self.ensure_empty().await?;
                let repo = S3::new(self, &sheet)?;
                ensure!(repo.identity().await? == sheet.repository, DIFFERENT);
                parts(&repo.rows().await?, &sheet.host, &id)?;
                let config = repo.configuration(&id).await?;
                self.release_matches(&config.release)?;
                return Ok(json!(config.missing));
            }
            Browser::Check { mut target } => {
                self.backup_release().await?;
                self.check_target(&mut target, &Policy::default()).await?;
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
            } => {
                ensure!(
                    !name.trim().is_empty()
                        && !name.chars().any(char::is_control)
                        && policy.retain_days > 0
                        && policy.warn_hours > 0,
                    BAD
                );
                self.backup_release().await?;
                self.check_target(&mut target, &policy).await?;
                let sheet = self.init_backup(target).await?;
                self.configure_backup(&sheet, name, policy).await?;
            }
            Browser::Reconnect {
                review,
                sheet,
                name,
                policy,
            } => {
                ensure!(!self.target_file(&sheet.repository)?.exists(), CHANGED);
                ensure!(review == self.history(&sheet).await?, CHANGED);
                self.backup_release().await?;
                // As when adding: access that cannot write and delete would only fail at night.
                self.check_target(&mut sheet.target.clone(), &policy)
                    .await?;
                self.configure_backup(&sheet, name, policy).await?;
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
        let Ok(request) = serde_json::from_value(body) else {
            return json!({"ok":false,"error":BAD});
        };
        match tokio::time::timeout(Duration::from_secs(115), self.dispatch_backup(request)).await {
            Ok(Ok(data)) => json!({"ok":true,"data":data}),
            Ok(Err(err)) => json!({"ok":false,"error":public_error(&err,UNAVAILABLE)}),
            Err(_) => json!({"ok":false,"error":UNAVAILABLE}),
        }
    }
}

/// The sentences of the service that a person may read.
const SENTENCES: [&str; 9] = [
    BAD, DIFFERENT, NOT_EMPTY, VERSION, NEWER, PROTON, BUSY, CHANGED, UNTIDY,
];

// Do not interpolate storage errors, submitted JSON or child diagnostics.
fn public_error(error: &anyhow::Error, fallback: &'static str) -> String {
    if let Some(missing) = error.downcast_ref::<restore::MissingSpace>() {
        return missing.to_string();
    }
    if let Some(path) = error.downcast_ref::<restore::Immovable>() {
        return path.to_string();
    }
    error
        .downcast_ref::<&'static str>()
        .copied()
        .filter(|s| SENTENCES.contains(s))
        .unwrap_or(fallback)
        .to_owned()
}

/// What a failed night may say: the night names its steps around the cause, and the sentence sits below them.
pub(super) fn night_error(error: &anyhow::Error) -> String {
    error
        .chain()
        .map(ToString::to_string)
        .find(|text| SENTENCES.contains(&text.as_str()))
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
async fn names_the_proton_services_before_saving() {
    let (rt, sheet) = super::tests::fixture("proton-precheck");
    fs::write(
        rt.root.join("reply"),
        r#"{"checked":true,"services":{"bridge":{"labels":{"org.lumen.bridge":"proton_mail"}}}}"#,
    )
    .unwrap();
    let check = json!({"action":"check","target":sheet.target});
    let reply = rt.browser_backup(check).await;
    assert!(
        reply["error"]
            .as_str()
            .is_some_and(|s| s.contains("Proton"))
    );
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
    let repo = S3::new(&rt, &sheet).unwrap();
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
