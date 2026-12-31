//! A bounded, read-only descriptor walk becomes a durable import preview after reauthorization.
use crate::{
    access::{Database, Error, RequestTransaction, Scope},
    api::{ApiError, invalid},
    drive_edit,
    file_upload::{self, Owner},
    photo_catalog::FORMATS,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
};
use rustix::fs::{AtFlags, Dir, FileType, Mode, OFlags, fstat, open, openat, statat};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use std::{
    os::fd::OwnedFd,
    time::{Duration, Instant},
};
use uuid::Uuid;
const SOURCE: ApiError = ApiError(StatusCode::NOT_FOUND, "Quelle nicht gefunden.");
const UNAVAILABLE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die Quelle oder Datei ist nicht erreichbar. Symlinks werden nicht geöffnet.",
);
const LARGE: ApiError = ApiError(
    StatusCode::PAYLOAD_TOO_LARGE,
    "Die Vorschau ist zu groß. Bitte einen Unterordner wählen.",
);
#[derive(PartialEq, Eq)]
pub(crate) struct Source {
    pub owner: Owner,
    key: String,
}
pub(crate) async fn source(tx: &mut RequestTransaction, id: Uuid) -> Result<Source, ApiError> {
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,root_key FROM sources WHERE id=$1").bind(id).fetch_optional(tx.connection()).await?.ok_or(SOURCE)?;
    Ok(Source {
        owner: Owner::row(&row)?,
        key: row.try_get("root_key")?,
    })
}
impl Source {
    pub(crate) fn open(&self, path: &str) -> Result<OwnedFd, ApiError> {
        self.open_path(path, true)
    }
    pub(crate) fn open_file(&self, path: &str) -> Result<OwnedFd, ApiError> {
        self.open_path(path, false)
    }
    fn open_path(&self, path: &str, directory: bool) -> Result<OwnedFd, ApiError> {
        if path.starts_with('/')
            || path
                .split('/')
                .any(|p| (!path.is_empty() && matches!(p, "" | "." | "..")) || p.contains('\0'))
        {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Ungültiger relativer Pfad.",
            ));
        }
        let roots: Value = serde_json::from_str(
            &std::env::var("LUMEN_SOURCE_ROOTS").unwrap_or_else(|_| "{}".into()),
        )
        .map_err(|_| UNAVAILABLE)?;
        let root = roots[&self.key]["path"].as_str().ok_or(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die Quelle ist momentan nicht verbunden.",
        ))?;
        let flags = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
        let mut fd = open(root, flags, Mode::empty()).map_err(|_| UNAVAILABLE)?;
        let parts = path
            .split('/')
            .filter(|p| !p.is_empty())
            .collect::<Vec<_>>();
        for (index, part) in parts.iter().enumerate() {
            let mut flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
            if directory || index + 1 < parts.len() {
                flags |= OFlags::DIRECTORY;
            }
            fd = openat(&fd, *part, flags, Mode::empty()).map_err(|_| UNAVAILABLE)?;
        }
        let info = fstat(&fd).map_err(|_| UNAVAILABLE)?;
        if FileType::from_raw_mode(info.st_mode)
            != if directory {
                FileType::Directory
            } else {
                FileType::RegularFile
            }
        {
            return Err(UNAVAILABLE);
        }
        Ok(fd)
    }
}
struct Item {
    path: String,
    size: i64,
    stamp: Value,
    mime: String,
    error: &'static str,
}
fn walk(
    fd: &OwnedFd,
    prefix: &str,
    recursive: bool,
    depth: usize,
    began: Instant,
    items: &mut Vec<Item>,
    entries_seen: &mut usize,
) -> Result<(), ApiError> {
    if depth > 32 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Zu viele Unterordner. Bitte einen kleineren Ordner wählen.",
        ));
    }
    let entries = Dir::read_from(fd).map_err(|_| UNAVAILABLE)?;
    for entry in entries {
        let entry = entry.map_err(|_| UNAVAILABLE)?;
        let name = entry.file_name();
        if matches!(name.to_bytes(), b"." | b"..") {
            continue;
        }
        *entries_seen += 1;
        if *entries_seen > 10000 || began.elapsed() > Duration::from_secs(20) {
            return Err(LARGE);
        }
        let text = name.to_string_lossy();
        let path = if prefix.is_empty() {
            text.to_string()
        } else {
            format!("{prefix}/{text}")
        };
        let info = statat(fd, name, AtFlags::SYMLINK_NOFOLLOW);
        let info = match info {
            Ok(s) if name.to_str().is_ok() && path.chars().count() <= 2048 => s,
            _ => {
                items.push(Item {
                    path,
                    size: 0,
                    stamp: json!([]),
                    mime: String::new(),
                    error: "Datei oder Ordner nicht lesbar.",
                });
                continue;
            }
        };
        let kind = FileType::from_raw_mode(info.st_mode);
        if kind == FileType::Directory {
            if recursive {
                let child = openat(
                    fd,
                    name,
                    OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                    Mode::empty(),
                )
                .map_err(|_| UNAVAILABLE)?;
                walk(
                    &child,
                    &path,
                    recursive,
                    depth + 1,
                    began,
                    items,
                    entries_seen,
                )?;
            }
            continue;
        }
        let suffix = std::path::Path::new(&path)
            .extension()
            .and_then(|v| v.to_str())
            .map(|v| format!(".{}", v.to_lowercase()))
            .unwrap_or_default();
        let mime = FORMATS.iter().find(|v| v.0 == suffix).map_or("", |v| v.1);
        let mut error = if kind != FileType::RegularFile {
            "Symlinks und Spezialdateien werden nicht importiert."
        } else if mime.is_empty() {
            "Dieses Format wird noch nicht unterstützt."
        } else if info.st_size <= 0 {
            "Die Datei ist leer."
        } else {
            ""
        };
        if drive_edit::name(&json!({"name":text})).is_err() {
            error = "Ungültiger Dateiname.";
        }
        let modified = i128::from(info.st_mtime) * 1_000_000_000 + i128::from(info.st_mtime_nsec);
        let changed = i128::from(info.st_ctime) * 1_000_000_000 + i128::from(info.st_ctime_nsec);
        let stamp = json!([
            info.st_dev,
            info.st_ino,
            info.st_size,
            i64::try_from(modified).map_err(|_| UNAVAILABLE)?,
            i64::try_from(changed).map_err(|_| UNAVAILABLE)?
        ]);
        items.push(Item {
            path,
            size: info.st_size,
            stamp,
            mime: mime.into(),
            error,
        });
    }
    Ok(())
}
/// A delivery may outlive the album chosen for it: one that is gone counts as none.
pub(crate) async fn existing_album(
    tx: &mut RequestTransaction,
    album: Option<Uuid>,
) -> Result<Option<Uuid>, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT id FROM photo_albums WHERE id=$1")
            .bind(album)
            .fetch_optional(tx.connection())
            .await?,
    )
}
pub(crate) async fn destination(
    tx: &mut RequestTransaction,
    folder: &mut Option<Uuid>,
    album: Option<Uuid>,
) -> Result<Owner, ApiError> {
    let owner = file_upload::destination(tx, folder, None).await?;
    let allowed:bool=sqlx::query_scalar("SELECT coalesce(lumen_data_role($1::text::lumen_data_owner) IN ('manager','editor'),false)").bind(owner.sql()).fetch_one(tx.connection()).await?;
    if !allowed {
        return Err(Error::Scope.into());
    }
    tx.upload_quota(&owner, 0, file_upload::quota()?).await?;
    *folder = Some(file_upload::photo_folder(tx, &owner, *folder).await?);
    if let Some(album) = album {
        let role:Option<bool>=sqlx::query_scalar("SELECT lumen_data_role(data_owner) IN ('manager','editor') FROM photo_albums WHERE id=$1 AND data_owner=$2::text::lumen_data_owner").bind(album).bind(owner.sql()).fetch_optional(tx.connection()).await?;
        match role {
            None => return Err(ApiError(StatusCode::NOT_FOUND, "Album nicht gefunden.")),
            Some(false) => return Err(Error::Scope.into()),
            _ => {}
        }
        sqlx::query("SELECT 1 FROM photo_albums WHERE id=$1 AND data_owner=$2::text::lumen_data_owner FOR UPDATE").bind(album).bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Album nicht gefunden."))?;
    }
    Ok(owner)
}
pub async fn scan(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let initial = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    if initial.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    initial.commit().await?;
    let raw = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 16384),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    if body.as_object().is_none_or(|o| {
        o.keys().any(|k| {
            !matches!(
                k.as_str(),
                "source_id" | "path" | "recursive" | "folder_id" | "album_id" | "parts"
            )
        })
    }) {
        return Err(invalid());
    }

    let album = drive_edit::id(&body, "album_id")?;
    let mut folder = drive_edit::id(&body, "folder_id")?;
    let path = body
        .get("path")
        .map_or(Some(""), Value::as_str)
        .filter(|p| p.chars().count() <= 2048)
        .ok_or_else(invalid)?
        .to_owned();
    let recursive = drive_edit::boolean(&body, "recursive", Some(true))?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    let owner = destination(&mut tx, &mut folder, album).await?;
    if let Some(parts) = body.get("parts") {
        let count = parts.as_i64().filter(|n| *n > 0).ok_or_else(invalid)?;
        if tx.session.device != crate::access::Device::Browser
            || ["source_id", "path", "recursive"]
                .iter()
                .any(|k| body.get(*k).is_some())
        {
            return Err(invalid());
        }
        let target = tx.upload_target(true).await?;
        let identity = Uuid::new_v4();
        sqlx::query("INSERT INTO photo_imports(id,data_owner,source_id,source_path,source_device,source_inode,storage_target,folder_id,album_id,parts,uploader) VALUES($1,$2::text::lumen_data_owner,$1,'',0,0,$3,$4,$5,$6,lumen_uid())")
            .bind(identity).bind(owner.sql()).bind(target).bind(folder).bind(album).bind(count).execute(tx.connection()).await?;
        tx.commit().await?;
        return crate::photo_history::imports(
            State(db),
            format!("/api/photos/imports/{identity}")
                .parse()
                .map_err(|_| invalid())?,
            headers,
        )
        .await;
    }
    let id = drive_edit::id(&body, "source_id")?.ok_or_else(invalid)?;
    let origin = source(&mut tx, id).await?;
    audience(&mut tx, &origin.owner, &owner).await?;
    let target = tx.upload_target(true).await?;
    tx.commit().await?;
    let slot = db.upload_slot().await?;
    let selected_path = path.clone();
    let (origin, root, items) = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        let root = origin.open(&selected_path)?;
        let stat = fstat(&root).map_err(|_| UNAVAILABLE)?;
        let mut items = Vec::new();
        walk(
            &root,
            &selected_path,
            recursive,
            0,
            Instant::now(),
            &mut items,
            &mut 0,
        )?;
        items.sort_by(|a, b| a.path.cmp(&b.path));
        Ok::<_, ApiError>((origin, stat, items))
    })
    .await
    .map_err(|_| Error::Database)??;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    if source(&mut tx, id).await? != origin
        || destination(&mut tx, &mut folder, album).await? != owner
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Importfreigabe wurde geändert. Bitte Vorschau neu erstellen.",
        ));
    }
    audience(&mut tx, &origin.owner, &owner).await?;
    let identity = Uuid::new_v4();
    sqlx::query("INSERT INTO photo_imports(id,data_owner,source_id,source_path,source_device,source_inode,storage_target,folder_id,album_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7,$8,$9)").bind(identity).bind(owner.sql()).bind(id).bind(path).bind(i64::try_from(root.st_dev).map_err(|_|UNAVAILABLE)?).bind(i64::try_from(root.st_ino).map_err(|_|UNAVAILABLE)?).bind(target).bind(folder).bind(album).execute(tx.connection()).await?;
    // One parameterized insert avoids a round trip for every file in the preview.
    let rows:Vec<Value>=items.iter().enumerate().map(|(i,v)|json!({"position":i,"path":v.path,"size":v.size,"stamp":v.stamp,"mime":v.mime,"state":if v.error.is_empty(){"pending"}else{"skipped"},"error":v.error})).collect();
    sqlx::query("INSERT INTO photo_import_items(import_id,data_owner,position,path,size,stamp,mime,state,error) SELECT $1,$2::text::lumen_data_owner,x.position,x.path,x.size,x.stamp,x.mime,x.state,x.error FROM jsonb_to_recordset($3::jsonb) AS x(position integer,path text,size bigint,stamp jsonb,mime text,state text,error text)").bind(identity).bind(owner.sql()).bind(SqlJson(rows)).execute(tx.connection()).await?;
    tx.commit().await?;
    crate::photo_history::imports(
        State(db),
        format!("/api/photos/imports/{identity}")
            .parse()
            .map_err(|_| invalid())?,
        headers,
    )
    .await
}
pub(crate) async fn audience(
    tx: &mut RequestTransaction,
    source: &Owner,
    destination: &Owner,
) -> Result<(), ApiError> {
    let allowed:bool=sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner) IS NOT NULL AND NOT EXISTS(SELECT 1 FROM lumen_data_members($2::text::lumen_data_owner) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) allowed WHERE allowed.user_id=recipient.user_id))").bind(source.sql()).bind(destination.sql()).fetch_one(tx.connection()).await?;
    if !allowed {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.",
        ));
    }
    Ok(())
}

