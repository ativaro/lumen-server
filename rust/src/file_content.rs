//! The two existing content contracts; bounded reads recheck authority before releasing bytes.
use std::{
    collections::HashMap,
    os::{fd::AsRawFd, unix::fs::MetadataExt},
    path::PathBuf,
    time::Duration,
};

use axum::{
    body::{Body, Bytes},
    extract::{MatchedPath, Path, Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use percent_encoding::{AsciiSet, NON_ALPHANUMERIC, utf8_percent_encode};
use serde_json::Value;
use sha2::{Digest, Sha256};
use tokio::{io::AsyncWriteExt, sync::mpsc};
use uuid::Uuid;

use crate::{
    access::{Database, DocumentPlace, Scope},
    api::{ApiError, invalid},
    file_read,
    file_storage::{DAMAGED, Location, Object},
};

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Ergebnisdatei wurde während des Lesens geändert oder entzogen.",
);
const PDF_BUSY: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die PDF-Vorschau ist beschäftigt. Bitte erneut versuchen.",
);
pub const QUOTE: &AsciiSet = &NON_ALPHANUMERIC
    .remove(b'-')
    .remove(b'_')
    .remove(b'.')
    .remove(b'~')
    .remove(b'/');
const FIELDS: &[&str] = &[
    "id",
    "family",
    "version",
    "revision",
    "purpose",
    "author_id",
    "data_owner",
    "mime",
    "current",
    "trashed",
    "size",
    "sha256",
    "storage_target",
    "storage_key",
];

