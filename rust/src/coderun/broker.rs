//! The execution broker of one project: its jobs run on Lumen's computer or on the selected SSH target. Only the
//! server reaches it (`lumen_computer_run`, the process view, the preview); no engine does.
use super::{
    Failure, Outcome,
    targets::{Registry, arguments},
    workload::{Jobs, Launch},
};
use serde_json::Value;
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
}

fn free_port() -> Outcome<u16> {
    Ok(TcpListener::bind(("127.0.0.1", 0))?.local_addr()?.port())
}

fn open(port: u16) -> bool {
    TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), Duration::from_secs(1)).is_ok()
}

impl Broker {
    /// Start the broker of `project` for its selected target; `policy` is `{"ports":…,"connect":…}`.
    pub(crate) fn start(
        registry: Arc<Registry>,
        project: &Path,
        working: &Path,
        policy: Value,
        mode: &str,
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
        let broker = Arc::new(Self {
            jobs,
            mode: mode.into(),
            target: identity,
            settings,
            project: project.into(),
            configuration,
            registry,
            stopped: AtomicBool::new(false),
            ending: Mutex::new(()),
            tunnels: Mutex::default(),
        });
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

    /// End the forwarding processes and every job.
    pub(crate) fn terminate(&self) {
        let _ending = self.ending.lock().expect("broker end");
        if self.stopped.swap(true, Ordering::SeqCst) {
            return;
        }
        for (_, (mut process, _)) in self.tunnels.lock().expect("tunnels").drain() {
            super::git::stop(&mut process);
        }
        self.jobs.shutdown();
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
