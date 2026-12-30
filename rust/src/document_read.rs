//! Explicit native originals are read by the shared document core in a credential-free isolated child.
use std::{
    fs::File,
    io::{Read, Seek},
    path::{Path, PathBuf},
    process::Stdio,
    time::{Duration, Instant},
};

use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderValue, StatusCode},
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    process::Command,
};
use tokio_stream::StreamExt;

use crate::{
    access::{Database, DocumentPlace},
    api::ApiError,
};

const SOURCE_LIMIT: u64 = 512 * 1024 * 1024;
const MAX_TEXT: usize = 60000;
const TIMEOUT: Duration = Duration::from_secs(150);
const SLICE: Duration = Duration::from_secs(15);
/// How long a reading keeps its place before it lends it to whoever waits: every new start opens the file again.
const HOLD: Duration = Duration::from_secs(2);
/// One block of the reader; a page or a text block is far smaller.
const LINE_LIMIT: u64 = 4 * 1024 * 1024;
const SCRATCH_PREFIX: &str = "lumen-rust-reader-";

#[cfg(test)]
mod scratch_tests {
    #[test]
    fn shared_processing_directory_is_private_before_content_is_created() {
        use std::os::unix::fs::PermissionsExt;
        let root = tempfile::tempdir().unwrap();
        let (directory, _lease) = super::scratch(root.path()).unwrap();
        assert_eq!(
            std::fs::metadata(directory.path())
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o700
        );
    }

    /// Each new reader clears what dead ones left, and may hold another's fresh folder for that moment.
    #[test]
    fn readers_that_start_at_once_do_not_refuse_each_other() {
        let root = tempfile::tempdir().unwrap();
        std::thread::scope(|threads| {
            for _ in 0..8 {
                threads.spawn(|| {
                    for _ in 0..200 {
                        super::scratch(root.path()).unwrap();
                    }
                });
            }
        });
    }
}

pub(crate) fn scratch(root: &Path) -> std::io::Result<(tempfile::TempDir, File)> {
    use rustix::fs::{FlockOperation, Mode, OFlags, flock, open};
    use std::os::unix::fs::PermissionsExt;
    for entry in std::fs::read_dir(root)? {
        let entry = entry?;
        if !entry
            .file_name()
            .to_string_lossy()
            .starts_with(SCRATCH_PREFIX)
            || !entry.file_type()?.is_dir()
        {
            continue;
        }
        let Ok(fd) = open(
            entry.path(),
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        ) else {
            continue;
        };
        if flock(&fd, FlockOperation::NonBlockingLockExclusive).is_err() {
            continue;
        }
        let Ok(marker_fd) = rustix::fs::openat(
            &fd,
            "lease",
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK,
            Mode::empty(),
        ) else {
            continue;
        };
        let mut file = File::from(marker_fd);
        if !file.metadata()?.is_file() {
            continue;
        }
        let mut marker = String::new();
        if (&mut file).take(32).read_to_string(&mut marker).is_ok()
            && marker == "lumen-rust-reader-v1"
        {
            // A live parser owns this lease; only an abandoned native directory reaches here.
            let _ = std::fs::remove_dir_all(entry.path());
        }
    }
    let directory = tempfile::Builder::new()
        .prefix(SCRATCH_PREFIX)
        .tempdir_in(root)?;
    std::fs::set_permissions(directory.path(), std::fs::Permissions::from_mode(0o700))?;
    let lease = open(
        directory.path(),
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    // Wait: a reader that starts just now may hold the new folder for the moment it looks into it.
    flock(&lease, FlockOperation::LockExclusive)?;
    std::fs::write(directory.path().join("lease"), b"lumen-rust-reader-v1")?;
    Ok((directory, File::from(lease)))
}

#[derive(Deserialize)]
pub(crate) struct Input {
    format: String,
    #[serde(default)]
    offset: u64,
}

fn format(input: &str) -> Result<&str, ApiError> {
    Ok(match input {
        "pdf" | "docx" | "docm" | "xlsx" | "xlsm" | "pptx" | "pptm" | "odt" | "ods" | "odp" => {
            input
        }
        "txt" | "md" | "markdown" | "csv" | "json" | "log" | "py" | "js" | "ts" | "yaml"
        | "yml" | "toml" | "xml" | "html" | "htm" | "css" => "text",
        "jpg" | "jpeg" | "png" | "tif" | "tiff" | "webp" | "bmp" | "avif" | "heic" | "heif"
        | "jxl" => "image",
        "doc" | "xls" | "ppt" => {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Für dieses ältere binäre Officeformat fehlt auf dem Server ein isolierter Konverter. Moderne Office- und OpenDocument-Dateien werden direkt gelesen.",
            ));
        }
        _ => {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Für diesen Dateityp werden zunächst Dateidaten untersucht; ein Textinhalt ist damit noch nicht gelesen.",
            ));
        }
    })
}

