//! Atomically publish derivatives and task completion after the current generation's authority check.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
    photo_catalog::{ELIGIBLE, mimes},
    photo_producer::Part,
};
use axum::http::StatusCode;
use rustix::fs::{Mode, OFlags, open, openat};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Row, types::Json as SqlJson};
use std::{
    fs::File,
    io::{Read, Seek, Write},
    os::fd::OwnedFd,
    path::PathBuf,
    time::{Duration, Instant},
};
use uuid::Uuid;
const DAMAGED: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Die erzeugte Fotoausgabe ist ungültig.",
);
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    parent: i32,
    task: Uuid,
    generation: i32,
    directory: PathBuf,
    metadata: Value,
    #[serde(default)]
    playback: bool,
    #[serde(default)]
    text: Option<String>,
    #[serde(default)]
    analysis: Option<Value>,
    #[serde(default)]
    models: Option<Value>,
    #[serde(default)]
    import_file: Option<Uuid>,
    #[serde(default)]
    permissions_revision: Option<i32>,
    #[serde(default)]
    continue_from: Option<Uuid>,
}
struct Output {
    file: File,
    size: i64,
    sha: String,
}
fn directory(input: &Input) -> Result<OwnedFd, ApiError> {
    let root = std::env::var_os("LUMEN_DATA")
        .map_or_else(|| PathBuf::from(".runtime/data"), PathBuf::from)
        .join("photo-jobs");
    let root = root.canonicalize().map_err(|_| DAMAGED)?;
    if input.directory.parent() != Some(root.as_path()) {
        return Err(DAMAGED);
    }
    let name = input
        .directory
        .file_name()
        .and_then(|v| v.to_str())
        .filter(|v| v.starts_with(&format!("{}-", input.task)))
        .ok_or(DAMAGED)?;
    let root = open(
        &root,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|_| DAMAGED)?;
    openat(
        &root,
        name,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|_| DAMAGED)
}
fn output(root: &OwnedFd, name: &str, limit: u64) -> Result<Output, ApiError> {
    let fd = openat(
        root,
        name,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|_| DAMAGED)?;
    let mut file = File::from(fd);
    let info = file.metadata().map_err(|_| DAMAGED)?;
    if !info.is_file() || info.len() == 0 || info.len() > limit {
        return Err(DAMAGED);
    }
    let mut header = [0; 12];
    let read = file.read(&mut header).map_err(|_| DAMAGED)?;
    if name.ends_with(".webp") && (read < 12 || &header[..4] != b"RIFF" || &header[8..] != b"WEBP")
    {
        return Err(DAMAGED);
    }
    if name.ends_with(".png") && (read < 8 || &header[..8] != b"\x89PNG\r\n\x1a\n") {
        return Err(DAMAGED);
    }
    if name.ends_with(".mp4") && (read < 8 || &header[4..8] != b"ftyp") {
        return Err(DAMAGED);
    }
    file.rewind().map_err(|_| DAMAGED)?;
    let mut sha = Sha256::new();
    let mut buffer = [0; 65536];
    let mut size = 0;
    loop {
        let read = file.read(&mut buffer).map_err(|_| DAMAGED)?;
        if read == 0 {
            break;
        }
        size += read as i64;
        if size as u64 > limit {
            return Err(DAMAGED);
        }
        sha.update(&buffer[..read]);
    }
    file.rewind().map_err(|_| DAMAGED)?;
    Ok(Output {
        file,
        size,
        sha: sha.finalize().iter().map(|v| format!("{v:02x}")).collect(),
    })
}
pub(crate) fn owner(task: &Value) -> Result<Owner, ApiError> {
    Ok(Owner(
        Uuid::parse_str(task["data_owner"]["user_id"].as_str().ok_or(DAMAGED)?)
            .map_err(|_| DAMAGED)?,
        task["data_owner"]["project_id"]
            .as_str()
            .map(Uuid::parse_str)
            .transpose()
            .map_err(|_| DAMAGED)?,
    ))
}
pub async fn store(
    db: &Database,
    tx: &mut RequestTransaction,
    target: &str,
    key: Uuid,
    file: &File,
    new: bool,
) -> Result<(), ApiError> {
    let mut phase = Instant::now();
    if new {
        db.register_upload(target, key).await?;
        tx.upload_publication_lock(target, key).await?;
    }
    crate::telemetry::photo_phase("object.reserve", &mut phase);
    let result = db
        .write_upload(target, key, file.try_clone().map_err(|_| DAMAGED)?)
        .await;
    crate::telemetry::photo_phase("object.write", &mut phase);
    result
}
async fn preview(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    root: &OwnedFd,
    data: &Value,
    playback: bool,
) -> Result<(), ApiError> {
    let source =
        Uuid::parse_str(task["media_file"].as_str().ok_or(DAMAGED)?).map_err(|_| DAMAGED)?;
    let owner = owner(task)?;
    let sql = format!(
        "SELECT f.id FROM files f WHERE id=$2 AND data_owner=$3::text::lumen_data_owner AND {ELIGIBLE} FOR UPDATE"
    );
    sqlx::query(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(source)
        .bind(owner.sql())
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Dieses Foto wurde während der Verarbeitung ersetzt oder entfernt.",
        ))?;
    let width = data["width"]
        .as_i64()
        .filter(|n| *n > 0 && *n <= i64::from(i32::MAX))
        .ok_or(DAMAGED)?;
    let height = data["height"]
        .as_i64()
        .filter(|n| *n > 0 && *n <= i64::from(i32::MAX))
        .ok_or(DAMAGED)?;
    let task_id = Uuid::parse_str(task["id"].as_str().ok_or(DAMAGED)?).map_err(|_| DAMAGED)?;
    let task_id = if task["photo_background"] == true {
        Uuid::new_v5(&task_id, source.as_bytes())
    } else {
        task_id
    };
    let generation = task["generation"].as_i64().ok_or(DAMAGED)?;
    let previous = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(p) FROM photos p WHERE file_id=$1",
    )
    .bind(source)
    .fetch_optional(tx.connection())
    .await?
    .map(|v| v.0);
    let mut data = data.clone();
    let mut images = Vec::new();
    let mut delta = 0;
    let mut kinds = vec!["thumbnail", "preview"];
    if playback {
        kinds.push("playback");
    }
    for kind in kinds {
        let filename = if kind == "playback" {
            "playback.mp4".into()
        } else {
            format!("{kind}.webp")
        };
        let out = output(
            root,
            &filename,
            if kind == "playback" {
                128 * 1024 * 1024
            } else {
                8 * 1024 * 1024
            },
        )?;
        let generated = Uuid::new_v5(&task_id, format!("photos:{generation}:{kind}").as_bytes());
        let prior_id = previous.as_ref().and_then(|v| {
            if kind == "playback" {
                v["metadata"]["playback_id"].as_str()
            } else {
                v[format!("{kind}_id")].as_str()
            }
        });
        let old = if let Some(previous_id) = prior_id {
            let id = Uuid::parse_str(previous_id).map_err(|_| DAMAGED)?;
            Some(
                sqlx::query_scalar::<_, SqlJson<Value>>(
                    "SELECT to_jsonb(f) FROM files f WHERE id=$1 FOR UPDATE",
                )
                .bind(id)
                .fetch_one(tx.connection())
                .await?
                .0,
            )
        } else {
            None
        };
        delta += out.size - old.as_ref().and_then(|v| v["size"].as_i64()).unwrap_or(0);
        images.push((kind, generated, out, old));
    }
    tx.upload_quota(&owner, delta.max(0) as u64, crate::file_upload::quota()?)
        .await?;
    let target = if images.iter().any(|v| v.3.is_none()) {
        Some(tx.upload_target(true).await?)
    } else {
        None
    };
    let mut identities = Vec::new();
    for (kind, generated, out, old) in images {
        let id = old
            .as_ref()
            .and_then(|v| v["id"].as_str())
            .map(Uuid::parse_str)
            .transpose()
            .map_err(|_| DAMAGED)?
            .unwrap_or(generated);
        let target = old
            .as_ref()
            .and_then(|v| v["storage_target"].as_str())
            .or(target.as_deref())
            .ok_or(DAMAGED)?;
        let old_key = old
            .as_ref()
            .and_then(|v| v["storage_key"].as_str())
            .map(str::to_owned)
            .unwrap_or_else(|| id.to_string());
        let same = old.as_ref().is_some_and(|v| v["sha256"] == out.sha);
        let key = if same {
            Uuid::parse_str(&old_key).map_err(|_| DAMAGED)?
        } else {
            generated
        };
        store(db, tx, target, key, &out.file, !same).await?;
        let filename = if kind == "playback" {
            "playback.mp4".into()
        } else {
            format!("{kind}.webp")
        };
        let mime = if kind == "playback" {
            "video/mp4"
        } else {
            "image/webp"
        };
        if old.is_some() {
            if key.to_string() != old_key || kind == "playback" {
                sqlx::query("UPDATE files SET storage_key=$1,sha256=$2,size=$3,name=$4,mime=$6,version=version+1,revision=revision+1,updated=now() WHERE id=$5").bind(key.to_string()).bind(&out.sha).bind(out.size).bind(&filename).bind(id).bind(mime).execute(tx.connection()).await?;
                if key.to_string() != old_key {
                    tx.retire_photo_previous(target, &old_key).await?;
                }
            }
        } else {
            sqlx::query("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from) VALUES($1,$2::text::lumen_data_owner,$3,$4,$9,$5,$6,$1,$7,'photo_preview',$8)").bind(id).bind(owner.sql()).bind(tx.session.id).bind(&filename).bind(out.size).bind(&out.sha).bind(target).bind(source).bind(mime).execute(tx.connection()).await?;
        }
        if !same {
            tx.retire_photo_marker(target, key, id).await?;
        }
        if kind == "playback" {
            data["playback_id"] = json!(id);
        }
        identities.push(id);
    }
    crate::photo_capture::publish(tx, source, &mut data).await?;
    sqlx::query("INSERT INTO photos(file_id,data_owner,thumbnail_id,preview_id,width,height,metadata,processor_version) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7,2) ON CONFLICT(file_id) DO UPDATE SET thumbnail_id=excluded.thumbnail_id,preview_id=excluded.preview_id,width=excluded.width,height=excluded.height,metadata=excluded.metadata,processor_version=excluded.processor_version,processed_at=now()").bind(source).bind(owner.sql()).bind(identities[0]).bind(identities[1]).bind(width as i32).bind(height as i32).bind(SqlJson(&data)).execute(tx.connection()).await?;
    crate::drive_edit::event(tx, &owner, "photos.changed", json!({"id":source})).await
}
async fn edit(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    root: &OwnedFd,
    data: &Value,
    models: Option<&Value>,
) -> Result<Uuid, ApiError> {
    let source =
        Uuid::parse_str(task["media_file"].as_str().ok_or(DAMAGED)?).map_err(|_| DAMAGED)?;
    let owner = owner(task)?;
    let sql = format!(
        "SELECT f.name,f.folder_id FROM files f WHERE f.id=$2 AND f.data_owner=$3::text::lumen_data_owner AND {ELIGIBLE} FOR UPDATE"
    );
    let row = sqlx::query(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(source)
        .bind(owner.sql())
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Das Ausgangsfoto wurde inzwischen entfernt oder ersetzt.",
        ))?;
    let folder: Option<Uuid> = row.try_get("folder_id")?;
    if let Some(folder) = folder
        && !tx.upload_folder_exists(&owner, folder, false).await?
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Zielordner ist nicht mehr verfügbar.",
        ));
    }
    let original: String = row.try_get("name")?;
    let stem = original
        .rsplit_once('.')
        .map_or(original.as_str(), |v| v.0)
        .chars()
        .take(120)
        .collect::<String>()
        + " – bearbeitet";
    let names = std::iter::once(format!("{stem}.png"))
        .chain((2..=1000).map(|n| format!("{stem} {n}.png")))
        .collect::<Vec<_>>();
    let used=sqlx::query_scalar::<_,String>("SELECT name FROM files WHERE data_owner=$1::text::lumen_data_owner AND folder_id IS NOT DISTINCT FROM $2 AND name=ANY($3) AND current AND NOT trashed").bind(owner.sql()).bind(folder).bind(&names).fetch_all(tx.connection()).await?.into_iter().collect::<std::collections::HashSet<_>>();
    let name = names
        .into_iter()
        .find(|name| !used.contains(name))
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Zu viele gleichnamige Varianten. Bitte vorhandene Varianten umbenennen.",
        ))?;
    let task_id = Uuid::parse_str(task["id"].as_str().ok_or(DAMAGED)?).map_err(|_| DAMAGED)?;
    let generation = task["generation"].as_i64().ok_or(DAMAGED)?;
    let id = Uuid::new_v5(&task_id, format!("photo-variant:{generation}").as_bytes());
    let variant = output(root, "variant.png", 64 * 1024 * 1024)?;
    tx.upload_quota(&owner, variant.size as u64, crate::file_upload::quota()?)
        .await?;
    let target = tx.upload_target(true).await?;
    store(db, tx, &target, id, &variant.file, true).await?;
    sqlx::query("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from,folder_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,'image/png',$5,$6,$1,$7,'user',$8,$9)").bind(id).bind(owner.sql()).bind(tx.session.id).bind(name).bind(variant.size).bind(&variant.sha).bind(&target).bind(source).bind(folder).execute(tx.connection()).await?;
    tx.retire_photo_marker(&target, id, id).await?;
    let mut recipe = task["photo_recipe"].as_object().ok_or(DAMAGED)?.clone();
    if let Some(models) = models.filter(|v| v.as_object().is_some_and(|o| !o.is_empty())) {
        recipe.insert("models".into(), models.clone());
    }
    sqlx::query("INSERT INTO photo_variants(file_id,data_owner,source_id,task_id,recipe) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5)").bind(id).bind(owner.sql()).bind(source).bind(task_id).bind(SqlJson(recipe)).execute(tx.connection()).await?;
    let mut variant_task = task.clone();
    variant_task["media_file"] = json!(id);
    preview(db, tx, &variant_task, root, data, false).await?;
    crate::drive_edit::event(tx, &owner, "file.created", json!({"id":id})).await?;
    Ok(id)
}
async fn artifact(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    result: &str,
    root: &OwnedFd,
) -> Result<Uuid, ApiError> {
    content(
        db,
        tx,
        task,
        result.as_bytes(),
        crate::project_output_render::FileKind::Markdown,
        root,
    )
    .await
}

