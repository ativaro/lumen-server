//! Lumen's computers (Zielbild, point 8). The tools `lumen_computer_*` reach two
//! places: without `computer` the one on the Server, a shell behind the kernel boundary of `isolate` with
//! one folder per conversation that stays for follow-ups and wakes, and one per person that all her runs
//! share; with `computer` (a device id) the person's own paired desktop, her normal session, through
//! `mcp_desktop` (`paired`, below).
//!
//! `lumen-backend code-runtime` serves it beside the project runtime on `127.0.0.1:8034`, behind the same
//! private capability; the tools `lumen_computer_*` reach it from a run, and `lumen_files_transfer` brings and
//! fetches files of the folder (`take`, `put`; `computer_files`). Processes and their kept output
//! are the project runtime's `Jobs`. A folder is `LUMEN_CODE_ROOT/.computer/<person>/<conversation>/`:
//! `box/` is where a command works (its working folder, HOME and TMPDIR), `jobs/` beside it keeps output and
//! exit codes out of its reach. `<person>/keep/` is her folder that stays: `~/.lumen-keep`, a link in the HOME
//! of every command of hers, also in a Code project, and writable like `box/`. No command of another person is
//! granted it. A command may change modes, also of the folders above its own: the service takes back what it
//! needs before each use (`coderun::projects::unlock`). Every command runs below a process of its own (`command`)
//! that keeps what it starts, so that ending it reaches all of it.
//!
//! In a Code conversation the computer is the project folder instead: the same tools reach the project's
//! working copy, and the commands belong to the project's execution broker (`coderun/broker.rs`), which runs
//! them on this computer (`command`, below) or on the SSH machine the project selected.
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
    coderun::{
        Failure, Outcome, evidence,
        projects::{Projects, unlock},
        ssh,
        workload::{Jobs, Launch},
    },
    computer_files,
    mcp_desktop::Silence,
};
use axum::{Json, Router, extract::State, http::HeaderMap, http::StatusCode, routing::post};
use base64::{Engine as _, engine::general_purpose::STANDARD};
use rustix::{
    fs::{Mode, OFlags, mkdirat, openat},
    process::{Pid, Signal, WaitOptions, kill_process, wait},
};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    ffi::OsString,
    io::Write,
    os::{
        fd::OwnedFd,
        unix::{fs::DirBuilderExt, process::CommandExt},
    },
    path::{Path, PathBuf},
    process::{Child, ChildStdout, Command, Stdio},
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
/// Where the folders of conversations and persons lie, under `LUMEN_CODE_ROOT`.
const COMPUTERS: &str = ".computer";
/// The name of the folder that stays in a command's HOME. On another machine it is simply not there, while a
/// variable that is unset there would turn `"$X"/*` into `/*`. Hidden, so that `~/*` does not name it.
const LINK: &str = ".lumen-keep";
/// The longest one call waits for a command, in seconds; below the deadlines of a tool call.
const WAIT: u64 = 150;
/// How many commands of a folder the list names, the newest last.
const LISTED: usize = 30;
/// What a command reads beside the sandbox's usual paths: static system files that tools expect.
const READ_ONLY: [&str; 8] = [
    "/etc/passwd",
    "/etc/group",
    // pip reads it for its user agent and fails where it may not.
    "/etc/debian_version",
    "/etc/services",
    "/etc/protocols",
    "/etc/mime.types",
    "/dev/zero",
    // fontconfig reads it for the browser's text.
    "/etc/fonts",
];
/// The network rule cannot be kept on a machine of the person's: nothing starts there.
const OFFLINE_ELSEWHERE: &str = "Dieser Lauf hat gerade kein Netz: Niemand schaut zu, und er kennt Privates und Fremdes. Auf dem SSH-Ziel dieses Projekts lässt sich das Netz nicht trennen, darum wurde nichts gestartet.";
// An answer shows whole, and a waiting call ends below the 180 seconds a tool call of a run may take.
const _: () = assert!(WINDOW < crate::tool_dispatch::RESULT_LIMIT as u64 && WAIT + 25 < 180);

// ---- the browser of Lumen's computer ----

/// Debian's headless browser, as the computer's image installs it.
const BROWSER: &str = "/usr/lib/chromium/chromium-headless-shell";

/// `chromium` in the image is this program under that name. The browser's own sandbox cannot be set up inside
/// the computer's, so it starts without it; `--no-zygote --in-process-gpu` keep it from needing the `/proc` of
/// its other processes, and `/dev/shm` is closed here. A run's end leaves what runs in the background, so each
/// browser ends by itself after an hour (`LUMEN_BROWSER_SECONDS` sets another time). Returns only if it could not
/// start.
pub fn browser(arguments: impl Iterator<Item = OsString>) -> std::io::Error {
    let seconds = std::env::var("LUMEN_BROWSER_SECONDS").unwrap_or_else(|_| "3600".into());
    Command::new("/usr/bin/timeout")
        .args(["--foreground", "--kill-after=5", &seconds, BROWSER])
        .args([
            "--no-sandbox",
            "--no-zygote",
            "--in-process-gpu",
            "--disable-dev-shm-usage",
        ])
        .args(arguments)
        .exec()
}