pub fn detail(code: &str) -> &'static str {
    match code {
        "password_required" => {
            "Diese Datei benötigt ein Öffnungspasswort. Der Dokumentleser hat keinen Zugriff auf dieses Passwort."
        }
        "resource_limit" => {
            "Die Verarbeitung hat ihr Ressourcenbudget erreicht. Die Datei ist damit nicht als beschädigt eingestuft."
        }
        "parser_unavailable" => {
            "Der benötigte Dokumentleser ist auf diesem Server nicht verfügbar."
        }
        "no_content" => {
            "Es wurde kein lesbarer Text erkannt. Für PDF/Bilder kann Lumen mit page=1 die tatsächliche Seitenansicht prüfen."
        }
        "isolation_unavailable" => {
            "Die sichere Dokumentverarbeitung ist auf diesem Server nicht verfügbar. Der Leser startet nicht ohne Isolation."
        }
        _ => {
            "Der Dokumentleser konnte diesen Inhalt nicht verarbeiten. Das ist kein Nachweis einer beschädigten Datei."
        }
    }
}

/// One read as the model receives it: the wanted characters of the reader's blocks from `offset` on.
/// Offsets count characters over all blocks of the document; `base` is where the first block starts.
struct Portion {
    offset: u64,
    skipped: u64,
    used: u64,
    /// The characters it takes: one portion, or for a whole reading what a request to the server takes.
    budget: u64,
    text: String,
    blocks: Vec<Value>,
}

impl Portion {
    fn new(offset: u64, base: u64) -> Self {
        Self {
            offset,
            skipped: base,
            used: 0,
            budget: MAX_TEXT as u64,
            text: String::new(),
            blocks: Vec::new(),
        }
    }

    fn next(&self) -> u64 {
        self.offset + self.used
    }

    /// Takes one block. `Some(base)` when the budget ended inside it: the offset this block began at.
    fn push(&mut self, part: &str, location: &Value, method: &str) -> Option<u64> {
        let base = if self.used > 0 {
            self.next()
        } else {
            self.skipped
        };
        let length = part.chars().count() as u64;
        if self.skipped + length <= self.offset {
            self.skipped += length;
            return None;
        }
        let from = (self.offset - self.skipped.min(self.offset)) as usize;
        self.skipped = self.offset;
        let start = part
            .char_indices()
            .nth(from)
            .map_or(part.len(), |(at, _)| at);
        let part = &part[start..];
        let (length, available) = (length - from as u64, self.budget - self.used);
        let taken = length.min(available);
        let end = part
            .char_indices()
            .nth(taken as usize)
            .map_or(part.len(), |(at, _)| at);
        self.text.push_str(&part[..end]);
        if taken > 0 {
            let merged = method == "office"
                && self.blocks.last().is_some_and(|last| {
                    last["method"] == "office" && last["location"] == *location
                });
            if merged {
                self.blocks.last_mut().expect("merged block")["end"] = json!(self.next() + taken);
            } else {
                self.blocks.push(json!({"location":location,"method":method,
                    "start":self.next(),"end":self.next() + taken}));
            }
        }
        self.used += taken;
        (length > available).then_some(base)
    }
}

#[cfg(test)]
mod portion_tests {
    use super::*;