/// The task's one result file: its report, or the audio of a rendering.
async fn content(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    result: &[u8],
    kind: crate::project_output_render::FileKind,
    root: &OwnedFd,
) -> Result<Uuid, ApiError> {
    let task_id = Uuid::parse_str(task["id"].as_str().ok_or(DAMAGED)?).map_err(|_| DAMAGED)?;
    let generation = task["generation"].as_i64().ok_or(DAMAGED)?;
    let suffix = if generation > 1 {
        format!(":{generation}")
    } else {
        String::new()
    };
    let id = Uuid::new_v5(
        &Uuid::NAMESPACE_URL,
        format!("lumen-result:{task_id}{suffix}").as_bytes(),
    );
    let owner = owner(task)?;
    if result.len() > kind.limit() {
        return Err(DAMAGED);
    }
    let fd = openat(
        root,
        "result.md",
        OFlags::RDWR | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::RUSR | Mode::WUSR,
    )
    .map_err(|e| crate::file_write::io_error(e.into()))?;
    rustix::fs::unlinkat(root, "result.md", rustix::fs::AtFlags::empty())
        .map_err(|e| crate::file_write::io_error(e.into()))?;
    let mut file = File::from(fd);
    file.write_all(result)
        .map_err(crate::file_write::io_error)?;
    file.rewind().map_err(|_| DAMAGED)?;
    let out = Output {
        file,
        size: result.len() as i64,
        sha: Sha256::digest(result)
            .iter()
            .map(|v| format!("{v:02x}"))
            .collect(),
    };
    tx.upload_quota(&owner, out.size as u64, crate::file_upload::quota()?)
        .await?;
    let target = tx.app_data_target().await?;
    store(db, tx, &target, id, &out.file, true).await?;
    let name = format!(
        "Lumen-{}-{task_id}{}.{}",
        match kind {
            crate::project_output_render::FileKind::Markdown => "Bericht",
            crate::project_output_render::FileKind::Wav => "Audio",
            _ => "Ausarbeitung",
        },
        if generation > 1 {
            format!("-g{generation}")
        } else {
            String::new()
        },
        kind.extension()
    );
    sqlx::query("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose) VALUES($1,$2::text::lumen_data_owner,$3,$4,$8,$5,$6,$1,$7,'task_result')").bind(id).bind(owner.sql()).bind(tx.session.id).bind(name).bind(out.size).bind(out.sha).bind(&target).bind(kind.mime()).execute(tx.connection()).await?;
    tx.retire_photo_marker(&target, id, id).await?;
    Ok(id)
}
pub async fn text_result(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    result: &str,
) -> Result<Uuid, ApiError> {
    result_file(
        db,
        tx,
        task,
        result.as_bytes(),
        crate::project_output_render::FileKind::Markdown,
    )
    .await
}

