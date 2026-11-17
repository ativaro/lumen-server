//! `lumen-code-agent`: what Lumen runs on an SSH build machine, which only has to provide Linux on
//! x86_64 or aarch64 and `/bin/sh` (Git actions also `git`). The controller uploads it into the build
//! folder and checks its SHA-256 before every start.
//!
//! Without arguments it runs one project job. Input: the job header, the changed project files and at
//! most one cancel byte. Output: frames of a kind byte and a 32-bit length: `B` cached manifest, `O`
//! command output, `M` result metadata, `A` result archive, `F` failure, `E` end.
//! `git <payload>` runs one Git action in the current folder and prints its JSON.
mod git;
mod pulls;

use lumen_code_agent::transfer::{self, Failure, MAX_BYTES, Manifest, Outcome};
use rustix::{
    fd::{AsFd, OwnedFd},
    fs::{FlockOperation, Mode, OFlags, flock, open, statvfs},
    process::{Pid, Signal, getuid, kill_process_group, umask},
};
use serde_json::{Value, json};
use std::{
    fs::File,
    io::{Read, Seek, Write},
    os::unix::{
        fs::{DirBuilderExt, MetadataExt},
        process::{CommandExt, ExitStatusExt},
    },
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, SystemTime},
};

const MARKER: &str = "lumen-ssh-cache-v1";

fn value(detail: &str) -> Failure {
    Failure::value(detail)
}

fn main() {
    let arguments = std::env::args().skip(1).collect::<Vec<_>>();
    match arguments.as_slice() {
        [] => {
            if job().is_err() {
                let _ = frame(
                    b'F',
                    b"SSH job or file transfer failed; no unverified result was applied.",
                );
                std::process::exit(125);
            }
        }
        [action, payload] if action == "git" => std::process::exit(git::main(payload)),
        _ => {
            eprintln!("usage: lumen-code-agent [git <payload>]");
            std::process::exit(2);
        }
    }
}

fn frame(kind: u8, data: &[u8]) -> std::io::Result<()> {
    let mut output = std::io::stdout().lock();
    output.write_all(&[kind])?;
    output.write_all(&(data.len() as u32).to_be_bytes())?;
    output.write_all(data)?;
    output.flush()
}

fn exact(input: &mut File, size: usize) -> Outcome<Vec<u8>> {
    let mut data = vec![0; size];
    input
        .read_exact(&mut data)
        .map_err(|_| value("SSH transfer interrupted"))?;
    Ok(data)
}

fn sized(input: &mut File, limit: usize, error: &str) -> Outcome<Vec<u8>> {
    let size = u32::from_be_bytes(exact(input, 4)?.try_into().expect("four bytes")) as usize;
    if size > limit {
        return Err(value(error));
    }
    exact(input, size)
}

/// A real folder of this account that nobody else may enter.
fn private(path: &Path) -> bool {
    std::fs::symlink_metadata(path).is_ok_and(|info| {
        info.is_dir() && info.uid() == getuid().as_raw() && info.mode() & 0o077 == 0
    })
}

fn lock(path: &Path, operation: FlockOperation) -> Outcome<OwnedFd> {
    let descriptor = open(
        path,
        OFlags::CREATE | OFlags::RDWR | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )?;
    flock(&descriptor, operation)?;
    Ok(descriptor)
}

fn folder(path: &Path) -> Outcome<bool> {
    match std::fs::DirBuilder::new().mode(0o700).create(path) {
        Ok(()) => Ok(true),
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => Ok(false),
        Err(error) => Err(error.into()),
    }
}

