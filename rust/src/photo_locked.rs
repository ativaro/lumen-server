//! Opaque envelopes remain opaque; folder metadata is personal and revision-bound.
use crate::{
    access::{Database, Device, Error, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    drive::public_row,
    drive_edit, drive_listing, file_read,
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use base64::Engine;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

const FOLDER: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Gesperrter Ordner noch nicht eingerichtet.",
);
const ASSET: ApiError = ApiError(StatusCode::NOT_FOUND, "Geschütztes Foto nicht gefunden.");

pub(crate) async fn snapshot(
    tx: &mut crate::access::RequestTransaction,
    id: Uuid,
) -> Result<Value, ApiError> {
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(f)||jsonb_build_object('_header_size',a.header_size,'_photo_stamp',jsonb_build_array(a.lock_id,a.revision,a.header_size)) FROM photo_locked_assets a JOIN files f ON f.id=a.id WHERE a.id=$1 AND f.purpose='photo_locked'")
        .bind(id).fetch_optional(tx.connection()).await?.map(|v|v.0).ok_or(ASSET)
}

pub(crate) async fn read(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let folder = sqlx::query_scalar::<_, SqlJson<Value>>("SELECT to_jsonb(l) FROM photo_locks l")
        .fetch_optional(tx.connection())
        .await?;
    if uri.path() == "/api/photos/locked" {
        return Ok(Json(folder.map_or(Value::Null, |v| file_read::public(v.0))));
    }
    if folder.is_none() {
        return Err(FOLDER);
    }
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let trashed = drive_listing::boolean(params.get("trash"))?;
    let after = params
        .get("after")
        .map(|s| Uuid::parse_str(s))
        .transpose()
        .map_err(|_| invalid())?;
    if let Some(id) = after {
        let exists: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_locked_assets WHERE id=$1)")
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
        if !exists {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Fotoauswahl nicht mehr verfügbar.",
            ));
        }
    }
    let mut rows=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('id',id,'created',created,'trashed',trashed,'revision',revision) FROM photo_locked_assets WHERE trashed=$1 AND ($2::uuid IS NULL OR (created,id)<(SELECT created,id FROM photo_locked_assets WHERE id=$2)) ORDER BY created DESC,id DESC LIMIT 31")
        .bind(trashed).bind(after).fetch_all(tx.connection()).await?.into_iter().map(public_row).collect::<Vec<_>>();
    let next = if rows.len() > 30 {
        rows.truncate(30);
        rows.last().map(|v| v["id"].clone())
    } else {
        None
    };
    Ok(Json(json!({"items":rows,"next_cursor":next})))
}

fn passkey(body: &Value) -> Result<&Value, ApiError> {
    let value = &body["passkey"];
    if value.as_object().is_none_or(|o| {
        o.keys().any(|k| {
            !matches!(
                k.as_str(),
                "version" | "credential" | "salt" | "iv" | "ciphertext"
            )
        })
    }) || value["version"] != 1
    {
        return Err(invalid());
    }
    for (key, min, max, limit) in [
        ("credential", 1, 1024, 2048),
        ("salt", 32, 32, 64),
        ("iv", 12, 12, 24),
        ("ciphertext", 48, 1024, 2048),
    ] {
        let text = value[key]
            .as_str()
            .filter(|s| s.len() <= limit)
            .ok_or_else(invalid)?;
        let decoded = base64::engine::general_purpose::STANDARD
            .decode(text)
            .map_err(|_| invalid())?;
        if !(min..=max).contains(&decoded.len()) {
            return Err(invalid());
        }
    }
    Ok(value)
}

pub(crate) async fn edit(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let headers = request.headers().clone();
    reject_retired_scope(&uri)?;
    let access = db
        .begin(&headers, &Method::PATCH, Scope::Area("photos"))
        .await?;
    if matches!(access.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    access.commit().await?;
    let bytes = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), 8192),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    let revision = drive_edit::revision(&body)?;
    let mut tx = db
        .begin(&headers, &Method::PATCH, Scope::Area("photos"))
        .await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let result = if uri.path() == "/api/photos/locked" {
        let key = passkey(&body)?;
        let row=sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE photo_locks SET passkey=$1,revision=revision+1 WHERE revision=$2 RETURNING to_jsonb(photo_locks)")
            .bind(SqlJson(key)).bind(revision).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Der gesperrte Ordner wurde inzwischen geändert. Bitte neu laden."))?;
        file_read::public(row.0)
    } else {
        let id = uri
            .path()
            .strip_prefix("/api/photos/locked/assets/")
            .and_then(|s| Uuid::parse_str(s).ok())
            .ok_or_else(invalid)?;
        let trashed = drive_edit::boolean(&body, "trashed", None)?;
        let exists: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_locked_assets WHERE id=$1)")
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
        if !exists {
            return Err(ASSET);
        }
        sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE photo_locked_assets SET trashed=$1,revision=revision+1 WHERE id=$2 AND revision=$3 RETURNING jsonb_build_object('id',id,'trashed',trashed,'revision',revision)")
            .bind(trashed).bind(id).bind(revision).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Das Foto wurde inzwischen geändert. Bitte neu laden."))?.0
    };
    tx.commit().await?;
    Ok(Json(result))
}
