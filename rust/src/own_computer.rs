//! Lumen's computers (docs/lumen-agent/zielbild.md, point 8). The tools `lumen_computer_*` reach two
//! places: without `computer` the one on the Server, a shell behind the kernel boundary of `isolate` with
//! one folder per conversation that stays for follow-ups and wakes; with `computer` (a device id) the
//! person's own paired desktop, her normal session, through `mcp_desktop` (`paired`, below).
//!
//! `lumen-backend code-runtime` serves it beside the project runtime on `127.0.0.1:8034`, behind the same
//! private capability; the tools `lumen_computer_*` reach it from a run, and `lumen_files_transfer` brings and
//! fetches files of the folder (`take`, `put`; `computer_files`). Processes and their kept output
//! are the project runtime's `Jobs`. A folder is `LUMEN_CODE_ROOT/.computer/<person>/<conversation>/`:
//! `box/` is the only place a command may write (its working folder, HOME and TMPDIR), `jobs/` beside it
//! keeps output and exit codes out of its reach.
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
    coderun::{
        Failure, Outcome, evidence,
        workload::{Jobs, Launch},
    },
    computer_files,
    mcp_desktop::Silence,
};
use axum::{Json, Router, extract::State, http::HeaderMap, http::StatusCode, routing::post};
use base64::{Engine as _, engine::general_purpose::STANDARD};
use rustix::{
    fs::{Mode, OFlags, mkdirat, openat},
    process::{Pid, Signal, WaitOptions, kill_process, waitpid},
};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    io::Write,
    os::{
        fd::OwnedFd,
        unix::{fs::DirBuilderExt, process::CommandExt},
    },
    path::{Path, PathBuf},
    process::{ChildStdout, Command, Stdio},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};
use uuid::Uuid;

const PORT: u16 = 8034;
/// The output one answer carries, in bytes; the rest is read from `offset` on. Small enough that a tool
/// answer shows it whole (`tool_dispatch::RESULT_LIMIT`).
const WINDOW: u64 = 12_000;
/// The longest one call waits for a command, in seconds; below the deadlines of a tool call.
const WAIT: u64 = 150;
/// How many commands of a folder the list names, the newest last.
const LISTED: usize = 30;
const MARK: &str = "LUMEN_COMPUTER_JOB";
/// What a command reads beside the sandbox's usual paths: static system files that tools expect.
const READ_ONLY: [&str; 7] = [
    "/etc/passwd",
    "/etc/group",
    // pip reads it for its user agent and fails where it may not.
    "/etc/debian_version",
    "/etc/services",
    "/etc/protocols",
    "/etc/mime.types",
    "/dev/zero",
];
// An answer shows whole, and a waiting call ends below the 180 seconds a tool call of a run may take.
const _: () = assert!(WINDOW < crate::tool_dispatch::RESULT_LIMIT as u64 && WAIT + 25 < 180);

// ---- the service, inside the code runtime ----

/// What the next start of a folder's `Jobs` is for; the launcher reads it and notes the process group.
struct Next {
    mark: String,
    network: bool,
    group: Option<Pid>,
}

struct Desk {
    jobs: Jobs,
    folder: PathBuf,
    logs: PathBuf,
    port: u16,
    next: Arc<Mutex<Option<Next>>>,
}

/// A started command of which a process may still run.
#[derive(Clone)]
struct Run {
    desk: Arc<Desk>,
    group: Pid,
    mark: String,
    task: Uuid,
    /// Processes seen running, by id and start time: also those that left the group are reaped later.
    seen: Arc<Mutex<HashSet<(Pid, u64)>>>,
}

#[derive(Default)]
struct Held {
    desks: HashMap<(Uuid, Uuid), Arc<Desk>>,
    /// By job id.
    runs: HashMap<String, Run>,
    /// Tasks the person cancelled: their commands end, also one that arrives only afterwards.
    cancelled: HashSet<Uuid>,
}

struct Computer {
    root: PathBuf,
    token: String,
    held: Mutex<Held>,
    stopping: AtomicBool,
}

