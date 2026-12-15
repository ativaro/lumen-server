//! Attachment metadata stays behind the current Inbox grant and draft revision.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    file_storage::Location,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Anhang nicht gefunden.");

pub(crate) async fn files(
    tx: &mut RequestTransaction,
    draft: &Value,
) -> Result<Vec<crate::mail_outbound::Attachment>, ApiError> {
    let rows = selected(tx, draft).await?;
    let ids = rows
        .iter()
        .map(|v| crate::drive_edit::id(v, "id")?.ok_or_else(invalid))
        .collect::<Result<Vec<_>, ApiError>>()?;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let locations=sqlx::query("SELECT a.id,a.target_id,a.object_key,a.size,t.kind,t.checked_at IS NOT NULL AS checked,t.config_cipher,o.header FROM inbox_draft_attachments a JOIN storage_targets t ON t.id=a.target_id JOIN storage_objects o ON o.target_id=a.target_id AND o.key=a.object_key WHERE a.id=ANY($1)")
        .bind(&ids).fetch_all(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let mut values = std::collections::BTreeMap::new();
    for row in locations {
        let header: Option<Vec<u8>> = row.try_get("header")?;
        let size: i64 = row.try_get("size")?;
        let header = header
            .filter(|v| {
                v.len() == 48
                    && &v[..8] == b"LUMOBJ01"
                    && u64::from_be_bytes(v[8..16].try_into().unwrap_or_default()) == size as u64
            })
            .ok_or(crate::file_storage::DAMAGED)?;
        values.insert(
            row.try_get::<Uuid, _>("id")?,
            Location {
                target: row.try_get("target_id")?,
                kind: row.try_get("kind")?,
                checked: row.try_get("checked")?,
                config: row.try_get("config_cipher")?,
                key: row.try_get("object_key")?,
                header: Some(header),
            },
        );
    }
    rows.into_iter()
        .map(|row| {
            let id = crate::drive_edit::id(&row, "id")?.ok_or_else(invalid)?;
            Ok(crate::mail_outbound::Attachment {
                row,
                location: values.remove(&id).ok_or(crate::file_storage::DAMAGED)?,
            })
        })
        .collect()
}

pub(crate) async fn selected(
    tx: &mut RequestTransaction,
    draft: &Value,
) -> Result<Vec<Value>, ApiError> {
    let details = &draft["details"];
    let ids = details["attachments"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default()
        .iter()
        .map(|v| crate::drive_edit::id(v, "id")?.ok_or_else(invalid))
        .collect::<Result<Vec<_>, ApiError>>()?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(a) FROM inbox_draft_attachments a WHERE draft_id=$1 AND id=ANY($2) AND ready AND NOT removed FOR SHARE")
        .bind(crate::drive_edit::id(draft,"id")?.ok_or_else(invalid)?).bind(&ids).fetch_all(tx.connection()).await?;
    if rows.len() != ids.len() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Ein geprüfter Anhang ist nicht mehr verfügbar. Entwurf neu laden.",
        ));
    }
    let mut rows = rows
        .into_iter()
        .map(|v| Ok((crate::drive_edit::id(&v.0, "id")?.ok_or_else(invalid)?, v.0)))
        .collect::<Result<std::collections::BTreeMap<Uuid, Value>, ApiError>>()?;
    let images = details["body_html"]
        .as_str()
        .map(|html| crate::mail_document::document(html, false))
        .transpose()?
        .map(|d| d.images)
        .unwrap_or_default();
    if images.iter().any(|v| !rows.contains_key(v)) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Ein Bild im Text ist nicht mehr angehängt.",
        ));
    }
    ids.iter()
        .map(|id| {
            let mut row = rows.remove(id).ok_or_else(invalid)?;
            if images.contains(id) {
                let mime = details["image_types"][id.to_string()]
                    .as_str()
                    .filter(|s| {
                        matches!(*s, "image/png" | "image/jpeg" | "image/gif" | "image/webp")
                    })
                    .ok_or(ApiError(
                        StatusCode::CONFLICT,
                        "Bildanhang konnte nicht geprüft werden.",
                    ))?;
                row["inline_type"] = json!(mime);
            }
            if details["calendar"]["attachment"] == id.to_string() {
                let method = details["calendar"]["method"]
                    .as_str()
                    .filter(|v| matches!(*v, "REQUEST" | "REPLY" | "CANCEL"))
                    .ok_or_else(invalid)?;
                row["content_type"] =
                    json!(format!("text/calendar; charset=utf-8; method={method}"));
            }
            Ok(row)
        })
        .collect()
}