// ---- the service, inside the code runtime ----

struct Desk {
    jobs: Arc<Jobs>,
    folder: PathBuf,
    logs: PathBuf,
    port: u16,
    /// Set for the folder of a Code project, whose commands belong to the project's execution broker:
    /// whether that runs them on an SSH machine.
    project: Option<bool>,
}

/// A command a task started: the task with the run that handed it the work (else itself), the person and
/// conversation, the folder, the job id.
type Started = ([Uuid; 2], (Uuid, Uuid), Arc<Desk>, String);

#[derive(Default)]
struct Held {
    desks: HashMap<(Uuid, Uuid), Arc<Desk>>,
    /// The ports of subtasks, which work in the folder of another conversation, by their task.
    ports: HashMap<Uuid, PartPort>,
    /// The commands tasks started that still run.
    started: Vec<Started>,
    /// Tasks the person cancelled: their commands end, also one that arrives only afterwards.
    cancelled: HashSet<Uuid>,
}

struct PartPort {
    port: u16,
    /// The run that handed the subtask its work.
    run: Uuid,
    /// The subtask ended: its port goes once none of its commands runs.
    over: bool,
}

impl Held {
    /// A port that no folder and no subtask of this service has.
    fn free_port(&self) -> std::io::Result<u16> {
        // Bounded, as this holds the lock of all: that many taken in a row means next to none is left.
        for _ in 0..1000 {
            let port = std::net::TcpListener::bind(("127.0.0.1", 0))?
                .local_addr()?
                .port();
            if self.desks.values().all(|desk| desk.port != port)
                && self.ports.values().all(|used| used.port != port)
            {
                return Ok(port);
            }
        }
        Err(std::io::Error::other("no free port is left"))
    }

    /// The subtask `task`, or every subtask of the run `task`, ended.
    fn over(&mut self, task: Uuid) {
        for (part, used) in &mut self.ports {
            used.over |= *part == task || used.run == task;
        }
    }
}

struct Computer {
    root: PathBuf,
    token: String,
    projects: Arc<Projects>,
    held: Mutex<Held>,
    stopping: AtomicBool,
}

/// The folder of a person that stays, `<computers>/<person>/keep`, made when first needed.
fn keep_folder(computers: &Path, owner: Uuid) -> std::io::Result<PathBuf> {
    let path = computers.join(owner.to_string()).join("keep");
    unlock(computers.parent().unwrap_or(computers), &path);
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&path)?;
    std::fs::canonicalize(path)
}

/// The code root and the person of a project's HOME, as the broker names it:
/// `<root>/<person>/<project>/home`.
fn project_owner(home: &Path) -> Option<(&Path, Uuid)> {
    let id = |folder: &Path| Uuid::parse_str(folder.file_name()?.to_str()?).ok();
    let project = home.parent()?;
    let person = project.parent()?;
    id(project)?;
    Some((person.parent()?, id(person)?))
}

/// The shell of one command: `/bin/bash` behind the kernel boundary. It reads the `~/.profile` of its `home`,
/// not the system's `/etc/profile` (closed, and it would replace PATH). It may write only `folder`, `home` and
/// the person's folder `keep` (linked as `LINK` in `home`), listen and connect on its own ports and reach HTTPS
/// and DNS; without `network` it has no socket at all. The command comes on standard input (`feed`), so its length meets no
/// argument limit.
fn shell(
    folder: &Path,
    home: &str,
    keep: &Path,
    ports: &BTreeMap<String, u16>,
    network: bool,
    extra: &[(&str, &str)],
    read: &[PathBuf],
) -> Outcome<Command> {
    let port = *ports
        .get("PORT")
        .ok_or_else(|| Failure::value("Folder port is missing"))?;
    let keep = keep
        .to_str()
        .ok_or_else(|| Failure::value("Folder name is not text"))?;
    let mut environment = BTreeMap::from(
        [
            (
                "PATH",
                format!("{home}/.local/bin:/usr/local/bin:/usr/bin:/bin"),
            ),
            ("HOME", home.to_owned()),
            ("TMPDIR", home.to_owned()),
            ("LANG", "C.UTF-8".to_owned()),
            ("GIT_AUTHOR_NAME", "Lumen".to_owned()),
            ("GIT_COMMITTER_NAME", "Lumen".to_owned()),
            ("EMAIL", "lumen@localhost".to_owned()),
            ("npm_config_prefix", format!("{home}/.local")),
        ]
        .map(|(name, value)| (name.to_owned(), value)),
    );
    environment.extend(
        ports
            .iter()
            .map(|(name, port)| (name.clone(), port.to_string())),
    );
    environment.extend(
        extra
            .iter()
            .map(|(name, value)| ((*name).to_owned(), (*value).to_owned())),
    );
    // What is there under the name already stays: the link of an earlier command, or what a command put there.
    let _ = std::os::unix::fs::symlink(keep, Path::new(home).join(LINK));
    let mut read_only: Vec<PathBuf> = READ_ONLY.iter().map(PathBuf::from).collect();
    read_only.extend_from_slice(read);
    let spec = json!({
        "root": folder,
        "binary": "/bin/bash",
        "argv": ["bash", "-c", "if [ -f ~/.profile ]; then . ~/.profile; fi; eval -- \"$(cat)\""],
        "chdir": true,
        "env": environment,
        "scope": {
            "network": network,
            "port": port,
            "tool_port": network.then_some(port),
            "own_ports": ports.values().filter(|other| **other != port).collect::<Vec<_>>(),
            "project_paths": [home, keep],
            "native_pipes": true,
            "metadata": true,
            "packet_pairs": folder == Path::new(home),
            "read_only": read_only,
        },
    });
    let mut shell = Command::new(std::env::current_exe()?);
    shell
        .args(lumen_isolate::arguments(&spec))
        .env_clear()
        .stdin(Stdio::piped());
    Ok(shell)
}

