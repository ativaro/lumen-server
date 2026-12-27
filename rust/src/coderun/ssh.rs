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

const LIMIT: usize = 16 * 1024 * 1024;
/// The targets the agent is built for, as `uname -m` names them.
const ARCHITECTURES: [&str; 2] = ["x86_64", "aarch64"];
/// The build folder and the agent's cache in it must be real folders only this account can enter.
const PRIVATE: &str = r#"set -f; umask 077
private() { [ -d "$1" ] && [ ! -L "$1" ] || return 1; set -- $(ls -ldn "$1"); case $1 in d???--[-S]--[-T]*) [ "$3" = "$(id -u)" ];; *) false;; esac; }
d=$1/.lumen-code-agent
private "$1" || exit 1
"#;
/// `R` and the agent when its checked copy is there, `U<arch>` when it has to be uploaded, `X<system>`
/// when no agent fits. Arguments: build folder, SHA-256 per architecture.
const START: &str = r#"case $(uname -s)/$(uname -m) in
Linux/x86_64) s=$2;;
Linux/aarch64) s=$3;;
*) printf X; uname -sm; exit 0;;
esac
if private "$d" && [ -f "$d/$s" ] && printf '%s  %s\n' "$s" "$d/$s" | sha256sum -c - >/dev/null 2>&1; then printf R; exec "$d/$s"; fi
printf U; uname -m"#;
/// The agent from stdin, renamed into place only after its SHA-256 matched; old copies go after a week.
const UPLOAD: &str = r#"mkdir "$d" 2>/dev/null; private "$d" || exit 1
t=$d/.upload-$$
if cat > "$t" && printf '%s  %s\n' "$2" "$t" | sha256sum -c - >/dev/null 2>&1 && chmod 700 "$t" && mv -f "$t" "$d/$2"; then
find "$d" -type f ! -name "$2" -mtime +7 -exec rm -f {} +
printf R; exit 0; fi
rm -f "$t"; exit 1"#;

fn value(detail: &str) -> Failure {
    Failure::value(detail)
}

pub(crate) fn now() -> f64 {
    SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_or(0.0, |time| time.as_secs_f64())
}

fn hex(digest: impl AsRef<[u8]>) -> String {
    digest.as_ref().iter().map(|b| format!("{b:02x}")).collect()
}

/// The static agent for one architecture; `LUMEN_CODE_AGENT_DIR` holds one folder per architecture.
pub(crate) fn agent(architecture: &str) -> PathBuf {
    PathBuf::from(
        std::env::var_os("LUMEN_CODE_AGENT_DIR")
            .unwrap_or_else(|| "/usr/local/lib/lumen/code-agent".into()),
    )
    .join(architecture)
    .join("lumen-code-agent")
}

/// The shell command that validates and runs one Git action on the target, through its agent.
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
    // The agent names itself to the commands it runs.
    Ok(format!(
        "\"$LUMEN_CODE_AGENT\" {}",
        super::join(&["git", &payload.to_string()])
    ))
}

