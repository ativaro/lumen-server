//! The authenticated execution broker of one project: its jobs run on Lumen's computer or on the selected
//! SSH target, the sandboxed engine reaches it only through a loopback port and its own token.
use super::{
    Failure, Outcome,
    projects::unlock_project,
    targets::{Registry, arguments},
    workload::{Jobs, Launch},
};
use axum::{
    Json, Router,
    extract::{Path as Segment, Query, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::get,
};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    net::{TcpListener, TcpStream},
    os::unix::process::CommandExt,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};

fn value(detail: &str) -> Failure {
    Failure::value(detail)
}

pub(crate) struct Broker {
    pub(crate) jobs: Arc<Jobs>,
    pub(crate) port: u16,
    pub(crate) token: String,
    pub(crate) mode: String,
    pub(crate) target: String,
    /// The digest of the target settings this broker was started for.
    pub(crate) settings: String,
    project: PathBuf,
    configuration: Value,
    registry: Arc<Registry>,
    stopped: AtomicBool,
    /// Held for a whole termination, so a second caller (the service stopping) waits until it is done.
    ending: Mutex<()>,
    /// remote port -> the SSH forwarding process and its local port.
    tunnels: Mutex<HashMap<u16, (Child, u16)>>,
    server: Mutex<Option<tokio::task::JoinHandle<()>>>,
}

fn free_port() -> Outcome<u16> {
    Ok(TcpListener::bind(("127.0.0.1", 0))?.local_addr()?.port())
}

fn open(port: u16) -> bool {
    TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), Duration::from_secs(1)).is_ok()
}

