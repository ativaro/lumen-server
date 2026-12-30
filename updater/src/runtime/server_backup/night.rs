//! Only save_server needs the data claims. A single pod per installation, rediscovered by name.
//! The application volume already has a private update directory excluded from the snapshots.
//! It carries the sealed request and the two caches, never a password or a schedule.
use super::*;

const ROOT: &str = "/var/lib/lumen-updater";
const SETTINGS: &str = "/etc/lumen-updater";
const NOTE: &str = "app/server-updates";
const OWNER: &str = "org.lumen.backup";

#[derive(Debug)]
pub(super) struct Deferred(pub &'static str);
impl std::fmt::Display for Deferred {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.0)
    }
}
impl std::error::Error for Deferred {}

fn named<'a>(spec: &'a Value, name: &str) -> Option<&'a Value> {
    spec["containers"]
        .as_array()?
        .iter()
        .find(|c| c["name"] == name)
}

fn device_store<'a>(spec: &'a Value, digest: &str) -> Option<&'a Value> {
    spec["containers"]
        .as_array()?
        .iter()
        .find(|container| container["image"].as_str().and_then(digest_of) == Some(digest))
}

pub(super) const START: &str = "Der Sicherungspod konnte nicht starten.";
pub(super) const SOURCE: &str = "Die Adresse oder ein Datenträger von Lumen wurde nicht gefunden.";
pub(super) const LEGACY: &str =
    "Die Gerätesicherung läuft nicht auf dem Knoten von Lumen oder ist nicht bereit.";
pub(super) const MOUNT: &str = "Der Datenträger fehlt oder lässt sich nicht einhängen.";
pub(super) const SILENT: &str =
    "Der Cluster antwortet nicht. Lumen konnte die Sicherung nicht prüfen.";
pub(super) const FAILED: &str = "Die Serversicherung konnte nicht abgeschlossen werden.";

fn ready(pod: &Value) -> bool {
    pod["metadata"]["deletionTimestamp"].is_null()
        && pod["status"]["conditions"].as_array().is_some_and(|rows| {
            rows.iter()
                .any(|c| c["type"] == "Ready" && c["status"] == "True")
        })
}

fn volume<'a>(spec: &'a Value, mount: &Value) -> Option<&'a Value> {
    spec["volumes"]
        .as_array()?
        .iter()
        .find(|v| v["name"] == mount["name"])
}

struct Sources {
    app: Value,
    separate: Option<Value>,
    rest: String,
    origin: String,
}

struct Mounts {
    volumes: Vec<Value>,
    mounts: Vec<Value>,
}

impl Mounts {
    fn add(&mut self, spec: &Value, container: &Value, root: &str, to: &str) -> Result<()> {
        let mut found = false;
        for mount in container["volumeMounts"].as_array().into_iter().flatten() {
            let Some(path) = mount["mountPath"].as_str() else {
                continue;
            };
            let Ok(relative) = Path::new(path).strip_prefix(root) else {
                continue;
            };
            let missing = || anyhow!("{MOUNT} {path}");
            let at_root = relative.as_os_str().is_empty();
            found |= at_root;
            let claim = volume(spec, mount)
                .map(|v| &v["persistentVolumeClaim"])
                .ok_or_else(missing)?;
            if claim["claimName"].as_str().is_none_or(str::is_empty)
                || !mount["subPathExpr"].is_null()
                || relative
                    .components()
                    .any(|p| !matches!(p, std::path::Component::Normal(_)))
                || (to == "app"
                    && at_root
                    && (mount["readOnly"] == true || claim["readOnly"] == true))
            {
                return Err(missing());
            }
            let name = match self
                .volumes
                .iter()
                .find(|v| v["persistentVolumeClaim"]["claimName"] == claim["claimName"])
            {
                Some(v) => v["name"].clone(),
                None => {
                    let name = json!(format!("claim-{}", self.volumes.len()));
                    self.volumes
                        .push(json!({"name":name,"persistentVolumeClaim":claim}));
                    name
                }
            };
            let mut target = mount.clone();
            target["name"] = name;
            let mut dest = Path::new(ROOT).join(to);
            if !at_root {
                dest.push(relative);
            }
            target["mountPath"] = json!(dest);
            if to != "app" || !at_root {
                target["readOnly"] = json!(true);
            }
            self.mounts.push(target);
        }
        ensure!(found, "{MOUNT} {root}");
        Ok(())
    }
}

