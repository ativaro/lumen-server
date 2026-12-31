//! Read-only source copies are reauthorized and generation-fenced before each publication.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    photo_import::{self, Source},
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json;
use std::{fs::File, io::Seek, os::unix::fs::MetadataExt, time::Duration};
use tokio::io::{AsyncReadExt, AsyncSeekExt, AsyncWriteExt};
use uuid::Uuid;
pub(crate) const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Datei hat sich seit der Vorschau geändert. Bitte neu scannen.",
);
const STORAGE: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Für den Import fehlt freier temporärer Speicher oder die Quelle ist nicht erreichbar.",
);
pub(crate) fn id(row: &Value, key: &str) -> Result<Uuid, ApiError> {
    row[key]
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())
}
pub(crate) fn stamp(file: &File) -> Result<Value, ApiError> {
    let s = file.metadata().map_err(|_| STORAGE)?;
    Ok(json!([
        s.dev(),
        s.ino(),
        s.len(),
        i64::try_from(i128::from(s.mtime()) * 1_000_000_000 + i128::from(s.mtime_nsec()))
            .map_err(|_| CHANGED)?,
        i64::try_from(i128::from(s.ctime()) * 1_000_000_000 + i128::from(s.ctime_nsec()))
            .map_err(|_| CHANGED)?
    ]))
}
pub(crate) async fn manifest(
    tx: &mut RequestTransaction,
    task: &Value,
    copying: bool,
) -> Result<(Value, Option<Source>), ApiError> {
    let identity = id(task, "photo_import_id")?;
    let row:Json<Value>=sqlx::query_scalar("SELECT to_jsonb(i) FROM photo_imports i WHERE id=$1 AND data_owner=(SELECT data_owner FROM tasks WHERE id=$2)").bind(identity).bind(id(task,"id")?).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Import nicht gefunden."))?;
    if !copying {
        return Ok((row.0, None));
    }
    let mut folder=Some(id(&row.0,"folder_id").map_err(|_|ApiError(StatusCode::CONFLICT,"Dieser Import hat noch kein Photos-Verzeichnis. Bitte eine neue Importvorschau erstellen."))?);
    let album = row.0["album_id"]
        .as_str()
        .map(str::parse::<Uuid>)
        .transpose()
        .map_err(|_| invalid())?;
    let album = if row.0["parts"].is_null() {
        album
    } else {
        photo_import::existing_album(tx, album).await?
    };
    let owner = photo_import::destination(tx, &mut folder, album).await?;
    if owner != crate::photo_publish::owner(task)? {
        return Err(crate::access::Error::Scope.into());
    }
    if !row.0["parts"].is_null() {
        return Ok((row.0, None));
    }
    let source = photo_import::source(tx, id(&row.0, "source_id")?).await?;
    photo_import::audience(tx, &source.owner, &owner).await?;
    root(&source, &row.0)?;
    Ok((row.0, Some(source)))
}
fn root(source: &Source, row: &Value) -> Result<(), ApiError> {
    let fd = source.open(row["source_path"].as_str().ok_or_else(invalid)?)?;
    let info = rustix::fs::fstat(&fd).map_err(|_| STORAGE)?;
    if row["source_device"] != json!(info.st_dev) || row["source_inode"] != json!(info.st_ino) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Importquelle wurde geändert. Bitte Vorschau neu erstellen.",
        ));
    }
    Ok(())
}
pub(super) fn matches(mime: &str, h: &[u8]) -> bool {
    let mime = crate::photo_catalog::ALIASES
        .iter()
        .find(|v| v.0 == mime)
        .map_or(mime, |v| v.1);
    match mime {
        "image/jpeg" => h.starts_with(b"\xff\xd8\xff"),
        "image/png" => h.starts_with(b"\x89PNG\r\n\x1a\n"),
        "image/gif" => h.starts_with(b"GIF87a") || h.starts_with(b"GIF89a"),
        "image/bmp" => h.starts_with(b"BM"),
        "image/webp" => h.starts_with(b"RIFF") && h.get(8..12) == Some(b"WEBP"),
        "image/jxl" => h.starts_with(b"\xff\x0a") || h.starts_with(b"\0\0\0\x0cJXL \r\n\x87\n"),
        "video/webm" | "video/x-matroska" => h.starts_with(b"\x1a\x45\xdf\xa3"),
        "video/x-msvideo" => h.starts_with(b"RIFF") && h.get(8..12) == Some(b"AVI "),
        _ if mime == "image/tiff" || mime.starts_with("image/x-") => {
            [
                b"II*\0".as_slice(),
                b"MM\0*",
                b"II+\0",
                b"MM\0+",
                b"IIRO",
                b"MMOR",
                b"IIU\0",
                b"FUJIFILMCCD-RAW",
            ]
            .iter()
            .any(|p| h.starts_with(p))
                || mime == "image/x-canon-cr3" && h.get(4..8) == Some(b"ftyp")
        }
        _ => {
            crate::photo_catalog::FORMATS.iter().any(|v| v.1 == mime)
                && matches!(
                    h.get(4..8),
                    Some(b"ftyp" | b"moov" | b"mdat" | b"wide" | b"free")
                )
        }
    }
}
async fn bytes(
    db: &Database,
    task: &Value,
    source: &Source,
    item: &Value,
) -> Result<(File, String), ApiError> {
    let original = File::from(source.open_file(item["path"].as_str().ok_or_else(invalid)?)?);
    if stamp(&original)? != item["stamp"] {
        return Err(CHANGED);
    }
    let size = item["size"].as_u64().ok_or(CHANGED)?;
    let root = super::photo_import_job::root()?;
    let file = tempfile::tempfile_in(root).map_err(|_| STORAGE)?;
    crate::file_copy::reserve(&file, size)?;
    let retained = file.try_clone().map_err(|_| STORAGE)?;
    let before = original.try_clone().map_err(|_| STORAGE)?;
    let mut original = tokio::fs::File::from_std(original);
    let mut output = tokio::fs::File::from_std(file);
    let mut sha = Sha256::new();
    let mut length = 0;
    let mut buffer = vec![0; 1024 * 1024];
    let transfer = async {
        loop {
            let read = original.read(&mut buffer).await.map_err(|_| STORAGE)?;
            if read == 0 {
                break;
            }
            length += read as u64;
            if length > size {
                return Err(CHANGED);
            }
            sha.update(&buffer[..read]);
            output
                .write_all(&buffer[..read])
                .await
                .map_err(|_| STORAGE)?;
            if length % (16 * 1024 * 1024) < read as u64 {
                crate::file_copy::reserve(&retained, 0)?;
            }
        }
        output.flush().await.map_err(|_| STORAGE)?;
        output.rewind().await.map_err(|_| STORAGE)?;
        Ok::<_, ApiError>(())
    };
    tokio::pin!(transfer);
    let mut heartbeat = tokio::time::interval(Duration::from_secs(2));
    tokio::time::timeout(Duration::from_secs(120), async {
        loop {
            tokio::select! {
                result = &mut transfer => return result,
                _ = heartbeat.tick() => db.photo_import_heartbeat(id(task,"id")?,task["generation"].as_i64().ok_or_else(invalid)? as i32,id(task,"actor_id")?,None,None).await?,
            }
        }
    }).await.map_err(|_|STORAGE)??;
    if length != size || stamp(&before)? != item["stamp"] {
        return Err(CHANGED);
    }
    let mut file = retained;
    let mut header = [0; 64];
    let n = std::io::Read::read(&mut file, &mut header).map_err(|_| STORAGE)?;
    if !matches(item["mime"].as_str().ok_or_else(invalid)?, &header[..n]) {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Dateiinhalt passt nicht zum Bildformat.",
        ));
    }
    file.rewind().map_err(|_| STORAGE)?;
    Ok((
        file,
        sha.finalize().iter().map(|v| format!("{v:02x}")).collect(),
    ))
}
pub(crate) async fn copy(
    db: &Database,
    task_id: Uuid,
    generation: i32,
    position: i32,
) -> Result<(), ApiError> {
    let (mut tx, task) = db
        .begin_photo_publication(task_id, generation, None)
        .await?;
    let (initial, source) = manifest(&mut tx, &task, true).await?;
    let source = source.ok_or_else(invalid)?;
    let identity = id(&initial, "id")?;
    let item:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(i) FROM photo_import_items i WHERE import_id=$1 AND position=$2 AND state IN ('pending','failed')").bind(identity).bind(position).fetch_optional(tx.connection()).await?;
    tx.commit().await?;
    let Some(Json(item)) = item else {
        return Ok(());
    };
    let (file, digest) = bytes(db, &task, &source, &item).await?;
    let (mut tx, task) = db
        .begin_photo_publication(task_id, generation, None)
        .await?;
    let (current, origin) = manifest(&mut tx, &task, true).await?;
    if current != initial || origin.as_ref() != Some(&source) {
        return Err(CHANGED);
    }
    tx.lock_import_source(id(&initial, "source_id")?, &source.owner)
        .await?;
    photo_import::audience(&mut tx, &source.owner, &crate::photo_publish::owner(&task)?).await?;
    let current:Json<Value>=sqlx::query_scalar("SELECT to_jsonb(i) FROM photo_import_items i WHERE import_id=$1 AND position=$2 FOR UPDATE").bind(identity).bind(position).fetch_one(tx.connection()).await?;
    if !matches!(current.0["state"].as_str(), Some("pending" | "failed")) {
        tx.commit().await?;
        return Ok(());
    }
    if current.0 != item {
        return Err(CHANGED);
    }
    let owner = crate::photo_publish::owner(&task)?;
    let old:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',f.id,'family',f.family) FROM files f WHERE data_owner=$1::text::lumen_data_owner AND current AND NOT trashed AND purpose='user' AND mime=ANY($2::text[]) AND folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) AND sha256=$3 ORDER BY created,id LIMIT 1").bind(owner.sql()).bind(crate::photo_catalog::mimes()).bind(&digest).fetch_optional(tx.connection()).await?;
    let duplicate = old.is_some();
    let old = if let Some(v) = old {
        v.0
    } else {
        // Deleted for good and in no folder now: it stays gone.
        if excluded(
            &mut tx,
            &owner,
            &digest,
            item["size"].as_i64().ok_or(CHANGED)?,
        )
        .await?
        {
            sqlx::query("UPDATE photo_import_items SET state='skipped',error=$3 WHERE import_id=$1 AND position=$2").bind(identity).bind(position).bind("Dieses Foto wurde endgültig gelöscht.").execute(tx.connection()).await?;
            tx.commit().await?;
            return Ok(());
        }
        let name = item["path"]
            .as_str()
            .and_then(|p| p.rsplit('/').next())
            .ok_or_else(invalid)?;
        let folder = id(&initial, "folder_id")?;
        let exists:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE data_owner=$1::text::lumen_data_owner AND name=$2 AND folder_id=$3 AND current AND NOT trashed AND purpose='user')").bind(owner.sql()).bind(name).bind(folder).fetch_one(tx.connection()).await?;
        if exists {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dateiname bereits vorhanden. Bitte einen anderen Zielordner wählen.",
            ));
        }
        let id = Uuid::new_v5(&identity, position.to_string().as_bytes());
        let key = Uuid::new_v5(
            &task_id,
            format!("import:{generation}:{position}").as_bytes(),
        );
        tx.upload_quota(
            &owner,
            item["size"].as_u64().ok_or(CHANGED)?,
            crate::file_upload::quota()?,
        )
        .await?;
        let target = initial["storage_target"].as_str().ok_or_else(invalid)?;
        crate::photo_publish::store(db, &mut tx, target, key, &file, true).await?;
        sqlx::query("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,folder_id,storage_target,storage_key) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7,$1,$8,$9,$10)").bind(id).bind(owner.sql()).bind(tx.session.id).bind(name).bind(item["mime"].as_str()).bind(item["size"].as_i64()).bind(&digest).bind(folder).bind(target).bind(key.to_string()).execute(tx.connection()).await?;
        tx.retire_photo_marker(target, key, id).await?;
        crate::drive_edit::event(&mut tx, &owner, "file.created", json!({"id":id})).await?;
        json!({"id":id,"family":id})
    };
    if let Some(album) = initial["album_id"].as_str() {
        let changed=sqlx::query("INSERT INTO photo_album_items(album_id,data_owner,family,source_id) VALUES($1,$2::text::lumen_data_owner,$3,$4) ON CONFLICT DO NOTHING").bind(album.parse::<Uuid>().map_err(|_|invalid())?).bind(owner.sql()).bind(id(&old,"family")?).bind(id(&old,"id")?).execute(tx.connection()).await?.rows_affected();
        if changed > 0 {
            sqlx::query("UPDATE photo_albums SET revision=revision+1 WHERE id=$1")
                .bind(album.parse::<Uuid>().map_err(|_| invalid())?)
                .execute(tx.connection())
                .await?;
        }
    }
    sqlx::query("UPDATE photo_import_items SET state=$1,error='',file_id=$2,sha256=$3 WHERE import_id=$4 AND position=$5").bind(if duplicate{"duplicate"}else{"imported"}).bind(id(&old,"id")?).bind(digest).bind(identity).bind(position).execute(tx.connection()).await?;
    let valid:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND generation=$2 AND state='running' AND lease_until>clock_timestamp())").bind(task_id).bind(generation).fetch_one(tx.connection()).await?;
    if !valid {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Auftrag abgebrochen oder Berechtigung entzogen.",
        ));
    }
    tx.commit().await?;
    Ok(())
}

pub(super) async fn excluded(
    tx: &mut RequestTransaction,
    owner: &crate::file_upload::Owner,
    sha: &str,
    size: i64,
) -> Result<bool, ApiError> {
    if owner.1.is_some() {
        return Ok(false);
    }
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT FROM photo_import_exclusions WHERE owner_user_id=$1 AND sha256=$2 AND size=$3)")
      .bind(owner.0).bind(sha).bind(size).fetch_one(tx.connection()).await?)
}
