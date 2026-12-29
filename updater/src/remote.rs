//! One optional private peer per provider. Only the updater owns the directory
//! and the containers. Enrolment never enters the serialized state.
mod client;
mod docker;
pub(crate) mod forward;
mod pod;

use crate::{
    model::atomic,
    runtime::{Runtime, root_metadata},
};
use anyhow::{Context, Result, ensure};
use reqwest::Url;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    fs,
    io::Write,
    os::unix::fs::{OpenOptionsExt, PermissionsExt, chown},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
};
use tokio::task::JoinHandle;

pub(crate) type Jobs = Mutex<BTreeMap<String, JoinHandle<()>>>;

struct Provider {
    id: &'static str,
    image: &'static str,
    sizes: [u64; 2],
    daemon: &'static [&'static str],
    cli: &'static [&'static str],
    login: &'static [&'static str],
    publish: &'static [&'static str],
    status: &'static [&'static str],
    connected: (&'static str, &'static str),
    dns: &'static str,
    suffix: &'static str,
    env: &'static [&'static str],
    management: Option<&'static str>,
}

// Docker Hub manifest digests and compressed bytes for linux/amd64 and linux/arm64.
// https://hub.docker.com/v2/repositories/tailscale/tailscale/tags/stable (2026-12-28)
const PROVIDERS: &[Provider] = &[
    Provider {
        id: "tailscale",
        image: "tailscale/tailscale@sha256:72c1e19e0aedca96b8533bbb0b4368564410ff20b17e53b804eb6c1f04a31be4",
        sizes: [63942099, 59280179],
        daemon: &[
            "tailscaled",
            "--tun=userspace-networking",
            "--statedir=/var/lib/peer",
            "--state=/var/lib/peer/tailscaled.state",
            "--socket=/tmp/tailscaled.sock",
        ],
        cli: &["tailscale", "--socket=/tmp/tailscaled.sock"],
        login: &[
            "up",
            "--hostname=lumen",
            "--accept-dns=false",
            "--accept-routes=false",
            "--ssh=false",
            "--auth-key=file:/enroll/key",
        ],
        publish: &["serve", "--bg", "--https=443", "http://127.0.0.1:8443"],
        status: &["status", "--json"],
        connected: ("/BackendState", "Running"),
        dns: "/Self/DNSName",
        suffix: ".ts.net",
        env: &[],
        management: None,
    },
    // https://hub.docker.com/v2/repositories/netbirdio/netbird/tags/rootless-latest (2026-12-28)
    Provider {
        id: "netbird",
        image: "netbirdio/netbird@sha256:c87326ad5bdc60dd7aaf4763246e2cf0f7d8415b52acb3b621cfbd22b4ae17ba",
        sizes: [21376633, 20377034],
        daemon: &["netbird", "service", "run"],
        cli: &["netbird"],
        login: &[
            "up",
            "--hostname",
            "lumen",
            "--disable-dns",
            "--disable-client-routes",
            "--disable-server-routes",
            "--allow-server-ssh=false",
            "--setup-key-file",
            "/enroll/key",
        ],
        publish: &[],
        status: &["status", "--json"],
        connected: ("/management/connected", "true"),
        dns: "/fqdn",
        suffix: "",
        env: &[
            "NB_USE_NETSTACK_MODE=true",
            "NB_ENABLE_NETSTACK_LOCAL_FORWARDING=true",
            "NB_NETSTACK_SKIP_PROXY=true",
            "NB_DISABLE_DNS=true",
            "NB_CONFIG=/var/lib/peer/config.json",
            "NB_STATE_DIR=/var/lib/peer",
            "NB_DAEMON_ADDR=unix:///var/lib/peer/netbird.sock",
            "NB_LOG_FILE=console",
        ],
        management: Some("--management-url"),
    },
];

impl Provider {
    fn management_address(&self, value: &str) -> Result<String> {
        if value.is_empty() {
            return Ok(String::new());
        }
        let url = reqwest::Url::parse(value).context("Ungültige Verwaltungsadresse.")?;
        ensure!(
            self.management.is_some()
                && url.scheme() == "https"
                && url.has_host()
                && url.username().is_empty()
                && url.password().is_none()
                && url.path() == "/"
                && url.query().is_none()
                && url.fragment().is_none()
                && !value.contains(['@', '\\'])
                && !value.chars().any(char::is_whitespace),
            "Ungültige Verwaltungsadresse."
        );
        Ok(url.origin().ascii_serialization())
    }
}