/// One SSH session that runs `script` with `sh` on the target.
fn session(target: &Value, script: &str, parameters: &[&str]) -> Outcome<Child> {
    let mut words = vec!["sh", "-c", script, "lumen-code-agent"];
    words.extend(parameters);
    Ok(Command::new("ssh")
        .args(arguments(target))
        .arg(super::join(&words))
        .env_clear()
        .envs([
            ("PATH", "/usr/local/bin:/usr/bin:/bin"),
            ("HOME", "/nonexistent"),
            ("LANG", "C.UTF-8"),
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?)
}

fn ended(mut child: Child) {
    let _ = child.kill();
    let _ = child.wait();
}

/// The running agent of the target, after the matching static program was uploaded once; `Err` with
/// what the target reported when no agent fits it.
fn start(target: &Value) -> Outcome<Result<Child, String>> {
    let root = target["root"].as_str().unwrap_or_default();
    let mut digests = Vec::new();
    for architecture in ARCHITECTURES {
        let mut hash = Sha256::new();
        super::hash_from(&mut std::fs::File::open(agent(architecture))?, &mut hash)?;
        digests.push(hex(hash.finalize()));
    }
    for _ in 0..2 {
        let mut child = session(
            target,
            &format!("{PRIVATE}{START}"),
            &[root, &digests[0], &digests[1]],
        )?;
        let mut output = child
            .stdout
            .take()
            .ok_or_else(|| value("SSH transfer interrupted"))?;
        let mut status = [0u8];
        if output.read_exact(&mut status).is_err() {
            ended(child);
            return Err(value("SSH transfer interrupted"));
        }
        if status[0] == b'R' {
            child.stdout = Some(output);
            return Ok(Ok(child));
        }
        let mut rest = Vec::new();
        let read = output.take(256).read_to_end(&mut rest);
        ended(child);
        let rest = String::from_utf8_lossy(&rest)
            .chars()
            .filter(|c| !c.is_control())
            .collect::<String>();
        let index = ARCHITECTURES.iter().position(|name| *name == rest.trim());
        match (status[0], read, index) {
            (b'X', Ok(_), _) => return Ok(Err(rest.trim().to_owned())),
            (b'U', Ok(_), Some(index)) => {
                upload(target, root, ARCHITECTURES[index], &digests[index])?
            }
            _ => return Err(value("SSH transfer interrupted")),
        }
    }
    Err(value("SSH agent upload failed"))
}

fn upload(target: &Value, root: &str, architecture: &str, digest: &str) -> Outcome<()> {
    let mut child = session(target, &format!("{PRIVATE}{UPLOAD}"), &[root, digest])?;
    let sent = child
        .stdin
        .take()
        .map(|mut input| std::io::copy(&mut std::fs::File::open(agent(architecture))?, &mut input));
    let mut answer = Vec::new();
    if let Some(output) = child.stdout.take() {
        let _ = output.take(16).read_to_end(&mut answer);
    }
    let status = child.wait()?;
    if !matches!(sent, Some(Ok(_))) || !status.success() || answer != b"R" {
        return Err(value("SSH agent upload failed"));
    }
    Ok(())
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
        let raw = header.to_string().into_bytes();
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
        let listing = json!(before).to_string().into_bytes();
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
    let resolved = std::fs::canonicalize(&root)?;
    let directory = std::env::current_dir()?
        .strip_prefix(&root)
        .map_err(|_| value("Foreign command directory"))?
        .to_string_lossy()
        .into_owned();
    let header = json!({
        "root":target["root"],
        "cache":hex(Sha256::digest(format!("{}{target}", resolved.display()))),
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
    let outcome = match start(&target) {
        Ok(Ok(mut child)) => {
            let input = Arc::new(Mutex::new(child.stdin.take()));
            let cancelled = Arc::new(AtomicBool::new(false));
            on_start(input.clone(), cancelled.clone());
            let mut agent = Agent {
                child,
                input,
                cancelled,
            };
            let outcome = run.exchange(&mut agent, &header);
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
        Ok(Err(system)) => {
            println!(
                "[Lumen: Dieser Buildrechner wird nicht unterstützt. Lumen braucht Linux auf x86_64 oder ARM64 (aarch64); der Rechner meldet „{system}“. Es wurde nichts übertragen oder ausgeführt.]"
            );
            Ok(125)
        }
        Err(error) => Err(error),
    };
    if matches!(
        run.receipt.get("state").and_then(Value::as_str),
        Some("connecting" | "running")
    ) {
        let _ = run.record(json!({"state":"interrupted","finished":now()}));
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
    use std::os::unix::fs::DirBuilderExt;

    /// A script to run. A child writes it: what this process has open for writing passes to every program another
    /// test starts at that moment, and the system runs no file that is still being written.
    fn runnable(path: &std::path::Path, text: &str) {
        let script = "printf %s \"$1\" >\"$2\" && chmod 700 \"$2\"";
        let made = Command::new("sh")
            .args(["-c", script, "sh", text])
            .arg(path)
            .status();
        assert!(made.expect("sh").success());
    }

    #[test]
    fn git_actions_are_validated_and_reach_the_agent_as_one_word() {
        let folder = tempfile::tempdir().expect("folder");
        // A stand-in agent that prints each argument it receives.
        let agent = folder.path().join("agent");
        runnable(&agent, "#!/bin/sh\nfor a; do printf '%s\\0' \"$a\"; done\n");
        let payload =
            json!({"operation":"branch","branch":"x'; touch INJECTED; '$(id)","expected_head":""});
        let command = git_action(&payload).expect("branch");
        assert!(command.starts_with("\"$LUMEN_CODE_AGENT\" git '"));
        let output = Command::new("sh")
            .args(["-c", &command])
            .current_dir(folder.path())
            .env("LUMEN_CODE_AGENT", &agent)
            .output()
            .expect("shell");
        assert_eq!(output.stdout, format!("git\0{payload}\0").into_bytes());
        assert!(!folder.path().join("INJECTED").exists());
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
        assert_eq!(super::super::join(&["sh", "-c", "x y"]), "sh -c 'x y'");
    }

    #[test]
    fn the_start_scripts_refuse_foreign_folders_and_unverified_agents() {
        let root = tempfile::tempdir().expect("root");
        let folder = root.path().join("builds");
        std::fs::DirBuilder::new()
            .mode(0o700)
            .create(&folder)
            .expect("builds");
        let program = b"#!/bin/sh\nprintf started\n";
        let digest = hex(Sha256::digest(program));
        let shell = |script: &str, parameters: &[&str], input: &[u8]| {
            let mut child = Command::new("sh")
                .args(["-c", script, "lumen-code-agent"])
                .args(parameters)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .spawn()
                .expect("sh");
            // A script that refuses may end before it has read its input.
            if let Err(error) = child.stdin.take().expect("input").write_all(input) {
                assert_eq!(error.kind(), std::io::ErrorKind::BrokenPipe);
            }
            let output = child.wait_with_output().expect("output");
            (
                output.status.success(),
                String::from_utf8_lossy(&output.stdout).into_owned(),
            )
        };
        let root_text = folder.to_str().expect("path");
        let start = format!("{PRIVATE}{START}");
        let upload = format!("{PRIVATE}{UPLOAD}");
        let architecture = String::from_utf8(
            Command::new("uname")
                .arg("-m")
                .output()
                .expect("uname")
                .stdout,
        )
        .expect("utf-8");
        // Not there yet: the start asks for the program of this machine.
        assert_eq!(
            shell(&start, &[root_text, &digest, &digest], b""),
            (true, format!("U{architecture}"))
        );
        // A changed program is never put in place.
        assert!(!shell(&upload, &[root_text, &digest], b"#!/bin/sh\nprintf other\n").0);
        assert_eq!(
            std::fs::read_dir(folder.join(".lumen-code-agent"))
                .expect("cache")
                .count(),
            0
        );
        assert_eq!(
            shell(&upload, &[root_text, &digest], program),
            (true, "R".into())
        );
        assert_eq!(
            shell(&start, &[root_text, &digest, &digest], b""),
            (true, "Rstarted".into())
        );
        // A copy changed after its upload is not started again.
        std::fs::write(
            folder.join(".lumen-code-agent").join(&digest),
            b"#!/bin/sh\nprintf BAD\n",
        )
        .expect("tamper");
        assert_eq!(
            shell(&start, &[root_text, &digest, &digest], b""),
            (true, format!("U{architecture}"))
        );
        // Another system gets no agent; it is only named.
        let fake = root.path().join("bin");
        std::fs::create_dir(&fake).expect("bin");
        runnable(
            &fake.join("uname"),
            "#!/bin/sh\ncase $1 in -s) echo FreeBSD;; -m) echo amd64;; *) echo FreeBSD amd64;; esac\n",
        );
        let output = Command::new("sh")
            .args([
                "-c",
                &start,
                "lumen-code-agent",
                root_text,
                &digest,
                &digest,
            ])
            .env("PATH", format!("{}:/usr/bin:/bin", fake.display()))
            .output()
            .expect("sh");
        assert_eq!(output.stdout, b"XFreeBSD amd64\n");
        // A login shell such as fish reads `\\` and `\'` inside single quotes; the scripts contain neither.
        for script in [PRIVATE, START, UPLOAD] {
            assert!(!script.contains("\\\\") && !script.contains("\\'"));
        }
        // A build folder others may enter is refused before anything runs.
        std::fs::set_permissions(&folder, std::os::unix::fs::PermissionsExt::from_mode(0o755))
            .expect("mode");
        assert_eq!(
            shell(&start, &[root_text, &digest, &digest], b""),
            (false, String::new())
        );
        assert!(!shell(&upload, &[root_text, &digest], program).0);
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