impl Broker {
    /// Start the broker of `project` for its selected target; `policy` is `{"ports":…,"connect":…}`.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn serve(
        runtime: &tokio::runtime::Handle,
        registry: Arc<Registry>,
        project: &Path,
        working: &Path,
        policy: Value,
        mode: &str,
        token: String,
        settings: String,
    ) -> Outcome<Arc<Self>> {
        // Without a selected SSH target the commands run on Lumen's computer, in the project folder.
        let (identity, configuration) = registry.selected(project)?.unwrap_or_default();
        let (target, build) = (identity.clone(), mode == "build");
        // The HOME of the project's commands there, beside its files so that caches stay out of them.
        let home = project.join("home");
        let keeps = target.is_empty();
        let launch: Launch = Box::new(move |command, cwd, environment| {
            if !build {
                return Err(value("External commands require build mode"));
            }
            let (reader, writer) = std::io::pipe()?;
            let mut job = Command::new(std::env::current_exe()?);
            job.current_dir(cwd)
                .env_clear()
                .envs(environment.iter().map(|(name, value)| (name, value)))
                .stdin(Stdio::null())
                .stdout(writer.try_clone()?)
                .stderr(writer)
                .process_group(0);
            let passed: &[&str] = if target.is_empty() {
                job.args(["computer-command", command])
                    .env("LUMEN_CODE_HOME", &home);
                &["LUMEN_CODE_AGENT_DIR"]
            } else {
                job.args(["code-ssh-command", command])
                    .env("LUMEN_CODE_SSH_TARGET", &target);
                &[
                    "LUMEN_CODE_AGENT_DIR",
                    "LUMEN_CODE_ROOT",
                    "LUMEN_CODE_RUNTIME_TOKEN",
                    "LUMEN_CODE_RUNTIME_TOKEN_FILE",
                    "LUMEN_CODE_SSH_TARGETS",
                ]
            };
            for name in passed {
                if let Some(value) = std::env::var_os(name) {
                    job.env(name, value);
                }
            }
            let mut child = job.spawn()?;
            // The job's pump reads the one pipe both streams are written to.
            child.stdout = Some(std::process::ChildStdout::from(std::os::fd::OwnedFd::from(
                reader,
            )));
            Ok(child)
        });
        let budget = std::env::var("LUMEN_CODE_LOG_BYTES")
            .ok()
            .and_then(|bytes| bytes.parse().ok())
            .unwrap_or(16777216);
        let mut jobs = Jobs::new(
            working,
            mode,
            &project.join("jobs").join(mode),
            budget,
            policy,
            launch,
        )?;
        jobs.keeps = keeps;
        let jobs = Arc::new(jobs);
        let listener = TcpListener::bind(("127.0.0.1", 0))?;
        listener.set_nonblocking(true)?;
        let broker = Arc::new(Self {
            jobs,
            port: listener.local_addr()?.port(),
            token,
            mode: mode.into(),
            target: identity,
            settings,
            project: project.into(),
            configuration,
            registry,
            stopped: AtomicBool::new(false),
            ending: Mutex::new(()),
            tunnels: Mutex::default(),
            server: Mutex::new(None),
        });
        let router = Router::new()
            .route("/health", get(|| async { Json(json!({"ready":true})) }))
            .route("/ready", get(ready))
            .route("/jobs", get(listing).post(start))
            .route("/jobs/{id}", get(status).delete(stop))
            .with_state(broker.clone());
        let server = runtime.spawn(async move {
            if let Ok(listener) = tokio::net::TcpListener::from_std(listener) {
                let _ = axum::serve(listener, router).await;
            }
        });
        *broker.server.lock().expect("broker server") = Some(server);
        // A withdrawn or changed target ends every job of this broker within a second.
        let watched = Arc::downgrade(&broker);
        std::thread::spawn(move || {
            loop {
                std::thread::sleep(Duration::from_secs(1));
                let Some(broker) = watched.upgrade() else {
                    return;
                };
                if broker.stopped() {
                    return;
                }
                let built = broker
                    .remote()
                    .then(|| (broker.target.clone(), broker.configuration.clone()));
                if broker.registry.selected(&broker.project).ok() != Some(built) {
                    broker.terminate();
                    return;
                }
            }
        });
        Ok(broker)
    }

    /// Whether the commands run on an SSH machine instead of on Lumen's computer.
    pub(crate) fn remote(&self) -> bool {
        !self.target.is_empty()
    }

    pub(crate) fn stopped(&self) -> bool {
        self.stopped.load(Ordering::SeqCst)
    }

    /// End the forwarding processes, every job and the listener.
    pub(crate) fn terminate(&self) {
        let _ending = self.ending.lock().expect("broker end");
        if self.stopped.swap(true, Ordering::SeqCst) {
            return;
        }
        for (_, (mut process, _)) in self.tunnels.lock().expect("tunnels").drain() {
            super::git::stop(&mut process);
        }
        self.jobs.shutdown();
        if let Some(server) = self.server.lock().expect("broker server").take() {
            server.abort();
        }
    }

    /// The local port that reaches the app server: the port itself on Lumen's computer, else a private SSH
    /// forwarding to the target.
    pub(crate) fn preview(&self, port: u16) -> Outcome<u16> {
        if self.stopped() || !self.jobs.granted(port.into()) {
            return Err(value("Preview port is no longer granted"));
        }
        if !self.jobs.active() {
            return Err(value(
                "Start the application server before opening its preview",
            ));
        }
        if !self.remote() {
            return open(port)
                .then_some(port)
                .ok_or_else(|| value("The application server does not answer on its port"));
        }
        let mut tunnels = self.tunnels.lock().expect("tunnels");
        if let Some((process, local)) = tunnels.get_mut(&port)
            && matches!(process.try_wait(), Ok(None))
        {
            return Ok(*local);
        }
        let local = free_port()?;
        let mut options = arguments(&self.configuration);
        options.truncate(options.len() - 2);
        options.retain(|option| option != "-oClearAllForwardings=yes");
        let process = Command::new("ssh")
            .args(options)
            .args(["-N", "-oExitOnForwardFailure=yes", "-L"])
            .arg(format!("127.0.0.1:{local}:127.0.0.1:{port}"))
            .arg("--")
            .arg(self.configuration["host"].as_str().unwrap_or_default())
            .env_clear()
            .envs([
                ("PATH", "/usr/bin:/bin"),
                ("HOME", "/nonexistent"),
                ("LANG", "C.UTF-8"),
            ])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .process_group(0)
            .spawn()?;
        if let Some((mut old, _)) = tunnels.insert(port, (process, local)) {
            super::git::stop(&mut old);
        }
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline {
            let running = tunnels
                .get_mut(&port)
                .is_some_and(|(process, _)| matches!(process.try_wait(), Ok(None)));
            if !running {
                break;
            }
            if open(local) {
                return Ok(local);
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        Err(value("Private SSH preview forwarding failed"))
    }
}

impl Drop for Broker {
    fn drop(&mut self) {
        self.terminate();
    }
}

fn refusal(failure: Failure) -> Response {
    match failure {
        Failure::Http(status, detail) => (
            StatusCode::from_u16(status).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR),
            detail,
        )
            .into_response(),
        _ => StatusCode::UNPROCESSABLE_ENTITY.into_response(),
    }
}