fn resources(overrides: Value) -> Value {
    let mut values =
        json!({"requests":{"cpu":"250m","memory":"512Mi"},"limits":{"cpu":"1","memory":"2Gi"}});
    for kind in ["requests", "limits"] {
        if let Some(fields) = overrides[kind].as_object() {
            for (key, value) in fields {
                if !value.is_null() {
                    values[kind][key] = value.clone();
                }
            }
        }
    }
    values
}

impl Runtime {
    pub(super) fn in_night_pod(&self) -> bool {
        self.cluster.is_some() && self.itself.is_none()
    }
    fn night_name(&self) -> String {
        format!("{}-night", self.cluster().name)
    }

    // Retry reads, never actions. A definite negative answer (including a full disk) is final.
    pub(super) async fn cluster_read<T, F: Future<Output = Result<T>>>(
        &self,
        read: impl Fn() -> F,
    ) -> Result<T> {
        if self.cluster.is_none() {
            return read().await;
        }
        tokio::time::timeout(self.minute * 5, async {
            loop {
                match read().await {
                    Err(e) if !e.is::<Deferred>() && !e.is::<restore::MissingSpace>() => {
                        tokio::time::sleep(self.tick * 3).await;
                    }
                    result => return result,
                }
            }
        })
        .await
        .context(SILENT)?
    }
    pub(super) async fn app_for_backup(&self) -> Result<()> {
        let name = format!("statefulset/{}-app", self.cluster().name);
        let args = [name.as_str()];
        let set = self.cluster_read(|| self.get(&args)).await?;
        ensure!(
            set["spec"]["replicas"] != 0
                && set["metadata"]["annotations"]["org.lumen.busy"].is_null(),
            Deferred("deferred")
        );
        Ok(())
    }
    // NotFound is a completed read. A truncated response is not.
    async fn pod_if_present(&self, name: &str) -> Result<Option<Value>> {
        let resource = format!("pod/{name}");
        let args = [resource.as_str(), "--ignore-not-found", "-o", "json"];
        self.cluster_read(|| async {
            let out = self.kubectl("get", &args).await?;
            if out.trim().is_empty() {
                return Ok(None);
            }
            Ok(Some(serde_json::from_str(&out)?))
        })
        .await
    }

    async fn app_pod(&self) -> Result<Value> {
        self.pod_if_present(&format!("{}-app-0", self.cluster().name))
            .await?
            .context(Deferred("deferred"))
    }
    // During a rollout the templates may already point at the next version.
    async fn night_sources(&self, release: &Envelope, starting: bool) -> Result<Sources> {
        if starting {
            self.app_for_backup().await?;
        }
        let name = &self.cluster().name;
        let app = self.app_pod().await?;
        let spec = &app["spec"];
        let node = &spec["nodeName"];
        let db = self.get(&[&format!("pod/{name}-db-0")]).await?;
        if starting {
            ensure!(
                node.is_string() && ready(&app) && ready(&db),
                Deferred("deferred")
            );
        }
        let address = self
            .api_variable("LUMEN_ORIGIN")
            .await
            .and_then(|s| origin(&s))
            .map_err(|_| anyhow!(SOURCE))?;
        let installed = self.signed(release).context(VERSION)?;
        let rest = installed
            .images
            .get("rest")
            .and_then(|image| digest_of(image))
            .context(VERSION)?;
        let separate = if device_store(spec, rest).is_some() {
            None
        } else {
            let deployment = self
                .get(&[&format!("deployment/{name}-backups")])
                .await
                .context(LEGACY)?;
            let list = self.pods(&deployment).await?;
            Some(
                list["items"]
                    .as_array()
                    .context(LEGACY)?
                    .iter()
                    .find(|p| {
                        (!starting || (ready(p) && &p["spec"]["nodeName"] == node))
                            && device_store(&p["spec"], rest).is_some()
                    })
                    .context(LEGACY)?
                    .clone(),
            )
        };
        let mut digests = BTreeSet::new();
        for pod in [&app, &db].into_iter().chain(separate.iter()) {
            digests.extend(cluster::images(&pod["spec"]));
        }
        ensure!(Running::Digests(digests).runs(&installed), VERSION);
        Ok(Sources {
            app,
            separate,
            origin: address,
            rest: rest.into(),
        })
    }
    pub(super) async fn verify_running(&self, release: &Envelope) -> Result<()> {
        if let Some(cluster) = &self.cluster {
            ensure!(
                self.night_sources(release, false).await?.origin == cluster.origin,
                VERSION
            );
        }
        Ok(())
    }