    #[test]
    fn offsets_blocks_and_budget_follow_the_document() {
        let page = |n: u64| json!({"page": n});
        let mut first = Portion::new(3, 0);
        assert_eq!(first.push("abc", &page(1), "text"), None);
        assert_eq!(first.push("dé€f", &page(2), "text"), None);
        assert_eq!((first.text.as_str(), first.next()), ("dé€f", 7));
        assert_eq!(
            first.blocks,
            [json!({"location":page(2),"method":"text","start":3,"end":7})]
        );
        // A resumed read starts inside the block its bookmark names.
        let mut resumed = Portion::new(5, 3);
        assert_eq!(resumed.push("dé€f", &page(2), "text"), None);
        assert_eq!(
            (resumed.text.as_str(), resumed.blocks[0]["start"].as_u64()),
            ("€f", Some(5))
        );
        // Neighbouring office lines of one sheet are one block; the budget ends inside the long one.
        let sheet = json!({"sheet": "A"});
        let mut office = Portion::new(0, 0);
        assert_eq!(office.push("A!A1: x\n", &sheet, "office"), None);
        assert_eq!(
            office.push(&"y".repeat(MAX_TEXT), &sheet, "office"),
            Some(8)
        );
        assert_eq!(office.text.chars().count(), MAX_TEXT);
        assert_eq!(
            office.blocks,
            [json!({"location":sheet,"method":"office","start":0,"end":MAX_TEXT})]
        );
    }
}

/// The document core's program, `lumen-document`.
pub(crate) fn program() -> Option<PathBuf> {
    let path = PathBuf::from(
        std::env::var_os("LUMEN_DOCUMENT_BIN")
            .unwrap_or_else(|| "/usr/local/bin/lumen-document".into()),
    );
    (path.is_absolute() && path.is_file()).then_some(path)
}

fn code(name: &str) -> &'static str {
    match name {
        "password_required" => "password_required",
        "resource_limit" => "resource_limit",
        "parser_unavailable" => "parser_unavailable",
        _ => "parse_failed",
    }
}

/// The page view the reader left in its folder: a JPEG within the model's picture budget.
fn view(folder: &Path, page: u32, size: &Value) -> Result<Value, &'static str> {
    use base64::Engine;
    use rustix::fs::{Mode, OFlags, open};
    // The folder was writable for the reader: no link is followed and only a plain file is read.
    let file = open(
        folder.join("view.jpg"),
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK,
        Mode::empty(),
    )
    .map_err(|_| "parse_failed")?;
    let file = File::from(file);
    let mut bytes = Vec::new();
    if !file.metadata().is_ok_and(|meta| meta.is_file())
        || file.take(90001).read_to_end(&mut bytes).is_err()
        || bytes.len() > 90000
        || !bytes.starts_with(b"\xff\xd8")
    {
        return Err("parse_failed");
    }
    let side = |name: &str| size[name].as_u64().filter(|v| (1..=1600).contains(v));
    let (Some(width), Some(height)) = (side("width"), side("height")) else {
        return Err("parse_failed");
    };
    Ok(json!({
        "text": format!("Visual source view, page/image {page}. Read only what is visible. \
    The text layer was not inspected in this view. Do not infer that extraction failed or no text exists; \
    read without page to inspect textual content."),
        "next_offset": null, "truncated": false,
        "blocks": [{"location":{"page":page},"method":"image","width":width,"height":height}],
        "coverage": {"text_extraction_performed": false},
        "_image": {"mime_type":"image/jpeg","data":base64::engine::general_purpose::STANDARD.encode(bytes)},
    }))
}

