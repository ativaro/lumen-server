//! Existing offline Qt/PDF child; no credentials, provider calls or publication authority.
use crate::api::{ApiError, invalid};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs::File,
    io::{Read, Seek, Write},
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};
use tokio::process::Command;

const LIMIT: u64 = 64 * 1024 * 1024;
const JSON_LIMIT: u64 = 4 * 1024 * 1024;
const FAILED: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "PDF-Verarbeitung oder sichere Isolation nicht verfügbar. Es wurde kein Original geändert.",
);

struct Group(Option<rustix::process::Pid>);
impl Group {
    fn stop(&mut self) -> Result<(), ApiError> {
        let Some(pid) = self.0.take() else {
            return Ok(());
        };
        match rustix::process::kill_process_group(pid, rustix::process::Signal::KILL) {
            Ok(()) | Err(rustix::io::Errno::SRCH) => Ok(()),
            Err(_) => Err(FAILED),
        }
    }
}
impl Drop for Group {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

fn open(path: &Path) -> Result<File, ApiError> {
    let fd = rustix::fs::open(
        path,
        rustix::fs::OFlags::RDONLY
            | rustix::fs::OFlags::NOFOLLOW
            | rustix::fs::OFlags::NONBLOCK
            | rustix::fs::OFlags::CLOEXEC,
        rustix::fs::Mode::empty(),
    )
    .map_err(|_| FAILED)?;
    let file = File::from(fd);
    if !file.metadata().map_err(|_| FAILED)?.is_file() {
        return Err(FAILED);
    }
    Ok(file)
}

async fn digest(path: &Path) -> Result<Vec<u8>, ApiError> {
    use std::os::unix::fs::MetadataExt;
    let path = path.to_owned();
    tokio::task::spawn_blocking(move || {
        let mut file = open(&path)?;
        let before = file.metadata().map_err(|_| FAILED)?;
        let size = before.len();
        if size == 0 || size > 50 * 1024 * 1024 {
            return Err(FAILED);
        }
        let mut hash = Sha256::new();
        let mut buffer = vec![0; 65536];
        let mut total = 0;
        let mut bounded = (&mut file).take(size + 1);
        loop {
            let n = bounded.read(&mut buffer).map_err(|_| FAILED)?;
            if n == 0 {
                break;
            }
            hash.update(&buffer[..n]);
            total += n as u64;
        }
        let after = file.metadata().map_err(|_| FAILED)?;
        if total != size
            || after.len() != size
            || before.mtime_nsec() != after.mtime_nsec()
            || before.ctime_nsec() != after.ctime_nsec()
            || before.mtime() != after.mtime()
            || before.ctime() != after.ctime()
        {
            return Err(FAILED);
        }
        Ok(hash.finalize().to_vec())
    })
    .await
    .map_err(|_| FAILED)?
}

pub struct Output {
    pub report: Value,
    pub pdf: Option<File>,
}

struct Phase(&'static str);
impl Drop for Phase {
    fn drop(&mut self) {
        if self.0 != "complete" {
            eprintln!(
                "{{\"event\":\"pdf.codec_incomplete\",\"phase\":\"{}\"}}",
                self.0
            );
        }
    }
}

pub async fn process(root: &Path, request: &Value) -> Result<Output, ApiError> {
    let mut phase = Phase("directory");
    use std::os::unix::fs::MetadataExt;
    let meta = root.symlink_metadata().map_err(|_| FAILED)?;
    if !root.is_absolute()
        || root.canonicalize().map_err(|_| FAILED)? != root
        || !meta.is_dir()
        || meta.uid() != rustix::process::getuid().as_raw()
        || meta.mode() & 0o077 != 0
    {
        return Err(FAILED);
    }
    let action = request["action"].as_str().ok_or_else(invalid)?;
    phase.0 = "request";
    let expected: &[&str] = match action {
        "inspect" => &["action"],
        "write" => &["action", "manifest", "translations"],
        "export" => &["action", "pages", "ocr", "dpi"],
        _ => return Err(invalid()),
    };
    if request.as_object().is_none_or(|v| {
        v.len() != expected.len() || v.keys().any(|k| !expected.contains(&k.as_str()))
    }) {
        return Err(invalid());
    }
    if action == "write"
        && (request["manifest"].as_object().is_none() || request["manifest"].get("path").is_some())
    {
        return Err(invalid());
    }
    phase.0 = "work";
    let work = root.join("work");
    let work_meta = work.symlink_metadata().map_err(|_| FAILED)?;
    if !work_meta.is_dir() || work_meta.uid() != meta.uid() || work_meta.mode() & 0o077 != 0 {
        return Err(FAILED);
    }
    phase.0 = "sources";
    let mut sources = Vec::new();
    for entry in std::fs::read_dir(root).map_err(|_| FAILED)? {
        let entry = entry.map_err(|_| FAILED)?;
        let name = entry.file_name();
        let name = name.to_str().ok_or(FAILED)?;
        if name.starts_with("source") && name.ends_with(".pdf") {
            sources.push(entry.path());
        }
    }
    sources.sort();
    if sources.is_empty()
        || sources.len() > 20
        || action != "export" && (sources.len() != 1 || sources[0] != root.join("source.pdf"))
    {
        return Err(FAILED);
    }
    let mut copies = Vec::new();
    let mut bytes = 0;
    for path in sources {
        bytes += path.metadata().map_err(|_| FAILED)?.len();
        if bytes > LIMIT {
            return Err(FAILED);
        }
        copies.push((path.clone(), digest(&path).await?));
    }
    phase.0 = "bootstrap";
    let fonts = work.join("fonts.conf");
    // This directory is private, and the trusted launcher creates the fixed filename only once.
    let mut font_file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&fonts)
        .map_err(|_| FAILED)?;
    write!(
        font_file,
        "<fontconfig><dir>/usr/share/fonts</dir><cachedir>{}</cachedir></fontconfig>",
        work.join("font-cache")
            .display()
            .to_string()
            .replace('&', "&amp;")
            .replace('<', "&lt;")
            .replace('>', "&gt;")
    )
    .map_err(|_| FAILED)?;
    let raw = serde_json::to_vec(request).map_err(|_| invalid())?;
    if raw.len() as u64 > JSON_LIMIT {
        return Err(invalid());
    }
    let mut input = tempfile::tempfile_in(&work).map_err(|_| FAILED)?;
    input.write_all(&raw).map_err(|_| FAILED)?;
    input.rewind().map_err(|_| FAILED)?;
    let mut output = tempfile::tempfile_in(&work).map_err(|_| FAILED)?;
    let errors = tempfile::tempfile_in(&work).map_err(|_| FAILED)?;
    let python = PathBuf::from(
        std::env::var_os("LUMEN_READER_PYTHON").unwrap_or_else(|| "/usr/local/bin/python3".into()),
    );
    let reader = PathBuf::from(
        std::env::var_os("LUMEN_READER_WORKER")
            .unwrap_or_else(|| "/app/server/resource_portion_worker.py".into()),
    );
    if !python.is_absolute() || !reader.is_absolute() {
        return Err(FAILED);
    }
    let package = reader.parent().and_then(Path::parent).ok_or(FAILED)?;
    let bootstrap = format!(
        "import sys;sys.path.insert(0,{});from server.compose_pdf_process import child;child()",
        serde_json::to_string(&package).map_err(|_| FAILED)?
    );
    let mut command = Command::new(python);
    command
        .args(["-I", "-B", "-c", &bootstrap])
        .arg(root)
        .arg(std::process::id().to_string())
        .stdin(input)
        .stdout(output.try_clone().map_err(|_| FAILED)?)
        .stderr(Stdio::from(errors))
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("LANG", "C.UTF-8")
        .env("HOME", &work)
        .env("TMPDIR", &work)
        .env("XDG_CACHE_HOME", &work)
        .env("QT_QPA_PLATFORM", "offscreen")
        .env("FONTCONFIG_FILE", fonts)
        .env("FONTCONFIG_PATH", &work)
        .kill_on_drop(true);
    command.process_group(0);
    phase.0 = "child";
    let mut child = command.spawn().map_err(|_| FAILED)?;
    let mut group = Group(Some(
        rustix::process::Pid::from_raw(child.id().ok_or(FAILED)? as i32).ok_or(FAILED)?,
    ));
    let status = tokio::time::timeout(Duration::from_secs(180), child.wait())
        .await
        .map_err(|_| FAILED)?
        .map_err(|_| FAILED)?;
    // A terminated leader is not proof that its OCR descendants have exited.
    group.stop()?;
    if !status.success() {
        return Err(FAILED);
    }
    phase.0 = "report";
    output.rewind().map_err(|_| FAILED)?;
    let mut raw = Vec::new();
    output
        .take(JSON_LIMIT + 1)
        .read_to_end(&mut raw)
        .map_err(|_| FAILED)?;
    if raw.len() as u64 > JSON_LIMIT {
        return Err(FAILED);
    }
    let report: Value = serde_json::from_slice(&raw).map_err(|_| FAILED)?;
    if !report.is_object() || report.get("path").is_some() {
        return Err(FAILED);
    }
    phase.0 = "source_verification";
    for (path, hash) in copies {
        if digest(&path).await? != hash {
            return Err(FAILED);
        }
    }
    phase.0 = "result";
    let pdf = if action == "inspect" {
        None
    } else {
        let mut file = open(&work.join("result.pdf"))?;
        let meta = file.metadata().map_err(|_| FAILED)?;
        if meta.len() == 0 || meta.len() > LIMIT {
            return Err(FAILED);
        }
        let mut header = [0u8; 5];
        file.read_exact(&mut header).map_err(|_| FAILED)?;
        if &header != b"%PDF-" {
            return Err(FAILED);
        }
        file.rewind().map_err(|_| FAILED)?;
        Some(file)
    };
    phase.0 = "complete";
    Ok(Output { report, pdf })
}

pub async fn run(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))
        .map_err(|_| "PDF parent protection unavailable")?;
    let mut raw = Vec::new();
    std::io::stdin()
        .take(JSON_LIMIT + 1)
        .read_to_end(&mut raw)?;
    let result = async {
        if args.len() != 2 || raw.len() as u64 > JSON_LIMIT {
            return Err(invalid());
        }
        let parent = args[1].parse::<i32>().map_err(|_| invalid())?;
        if rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(parent) {
            return Err(invalid());
        }
        let request = serde_json::from_slice(&raw).map_err(|_| invalid())?;
        let output = process(Path::new(&args[0]), &request).await?;
        Ok::<_, ApiError>(json!({"report":output.report,"profile":"compose-pdf-offline/1"}))
    }
    .await;
    let reply = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    writeln!(std::io::stdout(), "{reply}")?;
    Ok(())
}