    async fn night_manifest(&self, id: &str, release: &Envelope) -> Result<Value> {
        let name = &self.cluster().name;
        let sources = self.night_sources(release, true).await?;
        let spec = &sources.app["spec"];
        let node = &spec["nodeName"];
        let api = named(spec, "api").context(SOURCE)?;
        let own = self
            .get(&[&format!("pod/{}", self.itself.as_ref().context(START)?.id)])
            .await?;
        let service = &own["spec"];
        let updater = named(service, "updater").context(START)?;
        let settings = updater["volumeMounts"]
            .as_array()
            .and_then(|rows| rows.iter().find(|m| m["mountPath"] == SETTINGS))
            .and_then(|m| volume(service, m))
            .context(START)?;
        let mut data = Mounts {
            volumes: vec![
                json!({"name":"state","emptyDir":{}}),
                json!({"name":"tmp","emptyDir":{}}),
                json!({"name":"settings","configMap":settings["configMap"].as_object().context(START)?}),
            ],
            mounts: vec![
                json!({"name":"state","mountPath":ROOT}),
                json!({"name":"tmp","mountPath":"/tmp"}),
                json!({"name":"settings","mountPath":SETTINGS,"readOnly":true}),
            ],
        };
        data.add(spec, api, "/data", "app")?;
        data.add(spec, api, "/service-keys", "keys")?;
        let storage = sources.separate.as_ref().map_or(spec, |p| &p["spec"]);
        data.add(
            storage,
            device_store(storage, &sources.rest).context(LEGACY)?,
            "/data",
            "backups",
        )?;
        let resources = resources(
            std::env::var("LUMEN_BACKUP_RESOURCES")
                .ok()
                .and_then(|v| serde_json::from_str(&v).ok())
                .unwrap_or_default(),
        );
        let mut security = updater["securityContext"].clone();
        for field in ["runAsUser", "runAsGroup"] {
            let value = &api["securityContext"][field];
            if !value.is_null() {
                security[field] = value.clone();
            } else if let Some(fields) = security.as_object_mut() {
                fields.remove(field);
            }
        }
        let labels = json!({"app.kubernetes.io/name":"lumen-server","app.kubernetes.io/instance":name,"app.kubernetes.io/component":"night"});
        let mut env = vec![json!({"name":"LUMEN_UPDATER_NAME","value":name})];
        if let Ok(work) = std::env::var("LUMEN_BACKUP_WORK_BYTES") {
            env.push(json!({"name":"LUMEN_BACKUP_WORK_BYTES","value":work}));
        }
        // Let the scheduler report a shortage instead of bypassing it with nodeName.
        Ok(
            json!({"apiVersion":"v1","kind":"Pod","metadata":{"name":self.night_name(),"labels":labels,"annotations":{(OWNER):id}},
            "spec":{"restartPolicy":"Never","serviceAccountName":service["serviceAccountName"],"securityContext":spec["securityContext"],
                "affinity":{"nodeAffinity":{"requiredDuringSchedulingIgnoredDuringExecution":{"nodeSelectorTerms":[{"matchFields":[{"key":"metadata.name","operator":"In","values":[node]}]}]}}},
                "tolerations":spec["tolerations"],"imagePullSecrets":service["imagePullSecrets"],"volumes":data.volumes,
                "containers":[{"name":"night","image":updater["image"],"imagePullPolicy":updater["imagePullPolicy"],"args":["night"],"env":env,
                    "securityContext":security,"resources":resources,"volumeMounts":data.mounts}]}}),
        )
    }
    async fn read_night(&self) -> Result<Option<Value>> {
        let Some(pod) = self.pod_if_present(&self.night_name()).await? else {
            return Ok(None);
        };
        let owner = pod["metadata"]["annotations"][OWNER]
            .as_str()
            .context(START)?;
        validate_id(owner).map_err(|_| anyhow!(START))?;
        Ok(Some(pod))
    }
    async fn remove_night(&self, pod: &Value) -> Result<()> {
        let name = format!("pod/{}", self.night_name());
        // A dead kubelet cannot acknowledge deletion. Never force it, nor unlock while the object exists.
        if !lost_node(pod)
            && self
                .kubectl(
                    "delete",
                    &[&name, "--ignore-not-found", "--wait=true", "--timeout=45s"],
                )
                .await
                .is_ok()
        {
            return Ok(());
        }
        self.kubectl("delete", &[&name, "--ignore-not-found", "--wait=false"])
            .await?;
        Ok(())
    }

