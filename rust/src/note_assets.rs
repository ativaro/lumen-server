//! Notes attachments retain their content-derived identity and application-data storage.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    file_read,
    file_storage::Object,
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::time::Duration;
use tokio::io::{AsyncSeekExt, AsyncWriteExt};
use tokio_stream::StreamExt;
use uuid::Uuid;

const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Notizanhang nicht mehr freigegeben.");
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Dateikennung oder Notizbindung wurde inzwischen geändert.",
);
fn storage() -> ApiError {
    ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Der Anwendungsdatenspeicher ist nicht verfügbar.",
    )
}

pub(crate) struct Source {
    pub(crate) checksum: String,
    pub(crate) note: Option<Uuid>,
}
#[derive(Deserialize)]
struct Link {
    note: Option<Uuid>,
}
pub(crate) fn source(checksum: String, uri: &Uri) -> Result<Source, ApiError> {
    if checksum.len() != 64
        || !checksum
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    {
        return Err(invalid());
    }
    let Query(link) = Query::<Link>::try_from_uri(uri).map_err(|_| invalid())?;
    Ok(Source {
        checksum,
        note: link.note,
    })
}
async fn linked_owner(
    tx: &mut RequestTransaction,
    note: Uuid,
    write: bool,
) -> Result<Owner, ApiError> {
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=$1 AND kind='note' AND ($2 OR NOT deleted)")
        .bind(note).bind(write).fetch_optional(tx.connection()).await?.ok_or(MISSING)?;
    let owner = Owner::row(&row)?;
    if write {
        let allowed:bool=sqlx::query_scalar("SELECT coalesce(lumen_data_role($1::text::lumen_data_owner) IN ('manager','editor'),false)")
            .bind(owner.sql()).fetch_one(tx.connection()).await?;
        if !allowed {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist nicht freigegeben.",
            ));
        }
    }
    Ok(owner)
}
pub(crate) async fn snapshot(
    tx: &mut RequestTransaction,
    source: &Source,
) -> Result<Value, ApiError> {
    let owner = if let Some(note) = source.note {
        Some(linked_owner(tx, note, false).await?.sql())
    } else {
        None
    };
    Ok(sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f) FROM files f WHERE purpose='note_asset' AND sha256=$1 AND ($2::text IS NULL OR data_owner=$2::text::lumen_data_owner) ORDER BY id LIMIT 1")
        .bind(&source.checksum).bind(owner).fetch_optional(tx.connection()).await?.ok_or(MISSING)?.0)
}
async fn upload_owner(tx: &mut RequestTransaction, source: &Source) -> Result<Owner, ApiError> {
    if let Some(note) = source.note {
        linked_owner(tx, note, true).await
    } else {
        Ok(Owner(tx.session.id, None))
    }
}
async fn receipt(
    tx: &mut RequestTransaction,
    row: Value,
    id: Uuid,
    owner: &Owner,
    size: u64,
    checksum: &str,
) -> Result<Value, ApiError> {
    let expected = json!({"id":id,"family":id,"data_owner":{"user_id":owner.0,"project_id":owner.1},"author_id":tx.session.id,"name":format!("Notizanhang-{checksum}"),"mime":"application/octet-stream","size":size,"sha256":checksum,"purpose":"note_asset","saved_from":null});
    if expected
        .as_object()
        .expect("fixed object")
        .iter()
        .any(|(k, v)| row[k] != *v)
        || !tx.copy_reservation(id, size as i64, checksum).await?
    {
        return Err(CHANGED);
    }
    Ok(row)
}

