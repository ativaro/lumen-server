//! The state of the project runtime: ports, execution targets, brokers and the sandboxed engines.
use super::{
    Failure, Outcome,
    broker::Broker,
    evidence,
    git::{self, Git},
    repository::Repository,
    ssh, stdio,
    targets::Registry,
    transfer,
};
use base64::{Engine as _, engine::general_purpose::STANDARD};
use ring::rand::{SecureRandom, SystemRandom};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    io::{Read, Seek},
    os::unix::{
        fs::{MetadataExt, PermissionsExt},
        process::CommandExt,
    },
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant, SystemTime},
};
use uuid::Uuid;

/// The format of a stored Code conversation: written into its record and asked of it before it is read or continued.
/// It is not the engine's version (`lumen_engine::V2_VERSION`): a newer engine reads these records and an older server
/// reads the ones written meanwhile. It changes only together with a translation of the stored conversations.
pub(crate) const CONVERSATION_FORMAT: &str = "2.4.6";
pub(crate) const REFUSED: &str = "Die Projektlaufzeit hat die Anfrage abgewiesen.";
pub(crate) const CONNECTING: &str = "Die OpenCode-Verbindung wird gerade aufgebaut oder ist unterbrochen. Prüfe den aktuellen Auftragsstand.";

fn http(status: u16, detail: &str) -> Failure {
    Failure::http(status, detail)
}