    // A pod outlives the scheduler that launched it. A deletion on an unreachable node
    // can stay listed as Running without ever receiving a NodeLost reason.
    pub(super) async fn night_running(&self) -> Result<bool> {
        Ok(self.cluster.is_some()
            && self.backup_dir().is_dir()
            && self.read_night().await?.is_some_and(|pod| {
                pod["metadata"]["deletionTimestamp"].is_null()
                    && !lost_node(&pod)
                    && !matches!(
                        pod["status"]["phase"].as_str(),
                        Some("Succeeded" | "Failed")
                    )
            }))
    }

    pub(super) async fn stop_night(&self) -> Result<()> {
        if self.cluster.is_some()
            && self.backup_dir().is_dir()
            && let Some(pod) = self.read_night().await?
        {
            self.remove_night(&pod).await?;
        }
        Ok(())
    }
    // Only pass the sealed destination to the pod. The API opens it inside its own container.
    async fn transfer(&self, script: &str, input: &[u8]) -> Result<Vec<u8>> {
        let mut child = self
            .service_command("api", &["sh", "-ec", script])?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .start_for(self)?;
        child.stdin.take().unwrap().write_all(input).await?;
        child.capture().await
    }
}

fn lost_node(pod: &Value) -> bool {
    pod["status"]["reason"] == "NodeLost"
        || pod["status"]["conditions"].as_array().is_some_and(|rows| {
            rows.iter()
                .any(|c| c["type"] == "Ready" && c["status"] == "Unknown")
        })
}