/// The shell of one command: `/bin/bash` behind the kernel boundary. It reads the folder's own
/// `~/.profile`, not the system's `/etc/profile` (closed, and it would replace PATH). It may write only
/// its folder, listen and connect on its own port and reach HTTPS and DNS; without `network` it has no
/// socket at all. The command comes on standard input, so its length meets no argument limit.
fn launcher(next: Arc<Mutex<Option<Next>>>) -> Launch {
    Box::new(move |command, folder, environment| {
        let mut slot = next.lock().expect("next command");
        let next = slot
            .as_mut()
            .ok_or_else(|| Failure::value("No command is starting"))?;
        let port = environment
            .iter()
            .find(|(name, _)| name == "PORT")
            .and_then(|(_, port)| port.parse::<u16>().ok())
            .ok_or_else(|| Failure::value("Folder port is missing"))?;
        let home = folder
            .to_str()
            .ok_or_else(|| Failure::value("Folder name is not text"))?;
        let spec = json!({
            "root": home,
            "binary": "/bin/bash",
            "argv": ["bash", "-c", "if [ -f ~/.profile ]; then . ~/.profile; fi; eval -- \"$(cat)\""],
            "chdir": true,
            "env": {
                "PATH": format!("{home}/.local/bin:/usr/local/bin:/usr/bin:/bin"),
                "HOME": home,
                "TMPDIR": home,
                "PORT": port.to_string(),
                "LANG": "C.UTF-8",
                "GIT_AUTHOR_NAME": "Lumen",
                "GIT_COMMITTER_NAME": "Lumen",
                "EMAIL": "lumen@localhost",
                "npm_config_prefix": format!("{home}/.local"),
                MARK: next.mark,
            },
            "scope": {
                "network": next.network,
                "port": port,
                "tool_port": next.network.then_some(port),
                "native_pipes": true,
                "metadata": true,
                "read_only": READ_ONLY,
            },
        });
        let (reader, writer) = std::io::pipe()?;
        let mut child = Command::new(std::env::current_exe()?)
            .args(lumen_isolate::arguments(&spec))
            .current_dir(folder)
            .env_clear()
            .stdin(Stdio::piped())
            .stdout(writer.try_clone()?)
            .stderr(writer)
            .process_group(0)
            .spawn()?;
        if let Some(mut input) = child.stdin.take() {
            let command = command.to_owned();
            std::thread::spawn(move || input.write_all(command.as_bytes()));
        }
        // The job's pump reads the one pipe both streams are written to.
        child.stdout = Some(ChildStdout::from(OwnedFd::from(reader)));
        next.group = Some(Pid::from_child(&child));
        Ok(child)
    })
}

impl Run {
    /// The running processes of one command: its process group and whatever carries its mark, also what
    /// left the group. Ended orphans that were handed to this service (it is the first process of its
    /// container) are reaped on the way.
    fn processes(&self) -> Vec<Pid> {
        let mark = format!("{MARK}={}", self.mark);
        let own = std::process::id() as i32;
        let leader = self.group.as_raw_nonzero().get();
        let mut found = Vec::new();
        let mut seen = self.seen.lock().expect("seen processes");
        for entry in std::fs::read_dir("/proc").into_iter().flatten().flatten() {
            let Some(pid) = entry
                .file_name()
                .to_str()
                .and_then(|name| name.parse::<i32>().ok())
                .and_then(Pid::from_raw)
            else {
                continue;
            };
            let Ok(stat) = std::fs::read_to_string(entry.path().join("stat")) else {
                continue;
            };
            // `pid (name) state ppid pgrp … starttime`; the name may hold anything, so read after its end.
            let mut fields = stat
                .rsplit_once(')')
                .map_or("", |(_, rest)| rest)
                .split_ascii_whitespace();
            let state = fields.next().unwrap_or_default();
            let parent = fields.next().and_then(|field| field.parse::<i32>().ok());
            let grouped = fields.next().and_then(|field| field.parse::<i32>().ok()) == Some(leader);
            let born = fields.nth(16).and_then(|field| field.parse::<u64>().ok());
            let process = (pid, born.unwrap_or_default());
            if state == "Z" {
                // The leader belongs to `Jobs`, which reaps it for its exit code.
                if (grouped || seen.contains(&process)) && parent == Some(own) && pid != self.group
                {
                    let _ = waitpid(Some(pid), WaitOptions::NOHANG);
                }
                continue;
            }
            if grouped
                || std::fs::read(entry.path().join("environ"))
                    .is_ok_and(|all| all.split(|b| *b == 0).any(|one| one == mark.as_bytes()))
            {
                seen.insert(process);
                found.push(pid);
            }
        }
        found
    }

