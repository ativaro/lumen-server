//! One project's builds and dev servers. Contains no container or Lumen credentials.
use super::{Failure, Outcome, evidence};
use rustix::process::{Pid, Signal, kill_process, kill_process_group};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    fs::File,
    io::{Read, Seek, SeekFrom, Write},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    path::{Path, PathBuf},
    process::Child,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant, SystemTime},
};

/// What the broker answers when a job's output is no longer kept.
pub(crate) const GONE: &str = "Process output is no longer retained";
/// What it answers while running jobs occupy the whole output budget.
pub(crate) const OCCUPIED: &str = "Process output capacity is occupied by running jobs";

enum Process {
    /// A job of an earlier runtime process; only its exit code is known.
    Recorded(i32),
    Running(Child),
}

struct Job {
    command: String,
    title: Option<String>,
    process: Process,
    path: PathBuf,
    /// Bytes on disk, bytes ever written, and the stream position of the first byte on disk.
    stored: u64,
    total: u64,
    base: u64,
    metadata: u64,
    pumping: Arc<AtomicBool>,
    /// Start order: listings are chronological, as the Python runner's were.
    order: u64,
}

impl Job {
    fn exit(&mut self) -> Option<i32> {
        match &mut self.process {
            Process::Recorded(code) => Some(*code),
            Process::Running(child) => child.try_wait().ok().flatten().map(|status| {
                use std::os::unix::process::ExitStatusExt;
                status
                    .code()
                    .unwrap_or_else(|| -status.signal().unwrap_or(1))
            }),
        }
    }
    fn finished(&mut self) -> bool {
        self.exit().is_some() && !self.pumping.load(Ordering::SeqCst)
    }
}

fn companions(path: &Path) -> [PathBuf; 3] {
    [
        path.with_extension("receipt.json"),
        path.with_extension("job.json"),
        path.with_extension("unanswered"),
    ]
}

fn discard(path: &Path) {
    let _ = std::fs::remove_file(path);
    for other in companions(path) {
        let _ = std::fs::remove_file(other);
    }
}

/// Clears a finished job away and keeps that it ran, or its name would read as one that never started.
fn retire(path: &Path) {
    discard(path);
    let _ = std::fs::File::create(path.with_extension("gone"));
}

struct State {
    items: BTreeMap<String, Job>,
    /// The next job's start order.
    next: u64,
    policy: Value,
    /// A workload-wide byte budget for process output, on the project data volume.
    budget: u64,
    used: u64,
    metadata: u64,
}

impl State {
    fn logs(&self, directory: &Path) -> Vec<(SystemTime, PathBuf, u64)> {
        let mut logs = std::fs::read_dir(directory)
            .into_iter()
            .flatten()
            .flatten()
            .filter(|entry| entry.path().extension().is_some_and(|kind| kind == "log"))
            .filter_map(|entry| {
                let info = entry.metadata().ok()?;
                Some((info.modified().ok()?, entry.path(), info.len()))
            })
            .collect::<Vec<_>>();
        logs.sort();
        logs
    }

    fn fits(&self, size: u64) -> bool {
        self.used + self.metadata + size <= self.budget
    }

    /// Make room for `size` more bytes: unknown logs first, then finished jobs, then the largest output.
    fn room(&mut self, directory: &Path, size: u64, current: Option<&str>) -> u64 {
        for (_, path, bytes) in self.logs(directory) {
            if self.fits(size) {
                break;
            }
            let known = path
                .file_stem()
                .and_then(|stem| stem.to_str())
                .is_some_and(|stem| self.items.contains_key(stem));
            if !known {
                self.used = self.used.saturating_sub(bytes);
                discard(&path);
            }
        }
        for identity in self.items.keys().cloned().collect::<Vec<_>>() {
            if self.fits(size) {
                break;
            }
            let item = self.items.get_mut(&identity).expect("job");
            if Some(identity.as_str()) != current && item.finished() {
                self.used = self.used.saturating_sub(item.stored);
                self.metadata = self.metadata.saturating_sub(item.metadata);
                retire(&item.path);
                self.items.remove(&identity);
            }
        }
        while !self.fits(size) && self.used > 0 {
            let Some(item) = self.items.values_mut().max_by_key(|item| item.stored) else {
                break;
            };
            if item.stored == 0 {
                break;
            }
            self.used = self.used.saturating_sub(item.stored);
            item.stored = 0;
            item.base = item.total;
            let _ = File::create(&item.path);
        }
        self.budget.saturating_sub(self.metadata)
    }
}