#[derive(Deserialize, Serialize)]
pub(crate) struct Registration {
    address: String,
    created: i64,
}
#[derive(Deserialize, Serialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub(crate) enum Command {
    Sync {},
    Enable {
        provider: String,
        revision: u64,
        #[serde(default)]
        key: String,
        #[serde(default)]
        management: String,
    },
    Disable {
        provider: String,
        revision: u64,
    },
    Forget {
        provider: String,
        revision: u64,
    },
    Register {
        provider: String,
        revision: u64,
        registration: Option<Registration>,
    },
}

#[derive(Deserialize, Serialize)]
struct State {
    revision: u64,
    state: String,
    management: String,
    address: String,
    retained: bool,
    #[serde(default)]
    https_required: bool,
    digest: String,
    registration: Option<Registration>,
}

struct Peer<'a> {
    runtime: &'a Runtime,
    provider: &'static Provider,
    dir: PathBuf,
}
impl<'a> Peer<'a> {
    fn new(rt: &'a Runtime, p: &'static Provider) -> Self {
        Self {
            runtime: rt,
            provider: p,
            dir: rt.home.join("remote").join(p.id),
        }
    }
    fn origin(&self) -> Result<Url> {
        let origin = if let Some(c) = &self.runtime.cluster {
            Url::parse(&c.origin)?
        } else {
            Url::parse(
                root_metadata(&self.runtime.root)?["origin"]
                    .as_str()
                    .context("Adresse fehlt.")?,
            )?
        };
        ensure!(origin.scheme() == "https", "HTTPS fehlt.");
        Ok(origin)
    }

    fn needs_domain(&self) -> bool {
        self.provider.publish.is_empty()
            && self.runtime.cluster.is_some()
            && !self.origin().is_ok_and(|u| {
                u.domain().is_some_and(|d| {
                    d.contains('.') && !d.ends_with(".localhost") && !d.ends_with(".local")
                })
            })
    }

    fn read(&self) -> Result<State> {
        match fs::read(self.dir.with_extension("json")) {
            Ok(data) => Ok(serde_json::from_slice(&data)?),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(State {
                revision: 0,
                state: "off".into(),
                management: String::new(),
                address: String::new(),
                retained: false,
                https_required: false,
                digest: String::new(),
                registration: None,
            }),
            Err(e) => Err(e.into()),
        }
    }
    fn save(&self, s: &State) -> Result<()> {
        atomic(&self.dir.with_extension("json"), &serde_json::to_vec(s)?)
    }
    fn key(&self) -> PathBuf {
        self.dir.join("enroll/key")
    }
    fn discard(&self) -> Result<()> {
        match fs::remove_file(self.key()) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(e.into()),
            _ => Ok(()),
        }
    }
    fn prepare(&self, key: &str, retained: bool) -> Result<()> {
        let identity = self.dir.join("identity");
        let enroll = self.dir.join("enroll");
        // A previous failed enrolment may have saved the wrong management URL. Where there is none to get wrong, the
        // identity stays: its approval in the provider's console counts for this device only.
        if !retained && self.provider.management.is_some() && identity.try_exists()? {
            fs::remove_dir_all(&identity)?;
        }
        fs::create_dir_all(&identity)?;
        fs::create_dir_all(&enroll)?;
        fs::set_permissions(&self.dir, fs::Permissions::from_mode(0o700))?;
        fs::set_permissions(&identity, fs::Permissions::from_mode(0o700))?;
        fs::set_permissions(&enroll, fs::Permissions::from_mode(0o711))?;
        let assign = |path: &Path| -> Result<()> {
            if !cfg!(test) && self.runtime.cluster.is_none() {
                chown(path, Some(10001), Some(10001))?;
            }
            Ok(())
        };
        assign(&identity)?;
        self.discard()?;
        if !key.is_empty() {
            let mut f = fs::OpenOptions::new()
                .create_new(true)
                .write(true)
                .mode(0o600)
                .open(self.key())?;
            f.write_all(key.as_bytes())?;
            assign(&self.key())?;
        }
        Ok(())
    }
    fn set(&self, revision: u64, apply: impl FnOnce(&mut State)) -> Result<()> {
        let _lock = self.runtime.remote.lock().unwrap();
        let mut s = self.read()?;
        ensure!(s.revision == revision, "Veralteter Auftrag.");
        apply(&mut s);
        self.save(&s)
    }
    fn keep(&self, s: &State) -> Result<()> {
        self.set(s.revision, |saved| {
            saved.address.clone_from(&s.address);
            saved.digest.clone_from(&s.digest);
            saved.retained = s.retained;
            saved.state.clone_from(&s.state);
        })
    }
    async fn run(&self, mut s: State) {
        let revision = s.revision;
        // Only the click starts a new attempt. Recovery starts offline, including
        // after a restart when the router or registry may not be ready yet.
        let mut clicked = s.state == "starting";
        // The digest names the image of the pair. A pair that has served keeps it until
        // this version's image has arrived; without one there is nothing to keep.
        let mut connect = clicked || s.address.is_empty();
        if connect {
            s.digest = self.provider.image.into();
        }
        // Polled between the checks, so a slow or failing download holds up none of them.
        let mut arrival = std::pin::pin!(async {
            while self.fetch().await.is_err() {
                tokio::time::sleep(self.runtime.tick * 15).await;
            }
        });
        let mut phase = "off";
        let mut https_required = false;
        while s.state != "stopping" {
            let result = if connect {
                self.connect(&s, clicked && self.key().exists()).await
            } else {
                self.healthy(&s, &s.address)
                    .await
                    .map(|_| s.address.clone())
            };
            if clicked && self.discard().is_err() {
                return;
            }
            let (next, address) = match result {
                Ok(address) => {
                    connect = false;
                    s.retained = true;
                    ("online", address)
                }
                Err(e) if clicked => {
                    https_required = e.is::<Serve>();
                    phase = if e.is::<Login>() { "login" } else { "failed" };
                    break;
                }
                Err(_) => ("offline", s.address.clone()),
            };
            if next != s.state || address != s.address {
                s.state = next.into();
                s.address = address;
                if self.keep(&s).is_err() {
                    return;
                }
            }
            clicked = false;
            let pause = tokio::time::sleep(self.runtime.tick * 15);
            if s.digest == self.provider.image {
                pause.await;
                continue;
            }
            tokio::select! {
                _ = &mut arrival => {
                    s.digest = self.provider.image.into();
                    if self.keep(&s).is_err() {
                        return;
                    }
                    connect = true;
                }
                _ = pause => {}
            }
        }
        while self.stop().await.is_err() {
            tokio::time::sleep(self.runtime.tick * 5).await;
        }
        let _ = self.set(revision, |s| {
            s.state = phase.into();
            s.https_required = https_required;
            s.address.clear();
        });
    }
}