    /// End every process of the command: TERM, and KILL for what is still there after five seconds.
    fn end(&self) {
        let started = Instant::now();
        let mut told = false;
        loop {
            let left = self.processes();
            if left.is_empty() || started.elapsed() > Duration::from_secs(8) {
                return;
            }
            let hard = started.elapsed() > Duration::from_secs(5);
            if !told || hard {
                for pid in left {
                    let _ = kill_process(pid, if hard { Signal::KILL } else { Signal::TERM });
                }
                told = true;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}

/// A job's state and its output from `offset` on, at most 64 KiB.
fn read(desk: &Desk, identity: &str, offset: u64) -> Outcome<(Value, Vec<u8>)> {
    let value = desk.jobs.status(identity, offset, false)?;
    let data = STANDARD
        .decode(value["output"].as_str().unwrap_or_default())
        .map_err(|_| Failure::value("Unreadable command output"))?;
    Ok((value, data))
}

/// How many bytes the command has written so far, those the output budget dropped included.
fn written(desk: &Desk, identity: &str) -> Outcome<u64> {
    let (first, _) = read(desk, identity, 0)?;
    let kept = std::fs::metadata(desk.logs.join(format!("{identity}.log")))?.len();
    Ok(first["skipped"].as_u64().unwrap_or(0) + kept)
}

const OUTSIDE: &str =
    "Auf Lumens Rechner liegen Dateien nur im Ordner dieses Gesprächs: Nenne den Pfad darin.";

/// Where a path leads inside the folder: the open directory that holds the file, the file's name and its full
/// path. Opened step by step without following a link: a command may have left links that point out of the
/// folder, and this service stands outside the sandbox. `given` is the name of a new file where the path names a
/// folder (nothing, a closing slash, or an existing one); only then are missing folders made.
fn beneath(
    root: &Path,
    path: &str,
    given: Option<&str>,
) -> Result<(OwnedFd, String, String), &'static str> {
    let rest = match path.strip_prefix(&*root.to_string_lossy()) {
        Some(rest) if rest.is_empty() || rest.starts_with('/') => rest.trim_start_matches('/'),
        _ if path.starts_with('/') => return Err(OUTSIDE),
        _ if path == "~" => "",
        _ => path.strip_prefix("~/").unwrap_or(path),
    };
    let mut parts: Vec<&str> = rest
        .split('/')
        .filter(|part| !part.is_empty() && *part != ".")
        .collect();
    if parts.contains(&"..") {
        return Err(OUTSIDE);
    }
    let mut name = if rest.ends_with('/') {
        None
    } else {
        parts.pop()
    };
    let flags = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    let mut folder =
        rustix::fs::open(root, flags, Mode::empty()).map_err(|_| computer_files::MISSING)?;
    for part in &parts {
        if given.is_some() {
            // Already there is as good; anything else shows when it is opened.
            let _ = mkdirat(&folder, *part, Mode::from_raw_mode(0o700));
        }
        folder =
            openat(&folder, *part, flags, Mode::empty()).map_err(|_| computer_files::MISSING)?;
    }
    if given.is_some()
        && let Some(last) = name
        && let Ok(inner) = openat(&folder, last, flags, Mode::empty())
    {
        (folder, name) = (inner, None);
        parts.push(last);
    }
    let name = name
        .or(given)
        .filter(|name| !matches!(*name, "" | "." | "..") && !name.contains('/'))
        .ok_or(computer_files::MISSING)?;
    parts.push(name);
    let full = root.join(parts.join("/")).to_string_lossy().into_owned();
    Ok((folder, name.to_owned(), full))
}

/// `take` and `put` in a folder of this computer.
fn piece(root: &Path, operation: &str, body: &Value) -> Result<Value, &'static str> {
    let text = |name: &str| body[name].as_str().unwrap_or_default();
    let offset = body["offset"].as_u64().unwrap_or(0);
    if operation == "take" {
        let (folder, name, _) = beneath(root, text("path"), None)?;
        return computer_files::take(&folder, &name, offset);
    }
    let (folder, name, full) = beneath(root, text("path"), Some(text("name")))?;
    let data = STANDARD
        .decode(text("data"))
        .map_err(|_| computer_files::MISSING)?;
    let size = body["size"].as_u64().unwrap_or(0);
    let sha256 = text("sha256");
    let mut answer = computer_files::put(&folder, &name, text("job"), offset, &data, size, sha256)?;
    answer["path"] = json!(full);
    Ok(answer)
}

fn unknown(failure: Failure) -> Failure {
    match failure {
        Failure::Http(410, _) => {
            Failure::http(404, "Diesen Befehl kennt der Rechner nicht (mehr).")
        }
        other => other,
    }
}

impl Computer {
    fn held(&self) -> std::sync::MutexGuard<'_, Held> {
        self.held.lock().expect("computer state")
    }

    /// The folder of a conversation; made only where `make` says so.
    fn desk(&self, owner: Uuid, conversation: Uuid, make: bool) -> Outcome<Option<Arc<Desk>>> {
        let mut held = self.held();
        if let Some(desk) = held.desks.get(&(owner, conversation)) {
            return Ok(Some(desk.clone()));
        }
        let base = self
            .root
            .join(owner.to_string())
            .join(conversation.to_string());
        if !make && !base.exists() {
            return Ok(None);
        }
        let (folder, logs) = (base.join("box"), base.join("jobs"));
        for path in [&folder, &logs] {
            std::fs::DirBuilder::new()
                .recursive(true)
                .mode(0o700)
                .create(path)?;
        }
        let folder = std::fs::canonicalize(folder)?;
        let port = loop {
            let port = std::net::TcpListener::bind(("127.0.0.1", 0))?
                .local_addr()?
                .port();
            if held.desks.values().all(|desk| desk.port != port) {
                break port;
            }
        };
        let budget = std::env::var("LUMEN_CODE_LOG_BYTES")
            .ok()
            .and_then(|bytes| bytes.parse().ok())
            .unwrap_or(16777216);
        let next = Arc::new(Mutex::new(None));
        let jobs = Jobs::new(
            &folder,
            "computer",
            &logs,
            budget,
            json!({"ports":{"PORT":port},"connect":[]}),
            launcher(next.clone()),
        )?;
        let desk = Arc::new(Desk {
            jobs,
            folder,
            logs,
            port,
            next,
        });
        held.desks.insert((owner, conversation), desk.clone());
        Ok(Some(desk))
    }

