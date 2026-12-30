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
//! A command of a conversation may call the tools of its run (`lumen-tool`, below): it leaves each call in a
//! folder of its own beside its output, which only that command is granted, so it needs no network, no socket
//! and no key, and whatever else runs in the same folders cannot speak for it. The run that started the command
//! takes the calls while it waits for it and makes each one itself (`tool_dispatch`); the service only hands
//! them over.
//!
//! In a Code conversation the computer is the project folder instead: the same tools reach the project's
//! working copy, and the commands belong to the project's execution broker (`coderun/broker.rs`), which runs
//! them on this computer (`command`, below) or on the SSH machine the project selected.
use crate::held::Watched as _;
use crate::{
    access::{Database, Device, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
    coderun::{
        Failure, Outcome, evidence,
        projects::{Projects, unlock},
        ssh,
        workload::{Jobs, Launch},
    },
    computer_browser::{Action, Browser},
    computer_files,
    mcp_desktop::Silence,
};
use axum::{
    Json, Router,
    extract::{Path as Address, State},
    http::{HeaderMap, Method, StatusCode},
    routing::post,
};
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
pub(crate) const READ_ONLY: [&str; 8] = [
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
pub(crate) const BROWSER: &str = "/usr/lib/chromium/chromium-headless-shell";

/// What it needs inside the computer's boundary.
pub(crate) const BROWSER_FLAGS: [&str; 4] = [
    "--no-sandbox",
    "--no-zygote",
    "--in-process-gpu",
    "--disable-dev-shm-usage",
];

/// How long a browser lives at most.
pub(crate) fn browser_seconds() -> String {
    std::env::var("LUMEN_BROWSER_SECONDS").unwrap_or_else(|_| "3600".into())
}

/// `chromium` in the image is this program under that name. The browser's own sandbox cannot be set up inside
/// the computer's, so it starts without it; `--no-zygote --in-process-gpu` keep it from needing the `/proc` of
/// its other processes, and `/dev/shm` is closed here. A run's end leaves what runs in the background, so each
/// browser ends by itself after an hour (`LUMEN_BROWSER_SECONDS` sets another time). Returns only if it could not
/// start.
pub fn browser(arguments: impl Iterator<Item = OsString>) -> std::io::Error {
    Command::new("/usr/bin/timeout")
        .args([
            "--foreground",
            "--kill-after=5",
            &browser_seconds(),
            BROWSER,
        ])
        .args(BROWSER_FLAGS)
        .args(arguments)
        .exec()
}

// ---- the tools of the run, from inside a command ----

/// The most one call may hold, as the listener of a run takes one (`tool_host`).
const CALL_BYTES: u64 = 64 * 1024;

/// The folder of a command's calls: `<logs>/<job>.calls`.
fn calls_folder(logs: &Path, job: &str) -> PathBuf {
    logs.join(format!("{job}.calls"))
}

/// Whether a call of a command's folder is still open.
fn left_open(folder: &Path) -> bool {
    std::fs::read_dir(folder)
        .into_iter()
        .flatten()
        .flatten()
        .any(|file| file.path().extension().is_some_and(|kind| kind == "open"))
}

/// `lumen-tool NAME [ARGUMENTS]`: this program under that name, inside a command of a conversation. It leaves
/// the call in the command's folder and waits for the run to make it: prints the whole result as JSON, exit code
/// 1 where that is an error. Without ARGUMENTS they come on standard input; none there means none.
pub fn tool_call(arguments: impl Iterator<Item = OsString>) -> i32 {
    // Open until it succeeded: a check counts a call that was refused, failed or killed as unanswered (`look`).
    let open = std::env::var_os("LUMEN_CALLS")
        .map(|folder| PathBuf::from(folder).join(format!("{}.open", Uuid::new_v4().simple())));
    if let Some(open) = &open {
        let _ = std::fs::write(open, "");
    }
    match send(arguments.collect()) {
        Ok(result) => {
            let failed = result.get("error").is_some() || result["isError"] == true;
            if let Some(open) = open.filter(|_| !failed) {
                let _ = std::fs::remove_file(open);
            }
            println!("{result}");
            i32::from(failed)
        }
        Err(why) => {
            eprintln!("lumen-tool: {why}");
            2
        }
    }
}

fn send(arguments: Vec<OsString>) -> Result<Value, String> {
    let usage =
        "usage: lumen-tool NAME [ARGUMENTS as a JSON object, else read from standard input]";
    let mut arguments = arguments.into_iter().map(OsString::into_string);
    let name = arguments.next().ok_or(usage)?.map_err(|_| usage)?;
    let text = match arguments.next() {
        Some(text) => text.map_err(|_| usage)?,
        None => {
            let mut text = String::new();
            let input = std::io::stdin();
            if !std::io::IsTerminal::is_terminal(&input) {
                std::io::Read::read_to_string(&mut input.lock(), &mut text)
                    .map_err(|_| "standard input is not text")?;
            }
            text
        }
    };
    let given: Value = match text.trim() {
        "" => json!({}),
        text => {
            serde_json::from_str(text).map_err(|why| format!("arguments are no JSON: {why}"))?
        }
    };
    if !given.is_object() {
        return Err("arguments must be a JSON object".into());
    }
    let call = json!({"name":name,"arguments":given}).to_string();
    if call.len() as u64 > CALL_BYTES {
        return Err("one call may hold at most 64 KiB".into());
    }
    let folder = PathBuf::from(
        std::env::var_os("LUMEN_CALLS")
            .ok_or("only a command of a conversation on Lumen's computer can call tools")?,
    );
    let request = Uuid::new_v4().simple().to_string();
    let (made, ready) = (
        folder.join(format!("{request}.new")),
        folder.join(format!("{request}.call")),
    );
    let ended = "the run that could make this call has ended; no answer comes";
    std::fs::write(&made, call)
        .and_then(|()| std::fs::rename(&made, &ready))
        .map_err(|_| ended)?;
    let answer = folder.join(format!("{request}.answer"));
    let mut pause = 1;
    let since = Instant::now();
    loop {
        if let Ok(raw) = std::fs::read(&answer) {
            let _ = std::fs::remove_file(&answer);
            return serde_json::from_slice(&raw).map_err(|_| "the answer is unreadable".into());
        }
        if !folder.is_dir() {
            return Err(ended.into());
        }
        std::thread::sleep(Duration::from_millis(pause));
        // Soon answered, mostly; one that waits for her answer may wait for days.
        let most = if since.elapsed() < Duration::from_secs(10) {
            10
        } else {
            500
        };
        pause = (pause * 2).min(most);
    }
}

/// A file of a command's folder, opened as the service may: the command wrote there, so no link is followed
/// (it could name anything this service reads) and no pipe waited for.
fn entry(folder: &OwnedFd, name: &str, flags: OFlags) -> Option<std::fs::File> {
    let flags = flags | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
    let file = std::fs::File::from(openat(folder, name, flags, Mode::from_raw_mode(0o600)).ok()?);
    file.metadata().ok()?.is_file().then_some(file)
}

fn opened(folder: &Path) -> Option<OwnedFd> {
    let flags = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    rustix::fs::open(folder, flags, Mode::empty()).ok()
}

/// The names of the calls that wait in a command's folder.
fn waiting_calls(folder: &Path) -> Vec<String> {
    let mut names: Vec<String> = std::fs::read_dir(folder)
        .into_iter()
        .flatten()
        .flatten()
        // A folder named like a call could never be taken away: it is none.
        .filter(|file| file.file_type().is_ok_and(|kind| !kind.is_dir()))
        .filter_map(|file| {
            let name = file.file_name().into_string().ok()?;
            let request = name.strip_suffix(".call")?;
            (request.len() == 32 && request.bytes().all(|b| b.is_ascii_hexdigit()))
                .then(|| request.to_owned())
        })
        .collect();
    names.sort();
    names
}

/// Hands a command the result of its call `request` and takes the call away.
fn deliver(folder: &Path, request: &str, result: &Value) {
    if request.len() != 32 || !request.bytes().all(|b| b.is_ascii_hexdigit()) {
        return;
    }
    let Some(folder) = opened(folder) else {
        return;
    };
    let made = format!("{}.new", Uuid::new_v4().simple());
    let new = OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL;
    if let Some(mut file) = entry(&folder, &made, new)
        && file.write_all(result.to_string().as_bytes()).is_ok()
    {
        let _ = rustix::fs::renameat(&folder, &made, &folder, format!("{request}.answer"));
    }
    let _ = rustix::fs::unlinkat(
        &folder,
        format!("{request}.call"),
        rustix::fs::AtFlags::empty(),
    );
}

/// The next call of a command that can be made. One that cannot is answered at once, saying why.
fn next_call(folder: &Path) -> Option<Value> {
    let handle = opened(folder)?;
    for request in waiting_calls(folder) {
        let mut raw = Vec::new();
        let call = entry(&handle, &format!("{request}.call"), OFlags::RDONLY)
            .and_then(|file| {
                std::io::Read::read_to_end(&mut std::io::Read::take(file, CALL_BYTES + 1), &mut raw)
                    .ok()
            })
            .filter(|_| raw.len() as u64 <= CALL_BYTES)
            .and_then(|_| serde_json::from_slice::<Value>(&raw).ok())
            .filter(|call| call["name"].is_string() && call["arguments"].is_object());
        match call {
            Some(call) => {
                return Some(
                    json!({"request":request,"name":call["name"],"arguments":call["arguments"]}),
                );
            }
            None => deliver(
                folder,
                &request,
                &json!({"error":"This is no readable call."}),
            ),
        }
    }
    None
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
/// conversation, the folder, the job id, and whether it has network.
type Started = ([Uuid; 2], (Uuid, Uuid), Arc<Desk>, String, bool);

#[derive(Default)]
struct Held {
    desks: HashMap<(Uuid, Uuid), Arc<Desk>>,
    /// The ports of subtasks, which work in the folder of another conversation, by their task.
    ports: HashMap<Uuid, PartPort>,
    /// The commands tasks started that still run.
    started: Vec<Started>,
    /// Tasks the person cancelled: their commands end, also one that arrives only afterwards.
    cancelled: HashSet<Uuid>,
    /// The browsers started for her (`lumen_computer_hand_over`), the newest of a task last.
    shown: Vec<Shown>,
}

/// One browser she operates. Its DevTools port stays taken after it ended while a command of its task runs: such a
/// command may still connect there.
struct Shown {
    task: Uuid,
    port: u16,
    /// She is done: commands the task starts from now on get the port (`BROWSER_PORT`).
    released: bool,
    /// The commands of its task that were given the port: they end before she is asked about this browser again.
    given: Vec<(Arc<Desk>, String)>,
    ended: bool,
    /// Its own lock, so that a slow page holds up nobody else. Taken before the lock of `Held`, never while that is
    /// held.
    browser: Arc<Mutex<Option<Browser>>>,
}

struct PartPort {
    port: u16,
    /// The run that handed the subtask its work.
    run: Uuid,
    /// The subtask ended: its port goes once none of its commands runs.
    over: bool,
}

impl Held {
    /// The subtask `task`, or every subtask of the run `task`, ended.
    fn over(&mut self, task: Uuid) {
        for (part, used) in &mut self.ports {
            used.over |= *part == task || used.run == task;
        }
    }

    /// Forgets the commands that ended and the ports nothing holds any more.
    fn prune(&mut self, projects: &Projects) {
        let Held {
            started,
            ports,
            shown,
            ..
        } = self;
        started.retain(|(_, _, desk, job, _)| unfinished(&desk.jobs, job));
        ports.retain(|part, used| {
            let kept = !used.over || started.iter().any(|(of, ..)| of[0] == *part);
            if !kept {
                projects.free(used.port);
            }
            kept
        });
        shown.retain(|shown| {
            let kept = !shown.ended || started.iter().any(|(of, ..)| of[0] == shown.task);
            if !kept {
                projects.free(shown.port);
            }
            kept
        });
    }

    /// The browser of `task` that still counts.
    fn current(&mut self, task: Uuid) -> Option<&mut Shown> {
        self.shown
            .iter_mut()
            .rfind(|shown| shown.task == task && !shown.ended)
    }

    /// Whether the browser in `slot` still counts.
    fn counts(&self, slot: &Arc<Mutex<Option<Browser>>>) -> bool {
        self.shown
            .iter()
            .any(|shown| Arc::ptr_eq(&shown.browser, slot) && !shown.ended)
    }

    /// The browsers of `task`, or all of them, count no more; `close` ends them.
    fn end(&mut self, task: Option<Uuid>) -> Vec<Arc<Mutex<Option<Browser>>>> {
        self.shown
            .iter_mut()
            .filter(|shown| !shown.ended && task.is_none_or(|task| shown.task == task))
            .map(|shown| {
                shown.ended = true;
                shown.browser.clone()
            })
            .collect()
    }
}

struct Computer {
    root: PathBuf,
    token: String,
    projects: Arc<Projects>,
    held: Mutex<Held>,
    stopping: AtomicBool,
}

const NOT_RUNNING: &str = "Der Browser läuft nicht mehr.";
const NO_PICTURE: &str = "Der Browser antwortet nicht. Versuch es gleich noch einmal.";
const NOT_STARTED: &str = "Der Browser ließ sich nicht starten.";
const NOT_OPENED: &str = "Die Seite ließ sich nicht öffnen.";

/// Ends a browser once whatever is under way with it is done.
fn close(browser: &Mutex<Option<Browser>>) {
    let browser = locked(browser).take();
    drop(browser);
}

fn locked<T>(mutex: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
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
#[allow(clippy::too_many_arguments)]
fn shell(
    folder: &Path,
    home: &str,
    keep: &Path,
    ports: &BTreeMap<String, u16>,
    network: bool,
    extra: &[(&str, &str)],
    read: &[PathBuf],
    calls: Option<&Path>,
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
    let mut read_only: Vec<PathBuf> = READ_ONLY.iter().map(PathBuf::from).collect();
    read_only.extend_from_slice(read);
    let mut writable = vec![PathBuf::from(home), PathBuf::from(keep)];
    // `lumen-tool` in the command's own folder of calls: this program under that name, found before all else.
    if let Some(calls) = calls {
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(calls)?;
        let program = std::env::current_exe()?;
        std::os::unix::fs::symlink(&program, calls.join("lumen-tool"))?;
        // Its folder, because the sandbox lets only the files of a granted folder run.
        read_only.extend(program.parent().map(Path::to_path_buf));
        let calls = calls
            .to_str()
            .ok_or_else(|| Failure::value("Folder name is not text"))?;
        environment.insert("LUMEN_CALLS".to_owned(), calls.to_owned());
        environment.insert(
            "PATH".to_owned(),
            format!("{calls}:{home}/.local/bin:/usr/local/bin:/usr/bin:/bin"),
        );
        writable.push(PathBuf::from(calls));
    }
    // What is there under the name already stays: the link of an earlier command, or what a command put there.
    let _ = std::os::unix::fs::symlink(keep, Path::new(home).join(LINK));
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
            "project_paths": writable,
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
    // A stateless command gets only its own short-lived folder next to the tool channel.
    // Its ordinary profile and the person's keep folder are never mounted.
    let transient = conversation && !network && std::env::var_os("LUMEN_CODE_TRANSIENT").is_some();
    let (working, home, kept) = if transient {
        let folder = receipt
            .with_extension("")
            .with_extension("calls")
            .join("home");
        let keep = folder.join("keep");
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&keep)?;
        (folder.clone(), folder.to_string_lossy().into_owned(), keep)
    } else {
        (working, home.clone(), keep_folder(&computers, owner)?)
    };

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
    // Only a command of a conversation calls tools: its receipt's neighbour, `calls_folder`.
    let calls = conversation.then(|| receipt.with_extension("").with_extension("calls"));
    let mut shell = shell(
        &working,
        &home,
        &kept,
        &ports,
        network,
        &extra,
        tools.as_slice(),
        calls.as_deref(),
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
        // Folders of calls a service that was cut off left behind: no command of this folder runs yet.
        for left in std::fs::read_dir(&logs)?.flatten() {
            if left.path().extension().is_some_and(|kind| kind == "calls") {
                let _ = std::fs::remove_dir_all(left.path());
            }
        }
        let port = self.projects.port()?;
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

    /// Where it is kept that no command of this name is to start any more.
    fn refused(&self, name: &str) -> PathBuf {
        self.root.join("refused").join(name)
    }

    /// Start a command for the tasks `of` in the folder `by`; `own` is the task's own conversation. `name` is the
    /// call it starts for, where one names it. Answers the job and the port it was given.
    fn start(
        self: &Arc<Self>,
        desk: &Arc<Desk>,
        (of, by, own): ([Uuid; 2], (Uuid, Uuid), Uuid),
        command: &str,
        network: bool,
        transient: bool,
        name: Option<&str>,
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
        if let Some(name) = name {
            // The same call asked for twice starts once.
            if desk.jobs.known(name) {
                let port = held.ports.get(&of[0]).map_or(desk.port, |used| used.port);
                return Ok((name.to_owned(), port));
            }
            // A run that restarted has asked for it (`lost`), or it ran and was cleared away since.
            if self.refused(name).exists() || desk.jobs.gone(name) {
                return Err(Failure::http(
                    409,
                    "Dieser Befehl wird nicht noch einmal gestartet.",
                ));
            }
        }
        held.prune(&self.projects);
        let mut port = desk.port;
        if desk.project.is_none() {
            // A subtask works in its run's folder on a port of its own, or two of them would drive one
            // browser; `RUN_PORT` is the folder's. The lock keeps this policy until the command has it.
            if own != by.1 {
                port = match held.ports.get(&of[0]) {
                    Some(used) => used.port,
                    None => {
                        let port = self.projects.port()?;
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
            let mut ports = json!({"PORT":port,"RUN_PORT":desk.port});
            // Her browser's port: for the run itself, and only once she is done with it.
            if let Some(shown) = held.current(of[0]).filter(|shown| shown.released) {
                ports["BROWSER_PORT"] = json!(shown.port);
            }
            desk.jobs
                .policy(json!({"ports":ports,"connect":[],"transient":transient}));
        }
        let identity = desk
            .jobs
            .start_in(command, &desk.folder, None, !network, name)?;
        if let Some(shown) = held.current(of[0]).filter(|shown| shown.released) {
            shown.given.push((desk.clone(), identity.clone()));
        }
        held.started
            .push((of, by, desk.clone(), identity.clone(), network));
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
                // One whose keeper ended by itself holds nothing: a later withdrawal has nothing to end, also
                // when the output of other commands has pushed its record out by then (`withdraw`).
                if code >= 0 {
                    for shown in &mut self.held().shown {
                        shown.given.retain(|(_, job)| job != identity);
                    }
                }
                if !self.stopping.load(Ordering::SeqCst) {
                    let receipt = desk.logs.join(format!("{identity}.receipt.json"));
                    keep_exit_code(&self.root, &receipt, code as i32);
                }
                // All of it ended: nothing calls any more. That a call stayed open outlives its folder.
                let calls = calls_folder(&desk.logs, identity);
                if left_open(&calls) {
                    let _ = std::fs::File::create(desk.logs.join(format!("{identity}.unanswered")));
                }
                let _ = std::fs::remove_dir_all(calls);
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }

    /// A command's state and output, after waiting up to `wait` seconds for its end, or with `calls`, its
    /// folder of calls and how often to look (ms), until one waits there. Without `offset` the answer shows
    /// the end of the output.
    fn status(
        &self,
        desk: &Desk,
        identity: &str,
        offset: Option<u64>,
        wait: u64,
        calls: Option<(&Path, u64)>,
    ) -> Outcome<Value> {
        let called = || calls.is_some_and(|(folder, _)| !waiting_calls(folder).is_empty());
        let begun = Instant::now();
        let deadline = begun + Duration::from_secs(wait.min(WAIT));
        loop {
            let total = written(desk, identity).map_err(unknown)?;
            let (value, _) = read(desk, identity, total).map_err(unknown)?;
            // Ended: the shell has its exit code, and either its output is complete or what it left
            // running still holds the output open.
            if !exit_code(desk, &value).is_null()
                && (value["more"] == false || value["exit_code"].is_null())
                || Instant::now() >= deadline
                || self.stopping.load(Ordering::SeqCst)
                || called()
            {
                break;
            }
            // The next call of a script comes right after the last, or it computes meanwhile.
            let soon = begun.elapsed() < Duration::from_secs(1);
            let pause = calls.filter(|_| soon).map_or(50, |(_, pause)| pause);
            std::thread::sleep(Duration::from_millis(pause));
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
        if called() {
            answer["calls"] = json!(true);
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

    /// Whether the command `job` has network, if `task` started it and its service still knows it.
    fn online(&self, task: Option<Uuid>, by: (Uuid, Uuid), job: &str) -> Option<bool> {
        self.held()
            .started
            .iter()
            .find(|(of, held, _, id, _)| Some(of[0]) == task && *held == by && id == job)
            .map(|(.., network)| *network)
    }

    /// End what a cancelled task and its subtasks started. Answers at once; the processes end in the background.
    fn cancel(&self, task: Uuid) -> usize {
        let found = {
            let mut held = self.held();
            held.cancelled.insert(task);
            held.over(task);
            for browser in held.end(Some(task)) {
                std::thread::spawn(move || close(&browser));
            }
            held.started
                .iter()
                .filter(|(of, _, desk, job, _)| of.contains(&task) && unfinished(&desk.jobs, job))
                .map(|(_, _, desk, job, _)| (desk.clone(), job.clone()))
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
        let browsers = self.held().end(None);
        std::thread::scope(|scope| {
            for desk in &desks {
                scope.spawn(move || desk.jobs.shutdown());
            }
            for browser in &browsers {
                scope.spawn(move || close(browser));
            }
        });
    }

    /// Before she is asked again about a browser the run controls: the port is the run's no longer and the commands
    /// that had it end, so that what she types next is hers alone. Browser, page and sign-in stay. Where a command
    /// cannot be ended for certain, the browser ends instead. Names the port while the browser runs.
    // what an earlier command left inside the page itself (a script of its own) stays with the page.
    fn withdraw(&self, task: Uuid) -> Value {
        let (slot, port, given) = {
            let mut held = self.held();
            let Some(shown) = held.current(task) else {
                return json!({});
            };
            shown.released = false;
            (
                shown.browser.clone(),
                shown.port,
                std::mem::take(&mut shown.given),
            )
        };
        std::thread::scope(|scope| {
            for (desk, job) in &given {
                scope.spawn(move || desk.jobs.stop(job));
            }
        });
        // Over for certain where the process that keeps a command ended by itself: a killed one leaves what it held.
        let over = given.iter().all(|(desk, job)| {
            desk.jobs
                .status(job, 0, true)
                .is_ok_and(|value| value["exit_code"].as_i64().is_some_and(|code| code >= 0))
        });
        if !over {
            // Not in the head of the loop: the lock of `Held` would be held while a browser's lock is taken.
            let ended = self.held().end(Some(task));
            for browser in ended {
                close(&browser);
            }
            return json!({});
        }
        if let Some(browser) = locked(&slot).as_mut()
            && browser.alive()
        {
            // A command that had the port may have taken over where downloads go: hers are saved again.
            browser.save_downloads(false);
            return json!({"port":port});
        }
        json!({})
    }

    /// Her browser for the card of `task` (`view`), and `release` once she is done: from then on the run's commands
    /// get its port.
    fn browser(&self, owner: Uuid, conversation: Uuid, task: Uuid, body: &Value) -> Outcome<Value> {
        if body["release"] == true {
            let Some(slot) = self.held().current(task).map(|shown| shown.browser.clone()) else {
                return Ok(json!({}));
            };
            let mut browser = locked(&slot);
            if !browser.as_mut().is_some_and(Browser::alive) {
                return Ok(json!({}));
            }
            let mut held = self.held();
            let Some(shown) = held
                .current(task)
                .filter(|shown| Arc::ptr_eq(&shown.browser, &slot))
            else {
                return Ok(json!({}));
            };
            shown.released = true;
            return Ok(json!({"port":shown.port}));
        }
        if body["withdraw"] == true {
            return Ok(self.withdraw(task));
        }
        // The reason stays here: it could repeat what she typed.
        let action: Action = serde_json::from_value(body["action"].clone())
            .map_err(|_| Failure::value("Unreadable browser request"))?;
        if matches!(action, Action::Close {}) {
            // Not in the head of the loop: the lock of `Held` would be held while a browser's lock is taken.
            let ended = self.held().end(Some(task));
            for browser in ended {
                close(&browser);
            }
            return Ok(json!({"closed":true}));
        }
        let look = matches!(action, Action::Look { .. });
        let desk = self
            .own_folder(owner, conversation, true)?
            .ok_or_else(|| Failure::value("Folder is missing"))?;
        loop {
            let (slot, port) = {
                let mut held = self.held();
                if held.cancelled.contains(&task) || self.stopping.load(Ordering::SeqCst) {
                    return Err(Failure::http(
                        409,
                        "Der Auftrag wurde beendet. Nichts wurde gestartet.",
                    ));
                }
                match held.current(task) {
                    Some(shown) => (shown.browser.clone(), shown.port),
                    None if look => {
                        held.prune(&self.projects);
                        let port = self.projects.port()?;
                        let browser = Arc::default();
                        held.shown.push(Shown {
                            task,
                            port,
                            released: false,
                            given: Vec::new(),
                            ended: false,
                            browser: Arc::clone(&browser),
                        });
                        (browser, port)
                    }
                    None => return Err(Failure::http(409, NOT_RUNNING)),
                }
            };
            let mut browser = locked(&slot);
            // A simultaneous close ends this look too. Only a browser that died by itself is restarted.
            if !self.held().counts(&slot) {
                return Err(Failure::http(409, NOT_RUNNING));
            }
            if browser.as_mut().is_some_and(|browser| !browser.alive()) {
                self.held().end(Some(task));
                browser.take();
                continue;
            }
            let fresh = browser.is_none();
            if fresh {
                // The scale of her first look is the browser's for as long as it lives.
                let Action::Look { scale, .. } = action else {
                    return Err(Failure::http(409, NOT_RUNNING));
                };
                let language = body["language"].as_str().unwrap_or("en-US");
                let timezone = body["timezone"].as_str();
                match Browser::start(&desk.folder, port, scale, language, timezone) {
                    Ok(started) => *browser = Some(started),
                    Err(error) => {
                        eprintln!("lumen-backend computer: browser: {error}");
                        self.held().end(Some(task));
                        return Err(Failure::http(409, NOT_STARTED));
                    }
                }
            }
            let Some(browser) = browser.as_mut() else {
                return Err(Failure::http(409, NOT_RUNNING));
            };
            match &action {
                Action::Look { width, height, .. } => {
                    let url = body["url"]
                        .as_str()
                        .ok_or_else(|| Failure::value("Missing request field"))?;
                    if !browser.look(*width, *height, url) {
                        return Err(Failure::http(409, NOT_OPENED));
                    }
                }
                other => browser.act(other),
            }
            return browser
                .view(fresh)
                .ok_or_else(|| Failure::http(409, NO_PICTURE));
        }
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
            let task = identity("task")?;
            let mut held = self.held();
            held.over(task);
            // The run itself ended: nobody takes the calls of its commands any more, and what waits is told. Her
            // browser ends with it, and what she signed in to with that.
            if body["ended"] == true {
                for browser in held.end(Some(task)) {
                    std::thread::spawn(move || close(&browser));
                }
                for (of, _, desk, job, _) in &held.started {
                    if of[0] == task {
                        let _ = std::fs::remove_dir_all(calls_folder(&desk.logs, job));
                    }
                }
            }
            drop(held);
            return Ok(json!({}));
        }
        let (owner, conversation) = (identity("owner")?, identity("conversation")?);
        let wait = body["wait"].as_u64();
        let job = body["id"].as_str().unwrap_or_default();
        match operation {
            "browser" => self.browser(owner, conversation, identity("task")?, body),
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
                let name = identity("job").ok().map(|id| id.simple().to_string());
                // A folder only looks write into (`look`): nobody reads their old output, one per look.
                if body["sweep"] == true {
                    desk.jobs.prune(crate::coderun::projects::cutoff());
                }
                let network = body["network"] == true;
                let (job, port) = self.start(
                    &desk,
                    started_by,
                    command,
                    network,
                    body["transient"] == true,
                    name.as_deref(),
                )?;
                let calls = desk
                    .project
                    .is_none()
                    .then(|| calls_folder(&desk.logs, &job));
                let calls = calls.as_deref().map(|folder| (folder, 50));
                let mut answer = self.status(&desk, &job, None, wait.unwrap_or(30), calls)?;
                answer["port"] = json!(port);
                Ok(answer)
            }
            // A run that restarted asks what became of a command it named. From here on that name is not started
            // any more, so a command that is not known now never starts.
            "lost" => {
                let name = identity("id")?.simple().to_string();
                {
                    // A start under way holds this lock: once it is free, its job is known.
                    let _held = self.held();
                    std::fs::DirBuilder::new()
                        .recursive(true)
                        .mode(0o700)
                        .create(self.root.join("refused"))?;
                    // one empty file for each command asked about after a restart; never cleared away.
                    std::fs::File::create(self.refused(&name))?;
                }
                match self.desk(body, owner, conversation, false)? {
                    Some(desk) if desk.jobs.known(&name) => {
                        let answer = self.status(&desk, &name, None, 0, None)?;
                        // A command on a system of her own goes on without the broker: cut off says nothing there.
                        let cut = !answer["interrupted"].is_null() && desk.project == Some(true);
                        Ok(if cut { json!({}) } else { answer })
                    }
                    Some(desk) if desk.jobs.gone(&name) => Ok(json!({"gone":true})),
                    _ => Ok(json!({"never":true})),
                }
            }
            "status" => {
                let desk = self.desk(body, owner, conversation, false)?;
                match desk {
                    desk if job.is_empty() => Ok(self.list(desk.as_deref())),
                    Some(desk) => {
                        // Calls are only ever taken by the task that started the command.
                        let task = identity("task").ok();
                        let calls = self
                            .online(task, (owner, conversation), job)
                            .map(|_| calls_folder(&desk.logs, job));
                        let offset = body["offset"].as_u64();
                        let calls = calls.as_deref().map(|folder| (folder, 50));
                        self.status(&desk, job, offset, wait.unwrap_or(0), calls)
                    }
                    None => Err(unknown(Failure::http(410, ""))),
                }
            }
            // The next call of a command this task started, after handing it the answer to the one before.
            "call" => {
                let task = identity("task")?;
                let desk = self
                    .desk(body, owner, conversation, false)?
                    .ok_or_else(|| unknown(Failure::http(410, "")))?;
                let online = self.online(Some(task), (owner, conversation), job);
                let calls = online.map(|_| calls_folder(&desk.logs, job));
                if let (Some(calls), Some(request)) = (&calls, body["request"].as_str()) {
                    deliver(calls, request, &body["result"]);
                }
                let take = body["take"] == true;
                let offset = body["offset"].as_u64();
                let listen = calls.as_deref().filter(|_| take);
                // A script makes many calls one after the other: here it is heard soon.
                let quick = listen.map(|folder| (folder, 5));
                let deadline = Instant::now() + Duration::from_secs(wait.unwrap_or(0));
                let mut answer = loop {
                    let left = deadline.saturating_duration_since(Instant::now());
                    let mut answer =
                        self.status(&desk, job, offset, left.as_secs_f64().ceil() as u64, quick)?;
                    // A command that ended is not waiting for anything.
                    let running = answer["running"] == true;
                    match listen.filter(|_| running).and_then(next_call) {
                        Some(call) => answer["call"] = call,
                        // Only calls that could not be read waited, and they are answered: listen on.
                        None if answer["calls"] == true && running && !left.is_zero() => {
                            // Should a command have shut its folder, its call stays: not asked without pause.
                            std::thread::sleep(Duration::from_millis(5));
                            continue;
                        }
                        None => {}
                    }
                    break answer;
                };
                answer["online"] = json!(online == Some(true));
                if body["unanswered"] == true {
                    // The folder first: `watch` notes it before it takes the folder away.
                    answer["unanswered"] = json!(
                        left_open(&calls_folder(&desk.logs, job))
                            || desk.logs.join(format!("{job}.unanswered")).exists()
                    );
                }
                Ok(answer)
            }
            "stop" => {
                // What still runs is ended without opening its folder again: a command may keep that shut.
                let running = self
                    .held()
                    .started
                    .iter()
                    .find(|(_, by, _, id, _)| *by == (owner, conversation) && id == job)
                    .map(|(_, _, desk, ..)| desk.clone());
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
        // A whole result goes to a command (`call`): what a receipt keeps, escaped.
        .route(
            "/{operation}",
            post(route).layer(axum::extract::DefaultBodyLimit::max(8 << 20)),
        )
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

/// No turn of the conversation `of` (an SQL expression) is that of an automation's step, and none of `family` was
/// asked by a program while nobody watched, beside what she confirmed since (`confirmed`, $3).
fn unprompted(of: &str, family: &str) -> String {
    format!(
        "NOT EXISTS(SELECT 1 FROM tasks c WHERE c.id={of} AND starts_with(c.idempotency_key,'block:'))
             AND NOT EXISTS(SELECT 1 FROM tasks u WHERE {family} AND u.asked AND NOT u.watched AND NOT coalesce(u.device_confirmation_expired AND u.tool_device_id=ANY($3),false))"
    )
}

/// `her_run` for the run a routine would start without a watcher, before there is one: its look runs only then
/// (`look`). The routine is hers alone, and a wake's conversation no other than its runs may use her computer in.
pub(crate) async fn hers_unwatched(
    tx: &mut RequestTransaction,
    routine: Uuid,
) -> Result<bool, ApiError> {
    let user = tx.session.id;
    let confirmed = crate::task_create::confirmed_desktops(tx).await?;
    let sql = format!(
        "SELECT EXISTS(SELECT 1 FROM routines r WHERE r.id=$1 AND r.user_id=$2 AND {hers} AND {unprompted})",
        hers = crate::outflow::hers("r.data_owner"),
        unprompted = unprompted(
            "r.wake_conversation",
            "u.id IN (SELECT lumen_family(c.id) FROM (SELECT id FROM tasks WHERE conversation_id=r.wake_conversation LIMIT 1) c)"
        ),
    );
    Ok(sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
        .bind(routine)
        .bind(user)
        .bind(confirmed)
        .fetch_one(tx.connection())
        .await?)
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
    // only until she confirms it again (`confirmed_desktops`). No turn in the conversation of an automation's step is
    // such a run: what goes on there after her yes may no more than the step itself.
    let confirmed = crate::task_create::confirmed_desktops(tx).await?;
    let sql = format!(
        "SELECT t.watched,t.actor_id=$2 AND coalesce(t.initiator_id,t.actor_id)=t.actor_id AND CASE WHEN t.watched THEN t.routine_id IS NULL
           ELSE NOT lumen_awaited(t)
             AND EXISTS(SELECT 1 FROM routines r WHERE r.id=t.routine_id AND r.user_id=$2 AND {hers})
             AND {unprompted}
           END,t.conversation_id FROM tasks t WHERE t.id=$1",
        hers = crate::outflow::hers("r.data_owner"),
        unprompted = unprompted("t.conversation_id", "u.id IN (SELECT lumen_family(t.id))"),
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
        .watched()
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
/// runs. `ended`: `task` itself ran to its end. A computer that cannot be reached keeps none past its own restart.
pub(crate) async fn over(task: Uuid, ended: bool) {
    let _ = ask("over", &json!({ "task": task, "ended": ended }), 5).await;
}

/// `lumen_computer_run|status|stop`: the shell of this conversation. A run and the subtasks it handed
/// work to share one folder; in a Code conversation it is the project folder.
/// What the computer says became of the command of `call`, which was for the folder `desk` names; from then on it never
/// starts it (`lost`). None where it does not answer. After an update it may start beside the worker: until `until` it
/// is asked again.
pub(crate) async fn lost(
    actor: Uuid,
    call: Uuid,
    desk: &Value,
    until: tokio::time::Instant,
) -> Option<Value> {
    let body = json!({"owner":actor,"conversation":desk["conversation"],"project":desk["project"],"id":call.simple().to_string()});
    loop {
        match ask("lost", &body, 20).await {
            Err(error) if error.1 == DOWN.1 && tokio::time::Instant::now() < until => {
                tokio::time::sleep(Duration::from_millis(500)).await
            }
            answer => return answer.ok(),
        }
    }
}

/// What a run that restarted hears of the command of a call that was looked up (`taskexec_resume`).
pub(crate) fn told(row: &Value) -> Option<String> {
    // A command's name is that of its call.
    let id = row["id"].as_str()?.replace('-', "");
    Some(match row["result"]["settled"].as_str()? {
        "running" => format!(
            "The command WAS started and was still running when Lumen looked (id {id}): lumen_computer_status with this id shows its output and waits for its end, lumen_computer_stop ends it. Do not start it again while it runs."
        ),
        "ended" => format!(
            "The command WAS run and ended with exit code {} (id {id}): lumen_computer_status with this id shows its output. Make it again only where the work needs it.",
            row["result"]["exit_code"]
        ),
        "cut" => format!(
            "The command was started and then interrupted by a restart of the computer (id {id}); what it had done stays, and lumen_computer_status with this id shows its output. Start it again if it is still needed."
        ),
        "gone" => format!(
            "The command WAS run (id {id}); its output is no longer kept. Make it again only where the work needs it."
        ),
        "stopping" => "The stop was under way when the server restarted: whether it reached the command was not looked up. Stopping it again does no harm; lumen_computer_status shows whether it still runs.".to_owned(),
        "never" if row["name"] == "lumen_computer_run" => {
            "Not carried out: the command never started. Call it again if it is still needed."
                .to_owned()
        }
        _ => return None,
    })
}

/// What a later run hears of a call that was looked up and did not simply run to its end; without the command's id,
/// which answers in its own conversation only.
pub(crate) fn later(row: &Value) -> Option<&'static str> {
    Some(match row["result"]["settled"].as_str()? {
        "running" => "started, and still running when Lumen looked.",
        "cut" => "started, then cut off by a restart of the computer.",
        "stopping" => "sent before a restart; whether it reached the command was not looked up.",
        _ => return None,
    })
}

/// A command's id as the model reads it, with the person's computer where it ran there: `lumen_computer_status` needs
/// both.
pub(crate) fn job(arguments: &Value, id: &str) -> String {
    match elsewhere(arguments).and_then(|computer| Uuid::parse_str(computer).ok()) {
        Some(computer) => format!("{id} (computer {computer})"),
        None => id.to_owned(),
    }
}

/// Where to look, for a command whose outcome stayed unclear.
pub(crate) fn hint(row: &Value) -> Option<String> {
    let id = job(&row["arguments"], &row["id"].as_str()?.replace('-', ""));
    (row["name"] == "lumen_computer_run")
        .then(|| format!(" lumen_computer_status with id {id} shows what became of the command."))
}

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
    if call.name == HAND_OVER {
        return hand_over(database, call, proof).await;
    }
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
    // The command is named after its receipt, so that a run that restarts can ask what became of it.
    if operation == "run"
        && let Some(receipt) = call.receipt()
    {
        body["job"] = json!(receipt.simple().to_string());
        call.note(json!({"desk":{"conversation":conversation,"project":body["project"]}}))
            .await?;
    }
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

// ---- the browser she operates herself (Zielbild 149) ----

pub(crate) const HAND_OVER: &str = "lumen_computer_hand_over";
const NOT_HERS: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Den Browser übergibst du nur in ihrem eigenen Gespräch, dem sie zuschaut: nicht in Teilaufträgen, Routinen, Weckern, geteilten Gesprächen und Code-Projekten. Nichts wurde geöffnet. Sag ihr, was sie selbst tun muss.",
);
const NO_ADDRESS: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Der Browser öffnet nur eine vollständige https-Adresse. Nichts wurde geöffnet.",
);
const HANDOVER_ASKED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Noch nicht übergeben: Die Person wird jetzt gebeten, den Browser in Lumen selbst zu bedienen, und der Lauf wartet bis zu sieben Tage. Beende diesen Schritt. Nach ihrer Antwort rufe lumen_computer_hand_over mit denselben Angaben erneut auf.",
);
const HANDOVER_LOST: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Es läuft kein Browser, den die Person bedient hat (nie geöffnet, neu gestartet oder nach einer Stunde beendet): Eine Anmeldung darin ist weg. Sie wird jetzt erneut gefragt, der Lauf wartet. Beende diesen Schritt und rufe lumen_computer_hand_over nach ihrer Antwort erneut auf.",
);
const HANDOVER_REFUSED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Nicht übergeben: Sie hat den Browser in diesem Lauf nicht zurückgegeben (abgelehnt oder nicht beantwortet). Frage nicht erneut und sag ihr, was nicht getan wurde. Hat sie einen verbundenen Rechner mit einem Browser-Programm, geht es dort.",
);

/// `lumen_computer_hand_over`: the card that waits for her, and once she is done the port of the browser she used.
async fn hand_over(
    database: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let task = call.task_id().ok_or_else(invalid)?;
    let receipt = receipt(proof)?;
    let (watched, own, conversation) = her_run(&mut call.request, task).await?;
    if !watched || !own || crate::code_tools::folder(&mut call, task).await?.is_some() {
        return Err(NOT_HERS);
    }
    let url = call.arguments["url"]
        .as_str()
        .and_then(|url| reqwest::Url::parse(url).ok())
        .filter(|url| url.scheme() == "https" && url.host_str().is_some())
        .ok_or(NO_ADDRESS)?;
    let reason = call.arguments["reason"]
        .as_str()
        .unwrap_or_default()
        .to_owned();
    // The browser of her last „Fertig“ runs no more.
    let mut lost = false;
    match crate::tool_approval::handover(&mut call).await? {
        Some((_, state, _)) if state == "declined" || state == "expired" => {
            return Err(HANDOVER_REFUSED);
        }
        Some((_, state, _)) if state == "pending" => return Err(HANDOVER_ASKED),
        // She was done with one. The first call since gets its port, a later one asks her again and takes the port
        // back first.
        Some((card, _, taken)) => {
            let operation = if taken { "withdraw" } else { "release" };
            let mut body =
                json!({"owner":call.request.session.id,"conversation":conversation,"task":task});
            body[operation] = json!(true);
            let (next, answer) =
                crate::tool::unlocked(database, call, proof, ask("browser", &body, 30)).await?;
            call = next;
            let port = answer["port"].as_u64();
            if !taken {
                crate::tool_approval::handed(&mut call.request, card, receipt).await?;
                if let Some(port) = port {
                    call.finish().await?;
                    return Ok(json!({"handed_back":true,"browser_port":port,
                        "next":"She says she is done. Commands you start from now on have $BROWSER_PORT: drive that browser over DevTools there, do not start another for this site. First check that the page is signed in; if it is not, say so or hand over again. What it downloads lands in Downloads/ of your folder. Send, buy, change or delete only if the task asks for it, else ask her first. Never ask for or type a password."}));
                }
            }
            lost = port.is_none();
        }
        None => {}
    }
    crate::tool_approval::hand_over(&mut call, receipt, url.as_str(), &reason, lost).await?;
    call.finish().await?;
    Err(if lost { HANDOVER_LOST } else { HANDOVER_ASKED })
}

const NO_CARD: ApiError = ApiError(StatusCode::NOT_FOUND, "Diese Frage wartet nicht mehr.");
const NO_VIEW: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Lumens Rechner ist gerade nicht erreichbar. Versuch es gleich noch einmal.",
);

/// A refusal or expiry ends her browser even if another window looked after her last close.
pub(crate) async fn close_browser(task: Uuid, owner: Uuid, conversation: &Value) {
    let body =
        json!({"owner":owner,"conversation":conversation,"task":task,"action":Action::Close {}});
    if ask("browser", &body, 5).await.is_err() {
        eprintln!("lumen-backend computer: could not confirm browser close");
    }
}

/// `POST /api/tasks/{task}/approvals/tool/{id}/browser`: her own hands on the browser of her open card, one action a
/// request. What she types goes to that browser and nowhere else: no receipt, no log, no error text.
pub async fn view(
    State(db): State<Database>,
    Address((task, id)): Address<(Uuid, Uuid)>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, window) = crate::proposal_api::begin_step(&db, &headers, &Method::POST).await?;
    // A browser of hers, nothing paired: what the page shows is for her eyes.
    if window || tx.session.device != Device::Browser {
        return Err(NO_CARD);
    }
    // A task that is not hers reads as no question.
    crate::task_read::result_area(&mut tx, task, db.origin(), "tasks")
        .await
        .map_err(|error| match error.0 {
            StatusCode::FORBIDDEN => NO_CARD,
            _ => error,
        })?;
    // Not the reason: it could repeat what she typed.
    let action: Action = serde_json::from_value(body).map_err(|_| invalid())?;
    let card: Option<(String, Uuid)> = sqlx::query_as("SELECT c.confirmation->>'url',t.conversation_id FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE c.id=$1 AND c.task_id=$2 AND c.actor_id=lumen_uid() AND c.name=$3 AND c.decision_state='pending' AND c.decision_expires>clock_timestamp() AND t.state='waiting_approval' AND t.generation=c.decision_generation")
        .bind(id)
        .bind(task)
        .bind(HAND_OVER)
        .fetch_optional(tx.connection())
        .await?;
    let (url, conversation) = card.ok_or(NO_CARD)?;
    let language = if crate::english::chosen(&mut tx).await? {
        "en-US"
    } else {
        "de-DE"
    };
    let timezone: Option<String> = sqlx::query_scalar::<_, Option<String>>(
        "SELECT delivery->>'timezone' FROM notification_preferences WHERE user_id=lumen_uid()",
    )
    .fetch_optional(tx.connection())
    .await?
    .flatten();
    let owner = tx.session.id;
    tx.commit().await?;
    let body = json!({"owner":owner,"conversation":conversation,"task":task,"url":url,"language":language,"timezone":timezone,"action":action});
    let reply = ask("browser", &body, 60).await;
    // A look let in just before she refused may have started a browser after the close. After her "done" (`queued`)
    // the run needs it.
    if reply.as_ref().map_or(true, |view| view["fresh"] == true) {
        let mut tx = db.mcp_actor(owner).await?;
        let over: Option<bool> = sqlx::query_scalar("SELECT decision_state NOT IN ('pending','queued') FROM assistant_tool_calls WHERE id=$1 AND actor_id=lumen_uid()")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
        tx.commit().await?;
        if over.unwrap_or(true) {
            close_browser(task, owner, &json!(conversation)).await;
            return Err(NO_CARD);
        }
    }
    match reply {
        Ok(view) => Ok(Json(view)),
        Err(error) if error.0 == StatusCode::CONFLICT => Err(error),
        Err(_) => Err(NO_VIEW),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_folder_named_like_a_call_is_not_waited_for_and_a_link_is_answered() {
        let folder = std::env::temp_dir().join(format!("lumen-calls-{}", Uuid::new_v4().simple()));
        let [file, dir, link] = ["a", "b", "c"].map(|c| c.repeat(32));
        std::fs::create_dir_all(folder.join(format!("{dir}.call"))).unwrap();
        std::fs::write(folder.join(format!("{file}.call")), "{}").unwrap();
        std::os::unix::fs::symlink("/nowhere", folder.join(format!("{link}.call"))).unwrap();
        assert_eq!(waiting_calls(&folder), [file, link]);
        std::fs::remove_dir_all(folder).unwrap();
    }
}