struct Reader {
    database: Database,
    headers: HeaderMap,
    identity: Uuid,
    bridge: bool,
    photo: Option<String>,
    locked_header: Option<bool>,
    pdf: Option<String>,
    note_asset: Option<crate::note_assets::Source>,
    inbox_attachment: Option<(Uuid, bool)>,
    // audio: an Audio Studio recording read by `audio_media::recording`.
    recording: bool,
    // devices2: `GET /bridge/artifacts/{id}`, a task result or a claimed one-file desktop request.
    artifact: bool,
    project_output: Option<(Uuid, Uuid)>,
    // chat: a message of a chat. Its attached file (`chat::attachment`), or the file it names that its sender lets
    // be read (`chat_links::file`).
    chat: Option<(Uuid, Uuid, Option<Uuid>)>,
}
impl Reader {
    async fn inspect(
        &self,
        storage: bool,
    ) -> Result<(Value, bool, Option<Uuid>, Option<Location>), ApiError> {
        let mut request = if let Some((project, turn)) = self.project_output {
            let uri = format!("/api/project-collections/{project}/outputs/{turn}/content")
                .parse()
                .map_err(|_| invalid())?;
            crate::project_collections::begin(&self.database, &self.headers, &Method::GET, &uri)
                .await?
        } else if self.chat.is_some() {
            crate::chat::begin(&self.database, &self.headers, Method::GET).await?
        } else if self.inbox_attachment.is_some() {
            self.database
                .begin(&self.headers, &Method::GET, Scope::Area("inbox"))
                .await?
        } else if self.pdf.is_some() {
            self.database
                .begin(&self.headers, &Method::GET, Scope::Area("translate"))
                .await?
        } else if self.note_asset.is_some() {
            self.database.begin_device(&self.headers, "notes").await?
        } else if self.artifact {
            self.database
                .begin_device(&self.headers, "artifacts")
                .await?
        } else if self.bridge {
            self.database.begin_device(&self.headers, "drive").await?
        } else if self.recording {
            crate::audio_media::begin(&self.database, &self.headers, &Method::GET, None).await?
        } else if self.photo.is_some() || self.locked_header.is_some() {
            self.database
                .begin(&self.headers, &Method::GET, Scope::Area("photos"))
                .await?
        } else {
            self.database
                .begin(
                    &self.headers,
                    &Method::GET,
                    Scope::File { inbox_copy: true },
                )
                .await?
        };
        if let Some((project, turn)) = self.project_output {
            let (task, _) = crate::project_file_updates::authorize(
                &mut request,
                self.database.origin(),
                project,
                turn,
                false,
            )
            .await?;
            if task["state"] != "completed"
                || task["artifact_id"] != serde_json::json!(self.identity)
            {
                return Err(CHANGED);
            }
            let document = crate::project_outputs::document(&mut request, turn).await?;
            crate::project_outputs::evidence(&mut request, project, &document, false).await?;
            let row:Option<sqlx::types::Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1 AND purpose='task_result' AND author_id=lumen_uid() AND NOT trashed AND current").bind(self.identity).fetch_optional(request.connection()).await?;
            let row = row.ok_or(CHANGED)?.0;
            let location = if storage {
                Some(request.file_storage(self.identity).await?)
            } else {
                None
            };
            request.commit().await?;
            return Ok((row, false, None, location));
        }
        if let Some((chat, message, named)) = self.chat {
            let (row, location) = match named {
                Some(id) => {
                    crate::chat_links::file(&mut request, chat, message, id, storage).await?
                }
                None => crate::chat::attachment(&mut request, chat, message, storage).await?,
            };
            request.commit().await?;
            return Ok((row, false, None, location));
        }
        if self.recording {
            let binding = file_read::binding(&mut request, self.identity).await?;
            let origin = self.database.origin();
            let row =
                crate::audio_media::recording(&mut request, self.identity, origin, true).await?;
            file_read::same_binding(&mut request, self.identity, binding).await?;
            let location = if storage {
                Some(request.file_storage(self.identity).await?)
            } else {
                None
            };
            request.commit().await?;
            return Ok((row, false, binding, location));
        }
        if let Some((draft, preview)) = self.inbox_attachment {
            let (row, location) = crate::inbox_attachments::snapshot(
                &mut request,
                draft,
                self.identity,
                preview,
                storage,
            )
            .await?;
            request.commit().await?;
            return Ok((row, false, None, location));
        }
        if let Some(part) = &self.pdf {
            crate::compose_pdf::request_reader(&mut request, self.database.origin()).await?;
            let proof = crate::compose_pdf::read(
                &mut request,
                self.identity,
                self.database.origin(),
                "artifacts",
            )
            .await?
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "PDF-Auftrag nicht gefunden.",
            ))?;
            let row = proof[if part == "original" {
                "source"
            } else {
                "output"
            }]
            .clone();
            if row.is_null() {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Das PDF-Ergebnis ist noch nicht bereit.",
                ));
            }
            let id = crate::drive_edit::id(&row, "id")?.ok_or(DAMAGED)?;
            let location = if storage {
                Some(request.file_storage(id).await?)
            } else {
                None
            };
            request.commit().await?;
            return Ok((row, true, Some(self.identity), location));
        }
        if let Some(header) = self.locked_header {
            let mut row = crate::photo_locked::snapshot(&mut request, self.identity).await?;
            let location = if storage {
                Some(request.file_storage(self.identity).await?)
            } else {
                None
            };
            if header {
                let size = row["_header_size"].as_u64().ok_or(DAMAGED)?;
                if size < 24 || size > row["size"].as_u64().ok_or(DAMAGED)? {
                    return Err(DAMAGED);
                }
                row["size"] = Value::from(size);
            }
            request.commit().await?;
            return Ok((row, false, None, location));
        }
        if let Some(kind) = &self.photo {
            let mut v = crate::photo_media::snapshot(
                &mut request,
                &[self.identity],
                kind,
                self.database.origin(),
            )
            .await?
            .remove(&self.identity)
            .ok_or(crate::photo_media::MISSING)?;
            let location = if storage {
                Some(
                    request
                        .photo_locations(&[self.identity], kind)
                        .await?
                        .remove(&v.id)
                        .ok_or(crate::photo_media::MISSING)?,
                )
            } else {
                None
            };
            v.row["_photo_stamp"] = v.stamp;
            v.row["_mobile"] = Value::Bool(matches!(
                request.session.device,
                crate::access::Device::Mobile(_)
            ));
            request.commit().await?;
            return Ok((v.row, v.bound, v.binding, location));
        }
        if let Some(source) = &self.note_asset {
            let row = crate::note_assets::snapshot(&mut request, source).await?;
            if row["id"] != self.identity.to_string() {
                return Err(CHANGED);
            }
            let location = if storage {
                Some(request.file_storage(self.identity).await?)
            } else {
                None
            };
            request.commit().await?;
            return Ok((row, false, None, location));
        }
        if self.artifact {
            // devices2: ordinary files only through a claimed desktop request; results as before.
            let purpose: String = sqlx::query_scalar("SELECT purpose FROM files WHERE id=$1")
                .bind(self.identity)
                .fetch_optional(request.connection())
                .await?
                .ok_or(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden."))?;
            if purpose == "user" {
                let row = crate::device_actions::artifact_file(
                    &mut request,
                    self.database.origin(),
                    self.identity,
                )
                .await?;
                let location = if storage {
                    Some(request.file_storage(self.identity).await?)
                } else {
                    None
                };
                request.commit().await?;
                return Ok((row, false, None, location));
            }
            if purpose != "task_result" {
                return Err(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden."));
            }
        } else if self.bridge {
            let purpose: String = sqlx::query_scalar("SELECT purpose FROM files WHERE id=$1")
                .bind(self.identity)
                .fetch_optional(request.connection())
                .await?
                .ok_or(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden."))?;
            if purpose != "user" {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Diese Datei gehört zu einer Lumen-App. Für Änderungen zuerst in Drive speichern.",
                ));
            }
        } else {
            file_read::authorize(&mut request, self.identity, true).await?;
        }
        let binding = file_read::binding(&mut request, self.identity).await?;
        let (row, bound) =
            file_read::file(&mut request, self.identity, binding, self.database.origin()).await?;
        file_read::same_binding(&mut request, self.identity, binding).await?;
        let location = if storage {
            Some(request.file_storage(self.identity).await?)
        } else {
            None
        };
        request.commit().await?;
        Ok((row, bound, binding, location))
    }
    async fn validate(
        &self,
        row: &Value,
        bound: bool,
        binding: Option<Uuid>,
    ) -> Result<(), ApiError> {
        let (current, current_bound, current_binding, _) = self.inspect(false).await?;
        if current_bound != bound
            || current_binding != binding
            || current["_photo_stamp"] != row["_photo_stamp"]
            || current["_action"] != row["_action"]
            || FIELDS.iter().any(|key| current[*key] != row[*key])
        {
            return Err(CHANGED);
        }
        Ok(())
    }
}