    fn start(
        self: &Arc<Self>,
        desk: &Arc<Desk>,
        task: Uuid,
        command: &str,
        network: bool,
    ) -> Outcome<String> {
        // Held across the start: a cancel either comes first or finds the run.
        let mut held = self.held();
        if held.cancelled.contains(&task) || self.stopping.load(Ordering::SeqCst) {
            return Err(Failure::http(
                409,
                "Der Auftrag wurde beendet. Nichts wurde gestartet.",
            ));
        }
        let mark = Uuid::new_v4().simple().to_string();
        *desk.next.lock().expect("next command") = Some(Next {
            mark: mark.clone(),
            network,
            group: None,
        });
        let identity = desk.jobs.start(command, &desk.folder, None)?;
        let group = desk
            .next
            .lock()
            .expect("next command")
            .take()
            .and_then(|next| next.group)
            .ok_or_else(|| Failure::value("The command did not start"))?;
        let run = Run {
            desk: desk.clone(),
            group,
            mark,
            task,
            seen: Arc::default(),
        };
        held.runs.insert(identity.clone(), run.clone());
        let (computer, job) = (self.clone(), identity.clone());
        std::thread::spawn(move || computer.watch(&job, &run));
        Ok(identity)
    }

    /// Keep the shell's exit code beside its output, so that it outlives a restart, and forget the run
    /// once none of its processes is left.
    fn watch(&self, identity: &str, run: &Run) {
        let mut ended = false;
        loop {
            if !ended {
                match run.desk.jobs.status(identity, 0, true) {
                    Ok(value) => {
                        if let Some(code) = value["exit_code"].as_i64() {
                            ended = true;
                            // What the stopping service ends itself reads as interrupted afterwards.
                            if !self.stopping.load(Ordering::SeqCst) {
                                let receipt =
                                    run.desk.logs.join(format!("{identity}.receipt.json"));
                                if evidence::save(
                                    &receipt,
                                    &json!({"state":"complete","exit_code":code}),
                                )
                                .is_err()
                                {
                                    eprintln!("lumen-backend computer: exit code not saved");
                                }
                            }
                        }
                    }
                    Err(_) => ended = true,
                }
            }
            if ended && run.processes().is_empty() {
                // What ended last is handed to this service only now.
                std::thread::sleep(Duration::from_millis(500));
                run.processes();
                self.held().runs.remove(identity);
                return;
            }
            std::thread::sleep(Duration::from_millis(if ended { 500 } else { 50 }));
        }
    }

    fn running(&self, identity: &str) -> Option<Run> {
        self.held().runs.get(identity).cloned()
    }

