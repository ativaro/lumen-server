//! The second platform of the update service: an installation in a Kubernetes cluster, changed with `kubectl` as the
//! tool where the Docker one uses Docker, Compose and the data folder. The state machine is the same (`runtime`), only
//! the steps differ. Only images are swapped, each found by the digest of the installed version; a way back puts the
//! whole pod templates of before back. The backup is a copy of the database inside the same Postgres.
//!
//! The objects of an installation are `<name>-app` and `<name>-db` (sets), `<name>-web` (service) and
//! `<name>-updater` (this service).

use crate::{
    bridges::proton_changes,
    model::{ROLES, Recovery, Release, atomic, digest_of},
    renewal::{Itself, process_lock},
    runtime::{Runtime, UNREADABLE, Wanted, configure, engine_said},
    update_window::Reason,
};
use anyhow::{Context, Result, anyhow, bail, ensure};
use chrono::Utc;
use ring::rand::{SecureRandom, SystemRandom};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::Path,
    process::Output,
    sync::{
        Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};

pub struct Cluster {
    /// The release name of the installation.
    pub name: String,
    pub namespace: String,
    pub origin: String,
    pub node: String,
    pub pull_secrets: Value,
    /// Last observation, never proof of ownership.
    busy: Mutex<Option<Reason>>,
}

const BUSY: &str = "org.lumen.busy";
const CLAIM_PATH: &str = "/metadata/annotations/org.lumen.busy";

pub(crate) const OCCUPIED: &str =
    "Am Server läuft gerade ein anderer Vorgang. Versuch es danach noch einmal.";

fn busy_reason(claim: &Value) -> Reason {
    let details = || {
        let owner = claim["owner"].as_str()?;
        let operation = claim["operation"].as_str()?;
        let since = claim["since"].as_str()?;
        Reason::new(
            &format!("{owner} arbeitet seit {since} am Server ({operation})."),
            &format!("{owner} has been working on the server since {since} ({operation})."),
        )
        .accept()
    };
    Reason {
        wait: true,
        ..details().unwrap_or_else(|| {
            Reason::new(
                "Am Server läuft gerade ein anderer Vorgang.",
                "Another operation is in progress on the server.",
            )
        })
    }
}

fn random_hex<const N: usize>() -> Result<String> {
    let mut nonce = [0; N];
    SystemRandom::new()
        .fill(&mut nonce)
        .map_err(|_| anyhow!("Zufallsquelle nicht verfügbar."))?;
    Ok(nonce.iter().map(|byte| format!("{byte:02x}")).collect())
}

/// One image that a switch changes, with the exact text it had, so that the way back puts exactly that.
#[derive(Clone, Serialize, Deserialize, Debug)]
pub struct Swap {
    pub object: String,
    pub path: String,
    pub old: String,
    pub new: String,
}

/// The pod templates of workloads by object, each with where it is in the object.
pub type Templates = BTreeMap<String, (String, Value)>;

/// What a switch changes: the images, and the pod templates the changed workloads have before it.
pub struct Change {
    pub swaps: Vec<Swap>,
    pub before: Templates,
}

pub const UNKNOWN_CLUSTER: &str = "Welche Version hier läuft, ist nicht bekannt. Damit nichts Älteres darüber kommt, bietet Lumen kein Update an. Wer den Server betreut, übergibt dem Update-Dienst einmal den unterschriebenen Text der installierten Version.";
pub const PROTON: &str = "Diese Version bringt neue Proton-Dienste mit. Die kann der Update-Dienst im Cluster noch nicht tauschen. Lumen bleibt, wie es ist. Wer den Server betreut, installiert diese Version auf dem bisherigen Weg.";
const NOT_SET_UP: &str = "Diese Lumen-Installation ist noch nicht für den Update-Dienst eingerichtet. Wer den Server betreut, richtet sie nach der Anleitung ein.";
const NOWHERE: &str = "Diese Version lässt sich hier nicht einsetzen: Ein Teil davon läuft in keinem Dienst. Wer den Server betreut, muss nachsehen.";
const NO_SPACE: &str = "Bei der Datenbank ist zu wenig Speicher für die Sicherung frei. Wer den Server betreut, macht dort Platz.";
const NOT_STARTED: &str = "Lumen ist nicht rechtzeitig gestartet.";
const NOT_LOADED: &str = "Die neue Version ließ sich nicht herunterladen. Prüfe die Internetverbindung und den freien Speicher.";
pub const DUMP: (&str, &str) = (
    "Eine Sicherung der Datenbank läuft noch.",
    "A database backup is still running.",
);
/// What a booked update says while it waits for that backup.
pub fn dump_runs() -> Reason {
    Reason {
        wait: true,
        ..Reason::new(DUMP.0, DUMP.1)
    }
}
const RENEWS: (&str, &str) = (
    "Der Update-Dienst wird zuerst erneuert.",
    "The update service is renewed first.",
);
const RENEW_FAILED: &str = "Der neue Update-Dienst ist nicht gestartet. Lumen bleibt, wie es ist.";
const CHANGED: &str = "Am Server wurde gleichzeitig etwas geändert.";
const REFUSED: &str = "Der Server hat das Vorladen der neuen Version abgelehnt, oft wegen eines Kontingents oder zu wenig Speicher. Wer den Server betreut, findet den Grund im Protokoll des Update-Dienstes.";

/// How a step reaches `psql` (`$0`) in the database pod: the SQL (`$1`) and the booking (`$2`) are arguments of the call.
/// Nothing is sent on its input, whose end a torn connection may never deliver while `psql` holds its lock.
const CALL: &str =
    r#"printf %s "$1" | "$0" -X -q -At -v ON_ERROR_STOP=1 -U lumen -d postgres -v booking="$2""#;
/// The steps of the database copy, proven against real Postgres; each may be taken again.
const STEPS: [&str; 3] = [
    include_str!("sql/step-1-check.sql"),
    include_str!("sql/step-2-copy.sql"),
    include_str!("sql/step-3-back.sql"),
];

/// Where the pod spec of a workload is.
fn pod_spec(kind: &str) -> &'static str {
    if kind == "CronJob" {
        "/spec/jobTemplate/spec/template/spec"
    } else {
        "/spec/template/spec"
    }
}