impl ResticRepo<'_> {
    // A terminated writer can leave a fresh lock on another host. A reader's lock is never ours to remove.
    pub(super) async fn unlock(&self) -> Result<()> {
        let rt = self.runtime;
        // Only stale ones: of a dead process on this host, or older than half an hour.
        self.restic(&["unlock"]).await?;
        if rt.cluster.is_none() {
            return Ok(());
        }
        ensure!(rt.read_night().await?.is_none(), Deferred("deferred"));
        let locks = self.restic(&["list", "locks"]).await?;
        if locks.trim().is_empty() {
            return Ok(());
        }
        for id in locks.lines() {
            validate_id(id).map_err(|_| anyhow!(FAILED))?;
            let lock: Value = serde_json::from_str(&self.restic(&["cat", "lock", id]).await?)?;
            if lock["hostname"] != rt.night_name() {
                return Ok(());
            }
        }
        // A reader may have joined while we were identifying the locks.
        if self
            .restic(&["list", "locks"])
            .await?
            .lines()
            .collect::<BTreeSet<_>>()
            == locks.lines().collect()
        {
            self.restic(&["unlock", "--remove-all"]).await?;
        }
        Ok(())
    }
    async fn last_line(&self) -> Value {
        let rt = self.runtime;
        let name = format!("pod/{}", rt.night_name());
        tokio::time::timeout(rt.minute, rt.kubectl("logs", &[&name, "--tail=1"]))
            .await
            .ok()
            .and_then(Result::ok)
            .and_then(|s| serde_json::from_str(s.trim()).ok())
            .unwrap_or_default()
    }
    // A terminal message only explains a missing commit. Even a failed pod can have
    // finished writing, and a successful exit without a commit proves nothing.
    pub(super) async fn watch_night(&self) -> Result<&'static str> {
        let rt = self.runtime;
        let started = std::time::Instant::now();
        let mut next = rt.read_night().await?;
        while let Some(pod) = next {
            ensure!(
                pod["metadata"]["annotations"][OWNER] == self.sheet.repository,
                START
            );
            let status = &pod["status"];
            let phase = status["phase"].as_str();
            if matches!(phase, Some("Succeeded" | "Failed")) {
                let line = if phase == Some("Failed") {
                    self.last_line().await
                } else {
                    Value::Null
                };
                rt.remove_night(&pod).await?;
                return Ok(line["error"]
                    .as_str()
                    .map_or(FAILED, schedule::pod_sentence));
            }
            let poll = async {
                self.check_night(&pod, started).await?;
                tokio::time::sleep(rt.tick * 3).await;
                rt.read_night().await
            }
            .await;
            next = match poll {
                Ok(value) => value,
                Err(error) => {
                    // We just checked ownership. Do not require another read after five silent minutes.
                    if error.to_string() == SILENT {
                        let _ = rt.remove_night(&pod).await;
                    }
                    return Err(error);
                }
            };
        }
        Ok(FAILED)
    }

    async fn check_night(&self, pod: &Value, started: std::time::Instant) -> Result<()> {
        let rt = self.runtime;
        let status = &pod["status"];
        rt.app_for_backup().await?;
        let app = rt.app_pod().await?;
        let node = &pod["spec"]["nodeName"];
        let assigned = if node.is_string() {
            node
        } else {
            &pod["spec"]["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
                ["nodeSelectorTerms"][0]["matchFields"][0]["values"][0]
        };
        ensure!(
            app["metadata"]["deletionTimestamp"].is_null()
                && !lost_node(pod)
                && !lost_node(&app)
                && assigned == &app["spec"]["nodeName"],
            Deferred("deferred")
        );
        if status["phase"] == "Running" {
            let row = self.last_line().await;
            if let (Some(part), Some(bytes), Some(files)) = (
                row["phase"].as_str(),
                row["bytes"].as_u64(),
                row["files"].as_u64(),
            ) && matches!(
                part,
                "seed-db"
                    | "seed-keys"
                    | "before"
                    | "db"
                    | "after"
                    | "objects"
                    | "checking_files"
                    | "commit"
            ) {
                self.progress(part, bytes, files)?;
            }
        } else {
            if let Some(c) = status["conditions"]
                .as_array()
                .into_iter()
                .flatten()
                .find(|c| c["reason"] == "Unschedulable")
            {
                let reason = c["message"]
                    .as_str()
                    .unwrap_or_default()
                    .to_ascii_lowercase();
                ensure!(
                    !reason.contains("insufficient")
                        && !reason.contains("too many pods")
                        && !reason.contains("disk-pressure"),
                    Deferred("full")
                );
                bail!(START);
            }
            ensure!(started.elapsed() < rt.minute * 10, START);
            ensure!(
                !status["containerStatuses"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .any(|c| c["state"]["waiting"]["reason"].as_str().is_some_and(
                        |why| !matches!(why, "ContainerCreating" | "PodInitializing")
                    )),
                START
            );
        }
        Ok(())
    }
    pub(super) async fn start_night(&self, cipher: &str, locations: bool) -> Result<&'static str> {
        let rt = self.runtime;
        let id = &self.sheet.repository;
        let release = rt.proof()?;
        let pod = rt.night_manifest(id, &release).await?;
        let input = json!({"cipher":cipher,"release":release,"night":self.night,"locations":locations,"id":id,
            "histories":self.known_histories(true)});
        let script = r#"umask 077; mkdir -p /data/server-updates; cd /data/server-updates
            file=$(mktemp ./night.XXXXXXXX); cat > "$file"; mv -f "$file" night"#;
        rt.transfer(script, &serde_json::to_vec(&input)?).await?;
        rt.app_for_backup().await?;
        let output = rt
            .kube("create", &["-f", "-"], Some(pod.to_string().as_bytes()))
            .await?;
        if !output.status.success() {
            let message = String::from_utf8_lossy(&output.stderr).to_ascii_lowercase();
            if rt.read_night().await?.is_none() {
                let _ = rt.transfer("rm -f /data/server-updates/night", &[]).await;
                ensure!(!message.contains("quota"), Deferred("quota"));
                bail!(START);
            }
        }
        self.watch_night().await
    }

    pub(super) async fn collect_notes(&self) -> Result<()> {
        let id = &self.sheet.repository;
        validate_id(id)?;
        for ext in ["known.ids", "histories"] {
            let script = format!(
                "test -d /data/server-updates || exit 0; cd /data/server-updates; if test -f {id}.{ext}; then cat {id}.{ext}; fi"
            );
            let bytes = self.runtime.transfer(&script, &[]).await?;
            if bytes.is_empty() {
                continue;
            }
            if ext == "histories" {
                atomic(&self.histories_note(), &bytes)?;
            } else {
                let ids = std::str::from_utf8(&bytes)?;
                for id in ids.lines() {
                    validate_id(id)?;
                }
                self.known(|known| known.extend(ids.lines().map(str::to_owned)))?;
            }
        }
        let cleanup = format!(
            "test -d /data/server-updates || exit 0; cd /data/server-updates; rm -f {id}.known.ids {id}.histories night"
        );
        self.runtime.transfer(&cleanup, &[]).await?;
        Ok(())
    }
}