#[derive(Debug, PartialEq)]
struct Range {
    start: u64,
    end: u64,
    partial: bool,
}
fn range(
    size: u64,
    requested: Option<&str>,
    if_range: Option<&str>,
    etag: &str,
) -> Result<Range, ()> {
    let mut result = Range {
        start: 0,
        end: size,
        partial: false,
    };
    if let Some(value) = requested
        .filter(|s| !s.is_empty())
        .filter(|_| if_range.is_none_or(|s| s.is_empty() || s == etag))
    {
        let (start, end) = value
            .strip_prefix("bytes=")
            .and_then(|s| s.split_once('-'))
            .ok_or(())?;
        if size == 0
            || (start.is_empty() && end.is_empty())
            || !start.bytes().all(|b| b.is_ascii_digit())
            || !end.bytes().all(|b| b.is_ascii_digit())
        {
            return Err(());
        }
        // Saturating parses retain Python's arbitrary-length suffix/end semantics.
        let number = |s: &str| {
            s.bytes().fold(0_u64, |n, b| {
                n.saturating_mul(10).saturating_add((b - b'0') as u64)
            })
        };
        if start.is_empty() {
            let suffix = number(end);
            if suffix == 0 {
                return Err(());
            }
            result.start = size.saturating_sub(suffix);
        } else {
            result.start = number(start);
            if !end.is_empty() {
                result.end = number(end).saturating_add(1).min(size);
            }
            if result.start >= result.end {
                return Err(());
            }
        }
        result.partial = true;
    }
    Ok(result)
}

pub fn scratch_file() -> Result<std::fs::File, ApiError> {
    Ok(scratch()?.1)
}