/// A label of the pods of a workload, else of the workload itself.
fn label<'a>(object: &'a Value, name: &str) -> Option<&'a str> {
    let kind = object["kind"].as_str().unwrap_or_default();
    let pods = format!("{}metadata/labels", pod_spec(kind).trim_end_matches("spec"));
    [pods.as_str(), "/metadata/labels"]
        .into_iter()
        .find_map(|at| object.pointer(at)?[name].as_str())
}

/// The role of a Proton service, as the release tool marks the sets it makes for a person.
const BRIDGE: &str = "org.lumen.bridge";

fn items(list: &Value) -> impl Iterator<Item = &Value> {
    list["items"].as_array().into_iter().flatten()
}

fn containers<'a>(spec: &'a Value, list: &str) -> impl Iterator<Item = &'a Value> {
    spec[list].as_array().into_iter().flatten()
}

/// The images of a pod as far as they decide: the digest, so that a mirror that renames a registry changes nothing.
pub(crate) fn images(spec: &Value) -> Vec<String> {
    containers(spec, "containers")
        .filter_map(|c| c["image"].as_str())
        .map(|image| digest_of(image).unwrap_or(image).to_owned())
        .collect()
}

fn selector(labels: &Value) -> Result<String> {
    let labels = labels.as_object().context("Auswahl fehlt.")?;
    ensure!(!labels.is_empty(), "Auswahl fehlt.");
    Ok(labels
        .iter()
        .map(|(k, v)| format!("{k}={}", v.as_str().unwrap_or_default()))
        .collect::<Vec<_>>()
        .join(","))
}

fn statuses(pod: &Value) -> impl Iterator<Item = &Value> {
    ["initContainerStatuses", "containerStatuses"]
        .into_iter()
        .flat_map(move |list| containers(&pod["status"], list))
}

fn live(pods: &Value) -> Vec<&Value> {
    items(pods)
        .filter(|p| p["metadata"]["deletionTimestamp"].is_null())
        .collect()
}

impl Runtime {
    pub(crate) fn cluster(&self) -> &Cluster {
        self.cluster.as_ref().expect("cluster")
    }

    pub(crate) fn cluster_busy(&self) -> Option<Reason> {
        self.cluster.as_ref()?.busy.lock().unwrap().clone()
    }

    /// Only one service runs for this installation. Even a late patch from a previous pod
    /// belongs to it. Keep the exact string for the conditional removal.
    fn occupied(&self, app: &Value) -> Result<bool> {
        let mark = app.pointer(CLAIM_PATH);
        let raw = mark.and_then(Value::as_str);
        let claim = raw
            .and_then(|s| serde_json::from_str::<Value>(s).ok())
            .unwrap_or_default();
        let ours = raw.filter(|_| {
            self.itself
                .as_ref()
                .is_some_and(|me| claim["owner"] == me.name)
        });
        let other = mark.is_some() && ours.is_none();
        *self.cluster().busy.lock().unwrap() = other.then(|| busy_reason(&claim));
        if self.state.lock().unwrap().cluster_claim.as_deref() != ours {
            self.change(|s| s.cluster_claim = ours.map(str::to_owned))?;
        }
        Ok(other)
    }

    /// All cluster writers use this boundary, including the pull pod and the database preflight.
    /// Recovery, reopening and the next service keep the claim until their last write is durable.
    pub(crate) async fn exclusive(
        &self,
        operation: &str,
        work: impl Future<Output = Result<()>>,
    ) -> Result<()> {
        if self.cluster.is_none() {
            return work.await;
        }
        if !self.claim(operation).await? {
            ensure!(!matches!(operation, "download" | "rollback"), OCCUPIED);
            return Ok(());
        }
        let result = async {
            let before = self.state.lock().unwrap().current.clone();
            let seen = self.seen().await?.context(CHANGED)?;
            self.reconcile_images(Some(&seen), None)?;
            {
                let state = self.state.lock().unwrap();
                ensure!(
                    state.cluster_claim.is_some() && state.current == before,
                    CHANGED
                );
            }
            work.await
        }
        .await;
        // A delayed release is still pending for `finish`. It cannot turn a success (or a
        // postponed booking) into a failed installation, or mask the original error.
        if let Err(error) = self.release_if_done().await {
            let _ = self.diagnose("release_error", &error);
        }
        result
    }