pub async fn upload(
    State(db): State<Database>,
    Path(checksum): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let source = source(checksum, request.uri())?;
    let headers = request.headers().clone();
    let mut initial = db.begin_device(&headers, "notes").await?;
    let owner = upload_owner(&mut initial, &source).await?;
    initial.commit().await?;
    let arriving = db.arriving_upload().await?;
    let raw = tokio::task::spawn_blocking(tempfile::tempfile)
        .await
        .map_err(|_| storage())?
        .map_err(|_| storage())?;
    let size = crate::file_upload::announced(&headers).min(16 * 1024 * 1024);
    let room = arriving.room(&raw, size).await?;
    let mut raw = tokio::fs::File::from_std(raw);
    let mut stream = request.into_body().into_data_stream();
    let mut digest = Sha256::new();
    let mut size = 0u64;
    tokio::time::timeout(Duration::from_secs(60), async {
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| invalid())?;
            size += chunk.len() as u64;
            if size > 16 * 1024 * 1024 {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Notizanhänge sind auf 16 MB begrenzt.",
                ));
            }
            digest.update(&chunk);
            crate::file_upload::stage(&mut raw, &chunk, &room).await?;
        }
        Ok::<_, ApiError>(())
    })
    .await
    .map_err(|_| invalid())??;
    let hash = digest
        .finalize()
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect::<String>();
    if hash != source.checksum {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Anhang-Prüfsumme stimmt nicht.",
        ));
    }
    raw.flush().await.map_err(|_| storage())?;
    raw.rewind().await.map_err(|_| storage())?;
    let slot = db.upload_slot().await?;
    crate::telemetry::owned_request(async move {
        let (_slot,_room)=(slot,room);
        tokio::time::timeout(Duration::from_secs(240),async {
            let mut tx=db.begin_device(&headers,"notes").await?;
            let current=upload_owner(&mut tx,&source).await?;
            if current!=owner {return Err(CHANGED);}
            sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)").bind(owner.sql()).execute(tx.connection()).await.map_err(|e|crate::task_read::policy(e,"Dieser Bereich ist nicht freigegeben."))?;
            if let Some(note)=source.note {
                let pinned:bool=sqlx::query_scalar("SELECT true FROM documents WHERE id=$1 AND kind='note' AND data_owner=$2::text::lumen_data_owner FOR SHARE")
                    .bind(note).bind(owner.sql()).fetch_optional(tx.connection()).await?.unwrap_or(false);
                if !pinned {return Err(CHANGED);}
            }
            tx.upload_quota(&owner,0,crate::file_upload::quota()?).await?;
            let existing=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f) FROM files f WHERE purpose='note_asset' AND data_owner=$1::text::lumen_data_owner AND sha256=$2 ORDER BY id LIMIT 1")
                .bind(owner.sql()).bind(&source.checksum).fetch_optional(tx.connection()).await?;
            if let Some(row)=existing {
                let id=Uuid::parse_str(row.0["id"].as_str().ok_or(CHANGED)?).map_err(|_| CHANGED)?;
                let row=receipt(&mut tx,row.0,id,&owner,size,&source.checksum).await?;
                let location=tx.file_storage(id).await?;
                tx.commit().await?;
                let object=Object::open(location).await?;
                crate::file_copy::verified(object,&row,None,false).await?;
                let mut fresh=db.begin_device(&headers,"notes").await?;
                if upload_owner(&mut fresh,&source).await?!=owner {return Err(CHANGED);}
                let current=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f) FROM files f WHERE id=$1 AND purpose='note_asset' AND data_owner=$2::text::lumen_data_owner")
                    .bind(id).bind(owner.sql()).fetch_optional(fresh.connection()).await?.ok_or(CHANGED)?.0;
                if current!=row {return Err(CHANGED);}
                let current=receipt(&mut fresh,current,id,&owner,size,&source.checksum).await?;
                fresh.commit().await?;return Ok(Json(file_read::public(current)));
            }
            let id=Uuid::new_v5(&owner.0,format!("note-asset:{}:{}",owner.key(),source.checksum).as_bytes());
            tx.upload_quota(&owner,size,crate::file_upload::quota()?).await?;
            let target=tx.app_data_target().await?;
            db.register_upload(&target,id).await?;tx.upload_publication_lock(&target,id).await?;
            db.write_upload(&target,id,raw.into_std().await).await?;
            let actor=tx.session.id;
            let row=sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose) VALUES($1,$2::text::lumen_data_owner,$3,$4,'application/octet-stream',$5,$6,$1,$7,'note_asset') RETURNING to_jsonb(files)")
                .bind(id).bind(owner.sql()).bind(actor).bind(format!("Notizanhang-{}",source.checksum)).bind(size as i64).bind(&source.checksum).bind(&target).fetch_one(tx.connection()).await?.0;
            let row=receipt(&mut tx,row,id,&owner,size,&source.checksum).await?;
            let object=Object::open(tx.file_storage(id).await?).await?;
            crate::file_copy::verified(object,&row,None,false).await?;
            crate::drive_edit::event(&mut tx,&owner,"file.created",json!({"id":id})).await?;
            tx.complete_upload(&target,id).await?;tx.commit().await?;Ok(Json(file_read::public(row)))
        }).await.map_err(|_| storage())?
    }).await
}