fn feed(child: &mut Child, command: &str) {
    if let Some(mut input) = child.stdin.take() {
        let command = command.to_owned();
        std::thread::spawn(move || input.write_all(command.as_bytes()));
    }
}

/// A command of a conversation starts like one of a Code project, below its own process (`command`). The command
/// itself goes to the shell on standard input: it may be longer than a program argument.
fn launcher() -> Launch {
    Box::new(|command, folder, environment| {
        let (reader, writer) = std::io::pipe()?;
        let mut child = Command::new(std::env::current_exe()?)
            .arg("computer-command")
            .current_dir(folder)
            .env_clear()
            .envs(environment.iter().map(|(name, value)| (name, value)))
            .env("LUMEN_CODE_HOME", folder)
            .stdin(Stdio::piped())
            .stdout(writer.try_clone()?)
            .stderr(writer)
            .process_group(0)
            .spawn()?;
        feed(&mut child, command);
        // The job's pump reads the one pipe both streams are written to.
        child.stdout = Some(ChildStdout::from(OwnedFd::from(reader)));
        Ok(child)
    })
}

// ---- one command, as its own process ----

/// `lumen-backend computer-command [command]`: one command on Lumen's computer, the process that keeps whatever
/// it starts: it ends when the last of those processes has ended and ends them all on SIGTERM. With `command`,
/// one of a Code project, started by the project's execution broker in the project folder; it keeps the receipt
/// with the state of the files before and after. Without, one of a conversation: its shell reads the command from
/// standard input, and the service keeps the exit code (`watch`).
pub async fn command(command: Option<String>) -> i32 {
    match supervise(command).await {
        Ok(code) => code,
        Err(error) => {
            println!("[Lumen: Der Befehl ließ sich nicht starten.]");
            eprintln!("lumen-backend computer-command: {error}");
            125
        }
    }
}

