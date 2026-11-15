//! Read-only configured mounts; client paths are walked by descriptor without symlinks.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    body::{Body, Bytes},
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::{IntoResponse, Response},
};
use caseless::Caseless;
use rustix::fs::{AtFlags, Dir, FileType, Mode, OFlags, open, openat, statat};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{collections::BTreeMap, fs::File, os::unix::fs::MetadataExt, sync::Arc, time::Duration};
use tokio::io::AsyncReadExt;
use uuid::Uuid;

const UNAVAILABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Quelle oder Datei ist nicht erreichbar. Symlinks werden nicht geöffnet.",
);
const QUOTE: &percent_encoding::AsciiSet = &percent_encoding::NON_ALPHANUMERIC
    .remove(b'-')
    .remove(b'_')
    .remove(b'.')
    .remove(b'~');

#[derive(Deserialize)]
struct Root {
    path: String,
    title: Option<String>,
}

fn roots() -> Result<BTreeMap<String, Root>, ApiError> {
    serde_json::from_str(&std::env::var("LUMEN_SOURCE_ROOTS").unwrap_or_else(|_| "{}".into()))
        .map_err(|_| UNAVAILABLE)
}

async fn session(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin(headers, method, Scope::Area("drive")).await?;
    if tx.session.device != Device::Browser {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Serverquelle ist für das Gerät nicht freigegeben.",
        ));
    }
    Ok(tx)
}

fn admin(tx: &RequestTransaction) -> Result<(), ApiError> {
    if !tx.session.admin {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur für die Serververwaltung.",
        ));
    }
    Ok(())
}

pub(crate) async fn options(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = session(&db, &headers, &Method::GET).await?;
    admin(&tx)?;
    let value = roots()?
        .into_iter()
        .map(|(key, root)| json!({"title":root.title.as_ref().unwrap_or(&key),"key":key}))
        .collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(value)))
}

pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    let photos = matches!(&tx.session.device, Device::Desktop { app, .. } if app == "photos");
    if tx.session.device != Device::Browser
        && !(photos
            && tx
                .project_resource_grants()
                .await?
                .is_some_and(|caps| caps.iter().any(|c| c == "drive")))
    {
        return Err(crate::access::Error::Scope.into());
    }
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT jsonb_build_object('id',id,'title',title) FROM sources ORDER BY title",
    )
    .fetch_all(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(|r| r.0).collect::<Vec<_>>()
    )))
}

pub(crate) async fn attach(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, slot) =
        crate::notes::input(&db, request, 16 * 1024, Some(Scope::Area("drive")), "drive").await?;
    let _slot = slot;
    let mut tx = session(&db, &headers, &Method::POST).await?;
    admin(&tx)?;
    let key = body["root_key"]
        .as_str()
        .filter(|v| !v.is_empty() && v.chars().count() <= 80)
        .ok_or_else(invalid)?;
    let root = roots()?.remove(key).ok_or(ApiError(
        StatusCode::BAD_REQUEST,
        "Diese Quelle ist nicht vom Server freigegeben.",
    ))?;
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO sources(id,data_owner,root_key,title) VALUES($1,$2::text::lumen_data_owner,$3,$4) ON CONFLICT(data_owner,root_key) DO UPDATE SET title=excluded.title RETURNING jsonb_build_object('id',id,'title',title)")
        .bind(Uuid::new_v4()).bind(Owner(tx.session.id,None).sql()).bind(key).bind(root.title.as_deref().unwrap_or(key)).fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(row.0))
}

pub(crate) async fn detach(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = session(&db, &headers, &Method::DELETE).await?;
    let removed = sqlx::query("DELETE FROM sources WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if removed == 0 {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Quelle nicht gefunden oder nicht freigegeben.",
        ));
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

#[derive(Deserialize)]
pub(crate) struct Location {
    #[serde(default)]
    path: String,
    #[serde(default)]
    preview: bool,
}

fn checked(path: &str, directory: bool) -> Result<(), ApiError> {
    if path.chars().count() > 2048 || !directory && path.is_empty() {
        return Err(invalid());
    }
    if !path.is_empty()
        && path
            .split('/')
            .any(|s| s.is_empty() || s == "." || s == ".." || s.contains('\0'))
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Ungültiger relativer Pfad.",
        ));
    }
    Ok(())
}

fn open_path(root: &str, path: &str, directory: bool) -> Result<File, ApiError> {
    let mut fd = open(
        root,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|_| UNAVAILABLE)?;
    if !path.is_empty() {
        let parts = path.split('/').collect::<Vec<_>>();
        for (index, part) in parts.iter().enumerate() {
            let mut flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
            if directory || index + 1 < parts.len() {
                flags |= OFlags::DIRECTORY;
            }
            fd = openat(&fd, *part, flags, Mode::empty()).map_err(|_| UNAVAILABLE)?;
        }
    }
    let file = File::from(fd);
    let metadata = file.metadata().map_err(|_| UNAVAILABLE)?;
    if !(if directory {
        metadata.is_dir()
    } else {
        metadata.is_file()
    }) {
        return Err(UNAVAILABLE);
    }
    Ok(file)
}

async fn source(
    db: &Database,
    headers: &HeaderMap,
    id: Uuid,
) -> Result<(String, String), ApiError> {
    let mut tx = session(db, headers, &Method::GET).await?;
    let row: Option<(String, String)> =
        sqlx::query_as("SELECT root_key,title FROM sources WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let (key, title) = row.ok_or(ApiError(StatusCode::NOT_FOUND, "Quelle nicht gefunden."))?;
    let root = roots()?.remove(&key).ok_or(ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Die Quelle ist momentan nicht verbunden.",
    ))?;
    tx.commit().await?;
    Ok((root.path, title))
}