pub(crate) fn scratch() -> Result<(PathBuf, std::fs::File), ApiError> {
    let path = PathBuf::from(std::env::var_os("LUMEN_COMPOSE_SCRATCH").ok_or(DAMAGED)?);
    let data =
        PathBuf::from(std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()));
    if !path.is_absolute()
        || path.canonicalize().map_err(|_| DAMAGED)? != path
        || path.ancestors().any(|p| p.is_symlink())
    {
        return Err(DAMAGED);
    }
    let dir = rustix::fs::open(
        &path,
        rustix::fs::OFlags::RDONLY
            | rustix::fs::OFlags::DIRECTORY
            | rustix::fs::OFlags::NOFOLLOW
            | rustix::fs::OFlags::CLOEXEC,
        rustix::fs::Mode::empty(),
    )
    .map_err(|_| DAMAGED)?;
    let stat = rustix::fs::fstatvfs(&dir).map_err(|_| DAMAGED)?;
    if rustix::fs::fstat(&dir).map_err(|_| DAMAGED)?.st_dev
        == data.metadata().map_err(|_| DAMAGED)?.dev()
    {
        return Err(DAMAGED);
    }
    if stat.f_bavail.saturating_mul(stat.f_frsize) < 256 * 1024 * 1024 {
        return Err(crate::file_copy::STORAGE);
    }
    let file =
        tempfile::tempfile_in(format!("/proc/self/fd/{}", dir.as_raw_fd())).map_err(|_| DAMAGED)?;
    Ok((path, file))
}

async fn verified(mut source: Object, row: &Value, pdf: bool) -> Result<Object, ApiError> {
    let expected = row["size"].as_u64().ok_or(DAMAGED)?;
    let limit = if pdf {
        64 * 1024 * 1024
    } else {
        2 * 1024 * 1024
    };
    if pdf && (expected == 0 || expected > limit) {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Die PDF-Datei überschreitet die Lesegrenze.",
        ));
    }
    if source.size != expected || source.size > limit {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Dateiinhalt stimmt nicht mit dieser Ergebnisfassung überein.",
        ));
    }
    let mut file = if pdf {
        Some(tokio::fs::File::from_std(
            tokio::task::spawn_blocking(scratch_file)
                .await
                .map_err(|_| DAMAGED)??,
        ))
    } else {
        None
    };
    let mut data = Vec::new();
    let mut digest = Sha256::new();
    let mut position = 0;
    while position < source.size {
        let chunk = source.read(position, 128 * 1024).await?;
        if chunk.is_empty() {
            return Err(DAMAGED);
        }
        position += chunk.len() as u64;
        digest.update(&chunk);
        if let Some(file) = file.as_mut() {
            file.write_all(&chunk).await.map_err(|_| DAMAGED)?;
        } else {
            data.extend_from_slice(&chunk);
        }
    }
    let hash = digest
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    if row["sha256"] != hash {
        return Err(ApiError(
            StatusCode::CONFLICT,
            if pdf {
                "Die PDF-Datei stimmt nicht mit ihrer bestätigten Fassung überein."
            } else {
                "Der Dateiinhalt stimmt nicht mit dieser Ergebnisfassung überein."
            },
        ));
    }
    if let Some(mut file) = file {
        file.flush().await.map_err(|_| DAMAGED)?;
        Ok(Object::snapshot(file, expected))
    } else {
        Ok(Object::memory(data))
    }
}

pub async fn download(
    State(database): State<Database>,
    Path(identity): Path<String>,
    route: MatchedPath,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let bridge = route.as_str().starts_with("/bridge/");
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let preview = if bridge {
        false
    } else {
        match params
            .get("preview")
            .map(|s| s.to_ascii_lowercase())
            .as_deref()
        {
            None | Some("false" | "0" | "off" | "no") => false,
            Some("true" | "1" | "on" | "yes") => true,
            _ => return Err(invalid()),
        }
    };
    let reader = Reader {
        database,
        headers,
        identity: Uuid::parse_str(&identity).map_err(|_| invalid())?,
        bridge,
        photo: None,
        locked_header: None,
        pdf: None,
        note_asset: None,
        inbox_attachment: None,
        recording: false,
        artifact: route.as_str() == "/bridge/artifacts/{identity}",
        project_output: None,
        chat: None,
    };
    serve(reader, preview).await
}

// audio: `GET /api/media/recordings/{identity}/content` is always a preview of the audio file.
pub async fn recording(
    State(database): State<Database>,
    Path(identity): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let reader = Reader {
        database,
        headers,
        identity: Uuid::parse_str(&identity).map_err(|_| invalid())?,
        bridge: false,
        photo: None,
        locked_header: None,
        pdf: None,
        note_asset: None,
        inbox_attachment: None,
        recording: true,
        artifact: false,
        project_output: None,
        chat: None,
    };
    serve(reader, true).await
}