    /// A command's state and output, after waiting up to `wait` seconds for its end. Without `offset`
    /// the answer shows the end of the output.
    fn status(
        &self,
        desk: &Desk,
        identity: &str,
        offset: Option<u64>,
        wait: u64,
    ) -> Outcome<Value> {
        let deadline = Instant::now() + Duration::from_secs(wait.min(WAIT));
        loop {
            let total = written(desk, identity).map_err(unknown)?;
            let (value, _) = read(desk, identity, total).map_err(unknown)?;
            // Ended: the shell has its exit code, and either its output is complete or what it left
            // running still holds the output open.
            if !value["exit_code"].is_null()
                && (value["more"] == false
                    || self
                        .running(identity)
                        .is_some_and(|run| !run.processes().is_empty()))
                || Instant::now() >= deadline
            {
                break;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let running = self
            .running(identity)
            .is_some_and(|run| !run.processes().is_empty());
        let total = written(desk, identity)?;
        let from = offset.map_or(total.saturating_sub(WINDOW), |offset| offset.min(total));
        let (value, data) = read(desk, identity, from)?;
        let start = value["offset"].as_u64().unwrap_or(0) - data.len() as u64;
        // Neither end of the shown part splits a character.
        let continued = |byte: &u8| byte & 0xC0 == 0x80;
        let first = if start > 0 {
            data.iter()
                .take(3)
                .take_while(|byte| continued(byte))
                .count()
        } else {
            0
        };
        let mut last = data.len().min(WINDOW as usize);
        while last < data.len() && last > first && continued(&data[last]) {
            last -= 1;
        }
        let next = start + last as u64;
        let mut answer = json!({
            "id":identity,
            "exit_code":value["exit_code"],
            "running":running,
            "output":String::from_utf8_lossy(&data[first..last]),
            "offset":next,
            "more":next < total,
        });
        if offset.is_none() && start > 0 || value["skipped"].as_u64() > Some(0) {
            answer["earlier_bytes_not_shown"] = json!(start);
        }
        if value["evidence"]["state"] == "interrupted" {
            answer["interrupted"] = json!(
                "Der Rechner wurde neu gestartet, bevor der Befehl endete. Nichts wird von selbst neu gestartet."
            );
        }
        Ok(answer)
    }

    fn list(&self, desk: Option<&Desk>) -> Value {
        let items = desk.map_or_else(Vec::new, |desk| {
            desk.jobs.listing()["items"]
                .as_array()
                .cloned()
                .unwrap_or_default()
        });
        let older = items.len().saturating_sub(LISTED);
        let shown = items
            .iter()
            .skip(older)
            .map(|item| {
                let identity = item["id"].as_str().unwrap_or_default();
                let command = item["command"].as_str().unwrap_or_default();
                json!({
                    "id":identity,
                    "command":command.chars().take(200).collect::<String>(),
                    "exit_code":item["exit_code"],
                    "running":self.running(identity).is_some_and(|run| !run.processes().is_empty()),
                })
            })
            .collect::<Vec<_>>();
        json!({"processes":shown,"older_not_shown":older})
    }

    fn stop(&self, desk: &Desk, identity: &str) -> Outcome<Value> {
        let state = desk.jobs.status(identity, 0, true).map_err(unknown)?;
        let mut left = false;
        if let Some(run) = self.running(identity) {
            run.end();
            left = !run.processes().is_empty();
        }
        let code = desk
            .jobs
            .status(identity, 0, true)
            .map_or(state["exit_code"].clone(), |value| {
                value["exit_code"].clone()
            });
        Ok(json!({"id":identity,"stopped":!left,"exit_code":code}))
    }

    /// End what a cancelled task started. Answers at once; the processes end in the background.
    fn cancel(&self, task: Uuid) -> usize {
        let runs = {
            let mut held = self.held();
            held.cancelled.insert(task);
            held.runs
                .values()
                .filter(|run| run.task == task)
                .cloned()
                .collect::<Vec<_>>()
        };
        let found = runs.len();
        for run in runs {
            std::thread::spawn(move || run.end());
        }
        found
    }

    fn shutdown(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        let runs = self.held().runs.values().cloned().collect::<Vec<_>>();
        std::thread::scope(|scope| {
            for run in &runs {
                scope.spawn(|| run.end());
            }
        });
    }

    /// One request of the worker.
    fn answer(self: &Arc<Self>, operation: &str, body: &Value) -> Outcome<Value> {
        let identity = |name: &str| {
            body[name]
                .as_str()
                .and_then(|text| Uuid::parse_str(text).ok())
                .ok_or_else(|| Failure::value("Missing request field"))
        };
        if operation == "cancel" {
            return Ok(json!({"commands":self.cancel(identity("task")?)}));
        }
        let (owner, conversation) = (identity("owner")?, identity("conversation")?);
        let wait = body["wait"].as_u64();
        let job = body["id"].as_str().unwrap_or_default();
        match operation {
            "run" => {
                let command = body["command"]
                    .as_str()
                    .ok_or_else(|| Failure::value("Missing request field"))?;
                let desk = self
                    .desk(owner, conversation, true)?
                    .ok_or_else(|| Failure::value("Folder is missing"))?;
                let job = self.start(&desk, identity("task")?, command, body["network"] == true)?;
                let mut answer = self.status(&desk, &job, None, wait.unwrap_or(30))?;
                answer["port"] = json!(desk.port);
                Ok(answer)
            }
            "status" => {
                let desk = self.desk(owner, conversation, false)?;
                match desk {
                    desk if job.is_empty() => Ok(self.list(desk.as_deref())),
                    Some(desk) => {
                        self.status(&desk, job, body["offset"].as_u64(), wait.unwrap_or(0))
                    }
                    None => Err(unknown(Failure::http(410, ""))),
                }
            }
            "stop" => {
                let desk = self
                    .desk(owner, conversation, false)?
                    .ok_or_else(|| unknown(Failure::http(410, "")))?;
                self.stop(&desk, job)
            }
            "take" | "put" => {
                let desk = self
                    .desk(owner, conversation, operation == "put")?
                    .ok_or_else(|| Failure::http(404, computer_files::MISSING))?;
                piece(&desk.folder, operation, body).map_err(|why| Failure::http(409, why))
            }
            _ => Err(Failure::http(404, "Unbekannte Rechnerfunktion.")),
        }
    }
}

async fn route(
    State(computer): State<Arc<Computer>>,
    axum::extract::Path(operation): axum::extract::Path<String>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> (StatusCode, Json<Value>) {
    let expected = format!("Bearer {}", computer.token);
    let given = headers
        .get("authorization")
        .map(|value| value.as_bytes())
        .unwrap_or_default();
    if !bool::from(subtle::ConstantTimeEq::ct_eq(given, expected.as_bytes())) {
        return (
            StatusCode::FORBIDDEN,
            Json(json!({"detail":"Rechner nicht freigegeben."})),
        );
    }
    let name = operation.clone();
    match tokio::task::spawn_blocking(move || computer.answer(&name, &body)).await {
        Ok(Ok(value)) => (StatusCode::OK, Json(value)),
        Ok(Err(failure)) => {
            // Internal reasons stay out of the reply but not out of the log; no commands are logged.
            match &failure {
                Failure::Value(detail) => {
                    eprintln!("lumen-backend computer: {operation}: {detail}")
                }
                Failure::Io(error) => eprintln!("lumen-backend computer: {operation}: {error}"),
                _ => {}
            }
            let (status, detail) = failure.response();
            (
                StatusCode::from_u16(status).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR),
                Json(json!({"detail":detail})),
            )
        }
        Err(_) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"detail":"Der Rechner hat den Aufruf abgebrochen."})),
        ),
    }
}