fn start(
    rt: &Arc<Runtime>,
    p: &'static Provider,
    jobs: &mut BTreeMap<String, JoinHandle<()>>,
    s: State,
) {
    let previous = jobs.remove(p.id);
    let runtime = rt.clone();
    jobs.insert(
        p.id.into(),
        tokio::spawn(async move {
            if let Some(task) = previous {
                task.abort();
                let _ = task.await;
            }
            Peer::new(&runtime, p).run(s).await;
        }),
    );
}

#[derive(Debug)]
struct Login;
#[derive(Debug)]
struct Serve;
impl std::fmt::Display for Login {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Anmeldung fehlgeschlagen.")
    }
}
impl std::fmt::Display for Serve {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("HTTPS fehlt.")
    }
}
impl std::error::Error for Login {}
impl std::error::Error for Serve {}

fn bytes(p: &Provider) -> u64 {
    match std::env::consts::ARCH {
        "x86_64" => p.sizes[0],
        "aarch64" => p.sizes[1],
        _ => 0,
    }
}
impl Runtime {
    pub(crate) async fn remote_request(self: &Arc<Self>, cmd: Command) -> Result<Value> {
        let sync = matches!(cmd, Command::Sync {});
        let mut status = self.remote_change(cmd)?;
        // Do not hold the state lock across a local image query. Kubernetes does
        // not expose the node's cache to a namespace-scoped service.
        if sync && self.cluster.is_none() {
            for (index, p) in PROVIDERS.iter().enumerate() {
                let row = &mut status["providers"][index];
                if matches!(row["state"].as_str(), Some("off" | "failed" | "login")) {
                    row["download"] = json!(!self.has_image(p.image).await);
                }
            }
        }
        Ok(status)
    }