/// Reads with `lumen-document`, the document core shared with the desktop, behind `isolate`: no
/// network, no credentials, only its own folder writable. Its blocks arrive as JSON lines; the
/// portion protocol (offset, budget, bookmark) stays here. Between two pages of a PDF it lends its `place` to whoever
/// waits for one and goes on at the next page: the caller sees one reading. `whole`: not one portion but the whole text,
/// as far as a request to the server takes it (`next_offset` says that there is more).
#[allow(clippy::too_many_arguments)]
pub(crate) async fn decode(
    mut source: File,
    format: &str,
    offset: u64,
    page: Option<u32>,
    resume: Option<Value>,
    root: &Path,
    place: &mut DocumentPlace,
    whole: bool,
    languages: &crate::text_languages::Languages,
) -> Result<Value, &'static str> {
    if page.is_some_and(|p| p == 0 || offset != 0 || !matches!(format, "pdf" | "image")) {
        return Err("parse_failed");
    }
    if let Some(value) = resume.as_ref()
        && (format != "pdf"
            || value.as_object().is_none_or(|v| v.len() != 2)
            || value["page"].as_u64().is_none()
            || value["base"].as_u64().is_none_or(|v| v > offset))
    {
        return Err("parse_failed");
    }
    let unavailable = |_| "parser_unavailable";
    let (scratch, _lease) = scratch(root).map_err(unavailable)?;
    let binary = program().ok_or("parser_unavailable")?;
    let (Some(binary), Some(folder)) = (binary.to_str(), scratch.path().to_str()) else {
        return Err("parser_unavailable");
    };
    let (mut first, base) = resume.as_ref().map_or((0, 0), |v| {
        (
            v["page"].as_u64().unwrap_or(0),
            v["base"].as_u64().unwrap_or(0),
        )
    });
    // The reader starts behind the kernel boundary of `isolate`; tests name another launcher.
    let launcher = match std::env::var_os("LUMEN_READER_SANDBOX") {
        Some(program) => PathBuf::from(program),
        None => std::env::current_exe().map_err(unavailable)?,
    };
    let deadline = tokio::time::Instant::now() + TIMEOUT;
    let started = Instant::now();
    let mut held = started;
    // Running out of time says something about the file only for a reading that never waited for its place.
    let mut overrun = "resource_limit";
    let mut coverage = json!({"text_extraction_performed": page.is_none() && format != "wav"});
    let mut portion = Portion::new(offset, base);
    if whole {
        portion.budget = crate::task_create::PROMPT_BODY as u64;
    }
    let (mut size, mut cut, mut failure) = (Value::Null, None, None);
    let mut line = Vec::new();
    // One reader for each time the place is held.
    loop {
        let (mode, position) = match page {
            Some(page) => ("view", page.to_string()),
            None => ("blocks", first.to_string()),
        };
        let request = lumen_isolate::arguments(&json!({
            "root": folder,
            "binary": binary,
            "argv": [binary, mode, format, folder, position],
            // One thread for Tesseract: two readings run side by side on the two CPUs of a pod.
            "env": {"HOME": folder, "TMPDIR": folder, "MAGICK_TEMPORARY_PATH": folder,
                "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin", "OMP_THREAD_LIMIT": "1",
                "LUMEN_OCR_LANGUAGES": languages.as_str()},
            "parent": std::process::id(),
            "chdir": true,
            "limits": {"memory": 1536u64 << 20, "file": 32u64 << 20, "cpu": 120},
            "scope": {"read_only": ["/etc/fonts", "/etc/ImageMagick-6", "/etc/ImageMagick-7"]},
        }));
        source.rewind().map_err(unavailable)?;
        let mut child = Command::new(&launcher)
            .args(request)
            .env_clear()
            .stdin(source.try_clone().map_err(unavailable)?)
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .process_group(0)
            .kill_on_drop(true)
            .spawn()
            .map_err(unavailable)?;
        // Text recognition and picture tools are the reader's children; none outlives this read.
        let group = crate::taskexec_audio::Group::of(&child);
        let mut output = BufReader::new(child.stdout.take().ok_or("parser_unavailable")?);
        // The page after which somebody else is waiting for the place.
        let mut lend = None;
        loop {
            line.clear();
            let read = tokio::time::timeout_at(
                deadline,
                (&mut output).take(LINE_LIMIT).read_until(b'\n', &mut line),
            )
            .await
            .map_err(|_| overrun)?
            .map_err(|_| "parse_failed")?;
            if read == 0 {
                break;
            }
            if line.last() != Some(&b'\n') {
                return Err("parse_failed");
            }
            let value: Value = serde_json::from_slice(&line).map_err(|_| "parse_failed")?;
            // The page this line is the last word about.
            let mut done = None;
            if let Some(name) = value["error"].as_str() {
                failure = Some(code(name));
                break;
            }
            if page.is_some() {
                size = value;
            } else if let Some(info) = value["info"].as_object() {
                for (key, fact) in info {
                    coverage[key] = fact.clone();
                }
                // Each new start says it again; what was noted before stays.
                if format == "pdf" && coverage["pages_without_text"].is_null() {
                    coverage["pages_without_text"] = json!([]);
                    coverage["pages_unreadable"] = json!([]);
                }
            } else if let Some(blank) = value["blank"].as_u64().or(value["unread"].as_u64()) {
                // A page the core could neither read nor draw is named apart from an empty one.
                let list = if value["unread"].is_null() {
                    "pages_without_text"
                } else {
                    "pages_unreadable"
                };
                coverage[list]
                    .as_array_mut()
                    .ok_or("parse_failed")?
                    .push(json!(blank));
                // Not read only because its time ran out: said apart, the file is not damaged.
                if value["late"] == true {
                    if coverage["pages_late"].is_null() {
                        coverage["pages_late"] = json!([]);
                    }
                    coverage["pages_late"]
                        .as_array_mut()
                        .ok_or("parse_failed")?
                        .push(json!(blank));
                }
                done = Some(blank);
            } else {
                let (Some(part), Some(method)) = (value["text"].as_str(), value["method"].as_str())
                else {
                    return Err("parse_failed");
                };
                if part.contains('\0') {
                    return Err("parse_failed");
                }
                let location = &value["location"];
                done = location["page"].as_u64();
                if let Some(base) = portion.push(part, location, method) {
                    cut = Some(done.map(|at| json!({"page": at - 1, "base": base})));
                    break;
                }
            }
            if let Some(at) = done
                && format == "pdf"
                && coverage["pages"].as_u64().is_some_and(|pages| at < pages)
            {
                // A long PDF is read in slices of time: the bookmark continues with the next page.
                if !whole && portion.used > 0 && started.elapsed() >= SLICE {
                    cut = Some(Some(json!({"page": at, "base": portion.next()})));
                    break;
                }
                if held.elapsed() >= HOLD && place.wanted().await {
                    lend = Some(at);
                    break;
                }
            }
        }
        let Some(at) = lend else {
            if cut.is_none() {
                let status = tokio::time::timeout_at(deadline, child.wait())
                    .await
                    .map_err(|_| overrun)?
                    .map_err(unavailable)?;
                if let Some(failure) = failure {
                    return Err(failure);
                }
                match status.code() {
                    Some(0) => {}
                    None => return Err("resource_limit"),
                    // The launcher could not set up the kernel boundary or start the reader.
                    Some(126) => return Err("isolation_unavailable"),
                    Some(_) => return Err("parse_failed"),
                }
            }
            break;
        };
        // The reader is gone before the place is: only who holds one has a reader.
        drop(group);
        child.kill().await.map_err(unavailable)?;
        // With something to hand back, wait only for the rest of the slice; else as long as the call may take.
        let wait = if portion.used > 0 && !whole {
            SLICE.saturating_sub(started.elapsed())
        } else {
            deadline.saturating_duration_since(tokio::time::Instant::now())
        };
        if !place.lend(wait).await {
            if portion.used == 0 || whole {
                return Err("busy");
            }
            cut = Some(Some(json!({"page": at, "base": portion.next()})));
            break;
        }
        (first, held, overrun) = (at, Instant::now(), "busy");
    }
    if let Some(page) = page {
        return view(scratch.path(), page, &size);
    }
    // Only the index worker asks for this structural fact. It never enters a text block or tool result.
    if format == "pdf-forms" {
        return coverage["fields"]
            .as_bool()
            .map(Value::Bool)
            .ok_or("parse_failed");
    }
    if cut.is_none() && format != "text" && offset == 0 && portion.text.trim().is_empty() {
        // Nothing readable is not the same as nothing written.
        let unread = coverage["pages_unreadable"].as_array();
        return Err(if coverage["pages_late"].is_array() {
            "resource_limit"
        } else if unread.is_some_and(|pages| !pages.is_empty()) {
            "parse_failed"
        } else {
            "no_content"
        });
    }
    let next = cut.is_some().then(|| portion.next());
    let mut result = json!({"text":portion.text,"next_offset":next,"truncated":next.is_some(),
        "blocks":portion.blocks,"coverage":coverage});
    if let Some(Some(bookmark)) = cut {
        result["_resume"] = bookmark;
    }
    Ok(result)
}

