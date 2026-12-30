//! Multipart-free uploads keep the original encrypted object and draft-CAS contract.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    inbox_drafts,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use futures_util::StreamExt;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{Row, types::Json as SqlJson};
use std::{path::PathBuf, process::Stdio, time::Duration};
use tokio::io::{AsyncReadExt, AsyncSeekExt, AsyncWriteExt};
use uuid::Uuid;

pub(crate) const MAX_ATTACHMENTS: usize = 1000;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Entwurf inzwischen geändert. Bitte neu laden.",
);
const SPACE: ApiError = ApiError(
    StatusCode::INSUFFICIENT_STORAGE,
    "Das Speicherbudget oder die Speicherreserve reicht für diesen Anhang nicht aus.",
);

#[derive(Deserialize)]
pub struct Options {
    revision: i32,
    name: String,
    size: u64,
    inline: Option<String>,
}

pub struct Upload {
    pub draft: Uuid,
    pub id: Uuid,
    pub revision: i32,
    pub name: String,
    pub size: u64,
    pub sha: String,
    pub inline: bool,
    pub mime: Option<&'static str>,
    pub source: Option<Value>,
}

pub fn reserve(file: &std::fs::File, size: u64) -> Result<(), ApiError> {
    let stat = rustix::fs::fstatvfs(file).map_err(|_| SPACE)?;
    if stat
        .f_bavail
        .saturating_mul(stat.f_frsize)
        .saturating_sub(size)
        < 136 * 1024 * 1024
    {
        return Err(SPACE);
    }
    Ok(())
}

pub async fn capacity(
    tx: &mut RequestTransaction,
    target: &str,
    size: u64,
    replay: bool,
) -> Result<(), ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let row=sqlx::query("SELECT kind,checked_at IS NOT NULL AS checked,config_cipher,budget_bytes,reserve_bytes,reserve_percent FROM storage_targets WHERE id=$1").bind(target).fetch_optional(tx.connection()).await?.ok_or(SPACE)?;
    let budget: i64 = row.try_get("budget_bytes")?;
    let used: i64 = if budget < crate::file_storage::NO_BUDGET {
        sqlx::query_scalar("SELECT coalesce(sum(size+CASE WHEN header IS NULL THEN 0 ELSE 48+16*greatest(1,(size+65535)/65536) END),0)::bigint FROM storage_objects WHERE target_id=$1").bind(target).fetch_one(tx.connection()).await?
    } else {
        0
    };
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let location = crate::file_storage::Location {
        target: target.into(),
        key: "capacity".into(),
        kind: row.try_get("kind")?,
        checked: row.try_get("checked")?,
        config: row.try_get("config_cipher")?,
        header: None,
    };
    let external = crate::storage_admin::external_only();
    if !location.checked
        || !matches!(location.kind.as_str(), "local" | "filesystem" | "s3")
        || external && location.kind == "local"
    {
        return Err(SPACE);
    }
    let needed = if replay {
        0
    } else {
        size + 48 + 16 * size.div_ceil(65536).max(1)
    };
    if (used as u64).saturating_add(needed) > budget as u64 {
        return Err(SPACE);
    }
    let cfg = crate::file_storage::config(location.config.as_deref())?;
    if !crate::file_storage::in_s3(&location.kind, &cfg) {
        let (dir, _) = crate::file_storage::local_target(&location, &cfg, external, true)?;
        let stat = rustix::fs::fstatvfs(&dir).map_err(|_| SPACE)?;
        let reserve = crate::file_storage::free_floor(
            stat.f_blocks.saturating_mul(stat.f_frsize),
            row.try_get::<i64, _>("reserve_bytes")? as u64,
            row.try_get::<i32, _>("reserve_percent")? as u64,
        );
        if stat.f_bavail.saturating_mul(stat.f_frsize) < needed.saturating_add(reserve) {
            return Err(SPACE);
        }
    } else {
        crate::file_storage::s3_target(&location, &cfg)?;
    }
    Ok(())
}