pub(crate) async fn result_file(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    result: &[u8],
    kind: crate::project_output_render::FileKind,
) -> Result<Uuid, ApiError> {
    let directory = tempfile::tempdir().map_err(crate::file_write::io_error)?;
    let root = open(
        directory.path(),
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|e| crate::file_write::io_error(e.into()))?;
    content(db, tx, task, result, kind, &root).await
}

fn cleanup_input(input: &Input, root: &OwnedFd) -> Result<(), ApiError> {
    for name in [
        "thumbnail.webp",
        "preview.webp",
        "playback.mp4",
        "variant.png",
    ] {
        match rustix::fs::unlinkat(root, name, rustix::fs::AtFlags::empty()) {
            Ok(()) => {}
            Err(rustix::io::Errno::NOENT) => {}
            Err(e) => return Err(crate::file_write::io_error(e.into())),
        }
    }
    let parent = input.directory.parent().ok_or(DAMAGED)?;
    let parent = open(
        parent,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|e| crate::file_write::io_error(e.into()))?;
    let name = input.directory.file_name().ok_or(DAMAGED)?;
    let before = rustix::fs::fstat(root).map_err(|_| DAMAGED)?;
    let current = rustix::fs::statat(&parent, name, rustix::fs::AtFlags::SYMLINK_NOFOLLOW)
        .map_err(|_| DAMAGED)?;
    if (before.st_dev, before.st_ino) != (current.st_dev, current.st_ino) {
        return Err(DAMAGED);
    }
    rustix::fs::unlinkat(&parent, name, rustix::fs::AtFlags::REMOVEDIR)
        .map_err(|e| crate::file_write::io_error(e.into()))?;
    Ok(())
}
async fn publish_with(db: &Database, input: Input) -> Result<Value, ApiError> {
    let mut phase = Instant::now();
    if input.generation < 1
        || rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(input.parent)
    {
        return Err(invalid());
    }
    let root = directory(&input)?;
    let (mut tx, task) = db
        .begin_photo_publication(input.task, input.generation, input.permissions_revision)
        .await?;
    crate::telemetry::photo_phase("publish.authorize", &mut phase);
    if task["kind"] == "photo_import" && input.import_file.is_some() {
        let source = input.import_file.ok_or(DAMAGED)?;
        let import = Uuid::parse_str(task["photo_import_id"].as_str().ok_or(DAMAGED)?)
            .map_err(|_| DAMAGED)?;
        let eligible=sqlx::query("SELECT 1 FROM photo_import_items WHERE import_id=$1 AND file_id=$2 AND state IN ('imported','duplicate') FOR SHARE").bind(import).bind(source).fetch_optional(tx.connection()).await?.is_some();
        if !eligible {
            return Err(DAMAGED);
        }
        let mut derivative = task.clone();
        derivative["media_file"] = json!(source);
        derivative["id"] = json!(Uuid::new_v5(&input.task, source.to_string().as_bytes()));
        preview(
            db,
            &mut tx,
            &derivative,
            &root,
            &input.metadata,
            input.playback,
        )
        .await?;
        // The preview's own complaint only: what a note of this photo still says stays.
        sqlx::query("UPDATE photo_import_items SET error='' WHERE import_id=$1 AND file_id=$2 AND role IS DISTINCT FROM 'note'")
            .bind(import)
            .bind(source)
            .execute(tx.connection())
            .await?;
        let current:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND generation=$2 AND state='running' AND lease_until>clock_timestamp())").bind(input.task).bind(input.generation).fetch_one(tx.connection()).await?;
        if !current {
            return Err(ApiError(StatusCode::CONFLICT, "Auftrag abgebrochen."));
        }
        cleanup_input(&input, &root)?;
        tx.commit().await?;
        return Ok(json!({"completed":false}));
    }
    if input.import_file.is_some() {
        return Err(DAMAGED);
    }
    let kind = task["kind"].as_str().ok_or(DAMAGED)?;
    let source = if kind == "photo_import" {
        Uuid::nil()
    } else {
        Uuid::parse_str(task["media_file"].as_str().ok_or(DAMAGED)?).map_err(|_| DAMAGED)?
    };
    if kind != "photo_edit" && !input.metadata.is_null() {
        preview(db, &mut tx, &task, &root, &input.metadata, input.playback).await?;
    }
    let mut part = Part::Preview;
    let result = match kind {
        "photo_import" => crate::photo_import_job::summary(&mut tx, &task).await?,
        "photo_process" => {
            if input.metadata.is_null() {
                return Err(DAMAGED);
            }
            format!("Fotovorschau erstellt. [In Lumen Fotos öffnen](?app=photos&photo={source})")
        }
        "photo_ocr" => input
            .text
            .clone()
            .filter(|s| s.chars().count() <= 160000)
            .ok_or(DAMAGED)?,
        "photo_analyze" => {
            let data = input.analysis.as_ref().ok_or(DAMAGED)?;
            crate::photo_analysis_publish::publish(
                &mut tx,
                source,
                &owner(&task)?,
                task["photo_background"] == true,
                data,
            )
            .await?;
            if data.get("words").is_some() {
                part = Part::Words;
                format!("Text im Foto gelesen. [In Lumen Fotos öffnen](?app=photos&photo={source})")
            } else if data.get("faces").is_none() {
                part = Part::Vector;
                format!(
                    "Foto für die Suche vorbereitet. [In Lumen Fotos öffnen](?app=photos&photo={source})"
                )
            } else {
                part = Part::Analysis;
                format!(
                    "Personen und Motive analysiert. [In Lumen Fotos öffnen](?app=photos&photo={source})"
                )
            }
        }
        "photo_edit" => {
            let id = edit(
                db,
                &mut tx,
                &task,
                &root,
                &input.metadata,
                input.models.as_ref(),
            )
            .await?;
            format!(
                "Bildvariante erstellt. Das Original bleibt erhalten. [In Lumen Fotos öffnen](?app=photos&photo={id})"
            )
        }
        _ => return Err(DAMAGED),
    };
    let result_file = if task["photo_background"] == true {
        None
    } else {
        Some(artifact(db, &mut tx, &task, &result, &root).await?)
    };
    crate::telemetry::photo_phase("publish.outputs", &mut phase);
    let device = task["tool_device_id"]
        .as_str()
        .map(Uuid::parse_str)
        .transpose()
        .map_err(|_| DAMAGED)?;
    tx.photo_device_current(device, input.permissions_revision)
        .await?;
    cleanup_input(&input, &root)?;
    if let Some(expected) = input.continue_from {
        if expected != source
            || task["photo_background"] != true
            || !matches!(kind, "photo_process" | "photo_analyze")
        {
            return Err(DAMAGED);
        }
        if let Some(next) =
            crate::photo_submit::advance(&mut tx, &task, source, input.task, input.generation, part)
                .await?
        {
            tx.commit().await?;
            return Ok(json!({"next":next}));
        }
    }
    let changed=sqlx::query("UPDATE tasks SET state='completed',result=$1,artifact_id=$2,updated=now(),revision=revision+1 WHERE id=$3 AND generation=$4 AND state='running' AND lease_until>clock_timestamp() RETURNING id").bind(result).bind(result_file).bind(input.task).bind(input.generation).fetch_optional(tx.connection()).await?.is_some();
    if !changed {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Auftrag abgebrochen oder Berechtigung entzogen.",
        ));
    }
    crate::drive_edit::event(
        &mut tx,
        &owner(&task)?,
        "task.completed",
        json!({"id":input.task}),
    )
    .await?;
    tx.commit().await?;
    crate::telemetry::photo_phase("publish.commit", &mut phase);
    Ok(json!({"completed":true}))
}
async fn publish(input: Input) -> Result<Value, ApiError> {
    let task = input.task;
    let began = Instant::now();
    let (result, phases) = crate::telemetry::PHOTO_PHASES
        .scope(std::cell::RefCell::new(Vec::new()), async {
            let result = async {
                let mut phase = Instant::now();
                let db = Database::connect(
                    &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
                    &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
                )
                .await?;
                crate::telemetry::photo_phase("database.connect", &mut phase);
                let result = publish_with(&db, input).await;
                let mut phase = Instant::now();
                db.close().await;
                crate::telemetry::photo_phase("database.close", &mut phase);
                result
            }
            .await;
            (
                result,
                crate::telemetry::PHOTO_PHASES.with(|v| std::mem::take(&mut *v.borrow_mut())),
            )
        })
        .await;
    eprintln!(
        "{}",
        json!({"event":"photo.publication","task_id":task,"elapsed_ms":began.elapsed().as_secs_f64()*1000.0,"success":result.is_ok(),"phases_ms":phases})
    );
    result
}
pub(crate) async fn import_preview(
    db: &Database,
    task: Uuid,
    generation: i32,
    file: Uuid,
    directory: PathBuf,
    metadata: Value,
    playback: bool,
) -> Result<(), ApiError> {
    publish_with(
        db,
        Input {
            parent: rustix::process::getppid()
                .ok_or_else(invalid)?
                .as_raw_nonzero()
                .get(),
            task,
            generation,
            directory,
            metadata,
            playback,
            text: None,
            analysis: None,
            models: None,
            import_file: Some(file),
            permissions_revision: None,
            continue_from: None,
        },
    )
    .await?;
    Ok(())
}
pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))
        .map_err(|_| "Native publisher parent protection unavailable")?;
    let mut raw = Vec::new();
    std::io::stdin()
        .take(1024 * 1024 + 1)
        .read_to_end(&mut raw)?;
    let result = if raw.len() > 1024 * 1024 {
        Err(invalid())
    } else {
        match serde_json::from_slice(&raw) {
            Ok(input) => tokio::time::timeout(Duration::from_secs(240), publish(input))
                .await
                .map_err(|_| {
                    ApiError(
                        StatusCode::SERVICE_UNAVAILABLE,
                        "Die Fotoveröffentlichung hat das Zeitlimit erreicht.",
                    )
                })
                .and_then(|v| v),
            Err(_) => Err(invalid()),
        }
    };
    let reply = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    writeln!(std::io::stdout(), "{reply}")?;
    Ok(())
}