/// Run a broker operation off the async threads once the caller proved the project's token.
async fn guarded(
    broker: Arc<Broker>,
    headers: HeaderMap,
    work: impl FnOnce(&Broker) -> Outcome<Value> + Send + 'static,
) -> Response {
    let expected = format!("Bearer {}", broker.token);
    let given = headers
        .get("authorization")
        .map(|value| value.as_bytes())
        .unwrap_or_default();
    if !bool::from(subtle::ConstantTimeEq::ct_eq(given, expected.as_bytes())) {
        return StatusCode::FORBIDDEN.into_response();
    }
    let used = move || {
        // The engine comes here past the runtime's own entry: a command may have shut the folders meanwhile.
        if let Some(root) = broker.project.ancestors().nth(2) {
            unlock_project(root, &broker.project);
        }
        work(&broker)
    };
    match tokio::task::spawn_blocking(used).await {
        Ok(Ok(value)) => Json(value).into_response(),
        Ok(Err(failure)) => refusal(failure),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

async fn ready(
    State(broker): State<Arc<Broker>>,
    headers: HeaderMap,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    guarded(broker, headers, move |broker| {
        let port = query
            .get("port")
            .and_then(|port| port.parse::<u16>().ok())
            .ok_or_else(|| value("Invalid port"))?;
        if !broker.jobs.granted(port.into()) {
            return Err(Failure::http(404, ""));
        }
        Ok(json!({"ready":open(port)}))
    })
    .await
}

async fn listing(State(broker): State<Arc<Broker>>, headers: HeaderMap) -> Response {
    guarded(broker, headers, |broker| Ok(broker.jobs.listing())).await
}

async fn start(
    State(broker): State<Arc<Broker>>,
    headers: HeaderMap,
    body: axum::body::Bytes,
) -> Response {
    guarded(broker, headers, move |broker| {
        let payload: Value = serde_json::from_slice(&body).map_err(|_| value("Invalid job"))?;
        let (Some(command), Some(directory)) =
            (payload["command"].as_str(), payload["directory"].as_str())
        else {
            return Err(value("Invalid job"));
        };
        Ok(json!({"id":broker.jobs.start(command, Path::new(directory), None)?}))
    })
    .await
}

fn offset(query: &HashMap<String, String>) -> Outcome<u64> {
    query
        .get("offset")
        .map_or(Ok(0), |offset| offset.parse())
        .map_err(|_| value("Negative offset"))
}

async fn status(
    State(broker): State<Arc<Broker>>,
    headers: HeaderMap,
    Segment(identity): Segment<String>,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    guarded(broker, headers, move |broker| {
        broker
            .jobs
            .status(&identity, offset(&query)?, query.contains_key("status"))
    })
    .await
}

async fn stop(
    State(broker): State<Arc<Broker>>,
    headers: HeaderMap,
    Segment(identity): Segment<String>,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    guarded(broker, headers, move |broker| {
        broker.jobs.stop(&identity)?;
        broker
            .jobs
            .status(&identity, offset(&query)?, query.contains_key("status"))
    })
    .await
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{Read, Write},
        os::unix::fs::PermissionsExt,
    };

    #[test]
    fn a_shut_code_root_stops_no_command_of_an_engine() {
        let runtime = tokio::runtime::Runtime::new().expect("runtime");
        let root = tempfile::tempdir().expect("code root");
        let project = root.path().join("person").join("entry");
        let working = project.join("working");
        std::fs::create_dir_all(&working).expect("project");
        let broker = Broker::serve(
            runtime.handle(),
            Arc::new(Registry::new(Some(root.path()), "token")),
            &project,
            &working,
            json!({"ports":{"PORT":1},"connect":[]}),
            "build",
            "secret".into(),
            String::new(),
        )
        .expect("broker");
        // Also the folders the service uses inside the project, from the innermost on.
        for used in ["working", "jobs/build", "jobs", ""] {
            let path = if used.is_empty() {
                root.path().to_path_buf()
            } else {
                project.join(used)
            };
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o000)).expect("shut");
        }
        // As the engine asks. The command itself is this test program with a name that selects nothing.
        let body = json!({"command":"zzz-nothing","directory":working}).to_string();
        let mut engine = TcpStream::connect(("127.0.0.1", broker.port)).expect("connect");
        write!(
            engine,
            "POST /jobs HTTP/1.1\r\nhost: broker\r\nauthorization: Bearer secret\r\nconnection: close\r\ncontent-length: {}\r\n\r\n{body}",
            body.len()
        )
        .expect("ask");
        let mut reply = String::new();
        engine.read_to_string(&mut reply).expect("reply");
        // Whatever stayed shut, so that the folder can be removed.
        for used in ["", "jobs", "jobs/build", "working"] {
            let path = if used.is_empty() {
                root.path().to_path_buf()
            } else {
                project.join(used)
            };
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o700)).expect("open");
        }
        broker.terminate();
        assert!(reply.starts_with("HTTP/1.1 200"), "{reply}");
    }
}