pub(crate) async fn image(
    file: &mut tokio::fs::File,
    size: u64,
) -> Result<Option<&'static str>, ApiError> {
    if size > 10 * 1024 * 1024 {
        return Ok(None);
    }
    file.rewind().await.map_err(crate::file_write::io_error)?;
    let mut head = [0u8; 16];
    let read = file
        .read(&mut head)
        .await
        .map_err(crate::file_write::io_error)?;
    let possible = read >= 3
        && (head.starts_with(b"\x89PNG\r\n\x1a\n")
            || head.starts_with(b"\xff\xd8\xff")
            || head.starts_with(b"GIF87a")
            || head.starts_with(b"GIF89a")
            || head.starts_with(b"RIFF") && &head[8..12] == b"WEBP");
    file.rewind().await.map_err(crate::file_write::io_error)?;
    if !possible {
        return Ok(None);
    }
    let program = PathBuf::from(
        std::env::var_os("LUMEN_PHOTO_BIN").unwrap_or_else(|| "/usr/local/bin/lumen-media".into()),
    );
    if !program.is_absolute() {
        return Err(invalid());
    }
    let source = file
        .try_clone()
        .await
        .map_err(crate::file_write::io_error)?
        .into_std()
        .await;
    let result = tokio::time::timeout(
        Duration::from_secs(20),
        tokio::process::Command::new(program)
            .arg("verify-image")
            .env_clear()
            .env("GOMAXPROCS", "1")
            .env("GOMEMLIMIT", "256MiB")
            .stdin(Stdio::from(source))
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .output(),
    )
    .await;
    file.rewind().await.map_err(crate::file_write::io_error)?;
    let Ok(Ok(result)) = result else {
        return Ok(None);
    };
    if !result.status.success() || result.stdout.len() > 2048 {
        return Ok(None);
    }
    let value: Value = serde_json::from_slice(&result.stdout).map_err(|_| invalid())?;
    Ok(match value["format"].as_str() {
        Some("png") => Some("image/png"),
        Some("jpeg") => Some("image/jpeg"),
        Some("gif") => Some("image/gif"),
        Some("webp") => Some("image/webp"),
        _ => None,
    })
}