/// How a job's process is started: command, working folder, environment.
pub(crate) type Launch =
    Box<dyn Fn(&str, &Path, &[(String, String)]) -> Outcome<Child> + Send + Sync>;

pub(crate) struct Jobs {
    directory: PathBuf,
    mode: String,
    logs: PathBuf,
    launch: Launch,
    state: Arc<Mutex<State>>,
    /// Each job's process keeps everything it starts (`computer-command`): `stop` never kills one, that would let
    /// what it still holds get away.
    pub(crate) keeps: bool,
}

fn hex(bytes: usize) -> Outcome<String> {
    let mut value = vec![0u8; bytes];
    ring::rand::SecureRandom::fill(&ring::rand::SystemRandom::new(), &mut value)
        .map_err(|_| Failure::value("random source unavailable"))?;
    Ok(value.iter().map(|b| format!("{b:02x}")).collect())
}

impl Jobs {
    /// `policy` is `{"ports":{name:port},"connect":[port]}`; `budget` bounds all kept process output.
    pub(crate) fn new(
        directory: &Path,
        mode: &str,
        logs: &Path,
        budget: u64,
        policy: Value,
        launch: Launch,
    ) -> Outcome<Self> {
        if budget < 65536 {
            return Err(Failure::value(
                "Process output budget must hold a stream chunk",
            ));
        }
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(logs)?;
        let mut state = State {
            items: BTreeMap::new(),
            next: 0,
            policy,
            budget,
            used: 0,
            metadata: 0,
        };
        // Restored jobs keep their start order by the age of their records.
        let mut entries: Vec<_> = std::fs::read_dir(logs)?.flatten().collect();
        entries.sort_by_key(|entry| entry.metadata().and_then(|m| m.modified()).ok());
        for entry in entries {
            let name = entry.file_name().to_string_lossy().into_owned();
            let Some(identity) = name.strip_suffix(".job.json") else {
                continue;
            };
            let (record, log) = (entry.path(), logs.join(format!("{identity}.log")));
            let plain =
                |path: &Path| std::fs::symlink_metadata(path).is_ok_and(|info| info.is_file());
            if identity.len() != 32
                || !identity
                    .bytes()
                    .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
                || !plain(&record)
                || !plain(&log)
            {
                continue;
            }
            let Some(saved) = evidence::read(&record, 1024 * 1024) else {
                continue;
            };
            let Some(command) = saved["command"].as_str() else {
                continue;
            };
            let receipt = logs.join(format!("{identity}.receipt.json"));
            let proof = evidence::read(&receipt, 16384).unwrap_or_else(|| json!({}));
            let complete = proof["state"] == "complete";
            let code = proof["exit_code"]
                .as_i64()
                .filter(|_| complete)
                .map_or(125, |code| code as i32);
            if code == 125 && !complete {
                let mut interrupted = proof.clone();
                interrupted["state"] = json!("interrupted");
                evidence::save(&receipt, &interrupted)?;
            }
            let size = std::fs::metadata(&log)?.len();
            let order = state.next;
            state.next += 1;
            state.items.insert(
                identity.to_owned(),
                Job {
                    command: command.to_owned(),
                    title: saved["title"].as_str().map(str::to_owned),
                    process: Process::Recorded(code),
                    path: log,
                    stored: size,
                    total: size,
                    base: 0,
                    metadata: super::python(&saved).len() as u64 + 1024,
                    pumping: Arc::default(),
                    order,
                },
            );
        }
        state.used = state.logs(logs).iter().map(|(_, _, size)| size).sum();
        state.metadata = state.items.values().map(|item| item.metadata).sum();
        state.room(logs, 0, None);
        Ok(Self {
            directory: directory.into(),
            mode: mode.into(),
            logs: logs.into(),
            launch,
            state: Arc::new(Mutex::new(state)),
            keeps: false,
        })
    }