/// The loopback port: 8034. A runtime that was moved to another port (tests run several side by side)
/// moves its computer too: to `LUMEN_COMPUTER_PORT`, or else to a free one.
fn port() -> u16 {
    match std::env::var("LUMEN_COMPUTER_PORT") {
        Ok(port) => port.parse().unwrap_or(PORT),
        Err(_) if std::env::var_os("LUMEN_CODE_RUNTIME_PORT").is_some() => 0,
        Err(_) => PORT,
    }
}

/// Serve the computer inside `lumen-backend code-runtime` until SIGTERM, then end what still runs.
pub async fn serve() -> Result<(), Box<dyn std::error::Error>> {
    let root =
        Path::new(&std::env::var_os("LUMEN_CODE_ROOT").ok_or("LUMEN_CODE_ROOT is required")?)
            .join(".computer");
    let computer = Arc::new(Computer {
        root,
        token: crate::code_preview::runtime_token(),
        held: Mutex::default(),
        stopping: AtomicBool::new(false),
    });
    if computer.token.len() < 32 {
        return Err("A private runtime token is required".into());
    }
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", port())).await?;
    let mut terminate = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let router = Router::new()
        .route("/{operation}", post(route))
        .with_state(computer.clone());
    tokio::select! {
        served = axum::serve(listener, router) => served?,
        _ = terminate.recv() => {}
    }
    tokio::task::spawn_blocking(move || computer.shutdown()).await?;
    Ok(())
}

// ---- the tools, inside the worker ----

/// The person's own computer a call names; without one it means Lumen's computer on the Server.
pub(crate) fn elsewhere(arguments: &Value) -> Option<&str> {
    arguments["computer"].as_str().filter(|id| !id.is_empty())
}

const NOT_HERE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Am Rechner der Person arbeitest du in ihrem eigenen Gespräch, dem sie zuschaut, und in ihren eigenen Routinen und Weckern. Nicht in Teilaufträgen, in geteilten Gesprächen, in Code- und Projekt-Automationen und nicht, wo ein Programm in ihrem Namen einen Auftrag begonnen hat. Nichts wurde ausgeführt.",
);
pub(crate) const NO_RIGHT: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dem Gerät, von dem dieses Gespräch kommt, fehlt das Recht „Geräte steuern“ für einen anderen Rechner. Nichts wurde ausgeführt.",
);
pub(crate) const UNKNOWN_COMPUTER: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diesen Rechner hat die Person nicht. Die Kennung eines ihrer Rechner nennt lumen_devices_list. Nichts wurde ausgeführt.",
);
const ABSENT: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Dieser Rechner ist gerade nicht verfügbar: Er ist aus oder nicht verbunden, „Lumen darf diesen Rechner benutzen“ ist dort ausgeschaltet, oder Lumen dort ist dafür zu alt. Es wurde nichts an ihn gesendet. Soll es erledigt werden, sobald er wieder da ist: lumen_wake mit on computer.back und computer.",
);
const SILENT: &str = "Die Antwort vom Rechner fehlt, der Ausgang ist unklar. Wiederhole nichts blind: Sieh mit lumen_computer_status (computer und id) nach, ob der Befehl läuft oder geendet hat.";

/// The receipt of a task's tool call, which also names what it starts on a computer.
pub(crate) fn receipt(proof: &[u8]) -> Result<Uuid, ApiError> {
    serde_json::from_slice::<Value>(proof)
        .ok()
        .and_then(|proof| Uuid::parse_str(proof["call"].as_str()?).ok())
        .ok_or_else(invalid)
}