/// The project's private cache below the build folder with its working folder; shared-locked while in use.
fn cache(root: &Path, key: &str) -> Outcome<(PathBuf, PathBuf, OwnedFd)> {
    if !(key.len() == 64 && key.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))) {
        return Err(value("Invalid project cache key"));
    }
    let path = root.join(format!("lumen-project-{key}"));
    let free = statvfs(root)?;
    if free.f_bavail.saturating_mul(free.f_frsize) < MAX_BYTES {
        return Err(value("Insufficient free space for a new project cache"));
    }
    let marker = path.join(".lumen-cache");
    if folder(&path)? {
        std::fs::write(&marker, MARKER)?;
    } else if !private(&path)
        || std::fs::symlink_metadata(&marker)?.is_symlink()
        || std::fs::read_to_string(&marker)? != MARKER
    {
        return Err(value("Foreign project cache"));
    }
    let active = lock(&path.join(".active"), FlockOperation::LockShared)?;
    let working = path.join("working");
    folder(&working)?;
    let info = std::fs::symlink_metadata(&working)?;
    if info.is_symlink() || info.uid() != getuid().as_raw() {
        return Err(value("Foreign project directory"));
    }
    Ok((path, working, active))
}

/// Remove the caches nobody uses: beyond the 32 most recent, or untouched for a week.
fn collect(root: &Path, current: &Path) -> Outcome<()> {
    let mut candidates = Vec::new();
    for entry in std::fs::read_dir(root)? {
        let path = entry?.path();
        if path
            .file_name()
            .is_some_and(|name| name.to_string_lossy().starts_with("lumen-project-"))
        {
            candidates.push((path.symlink_metadata()?.modified()?, path));
        }
    }
    candidates.sort();
    let mut count = candidates.len();
    let week = SystemTime::now() - Duration::from_secs(7 * 86400);
    for (modified, old) in candidates {
        let marker = old.join(".lumen-cache");
        if old == current
            || !private(&old)
            || count <= 32 && modified > week
            || !std::fs::symlink_metadata(&marker).is_ok_and(|info| info.is_file())
            || std::fs::read_to_string(&marker).ok().as_deref() != Some(MARKER)
        {
            continue;
        }
        if let Ok(_unused) = lock(
            &old.join(".active"),
            FlockOperation::NonBlockingLockExclusive,
        ) {
            std::fs::remove_dir_all(&old)?;
            count -= 1;
        }
    }
    Ok(())
}

fn job() -> Outcome<()> {
    umask(Mode::from_raw_mode(0o077));
    // Unbuffered: the cancel byte after the input must stay for the thread that waits for it.
    let mut input = File::from(std::io::stdin().as_fd().try_clone_to_owned()?);
    let header: Value =
        serde_json::from_slice(&sized(&mut input, 65536, "Invalid SSH job header")?)
            .map_err(|_| value("Invalid SSH job header"))?;
    let text = |name: &str| {
        header[name]
            .as_str()
            .ok_or_else(|| value("Invalid SSH job header"))
    };
    let root = PathBuf::from(text("root")?);
    if !root.is_absolute() || !private(&root) {
        return Err(value(
            "Build directory must belong exclusively to the build account",
        ));
    }
    let (path, working, active) = cache(&root, text("cache")?)?;
    let outcome = run(&mut input, &header, &root, &path, &working);
    let _ = File::open(&path).and_then(|folder| folder.set_modified(SystemTime::now()));
    drop(active);
    outcome?;
    // The result is complete; tidying up is not part of it.
    let _ = collect(&root, &path);
    Ok(())
}