async fn local<T: Send + 'static>(
    work: impl FnOnce() -> Result<T, ApiError> + Send + 'static,
) -> Result<T, ApiError> {
    // Keep a stalled NAS from filling the runtime's blocking pool.
    static SLOTS: std::sync::LazyLock<Arc<tokio::sync::Semaphore>> =
        std::sync::LazyLock::new(|| Arc::new(tokio::sync::Semaphore::new(4)));
    let permit = SLOTS.clone().try_acquire_owned().map_err(|_| UNAVAILABLE)?;
    tokio::time::timeout(
        Duration::from_secs(10),
        tokio::task::spawn_blocking(move || {
            let _permit = permit;
            work()
        }),
    )
    .await
    .map_err(|_| UNAVAILABLE)?
    .map_err(|_| UNAVAILABLE)?
}

pub(crate) async fn browse(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Query(location): Query<Location>,
) -> Result<Json<Value>, ApiError> {
    checked(&location.path, true)?;
    let (root, title) = source(&db, &headers, id).await?;
    let path = location.path;
    let value = local(move || {
        let fd = open_path(&root,&path,true)?;
        let mut dir = Dir::read_from(&fd).map_err(|_| UNAVAILABLE)?;
        let mut items = vec![];
        let mut truncated = false;
        for entry in &mut dir {
            let entry = entry.map_err(|_| UNAVAILABLE)?;
            let Ok(name) = entry.file_name().to_str() else {continue};
            if matches!(name,"."|"..") {continue;}
            if items.len()>=1000 {truncated=true;break;}
            let Ok(stat) = statat(&fd,entry.file_name(),AtFlags::SYMLINK_NOFOLLOW) else {continue};
            let kind = FileType::from_raw_mode(stat.st_mode);
            if !matches!(kind,FileType::Directory|FileType::RegularFile) {continue;}
            let directory = kind==FileType::Directory;
            let full = if path.is_empty() {name.to_owned()} else {format!("{path}/{name}")};
            items.push((!directory,name.chars().default_case_fold().collect::<String>(),json!({"name":name,"path":full,"directory":directory,"size":stat.st_size,"modified":stat.st_mtime as f64+stat.st_mtime_nsec as f64/1e9})));
        }
        items.sort_by(|a,b|a.0.cmp(&b.0).then(a.1.cmp(&b.1)));
        Ok(json!({"source":title,"path":path,"entries":items.into_iter().map(|v|v.2).collect::<Vec<_>>(),"truncated":truncated}))
    }).await?;
    // A detached mount cannot publish a completed browse after revocation.
    source(&db, &headers, id).await?;
    Ok(Json(value))
}

pub(crate) async fn content(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Query(location): Query<Location>,
) -> Result<Response, ApiError> {
    checked(&location.path, false)?;
    let (root, _) = source(&db, &headers, id).await?;
    let path = location.path.clone();
    let file = local(move || open_path(&root, &path, false)).await?;
    let size = file.metadata().map_err(|_| UNAVAILABLE)?.size();
    if size > 64 * 1024 * 1024 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Die Web-Vorschau ist auf 64 MB begrenzt.",
        ));
    }
    source(&db, &headers, id).await?;
    let name = location.path.rsplit('/').next().ok_or_else(invalid)?;
    let suffix = name.rsplit('.').next().unwrap_or("").to_ascii_lowercase();
    let mime = if location.preview {
        match suffix.as_str() {
            "png" => "image/png",
            "jpg" | "jpeg" | "jpe" | "jfif" => "image/jpeg",
            "webp" => "image/webp",
            "gif" => "image/gif",
            "asc" | "bat" | "c" | "cc" | "conf" | "cxx" | "el" | "f90" | "h" | "hh" | "hxx"
            | "ksh" | "log" | "pm" | "srt" | "text" | "txt" => "text/plain; charset=utf-8",
            _ => "application/octet-stream",
        }
    } else {
        "application/octet-stream"
    };
    let disposition = if mime == "application/octet-stream" {
        "attachment"
    } else {
        "inline"
    };
    let name = percent_encoding::utf8_percent_encode(name, QUOTE);
    let (send, receive) = tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(2);
    tokio::spawn(async move {
        let mut file = tokio::fs::File::from_std(file);
        let mut remaining = size;
        while remaining > 0 {
            let mut buffer = vec![0; (remaining as usize).min(128 * 1024)];
            let read = tokio::select! {
                _=send.closed()=>return,
                read=tokio::time::timeout(Duration::from_secs(10),file.read(&mut buffer))=>read,
            };
            match read {
                Ok(Ok(n)) if n > 0 => {
                    remaining -= n as u64;
                    buffer.truncate(n);
                    if send.send(Ok(Bytes::from(buffer))).await.is_err() {
                        return;
                    }
                }
                _ => {
                    let _ = send
                        .send(Err(std::io::Error::other("Dateiübertragung beendet.")))
                        .await;
                    return;
                }
            }
        }
    });
    Ok((
        [
            ("content-type", mime.to_owned()),
            ("cache-control", "no-store".into()),
            (
                "content-security-policy",
                "default-src 'none'; sandbox".into(),
            ),
            (
                "content-disposition",
                format!("{disposition}; filename*=UTF-8''{name}"),
            ),
        ],
        Body::from_stream(tokio_stream::wrappers::ReceiverStream::new(receive)),
    )
        .into_response())
}