/// Whether the person watches this run, whether the run is hers to act for her with (her own conversation while she
/// watches, her own routines and wakes otherwise, never a subtask or for a member), and its conversation. The one
/// rule for what a run does for her without a watcher: her computer (`admit`) and new files and folders in her Drive
/// (`acts::offered`).
pub(crate) async fn her_run(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<(bool, bool, Uuid), ApiError> {
    let user = tx.session.id;
    // A shared project conversation was refused before (`ToolCall::workflow`); a subtask is never watched
    // (`task_create::part`). Without a watcher the run is one of a routine or wake that is hers alone, no subtask,
    // no Code or project automation, in a conversation where no program began a turn in her name: a program may
    // have Lumen set a wake, and the token it holds is no word of hers. What she asked while her desktop's
    // confirmation was over looks like that only until she confirms it again (`confirmed_desktops`).
    let confirmed = crate::task_create::confirmed_desktops(tx).await?;
    let sql = format!(
        "SELECT t.watched,t.actor_id=$2 AND coalesce(t.initiator_id,t.actor_id)=t.actor_id AND CASE WHEN t.watched THEN t.routine_id IS NULL
           ELSE NOT lumen_awaited(t)
             AND EXISTS(SELECT 1 FROM routines r WHERE r.id=t.routine_id AND r.user_id=$2 AND r.project_item_id IS NULL AND r.code_plan='{{}}'::jsonb AND {hers})
             AND NOT EXISTS(SELECT 1 FROM tasks u WHERE u.id IN (SELECT lumen_family(t.id)) AND u.asked AND NOT u.watched AND NOT coalesce(u.device_confirmation_expired AND u.tool_device_id=ANY($3),false))
           END,t.conversation_id FROM tasks t WHERE t.id=$1",
        hers = crate::outflow::hers("r.data_owner"),
    );
    Ok(sqlx::query_as(sqlx::AssertSqlSafe(sql))
        .bind(task)
        .bind(user)
        .bind(confirmed)
        .fetch_one(tx.connection())
        .await?)
}

/// Whether this call may reach her computer `computer`: a run of hers (`her_run`); the device it comes from may name
/// that computer; and it is hers. Where nobody watches, the run read what is not hers and the call `asks`, her one yes
/// for the run: while it is missing, the inner error, which the caller returns after committing the recorded request.
/// Otherwise the conversation of the run.
pub(crate) async fn admit(
    call: &mut ToolCall,
    receipt: Uuid,
    computer: Uuid,
    asks: bool,
) -> Result<Result<Uuid, ApiError>, ApiError> {
    let task = call.task_id().ok_or_else(invalid)?;
    let (watched, own, conversation) = her_run(&mut call.request, task).await?;
    if !own {
        return Err(NOT_HERE);
    }
    // A phone, or a desktop that means another one, needs the device-control right: the one rule for every
    // tool that names a device.
    crate::ops_tools::target(call, computer).map_err(|_| NO_RIGHT)?;
    let Some(name) = crate::mcp_desktop::desktops(&mut call.request)
        .await?
        .remove(&computer)
    else {
        return Err(UNKNOWN_COMPUTER);
    };
    // Nobody watches and the run read what is not hers: her one yes for this run.
    if !watched
        && asks
        && crate::outflow::foreign_here(&mut call.request, &[task]).await?
        && let Some(refusal) =
            crate::tool_approval::computer(call, receipt, computer, &name).await?
    {
        return Ok(Err(refusal));
    }
    Ok(Ok(conversation))
}

/// The same three tools on the person's own computer (`admit`). The desktop answers; it keeps output and end of
/// each command.
async fn paired(
    database: &Database,
    mut call: ToolCall,
    proof: &[u8],
    computer: Uuid,
) -> Result<Value, ApiError> {
    let user = call.request.session.id;
    let receipt = receipt(proof)?;
    // Only starting asks, for looking and stopping take nothing out of what was read.
    let asks = call.name == "lumen_computer_run";
    let conversation = match admit(&mut call, receipt, computer, asks).await? {
        Ok(conversation) => conversation,
        Err(refusal) => {
            call.finish().await?;
            return Err(refusal);
        }
    };
    let arguments = &call.arguments;
    let wait = |fallback| arguments["wait"].as_u64().unwrap_or(fallback).min(WAIT);
    // The command's name on the computer is the tool call itself: asked twice, it starts once.
    let (job, request) = match call.name.as_str() {
        "lumen_computer_run" => {
            let job = receipt.simple().to_string();
            let request = json!({"op":"run","conversation":conversation,"job":job,
                "command":arguments["command"],"wait":wait(30)});
            (job, request)
        }
        "lumen_computer_status" => {
            let job = arguments["id"].as_str().unwrap_or_default().to_owned();
            let request = json!({"op":"status","conversation":conversation,"job":job,
                "offset":arguments["offset"].as_u64(),"wait":wait(0)});
            (job, request)
        }
        "lumen_computer_stop" => {
            let job = arguments["id"].as_str().unwrap_or_default().to_owned();
            let request = json!({"op":"stop","conversation":conversation,"job":job});
            (job, request)
        }
        _ => return Err(invalid()),
    };
    let deadline = Duration::from_secs(request["wait"].as_u64().unwrap_or(0) + 25);
    let (call, answer) = crate::tool::unlocked(database, call, proof, async {
        Ok(crate::mcp_desktop::ask_computer(user, computer, request, deadline).await)
    })
    .await?;
    call.finish().await?;
    match answer {
        Err(Silence::Absent) => Err(ABSENT),
        Err(Silence::Unclear) => Ok(json!({"id":job,"unclear":SILENT})),
        Ok(answer) => match answer["error"].as_str() {
            Some(error) => Err(crate::api::carried(
                StatusCode::CONFLICT,
                error,
                "Der Rechner hat den Aufruf abgelehnt.",
            )),
            None => Ok(answer),
        },
    }
}

const DOWN: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Lumens Rechner ist gerade nicht erreichbar. Ob ein eben gesendeter Befehl noch gestartet ist, zeigt lumen_computer_status.",
);
const OFFLINE: &str = "Dieser Befehl lief ohne Netz: Der Lauf hat Privates der Person und fremden Inhalt gelesen, und niemand schaut zu.";

/// Where the worker reaches the computer; tests may only point it at another loopback port.
fn base() -> String {
    std::env::var("LUMEN_COMPUTER_URL")
        .ok()
        .filter(|value| value.starts_with("http://127.0.0.1:"))
        .unwrap_or_else(|| format!("http://127.0.0.1:{PORT}"))
}