    fn state(&self) -> std::sync::MutexGuard<'_, State> {
        self.state.lock().expect("job state")
    }

    pub(crate) fn policy(&self, policy: Value) {
        self.state().policy = policy;
    }

    /// Whether a port belongs to this workload.
    pub(crate) fn granted(&self, port: u64) -> bool {
        self.state().policy["ports"]
            .as_object()
            .is_some_and(|ports| ports.values().any(|value| value.as_u64() == Some(port)))
    }

    /// Start a command in a folder of the project and keep its output within the budget.
    pub(crate) fn start(
        &self,
        command: &str,
        directory: &Path,
        title: Option<&str>,
    ) -> Outcome<String> {
        self.start_in(command, directory, title, false, None)
    }

    /// `start`, and with `offline` the launcher gives the command no network; `name` (32 hex digits) is the job's
    /// identity where the caller gives it one.
    pub(crate) fn start_in(
        &self,
        command: &str,
        directory: &Path,
        title: Option<&str>,
        offline: bool,
        name: Option<&str>,
    ) -> Outcome<String> {
        let root = std::fs::canonicalize(&self.directory)?;
        let cwd = std::fs::canonicalize(directory)?;
        if !cwd.starts_with(&root) {
            return Err(Failure::value("Foreign command directory"));
        }
        let identity = match name {
            Some(name) => name.to_owned(),
            None => hex(16)?,
        };
        let path = self.logs.join(format!("{identity}.log"));
        let record = json!({"command":command,"exposed":title.is_some(),"title":title});
        let metadata = super::python(&record).len() as u64 + 1024;
        let mut state = self.state();
        let port = state.policy["ports"]["PORT"]
            .as_u64()
            .ok_or_else(|| Failure::value("Project port is missing"))?;
        let mut environment = Vec::from([
            ("PATH", "/usr/local/bin:/usr/bin:/bin".to_owned()),
            ("LANG", "C.UTF-8".to_owned()),
            ("LUMEN_CODE_DIRECTORY", root.display().to_string()),
            ("LUMEN_CODE_MODE", self.mode.clone()),
            ("LUMEN_CODE_PORTS", super::python(&state.policy["ports"])),
            (
                "LUMEN_CODE_CONNECT_PORTS",
                super::python(&state.policy["connect"]),
            ),
            ("PORT", port.to_string()),
            (
                "LUMEN_CODE_RECEIPT",
                path.with_extension("receipt.json").display().to_string(),
            ),
        ]);
        if offline {
            environment.push(("LUMEN_CODE_OFFLINE", "1".to_owned()));
            if state.policy["transient"] == true {
                environment.push(("LUMEN_CODE_TRANSIENT", "1".to_owned()));
            }
        }
        let environment: Vec<_> = environment
            .into_iter()
            .map(|(name, value)| (name.to_owned(), value))
            .collect();
        if state.room(&self.logs, metadata, None) < metadata {
            return Err(Failure::http(503, OCCUPIED));
        }
        state.metadata += metadata;
        let started = (|| {
            std::fs::OpenOptions::new()
                .write(true)
                .create(true)
                .truncate(true)
                .mode(0o600)
                .open(&path)?;
            evidence::save(&path.with_extension("job.json"), &record)?;
            (self.launch)(command, &cwd, &environment)
        })();
        let mut child = match started {
            Ok(child) => child,
            Err(error) => {
                state.metadata -= metadata;
                discard(&path);
                return Err(error);
            }
        };
        let pumping = Arc::new(AtomicBool::new(true));
        let output = child.stdout.take();
        let order = state.next;
        state.next += 1;
        state.items.insert(
            identity.clone(),
            Job {
                command: command.to_owned(),
                title: title.map(str::to_owned),
                process: Process::Running(child),
                path,
                stored: 0,
                total: 0,
                base: 0,
                metadata,
                pumping: pumping.clone(),
                order,
            },
        );
        drop(state);
        let (shared, logs, name) = (self.state.clone(), self.logs.clone(), identity.clone());
        std::thread::spawn(move || {
            let mut buffer = vec![0; 65536];
            if let Some(mut output) = output {
                while let Ok(size @ 1..) = output.read(&mut buffer) {
                    append(&shared, &logs, &name, &buffer[..size]);
                }
            }
            pumping.store(false, Ordering::SeqCst);
        });
        Ok(identity)
    }

    /// End a job: SIGTERM, after five seconds SIGKILL for its whole group (not of a keeper), then its output is
    /// complete. Returns after a bounded time also where something stays, which `leader` and `exit` then show.
    pub(crate) fn stop(&self, identity: &str) -> Outcome<()> {
        let (group, pumping) = {
            let mut state = self.state();
            let item = state
                .items
                .get_mut(identity)
                .ok_or_else(|| Failure::http(410, GONE))?;
            let running = item.exit().is_none();
            let group = match &item.process {
                Process::Running(child) if running => Some(Pid::from_child(child)),
                _ => None,
            };
            (group, item.pumping.clone())
        };
        let wait = |seconds, done: &dyn Fn() -> bool| {
            let deadline = Instant::now() + Duration::from_secs(seconds);
            while !done() && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(10));
            }
            done()
        };
        if let Some(group) = group {
            // TERM to the leader only: `code-ssh-command` uses it to stop the job on the build machine and
            // return its partial result; anything still alive after five seconds gets KILL with the group.
            let ended = || self.exit(identity).is_some();
            let _ = kill_process(group, Signal::TERM);
            if !wait(5, &ended) && !self.keeps {
                let _ = kill_process_group(group, Signal::KILL);
                wait(5, &ended);
            }
        }
        wait(2, &|| !pumping.load(Ordering::SeqCst));
        Ok(())
    }

    /// The process of a job that still runs.
    pub(crate) fn leader(&self, identity: &str) -> Option<Pid> {
        let mut state = self.state();
        let item = state.items.get_mut(identity)?;
        match (item.exit(), &item.process) {
            (None, Process::Running(child)) => Some(Pid::from_child(child)),
            _ => None,
        }
    }

    fn exit(&self, identity: &str) -> Option<i32> {
        self.state().items.get_mut(identity).and_then(Job::exit)
    }

    pub(crate) fn known(&self, identity: &str) -> bool {
        self.state().items.contains_key(identity)
    }

    /// Whether the job of this name ran and was cleared away since.
    pub(crate) fn gone(&self, identity: &str) -> bool {
        self.logs.join(format!("{identity}.gone")).exists()
    }

    /// Whether any job of this workload is still running.
    pub(crate) fn active(&self) -> bool {
        self.state()
            .items
            .values_mut()
            .any(|item| item.exit().is_none())
    }

    pub(crate) fn listing(&self) -> Value {
        let mut state = self.state();
        let mut items: Vec<_> = state.items.iter_mut().collect();
        items.sort_by_key(|(_, item)| item.order);
        json!({"items":items.into_iter().map(|(identity, item)| json!({
            "id":identity,
            "command":item.title.as_ref().unwrap_or(&item.command),
            "title":item.title,
            "exit_code":item.exit(),
            "evidence":evidence::read(&item.path.with_extension("receipt.json"), 16384),
        })).collect::<Vec<_>>()})
    }

    /// A job's state and, unless only the status is asked, up to 64 KiB of output from `offset`.
    pub(crate) fn status(&self, identity: &str, offset: u64, status_only: bool) -> Outcome<Value> {
        let mut state = self.state();
        let item = state
            .items
            .get_mut(identity)
            .ok_or_else(|| Failure::http(410, GONE))?;
        let (mut data, mut following, mut more, mut skipped) = (Vec::new(), offset, false, 0);
        if !status_only {
            let start = offset.max(item.base);
            skipped = start - offset;
            let mut log = File::open(&item.path)?;
            log.seek(SeekFrom::Start(start - item.base))?;
            log.take(65536).read_to_end(&mut data)?;
            following = start + data.len() as u64;
            more = following < item.total;
        }
        let code = item.exit();
        if code.is_some() && item.pumping.load(Ordering::SeqCst) && !status_only {
            more = true;
        }
        Ok(json!({
            "id":identity,
            "exit_code":code,
            "evidence":evidence::read(&item.path.with_extension("receipt.json"), 16384),
            "output":base64::Engine::encode(&base64::engine::general_purpose::STANDARD, data),
            "offset":following,
            "more":more,
            "skipped":skipped,
        }))
    }

    /// Drop the output of finished jobs older than `cutoff` (seconds since the epoch).
    pub(crate) fn prune(&self, cutoff: f64) {
        let old = |path: &Path| {
            std::fs::metadata(path)
                .and_then(|info| info.modified())
                .ok()
                .and_then(|time| time.duration_since(SystemTime::UNIX_EPOCH).ok())
                .is_some_and(|time| time.as_secs_f64() < cutoff)
        };
        let mut state = self.state();
        for identity in state.items.keys().cloned().collect::<Vec<_>>() {
            let item = state.items.get_mut(&identity).expect("job");
            if item.finished() && old(&item.path) {
                let (stored, metadata, path) = (item.stored, item.metadata, item.path.clone());
                state.used = state.used.saturating_sub(stored);
                state.metadata = state.metadata.saturating_sub(metadata);
                retire(&path);
                state.items.remove(&identity);
            }
        }
        for (_, path, size) in state.logs(&self.logs) {
            let known = path
                .file_stem()
                .and_then(|stem| stem.to_str())
                .is_some_and(|stem| state.items.contains_key(stem));
            if !known && old(&path) {
                state.used = state.used.saturating_sub(size);
                discard(&path);
            }
        }
        for path in std::fs::read_dir(&self.logs)
            .into_iter()
            .flatten()
            .flatten()
        {
            let path = path.path();
            if path.extension().is_some_and(|kind| kind == "gone") && old(&path) {
                let _ = std::fs::remove_file(path);
            }
        }
    }

    /// End every job; used when the workload is replaced or its target is revoked.
    pub(crate) fn shutdown(&self) {
        let identities = self
            .state()
            .items
            .iter_mut()
            .filter_map(|(identity, item)| (!item.finished()).then(|| identity.clone()))
            .collect::<Vec<_>>();
        // At once: a job that stays takes its whole time.
        std::thread::scope(|scope| {
            for identity in &identities {
                scope.spawn(move || self.stop(identity));
            }
        });
    }
}