async fn supervise(command: Option<String>) -> Result<i32, Box<dyn std::error::Error>> {
    use tokio::signal::unix::{SignalKind, signal};
    // Before anything starts: a stop must never meet the default action.
    let mut terminate = signal(SignalKind::terminate())?;
    let variable = |name: &str| std::env::var(name).map_err(|_| format!("{name} is missing"));
    let working = PathBuf::from(variable("LUMEN_CODE_DIRECTORY")?);
    let home = variable("LUMEN_CODE_HOME")?;
    let receipt = PathBuf::from(variable("LUMEN_CODE_RECEIPT")?);
    let ports: BTreeMap<String, u16> = serde_json::from_str(&variable("LUMEN_CODE_PORTS")?)?;
    let network = std::env::var_os("LUMEN_CODE_OFFLINE").is_none();
    let conversation = command.is_none();
    // For a conversation's `box/` the same two steps up lead to `.computer`, not to the code root.
    let (root, owner) =
        project_owner(Path::new(&home)).ok_or("LUMEN_CODE_HOME is not the HOME of a command")?;
    let computers = if conversation {
        root.to_path_buf()
    } else {
        root.join(COMPUTERS)
    };
    // Before the HOME: this also opens a code root that was shut.
    let kept = keep_folder(&computers, owner)?;
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&home)?;
    // What the files were before and after is the evidence of a Code command.
    let files = || {
        (!conversation)
            .then(|| evidence::current(&working).ok())
            .flatten()
    };
    let keep = |proof: &Value| evidence::save(&receipt, proof).map_err(|_| "Unwritable receipt");
    let mut proof =
        json!({"target":"Lumens Rechner","state":"running","input":files(),"started":ssh::now()});
    if !conversation {
        keep(&proof)?;
    }
    // Whatever the command leaves behind stays below this process, also outside its group.
    rustix::process::set_child_subreaper(Some(rustix::process::getpid()))?;
    // Git actions are the code agent, here as on an SSH machine.
    let agent = (!conversation).then(|| ssh::agent(std::env::consts::ARCH));
    let program = agent.as_ref().map(|agent| agent.to_string_lossy());
    let extra: Vec<_> = program
        .iter()
        .map(|program| ("LUMEN_CODE_AGENT", &**program))
        .collect();
    // Its folder, because the sandbox lets only the files of a granted folder run.
    let tools = agent
        .as_deref()
        .and_then(Path::parent)
        .map(Path::to_path_buf);
    let mut shell = shell(
        &working,
        &home,
        &kept,
        &ports,
        network,
        &extra,
        tools.as_slice(),
    )
    .map_err(|_| "The sandbox cannot be set up")?;
    if conversation {
        shell.stdin(Stdio::inherit());
    }
    let mut child = shell.spawn()?;
    if let Some(command) = &command {
        feed(&mut child, command);
    }
    let leader = Pid::from_child(&child);
    // A conversation's command is done when its shell is, also while something it left keeps this process: said
    // at once. Not once a stop came, what that ends did not finish by itself.
    let stopped = Arc::new(AtomicBool::new(false));
    let early = conversation.then(|| (computers.clone(), receipt.clone(), stopped.clone()));
    let mut ended = tokio::task::spawn_blocking(move || {
        reap(leader, |code| {
            if let Some((computers, receipt, stopped)) = &early
                && !stopped.load(Ordering::SeqCst)
            {
                keep_exit_code(computers, receipt, code);
            }
        })
    });
    let code = tokio::select! {
        code = &mut ended => code?,
        _ = terminate.recv() => {
            stopped.store(true, Ordering::SeqCst);
            tokio::task::spawn_blocking(end_descendants);
            ended.await?
        }
    };
    if !conversation {
        // The command, or what was just ended, may have shut the way there.
        unlock(root, &working);
        unlock(root, &receipt);
        proof["state"] = json!("complete");
        proof["output"] = json!(files());
        proof["exit_code"] = json!(code);
        proof["finished"] = json!(ssh::now());
        keep(&proof)?;
    }
    Ok(code)
}

/// The receipt of a conversation's ended command, so that its exit code outlives a restart. `computers` is
/// `.computer`; a command may have shut the folder of the receipt.
fn keep_exit_code(computers: &Path, receipt: &Path, code: i32) {
    unlock(computers.parent().unwrap_or(computers), receipt);
    if evidence::save(receipt, &json!({"state":"complete","exit_code":code})).is_err() {
        eprintln!("lumen-backend computer: exit code not saved");
    }
}

/// Reaps every process below this one until none is left; the exit code is the shell's. `outlived` hears it at
/// once if something still runs when the shell ends.
fn reap(shell: Pid, outlived: impl Fn(i32)) -> i32 {
    let mut code = 125;
    let mut options = WaitOptions::empty();
    loop {
        match wait(options) {
            Ok(Some((pid, status))) if pid == shell => {
                code = status
                    .exit_status()
                    .unwrap_or_else(|| 128 + status.terminating_signal().unwrap_or(0));
                // Look once whether anything is left, without waiting for it.
                options = WaitOptions::NOHANG;
            }
            Ok(Some(_)) | Err(rustix::io::Errno::INTR) => {}
            Ok(None) => {
                outlived(code);
                options = WaitOptions::empty();
            }
            // No child is left.
            Err(_) => return code,
        }
    }
}

/// Every running process below the process `root`.
fn descendants(root: i32) -> Vec<Pid> {
    let table: Vec<(i32, i32)> = std::fs::read_dir("/proc")
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|entry| {
            let pid = entry.file_name().to_str()?.parse().ok()?;
            let stat = std::fs::read_to_string(entry.path().join("stat")).ok()?;
            // `pid (name) state ppid …`; the name may hold anything, so read after its end. Also one shown as
            // ended (`Z`): threads of it may still run.
            let parent = stat.rsplit_once(')')?.1.split_ascii_whitespace().nth(1)?;
            Some((pid, parent.parse().ok()?))
        })
        .collect();
    let mut found = vec![root];
    let mut at = 0;
    while at < found.len() {
        let parent = found[at];
        found.extend(
            table
                .iter()
                .filter(|(_, above)| *above == parent)
                .map(|(pid, _)| *pid),
        );
        at += 1;
    }
    found
        .into_iter()
        .skip(1)
        .filter_map(Pid::from_raw)
        .collect()
}