fn run(input: &mut File, header: &Value, root: &Path, cache: &Path, working: &Path) -> Outcome<()> {
    let invalid = || value("Invalid SSH job header");
    let (previous, incoming) = {
        let _transfer = lock(&cache.join(".transfer"), FlockOperation::LockExclusive)?;
        let previous = transfer::snapshot(working, std::io::sink(), true, None, true)?;
        frame(b'B', json!(previous).to_string().as_bytes())?;
        let incoming: Manifest = serde_json::from_slice(&sized(
            input,
            16 * 1024 * 1024,
            "Manifest exceeds transfer budget",
        )?)
        .map_err(|_| value("Invalid input manifest"))?;
        let size = u64::from_be_bytes(exact(input, 8)?.try_into().expect("eight bytes"));
        if size > MAX_BYTES + 64 * 1024 * 1024 {
            return Err(value("SSH transfer budget exceeded"));
        }
        let mut archive = tempfile::tempfile_in(root)?;
        if std::io::copy(&mut (&mut *input).take(size), &mut archive)? != size {
            return Err(value("SSH transfer interrupted"));
        }
        archive.rewind()?;
        let changed = tempfile::Builder::new()
            .prefix(".lumen-transfer-")
            .tempdir_in(root)?;
        transfer::unpack(&mut archive, changed.path())?;
        if transfer::snapshot(changed.path(), std::io::sink(), true, None, true)?
            != transfer::delta_manifest(&previous, &incoming)
        {
            return Err(value("Changed input digest mismatch"));
        }
        if !transfer::receive(working, changed.path(), &previous, &incoming, "incoming")?.is_empty()
        {
            return Err(value("Concurrent project edit during transfer"));
        }
        (previous, incoming)
    };
    let relative = header["directory"].as_str().ok_or_else(invalid)?;
    let base = working.canonicalize()?;
    let cwd = if relative.is_empty() {
        base.clone()
    } else {
        transfer::parts(relative)?;
        working.join(relative).canonicalize()?
    };
    if !cwd.starts_with(&base) {
        return Err(value("Foreign command directory"));
    }
    let mut environment = ["PATH", "LANG", "HOME", "TMPDIR"]
        .iter()
        .filter_map(|name| Some((name.into(), std::env::var_os(name)?)))
        .collect::<Vec<(std::ffi::OsString, std::ffi::OsString)>>();
    for (name, port) in header["ports"].as_object().ok_or_else(invalid)? {
        let port = port
            .as_str()
            .map_or_else(|| port.to_string(), str::to_owned);
        environment.push((name.into(), port.into()));
    }
    // Git actions are this program again.
    environment.push(("LUMEN_CODE_AGENT".into(), std::env::current_exe()?.into()));
    let (mut output, writer) = std::io::pipe()?;
    let mut child = Command::new("/bin/sh")
        .arg("-c")
        .arg(header["command"].as_str().ok_or_else(invalid)?)
        .current_dir(&cwd)
        .env_clear()
        .envs(environment)
        .stdin(Stdio::null())
        .stdout(writer.try_clone()?)
        .stderr(writer)
        .process_group(0)
        .spawn()?;
    let group = Pid::from_child(&child);
    let finished = Arc::new(AtomicBool::new(false));
    let (done, mut cancel) = (finished.clone(), input.try_clone()?);
    // A cancel byte, or the controller going away, stops the whole process group.
    std::thread::spawn(move || {
        let _ = cancel.read(&mut [0u8]);
        if done.load(Ordering::SeqCst) || kill_process_group(group, Signal::TERM).is_err() {
            return;
        }
        for _ in 0..60 {
            std::thread::sleep(Duration::from_millis(50));
            if done.load(Ordering::SeqCst) {
                return;
            }
        }
        let _ = kill_process_group(group, Signal::KILL);
    });
    let mut buffer = vec![0; 65536];
    loop {
        match output.read(&mut buffer) {
            Ok(0) => break,
            Ok(size) => frame(b'O', &buffer[..size])?,
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => {}
            Err(error) => return Err(error.into()),
        }
    }
    let status = child.wait()?;
    finished.store(true, Ordering::SeqCst);
    let code = status
        .code()
        .unwrap_or_else(|| -status.signal().unwrap_or(0));
    let _transfer = lock(&cache.join(".transfer"), FlockOperation::LockExclusive)?;
    let mut result = tempfile::tempfile_in(root)?;
    let manifest = transfer::snapshot(working, &mut result, true, Some(&incoming), false)?;
    frame(
        b'M',
        json!({"exit_code":code,"manifest":manifest,"cache_reused":!previous.is_empty()})
            .to_string()
            .as_bytes(),
    )?;
    result.rewind()?;
    loop {
        let size = result.read(&mut buffer)?;
        if size == 0 {
            break;
        }
        frame(b'A', &buffer[..size])?;
    }
    frame(b'E', b"")?;
    Ok(())
}
