//! Cancellable controller-authored Git; diffs are streamed instead of retained in memory.
use super::{Failure, Outcome};
use rustix::process::{Pid, Signal, kill_process, kill_process_group};
use std::{
    collections::HashMap,
    io::Read,
    os::unix::process::CommandExt,
    path::{Path, PathBuf},
    process::{Child, ChildStdout, Command, Stdio},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

const ABORTED: &str = "Der Git-Vorgang wurde abgebrochen oder nicht abgeschlossen.";

/// What lets Git sign in to exactly one host: a credential helper scoped to it, which reads the person's access from
/// variables. Nothing of it goes into the arguments, the address or the project's configuration.
pub(crate) fn sign_in(host: &str, username: &str, token: &str) -> Vec<(&'static str, String)> {
    // A host that wants a token accepts any user name, but not an empty one.
    let username = if username.is_empty() { "git" } else { username };
    vec![
        ("GIT_CONFIG_COUNT", "1".into()),
        ("GIT_CONFIG_KEY_0", format!("credential.{host}.helper")),
        (
            "GIT_CONFIG_VALUE_0",
            r#"!f() { test "$1" != get || printf 'username=%s\npassword=%s\n' "$LUMEN_GIT_USER" "$LUMEN_GIT_TOKEN"; }; f"#.into(),
        ),
        ("LUMEN_GIT_USER", username.into()),
        ("LUMEN_GIT_TOKEN", token.into()),
    ]
}

/// The Git children of every project, so one project's Git can be cancelled.
pub(crate) struct Git {
    /// The folder that holds `<actor>/<project>`.
    root: PathBuf,
    active: Mutex<HashMap<PathBuf, Vec<u32>>>,
}

/// One running Git child; dropping it ends the child and its descendants.
pub(crate) struct Running {
    git: Arc<Git>,
    project: PathBuf,
    child: Child,
    output: Option<ChildStdout>,
}

/// SIGTERM to the whole group, SIGKILL after five seconds.
pub(crate) fn stop(child: &mut Child) {
    if matches!(child.try_wait(), Ok(Some(_))) {
        return;
    }
    let group = Pid::from_child(child);
    // A child that leads no group of its own still gets the signal; otherwise the wait below never ends.
    let signal = |signal| {
        if kill_process_group(group, signal).is_err() {
            let _ = kill_process(group, signal);
        }
    };
    signal(Signal::TERM);
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if matches!(child.try_wait(), Ok(Some(_))) {
            return;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    signal(Signal::KILL);
    let _ = child.wait();
}

impl Git {
    pub(crate) fn new(root: &Path) -> Arc<Self> {
        Arc::new(Self {
            root: root.into(),
            active: Mutex::default(),
        })
    }

    fn start(
        self: &Arc<Self>,
        args: &[&str],
        cwd: &Path,
        env: &[(&str, String)],
    ) -> Outcome<Running> {
        // A project is `<root>/<actor>/<project>`; Git also runs in its `saved` and `working` folders.
        let project = if cwd.parent().and_then(Path::parent) == Some(&self.root) {
            cwd.to_path_buf()
        } else {
            cwd.parent().unwrap_or(cwd).to_path_buf()
        };
        let memory =
            std::env::var("LUMEN_CODE_GIT_MEMORY_BYTES").unwrap_or_else(|_| "134217728".into());
        // Unit tests have no backend binary to bound the child's heap with.
        #[cfg(test)]
        let mut command = {
            let _ = &memory;
            Command::new(args[0])
        };
        #[cfg(not(test))]
        let mut command = {
            let mut command = Command::new(std::env::current_exe()?);
            command.args(["code-git-exec", &memory, args[0]]);
            command
        };
        let mut child = command
            .args([
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "protocol.allow=never",
                "-c",
                "protocol.https.allow=always",
            ])
            .args(&args[1..])
            .current_dir(cwd)
            .env_clear()
            .envs([
                ("PATH", "/usr/local/bin:/usr/bin:/bin"),
                ("LANG", "C.UTF-8"),
                ("HOME", "/nonexistent"),
                ("GIT_CONFIG_NOSYSTEM", "1"),
                ("GIT_CONFIG_GLOBAL", "/dev/null"),
                ("GIT_TERMINAL_PROMPT", "0"),
            ])
            .envs(env.iter().map(|(name, value)| (*name, value.as_str())))
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            // A test says why Git failed.
            .stderr(if cfg!(test) {
                Stdio::inherit()
            } else {
                Stdio::null()
            })
            .process_group(0)
            .spawn()?;
        self.active
            .lock()
            .expect("git registry")
            .entry(project.clone())
            .or_default()
            .push(child.id());
        let output = child.stdout.take();
        Ok(Running {
            git: self.clone(),
            project,
            child,
            output,
        })
    }

    /// Commands that return only object ids or a status. Project-controlled diffs use `stream`.
    pub(crate) fn execute(
        self: &Arc<Self>,
        args: &[&str],
        cwd: &Path,
        env: &[(&str, String)],
    ) -> Outcome<Vec<u8>> {
        let mut running = self.start(args, cwd, env)?;
        let mut output = Vec::new();
        running
            .output
            .as_mut()
            .expect("git output")
            .take(65537)
            .read_to_end(&mut output)?;
        if output.len() > 65536 {
            return Err(Failure::http(
                409,
                "Unerwartete Git-Statusantwort. Bitte den Git-Vorgang prüfen.",
            ));
        }
        if !running.child.wait()?.success() {
            return Err(Failure::http(409, ABORTED));
        }
        Ok(output)
    }

    pub(crate) fn stream(
        self: &Arc<Self>,
        args: &[&str],
        cwd: &Path,
        env: &[(&str, String)],
    ) -> Outcome<Running> {
        self.start(args, cwd, env)
    }

    /// End every Git child of one project.
    pub(crate) fn cancel(&self, project: &Path) {
        let groups = self
            .active
            .lock()
            .expect("git registry")
            .get(project)
            .cloned()
            .unwrap_or_default();
        for group in groups {
            if let Some(group) = Pid::from_raw(group as i32) {
                let _ = kill_process_group(group, Signal::TERM);
            }
        }
    }

    /// Whether a project has running Git children.
    pub(crate) fn busy(&self, project: &Path) -> bool {
        self.active
            .lock()
            .expect("git registry")
            .contains_key(project)
    }
}

impl Running {
    /// The next part of the output; a failed Git ends the stream with 409.
    pub(crate) fn chunk(&mut self) -> Outcome<Option<Vec<u8>>> {
        let Some(output) = self.output.as_mut() else {
            return Ok(None);
        };
        let mut buffer = vec![0; 65536];
        let size = output.read(&mut buffer)?;
        if size == 0 {
            self.output = None;
            if !self.child.wait()?.success() {
                return Err(Failure::http(409, ABORTED));
            }
            return Ok(None);
        }
        buffer.truncate(size);
        Ok(Some(buffer))
    }
}

impl Drop for Running {
    fn drop(&mut self) {
        self.output = None;
        stop(&mut self.child);
        let mut active = self.git.active.lock().expect("git registry");
        if let Some(groups) = active.get_mut(&self.project) {
            groups.retain(|group| *group != self.child.id());
            if groups.is_empty() {
                active.remove(&self.project);
            }
        }
    }
}

/// `lumen-backend code-git-exec <bytes> <program> <arguments…>`: bound the trusted Git child's heap
/// without a text or file-size restriction, then become that program.
pub(crate) fn exec(args: &[String]) -> std::io::Error {
    let Some(memory) = args.first().and_then(|value| value.parse::<u64>().ok()) else {
        return std::io::Error::other("invalid memory bound");
    };
    let Some(program) = args.get(1) else {
        return std::io::Error::other("missing program");
    };
    let limit = rustix::process::Rlimit {
        current: Some(memory),
        maximum: Some(memory),
    };
    if let Err(error) = rustix::process::setrlimit(rustix::process::Resource::Data, limit) {
        return error.into();
    }
    Command::new(program).args(&args[2..]).exec()
}

#[cfg(test)]
mod tests {
    use std::{
        io::Write,
        process::{Command, Stdio},
    };

    /// Real Git asks the helper for its own host, and for no other.
    #[test]
    fn git_gets_the_access_for_one_host_only() {
        let env = super::sign_in("https://git.example.org:8443", "", "secret token $x");
        let fill = |host: &str| {
            let mut child = Command::new("git")
                .args(["credential", "fill"])
                .env_clear()
                .envs([
                    ("PATH", "/usr/local/bin:/usr/bin:/bin"),
                    ("HOME", "/nonexistent"),
                    ("GIT_CONFIG_NOSYSTEM", "1"),
                    ("GIT_CONFIG_GLOBAL", "/dev/null"),
                    ("GIT_TERMINAL_PROMPT", "0"),
                ])
                .envs(env.iter().map(|(name, value)| (*name, value.as_str())))
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::null())
                .spawn()
                .expect("git");
            write!(
                child.stdin.take().expect("stdin"),
                "protocol=https\nhost={host}\n\n"
            )
            .expect("input");
            String::from_utf8(child.wait_with_output().expect("output").stdout).expect("text")
        };
        let own = fill("git.example.org:8443");
        assert!(
            own.contains("username=git\n") && own.contains("password=secret token $x\n"),
            "{own}"
        );
        for other in [
            "git.example.org",
            "git.example.org.evil.test:8443",
            "other.example",
        ] {
            assert!(!fill(other).contains("secret"), "{other}");
        }
    }
}