/// TERM to every process of the command, after two seconds KILL until this process ends: with the last of them
/// (`reap`). What a dying process leaves lands directly below this one, so between two looks at every process those
/// are ended again and again: that catches also a chain whose every link lives for a moment only.
fn end_descendants() {
    let own = std::process::id();
    for pid in descendants(own as i32) {
        let _ = kill_process(pid, Signal::TERM);
    }
    std::thread::sleep(Duration::from_secs(2));
    // Orphans arrive below the main thread.
    let orphans = format!("/proc/self/task/{own}/children");
    loop {
        for pid in descendants(own as i32) {
            let _ = kill_process(pid, Signal::KILL);
        }
        let until = Instant::now() + Duration::from_millis(50);
        while Instant::now() < until {
            for pid in std::fs::read_to_string(&orphans)
                .unwrap_or_default()
                .split_ascii_whitespace()
                .filter_map(|pid| Pid::from_raw(pid.parse().ok()?))
            {
                let _ = kill_process(pid, Signal::KILL);
            }
            std::thread::sleep(Duration::from_micros(100));
        }
    }
}

/// The exit code of a command as an answer shows it. A conversation's command is done when its shell is: while
/// something the shell left keeps the job running, its receipt has the code.
fn exit_code<'a>(desk: &Desk, job: &'a Value) -> &'a Value {
    if desk.project.is_none()
        && job["exit_code"].is_null()
        && job["evidence"]["state"] == "complete"
    {
        &job["evidence"]["exit_code"]
    } else {
        &job["exit_code"]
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

const OUTSIDE: &str = "Auf Lumens Rechner liegen Dateien nur im Ordner dieses Gesprächs und in ~/.lumen-keep: Nenne den Pfad darin.";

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

/// `path` in the folder that stays, if it names it: by the full path of the folder, or through its link in
/// `home`, the HOME of this conversation's commands (`~/.lumen-keep`, the link's full path, and where commands
/// work in their HOME also `.lumen-keep`). By the text alone, no link is followed. A folder that a command put in
/// the link's place is that folder.
fn in_keep(keep: &Path, home: &Path, at_home: bool, path: &str) -> Option<String> {
    let link = home.join(LINK);
    let mut names = vec![keep.display().to_string()];
    if !link.symlink_metadata().is_ok_and(|info| info.is_dir()) {
        names.extend([format!("~/{LINK}"), link.display().to_string()]);
        if at_home {
            names.push(LINK.to_owned());
        }
    }
    names.iter().find_map(|name| {
        let rest = path.strip_prefix(name.as_str())?;
        (rest.is_empty() || rest.starts_with('/')).then(|| format!("{}{rest}", keep.display()))
    })
}

/// `take` and `put` in a folder of this computer.
fn piece(root: &Path, operation: &str, path: &str, body: &Value) -> Result<Value, &'static str> {
    let text = |name: &str| body[name].as_str().unwrap_or_default();
    let offset = body["offset"].as_u64().unwrap_or(0);
    if operation == "take" {
        let (folder, name, _) = beneath(root, path, None)?;
        return computer_files::take(&folder, &name, offset);
    }
    let (folder, name, full) = beneath(root, path, Some(text("name")))?;
    let data = STANDARD
        .decode(text("data"))
        .map_err(|_| computer_files::MISSING)?;
    let size = body["size"].as_u64().unwrap_or(0);
    let sha256 = text("sha256");
    let mut answer = computer_files::put(&folder, &name, text("job"), offset, &data, size, sha256)?;
    answer["path"] = json!(full);
    Ok(answer)
}