fn append(state: &Mutex<State>, logs: &Path, identity: &str, data: &[u8]) {
    let mut state = state.lock().expect("job state");
    let available = state.room(logs, data.len() as u64, Some(identity)) as usize;
    let Some(item) = state.items.get_mut(identity) else {
        return;
    };
    item.total += data.len() as u64;
    let kept = if data.len() > available {
        let kept = &data[data.len() - available..];
        item.base = item.total - kept.len() as u64;
        kept
    } else {
        data
    };
    if let Ok(mut log) = std::fs::OpenOptions::new().append(true).open(&item.path) {
        let _ = log.write_all(kept);
    }
    item.stored += kept.len() as u64;
    let stored = kept.len() as u64;
    state.used += stored;
}

#[cfg(test)]
mod tests {
    use super::*;
    use base64::Engine;
    use std::{
        os::unix::process::CommandExt,
        process::{Command, Stdio},
    };

    fn jobs(root: &Path, budget: u64) -> Jobs {
        let project = root.join("working");
        std::fs::create_dir_all(&project).expect("project");
        let launch: Launch = Box::new(|command, cwd, environment| {
            let (reader, writer) = std::io::pipe()?;
            let mut child = Command::new("sh")
                .args(["-c", command])
                .current_dir(cwd)
                .env_clear()
                .envs(environment.iter().map(|(name, value)| (name, value)))
                .stdin(Stdio::null())
                .stdout(writer.try_clone()?)
                .stderr(writer)
                .process_group(0)
                .spawn()?;
            // The pump reads the one pipe the child writes both streams to.
            child.stdout = Some(std::process::ChildStdout::from(std::os::fd::OwnedFd::from(
                reader,
            )));
            Ok(child)
        });
        Jobs::new(
            &project,
            "build",
            &root.join("jobs/build"),
            budget,
            json!({"ports":{"PORT":18301},"connect":[]}),
            launch,
        )
        .expect("jobs")
    }