    async fn claim(&self, operation: &str) -> Result<bool> {
        let object = self.part("statefulset", "app");
        let mut tries = 0;
        let mut app = self.get(&[&object]).await?;
        loop {
            if self.occupied(&app)? {
                return Ok(false);
            }
            if app.pointer(CLAIM_PATH).is_some() {
                return Ok(true);
            }
            let revision = app["metadata"]["resourceVersion"]
                .as_str()
                .context(CHANGED)?;
            let ours = json!({
                "owner": self.itself.as_ref().context(NOT_SET_UP)?.name,
                "operation": operation,
                "since": Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true),
                "id": random_hex::<16>()?
            })
            .to_string();
            let add = if app["metadata"]["annotations"].is_null() {
                json!({"op":"add","path":"/metadata/annotations","value":{(BUSY):ours}})
            } else {
                json!({"op":"add","path":CLAIM_PATH,"value":ours})
            };
            let patch = json!([
                {"op":"test","path":"/metadata/resourceVersion","value":revision}, add
            ]);
            let Err(error) = self.json_patch(&object, patch, false).await else {
                self.change(|s| s.cluster_claim = Some(ours))?;
                return Ok(true);
            };
            tries += 1;
            app = self.get(&[&object]).await?;
            if tries == 3 && app.pointer(CLAIM_PATH).is_none() {
                return Err(error);
            }
        }
    }

    pub(crate) async fn release_if_done(&self) -> Result<()> {
        {
            let state = self.state.lock().unwrap();
            if state.switch_pending() || state.renewal.is_some() {
                return Ok(());
            }
        }
        let object = self.part("statefulset", "app");
        let app = self.get(&[&object]).await?;
        if self.occupied(&app)? {
            return Ok(());
        }
        let Some(ours) = app.pointer(CLAIM_PATH).and_then(Value::as_str) else {
            return Ok(());
        };
        self.remove_pull().await?;
        let patch = json!([
            {"op":"test","path":CLAIM_PATH,"value":ours},
            {"op":"remove","path":CLAIM_PATH}
        ]);
        if let Err(error) = self.json_patch(&object, patch, false).await {
            let app = self.get(&[&object]).await?;
            if app.pointer(CLAIM_PATH).is_some_and(|v| v == ours) {
                return Err(error);
            }
        }
        self.change(|s| s.cluster_claim = None)
    }

    /// Another installation in the namespace keeps its images: it has neither a quiet moment nor a copy of its database
    /// here. The label of the pods says whose they are; only without one does the object's own, which GitOps tools use
    /// for the name of their own application. Without any an object counts as this one's.
    fn ours(&self, object: &Value) -> bool {
        label(object, "app.kubernetes.io/instance").is_none_or(|i| i == self.cluster().name)
    }

    /// The object of a part of the installation.
    fn part(&self, kind: &str, part: &str) -> String {
        format!("{kind}/{}-{part}", self.cluster().name)
    }

    fn pod(&self, part: &str) -> String {
        format!("{}-{part}-0", self.cluster().name)
    }

    /// One `kubectl` call in the namespace of the installation, with the time limit of its kind.
    pub(crate) async fn kube(
        &self,
        verb: &str,
        args: &[&str],
        input: Option<&[u8]>,
    ) -> Result<Output> {
        let namespace = format!("--namespace={}", self.cluster().namespace);
        let all = [&[verb, namespace.as_str()][..], args].concat();
        let answer = self.output("kubectl", &all, &[], input).await?;
        #[cfg(test)]
        if answer.status.code() == Some(97) {
            std::panic::panic_any(0_u64);
        }
        Ok(answer)
    }

    pub(crate) async fn kubectl(&self, verb: &str, args: &[&str]) -> Result<String> {
        let output = self.kube(verb, args, None).await?;
        ensure!(
            output.status.success(),
            "kubectl ist fehlgeschlagen. Speicher, Dienststatus und Zugang prüfen."
        );
        Ok(String::from_utf8(output.stdout)?)
    }

    /// What the API server says; it may be gone for a moment, so a read is tried three times.
    pub(crate) async fn get(&self, what: &[&str]) -> Result<Value> {
        let args = [what, &["-o", "json"]].concat();
        for pause in [3, 10] {
            if let Ok(said) = self.kubectl("get", &args).await {
                return Ok(serde_json::from_str(&said)?);
            }
            tokio::time::sleep(self.tick * pause).await;
        }
        Ok(serde_json::from_str(&self.kubectl("get", &args).await?)?)
    }

    async fn exec(&self, part: &str, container: &str, command: &[&str]) -> Result<String> {
        let pod = self.pod(part);
        let args = [&[pod.as_str(), "-c", container, "--"][..], command].concat();
        self.kubectl("exec", &args).await
    }

    async fn patch(
        &self,
        object: &str,
        path: &str,
        old: &Value,
        new: &Value,
        dry: bool,
    ) -> Result<()> {
        let patch = json!([
            {"op": "test", "path": path, "value": old},
            {"op": "replace", "path": path, "value": new},
        ]);
        self.json_patch(object, patch, dry).await
    }

    async fn json_patch(&self, object: &str, patch: Value, dry: bool) -> Result<()> {
        let patch = patch.to_string();
        let mut args = vec![object, "--type=json", "-p", &patch];
        if dry {
            args.push("--dry-run=server");
        }
        self.kubectl("patch", &args).await?;
        Ok(())
    }

    /// Changes one value of an object: nothing if it is there already, and never over a value that is neither the old
    /// one nor the new one. A call whose answer got lost is settled by reading again, never repeated blindly.
    async fn set(&self, object: &str, path: &str, old: &Value, new: &Value) -> Result<()> {
        let mut tries = 0;
        loop {
            let found = self.get(&[object]).await?;
            let found = found.pointer(path).unwrap_or(&Value::Null);
            if found == new {
                return Ok(());
            }
            ensure!(found == old, CHANGED);
            match self.patch(object, path, old, new, false).await {
                Ok(()) => return Ok(()),
                Err(error) if tries == 2 => return Err(error),
                Err(_) => tries += 1,
            }
            tokio::time::sleep(self.tick * 3).await;
        }
    }

    /// Puts the pod template of before back as a whole, so that what else a version changed in it goes with its images.
    /// What is there now is read first: a way back that is repeated finds it done.
    async fn put_back(&self, object: &str, before: &Templates) -> Result<()> {
        let (path, saved) = before.get(object).context(UNREADABLE)?;
        let now = self.get(&[object]).await?;
        let now = now.pointer(path).unwrap_or(&Value::Null);
        self.set(object, path, now, saved).await
    }

    async fn replicas(&self, object: &str, wanted: u32) -> Result<()> {
        let found = self.get(&[object]).await?["spec"]["replicas"].clone();
        self.set(object, "/spec/replicas", &found, &json!(wanted))
            .await
    }

    /// The pods a set or deployment selects.
    pub(crate) async fn pods(&self, object: &Value) -> Result<Value> {
        let selected = selector(&object["spec"]["selector"]["matchLabels"])?;
        self.get(&["pods", "-l", &selected]).await
    }

    /// Waits until a set that was scaled to nothing has no pod left: only then does nothing write any more.
    async fn gone(&self, set: &str) -> Result<()> {
        let started = Instant::now();
        loop {
            let object = self.get(&[set]).await?;
            // Who sets the replicas back (GitOps that heals by itself) would have this wait for pods that keep coming.
            ensure!(object["spec"]["replicas"] == 0, CHANGED);
            if items(&self.pods(&object).await?).next().is_none() {
                return Ok(());
            }
            ensure!(
                started.elapsed() < self.minute * 120,
                "Lumen ließ sich nicht anhalten."
            );
            tokio::time::sleep(self.tick * 2).await;
        }
    }

    /// Waits until the pods of a set or deployment run its images and are ready. A migration may take long; without one
    /// a pod gets ten minutes, and what keeps crashing ends the wait at once.
    async fn ready(&self, set: &str) -> Result<()> {
        let object = self.get(&[set]).await?;
        let wanted = images(&object["spec"]["template"]["spec"]);
        let started = Instant::now();
        let mut quiet = started;
        loop {
            let pods = self.pods(&object).await?;
            let pods = live(&pods);
            let new: Vec<&&Value> = pods
                .iter()
                .filter(|pod| images(&pod["spec"]) == wanted)
                .collect();
            let is_ready = |pod: &&&Value| {
                containers(&pod["status"], "conditions")
                    .any(|c| c["type"] == "Ready" && c["status"] == "True")
            };
            if !new.is_empty() && new.len() == pods.len() && new.iter().all(is_ready) {
                return Ok(());
            }
            for pod in new {
                ensure!(
                    statuses(pod).all(|s| s["restartCount"].as_u64().unwrap_or(0) < 3
                        && s["state"]["waiting"]["reason"] != "InvalidImageName"),
                    NOT_STARTED
                );
                if containers(&pod["status"], "initContainerStatuses")
                    .any(|s| !s["state"]["running"].is_null())
                {
                    quiet = Instant::now();
                }
            }
            ensure!(
                quiet.elapsed() < self.minute * 10 && started.elapsed() < self.minute * 120,
                NOT_STARTED
            );
            tokio::time::sleep(self.tick * 2).await;
        }
    }

    /// Looks at what the application and the database run; without an answer, and with Docker, nothing is seen.
    pub async fn observe(&self) -> Option<BTreeSet<String>> {
        self.cluster.as_ref()?;
        self.seen().await.ok().flatten()
    }

    async fn seen(&self) -> Result<Option<BTreeSet<String>>> {
        let list = self.get(&["statefulsets,deployments"]).await?;
        let name = &self.cluster().name;
        let [app, db, backups] = ["app", "db", "backups"].map(|part| format!("{name}-{part}"));
        let proton = items(&list).any(|o| label(o, BRIDGE).is_some() && self.ours(o));
        let mut digests = BTreeSet::new();
        let mut core = 0;
        for object in items(&list) {
            let found = object["metadata"]["name"].as_str().unwrap_or_default();
            if found != app && found != db && found != backups {
                continue;
            }
            // A partial rollout by someone else cannot tell us which release is installed.
            if found == app && object["kind"] == "StatefulSet" && self.occupied(object)? {
                return Ok(None);
            }
            core += usize::from(found != backups);
            let spec = &object["spec"]["template"]["spec"];
            digests.extend(
                ["initContainers", "containers"]
                    .into_iter()
                    .flat_map(|list| containers(spec, list))
                    .filter_map(|c| digest_of(c["image"].as_str()?))
                    .map(str::to_owned),
            );
        }
        ensure!(
            core == 2,
            "Für diese Installation wurden keine Dienste gefunden."
        );
        self.proton.store(proton, Ordering::Relaxed);
        Ok(Some(digests))
    }

    pub(crate) async fn cluster_verify(&self) -> Result<Value> {
        let app = self.get(&[&self.part("statefulset", "app")]).await?;
        self.get(&[&self.part("statefulset", "db")]).await?;
        Ok(app)
    }

    pub(crate) async fn cluster_probe(&self, what: &str) -> Result<String> {
        self.exec(
            "app",
            "api",
            &["/usr/local/bin/lumen-backend", "update-probe", what],
        )
        .await
    }

    /// The marker that makes the application hold new work, on its data volume.
    pub(crate) async fn cluster_marker(&self, hold: bool) -> Result<()> {
        let script = if hold {
            r#"f="$(dirname "${LUMEN_UPDATER_SOCKET:?}")"; mkdir -p "$f" && echo update > "$f/maintenance""#
        } else {
            r#"[ -z "$LUMEN_UPDATER_SOCKET" ] || rm -f "$(dirname "$LUMEN_UPDATER_SOCKET")/maintenance""#
        };
        self.exec("app", "api", &["sh", "-c", script]).await?;
        Ok(())
    }

    /// Every image of the installed version that the new one changes, in every workload that uses it. This service's
    /// own is not among them: it renews itself before. No image of a Proton service is: a version that names another one
    /// than the service runs is refused here. A way `back` leaves the services as they are instead: the same data
    /// contract lets the older Lumen use them.
    pub(crate) async fn swaps(
        &self,
        installed: &Release,
        next: &Release,
        back: bool,
    ) -> Result<Change> {
        let list = self.get(&["statefulsets,deployments,cronjobs"]).await?;
        let release = &self.cluster().name;
        let own = format!("{release}-updater");
        let mut swaps = vec![];
        let mut swapped = BTreeSet::new();
        let mut before = Templates::new();
        let proton = !back && proton_changes(&installed.images, &next.images);
        for object in items(&list) {
            let kind = object["kind"].as_str().unwrap_or_default();
            let name = object["metadata"]["name"].as_str().context("Name fehlt.")?;
            if kind == "Deployment" && name == own {
                continue;
            }
            let base = pod_spec(kind);
            let Some(spec) = object.pointer(base) else {
                continue;
            };
            if !self.ours(object) {
                continue;
            }
            let service = label(object, BRIDGE);
            for list in ["initContainers", "containers"] {
                for (at, container) in containers(spec, list).enumerate() {
                    let Some(image) = container["image"].as_str() else {
                        continue;
                    };
                    if let Some(role) = service.filter(|_| proton) {
                        let named = next.images.get(role).and_then(|i| digest_of(i));
                        ensure!(named.is_some() && named == digest_of(image), PROTON);
                    }
                    let Some(digest) = digest_of(image) else {
                        continue;
                    };
                    let Some(role) = installed
                        .images
                        .iter()
                        .find(|(role, old)| *role != "updater" && digest_of(old) == Some(digest))
                        .map(|(role, _)| role)
                    else {
                        continue;
                    };
                    let Some(new) = next.images.get(role) else {
                        continue;
                    };
                    if digest_of(new) != Some(digest) {
                        if role.starts_with("proton_") {
                            ensure!(back, PROTON);
                            continue;
                        }
                        swapped.insert(role.clone());
                        let object_name = format!("{}/{name}", kind.to_lowercase());
                        let at_template = base.trim_end_matches("/spec");
                        let template = object.pointer(at_template).cloned().unwrap_or_default();
                        before.insert(object_name.clone(), (at_template.to_owned(), template));
                        swaps.push(Swap {
                            object: object_name,
                            path: format!("{base}/{list}/{at}/image"),
                            old: image.to_owned(),
                            new: new.clone(),
                        });
                    }
                }
            }
        }
        ensure!(
            ROLES.iter().all(|role| swapped.contains(*role)
                || installed.images.get(*role).and_then(|i| digest_of(i))
                    == next.images.get(*role).and_then(|i| digest_of(i))),
            NOWHERE
        );
        Ok(Change { swaps, before })
    }

    /// Everything that can say no while Lumen still runs: the application, what would change, the rights to change it
    /// and the room for the copy. `None`: it has to wait, and the booking stays.
    pub(crate) async fn cluster_prepare(
        &self,
        next: &Release,
        back: bool,
    ) -> Result<Option<(Change, String)>> {
        let installed = self.state.lock().unwrap().current.clone();
        let installed = installed.context(UNKNOWN_CLUSTER)?;
        self.bridge_contract(Some(&installed), next)?;
        self.exec("app", "api", &["printenv", "LUMEN_UPDATER_SOCKET"])
            .await
            .context(NOT_SET_UP)?;
        ensure!(
            self.cluster_probe("protocol").await?.trim() == "1",
            "Die Lumen-API muss die gemeinsame Update-Wartung unterstützen."
        );
        let change = self.swaps(&installed, next, back).await?;
        for swap in &change.swaps {
            let (old, new) = (json!(swap.old), json!(swap.new));
            self.patch(&swap.object, &swap.path, &old, &new, true)
                .await?;
        }
        let service = self.part("service", "web");
        let open = self.get(&[&service]).await?["spec"]["selector"].clone();
        let app = self.get(&[&self.part("statefulset", "app")]).await?;
        // The way back to open is this selector; another one could not be put back.
        ensure!(open == app["spec"]["selector"]["matchLabels"], NOT_SET_UP);
        let held = self.get(&[&self.part("deployment", "updater")]).await?;
        let held = &held["spec"]["selector"]["matchLabels"];
        self.patch(&service, "/spec/selector", &open, held, true)
            .await?;

        let booking = random_hex::<6>()?;
        let facts: Value = serde_json::from_str(&self.sql(1, &booking).await?)?;
        if facts["pg_dump"] != false {
            self.change(|s| {
                s.phase = "waiting".into();
                s.reason = Some(dump_runs());
            })?;
            return Ok(None);
        }
        let size = facts["bytes"].as_u64().context("Datenbankgröße fehlt.")?;
        let disk = self
            .exec("db", "postgres", &["df", "-Pk", "/var/lib/postgresql"])
            .await?;
        let free: u64 = disk
            .lines()
            .last()
            .and_then(|line| line.split_whitespace().nth(3))
            .and_then(|kilobytes| kilobytes.parse().ok())
            .context("Freier Speicher der Datenbank ist unbekannt.")?;
        ensure!(
            free.saturating_mul(1024) >= size.saturating_mul(2).saturating_add(1 << 30),
            NO_SPACE
        );
        Ok(Some((change, booking)))
    }

    /// One step in the database, in its own pod. The last line says that it is done: a call that was cut off can end
    /// well and say nothing. What it refuses (psql 3) is final, everything else is taken again. So is the refusal of
    /// the copy (step 2) while a session stays on the database: a backup that began after the look, which passes.
    async fn sql(&self, step: usize, booking: &str) -> Result<String> {
        // Step 1 drops old copies, step 3 makes the copy live. Withdraw its name before the
        // call: even if the reply is lost, the database may already have changed.
        if matches!(step, 1 | 3) && self.state.lock().unwrap().snapshot.is_some() {
            self.change(|s| s.snapshot = None)?;
        }
        let pod = self.pod("db");
        let args = [
            &pod,
            "-c",
            "postgres",
            "--",
            "sh",
            "-c",
            CALL,
            "psql",
            STEPS[step - 1],
            booking,
        ];
        let mut tries = 0;
        loop {
            let mut in_use = false;
            if let Ok(output) = self.kube("exec", &args, None).await {
                let line = String::from_utf8_lossy(&output.stdout);
                if output.status.success()
                    && let Some(line) = line.trim().lines().last()
                {
                    return Ok(line.to_owned());
                }
                if output.status.code() == Some(3) {
                    let said = String::from_utf8_lossy(&output.stderr);
                    in_use = step == 2 && said.contains("is being accessed by other users");
                    if !in_use {
                        bail!("Die Datenbank hat den Schritt abgelehnt: {}", said.trim());
                    }
                }
            }
            if tries == 2 {
                // Nothing but a backup keeps a connection that step 2 does not end.
                ensure!(!in_use, DUMP.0);
                bail!("Die Datenbank antwortet nicht.");
            }
            tries += 1;
            tokio::time::sleep(self.tick * 10).await;
        }
    }

    /// The data of the version that failed goes before the previous one starts: it can be what filled the disk, and
    /// Lumen would then be open and unable to save anything. Step 1 drops the copies of every booking but the one it is
    /// asked for, so asked for nobody's it drops this one's. A failure keeps nothing closed: the next update drops what
    /// is left.
    pub(crate) async fn cluster_forget_failed(&self) -> Result<()> {
        if let Err(error) = self.sql(1, "000000000000").await {
            self.diagnose("cleanup_error", &error)?;
        }
        Ok(())
    }

    /// Closes the way in: the web service points to this service, which answers with the holding page.
    pub(crate) async fn cluster_access(&self, open: bool) -> Result<()> {
        let app = self.get(&[&self.part("statefulset", "app")]).await?;
        let held = self.get(&[&self.part("deployment", "updater")]).await?;
        let app = &app["spec"]["selector"]["matchLabels"];
        let held = &held["spec"]["selector"]["matchLabels"];
        let (old, new) = if open { (held, app) } else { (app, held) };
        self.set(&self.part("service", "web"), "/spec/selector", old, new)
            .await
    }

    pub(crate) async fn cluster_stop(&self) -> Result<()> {
        let app = self.part("statefulset", "app");
        self.replicas(&app, 0).await?;
        self.gone(&app).await
    }

    /// The copy of the database, taken while the application is stopped.
    pub(crate) async fn cluster_copy(&self, booking: &str) -> Result<String> {
        ensure!(
            self.sql(2, booking).await? == "copied",
            "Die Sicherung der Datenbank ist nicht gelungen."
        );
        Ok(format!("lumen_update_{booking}_before"))
    }

    /// Puts the images of the new version into the workloads, or with `before` their pod templates of before back. A
    /// database with another image is stopped for it: a set does not replace a pod that never got ready.
    pub(crate) async fn cluster_apply(
        &self,
        swaps: &[Swap],
        before: Option<&Templates>,
    ) -> Result<()> {
        let db = self.part("statefulset", "db");
        let (database, others): (Vec<&Swap>, Vec<&Swap>) =
            swaps.iter().partition(|swap| swap.object == db);
        let put = async |swap: &Swap| match before {
            Some(before) => self.put_back(&swap.object, before).await,
            None => {
                let (old, new) = (json!(swap.old), json!(swap.new));
                self.set(&swap.object, &swap.path, &old, &new).await
            }
        };
        if !database.is_empty() {
            self.replicas(&db, 0).await?;
            self.gone(&db).await?;
            for swap in database {
                put(swap).await?;
            }
            self.replicas(&db, 1).await?;
            self.ready(&db).await?;
        }
        for swap in others {
            put(swap).await?;
        }
        Ok(())
    }

    /// The application runs and is ready.
    pub(crate) async fn cluster_start(&self) -> Result<()> {
        let app = self.part("statefulset", "app");
        self.replicas(&app, 1).await?;
        self.ready(&app).await
    }

    /// `all`, on the way forward: what else was changed runs on its own and has to be ready too. A way back does not
    /// wait for it, as such a part may have been broken before and would keep Lumen closed.
    pub(crate) async fn cluster_validate(&self, all: bool) -> Result<()> {
        self.cluster_start().await?;
        if all {
            let recovery = self.state.lock().unwrap().recovery.clone();
            let changed: BTreeSet<String> = recovery
                .into_iter()
                .flat_map(|r| r.swaps)
                .map(|swap| swap.object)
                .filter(|object| !object.starts_with("cronjob/"))
                .collect();
            for object in &changed {
                if self.get(&[object]).await?["spec"]["replicas"] != 0 {
                    self.ready(object).await?;
                }
            }
        }
        ensure!(
            self.cluster_probe("protocol").await?.trim() == "1",
            NOT_STARTED
        );
        let health = self.cluster_probe("health").await.context(NOT_STARTED)?;
        self.check_remote_support(&health).await
    }

    pub(crate) async fn cluster_open(&self) -> Result<()> {
        self.cluster_start().await?;
        self.cluster_marker(false).await?;
        self.cluster_access(true).await
    }

    /// Back to the previous pod templates, then back to the copy of the database.
    pub(crate) async fn cluster_restore(&self, recovery: &Recovery) -> Result<()> {
        let booking = recovery.booking.as_str();
        ensure!(
            booking.len() == 12 && booking.bytes().all(|c| c.is_ascii_hexdigit()),
            UNREADABLE
        );
        let before: Templates = serde_json::from_str(&recovery.settings).context(UNREADABLE)?;
        self.cluster_apply(&recovery.swaps, Some(&before)).await?;
        match self.sql(3, booking).await {
            Ok(line) if line == "restored" => Ok(()),
            Err(error) if format!("{error:#}").contains("no whole copy") => {
                Err(anyhow!(UNREADABLE))
            }
            Err(error) => Err(error),
            Ok(_) => bail!("Die Datenbank ließ sich noch nicht zurückholen."),
        }
    }

    /// What the new version says in its migration and its API about why it did not start.
    pub(crate) async fn cluster_logs(&self) -> String {
        let pod = self.pod("app");
        let mut logs = String::new();
        for container in ["migrate", "api"] {
            for before in [false, true] {
                let mut args = vec![pod.as_str(), "-c", container, "--tail=500"];
                if before {
                    args.push("--previous");
                }
                if let Ok(output) = self.kube("logs", &args, None).await
                    && output.status.success()
                {
                    logs += &String::from_utf8_lossy(&output.stdout);
                }
            }
        }
        logs
    }

    /// Loads the images of a release on the node of the application while Lumen runs, with one short-lived pod that
    /// has a container per image. The new API image fetches the engine into the data volume on the way.
    pub(crate) async fn cluster_pull(&self, release: &Release) -> Result<()> {
        let app = self.get(&[&format!("pod/{}", self.pod("app"))]).await?;
        let spec = &app["spec"];
        let data = containers(spec, "containers")
            .find(|c| c["name"] == "api")
            .and_then(|api| containers(api, "volumeMounts").find(|m| m["mountPath"] == "/data"))
            .context(NOT_SET_UP)?;
        let volume = containers(spec, "volumes")
            .find(|v| v["name"] == data["name"])
            .context(NOT_SET_UP)?;
        // Every container needs a limit of its own (a namespace would put in a whole CPU), and a quota counts their sum.
        let container =
            |name: String, image: &str, command: Value, cpu: &str, memory: &str, mounts| {
                let mounts: Value = mounts;
                json!({
                    "name": name, "image": image, "command": command, "volumeMounts": mounts,
                    "resources": {
                        "requests": {"cpu": "1m", "memory": "8Mi"},
                        "limits": {"cpu": cpu, "memory": memory},
                    },
                    "securityContext": {
                        "allowPrivilegeEscalation": false, "readOnlyRootFilesystem": true,
                        "capabilities": {"drop": ["ALL"]},
                    },
                })
            };
        let mut pulls = vec![container(
            "engine".into(),
            &release.images["api"],
            json!(["/usr/local/bin/lumen-backend", "engine-fetch"]),
            "200m",
            "512Mi",
            json!([data]),
        )];
        let others: BTreeSet<&String> = release
            .images
            .iter()
            .filter(|(role, _)| *role != "api")
            .map(|(_, image)| image)
            .collect();
        // The command only has to end; an image without it is loaded all the same.
        pulls.extend(others.into_iter().enumerate().map(|(at, image)| {
            container(
                format!("image-{at}"),
                image,
                json!(["/bin/true"]),
                "10m",
                "64Mi",
                json!([]),
            )
        }));
        let name = format!("{}-update-pull", self.cluster().name);
        let pod = json!({
            "apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": name, "labels": {"app.kubernetes.io/component": "update-pull"}},
            "spec": {
                "restartPolicy": "Never", "automountServiceAccountToken": false,
                "nodeName": spec["nodeName"], "securityContext": spec["securityContext"],
                "imagePullSecrets": spec["imagePullSecrets"], "volumes": [volume], "containers": pulls,
            },
        });
        self.remove_pull().await?;
        let created = self
            .kube("create", &["-f", "-"], Some(pod.to_string().as_bytes()))
            .await?;
        ensure!(created.status.success(), REFUSED);
        self.loaded(&format!("pod/{name}"), "engine").await?;
        let logs = self.kubectl("logs", &[&name, "-c", "engine"]).await?;
        engine_said(&logs)
    }

    async fn remove_pull(&self) -> Result<()> {
        let object = self.part("pod", "update-pull");
        self.kubectl("delete", &[&object, "--ignore-not-found", "--wait=true"])
            .await?;
        Ok(())
    }

    /// Wait until every image is present and the selected command has completed.
    pub(crate) async fn loaded(&self, object: &str, program: &str) -> Result<()> {
        let started = Instant::now();
        let mut failing = None;
        loop {
            let pod = self.get(&[object]).await?;
            let wanted = containers(&pod["spec"], "containers").count();
            let waits = |s: &Value| s["state"]["waiting"]["reason"].as_str().map(str::to_owned);
            // A container that could not start for its command has its image all the same.
            let there = statuses(&pod)
                .filter(|s| {
                    s["imageID"].as_str().is_some_and(|id| !id.is_empty())
                        || !s["state"]["terminated"].is_null()
                        || waits(s).is_some_and(|w| {
                            [
                                "RunContainerError",
                                "CreateContainerError",
                                "CrashLoopBackOff",
                            ]
                            .contains(&w.as_str())
                        })
                })
                .count();
            let completed = statuses(&pod).find(|s| s["name"] == program);
            if let Some(done) = completed.map(|s| &s["state"]["terminated"])
                && !done.is_null()
            {
                ensure!(done["exitCode"] == 0, NOT_LOADED);
                if there == wanted {
                    return Ok(());
                }
            }
            // The node turned the pod away (disk pressure, no room): nothing in it changes any more. A pod whose images
            // came without `/bin/true` ends as failed too, and was judged above.
            if pod["status"]["phase"] == "Failed" {
                eprintln!(
                    "Lumen Updater: {object}: {} {}",
                    pod["status"]["reason"], pod["status"]["message"]
                );
                bail!(REFUSED);
            }
            let refused = statuses(&pod).filter_map(waits).any(|w| {
                ["ErrImagePull", "ImagePullBackOff", "InvalidImageName"].contains(&w.as_str())
            });
            failing = refused.then(|| failing.unwrap_or_else(Instant::now));
            ensure!(
                failing.is_none_or(|since: Instant| since.elapsed() < self.minute * 10)
                    && started.elapsed() < self.minute * 12 * 60,
                NOT_LOADED
            );
            tokio::time::sleep(self.tick * 2).await;
        }
    }

    /// The update service renews itself before the switch, so that the booking is carried out by the new one. The new
    /// one finds it in the state and goes on. Kubernetes ends the old one once the new one is ready; if that never
    /// comes, the old image goes back and the booking ends. Lumen was open all the time.
    pub(crate) async fn cluster_renew(&self, image: String) -> Result<()> {
        Box::pin(self.exclusive("renewal", self.renew_service(image))).await
    }

    async fn renew_service(&self, image: String) -> Result<()> {
        let me = self.itself.clone().context(NOT_SET_UP)?;
        let (previous, booked) = {
            let s = self.state.lock().unwrap();
            (s.renewal_from.clone(), s.plan.is_some())
        };
        let undo = previous.is_some() && !booked;
        if previous.is_none() && booked && !self.plan_idle().await? {
            return Ok(());
        }
        let object = format!("deployment/{}", me.name);
        let found = self.get(&[&object]).await?;
        let at = containers(&found["spec"]["template"]["spec"], "containers")
            .position(|c| c["name"] == "updater")
            .context("Container des Update-Dienstes fehlt.")?;
        let path = format!("/spec/template/spec/containers/{at}/image");
        let named = found
            .pointer(&path)
            .and_then(Value::as_str)
            .context("Container des Update-Dienstes fehlt.")?;
        let started = named == image;
        if !undo && started && digest_of(&image) == digest_of(&me.image) {
            return self.change(|s| {
                s.clear_renewal();
                s.reason = None;
                if s.plan.is_some() {
                    s.phase = "scheduled".into();
                }
            });
        }
        // A pod can be older than its Deployment. Freeze both ends before the first patch.
        let old = if let Some(old) = previous {
            old
        } else {
            let old = if started { me.image } else { named.to_owned() };
            self.change(|s| {
                s.renewal = Some(image.clone());
                s.renewal_from = Some(old.clone());
                s.phase = "waiting".into();
                s.reason = Some(Reason {
                    wait: true,
                    ..Reason::new(RENEWS.0, RENEWS.1)
                });
            })?;
            old
        };
        if !undo {
            if !started && !self.renewal_approved(&image)? {
                return Ok(());
            }
            if let Err(error) = self.roll_out(&object, &path, &old, &image, started).await {
                self.diagnose("renewal_error", &error)?;
            }
            // A third party may have changed the Deployment. Never replace its image.
            let applied = self.get(&[&object]).await?.pointer(&path) == Some(&json!(image));
            self.change(|s| {
                s.end_plan("failed");
                s.phase = "failed".into();
                s.message = RENEW_FAILED.into();
                s.reason = None;
                if !applied {
                    s.clear_renewal();
                }
            })?;
            if !applied {
                return Ok(());
            }
        }
        // Until the conditional return succeeds, a restart can only repeat this step.
        self.set(&object, &path, &json!(image), &json!(old)).await?;
        self.change(|s| s.clear_renewal())
    }

    fn renewal_approved(&self, image: &str) -> Result<bool> {
        let plan = self.state.lock().unwrap().plan.clone();
        let Some(plan) = plan else {
            self.change(|s| s.clear_renewal())?;
            return Ok(false);
        };
        match self.approved(&plan, Utc::now().timestamp()) {
            Ok(Some(release)) if self.renewal_for(&release).as_deref() == Some(image) => Ok(true),
            Ok(None) => Ok(false),
            _ => {
                self.finish_plan("failed")?;
                bail!(CHANGED)
            }
        }
    }

    /// Patches the new image in and waits; on success this process ends in this wait.
    async fn roll_out(
        &self,
        object: &str,
        path: &str,
        old: &str,
        new: &str,
        started: bool,
    ) -> Result<()> {
        if !started {
            self.patch(object, path, &json!(old), &json!(new), false)
                .await?;
        }
        let started = Instant::now();
        loop {
            let found = self.get(&[object]).await?;
            let pods = self.pods(&found).await?;
            for pod in live(&pods) {
                if images(&pod["spec"])
                    .iter()
                    .any(|i| Some(i.as_str()) == digest_of(new))
                {
                    ensure!(
                        statuses(pod).all(|s| s["restartCount"].as_u64().unwrap_or(0) < 2
                            && s["state"]["waiting"]["reason"] != "InvalidImageName"),
                        RENEW_FAILED
                    );
                }
            }
            ensure!(started.elapsed() < self.minute * 10, RENEW_FAILED);
            tokio::time::sleep(self.tick * 2).await;
        }
    }
}