pub(crate) async fn snapshot(
    tx: &mut RequestTransaction,
    draft: Uuid,
    id: Uuid,
    preview: bool,
    storage: bool,
) -> Result<(Value, Option<Location>), ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(a)||jsonb_build_object('image_type',d.details->'image_types'->a.id::text) FROM inbox_draft_attachments a JOIN mail_drafts d ON d.id=a.draft_id WHERE a.id=$1 AND a.draft_id=$2 AND a.ready AND NOT a.removed")
        .bind(id).bind(draft).fetch_optional(tx.connection()).await?.ok_or(MISSING)?;
    let row = row.0;
    let mime = if preview {
        row["image_type"]
            .as_str()
            .filter(|v| matches!(*v, "image/png" | "image/jpeg" | "image/gif" | "image/webp"))
            .ok_or(ApiError(
                StatusCode::UNSUPPORTED_MEDIA_TYPE,
                "Für diesen Anhang ist keine Bildvorschau verfügbar.",
            ))?
    } else {
        "application/octet-stream"
    };
    let target = row["target_id"].as_str().ok_or_else(invalid)?;
    let key = row["object_key"].as_str().ok_or_else(invalid)?;
    let location = if storage {
        sqlx::query("RESET ROLE").execute(tx.connection()).await?;
        let object=sqlx::query("SELECT t.kind,t.checked_at IS NOT NULL AS checked,t.config_cipher,o.header FROM storage_targets t JOIN storage_objects o ON o.target_id=t.id AND o.key=$2 WHERE t.id=$1")
            .bind(target).bind(key).fetch_optional(tx.connection()).await?.ok_or(crate::file_storage::DAMAGED)?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(tx.connection())
            .await?;
        let header: Option<Vec<u8>> = object.try_get("header")?;
        let header = header
            .filter(|v| {
                v.len() == 48
                    && Some(u64::from_be_bytes(v[8..16].try_into().unwrap_or_default()))
                        == row["size"].as_u64()
            })
            .ok_or(crate::file_storage::DAMAGED)?;
        Some(Location {
            target: target.into(),
            key: key.into(),
            kind: object.try_get("kind")?,
            checked: object.try_get("checked")?,
            config: object.try_get("config_cipher")?,
            header: Some(header),
        })
    } else {
        None
    };
    let value = json!({"id":id,"family":id,"version":1,"revision":1,"purpose":"inbox_attachment","author_id":row["owner_id"],"data_owner":{"user_id":row["owner_id"],"project_id":null},"mime":mime,"current":true,"trashed":false,"size":row["size"],"sha256":row["sha256"],"name":row["name"],"storage_target":target,"storage_key":key});
    Ok((value, location))
}

#[derive(Deserialize)]
pub(crate) struct Revision {
    revision: i32,
}
pub(crate) async fn remove(
    State(db): State<Database>,
    Path((draft, id)): Path<(Uuid, Uuid)>,
    Query(query): Query<Revision>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    if query.revision < 1 {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        let mut tx=crate::inbox_drafts::begin(&db,&headers,&Method::DELETE).await?;
        let row=crate::inbox_drafts::record(&mut tx,draft,true).await?;
        if row["revision"]!=query.revision || row["state"]!="pending" {return Err(ApiError(StatusCode::CONFLICT,"Entwurf inzwischen geändert oder bereits freigegeben."));}
        let attachment:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(a) FROM inbox_draft_attachments a WHERE id=$1 AND draft_id=$2 AND NOT removed FOR UPDATE")
            .bind(id).bind(draft).fetch_optional(tx.connection()).await?.ok_or(MISSING)?;
        if let Some(html)=row["details"]["body_html"].as_str()
            && crate::mail_document::document(html, false)?.images.contains(&id) {return Err(ApiError(StatusCode::CONFLICT,"Das Bild zuerst aus dem Nachrichtentext entfernen."));}
        sqlx::query("UPDATE inbox_draft_attachments SET removed=true WHERE id=$1").bind(id).execute(tx.connection()).await?;
        let items:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'size',size) FROM inbox_draft_attachments WHERE draft_id=$1 AND ready AND NOT removed ORDER BY created,id")
            .bind(draft).fetch_all(tx.connection()).await?;
        let mut details=row["details"].clone();details["attachments"]=json!(items.into_iter().map(|v|v.0).collect::<Vec<_>>());
        let changed:SqlJson<Value>=sqlx::query_scalar("UPDATE mail_drafts SET details=$2,revision=revision+1,approved_revision=NULL WHERE id=$1 RETURNING to_jsonb(mail_drafts)")
            .bind(draft).bind(SqlJson(details)).fetch_one(tx.connection()).await?;
        sqlx::query("RESET ROLE").execute(tx.connection()).await?;
        sqlx::query("INSERT INTO storage_gc(target_id,key) VALUES($1,$2) ON CONFLICT DO NOTHING")
            .bind(attachment.0["target_id"].as_str().ok_or_else(invalid)?).bind(attachment.0["object_key"].as_str().ok_or_else(invalid)?).execute(tx.connection()).await?;
        let result=crate::inbox_drafts::public(changed.0,true)?;tx.commit().await?;Ok(Json(result))
    }).await
}