fn random(bytes: usize) -> Outcome<Vec<u8>> {
    let mut value = vec![0u8; bytes];
    SystemRandom::new()
        .fill(&mut value)
        .map_err(|_| Failure::value("random source unavailable"))?;
    Ok(value)
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn secret() -> Outcome<String> {
    Ok(base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(random(32)?))
}

fn digest(value: &Value) -> String {
    hex(&Sha256::digest(super::python(value)))
}

/// Commands run as the service's own user and may change modes (`isolate`: `metadata`, which Landlock does not
/// limit by path): one `chmod 000 "$HOME/../../.."` would shut everybody out. So the service takes back what it
/// needs before it uses what is its own: the owner's rights of `path` and of every folder above it up to the code
/// root `root`, from the top down. A default ACL, which would hand the same on to what is made below, goes too.
/// Only what is there is touched.
pub(crate) fn unlock(root: &Path, path: &Path) {
    let mut at = root.to_path_buf();
    give_back(&at);
    for part in path
        .strip_prefix(root)
        .into_iter()
        .flat_map(Path::components)
    {
        at.push(part);
        give_back(&at);
    }
}

/// `unlock` for a project folder, its entries and those of `jobs/`, where the service keeps what it uses: a command
/// that knows both ids could shut one of these for its owner.
pub(crate) fn unlock_project(root: &Path, project: &Path) {
    unlock(root, project);
    for folder in [project.to_path_buf(), project.join("jobs")] {
        for entry in std::fs::read_dir(folder).into_iter().flatten().flatten() {
            give_back(&entry.path());
        }
    }
}

fn give_back(path: &Path) {
    let Ok(info) = std::fs::symlink_metadata(path) else {
        return;
    };
    let needed = match () {
        () if info.is_dir() => 0o700,
        () if info.is_file() => 0o600,
        () => return,
    };
    // A failure needs no word here: the use that follows says it.
    if info.mode() & needed != needed {
        let rights = std::fs::Permissions::from_mode(info.mode() & 0o7777 | needed);
        let _ = std::fs::set_permissions(path, rights);
    }
    if info.is_dir() {
        let _ = rustix::fs::removexattr(path, "system.posix_acl_default");
    }
}

/// Replace a small project file in one step.
fn replace(root: &Path, name: &str, prefix: &str, content: &str) -> Outcome<()> {
    let temporary = root.join(format!("{prefix}{}", hex(&random(16)?)));
    std::fs::write(&temporary, content)?;
    Ok(std::fs::rename(temporary, root.join(name))?)
}

fn saved(path: &Path) -> Outcome<Option<Value>> {
    if !path.exists() {
        return Ok(None);
    }
    serde_json::from_slice(&std::fs::read(path)?)
        .map(Some)
        .map_err(|_| Failure::value("Invalid project record"))
}

/// What a broker's job layer refused, in the runtime's own words.
pub(crate) fn job_failure(failure: Failure) -> Failure {
    match failure {
        Failure::Http(410, _) => http(410, "Diese Prozessausgabe wird nicht mehr aufbewahrt."),
        Failure::Http(status, _) => http(status, REFUSED),
        Failure::Value(_) => http(422, REFUSED),
        other => other,
    }
}

#[derive(Clone)]
pub(crate) struct Scope {
    pub(crate) preview_port: u16,
    pub(crate) mode: String,
    pub(crate) ports: BTreeMap<String, u16>,
    pub(crate) connect_ports: Vec<u16>,
}

// Project edits must not also expose OpenCode's Git worktree removal. Skills of connected services, the reach into
// other sessions and the context caps are what 2.6.7 turns on by itself.
const EXCLUDED: &[&str] = &[
    "opencode.provider.ollama",
    "opencode.provider.lmstudio",
    "opencode.provider.vllm",
    "opencode.tools",
    "opencode.mcp.skill",
    "opencode.tool.cross-session",
    "opencode.provider.claude-context-caps",
    "opencode.provider.openai-context-caps",
];
fn project_plugins(plugin: &str) -> Value {
    Value::Array(
        EXCLUDED
            .iter()
            .map(|name| json!(format!("-{name}")))
            .chain([json!(plugin)])
            .collect(),
    )
}

pub(crate) struct Engine {
    pub(crate) instruction: Value,
    child: Mutex<Child>,
    pub(crate) port: u16,
    /// Bound and never listening: the number is nobody else's while the engine starts and runs.
    _held: tokio::net::TcpSocket,
    pub(crate) preview_port: u16,
    pub(crate) client: lumen_engine::Client,
    pub(crate) profile: PathBuf,
    pub(crate) session_id: String,
    pub(crate) busy: AtomicBool,
}

impl Engine {
    pub(super) fn running(&self) -> bool {
        matches!(self.child.lock().expect("engine").try_wait(), Ok(None))
    }
    fn stop(&self) {
        self.busy.store(false, Ordering::SeqCst);
        git::stop(&mut self.child.lock().expect("engine"));
    }
}

#[derive(Default)]
struct State {
    engines: HashMap<PathBuf, Arc<Engine>>,
    scopes: HashMap<PathBuf, Scope>,
    allocated: HashSet<u16>,
    connect: HashSet<u16>,
    /// (project, mode) -> its execution broker.
    brokers: HashMap<(PathBuf, String), Arc<Broker>>,
}

/// How a turn opens the engine for its conversation; the fields of the `open` request.
pub(crate) struct Opening {
    pub(super) snapshot: Option<lumen_engine::SessionSnapshot>,
    pub(crate) configuration: Value,
    pub(crate) mode: String,
    pub(crate) broker_port: u16,
    pub(crate) model_port: u16,
    pub(crate) session_id: String,
}

pub(crate) struct Projects {
    pub(crate) root: PathBuf,
    pub(crate) git: Arc<Git>,
    pub(crate) registry: Arc<Registry>,
    pub(crate) stdio: Arc<stdio::Sessions>,
    pub(crate) client: reqwest::Client,
    runtime: tokio::runtime::Handle,
    state: Mutex<State>,
    publications: Mutex<HashMap<PathBuf, Arc<Mutex<()>>>>,
    cleaned: Mutex<Option<Instant>>,
}

/// Process output older than this (seconds since the epoch) is dropped.
pub(crate) fn cutoff() -> f64 {
    let days = std::env::var("LUMEN_CODE_LOG_RETENTION_DAYS")
        .ok()
        .and_then(|days| days.parse::<f64>().ok())
        .unwrap_or(7.0);
    let now = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_or(0.0, |time| time.as_secs_f64());
    now - days * 86400.0
}

impl Projects {
    pub(crate) fn new(root: &Path, token: &str, runtime: tokio::runtime::Handle) -> Arc<Self> {
        let registry = Arc::new(Registry::new(Some(root), token));
        let mut state = State::default();
        for owner in std::fs::read_dir(root).into_iter().flatten().flatten() {
            for project in std::fs::read_dir(owner.path())
                .into_iter()
                .flatten()
                .flatten()
            {
                if let Ok(Some(ports)) = saved(&project.path().join(".connect-ports.json")) {
                    state.connect.extend(
                        ports
                            .as_array()
                            .into_iter()
                            .flatten()
                            .filter_map(|port| Some(port.as_u64()? as u16)),
                    );
                }
            }
        }
        Arc::new(Self {
            root: root.into(),
            git: Git::new(root),
            stdio: stdio::Sessions::new(registry.clone()),
            registry,
            client: reqwest::Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .build()
                .unwrap_or_default(),
            runtime,
            state: Mutex::new(state),
            publications: Mutex::default(),
            cleaned: Mutex::new(None),
        })
    }

    fn state(&self) -> std::sync::MutexGuard<'_, State> {
        self.state.lock().expect("project state")
    }

    pub(crate) fn project(
        &self,
        actor: &str,
        identity: &str,
        saved_head: Option<&str>,
    ) -> Outcome<Repository> {
        let canonical = |text: &str| {
            Uuid::parse_str(text)
                .map(|id| id.to_string())
                .map_err(|_| Failure::value("Invalid project identity"))
        };
        let owner = self.root.join(canonical(actor)?);
        let folder = owner.join(canonical(identity)?);
        let link =
            |path: &Path| std::fs::symlink_metadata(path).is_ok_and(|info| info.is_symlink());
        if link(&folder) || link(&owner) {
            return Err(http(409, "Das Projektverzeichnis wurde ersetzt."));
        }
        if saved_head.is_some_and(|head| {
            !(40..=64).contains(&head.len())
                || !head.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        }) {
            return Err(http(422, "Ungültige gespeicherte Fassung."));
        }
        unlock_project(&self.root, &folder);
        Ok(Repository::new(
            &folder,
            self.git.clone(),
            saved_head.map(str::to_owned),
        ))
    }

    /// A port of its own for an engine, held as the engines of runs hold theirs (`engine_process::hold_port`).
    fn hold(state: &mut State) -> Outcome<tokio::net::TcpSocket> {
        // Bounded, as this holds a lock: that many taken in a row means next to none is left.
        for _ in 0..1000 {
            let socket = crate::engine_process::hold_port()?;
            let port = socket.local_addr()?.port();
            if !state.allocated.contains(&port) && !state.connect.contains(&port) {
                state.allocated.insert(port);
                return Ok(socket);
            }
        }
        Err(Failure::value("no free port is left"))
    }

    /// One that is only named: what opens it (a dev server) need not reuse addresses, so it is not held.
    fn allocate(state: &mut State) -> Outcome<u16> {
        Ok(Self::hold(state)?.local_addr()?.port())
    }

    /// A port that nothing else of this runtime has until `free`: no project gets it, by name or to connect to. The
    /// conversations, subtasks and browsers of Lumen's computer take theirs here too (`own_computer`): a command may
    /// connect to every port of its own, listening or not.
    pub(crate) fn port(&self) -> Outcome<u16> {
        Self::allocate(&mut self.state())
    }

    pub(crate) fn free(&self, port: u16) {
        self.state().allocated.remove(&port);
    }

    fn scope_in(&self, state: &mut State, repo: &Repository) -> Outcome<Scope> {
        if !state.scopes.contains_key(&repo.root) {
            let port = Self::allocate(state)?;
            let connect_ports = saved(&repo.root.join(".connect-ports.json"))?
                .and_then(|ports| ports.as_array().cloned())
                .unwrap_or_default()
                .iter()
                .filter_map(|port| Some(port.as_u64()? as u16))
                .collect();
            let mode =
                std::fs::read_to_string(repo.root.join(".mode")).unwrap_or_else(|_| "build".into());
            state.scopes.insert(
                repo.root.clone(),
                Scope {
                    preview_port: port,
                    mode,
                    ports: BTreeMap::from([("PORT".to_owned(), port)]),
                    connect_ports,
                },
            );
            if let Some(names) = saved(&repo.root.join(".ports.json"))? {
                self.ports_in(state, repo, &names, None)?;
            }
        }
        Ok(state.scopes[&repo.root].clone())
    }

    pub(crate) fn scope(&self, repo: &Repository) -> Outcome<Scope> {
        self.scope_in(&mut self.state(), repo)
    }

    /// The mode of the project's next engine. Choosing it starts none, so it needs no program.
    pub(crate) fn choose_mode(&self, repo: &Repository, mode: &str) -> Outcome<()> {
        if !matches!(mode, "plan" | "build") {
            return Err(http(422, "Unbekannter Projektmodus."));
        }
        let mut state = self.state();
        let mut scope = self.scope_in(&mut state, repo)?;
        scope.mode = mode.into();
        state.scopes.insert(repo.root.clone(), scope);
        replace(&repo.root, ".mode", ".mode-", mode)
    }

    fn ports_in(
        &self,
        state: &mut State,
        repo: &Repository,
        names: &Value,
        connect: Option<&Value>,
    ) -> Outcome<Value> {
        let named = |name: &str| {
            name == "PORT"
                || name.strip_suffix("_PORT").is_some_and(|stem| {
                    stem.starts_with(|c: char| c.is_ascii_uppercase())
                        && stem
                            .chars()
                            .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_')
                })
        };
        let names = names
            .as_array()
            .filter(|names| names.iter().all(|name| name.as_str().is_some_and(named)))
            .ok_or_else(|| http(422, "Portnamen wie API_PORT oder DATABASE_PORT verwenden."))?;
        self.scope_in(state, repo)?;
        if let Some(connect) = connect {
            let ports = connect
                .as_array()
                .and_then(|ports| {
                    ports
                        .iter()
                        .map(|port| {
                            port.as_u64()
                                .filter(|port| (1..=65535).contains(port))
                                .map(|port| port as u16)
                        })
                        .collect::<Option<Vec<_>>>()
                })
                .ok_or_else(|| http(422, "Ungültige Verbindungsports."))?;
            if ports
                .iter()
                .any(|port| matches!(port, 8033 | 8090) || state.allocated.contains(port))
            {
                return Err(http(
                    409,
                    "Dieser Port ist für eine interne Lumen-Verbindung oder ein privates Projekt reserviert.",
                ));
            }
            let scope = state.scopes.get_mut(&repo.root).expect("scope");
            let mut selected = scope
                .connect_ports
                .iter()
                .copied()
                .chain(ports)
                .collect::<Vec<_>>();
            selected.sort_unstable();
            selected.dedup();
            replace(
                &repo.root,
                ".connect-ports.json",
                ".connect-",
                &super::python(&json!(selected)),
            )?;
            scope.connect_ports = selected.clone();
            state.connect.extend(selected);
        }
        let mut changed = false;
        for name in names.iter().filter_map(Value::as_str) {
            if !state.scopes[&repo.root].ports.contains_key(name) {
                let port = Self::allocate(state)?;
                state
                    .scopes
                    .get_mut(&repo.root)
                    .expect("scope")
                    .ports
                    .insert(name.to_owned(), port);
                changed = true;
            }
        }
        let scope = &state.scopes[&repo.root];
        if changed {
            let names = scope.ports.keys().collect::<Vec<_>>();
            replace(
                &repo.root,
                ".ports.json",
                ".ports-",
                &super::python(&json!(names)),
            )?;
        }
        for ((root, _), broker) in &state.brokers {
            if *root == repo.root {
                broker
                    .jobs
                    .policy(json!({"ports":scope.ports,"connect":scope.connect_ports}));
            }
        }
        Ok(json!(scope.ports))
    }

    /// Grant named ports (and outbound connection ports) to a project.
    pub(crate) fn ports(
        &self,
        repo: &Repository,
        names: &Value,
        connect: Option<&Value>,
    ) -> Outcome<Value> {
        self.ports_in(&mut self.state(), repo, names, connect)
    }

    fn owner(repo: &Repository) -> String {
        repo.root
            .parent()
            .and_then(Path::file_name)
            .map(|name| name.to_string_lossy().into_owned())
            .unwrap_or_default()
    }

    /// The project's execution target; with `target` given, select it (an empty one is Lumen's computer).
    pub(crate) fn execution(
        &self,
        repo: &Repository,
        target: Option<&str>,
        mcp: Option<&Value>,
    ) -> Outcome<Value> {
        let mut state = self.state();
        let allowed = self.registry.targets(&Self::owner(repo))?;
        if let Some(target) = target {
            if !repo.root.join(".ready").is_file() {
                return Err(http(
                    409,
                    "Bitte zuerst einen Projektordner anlegen oder importieren.",
                ));
            }
            if !target.is_empty() && !allowed.contains_key(target) {
                return Err(http(403, "Dieses Ausführungsziel ist nicht freigegeben."));
            }
            let empty = json!([]);
            let names = mcp
                .filter(|mcp| !mcp.is_null())
                .unwrap_or(&empty)
                .as_array()
                .and_then(|names| names.iter().map(Value::as_str).collect::<Option<Vec<_>>>());
            let programs = allowed
                .get(target)
                .and_then(|target| target["mcp"].as_object());
            let granted = names.as_ref().is_some_and(|names| {
                names.iter().collect::<HashSet<_>>().len() == names.len()
                    && names
                        .iter()
                        .all(|name| programs.is_some_and(|programs| programs.contains_key(*name)))
            });
            if !granted {
                return Err(http(
                    403,
                    "Dieses MCP-Programm ist auf dem Ziel nicht freigegeben.",
                ));
            }
            if state
                .brokers
                .iter()
                .any(|((root, _), broker)| *root == repo.root && broker.jobs.active())
            {
                return Err(http(409, "Bitte laufende Projektprozesse zuerst beenden."));
            }
            if state
                .engines
                .get(&repo.root)
                .is_some_and(|engine| engine.busy.load(Ordering::SeqCst))
            {
                return Err(http(
                    409,
                    "Bitte den laufenden Code-Auftrag zuerst beenden.",
                ));
            }
            if let Some(engine) = state.engines.remove(&repo.root) {
                engine.stop();
            }
            self.stdio.close(&repo.root, None);
            let stale = state
                .brokers
                .keys()
                .filter(|(root, _)| *root == repo.root)
                .cloned()
                .collect::<Vec<_>>();
            for key in stale {
                if let Some(broker) = state.brokers.remove(&key) {
                    broker.terminate();
                }
            }
            replace(
                &repo.root,
                ".execution.json",
                ".execution-",
                &super::python(&json!({"target":target,"mcp":names.unwrap_or_default()})),
            )?;
        }
        let record = saved(&repo.root.join(".execution.json"))?;
        let current = record
            .as_ref()
            .and_then(|record| record["target"].as_str())
            .filter(|target| *target != "local")
            .unwrap_or_default();
        Ok(json!({
            "target":current,
            "available":current.is_empty() || allowed.contains_key(current),
            "mcp":record.as_ref().and_then(|record| record.get("mcp")).cloned().unwrap_or_else(|| json!([])),
            "items":allowed.iter().map(|(key, target)| json!({
                "id":key,"title":target["title"],"kind":"ssh",
                "mcp":target["mcp"].as_object().into_iter().flatten()
                    .map(|(name, command)| json!({"id":name,"title":command["title"]})).collect::<Vec<_>>(),
            })).collect::<Vec<_>>(),
        }))
    }

    fn workload_in(
        &self,
        state: &mut State,
        repo: &Repository,
        mode: &str,
    ) -> Outcome<Arc<Broker>> {
        if !repo.root.join(".ready").is_file() {
            return Err(http(
                409,
                "Bitte zuerst einen Projektordner anlegen oder importieren.",
            ));
        }
        // Without a selected SSH target this is Lumen's computer.
        let (target, settings) = self
            .registry
            .selected(&repo.root)
            .map_err(|_| {
                http(
                    409,
                    "Das gewählte Ausführungsziel ist nicht mehr freigegeben.",
                )
            })?
            .unwrap_or_default();
        let key = (repo.root.clone(), mode.to_owned());
        let fingerprint = digest(&settings);
        if let Some(broker) = state.brokers.get(&key) {
            if broker.target == target && broker.settings == fingerprint && !broker.stopped() {
                return Ok(broker.clone());
            }
            broker.terminate();
        }
        let scope = self.scope_in(state, repo)?;
        let broker = Broker::start(
            self.registry.clone(),
            &repo.root,
            &repo.working,
            json!({"ports":scope.ports,"connect":scope.connect_ports}),
            mode,
            fingerprint,
        )
        .map_err(|_| {
            http(
                409,
                "Das gewählte Ausführungsziel ist nicht mehr freigegeben.",
            )
        })?;
        state.brokers.insert(key, broker.clone());
        Ok(broker)
    }

    /// The execution broker of a project in build mode.
    pub(crate) fn workload(&self, repo: &Repository) -> Outcome<Arc<Broker>> {
        self.workload_in(&mut self.state(), repo, "build")
    }

    /// Start a project command on the target, unless the same command is already running.
    pub(crate) fn run(
        &self,
        repo: &Repository,
        command: &str,
        title: Option<&str>,
    ) -> Outcome<String> {
        let broker = {
            let mut state = self.state();
            if self.scope_in(&mut state, repo)?.mode != "build" {
                return Err(http(
                    403,
                    "Zum Ausführen von Projektbefehlen bitte Bauen wählen.",
                ));
            }
            self.workload_in(&mut state, repo, "build")?
        };
        let listing = broker.jobs.listing();
        for current in listing["items"].as_array().into_iter().flatten() {
            if current["command"] == command && current["exit_code"].is_null() {
                return Ok(current["id"].as_str().unwrap_or_default().to_owned());
            }
        }
        broker
            .jobs
            .start(command, &repo.working, title)
            .map_err(job_failure)
    }

    /// The broker that holds a job of this project.
    pub(crate) fn job(&self, repo: &Repository, identity: &str) -> Outcome<Arc<Broker>> {
        let broker = self.workload(repo)?;
        if !broker.jobs.known(identity) {
            return Err(http(404, "Projektprozess nicht gefunden."));
        }
        Ok(broker)
    }

    // The previous runtime reads every entry in .sessions.json as a V1 profile.
    // Keep its index intact, including when it adds conversations during a rollback.
    const INDEX: &str = ".sessions-v2.json";

    fn index(repo: &Repository, name: &str) -> Outcome<Map<String, Value>> {
        match saved(&repo.root.join(name))? {
            None => Ok(Map::new()),
            Some(Value::Object(index)) => Ok(index),
            Some(_) => Err(unavailable()),
        }
    }

    pub(crate) fn sessions(&self, repo: &Repository) -> Outcome<Map<String, Value>> {
        let mut sessions = Self::index(repo, ".sessions.json")?;
        for (id, record) in Self::index(repo, Self::INDEX)? {
            if sessions.insert(id, record).is_some() {
                return Err(unavailable());
            }
        }
        Ok(sessions)
    }

    pub(crate) fn session(&self, repo: &Repository, identity: &str) -> Outcome<Value> {
        self.sessions(repo)?
            .remove(identity)
            .ok_or_else(|| http(404, "OpenCode-Gespräch nicht gefunden."))
    }

    /// A new conversation is a name and a title in the index. OpenCode makes it under that name when it
    /// first works in it (`start`), so it needs neither a running engine nor its program.
    pub(crate) fn reserve(&self, repo: &Repository, title: &Value) -> Outcome<Value> {
        let identity = format!("ses_{}", Uuid::new_v4().simple());
        let now = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .map_or(0, |since| since.as_millis() as u64);
        let mut info = json!({"id":identity,"time":{"created":now,"updated":now},
            "location":{"directory":repo.working},"version":CONVERSATION_FORMAT});
        if !title.is_null() {
            info["title"] = title.clone();
        }
        let _state = self.state();
        let mut index = Self::index(repo, Self::INDEX)?;
        index.insert(
            identity,
            json!({"info":info,"profile":Uuid::new_v4().simple().to_string()}),
        );
        replace(
            &repo.root,
            Self::INDEX,
            ".sessions-",
            &super::python(&Value::Object(index)),
        )?;
        Ok(info)
    }

    /// The record of a conversation OpenCode has just made under its reserved name. A running process
    /// publishes no history.
    fn remember(&self, repo: &Repository, engine: &Engine, session: &Value) -> Outcome<()> {
        let identity = engine.session_id.as_str();
        if session["id"] != identity
            || session["location"]["directory"] != json!(repo.working)
            || !session["parentID"].is_null()
            || session["projectID"].as_str().is_none_or(str::is_empty)
        {
            return Err(unavailable());
        }
        let state = self.state();
        if !state
            .engines
            .get(&repo.root)
            .is_some_and(|current| std::ptr::eq(current.as_ref(), engine))
        {
            return Err(unavailable());
        }
        let mut index = Self::index(repo, Self::INDEX)?;
        let record = index.get_mut(identity).ok_or_else(unavailable)?;
        let mut info = session.clone();
        info["version"] = json!(CONVERSATION_FORMAT);
        record["info"] = info;
        replace(
            &repo.root,
            Self::INDEX,
            ".sessions-",
            &super::python(&Value::Object(index)),
        )
    }

    /// A turn starts with an empty database. Only the server supplies the committed history.
    pub(crate) fn start(&self, repo: &Repository, opening: Opening) -> Outcome<Arc<Engine>> {
        // Tests name another launcher, which starts no program.
        let program = match crate::engine_program::in_runtime() {
            Some(program) => program,
            None if std::env::var_os("LUMEN_CODE_ENGINE").is_some() => {
                "/usr/local/bin/opencode".into()
            }
            None => return Err(http(503, crate::engine_program::WAITING.1)),
        };
        let runner = std::env::var("LUMEN_CODE_RUNNER").unwrap_or_else(|_| "/runner".into());
        let plugin = format!("file://{runner}/plugins/continuity/");
        let mut snapshot = opening.snapshot;
        // A conversation OpenCode has not made yet (`reserve`): what it is asked to make.
        let mut unmade = None;
        let engine = {
            let mut state = self.state();
            let previous = state.engines.get(&repo.root).cloned();
            let mut scope = self.scope_in(&mut state, repo)?;
            let mode = opening.mode.clone();
            if !matches!(mode.as_str(), "plan" | "build") {
                return Err(http(422, "Unbekannter Projektmodus."));
            }
            let session = &opening.session_id;
            let record = self.session(repo, session)?;
            let info = &record["info"];
            let name = record["profile"]
                .as_str()
                .filter(|x| x.len() == 32 && x.bytes().all(|b| b.is_ascii_hexdigit()))
                .ok_or_else(unavailable)?;
            if info["version"] != CONVERSATION_FORMAT
                || info["id"] != **session
                || info["location"]["directory"] != json!(repo.working)
                || !info["parentID"].is_null()
            {
                return Err(unavailable());
            }
            let cfg = &opening.configuration;
            let (provider, model) = cfg["model"]
                .as_str()
                .and_then(|m| m.split_once('/'))
                .filter(|(p, m)| !p.is_empty() && !m.is_empty())
                .ok_or_else(unavailable)?;
            if cfg["enabled_providers"] != json!([provider]) {
                return Err(unavailable());
            }
            let chosen = json!({"providerID":provider,"id":model,"variant":"default"});
            if snapshot.is_none() && info["projectID"].is_null() {
                let mut request =
                    json!({"id":session,"model":chosen,"agent":"lumen-code","permissions":[]});
                if let Some(title) = info.get("title") {
                    request["title"] = title.clone();
                }
                unmade = Some(request);
            } else {
                if snapshot.is_none() {
                    let mut blank = info.clone();
                    let fields = blank.as_object_mut().ok_or_else(unavailable)?;
                    fields.remove("version");
                    fields.remove("directory");
                    blank["model"] = chosen;
                    blank["agent"] = json!("lumen-code");
                    blank["permissions"] = json!([]);
                    let bytes = serde_json::to_vec(&json!({"info":blank,"messages":[]}))
                        .map_err(|_| unavailable())?;
                    snapshot = Some(
                        lumen_engine::SessionSnapshot::decode(session, &bytes)
                            .map_err(|_| unavailable())?,
                    );
                }
                let stored = snapshot.as_ref().ok_or_else(unavailable)?.info();
                if stored["id"] != **session
                    || stored["projectID"] != info["projectID"]
                    || stored["location"] != info["location"]
                    || stored["model"]["providerID"] != provider
                    || stored["model"]["id"] != model
                    || stored["agent"] != "lumen-code"
                    || stored["permissions"] != json!([])
                {
                    return Err(http(
                        409,
                        "Das Gespräch gehört zu einem anderen Projekt oder Modell. Bitte starte ein neues Gespräch.",
                    ));
                }
            }
            let profiles = repo.root.join("profiles");
            let profile = profiles.join(name);
            crate::engine_process::private_dir(&profiles).map_err(|_| unavailable())?;
            crate::engine_process::private_dir(&profile).map_err(|_| unavailable())?;
            if let Some(previous) = &previous {
                previous.stop();
                state.allocated.remove(&previous.port);
            }
            // A stopped engine may have left links or packages in its scratch
            // folders. Use the worker's cleanup before starting the next process.
            // Never touch the data directory (including archived conversations).
            crate::engine_process::fresh(&profile).map_err(|_| unavailable())?;
            crate::engine_process::private_dir(&profile.join("tmp")).map_err(|_| unavailable())?;
            let held = Self::hold(&mut state)?;
            let port = held.local_addr()?.port();
            scope.mode = mode.clone();
            state.scopes.insert(repo.root.clone(), scope.clone());
            replace(&repo.root, ".mode", ".mode-", &mode)?;
            let password = secret()?;
            let mut configuration = opening
                .configuration
                .as_object()
                .cloned()
                .unwrap_or_default();
            let instruction = configuration
                .get_mut("agent")
                .and_then(|agents| agents.get_mut("lumen-code"))
                .and_then(Value::as_object_mut)
                .and_then(|agent| agent.remove("prompt"))
                .unwrap_or(Value::Null);
            let mut permission = configuration
                .get("permission")
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default();
            permission.insert("external_directory".into(), json!("deny"));
            // No shell of the engine's own: a command goes through `lumen_computer_run`, where the rule about the
            // network holds and where it outlives the turn.
            permission.insert("bash".into(), json!("deny"));
            configuration.insert("permission".into(), Value::Object(permission));
            configuration.remove("plugin");
            configuration.insert("plugins".into(), project_plugins(&plugin));
            let path = |name: &str| profile.join(name).display().to_string();
            let environment = vec![
                (
                    "OPENCODE_CONFIG_CONTENT",
                    super::python(&Value::Object(configuration)),
                ),
                ("OPENCODE_DISABLE_PROJECT_CONFIG", "true".into()),
                ("OPENCODE_DISABLE_AUTOUPDATE", "true".into()),
                ("OPENCODE_DISABLE_MODELS_FETCH", "true".into()),
                ("OPENCODE_DB", ":memory:".into()),
                ("OPENCODE_SERVER_PASSWORD", password.clone()),
                ("PORT", scope.preview_port.to_string()),
                ("LUMEN_CODE_DIRECTORY", repo.working.display().to_string()),
                ("LUMEN_CODE_MODE", mode.clone()),
                ("LUMEN_CODE_PORTS", super::python(&json!(scope.ports))),
                ("HOME", profile.display().to_string()),
                ("TMPDIR", path("tmp")),
                ("LUMEN_CODE_PROFILE", profile.display().to_string()),
                ("XDG_CONFIG_HOME", path("config")),
                ("XDG_DATA_HOME", path("data")),
                ("XDG_STATE_HOME", path("state")),
                ("XDG_CACHE_HOME", path("cache")),
                ("PATH", "/usr/local/bin:/usr/bin:/bin".into()),
                ("LANG", "C.UTF-8".into()),
            ];
            // The engine starts behind the kernel boundary of `isolate`: its profile is the only
            // writable folder, the project only for a build. Tests name another launcher.
            let launcher = match std::env::var_os("LUMEN_CODE_ENGINE") {
                Some(program) => PathBuf::from(program),
                None => std::env::current_exe()?,
            };
            let text = |path: &Path| {
                path.to_str()
                    .map(str::to_owned)
                    .ok_or_else(|| std::io::Error::other("project path"))
            };
            let working = text(&repo.root.join("working"))?;
            let remote = [opening.broker_port, opening.model_port]
                .into_iter()
                .filter(|port| *port != 0)
                .collect::<Vec<_>>();
            let spec = json!({
                "root": text(&profile)?,
                "binary": text(&program)?,
                "argv": ["opencode", "serve", "--hostname", "127.0.0.1", "--port", port.to_string()],
                "scope": {
                    "network": true,
                    "port": port,
                    "read_only": [runner, working],
                    "project_paths": if mode == "build" { vec![&working] } else { vec![] },
                    "tool_port": (opening.broker_port != 0).then_some(opening.broker_port),
                    "remote_ports": remote,
                    "native_pipes": true,
                },
            });
            let client =
                lumen_engine::Client::attached(&format!("http://127.0.0.1:{port}"), &password)
                    .map_err(|_| unavailable())?
                    .limit(crate::code_runtime::transfer::CONTROL)
                    .history_limit(lumen_engine::TRANSFER_LIMIT)
                    .into_v2();
            let child = Command::new(launcher)
                .args(lumen_isolate::arguments(&spec))
                .current_dir(&repo.working)
                .env_clear()
                .envs(environment)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .process_group(0)
                .spawn()?;
            let engine = Arc::new(Engine {
                instruction,
                child: Mutex::new(child),
                port,
                _held: held,
                preview_port: scope.preview_port,
                client,
                profile,
                session_id: opening.session_id.clone(),
                // A turn opens the engine for its conversation and holds it from this moment. Reading another
                // conversation meanwhile would otherwise stop it before the prompt arrives.
                busy: AtomicBool::new(true),
            });
            state.engines.insert(repo.root.clone(), engine.clone());
            engine
        };
        let deadline = Instant::now() + Duration::from_secs(60);
        while engine.running() && Instant::now() < deadline {
            if self
                .runtime
                .block_on(engine.client.health(Duration::from_secs(1)))
            {
                let ready = self.runtime.block_on(async {
                    if !engine.client.ready_v2_excluding(&plugin, EXCLUDED).await {
                        return false;
                    }
                    match (&snapshot, &unmade) {
                        (Some(history), _) => engine
                            .client
                            .import_session(&opening.session_id, history)
                            .await
                            .is_ok(),
                        (None, Some(request)) => engine
                            .client
                            .create_session(request.clone())
                            .await
                            .and_then(|answer| answer.json())
                            .is_ok_and(|made| self.remember(repo, &engine, &made).is_ok()),
                        (None, None) => false,
                    }
                });
                if ready {
                    return Ok(engine);
                }
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        engine.stop();
        Err(http(
            503,
            "OpenCode konnte in der Projektlaufzeit nicht starten.",
        ))
    }

    /// The running engine of a project, if any.
    pub(crate) fn active(&self, repo: &Repository) -> Option<Arc<Engine>> {
        self.state().engines.get(&repo.root).cloned()
    }

    /// A snapshot of a project folder as an archive, rewound for reading.
    pub(crate) fn archive(
        &self,
        repo: &Repository,
        path: &str,
        include_git: bool,
    ) -> Outcome<std::fs::File> {
        let folder = if path == "." {
            repo.working.clone()
        } else {
            let (parent, leaf) = repo.parent(path, false)?;
            rustix::fs::openat(
                &parent,
                leaf,
                rustix::fs::OFlags::DIRECTORY
                    | rustix::fs::OFlags::NOFOLLOW
                    | rustix::fs::OFlags::CLOEXEC,
                rustix::fs::Mode::empty(),
            )?;
            repo.working.join(path)
        };
        let mut output = tempfile::tempfile()?;
        transfer::snapshot(&folder, &mut output, include_git, None, false)?;
        output.rewind()?;
        Ok(output)
    }

    /// Save an app folder of one project as its own project, once, for the reviewed content.
    pub(crate) fn publish(
        &self,
        repo: &Repository,
        target: &Repository,
        payload: &Value,
    ) -> Outcome<Value> {
        let lock = self
            .publications
            .lock()
            .expect("publications")
            .entry(target.root.clone())
            .or_default()
            .clone();
        let _publishing = lock.lock().expect("publication");
        let receipt = target.root.join(".published.json");
        let (Some(path), Some(sha256)) = (payload["path"].as_str(), payload["sha256"].as_str())
        else {
            return Err(Failure::value("Invalid publication"));
        };
        let source = repo
            .root
            .file_name()
            .map(|name| name.to_string_lossy().into_owned());
        let signature = json!({"source":source,"path":path,"sha256":sha256});
        if let Some(stored) = saved(&receipt)? {
            if stored != signature {
                return Err(http(
                    409,
                    "Dieser Speichervorgang wurde bereits anders verwendet.",
                ));
            }
            return Ok(json!({"head":target.head()?}));
        }
        if target.root.join(".ready").exists() {
            return Err(http(
                409,
                "Dieser App-Speichervorgang wurde nicht bestätigt. Bitte die App erneut prüfen.",
            ));
        }
        let created = !target.root.exists();
        let published = (|| {
            let mut archive = self.archive(repo, path, false)?;
            let mut hash = Sha256::new();
            super::hash_from(&mut archive, &mut hash)?;
            archive.rewind()?;
            let head = target.create(None, Some(&mut archive), None)?;
            if hex(&hash.finalize()) != sha256 {
                return Err(http(
                    409,
                    "Der App-Ordner wurde seit der Prüfung geändert. Bitte erneut prüfen.",
                ));
            }
            std::fs::write(&receipt, super::python(&signature))?;
            Ok(json!({"head":head}))
        })();
        if published.is_err() && created && target.root.exists() {
            let _ = std::fs::remove_dir_all(&target.root);
        }
        published
    }

    /// End everything that runs for the given projects.
    pub(crate) fn reconcile(&self, stop: &[(String, String)]) -> Outcome<()> {
        let mut stopped = HashSet::new();
        for (actor, identity) in stop {
            stopped.insert(self.project(actor, identity, None)?.root);
        }
        let mut state = self.state();
        for root in stopped {
            self.git.cancel(&root);
            self.stdio.close(&root, None);
            if let Some(engine) = state.engines.remove(&root) {
                engine.stop();
                state.allocated.remove(&engine.port);
            }
            let stale = state
                .brokers
                .keys()
                .filter(|(project, _)| *project == root)
                .cloned()
                .collect::<Vec<_>>();
            for key in stale {
                if let Some(broker) = state.brokers.remove(&key) {
                    broker.terminate();
                }
            }
            if let Some(scope) = state.scopes.remove(&root) {
                for port in scope.ports.values() {
                    state.allocated.remove(port);
                }
            }
        }
        Ok(())
    }

    /// End everything of projects that were deleted for good and drop their folders.
    pub(crate) fn forget(&self, gone: &[(String, String)]) -> Outcome<()> {
        self.reconcile(gone)?;
        for (actor, identity) in gone {
            match std::fs::remove_dir_all(self.project(actor, identity, None)?.root) {
                Err(error) if error.kind() != std::io::ErrorKind::NotFound => {
                    return Err(error.into());
                }
                _ => {}
            }
        }
        Ok(())
    }

    /// Hourly: drop process output older than the retention.
    pub(crate) fn retention(&self) {
        let mut cleaned = self.cleaned.lock().expect("retention");
        if cleaned.is_some_and(|last| last.elapsed() <= Duration::from_secs(3600)) {
            return;
        }
        *cleaned = Some(Instant::now());
        let cutoff = cutoff();
        let state = self.state();
        let live = state
            .brokers
            .iter()
            .filter(|(_, broker)| !broker.stopped())
            .map(|((root, mode), broker)| {
                broker.jobs.prune(cutoff);
                root.join("jobs").join(mode)
            })
            .collect::<HashSet<_>>();
        let folders = |path: &Path| {
            std::fs::read_dir(path)
                .into_iter()
                .flatten()
                .flatten()
                .map(|entry| entry.path())
        };
        for owner in folders(&self.root) {
            for project in folders(&owner) {
                for jobs in folders(&project.join("jobs")).filter(|jobs| !live.contains(jobs)) {
                    for log in folders(&jobs)
                        .filter(|path| path.extension().is_some_and(|kind| kind == "log"))
                    {
                        let old = std::fs::metadata(&log)
                            .and_then(|info| info.modified())
                            .ok()
                            .and_then(|time| time.duration_since(SystemTime::UNIX_EPOCH).ok())
                            .is_some_and(|time| time.as_secs_f64() < cutoff);
                        if old {
                            let _ = std::fs::remove_file(log);
                        }
                    }
                }
            }
        }
    }

    /// The brokers of a project, in any mode.
    fn brokers(&self, root: &Path) -> Vec<Arc<Broker>> {
        self.state()
            .brokers
            .iter()
            .filter(|((project, _), _)| project == root)
            .map(|(_, broker)| broker.clone())
            .collect()
    }

    fn git_action(&self, repo: &Repository, payload: &Value) -> Outcome<Value> {
        let failed = || {
            http(
                409,
                "Der unabhängige Git-Arbeitsbranch konnte nicht vorbereitet werden.",
            )
        };
        let identity = self.run(
            repo,
            &ssh::git_action(payload)?,
            Some("Git · Parallelen Arbeitsbranch vorbereiten"),
        )?;
        let broker = self.job(repo, &identity)?;
        let deadline = Instant::now() + Duration::from_secs(60);
        loop {
            let status = broker
                .jobs
                .status(&identity, 0, false)
                .map_err(job_failure)?;
            if status["more"] == false
                && let Some(code) = status["exit_code"].as_i64()
            {
                if code != 0 {
                    return Err(failed());
                }
                let output = STANDARD
                    .decode(status["output"].as_str().unwrap_or_default())
                    .map_err(|_| failed())?;
                return serde_json::from_slice(&output).map_err(|_| failed());
            }
            if Instant::now() > deadline {
                return Err(failed());
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }

    /// An independent work copy of `source` on its own Git branch.
    pub(crate) fn fork(
        &self,
        source: &Repository,
        target: &Repository,
        branch: &str,
    ) -> Outcome<Value> {
        let receipt = target.root.join(".fork.json");
        let name = source
            .root
            .file_name()
            .map(|name| name.to_string_lossy().into_owned());
        let signature = json!({"source":name,"branch":branch});
        let done = |target: &Repository| -> Outcome<Value> {
            Ok(json!({"head":target.head()?,"source":name}))
        };
        let mut proof = match saved(&receipt)? {
            Some(proof) => {
                if proof["request"] != signature {
                    return Err(http(409, "Diese Kopie wurde bereits anders angelegt."));
                }
                if proof["ready"] == true {
                    return done(target);
                }
                proof
            }
            None => {
                if target.root.exists() {
                    return Err(http(409, "Diese Zielkopie enthält bereits Dateien."));
                }
                let settings = self.execution(source, None, None)?;
                if settings["available"] != true {
                    return Err(http(
                        409,
                        "Das gewählte Ausführungsziel ist nicht mehr freigegeben.",
                    ));
                }
                let mut archive = tempfile::tempfile_in(&source.root)?;
                let before = transfer::snapshot(&source.working, &mut archive, true, None, false)?;
                if before != transfer::snapshot(&source.working, std::io::sink(), true, None, true)?
                {
                    return Err(http(
                        409,
                        "Dateien wurden beim Kopieren verändert. Bitte erneut versuchen.",
                    ));
                }
                archive.rewind()?;
                target.create(None, Some(&mut archive as &mut dyn Read), None)?;
                let proof = json!({"request":signature,"base":before,"ready":false});
                std::fs::write(&receipt, super::python(&proof))?;
                self.execution(target, settings["target"].as_str(), settings.get("mcp"))?;
                proof
            }
        };
        let current = self.git_action(target, &json!({"operation":"inspect"}))?;
        if current["branch"] != branch {
            self.git_action(
                target,
                &json!({"operation":"branch","branch":branch,"expected_head":current["head"].as_str().unwrap_or_default()}),
            )?;
        }
        proof["ready"] = json!(true);
        std::fs::write(&receipt, super::python(&proof))?;
        done(target)
    }

    /// Take the changes of a work copy back into its source; every conflict is reported first.
    pub(crate) fn merge(&self, source: &Repository, target: &Repository) -> Outcome<Value> {
        let proof = saved(&target.root.join(".fork.json"))?
            .ok_or_else(|| http(409, "Diese Kopie hat keine gemeinsame Ausgangsfassung."))?;
        let name = source
            .root
            .file_name()
            .map(|name| name.to_string_lossy().into_owned());
        if proof["request"]["source"] != json!(name) || proof["ready"] != true {
            return Err(http(
                409,
                "Diese Kopie gehört zu einem anderen Ausgangsprojekt.",
            ));
        }
        for repo in [source, target] {
            if self
                .brokers(&repo.root)
                .iter()
                .any(|broker| broker.jobs.active())
            {
                return Err(http(
                    409,
                    "Bitte laufende Prozesse in beiden Kopien vor der Übernahme beenden.",
                ));
            }
        }
        let include = |manifest: transfer::Manifest| -> transfer::Manifest {
            manifest
                .into_iter()
                .filter(|(name, _)| name != ".git" && !name.starts_with(".git/"))
                .collect()
        };
        let current_of = |repo: &Repository| {
            transfer::snapshot(&repo.working, std::io::sink(), true, None, true)
        };
        let (_source_lock, _target_lock) = (source.locked(false)?, target.locked(false)?);
        let before = include(
            proof["base"]
                .as_object()
                .map(|base| {
                    base.iter()
                        .map(|(name, entry)| (name.clone(), entry.clone()))
                        .collect()
                })
                .unwrap_or_default(),
        );
        let (after, current) = (include(current_of(target)?), include(current_of(source)?));
        let mut changed = before
            .keys()
            .chain(after.keys())
            .filter(|name| before.get(*name) != after.get(*name))
            .cloned()
            .collect::<Vec<_>>();
        changed.sort();
        changed.dedup();
        let conflicts = changed
            .iter()
            .filter(|name| {
                let mine = current.get(*name);
                (mine != before.get(*name) && mine != after.get(*name))
                    || before
                        .get(*name)
                        .is_some_and(|entry| entry["directory"] == true)
                        && !after.contains_key(*name)
                        && current.keys().any(|child| {
                            child.starts_with(&format!("{name}/")) && !before.contains_key(child)
                        })
            })
            .cloned()
            .collect::<Vec<_>>();
        if !conflicts.is_empty() {
            return Ok(json!({"merged":false,"conflicts":conflicts}));
        }
        let conflicts = transfer::receive(
            &source.working,
            &target.working,
            &before,
            &after,
            "parallel",
        )?;
        Ok(json!({"merged":conflicts.is_empty(),"conflicts":conflicts,"files":changed.len()}))
    }

    /// End every child process when the service stops.
    pub(crate) fn shutdown(&self) {
        let state = self.state();
        for engine in state.engines.values() {
            engine.stop();
        }
        std::thread::scope(|scope| {
            for broker in state.brokers.values() {
                scope.spawn(move || broker.terminate());
            }
        });
    }

    /// The current evidence digest of a project's working folder.
    pub(crate) fn evidence(&self, repo: &Repository) -> Outcome<String> {
        evidence::current(&repo.working)
    }
}

/// A V1 index is only a locator. Never hand its ID to a new engine or open
/// the original database with SQLite (even readers may update its SHM).
pub(super) fn archived(record: &Value) -> bool {
    record["info"]["version"]
        .as_str()
        .is_some_and(|v| v.starts_with("1."))
}

pub(super) fn archived_write() -> Failure {
    http(
        409,
        "Dieses frühere Gespräch ist nur lesbar. Bitte ein neues Gespräch beginnen.",
    )
}

fn unavailable() -> Failure {
    http(404, "Das frühere Gespräch ist nicht verfügbar.")
}

pub(super) struct Archive {
    connection: sqlx::SqliteConnection,
    _copy: tempfile::TempDir,
    session: String,
}

impl Archive {
    /// Only stopped profiles indexed by this repository may be copied.
    fn snapshot(root: &Path, name: &str) -> Outcome<tempfile::TempDir> {
        use rustix::fs::{Mode, OFlags, open, openat};
        use std::{fs::File, os::unix::fs::MetadataExt};
        let dir = OFlags::DIRECTORY | OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
        let mut folder = open(root, dir, Mode::empty()).map_err(|_| unavailable())?;
        for part in ["profiles", name, "data", "opencode"] {
            folder = openat(&folder, part, dir, Mode::empty()).map_err(|_| unavailable())?;
        }
        let copy = tempfile::tempdir()?;
        let stamp = |m: std::fs::Metadata| {
            (
                m.dev(),
                m.ino(),
                m.nlink(),
                m.len(),
                m.ctime(),
                m.ctime_nsec(),
            )
        };
        let read = |path: &str| -> Outcome<Option<File>> {
            match openat(
                &folder,
                path,
                OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK,
                Mode::empty(),
            ) {
                Ok(fd) => {
                    let file = File::from(fd);
                    let meta = file.metadata()?;
                    if !meta.is_file() || meta.nlink() != 1 {
                        return Err(unavailable());
                    }
                    Ok(Some(file))
                }
                Err(rustix::io::Errno::NOENT) => Ok(None),
                Err(_) => Err(unavailable()),
            }
        };
        let mut files = Vec::new();
        for path in ["opencode.db", "opencode.db-wal", "opencode.db-journal"] {
            let file = read(path)?;
            let before = file.as_ref().map(File::metadata).transpose()?.map(stamp);
            if (path == "opencode.db" && file.is_none())
                || (path.ends_with("-journal") && file.is_some())
            {
                return Err(unavailable());
            }
            files.push((path, file, before));
        }
        for (path, file, before) in &mut files {
            if let Some(source) = file {
                let mut dest = File::create_new(copy.path().join(*path))?;
                let len = before.ok_or_else(unavailable)?.3;
                if std::io::copy(&mut source.take(len), &mut dest)? != len {
                    return Err(unavailable());
                }
            }
        }
        for (path, _, before) in files {
            if read(path)?
                .as_ref()
                .map(File::metadata)
                .transpose()?
                .map(stamp)
                != before
            {
                return Err(unavailable());
            }
        }
        Ok(copy)
    }

    pub(super) async fn open(repo: &Repository, record: &Value, session: &str) -> Outcome<Self> {
        use sqlx::{Connection, sqlite::SqliteConnectOptions};
        let info = &record["info"];
        let profile = record["profile"].as_str().ok_or_else(unavailable)?;
        let working = repo.working.to_str().ok_or_else(unavailable)?;
        let project = info["projectID"]
            .as_str()
            .filter(|v| !v.is_empty())
            .ok_or_else(unavailable)?;
        let version = info["version"].as_str().ok_or_else(unavailable)?;
        let parent = match &info["parentID"] {
            Value::Null => None,
            Value::String(s) if s.starts_with("ses_") && s != session => Some(s.as_str()),
            _ => return Err(unavailable()),
        };
        if !archived(record)
            || info["id"] != session
            || info["directory"] != working
            || profile.len() != 32
            || !profile.bytes().all(|c| c.is_ascii_hexdigit())
        {
            return Err(unavailable());
        }
        let (root, name) = (repo.root.clone(), profile.to_owned());
        let copy = tokio::task::spawn_blocking(move || Self::snapshot(&root, &name))
            .await
            .map_err(|_| unavailable())??;
        let options = SqliteConnectOptions::new()
            .filename(copy.path().join("opencode.db"))
            .read_only(true)
            .pragma("trusted_schema", "OFF")
            .pragma("query_only", "ON");
        let mut connection = sqlx::SqliteConnection::connect_with(&options)
            .await
            .map_err(|_| unavailable())?;
        let matched: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM session WHERE id=? AND project_id=?
             AND directory=? AND version=? AND parent_id IS ?",
        )
        .bind(session)
        .bind(project)
        .bind(working)
        .bind(version)
        .bind(parent)
        .fetch_one(&mut connection)
        .await
        .map_err(|_| unavailable())?;
        if matched != 1 {
            return Err(unavailable());
        }
        Ok(Self {
            connection,
            _copy: copy,
            session: session.to_owned(),
        })
    }

    pub(super) async fn messages(
        &mut self,
        one: Option<&str>,
        before: Option<&str>,
        limit: usize,
    ) -> Outcome<Value> {
        fn decode(raw: &str, id: &str, sid: &str, mid: Option<&str>) -> Outcome<Value> {
            let mut value: Value = serde_json::from_str(raw).map_err(|_| unavailable())?;
            let obj = value.as_object_mut().ok_or_else(unavailable)?;
            for (key, expected) in [
                ("id", Some(id)),
                ("sessionID", Some(sid)),
                ("messageID", mid),
            ] {
                if let Some(v) = expected
                    && obj.insert(key.into(), json!(v)).is_some_and(|old| old != v)
                {
                    return Err(unavailable());
                }
            }
            Ok(value)
        }
        let cursor = if let Some(id) = before {
            Some(
                sqlx::query_scalar::<_, i64>(
                    "SELECT time_created FROM message WHERE session_id=? AND id=?",
                )
                .bind(&self.session)
                .bind(id)
                .fetch_one(&mut self.connection)
                .await
                .map_err(|_| unavailable())?,
            )
        } else {
            None
        };
        // Page messages before joining their parts. Pagination must never cut
        // through a tool result or load the next page one message at a time.
        let rows: Vec<(String,String,String)> = sqlx::query_as(
            "WITH page AS (
              SELECT id,data,time_created,session_id FROM message WHERE session_id=?
              AND (? IS NULL OR id=?) AND (? IS NULL OR (time_created,id)<(?,?))
              ORDER BY time_created DESC,id DESC LIMIT ?
             )
             SELECT m.id,m.data,
               json_group_array(json_array(p.id,p.data) ORDER BY p.id) FILTER (WHERE p.id IS NOT NULL)
             FROM page m LEFT JOIN part p ON p.session_id=m.session_id AND p.message_id=m.id
             GROUP BY m.time_created,m.id ORDER BY m.time_created,m.id",
        )
        .bind(&self.session)
        .bind(one)
        .bind(one)
        .bind(cursor)
        .bind(cursor)
        .bind(before)
        .bind(i64::try_from(limit).map_err(|_| unavailable())?)
        .fetch_all(&mut self.connection)
        .await
        .map_err(|_| unavailable())?;
        let mut messages = Vec::with_capacity(rows.len());
        for (id, raw, raw_parts) in rows {
            let info = decode(&raw, &id, &self.session, None)?;
            let parts: Vec<(String, String)> =
                serde_json::from_str(&raw_parts).map_err(|_| unavailable())?;
            let parts = parts
                .into_iter()
                .map(|(pid, data)| decode(&data, &pid, &self.session, Some(&id)))
                .collect::<Outcome<Vec<_>>>()?;
            messages.push(json!({"info":info,"parts":parts}));
        }
        let mut messages = if one.is_some() {
            messages.pop().ok_or_else(unavailable)?
        } else {
            Value::Array(messages)
        };
        // Each tool part says what the person calls its tool (`tool_contract::label`).
        crate::tool_contract::label_parts(&mut messages);
        Ok(messages)
    }
}

#[cfg(test)]
mod port_tests {
    use super::*;

    #[test]
    fn the_search_for_a_free_port_ends_when_none_is_left() {
        let mut state = State {
            allocated: (0..=u16::MAX).collect(),
            ..State::default()
        };
        assert!(Projects::allocate(&mut state).is_err());
    }
}

#[cfg(test)]
mod archive_tests {
    use super::*;
    use sqlx::{Connection, sqlite::SqliteConnectOptions};

    const PROFILE: &str = "0123456789abcdef0123456789abcdef";

    #[tokio::test]
    async fn history_is_read_only_and_scoped_to_the_original_conversation() {
        let root = tempfile::tempdir().unwrap();
        let repo = Repository::new(
            &root.path().join("actor/project"),
            Git::new(root.path()),
            None,
        );
        let folder = repo
            .root
            .join("profiles")
            .join(PROFILE)
            .join("data/opencode");
        std::fs::create_dir_all(&folder).unwrap();
        let db = folder.join("opencode.db");
        let mut conn = sqlx::SqliteConnection::connect_with(
            &SqliteConnectOptions::new()
                .filename(&db)
                .create_if_missing(true)
                .journal_mode(sqlx::sqlite::SqliteJournalMode::Wal),
        )
        .await
        .unwrap();
        sqlx::raw_sql(
            "CREATE TABLE session (id,project_id,directory,version,parent_id);
         CREATE TABLE message (id,data,time_created,session_id);
         CREATE TABLE part (id,data,session_id,message_id);
         INSERT INTO message VALUES ('msg_a','{\"role\":\"user\"}',1,'ses_test'),
         ('msg_b','{\"role\":\"assistant\",\"time\":{\"created\":1}}',1,'ses_test'),
         ('msg_other','{}',2,'ses_other');
         INSERT INTO part VALUES ('prt_b','{\"type\":\"file\"}','ses_test','msg_a'),
         ('prt_a','{\"type\":\"text\"}','ses_test','msg_a'),
         ('prt_c','{\"type\":\"tool\",\"tool\":\"read\",\"state\":{\"status\":\"completed\"}}','ses_test','msg_b'),
         ('prt_d','{\"type\":\"tool\",\"tool\":\"lumen_lumen_notes_search\",\"state\":{\"status\":\"completed\"}}','ses_test','msg_b'),
         ('prt_extra','{}','ses_other','msg_b');",
        )
        .execute(&mut conn)
        .await
        .unwrap();
        sqlx::query("INSERT INTO session VALUES ('ses_test','test',?,'1.18.34','ses_parent')")
            .bind(repo.working.to_str().unwrap())
            .execute(&mut conn)
            .await
            .unwrap();
        let record = json!({"profile":PROFILE,"info":{"id":"ses_test","projectID":"test","directory":repo.working,"version":"1.18.34","parentID":"ses_parent"}});
        let hashes = || {
            ["opencode.db", "opencode.db-wal", "opencode.db-shm"]
                .map(|name| Sha256::digest(std::fs::read(folder.join(name)).unwrap()))
        };
        let original = hashes();
        let mut archive = Archive::open(&repo, &record, "ses_test").await.unwrap();
        let last = archive.messages(None, None, 1).await.unwrap();
        assert_eq!(last[0]["info"]["id"], "msg_b");
        assert!(last[0]["info"]["time"].get("completed").is_none());
        assert_eq!(last[0]["parts"].as_array().unwrap().len(), 2);
        assert_eq!(last[0]["parts"][0]["state"]["status"], "completed");
        // The tool part says what the person calls its tool: no page of the web keeps a table of names.
        assert_eq!(last[0]["parts"][0]["label"], "Datei lesen");
        // The engine names Lumen's own tools with the key of its connection before their name (`lumen_` + `lumen_notes_search`).
        assert_eq!(last[0]["parts"][1]["tool"], "lumen_lumen_notes_search");
        assert_eq!(last[0]["parts"][1]["label"], "Notizen und Projekte suchen");
        let first = archive.messages(None, Some("msg_b"), 1).await.unwrap();
        assert_eq!(first[0]["parts"][0]["id"], "prt_a");
        assert_eq!(first[0]["parts"][1]["messageID"], "msg_a");
        assert_eq!(
            first[0],
            archive.messages(Some("msg_a"), None, 1).await.unwrap()
        );
        assert!(archive.messages(Some("msg_other"), None, 1).await.is_err());
        assert!(archive.messages(None, Some("msg_other"), 1).await.is_err());
        assert!(Archive::open(&repo, &record, "ses_other").await.is_err());
        for field in ["parentID", "projectID", "directory", "version"] {
            let mut other = record.clone();
            other["info"][field] = json!("other");
            assert!(Archive::open(&repo, &other, "ses_test").await.is_err());
        }
        assert_eq!(original, hashes());
        conn.close().await.unwrap();
        std::fs::rename(&db, folder.join("moved")).unwrap();
        assert!(Archive::open(&repo, &record, "ses_test").await.is_err());
        std::os::unix::fs::symlink("moved", &db).unwrap();
        assert!(Archive::open(&repo, &record, "ses_test").await.is_err());
    }
}