pub(crate) fn installation(root: &Path, name: &str) -> Result<()> {
    let proof = root.join(".lumen-install.json");
    if !proof.exists() {
        atomic(
            &proof,
            &serde_json::to_vec(&json!({"format": 1, "host_dir": root, "name": name}))?,
        )?;
    }
    Ok(())
}

pub(crate) fn app_origin(spec: &Value) -> &str {
    containers(spec, "containers")
        .find(|c| c["name"] == "api")
        .and_then(|api| containers(api, "env").find(|e| e["name"] == "LUMEN_ORIGIN"))
        .and_then(|e| e["value"].as_str())
        .unwrap_or_default()
}

pub(crate) fn context(name: String, namespace: String) -> Cluster {
    Cluster {
        name,
        namespace,
        origin: String::new(),
        node: String::new(),
        pull_secrets: Value::Null,
        busy: Mutex::default(),
    }
}

/// Everything `serve` does in a cluster before it answers anyone: set up its volume, say that it is ready once the
/// cluster answers it, and wait for the lock of the one before. Kubernetes ends that one only when this one is ready.
pub async fn take_over(
    root: &Path,
    package: Option<String>,
    ready: &AtomicBool,
) -> Result<Runtime> {
    let name = std::env::var("LUMEN_UPDATER_NAME").context("LUMEN_UPDATER_NAME fehlt.")?;
    let namespace = fs::read_to_string("/var/run/secrets/kubernetes.io/serviceaccount/namespace")?;
    installation(root, &name)?;
    let wanted = || Wanted {
        package: package.as_ref().map(Into::into),
        cluster: true,
        ..Wanted::default()
    };
    if !root.join("updater/config.json").exists() {
        configure(root, wanted())?;
    }
    // The host name is cut off after 63 characters; the chart hands the whole name.
    let pod = std::env::var("LUMEN_UPDATER_POD").context("LUMEN_UPDATER_POD fehlt.")?;
    let open = async || -> Result<Runtime> {
        let mut runtime = Runtime::open(root.to_path_buf())?;
        runtime.cluster = Some(context(name.clone(), namespace.trim().to_owned()));
        let own = runtime.get(&[&format!("pod/{pod}")]).await?;
        let image = containers(&own["spec"], "containers")
            .find(|c| c["name"] == "updater")
            .and_then(|c| c["image"].as_str())
            .context("Der Update-Dienst findet seinen eigenen Container nicht.")?;
        runtime.itself = Some(Itself {
            id: pod.clone(),
            name: format!("{name}-updater"),
            image: image.to_owned(),
            package: None,
        });
        let app = runtime.cluster_verify().await?;
        let cluster = runtime.cluster.as_mut().expect("cluster");
        cluster.node = own["spec"]["nodeName"]
            .as_str()
            .unwrap_or_default()
            .to_owned();
        cluster.pull_secrets = own["spec"]["imagePullSecrets"].clone();
        cluster.origin = app_origin(&app["spec"]["template"]["spec"]).to_owned();
        Ok(runtime)
    };
    loop {
        match open().await {
            Ok(_) => break,
            Err(error) => eprintln!("Lumen Updater: {error:#}"),
        }
        tokio::time::sleep(Duration::from_secs(10)).await;
    }
    ready.store(true, Ordering::Relaxed);
    let lock = claim_volume(root, wanted()).await?;
    let mut runtime = open().await?;
    runtime.process = Mutex::new(Some(lock));
    Ok(runtime)
}

async fn claim_volume(root: &Path, wanted: Wanted) -> Result<fs::File> {
    let folder = root.to_path_buf();
    let lock = tokio::task::spawn_blocking(move || process_lock(&folder)).await??;
    // Only the owner of the volume may replace the previous pod's installation record.
    if let Some(package) = &wanted.package {
        let source = package.join("installed-release.json");
        if source.try_exists()? {
            atomic(&root.join("installed-release.json"), &fs::read(source)?)?;
        }
    }
    configure(root, wanted)?;
    Ok(lock)
}

#[cfg(test)]
#[path = "cluster_tests.rs"]
mod tests;
