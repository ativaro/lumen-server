//! Explicit native originals are decoded in the existing credential-free sandbox.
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
use tokio::{io::AsyncWriteExt, process::Command};
use tokio_stream::StreamExt;

use crate::{access::Database, api::ApiError};

const SOURCE_LIMIT: u64 = 512 * 1024 * 1024;
const MAX_TEXT: usize = 60000;
const TIMEOUT: Duration = Duration::from_secs(150);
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
    flock(&lease, FlockOperation::NonBlockingLockExclusive)?;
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

pub(crate) fn detail(code: &str) -> &'static str {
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

pub(crate) async fn decode(
    mut source: File,
    format: &str,
    offset: u64,
    page: Option<u32>,
    resume: Option<Value>,
    root: &Path,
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
    let mut output = tempfile::tempfile_in(scratch.path()).map_err(unavailable)?;
    source.rewind().map_err(unavailable)?;
    let python = PathBuf::from(
        std::env::var_os("LUMEN_READER_PYTHON").unwrap_or_else(|| "/usr/local/bin/python3".into()),
    );
    let worker = PathBuf::from(
        std::env::var_os("LUMEN_READER_WORKER")
            .unwrap_or_else(|| "/app/server/resource_portion_worker.py".into()),
    );
    if !python.is_absolute() || !worker.is_absolute() {
        return Err("parser_unavailable");
    }
    let mut child = Command::new(python)
        .arg("-I")
        .arg(worker)
        .arg("0")
        .arg(format)
        .arg(offset.to_string())
        .arg(scratch.path())
        .arg(page.map_or_else(|| "-".into(), |p| p.to_string()))
        .arg(
            serde_json::to_string(&resume.unwrap_or_else(|| json!({})))
                .map_err(|_| "parse_failed")?,
        )
        .arg(std::process::id().to_string())
        .stdin(source)
        .stdout(output.try_clone().map_err(unavailable)?)
        .stderr(Stdio::null())
        .env_clear()
        .env("LANG", "C.UTF-8")
        .kill_on_drop(true)
        .spawn()
        .map_err(unavailable)?;
    let start = Instant::now();
    let status = loop {
        if let Some(status) = child.try_wait().map_err(unavailable)? {
            break status;
        }
        if start.elapsed() >= TIMEOUT {
            let _ = child.kill().await;
            return Err("resource_limit");
        }
        if output.metadata().map_err(unavailable)?.len() > 300000 {
            let _ = child.kill().await;
            return Err("parse_failed");
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    };
    if status.code().is_none() {
        return Err("resource_limit");
    }
    if !status.success() {
        return Err("parse_failed");
    }
    output.rewind().map_err(unavailable)?;
    let mut raw = Vec::new();
    output
        .take(300001)
        .read_to_end(&mut raw)
        .map_err(unavailable)?;
    if raw.len() > 300000 {
        return Err("parse_failed");
    }
    let value: Value = serde_json::from_slice(&raw).map_err(|_| "parse_failed")?;
    if let Some(code) = value["error"].as_str() {
        return Err(match code {
            "password_required" => "password_required",
            "resource_limit" => "resource_limit",
            "parser_unavailable" => "parser_unavailable",
            "no_content" => "no_content",
            "isolation_unavailable" => "isolation_unavailable",
            _ => "parse_failed",
        });
    }
    let text = value["text"].as_str().ok_or("parse_failed")?;
    let length = text.chars().count();
    let end = offset.checked_add(length as u64).ok_or("parse_failed")?;
    if length > MAX_TEXT
        || text.contains('\0')
        || value.get("next_offset").is_none()
        || (!value["next_offset"].is_null()
            && (length == 0 || value["next_offset"].as_u64() != offset.checked_add(length as u64)))
    {
        return Err("parse_failed");
    }
    let mut result = json!({"text":text,"next_offset":value["next_offset"],"truncated":!value["next_offset"].is_null(),
        "blocks":value.get("blocks").cloned().unwrap_or_else(|| json!([])),
        "coverage":value.get("coverage").cloned().unwrap_or_else(|| json!({}))});
    if let Some(bookmark) = value.get("_resume").filter(|v| !v.is_null()) {
        if format != "pdf"
            || bookmark.as_object().is_none_or(|v| v.len() != 2)
            || bookmark["page"].as_u64().is_none()
            || bookmark["base"].as_u64().is_none_or(|v| v > end)
        {
            return Err("parse_failed");
        }
        result["_resume"] = bookmark.clone();
    }
    if let Some(image) = value.get("_image") {
        use base64::Engine;
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(image["data"].as_str().ok_or("parse_failed")?)
            .map_err(|_| "parse_failed")?;
        if page.is_none()
            || image["mime_type"] != "image/jpeg"
            || bytes.len() > 90000
            || !bytes.starts_with(b"\xff\xd8")
        {
            return Err("parse_failed");
        }
        result["_image"] = image.clone();
    }
    Ok(result)
}

pub(crate) async fn read(
    State(database): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    let headers = request.headers().clone();
    database
        .begin_device(&headers, "drive")
        .await?
        .commit()
        .await?;
    let Query(input) =
        Query::<Input>::try_from_uri(request.uri()).map_err(|_| crate::api::invalid())?;
    let format = format(&input.format)?.to_owned();
    let slot = database.pdf_read_slot().await?.ok_or({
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
                return Err(crate::file_storage::DAMAGED);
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
    let parsed = decode(source, &format, input.offset, None, None, &root).await;
    drop(slot);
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
            let mut response =
                ApiError(StatusCode::UNPROCESSABLE_ENTITY, detail(code)).into_response();
            response
                .headers_mut()
                .insert("x-lumen-document-error", HeaderValue::from_static(code));
            response
        }
    })
}