/// The files of one selection, by path and size, before they are sent: what does not arrive is then named. The
/// browser sends a large selection in several requests.
pub async fn chosen(
    State(db): State<Database>,
    axum::extract::Path(import): axum::extract::Path<Uuid>,
    headers: axum::http::HeaderMap,
    Json(files): Json<Vec<(String, i64)>>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("photos"))
        .await?;
    if tx.session.device != crate::access::Device::Browser
        || files
            .iter()
            .any(|(path, size)| path.is_empty() || path.chars().count() > 2048 || *size < 0)
    {
        return Err(invalid());
    }
    let (paths, sizes): (Vec<String>, Vec<i64>) = files.into_iter().unzip();
    sqlx::query("SELECT 1 FROM photo_imports WHERE id=$1 AND uploader=lumen_uid() AND NOT abandoned FOR UPDATE")
        .bind(import)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(SOURCE)?;
    sqlx::query("INSERT INTO photo_import_chosen SELECT $1,x.path,x.size FROM unnest($2::text[],$3::bigint[]) x(path,size) ON CONFLICT DO NOTHING")
        .bind(import).bind(paths).bind(sizes).execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!({"id":import})))
}

/// Give up private reservations. Previously published files and their receipt survive.
pub async fn abandon(
    State(db): State<Database>,
    axum::extract::Path(import): axum::extract::Path<Uuid>,
    headers: axum::http::HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("photos"))
        .await?;
    if tx.session.device != crate::access::Device::Browser {
        return Err(Error::Scope.into());
    }
    let owner = crate::photo_submit::manifest(&mut tx, import).await?;
    tx.transfer_turn(&owner.key()).await?;
    let target: String = sqlx::query_scalar(
        "SELECT storage_target FROM photo_imports WHERE id=$1 AND uploader=lumen_uid() FOR UPDATE",
    )
    .bind(import)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(SOURCE)?;
    if sqlx::query_scalar::<_,bool>("SELECT EXISTS(SELECT FROM tasks WHERE photo_import_id=$1 AND state IN ('queued','running'))").bind(import).fetch_one(tx.connection()).await?{
        return Err(ApiError(StatusCode::CONFLICT,"Bitte zuerst den Import stoppen."));
    }
    tx.abandon_import(import, &target).await?;
    sqlx::query("UPDATE photo_imports SET abandoned=true WHERE id=$1")
        .bind(import)
        .execute(tx.connection())
        .await?;
    // What a note says stays with no photo: discarded before it found one, it is dropped with the delivery.
    sqlx::query("UPDATE photo_import_items SET staged=NULL,state='skipped',error='Import abgebrochen.',facts=CASE WHEN file_id IS NOT NULL THEN facts END WHERE import_id=$1 AND state='pending'").bind(import).execute(tx.connection()).await?;
    tx.commit().await?;
    db.reconcile_transfers().await?;
    Ok(Json(json!({"id":import})))
}