    fn finished(jobs: &Jobs, identity: &str) -> Value {
        for _ in 0..500 {
            let value = jobs.status(identity, 0, false).expect("status");
            if value["exit_code"].is_number() && value["more"] == false {
                return value;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        panic!("job did not finish");
    }

    fn text(value: &Value) -> String {
        String::from_utf8(
            base64::engine::general_purpose::STANDARD
                .decode(value["output"].as_str().expect("output"))
                .expect("base64"),
        )
        .expect("text")
    }

    #[test]
    fn jobs_run_in_the_project_keep_output_and_survive_a_restart() {
        let root = tempfile::tempdir().expect("root");
        let first = jobs(root.path(), 1 << 20);
        let identity = first
            .start(
                "echo out; echo err >&2; echo $PORT; exit 3",
                &root.path().join("working"),
                Some("Probe"),
            )
            .expect("start");
        let value = finished(&first, &identity);
        assert_eq!(value["exit_code"], 3);
        assert_eq!(text(&value), "out\nerr\n18301\n");
        assert_eq!(first.listing()["items"][0]["command"], "Probe");
        assert!(matches!(
            first.start("true", root.path(), None),
            Err(Failure::Value(_))
        ));
        assert!(matches!(
            first.status("0".repeat(32).as_str(), 0, true),
            Err(Failure::Http(410, _))
        ));
        // A later runtime process knows the job only by its record: interrupted, exit 125, output kept.
        let second = jobs(root.path(), 1 << 20);
        let value = second.status(&identity, 4, false).expect("recorded");
        assert_eq!(
            (value["exit_code"].as_i64(), text(&value).as_str()),
            (Some(125), "err\n18301\n")
        );
        assert!(!second.active());
    }

    #[test]
    fn listings_stay_in_start_order_also_after_a_restart() {
        let root = tempfile::tempdir().expect("root");
        let first = jobs(root.path(), 1 << 20);
        let work = root.path().join("working");
        let started: Vec<String> = (0..6)
            .map(|n| {
                first
                    .start(&format!("exit {n}"), &work, None)
                    .expect("start")
            })
            .collect();
        for identity in &started {
            finished(&first, identity);
        }
        let ids = |listing: Value| -> Vec<String> {
            listing["items"]
                .as_array()
                .unwrap()
                .iter()
                .map(|i| i["id"].as_str().unwrap().to_owned())
                .collect()
        };
        assert_eq!(ids(first.listing()), started);
        // A later process orders restored jobs by the age of their records.
        let base = std::time::SystemTime::now() - std::time::Duration::from_secs(600);
        for (n, identity) in started.iter().enumerate() {
            let record = std::fs::File::options()
                .write(true)
                .open(first.logs.join(format!("{identity}.job.json")))
                .expect("record");
            record
                .set_modified(base + std::time::Duration::from_secs(n as u64))
                .expect("mtime");
        }
        assert_eq!(ids(jobs(root.path(), 1 << 20).listing()), started);
    }

    #[test]
    fn output_budget_drops_the_oldest_bytes_and_stop_ends_the_group() {
        let root = tempfile::tempdir().expect("root");
        let jobs = jobs(root.path(), 65536 + 4096);
        let identity = jobs
            .start(
                "head -c 200000 /dev/zero | tr '\\0' x; echo; echo end",
                &root.path().join("working"),
                None,
            )
            .expect("start");
        let value = finished(&jobs, &identity);
        assert!(value["skipped"].as_u64().expect("skipped") > 100000);
        let total = value["skipped"].as_u64().expect("skipped") + text(&value).len() as u64;
        let mut tail = value;
        while tail["more"] == true {
            tail = jobs
                .status(&identity, tail["offset"].as_u64().expect("offset"), false)
                .expect("next");
        }
        assert!(text(&tail).ends_with("end\n") && total <= 200005);

        let sleeper = jobs
            // A leader that ends its children on TERM, as the job leaders do.
            .start(
                "trap 'trap - TERM; kill 0' TERM; sleep 60 & wait",
                &root.path().join("working"),
                None,
            )
            .expect("sleep");
        assert!(jobs.active());
        let started = Instant::now();
        jobs.stop(&sleeper).expect("stop");
        assert!(started.elapsed() < Duration::from_secs(4) && !jobs.active());
        jobs.prune(f64::MAX);
        assert!(!jobs.known(&sleeper) && !jobs.known(&identity));
    }
}