pub async fn upload(
    State(db): State<Database>,
    Path((draft, id)): Path<(Uuid, Uuid)>,
    Query(options): Query<Options>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    if options.revision < 1
        || options.size > i64::MAX as u64
        || options.name.is_empty()
        || options.name.chars().count() > 1024
    {
        return Err(invalid());
    }
    let inline = match options.inline.as_ref() {
        Some(value) => crate::drive_edit::boolean(&json!({"inline":value}), "inline", None)?,
        None => false,
    };
    if inline && options.size > 10 * 1024 * 1024 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Bilder im Text dürfen höchstens 10 MiB groß sein.",
        ));
    }
    let filename = crate::file_upload::filename(&options.name)?;
    let headers = request.headers().clone();
    inbox_drafts::begin(&db, &headers, &Method::POST)
        .await?
        .commit()
        .await?;
    let permit = db.upload_slot().await?;
    let mut tx = inbox_drafts::begin(&db, &headers, &Method::POST).await?;
    let row = inbox_drafts::active(&mut tx, draft).await?;
    let previous:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(a) FROM inbox_draft_attachments a WHERE id=$1 AND draft_id=$2 AND ready AND NOT removed").bind(id).bind(draft).fetch_optional(tx.connection()).await?;
    let replay = previous
        .as_ref()
        .is_some_and(|v| v.0["name"] == filename && v.0["size"] == options.size);
    if row["state"] != "pending" || row["revision"] != options.revision && !replay {
        return Err(CHANGED);
    }
    let target = if let Some(previous) = previous {
        previous.0["target_id"]
            .as_str()
            .ok_or_else(invalid)?
            .to_owned()
    } else {
        tx.app_data_target().await?
    };
    capacity(&mut tx, &target, options.size, replay).await?;
    tx.commit().await?;
    let file = tokio::task::spawn_blocking(tempfile::tempfile)
        .await
        .map_err(|_| SPACE)?
        .map_err(crate::file_write::io_error)?;
    reserve(&file, options.size)?;
    let reserve_file = file.try_clone().map_err(crate::file_write::io_error)?;
    let mut file = tokio::fs::File::from_std(file);
    let mut stream = request.into_body().into_data_stream();
    let mut received = 0u64;
    let mut sha = Sha256::new();
    let transfer = async {
        loop {
            let chunk = tokio::time::timeout(Duration::from_secs(30), stream.next())
                .await
                .map_err(|_| ApiError(StatusCode::REQUEST_TIMEOUT, "Übertragung unterbrochen."))?;
            let Some(chunk) = chunk else {
                break;
            };
            let chunk = chunk.map_err(|_| invalid())?;
            received = received.saturating_add(chunk.len() as u64);
            if received > options.size {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Die Übertragung ist größer als angekündigt.",
                ));
            }
            reserve(&reserve_file, chunk.len() as u64)?;
            file.write_all(&chunk)
                .await
                .map_err(crate::file_write::io_error)?;
            sha.update(&chunk);
        }
        if received != options.size {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Die Übertragung ist unvollständig.",
            ));
        }
        file.flush().await.map_err(crate::file_write::io_error)?;
        Ok(())
    };
    tokio::time::timeout(Duration::from_secs(600), transfer)
        .await
        .map_err(|_| ApiError(StatusCode::REQUEST_TIMEOUT, "Übertragung unterbrochen."))??;
    let mime = image(&mut file, received).await?;
    if inline && mime.is_none() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Als Bild im Text sind PNG, JPEG, GIF und WebP möglich.",
        ));
    }
    let sha = sha
        .finalize()
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect::<String>();
    crate::telemetry::owned_request(async move {
        let _permit = permit;
        save(
            &db,
            &headers,
            Upload {
                draft,
                id,
                revision: options.revision,
                name: filename,
                size: received,
                sha,
                inline,
                mime,
                source: None,
            },
            file,
        )
        .await
    })
    .await
}