/// Entry point in an empty, short-lived pod. Only totals and a public sentence may reach its log.
pub(crate) async fn night() -> Result<()> {
    if let Err(error) = run().await {
        let message = schedule::pod_sentence(&schedule::night_error(&error));
        println!("{}", json!({"error":message}));
        std::process::exit(1);
    }
    Ok(())
}

async fn run() -> Result<()> {
    let name = std::env::var("LUMEN_UPDATER_NAME")?;
    let namespace = fs::read_to_string("/var/run/secrets/kubernetes.io/serviceaccount/namespace")?;
    save_night(open_night(ROOT.into(), SETTINGS.into(), name, namespace)?).await
}

pub(crate) fn open_night(
    root: PathBuf,
    settings: PathBuf,
    name: String,
    namespace: String,
) -> Result<Runtime> {
    cluster::installation(&root, &name)?;
    configure(
        &root,
        Wanted {
            cluster: true,
            package: Some(settings),
            ..Wanted::default()
        },
    )?;
    let mut rt = Runtime::open(root)?;
    rt.cluster = Some(cluster::context(name, namespace.trim().into()));
    Ok(rt)
}

pub(crate) async fn save_night(mut rt: Runtime) -> Result<()> {
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let result = tokio::select! {
        result=save(&mut rt)=>result,
        _=term.recv()=>Err(anyhow!(FAILED)),
    };
    rt.drain_processes().await?;
    result
}

async fn save(rt: &mut Runtime) -> Result<()> {
    let note = rt.root.join(NOTE);
    let input: Value = serde_json::from_slice(&fs::read(note.join("night"))?)?;
    let release: Envelope = serde_json::from_value(input["release"].clone())?;
    fs::remove_file(note.join("night"))?;
    let sources = rt.night_sources(&release, true).await?;
    rt.cluster.as_mut().context(SOURCE)?.origin = sources.origin;
    // The service's normal observation also discovers any Proton bridges.
    let seen = rt.observe().await.context(VERSION)?;
    rt.reconcile_images(Some(&seen), Some(&release))?;
    let sheet = rt.night_sheet(&input["cipher"]).await?;
    ensure!(input["id"] == sheet.repository, DIFFERENT);
    validate_id(&sheet.repository)?;
    fs::create_dir_all(rt.root.join("caddy-data"))?;
    atomic(
        &rt.private_backup_dir()?.join("identity"),
        &serde_json::to_vec(&(&sheet.host, &sheet.key))?,
    )?;
    let mut repo = ResticRepo::new(rt, &sheet)?;
    ensure!(repo.identity().await? == sheet.repository, DIFFERENT);
    repo.night = Some(input["night"].as_str().context(SOURCE)?.to_string());
    atomic(
        &repo.histories_note(),
        &serde_json::to_vec(&input["histories"])?,
    )?;
    repo.save_server(input["locations"] == true).await?;
    Ok(())
}

#[test]
fn old_chart_values_keep_both_limits_and_requests() {
    let defaults = resources(Value::Null);
    assert_eq!(defaults, resources(json!({})));
    let changed = resources(json!({"requests":{"cpu":"350m"}}));
    assert_eq!(changed["limits"], defaults["limits"]);
    assert_eq!(changed["requests"]["cpu"], "350m");
    assert_eq!(changed["requests"]["memory"], "512Mi");
}

#[test]
fn the_pod_only_reports_public_errors() {
    let private = format!("{MOUNT} /private");
    for line in [BAD, "storage diagnostic", "", &private] {
        assert_eq!(schedule::pod_sentence(line), FAILED);
    }
    assert_eq!(schedule::pod_sentence(SOURCE), SOURCE);
}