// chat: `GET /api/chats/{chat}/messages/{message}/file`; with `preview` pictures and sound show in the page.
pub async fn chat_attachment(
    State(database): State<Database>,
    Path((chat, message)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    chat_file(database, (chat, message, None), headers, uri).await
}

// chat: `GET /api/chats/{chat}/messages/{message}/things/file/{id}/content`, the same way for a file of Drive that
// the message's sender lets be read.
pub async fn chat_lent_file(
    State(database): State<Database>,
    Path((chat, message, kind, id)): Path<(Uuid, Uuid, String, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    if kind != "file" {
        return Err(crate::chat::NO_MESSAGE);
    }
    chat_file(database, (chat, message, Some(id)), headers, uri).await
}

async fn chat_file(
    database: Database,
    chat: (Uuid, Uuid, Option<Uuid>),
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let reader = Reader {
        database,
        headers,
        identity: Uuid::nil(),
        bridge: false,
        photo: None,
        locked_header: None,
        pdf: None,
        note_asset: None,
        inbox_attachment: None,
        recording: false,
        artifact: false,
        project_output: None,
        chat: Some(chat),
    };
    serve(reader, params.get("preview").is_some_and(|v| v == "1")).await
}

pub async fn inbox_attachment(
    State(database): State<Database>,
    Path((draft, identity)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let preview = match params.get("preview") {
        Some(value) => {
            crate::drive_edit::boolean(&serde_json::json!({"preview":value}), "preview", None)?
        }
        None => false,
    };
    serve(
        Reader {
            database,
            headers,
            identity,
            bridge: false,
            photo: None,
            locked_header: None,
            pdf: None,
            note_asset: None,
            inbox_attachment: Some((draft, preview)),
            recording: false,
            artifact: false,
            project_output: None,
            chat: None,
        },
        preview,
    )
    .await
}

pub async fn photo(
    State(database): State<Database>,
    Path((identity, kind)): Path<(String, String)>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    if !matches!(kind.as_str(), "thumbnail" | "preview" | "playback") {
        return Err(invalid());
    }
    serve(
        Reader {
            database,
            headers,
            identity: Uuid::parse_str(&identity).map_err(|_| invalid())?,
            bridge: false,
            photo: Some(kind),
            locked_header: None,
            pdf: None,
            note_asset: None,
            inbox_attachment: None,
            recording: false,
            artifact: false,
            project_output: None,
            chat: None,
        },
        true,
    )
    .await
}

pub async fn note_asset(
    State(database): State<Database>,
    Path(checksum): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let source = crate::note_assets::source(checksum, &uri)?;
    let mut tx = database.begin_device(&headers, "notes").await?;
    let row = crate::note_assets::snapshot(&mut tx, &source).await?;
    let identity = Uuid::parse_str(row["id"].as_str().ok_or(DAMAGED)?).map_err(|_| DAMAGED)?;
    tx.commit().await?;
    serve(
        Reader {
            database,
            headers,
            identity,
            bridge: false,
            photo: None,
            locked_header: None,
            pdf: None,
            note_asset: Some(source),
            inbox_attachment: None,
            recording: false,
            artifact: false,
            project_output: None,
            chat: None,
        },
        false,
    )
    .await
}

pub async fn locked_photo(
    State(database): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    mut headers: HeaderMap,
) -> Result<Response, ApiError> {
    let header = uri.path().ends_with("/header");
    // The existing opaque-envelope endpoints ignore range requests.
    headers.remove("range");
    headers.remove("if-range");
    serve(
        Reader {
            database,
            headers,
            identity: Uuid::parse_str(&identity).map_err(|_| invalid())?,
            bridge: false,
            photo: None,
            locked_header: Some(header),
            pdf: None,
            note_asset: None,
            inbox_attachment: None,
            recording: false,
            artifact: false,
            project_output: None,
            chat: None,
        },
        false,
    )
    .await
}

/// The whole file as a single download sends it, for the archive (`drive_zip`): same rights, rechecked per chunk.
pub async fn whole(
    database: Database,
    mut headers: HeaderMap,
    identity: Uuid,
) -> Result<Response, ApiError> {
    headers.remove("range");
    headers.remove("if-range");
    let reader = Reader {
        database,
        headers,
        identity,
        bridge: false,
        photo: None,
        locked_header: None,
        pdf: None,
        note_asset: None,
        inbox_attachment: None,
        recording: false,
        artifact: false,
        project_output: None,
        chat: None,
    };
    serve(reader, false).await
}

async fn serve(reader: Reader, preview: bool) -> Result<Response, ApiError> {
    let (row, bound, binding, location) = reader.inspect(true).await?;
    let photo_cache = reader.photo.as_ref().map(|_| {
        if row["_mobile"] == true {
            "private, no-cache"
        } else {
            "private, no-store"
        }
    });
    let etag = format!("\"{}\"", row["sha256"].as_str().ok_or(DAMAGED)?);
    if let Some(policy) = photo_cache
        && reader
            .headers
            .get("if-none-match")
            .and_then(|h| h.to_str().ok())
            == Some(&etag)
    {
        return Response::builder()
            .status(StatusCode::NOT_MODIFIED)
            .header("etag", &etag)
            .header("cache-control", policy)
            .header("vary", "Cookie")
            .body(Body::empty())
            .map_err(|_| DAMAGED);
    }
    let pdf = bound && row["mime"] == "application/pdf";
    let slot: Option<DocumentPlace> = if pdf {
        Some(
            reader
                .database
                .copying_place(crate::waiting::WAIT)
                .await?
                .ok_or(PDF_BUSY)?,
        )
    } else {
        None
    };
    let prepare = async {
        let source = Object::open(location.ok_or(DAMAGED)?).await?;
        if bound {
            verified(source, &row, pdf).await
        } else {
            Ok(source)
        }
    };
    let mut source = tokio::time::timeout(Duration::from_secs(120), prepare)
        .await
        .map_err(|_| DAMAGED)??;
    // Recheck every download, including owner/device reads, after storage I/O and before each chunk.
    reader.validate(&row, bound, binding).await?;
    let size = row["size"].as_u64().ok_or(DAMAGED)?;
    let range = match range(
        size,
        reader
            .headers
            .get("range")
            .map(|s| s.to_str().unwrap_or("invalid")),
        reader
            .headers
            .get("if-range")
            .map(|s| s.to_str().unwrap_or("invalid")),
        &etag,
    ) {
        Ok(range) => range,
        Err(()) => {
            let mut response = ApiError(
                StatusCode::RANGE_NOT_SATISFIABLE,
                "Ungültiger Dateibereich.",
            )
            .into_response();
            response.headers_mut().insert(
                "content-range",
                format!("bytes */{size}").parse().map_err(|_| DAMAGED)?,
            );
            return Ok(response);
        }
    };
    let mime = row["mime"].as_str().ok_or(DAMAGED)?;
    let inline = reader.pdf.is_some()
        || preview && reader.project_output.is_some() && mime == "image/svg+xml"
        || preview
            && matches!(
                mime,
                "image/png"
                    | "image/jpeg"
                    | "image/webp"
                    | "image/gif"
                    | "text/plain"
                    | "audio/mpeg"
                    | "audio/wav"
                    | "audio/x-wav"
                    | "audio/ogg"
                    | "audio/webm"
                    | "audio/mp4"
                    | "audio/flac"
                    | "video/mp4"
                    | "video/webm"
                    | "video/ogg"
            );
    let mut response = Response::builder()
        .status(if range.partial {
            StatusCode::PARTIAL_CONTENT
        } else {
            StatusCode::OK
        })
        .header(
            "content-type",
            if inline {
                if mime == "text/plain" {
                    "text/plain; charset=utf-8"
                } else {
                    mime
                }
            } else {
                "application/octet-stream"
            },
        )
        .header("content-security-policy", "default-src 'none'; sandbox")
        .header(
            "content-disposition",
            format!(
                "{}; filename*=UTF-8''{}",
                if inline { "inline" } else { "attachment" },
                utf8_percent_encode(row["name"].as_str().ok_or(DAMAGED)?, QUOTE)
            ),
        )
        .header("etag", &etag)
        .header("accept-ranges", "bytes")
        .header("content-length", range.end - range.start);
    if let Some(policy) = photo_cache {
        response = response
            .header("cache-control", policy)
            .header("vary", "Cookie");
    }
    if reader.locked_header.is_some()
        || reader.inbox_attachment.is_some()
        || reader.artifact
        || reader.chat.is_some()
    {
        response = response.header("cache-control", "no-store");
    }
    if range.partial {
        response = response.header(
            "content-range",
            format!("bytes {}-{}/{size}", range.start, range.end - 1),
        );
    }
    let (send, receive) = mpsc::channel::<Result<Bytes, std::io::Error>>(1);
    tokio::spawn(async move {
        let _slot = slot;
        let transfer = async {
            let mut position = range.start;
            while position < range.end {
                let data = source
                    .read(position, (range.end - position).min(128 * 1024) as usize)
                    .await?;
                if data.is_empty() {
                    return Err(DAMAGED);
                }
                reader.validate(&row, bound, binding).await?;
                position += data.len() as u64;
                if send.send(Ok(Bytes::from(data))).await.is_err() {
                    return Ok(());
                }
            }
            Ok::<_, ApiError>(())
        };
        let expires = async {
            if pdf {
                tokio::time::sleep(Duration::from_secs(180)).await;
            } else {
                std::future::pending::<()>().await;
            }
        };
        let outcome = tokio::select! { _=send.closed()=>return, _=expires=>Err(DAMAGED), result=transfer=>result };
        if outcome.is_err() {
            let _ = send.try_send(Err(std::io::Error::other("Dateiübertragung beendet.")));
        }
    });
    response
        .body(Body::from_stream(
            tokio_stream::wrappers::ReceiverStream::new(receive),
        ))
        .map_err(|_| DAMAGED)
}

pub async fn compose_pdf(
    State(database): State<Database>,
    Path((identity, part)): Path<(String, String)>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    if !matches!(part.as_str(), "original" | "result") {
        return Err(invalid());
    }
    serve(
        Reader {
            database,
            headers,
            identity: Uuid::parse_str(&identity).map_err(|_| invalid())?,
            bridge: false,
            photo: None,
            locked_header: None,
            pdf: Some(part),
            note_asset: None,
            inbox_attachment: None,
            recording: false,
            artifact: false,
            project_output: None,
            chat: None,
        },
        true,
    )
    .await
}

/// The same bounded streaming path, with project/device/source authority rechecked per read.
pub async fn project_output(
    State(database): State<Database>,
    Path((project, turn)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Response, ApiError> {
    let mut tx = crate::project_collections::begin(&database, &headers, &Method::GET, &uri).await?;
    let (task, _) =
        crate::project_file_updates::authorize(&mut tx, database.origin(), project, turn, false)
            .await?;
    let identity = task["artifact_id"]
        .as_str()
        .and_then(|s| s.parse().ok())
        .ok_or(CHANGED)?;
    tx.commit().await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let preview = match params.get("preview").map(String::as_str) {
        None | Some("false") => false,
        Some("true") => true,
        _ => return Err(invalid()),
    };
    serve(
        Reader {
            database,
            headers,
            identity,
            bridge: false,
            photo: None,
            locked_header: None,
            pdf: None,
            note_asset: None,
            inbox_attachment: None,
            recording: false,
            artifact: false,
            project_output: Some((project, turn)),
            chat: None,
        },
        preview,
    )
    .await
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ranges_match_existing_single_range_contract() {
        assert_eq!(
            range(10, Some("bytes=2-4"), None, "e"),
            Ok(Range {
                start: 2,
                end: 5,
                partial: true
            })
        );
        assert_eq!(range(10, Some("bytes=-3"), None, "e").unwrap().start, 7);
        assert_eq!(
            range(10, Some("bytes=3-99999999999999999999999999"), None, "e")
                .unwrap()
                .end,
            10
        );
        assert_eq!(
            range(10, Some("bytes=-99999999999999999999999999"), None, "e")
                .unwrap()
                .start,
            0
        );
        for value in [
            "bytes=10-",
            "bytes=3-2",
            "bytes=-0",
            "bytes=-",
            "bytes=+1-",
            "bytes=0-2,5-7",
            "bytes=1-2x",
            " bytes=1-2",
        ] {
            assert!(range(10, Some(value), None, "e").is_err(), "{value}");
        }
        assert!(range(0, Some("bytes=0-"), None, "e").is_err());
        assert!(!range(0, None, None, "e").unwrap().partial);
        assert!(
            !range(10, Some("broken"), Some("other"), "e")
                .unwrap()
                .partial
        );
    }
}