    fn remote_change(self: &Arc<Self>, cmd: Command) -> Result<Value> {
        let mut jobs = self.remote.lock().unwrap();
        if let Command::Enable {
            provider, revision, ..
        }
        | Command::Disable { provider, revision }
        | Command::Forget { provider, revision }
        | Command::Register {
            provider, revision, ..
        } = &cmd
        {
            let p = PROVIDERS
                .iter()
                .find(|p| p.id == provider)
                .context("Unbekannter Anbieter.")?;
            let peer = Peer::new(self, p);
            let mut s = peer.read()?;
            ensure!(s.revision == *revision, "Veralteter Auftrag.");
            let stopped = matches!(s.state.as_str(), "off" | "failed" | "login");
            match cmd {
                Command::Enable {
                    key, management, ..
                } => {
                    peer.origin()?;
                    ensure!(!peer.needs_domain(), "Adresse fehlt.");
                    let management = p.management_address(&management)?;
                    ensure!(
                        stopped
                            && bytes(p) > 0
                            && (!s.retained || s.management == management)
                            && (s.retained || !key.is_empty())
                            && key.bytes().all(|b| b.is_ascii_graphic()),
                        "Ungültige Anmeldung."
                    );
                    s.revision += 1;
                    s.https_required = false;
                    s.management = management;
                    s.state = "starting".into();
                    if let Err(e) = peer.prepare(&key, s.retained).and_then(|_| peer.save(&s)) {
                        peer.discard()?;
                        return Err(e);
                    }
                    start(self, p, &mut jobs, s);
                }
                Command::Disable { .. } => {
                    ensure!(!stopped, "Bereits ausgeschaltet.");
                    s.revision += 1;
                    s.state = "stopping".into();
                    peer.save(&s)?;
                    peer.discard()?;
                    start(self, p, &mut jobs, s);
                }
                Command::Forget { .. } => {
                    ensure!(stopped && s.retained, "Zuerst ausschalten.");
                    fs::remove_dir_all(peer.dir.join("identity"))?;
                    s.retained = false;
                    s.https_required = false;
                    s.state = "off".into();
                    s.management.clear();
                    s.revision += 1;
                    peer.save(&s)?;
                }
                Command::Register { registration, .. } => {
                    ensure!(
                        registration
                            .as_ref()
                            .is_none_or(|r| s.state == "online" && r.address == s.address),
                        "Adresse geändert."
                    );
                    s.registration = registration;
                    peer.save(&s)?;
                }
                Command::Sync {} => unreachable!(),
            }
        }
        let mut providers = vec![];
        for p in PROVIDERS {
            let peer = Peer::new(self, p);
            let mut s = peer.read()?;
            if peer.needs_domain() && matches!(s.state.as_str(), "off" | "failed" | "login") {
                s.state = "domain".into();
            }
            providers.push(json!({"id":p.id,"revision":s.revision,"state":s.state,"bytes":bytes(p),"address":s.address,"management":s.management,"retained":s.retained,"https_required":s.https_required,"registration":s.registration}));
        }
        Ok(json!({"providers":providers,"cluster":self.cluster.is_some()}))
    }
    /// The target has passed its health check, but writes and the public
    /// gateway are still closed. Older backends answered without capabilities.
    pub(crate) async fn check_remote_support(&self, health: &str) -> Result<()> {
        if health.split_whitespace().any(|v| v == "server-remote") {
            return Ok(());
        }
        for p in PROVIDERS {
            let peer = Peer::new(self, p);
            let (revision, task) = {
                let mut jobs = self.remote.lock().unwrap();
                let mut s = peer.read()?;
                if !matches!(
                    s.state.as_str(),
                    "online" | "offline" | "starting" | "stopping"
                ) {
                    continue;
                }
                s.revision += 1;
                s.state = "stopping".into();
                peer.save(&s)?;
                (s.revision, jobs.remove(p.id))
            };
            if let Some(task) = task {
                task.abort();
                let _ = task.await;
            }
            peer.discard()?;
            if self.cluster.is_some() {
                peer.pod_stop().await?;
            } else {
                // Compose has already stopped web. Leave its bridge intact.
                peer.remove(&peer.network()?).await?;
            }
            peer.set(revision, |s| {
                s.state = "off".into();
                s.address.clear();
            })?;
        }
        Ok(())
    }

    pub(crate) fn resume_remote(self: &Arc<Self>) {
        let mut jobs = self.remote.lock().unwrap();
        for p in PROVIDERS {
            let peer = Peer::new(self, p);
            if peer.discard().is_err() {
                continue;
            }
            let Ok(mut s) = peer.read() else { continue };
            if matches!(
                s.state.as_str(),
                "online" | "starting" | "offline" | "stopping"
            ) {
                if s.state != "stopping" {
                    s.state = if s.retained { "offline" } else { "stopping" }.into();
                }
                if peer.save(&s).is_ok() {
                    start(self, p, &mut jobs, s);
                }
            }
        }
    }
}
