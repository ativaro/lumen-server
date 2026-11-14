//! Controller-only SSH execution. Project processes never receive SSH credentials.
//!
//! `lumen-backend code-ssh-command <command>` is the process behind one project job: it sends the
//! changed project files to the selected target, lets the target's agent run the command, and takes
//! over only a verified result.
use super::{
    Failure, Outcome, evidence,
    targets::{Registry, arguments},
    transfer::{self, MAX_BYTES, Manifest},
};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    io::{Read, Seek, Write},
    path::{Path, PathBuf},
    process::{Child, ChildStdin, Command, Stdio},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant, SystemTime},
};

/// The agent and its transfer module run as Python on the target, which only has to provide Python 3.11.
const AGENT: &str = include_str!("../../../server/code_ssh_agent.py");
const AGENT_TRANSFER: &str = include_str!("../../../server/code_transfer.py");
const GIT_ACTIONS: &str = include_str!("../../../server/code_git_actions.py");
const PULL_REQUESTS: &str = include_str!("../../../server/code_pull_requests.py");
const LIMIT: usize = 16 * 1024 * 1024;

fn value(detail: &str) -> Failure {
    Failure::value(detail)
}

fn now() -> f64 {
    SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_or(0.0, |time| time.as_secs_f64())
}

fn hash(text: &str) -> String {
    Sha256::digest(text.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// The shell command that validates and runs one Git action on the target.
pub(crate) fn git_action(payload: &Value) -> Outcome<String> {
    const FIELDS: [&str; 11] = [
        "operation",
        "branch",
        "base",
        "expected_head",
        "tree",
        "message",
        "remote",
        "remote_head",
        "provider",
        "title",
        "body",
    ];
    const OPERATIONS: [&str; 9] = [
        "inspect",
        "branch",
        "review",
        "commit",
        "remote",
        "prepare_push",
        "push",
        "pr_inspect",
        "pr_create",
    ];
    let text = |name: &str| match payload.get(name) {
        None => Some(""),
        Some(value) => value.as_str(),
    };
    let object_id = |name: &str| {
        text(name).is_some_and(|id| {
            matches!(id.len(), 0 | 40 | 64)
                && id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        })
    };
    let valid = payload
        .as_object()
        .is_some_and(|fields| fields.keys().all(|name| FIELDS.contains(&name.as_str())))
        && text("operation").is_some_and(|operation| OPERATIONS.contains(&operation))
        && ["branch", "base"]
            .iter()
            .all(|name| text(name).is_some_and(|value| value.chars().count() <= 200))
        && [
            ("message", 4000),
            ("remote", 2048),
            ("provider", 16),
            ("title", 300),
            ("body", 30000),
        ]
        .iter()
        .all(|(name, limit)| {
            text(name).is_some_and(|value| value.chars().count() <= *limit && !value.contains('\0'))
        })
        && ["expected_head", "tree", "remote_head"]
            .iter()
            .all(|name| object_id(name));
    if !valid {
        return Err(value("Ungültige Git-Aktion."));
    }
    let mut source = GIT_ACTIONS.to_owned();
    if payload["operation"]
        .as_str()
        .is_some_and(|operation| operation.starts_with("pr_"))
    {
        source = format!(
            "import sys, types, base64\nm=types.ModuleType(\"code_pull_requests\")\nexec(base64.b64decode(\"{}\").decode(),m.__dict__)\nsys.modules[\"code_pull_requests\"]=m\n{source}",
            STANDARD.encode(PULL_REQUESTS)
        );
    }
    Ok(super::join(&[
        "python3",
        "-I",
        "-c",
        &source,
        &super::python(payload),
    ]))
}

struct Agent {
    child: Child,
    input: Arc<Mutex<Option<ChildStdin>>>,
    cancelled: Arc<AtomicBool>,
}

impl Agent {
    fn send(&self, data: &[u8]) -> Outcome<()> {
        let mut input = self.input.lock().expect("agent input");
        let stream = input
            .as_mut()
            .ok_or_else(|| value("SSH transfer interrupted"))?;
        stream.write_all(data)?;
        Ok(())
    }
    fn flush(&self) -> Outcome<()> {
        if let Some(stream) = self.input.lock().expect("agent input").as_mut() {
            stream.flush()?;
        }
        Ok(())
    }
}

/// Ask the agent to stop the command; the result transfer still runs.
fn cancel(input: &Mutex<Option<ChildStdin>>, cancelled: &AtomicBool) {
    if !cancelled.swap(true, Ordering::SeqCst)
        && let Some(stream) = input.lock().expect("agent input").as_mut()
    {
        let _ = stream.write_all(b"!");
        let _ = stream.flush();
    }
}

fn exact(source: &mut impl Read, size: usize) -> Outcome<Vec<u8>> {
    let mut output = vec![0; size];
    source
        .read_exact(&mut output)
        .map_err(|_| value("SSH transfer interrupted"))?;
    Ok(output)
}

fn sized(source: &mut impl Read, limit: usize, error: &str) -> Outcome<Vec<u8>> {
    let size = u32::from_be_bytes(exact(source, 4)?.try_into().expect("four bytes")) as usize;
    if size > limit {
        return Err(value(error));
    }
    exact(source, size)
}

fn manifest(value: &Value) -> Option<Manifest> {
    Some(
        value
            .as_object()?
            .iter()
            .map(|(name, entry)| (name.clone(), entry.clone()))
            .collect(),
    )
}

struct Run {
    root: PathBuf,
    receipt_path: Option<PathBuf>,
    receipt: Map<String, Value>,
}

impl Run {
    fn record(&mut self, fields: Value) -> Outcome<()> {
        for (name, field) in fields.as_object().into_iter().flatten() {
            self.receipt.insert(name.clone(), field.clone());
        }
        match &self.receipt_path {
            Some(path) => evidence::save(path, &Value::Object(self.receipt.clone())),
            None => Ok(()),
        }
    }

    fn exchange(&mut self, agent: &mut Agent, header: &Value) -> Outcome<i32> {
        let mut output = agent
            .child
            .stdout
            .take()
            .ok_or_else(|| value("SSH transfer interrupted"))?;
        let folder = self
            .root
            .parent()
            .ok_or_else(|| value("Invalid project path"))?
            .to_path_buf();
        let mut archive = tempfile::tempfile_in(&folder)?;
        let raw = super::python(header).into_bytes();
        agent.send(&[&(raw.len() as u32).to_be_bytes()[..], &raw].concat())?;
        agent.flush()?;
        if exact(&mut output, 1)? != b"B" {
            return Err(value("Missing SSH cache manifest"));
        }
        let previous: Value =
            serde_json::from_slice(&sized(&mut output, LIMIT, "SSH cache manifest too large")?)
                .map_err(|_| value("Missing SSH cache manifest"))?;
        let previous = manifest(&previous).ok_or_else(|| value("Missing SSH cache manifest"))?;
        let before = transfer::snapshot(&self.root, &mut archive, true, Some(&previous), false)?;
        archive.flush()?;
        let size = archive.metadata()?.len();
        self.record(
            json!({"state":"running","input":evidence::fingerprint(&before),"uploaded_bytes":size}),
        )?;
        archive.rewind()?;
        let listing = super::python(&json!(before)).into_bytes();
        if listing.len() > LIMIT {
            return Err(value("Input manifest too large"));
        }
        agent.send(
            &[
                &(listing.len() as u32).to_be_bytes()[..],
                &listing,
                &size.to_be_bytes(),
            ]
            .concat(),
        )?;
        let mut buffer = vec![0; 65536];
        loop {
            let read = archive.read(&mut buffer)?;
            if read == 0 {
                break;
            }
            agent.send(&buffer[..read])?;
        }
        agent.flush()?;
        let (mut metadata, mut count) = (None, 0u64);
        let mut result = tempfile::tempfile_in(&folder)?;
        loop {
            let kind = exact(&mut output, 1)?[0];
            let data = sized(&mut output, LIMIT, "Invalid SSH response")?;
            match kind {
                b'O' => {
                    let mut stdout = std::io::stdout().lock();
                    stdout.write_all(&data)?;
                    stdout.flush()?;
                }
                b'M' if metadata.is_none() => {
                    metadata = Some(
                        serde_json::from_slice::<Value>(&data)
                            .map_err(|_| value("Invalid SSH result metadata"))?,
                    );
                }
                b'M' => return Err(value("Duplicate SSH result")),
                b'A' => {
                    count += data.len() as u64;
                    if count > MAX_BYTES + 64 * 1024 * 1024 {
                        return Err(value("SSH result budget exceeded"));
                    }
                    result.write_all(&data)?;
                }
                b'F' => return Err(value(&String::from_utf8_lossy(&data))),
                b'E' => break,
                _ => return Err(value("Unknown SSH response")),
            }
        }
        let metadata = metadata.ok_or_else(|| value("Missing SSH result"))?;
        let code = metadata["exit_code"]
            .as_i64()
            .filter(|code| (-255..=255).contains(code));
        let after = manifest(&metadata["manifest"]);
        let (Some(code), Some(after), true) = (
            code,
            after,
            metadata
                .as_object()
                .is_some_and(|fields| fields.len() == 3 && fields.contains_key("cache_reused")),
        ) else {
            return Err(value("Invalid SSH result metadata"));
        };
        agent.input.lock().expect("agent input").take();
        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            match agent.child.try_wait()? {
                Some(status) if status.success() => break,
                Some(_) => return Err(value("SSH command failed")),
                None if Instant::now() > deadline => return Err(value("SSH command failed")),
                None => std::thread::sleep(Duration::from_millis(20)),
            }
        }
        result.rewind()?;
        let directory = tempfile::Builder::new()
            .prefix(".ssh-result-")
            .tempdir_in(&folder)?;
        transfer::unpack(&mut result, directory.path())?;
        let transferred = transfer::snapshot(directory.path(), std::io::sink(), true, None, true)?;
        if transfer::delta_manifest(&before, &after) != transferred {
            return Err(value("SSH result digest mismatch"));
        }
        let conflicts = transfer::receive(
            &self.root,
            directory.path(),
            &before,
            &after,
            &uuid::Uuid::new_v4().simple().to_string(),
        )?;
        self.record(json!({
            "output":evidence::fingerprint(&after),
            "conflicts":conflicts,
            "downloaded_bytes":count,
            "cache_reused":metadata["cache_reused"],
        }))?;
        if !conflicts.is_empty() {
            self.record(json!({"state":"conflict","exit_code":124,"finished":now()}))?;
            println!(
                "\n[Lumen: local changes preserved; conflicting outputs are in .lumen-results: {}]",
                conflicts.join(", ")
            );
            return Ok(124);
        }
        let code = if agent.cancelled.load(Ordering::SeqCst) {
            130
        } else if code >= 0 {
            code as i32
        } else {
            128 - code as i32
        };
        self.record(json!({"state":"complete","exit_code":code,"finished":now()}))?;
        Ok(code)
    }
}

fn run(
    command: &str,
    on_start: impl FnOnce(Arc<Mutex<Option<ChildStdin>>>, Arc<AtomicBool>),
) -> Outcome<i32> {
    let variable =
        |name: &str| std::env::var(name).map_err(|_| value("Missing SSH execution setting"));
    let root = PathBuf::from(variable("LUMEN_CODE_DIRECTORY")?);
    let identity = variable("LUMEN_CODE_SSH_TARGET")?;
    // This path is controller-authored; the engine cannot select a credential or host.
    let owner = root
        .parent()
        .and_then(Path::parent)
        .and_then(Path::file_name)
        .and_then(|name| name.to_str())
        .ok_or_else(|| value("Invalid project path"))?;
    // A managed target's key and host key are RAM files owned by this registry: it has to outlive the SSH process.
    let registry = Registry::from_environment();
    let target = registry
        .targets(owner)?
        .remove(&identity)
        .ok_or_else(|| value("SSH target no longer available"))?;
    let modules = super::python(&json!({"code_transfer":AGENT_TRANSFER,"code_ssh_agent":AGENT}));
    let bootstrap = format!(
        "import sys,types,base64,json; modules=json.loads(base64.b64decode('{}')); m=types.ModuleType('code_transfer');sys.modules['code_transfer']=m;exec(modules['code_transfer'],m.__dict__);exec(compile(modules['code_ssh_agent'],'<lumen-ssh-agent>','exec'),{{'__name__':'__main__'}})",
        STANDARD.encode(modules)
    );
    let resolved = std::fs::canonicalize(&root)?;
    let directory = std::env::current_dir()?
        .strip_prefix(&root)
        .map_err(|_| value("Foreign command directory"))?
        .to_string_lossy()
        .into_owned();
    let header = json!({
        "root":target["root"],
        "cache":hash(&format!("{}{}", resolved.display(), super::python(&target))),
        "command":command,
        "directory":directory,
        "ports":serde_json::from_str::<Value>(&variable("LUMEN_CODE_PORTS")?).map_err(|_| value("Invalid project ports"))?,
    });
    let mut run = Run {
        root,
        receipt_path: std::env::var_os("LUMEN_CODE_RECEIPT").map(PathBuf::from),
        receipt: Map::new(),
    };
    run.record(json!({"target":identity,"state":"connecting","started":now()}))?;
    let mut child = Command::new("ssh")
        .args(arguments(&target))
        .arg(super::join(&["python3", "-u", "-c", &bootstrap]))
        .env_clear()
        .envs([
            ("PATH", "/usr/local/bin:/usr/bin:/bin"),
            ("HOME", "/nonexistent"),
            ("LANG", "C.UTF-8"),
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let input = Arc::new(Mutex::new(child.stdin.take()));
    let cancelled = Arc::new(AtomicBool::new(false));
    on_start(input.clone(), cancelled.clone());
    let mut agent = Agent {
        child,
        input,
        cancelled,
    };
    let outcome = run.exchange(&mut agent, &header);
    if matches!(
        run.receipt.get("state").and_then(Value::as_str),
        Some("connecting" | "running")
    ) {
        let _ = run.record(json!({"state":"interrupted","finished":now()}));
    }
    cancel(&agent.input, &agent.cancelled);
    let deadline = Instant::now() + Duration::from_secs(4);
    while matches!(agent.child.try_wait(), Ok(None)) {
        if Instant::now() > deadline {
            let _ = agent.child.kill();
            let _ = agent.child.wait();
            break;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    outcome
}

/// The whole job process; SIGTERM and SIGINT ask the target to stop the command.
pub async fn command(command: String) -> i32 {
    use tokio::signal::unix::{SignalKind, signal};
    let (started, handles) = tokio::sync::oneshot::channel();
    let work = tokio::task::spawn_blocking(move || {
        run(&command, |input, cancelled| {
            let _ = started.send((input, cancelled));
        })
    });
    tokio::spawn(async move {
        let (Ok(mut terminate), Ok(mut interrupt), Ok((input, cancelled))) = (
            signal(SignalKind::terminate()),
            signal(SignalKind::interrupt()),
            handles.await,
        ) else {
            return;
        };
        loop {
            tokio::select! {
                _ = terminate.recv() => {}
                _ = interrupt.recv() => {}
            }
            tokio::task::block_in_place(|| cancel(&input, &cancelled));
        }
    });
    match work.await {
        Ok(Ok(code)) => code,
        _ => {
            println!(
                "[Lumen: SSH execution or verified result transfer failed. No local build was started.]"
            );
            125
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn git_actions_are_validated_and_quoted_for_the_target_shell() {
        let command = git_action(&json!({"operation":"inspect"})).expect("inspect");
        assert!(
            command.starts_with("python3 -I -c 'import json")
                || command.starts_with("python3 -I -c '\"\"\"")
        );
        assert!(command.ends_with(" '{\"operation\": \"inspect\"}'"));
        let pull = git_action(&json!({"operation":"pr_inspect","provider":"github"}))
            .expect("pull request");
        assert!(pull.contains("types.ModuleType(\"code_pull_requests\")"));
        for payload in [
            json!({"operation":"delete"}),
            json!({"operation":"branch","branch":"x".repeat(201)}),
            json!({"operation":"commit","expected_head":"abc"}),
            json!({"operation":"commit","message":"a\0b"}),
            json!({"operation":"inspect","extra":1}),
            json!({"operation":"branch","branch":7}),
        ] {
            assert!(git_action(&payload).is_err(), "{payload}");
        }
        assert_eq!(super::super::quote("a'b c"), "'a'\"'\"'b c'");
        assert_eq!(
            super::super::join(&["python3", "-u", "x y"]),
            "python3 -u 'x y'"
        );
    }

    #[test]
    fn protocol_frames_are_bounded() {
        let mut frame = &[0u8, 0, 0, 3, b'a', b'b', b'c'][..];
        assert_eq!(sized(&mut frame, 3, "too large").expect("frame"), b"abc");
        let mut large = &[0u8, 0, 0, 4, 1, 2, 3, 4][..];
        assert!(sized(&mut large, 3, "too large").is_err());
        let mut short = &[0u8, 0, 0, 9, 1][..];
        assert!(sized(&mut short, 16, "too large").is_err());
    }
}