pub async fn read(
    State(database): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let headers = request.headers().clone();
    let mut tx = database.begin_device(&headers, "drive").await?;
    // A file of the desktop is read in the languages of the device's person.
    let languages = crate::text_languages::of_person(&mut tx).await?;
    tx.commit().await?;
    let Query(input) =
        Query::<Input>::try_from_uri(request.uri()).map_err(|_| crate::api::invalid())?;
    let format = format(&input.format)?.to_owned();
    let mut place = database
        .reading_place(input.offset > 0, crate::waiting::WAIT)
        .await?
        .ok_or({
            ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Der Dokumentleser ist beschäftigt. Bitte den Leseaufruf gleich erneut versuchen.",
            )
        })?;
    let source = tokio::task::spawn_blocking(crate::file_content::scratch_file)
        .await
        .map_err(|_| crate::access::Error::Database)??;
    let mut target = tokio::fs::File::from_std(
        source
            .try_clone()
            .map_err(|_| crate::file_storage::DAMAGED)?,
    );
    let mut body = request.into_body().into_data_stream();
    tokio::time::timeout(Duration::from_secs(120), async {
        let mut size = 0u64;
        while let Some(chunk) = body.next().await {
            let chunk = chunk.map_err(|_| crate::api::invalid())?;
            size = size.saturating_add(chunk.len() as u64);
            if size > SOURCE_LIMIT {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Diese Datei überschreitet das Lesebudget des Servers.",
                ));
            }
            let space = rustix::fs::fstatvfs(&source).map_err(|_| crate::file_storage::DAMAGED)?;
            if space.f_bavail.saturating_mul(space.f_frsize)
                < 256 * 1024 * 1024 + chunk.len() as u64
            {
                return Err(crate::file_copy::STORAGE);
            }
            target
                .write_all(&chunk)
                .await
                .map_err(|_| crate::file_storage::DAMAGED)?;
        }
        target
            .flush()
            .await
            .map_err(|_| crate::file_storage::DAMAGED)?;
        Ok(())
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::REQUEST_TIMEOUT,
            "Die Übertragung hat zu lange gedauert.",
        )
    })??;
    drop(target);
    database
        .begin_device(&headers, "drive")
        .await?
        .commit()
        .await?;
    let reading = json!({"supported":true,"inspectable":true,"readable":null,"format":format,
        "limits":{"characters":MAX_TEXT,"source_bytes":SOURCE_LIMIT,"seconds":150,"memory_bytes":1536 * 1024 * 1024,"paginated":true},"reason":""});
    let root = PathBuf::from(std::env::var_os("LUMEN_COMPOSE_SCRATCH").ok_or({
        ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Der Verarbeitungsbereich ist nicht erreichbar.",
        )
    })?);
    let parsed = decode(
        source,
        &format,
        input.offset,
        None,
        None,
        &root,
        &mut place,
        false,
        &languages,
    )
    .await;
    drop(place);
    database
        .begin_device(&headers, "drive")
        .await?
        .commit()
        .await?;
    Ok(match parsed {
        Ok(mut result) => {
            result
                .as_object_mut()
                .expect("decoder result object")
                .remove("_resume");
            result["reading"] = reading;
            Json(result).into_response()
        }
        Err(code) => {
            let (error, code) = crate::document_source::Error::reading(code).told();
            let mut response = error.into_response();
            if let Some(code) = code {
                response
                    .headers_mut()
                    .insert("x-lumen-document-error", HeaderValue::from_static(code));
            }
            response
        }
    })
}