pub async fn save(
    db: &Database,
    headers: &HeaderMap,
    upload: Upload,
    file: tokio::fs::File,
) -> Result<Json<Value>, ApiError> {
    let Upload {
        draft,
        id,
        revision,
        name,
        size,
        sha,
        inline,
        mime,
        source,
    } = upload;
    let mut tx = inbox_drafts::begin(db, headers, &Method::POST).await?;
    let row = inbox_drafts::active(&mut tx, draft).await?;
    if row["state"] != "pending" {
        return Err(CHANGED);
    }
    let old: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(a) FROM inbox_draft_attachments a WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(old) = &old {
        if old.0["draft_id"] != draft.to_string()
            || old.0["name"] != name
            || old.0["size"] != size
            || old.0["sha256"] != sha
            || old.0["removed"] == true
        {
            return Err(CHANGED);
        }
        if old.0["ready"] == true {
            if row["details"]["inline_images"][id.to_string()]
                .as_bool()
                .unwrap_or(false)
                != inline
            {
                return Err(CHANGED);
            }
            let result = inbox_drafts::public(row, true)?;
            tx.commit().await?;
            return Ok(Json(result));
        }
    }
    if row["revision"] != revision {
        return Err(CHANGED);
    }
    if row["details"]["attachments"].as_array().map_or(0, Vec::len) >= MAX_ATTACHMENTS {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Für mehr als 1000 Anhänge mehrere Nachrichten verwenden.",
        ));
    }
    let target = if let Some(old) = old {
        old.0["target_id"].as_str().ok_or_else(invalid)?.to_owned()
    } else {
        let target = tx.app_data_target().await?;
        let inserted=sqlx::query("INSERT INTO inbox_draft_attachments(id,owner_id,draft_id,name,size,sha256,target_id,object_key) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING")
            .bind(id).bind(draft).bind(&name).bind(size as i64).bind(&sha).bind(&target).bind(format!("inbox-attachment-{}",id.simple())).execute(tx.connection()).await?.rows_affected();
        if inserted != 1 {
            return Err(CHANGED);
        }
        target
    };
    let key = format!("inbox-attachment-{}", id.simple());
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    sqlx::query("INSERT INTO storage_gc(target_id,key) VALUES($1,$2) ON CONFLICT DO NOTHING")
        .bind(&target)
        .bind(&key)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    let mut tx = inbox_drafts::begin(db, headers, &Method::POST).await?;
    let row = inbox_drafts::active(&mut tx, draft).await?;
    let old: SqlJson<Value> = sqlx::query_scalar(
        "SELECT to_jsonb(a) FROM inbox_draft_attachments a WHERE id=$1 AND draft_id=$2 FOR UPDATE",
    )
    .bind(id)
    .bind(draft)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(CHANGED)?;
    if old.0["ready"] == true {
        if row["details"]["inline_images"][id.to_string()]
            .as_bool()
            .unwrap_or(false)
            != inline
        {
            return Err(CHANGED);
        }
        let result = inbox_drafts::public(row, true)?;
        tx.commit().await?;
        return Ok(Json(result));
    }
    if row["revision"] != revision || row["state"] != "pending" || old.0["removed"] == true {
        return Err(CHANGED);
    }
    write_object(db, &mut tx, &target, id, file.into_std().await).await?;
    sqlx::query("UPDATE inbox_draft_attachments SET ready=true WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    let items:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'size',size) FROM inbox_draft_attachments WHERE draft_id=$1 AND ready AND NOT removed ORDER BY created,id").bind(draft).fetch_all(tx.connection()).await?;
    let mut details = row["details"].clone();
    details["attachments"] = json!(items.into_iter().map(|v| v.0).collect::<Vec<_>>());
    if let Some(mime) = mime {
        details["image_types"][id.to_string()] = json!(mime);
    }
    if inline {
        details["inline_images"][id.to_string()] = json!(true);
    }
    if let Some(source) = source {
        details["attachment_sources"][id.to_string()] = source;
    }
    let changed:SqlJson<Value>=sqlx::query_scalar("UPDATE mail_drafts SET details=$2,revision=revision+1,approved_revision=NULL,expires=now()+interval '24 hours' WHERE id=$1 RETURNING to_jsonb(mail_drafts)").bind(draft).bind(SqlJson(details)).fetch_one(tx.connection()).await?;
    let result = inbox_drafts::public(changed.0, true)?;
    tx.commit().await?;
    Ok(Json(result))
}

/// Keep the committed recovery marker locked through the encrypted write. Its removal
/// commits together with the caller's attachment row and draft revision.
pub(crate) async fn write_object(
    db: &Database,
    tx: &mut RequestTransaction,
    target: &str,
    object: Uuid,
    file: std::fs::File,
) -> Result<(), ApiError> {
    let key = format!("inbox-attachment-{}", object.simple());
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let marker = sqlx::query("SELECT 1 FROM storage_gc WHERE target_id=$1 AND key=$2 FOR UPDATE")
        .bind(target)
        .bind(&key)
        .fetch_optional(tx.connection())
        .await?;
    if marker.is_none() {
        return Err(CHANGED);
    }
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
        .execute(tx.connection())
        .await?;
    tokio::time::timeout(
        Duration::from_secs(240),
        db.write_inbox_attachment(target, object, file),
    )
    .await
    .map_err(|_| SPACE)??;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    sqlx::query("DELETE FROM storage_gc WHERE target_id=$1 AND key=$2")
        .bind(target)
        .bind(&key)
        .execute(tx.connection())
        .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(())
}