fn unfinished(jobs: &Jobs, job: &str) -> bool {
    jobs.status(job, 0, true)
        .is_ok_and(|value| value["exit_code"].is_null())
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

    /// The folder a request means: of a Code conversation the project's, else the conversation's own.
    fn desk(
        &self,
        body: &Value,
        owner: Uuid,
        conversation: Uuid,
        make: bool,
    ) -> Outcome<Option<Arc<Desk>>> {
        let project = &body["project"];
        let Some(entry) = project["entry"].as_str() else {
            return self.own_folder(owner, conversation, make);
        };
        let repo = self
            .projects
            .project(&owner.to_string(), entry, project["head"].as_str())?;
        let broker = self.projects.workload(&repo)?;
        Ok(Some(Arc::new(Desk {
            jobs: broker.jobs.clone(),
            folder: std::fs::canonicalize(&repo.working)?,
            logs: repo.root.join("jobs/build"),
            port: self.projects.scope(&repo)?.preview_port,
            project: Some(broker.remote()),
        })))
    }

    /// The folder of a conversation; made only where `make` says so.
    fn own_folder(
        &self,
        owner: Uuid,
        conversation: Uuid,
        make: bool,
    ) -> Outcome<Option<Arc<Desk>>> {
        let person = self.root.join(owner.to_string());
        let base = person.join(conversation.to_string());
        // Before a desk is reused or looked for: a command may have shut these folders, or one above them.
        let root = self.root.parent().unwrap_or(&self.root);
        for used in [base.join("box"), base.join("jobs"), person.join("keep")] {
            unlock(root, &used);
        }
        let mut held = self.held();
        if let Some(desk) = held.desks.get(&(owner, conversation)) {
            return Ok(Some(desk.clone()));
        }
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
        let port = held.free_port()?;
        let budget = std::env::var("LUMEN_CODE_LOG_BYTES")
            .ok()
            .and_then(|bytes| bytes.parse().ok())
            .unwrap_or(16777216);
        let mut jobs = Jobs::new(
            &folder,
            "computer",
            &logs,
            budget,
            json!({"ports":{"PORT":port},"connect":[]}),
            launcher(),
        )?;
        jobs.keeps = true;
        let desk = Arc::new(Desk {
            jobs: Arc::new(jobs),
            folder,
            logs,
            port,
            project: None,
        });
        held.desks.insert((owner, conversation), desk.clone());
        Ok(Some(desk))
    }

    /// Start a command for the tasks `of` in the folder `by`; `own` is the task's own conversation. Answers
    /// the job and the port it was given.
    fn start(
        self: &Arc<Self>,
        desk: &Arc<Desk>,
        (of, by, own): ([Uuid; 2], (Uuid, Uuid), Uuid),
        command: &str,
        network: bool,
    ) -> Outcome<(String, u16)> {
        // Held across the start: a cancel either comes first or finds the run.
        let mut held = self.held();
        if of.iter().any(|task| held.cancelled.contains(task))
            || self.stopping.load(Ordering::SeqCst)
        {
            return Err(Failure::http(
                409,
                "Der Auftrag wurde beendet. Nichts wurde gestartet.",
            ));
        }
        if desk.project == Some(true) && !network {
            return Err(Failure::http(409, OFFLINE_ELSEWHERE));
        }
        let Held { started, ports, .. } = &mut *held;
        started.retain(|(_, _, desk, job)| unfinished(&desk.jobs, job));
        ports.retain(|part, used| !used.over || started.iter().any(|(of, ..)| of[0] == *part));
        let mut port = desk.port;
        if desk.project.is_none() {
            // A subtask works in its run's folder on a port of its own, or two of them would drive one
            // browser; `RUN_PORT` is the folder's. The lock keeps this policy until the command has it.
            if own != by.1 {
                port = match held.ports.get(&of[0]) {
                    Some(used) => used.port,
                    None => {
                        let port = held.free_port()?;
                        let used = PartPort {
                            port,
                            run: of[1],
                            over: false,
                        };
                        held.ports.insert(of[0], used);
                        port
                    }
                };
            }
            desk.jobs
                .policy(json!({"ports":{"PORT":port,"RUN_PORT":desk.port},"connect":[]}));
        }
        let identity = desk.jobs.start_in(command, &desk.folder, None, !network)?;
        held.started.push((of, by, desk.clone(), identity.clone()));
        if desk.project.is_none() {
            let (computer, desk, job) = (self.clone(), desk.clone(), identity.clone());
            std::thread::spawn(move || computer.watch(&desk, &job));
        }
        Ok((identity, port))
    }

    /// Keep a conversation command's exit code beside its output once all of it ended. What the stopping
    /// service ends itself reads as interrupted afterwards.
    fn watch(&self, desk: &Desk, identity: &str) {
        while let Ok(value) = desk.jobs.status(identity, 0, true) {
            if let Some(code) = value["exit_code"].as_i64() {
                if !self.stopping.load(Ordering::SeqCst) {
                    let receipt = desk.logs.join(format!("{identity}.receipt.json"));
                    keep_exit_code(&self.root, &receipt, code as i32);
                }
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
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
            if !exit_code(desk, &value).is_null()
                && (value["more"] == false || value["exit_code"].is_null())
                || Instant::now() >= deadline
                || self.stopping.load(Ordering::SeqCst)
            {
                break;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let running = desk.jobs.status(identity, 0, true)?["exit_code"].is_null();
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
            "exit_code":exit_code(desk, &value),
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
                    "exit_code":desk.map_or(&item["exit_code"], |desk| exit_code(desk, item)),
                    "running":item["exit_code"].is_null(),
                })
            })
            .collect::<Vec<_>>();
        json!({"processes":shown,"older_not_shown":older})
    }

    fn stop(&self, desk: &Desk, identity: &str) -> Outcome<Value> {
        desk.jobs.status(identity, 0, true).map_err(unknown)?;
        // The job's process is the command's own (`command`): it ends everything the command started, and ends by
        // itself only once nothing is left.
        desk.jobs.stop(identity).map_err(unknown)?;
        let after = desk.jobs.status(identity, 0, true).map_err(unknown)?;
        let code = exit_code(desk, &after);
        if !matches!(after["exit_code"].as_i64(), None | Some(-9)) {
            return Ok(json!({"id":identity,"stopped":true,"exit_code":code}));
        }
        let keeper = desk.jobs.leader(identity);
        // The programs by name; a chain whose links live too short has none.
        let left: BTreeSet<String> = keeper
            .into_iter()
            .flat_map(|keeper| descendants(keeper.as_raw_nonzero().get()))
            .filter_map(|pid| {
                std::fs::read_to_string(format!("/proc/{}/comm", pid.as_raw_nonzero())).ok()
            })
            .map(|name| name.trim().to_owned())
            .collect();
        let note = if keeper.is_some() {
            "Nicht beendet: Von diesem Befehl läuft noch etwas. Das Beenden wird weiter versucht; lumen_computer_stop noch einmal zeigt den Stand."
        } else {
            "Nicht sicher beendet: Der Prozess, der den Befehl hielt, wurde hart beendet. Was er gestartet hat, kann noch laufen."
        };
        Ok(
            json!({"id":identity,"stopped":false,"running":keeper.is_some(),"exit_code":code,"left":left,"note":note}),
        )
    }

    /// End what a cancelled task and its subtasks started. Answers at once; the processes end in the background.
    fn cancel(&self, task: Uuid) -> usize {
        let found = {
            let mut held = self.held();
            held.cancelled.insert(task);
            held.over(task);
            held.started
                .iter()
                .filter(|(of, _, desk, job)| of.contains(&task) && unfinished(&desk.jobs, job))
                .map(|(_, _, desk, job)| (desk.clone(), job.clone()))
                .collect::<Vec<_>>()
        };
        let count = found.len();
        for (desk, job) in found {
            std::thread::spawn(move || desk.jobs.stop(&job));
        }
        count
    }

    fn shutdown(&self) {
        self.stopping.store(true, Ordering::SeqCst);
        // The folders of conversations; the commands of Code projects end with their brokers.
        let desks = self.held().desks.values().cloned().collect::<Vec<_>>();
        std::thread::scope(|scope| {
            for desk in &desks {
                scope.spawn(move || desk.jobs.shutdown());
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
        if operation == "over" {
            self.held().over(identity("task")?);
            return Ok(json!({}));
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
                    .desk(body, owner, conversation, true)?
                    .ok_or_else(|| Failure::value("Folder is missing"))?;
                let task = identity("task")?;
                // A caller that names neither works for itself, in its own conversation.
                let started_by = (
                    [task, identity("root").unwrap_or(task)],
                    (owner, conversation),
                    identity("own").unwrap_or(conversation),
                );
                let (job, port) =
                    self.start(&desk, started_by, command, body["network"] == true)?;
                let mut answer = self.status(&desk, &job, None, wait.unwrap_or(30))?;
                answer["port"] = json!(port);
                Ok(answer)
            }
            "status" => {
                let desk = self.desk(body, owner, conversation, false)?;
                match desk {
                    desk if job.is_empty() => Ok(self.list(desk.as_deref())),
                    Some(desk) => {
                        self.status(&desk, job, body["offset"].as_u64(), wait.unwrap_or(0))
                    }
                    None => Err(unknown(Failure::http(410, ""))),
                }
            }
            "stop" => {
                // What still runs is ended without opening its folder again: a command may keep that shut.
                let running = self
                    .held()
                    .started
                    .iter()
                    .find(|(_, by, _, id)| *by == (owner, conversation) && id == job)
                    .map(|(_, _, desk, _)| desk.clone());
                let desk = match running {
                    Some(desk) => desk,
                    None => self
                        .desk(body, owner, conversation, false)?
                        .ok_or_else(|| unknown(Failure::http(410, "")))?,
                };
                self.stop(&desk, job)
            }
            "take" | "put" => {
                let path = body["path"].as_str().unwrap_or_default();
                // The folder that stays needs no folder of the conversation.
                let keep = keep_folder(&self.root, owner)?;
                // The HOME of the commands: the conversation's `box/`, in a Code conversation the project's.
                let project = body["project"]["entry"].as_str();
                let home = match project {
                    Some(entry) => self
                        .root
                        .parent()
                        .unwrap_or(&self.root)
                        .join(owner.to_string())
                        .join(entry)
                        .join("home"),
                    None => self
                        .root
                        .join(owner.to_string())
                        .join(conversation.to_string())
                        .join("box"),
                };
                let home = std::fs::canonicalize(&home).unwrap_or(home);
                let (folder, path) = match in_keep(&keep, &home, project.is_none(), path) {
                    Some(path) => (keep, path),
                    None => {
                        let desk = self
                            .desk(body, owner, conversation, operation == "put")?
                            .ok_or_else(|| Failure::http(404, computer_files::MISSING))?;
                        (desk.folder.clone(), path.to_owned())
                    }
                };
                piece(&folder, operation, &path, body).map_err(|why| Failure::http(409, why))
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
/// The commands in project folders end with their brokers (`Projects::shutdown`).
pub(crate) async fn serve(projects: Arc<Projects>) -> Result<(), Box<dyn std::error::Error>> {
    let root =
        Path::new(&std::env::var_os("LUMEN_CODE_ROOT").ok_or("LUMEN_CODE_ROOT is required")?)
            .join(COMPUTERS);
    let computer = Arc::new(Computer {
        root,
        token: crate::code_preview::runtime_token(),
        projects,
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
    "Am Rechner der Person arbeitest du in ihrem eigenen Gespräch, dem sie zuschaut, und in ihren eigenen Routinen und Weckern. Nicht in Teilaufträgen, in geteilten Gesprächen, in Code-Automationen und nicht, wo ein Programm in ihrem Namen einen Auftrag begonnen hat. Nichts wurde ausgeführt.",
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
pub(crate) const SILENT: &str = "Die Antwort vom Rechner fehlt, der Ausgang ist unklar. Wiederhole nichts blind: Sieh mit lumen_computer_status (computer und id) nach, ob der Befehl läuft oder geendet hat.";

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
    // in a conversation where no program began a turn in her name: a program may have Lumen set a wake, and the
    // token it holds is no word of hers. What she asked while her desktop's confirmation was over looks like that
    // only until she confirms it again (`confirmed_desktops`).
    let confirmed = crate::task_create::confirmed_desktops(tx).await?;
    let sql = format!(
        "SELECT t.watched,t.actor_id=$2 AND coalesce(t.initiator_id,t.actor_id)=t.actor_id AND CASE WHEN t.watched THEN t.routine_id IS NULL
           ELSE NOT lumen_awaited(t)
             AND EXISTS(SELECT 1 FROM routines r WHERE r.id=t.routine_id AND r.user_id=$2 AND {hers})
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
        Ok(mut answer) => match answer["error"].as_str() {
            Some(error) => Err(crate::api::carried(
                StatusCode::CONFLICT,
                error,
                "Der Rechner hat den Aufruf abgelehnt.",
            )),
            None => {
                // What needs her computer's yes is not for the computer to say.
                if let Some(fields) = answer.as_object_mut() {
                    fields.remove("_confirm_computers");
                }
                Ok(answer)
            }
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

/// End the commands a task and its subtasks started, after it was cancelled. A computer that cannot be reached
/// runs none of them any more or ends them with its own restart.
pub(crate) async fn cancelled(user: Uuid, task: Uuid) {
    crate::mcp_desktop::recheck(user);
    if ask("cancel", &json!({ "task": task }), 5).await.is_err() {
        eprintln!("lumen-backend computer: commands of a cancelled task not ended");
    }
}

/// The subtask `task`, or every subtask of the run `task`, ended: a port of theirs goes once none of its commands
/// runs. A computer that cannot be reached keeps none past its own restart.
pub(crate) async fn over(task: Uuid) {
    let _ = ask("over", &json!({ "task": task }), 5).await;
}

/// `lumen_computer_run|status|stop`: the shell of this conversation. A run and the subtasks it handed
/// work to share one folder; in a Code conversation it is the project folder.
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
    // A subtask works in its run's folder (`lumen_root`), on the port of its own conversation.
    let (conversation, root, own): (Uuid, Uuid, Uuid) = sqlx::query_as(
        "SELECT r.conversation_id,r.id,t.conversation_id FROM tasks t JOIN tasks r ON r.id=lumen_root(t.id) WHERE t.id=$1",
    )
    .bind(task)
    .fetch_one(call.request.connection())
    .await?;
    let operation = match call.name.as_str() {
        "lumen_computer_run" => "run",
        "lumen_computer_status" => "status",
        "lumen_computer_stop" => "stop",
        _ => return Err(invalid()),
    };
    let project = crate::code_tools::folder(&mut call, task).await?;
    let mut body = call.arguments.clone();
    // No network once a run nobody watches holds private and foreign content (`acts::exposed`):
    // the command still runs.
    let offline = operation == "run"
        && !call.watched()
        && crate::acts::exposed(&mut call.request, task).await?;
    body["owner"] = json!(call.request.session.id);
    body["conversation"] = json!(conversation);
    body["task"] = json!(task);
    body["root"] = json!(root);
    body["own"] = json!(own);
    body["project"] = json!(project);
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
    fn the_search_for_a_free_port_ends_when_none_is_left() {
        let taken = |port: u16| PartPort {
            port,
            run: Uuid::nil(),
            over: false,
        };
        let held = Held {
            ports: (0..=u16::MAX)
                .map(|port| (Uuid::from_u128(port.into()), taken(port)))
                .collect(),
            ..Held::default()
        };
        assert!(held.free_port().is_err());
    }
}