pub(crate) async fn ask(operation: &str, body: &Value, seconds: u64) -> Result<Value, ApiError> {
    let response = crate::code_preview::runtime_client()
        .post(format!("{}/{operation}", base()))
        .bearer_auth(crate::code_preview::runtime_token())
        .timeout(Duration::from_secs(seconds))
        .header("content-type", "application/json")
        .body(body.to_string())
        .send()
        .await
        .map_err(|_| DOWN)?;
    let status = response.status();
    let raw = response.bytes().await.map_err(|_| DOWN)?;
    let value: Value = serde_json::from_slice(&raw).map_err(|_| DOWN)?;
    if status != StatusCode::OK {
        return Err(crate::api::carried(
            status,
            value["detail"].as_str().unwrap_or(""),
            "Der Befehl auf Lumens Rechner wurde nicht abgeschlossen.",
        ));
    }
    Ok(value)
}

/// Whether a command on Lumen's computer runs no more: it ended, or the computer does not know it any more.
/// A computer that cannot be reached says neither.
pub(crate) async fn ended(owner: Uuid, conversation: Uuid, job: &str) -> bool {
    let body = json!({"owner":owner,"conversation":conversation,"id":job,"wait":0});
    match ask("status", &body, 5).await {
        Ok(answer) => answer["running"] == false,
        Err(error) => error.0 == StatusCode::NOT_FOUND,
    }
}

/// End the commands a task started, after the person cancelled it. A computer that cannot be reached
/// runs none of them any more or ends them with its own restart.
pub(crate) async fn cancelled(user: Uuid, task: Uuid) {
    crate::mcp_desktop::recheck(user);
    if ask("cancel", &json!({ "task": task }), 5).await.is_err() {
        eprintln!("lumen-backend computer: commands of a cancelled task not ended");
    }
}

/// `lumen_computer_run|status|stop`: the shell of this conversation. A run and the subtasks it handed
/// work to share one folder.
pub(crate) async fn tool(
    database: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    call.workflow(database).await?;
    let task = call.task_id().ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Lumens Rechner gibt es nur innerhalb eines Auftrags.",
    ))?;
    if let Some(computer) = elsewhere(&call.arguments) {
        let computer = Uuid::parse_str(computer).map_err(|_| UNKNOWN_COMPUTER)?;
        return paired(database, call, proof, computer).await;
    }
    let conversation: Uuid =
        sqlx::query_scalar("SELECT conversation_id FROM tasks WHERE id=lumen_root($1)")
            .bind(task)
            .fetch_one(call.request.connection())
            .await?;
    let operation = match call.name.as_str() {
        "lumen_computer_run" => "run",
        "lumen_computer_status" => "status",
        "lumen_computer_stop" => "stop",
        _ => return Err(invalid()),
    };
    let mut body = call.arguments.clone();
    // No network once a run nobody watches holds private and foreign content (`acts::exposed`):
    // the command still runs.
    let offline = operation == "run"
        && !call.watched()
        && crate::acts::exposed(&mut call.request, task).await?;
    body["owner"] = json!(call.request.session.id);
    body["conversation"] = json!(conversation);
    body["task"] = json!(task);
    body["network"] = json!(!offline);
    let wait = body["wait"].as_u64().unwrap_or(30).min(WAIT);
    // No task or source lock is held while a command runs.
    let (call, mut answer) =
        crate::tool::unlocked(database, call, proof, ask(operation, &body, wait + 25)).await?;
    call.finish().await?;
    if offline {
        answer["network"] = json!(OFFLINE);
    }
    Ok(answer)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_command_ends_with_its_whole_group_and_what_carries_its_mark() {
        let spawn = |script: &str, mark: &str| {
            Command::new("/bin/sh")
                .args(["-c", script])
                .env(MARK, mark)
                .process_group(0)
                .spawn()
                .expect("child")
        };
        let mark = Uuid::new_v4().simple().to_string();
        // A child in the group, and one that leaves it for a session of its own.
        let mut child = spawn("sleep 30 & setsid sleep 30 & wait", &mark);
        let mut other = spawn("sleep 30", "another");
        let root = tempfile::tempdir().expect("root");
        let desk = Desk {
            jobs: Jobs::new(
                root.path(),
                "computer",
                &root.path().join("jobs"),
                65536,
                json!({}),
                Box::new(|_, _, _| Err(Failure::value("unused"))),
            )
            .expect("jobs"),
            folder: root.path().into(),
            logs: root.path().into(),
            port: 0,
            next: Arc::default(),
        };
        let run = Run {
            desk: Arc::new(desk),
            group: Pid::from_child(&child),
            mark,
            task: Uuid::new_v4(),
            seen: Arc::default(),
        };
        let deadline = Instant::now() + Duration::from_secs(5);
        while run.processes().len() < 3 {
            assert!(Instant::now() < deadline, "{:?}", run.processes());
            std::thread::sleep(Duration::from_millis(10));
        }
        run.end();
        assert!(run.processes().is_empty());
        assert!(child.wait().is_ok() && other.try_wait().expect("other").is_none());
        other.kill().expect("kill");
        other.wait().expect("reap");
    }
}
