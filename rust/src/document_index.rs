//! Rebuildable document search and preferences use the existing source-bound RLS tables.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) const VERSION: i32 = 3;

pub(crate) const FILE_BUDGET: i64 = 2 * 1024 * 1024;
pub(crate) const ACCOUNT_BUDGET: i64 = 128 * 1024 * 1024;

pub(crate) async fn enabled(tx: &mut RequestTransaction) -> Result<bool, ApiError> {
    let actor = tx.session.id;
    Ok(sqlx::query_scalar(
        "SELECT coalesce((SELECT enabled FROM document_preferences WHERE user_id=$1),true)",
    )
    .bind(actor)
    .fetch_one(tx.connection())
    .await?)
}

async fn lock(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    let key = format!("document-index:{}", tx.session.id);
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(key)
        .execute(tx.connection())
        .await?;
    Ok(())
}

pub async fn status(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("drive"))
        .await?;
    let enabled = enabled(&mut tx).await?;
    let rows=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('state',CASE WHEN p.reader=3 AND p.resume->'revision'=to_jsonb(f.revision) THEN p.state ELSE 'queued' END,'count',count(*),'bytes',coalesce(sum(p.bytes),0)) FROM files f LEFT JOIN document_preparations p ON p.file_id=f.id WHERE f.current AND NOT f.trashed AND f.purpose='user' AND (f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))) IS NOT TRUE GROUP BY CASE WHEN p.reader=3 AND p.resume->'revision'=to_jsonb(f.revision) THEN p.state ELSE 'queued' END")
        .fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"enabled":enabled,"states":rows.into_iter().map(|v|v.0).collect::<Vec<_>>(),"account_budget":ACCOUNT_BUDGET,"file_budget":FILE_BUDGET}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Preferences {
    enabled: bool,
}

pub async fn settings(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(request.headers(), &Method::PUT, Scope::Area("drive"))
        .await?;
    let raw = axum::body::to_bytes(request.into_body(), 8192)
        .await
        .map_err(|_| invalid())?;
    let body: Preferences = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    lock(&mut tx).await?;
    let actor = tx.session.id;
    sqlx::query("INSERT INTO document_preferences(user_id,enabled) VALUES($1,$2) ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled,revision=document_preferences.revision+1")
        .bind(actor).bind(body.enabled).execute(tx.connection()).await?;
    if !body.enabled {
        tx.clear_document_index().await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"enabled":body.enabled})))
}

pub async fn retry(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("drive"))
        .await?;
    lock(&mut tx).await?;
    tx.retry_document_index().await?;
    tx.commit().await?;
    Ok(Json(json!({"queued":true})))
}

pub async fn search(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("drive"))
        .await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let query = params.get("query").ok_or_else(invalid)?;
    let offset = params
        .get("offset")
        .map(|v| v.parse::<i32>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(0);
    let folder = params
        .get("folder")
        .map(|v| Uuid::parse_str(v))
        .transpose()
        .map_err(|_| invalid())?;
    if !(1..=200).contains(&query.chars().count()) || !(0..=5000).contains(&offset) {
        return Err(invalid());
    }
    let page = crate::drive::Page::at(offset);
    let result = crate::drive::search_files(&mut tx, query, page, None, folder).await?;
    tx.commit().await?;
    Ok(Json(result))
}

async fn source(
    tx: &mut RequestTransaction,
    id: Uuid,
    version: i64,
    origin: &str,
) -> Result<Value, ApiError> {
    crate::file_read::authorize(tx, id, false).await?;
    let binding = crate::file_read::binding(tx, id).await?;
    let (row, _) = crate::file_read::file(tx, id, binding, origin).await?;
    if row["purpose"] != "user" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Datei gehört zu einer Lumen-App. Für Änderungen zuerst in Drive speichern.",
        ));
    }
    if row["current"] != true || row["trashed"] != false {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Diese Dateifassung ist nicht mehr verfügbar.",
        ));
    }
    if row["version"] != version {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Dateiversion stimmt nicht überein.",
        ));
    }
    Ok(row)
}

pub async fn prepared(
    tx: &mut RequestTransaction,
    row: &Value,
    format: &str,
    offset: u64,
) -> Result<Option<Value>, ApiError> {
    if offset > i32::MAX as u64 {
        return Ok(None);
    }
    let id = crate::drive_edit::id(row, "id")?.ok_or_else(invalid)?;
    let version = row["version"].as_i64().ok_or_else(invalid)?;
    let value:Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT s.payload FROM document_sections s JOIN document_preparations p ON p.file_id=s.file_id WHERE p.resume->>'format'=$6 AND s.file_id=$1 AND s.offset_start=$2 AND p.reader=$3 AND p.version=$4 AND p.sha256 IS NOT DISTINCT FROM $5 AND (p.resume->'again' IS NULL OR s.offset_start<p.next_offset OR (p.next_offset=0 AND p.resume->'again'='true'::jsonb))")
            .bind(id).bind(offset as i32).bind(VERSION).bind(version as i32).bind(row["sha256"].as_str()).bind(format).fetch_optional(tx.connection()).await?;
    Ok(value.map(|v| v.0))
}

/// The reader's bookmark where the prepared sections of a file end at `offset`.
pub(crate) async fn bookmark(
    tx: &mut RequestTransaction,
    row: &Value,
    format: &str,
    offset: u64,
) -> Result<Option<Value>, ApiError> {
    let id = crate::drive_edit::id(row, "id")?.ok_or_else(invalid)?;
    let version = row["version"].as_i64().ok_or_else(invalid)?;
    let value: Option<Option<SqlJson<Value>>> =
        sqlx::query_scalar("SELECT resume->'bookmark' FROM document_preparations WHERE resume->>'format'=$6 AND file_id=$1 AND next_offset=$2 AND reader=$3 AND version=$4 AND sha256 IS NOT DISTINCT FROM $5")
            .bind(id).bind(i32::try_from(offset).map_err(|_| invalid())?).bind(VERSION).bind(version as i32).bind(row["sha256"].as_str()).bind(format).fetch_optional(tx.connection()).await?;
    Ok(value.flatten().map(|v| v.0).filter(|v| !v.is_null()))
}

pub async fn content(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let version = params
        .get("revision")
        .ok_or_else(invalid)?
        .parse::<i64>()
        .map_err(|_| invalid())?;
    let offset = params
        .get("offset")
        .map(|v| v.parse::<u64>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(0);
    let page = params
        .get("page")
        .map(|v| v.parse::<u32>())
        .transpose()
        .map_err(|_| invalid())?;
    if version < 1 || page.is_some_and(|v| !(1..=2000).contains(&v)) {
        return Err(invalid());
    }
    if page.is_some() && offset != 0 {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Eine Bildansicht beginnt am Seitenanfang.",
        ));
    }
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("drive"))
        .await?;
    let row = source(&mut tx, id, version, db.origin()).await?;
    let reading = crate::document_source::capability(&row);
    if !reading.supported {
        return Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY, reading.reason));
    }
    if page.is_some() && !matches!(reading.format, "pdf" | "image") {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Seitenansichten benötigen PDF/Bild, page ab 1 und offset 0.",
        ));
    }
    let prepared = if page.is_none() {
        prepared(&mut tx, &row, reading.format, offset).await?
    } else {
        None
    };
    let languages = crate::text_languages::of_file(tx.connection(), &row).await?;
    let (cached, resume) =
        crate::document_source::cached(&row, reading.format, offset, page, &languages);
    let parsed = if let Some(value) = prepared.or(cached) {
        Ok(value)
    } else {
        let location = tx.file_storage(id).await?;
        tx.commit().await?;
        let wait = crate::waiting::WAIT;
        let parsed = crate::document_source::extract(
            &db, location, &row, &reading, offset, page, resume, wait, &languages,
        )
        .await;
        tx = db
            .begin(&headers, &Method::GET, Scope::Area("drive"))
            .await?;
        parsed
    };
    let current = source(&mut tx, id, version, db.origin()).await?;
    if crate::document_source::capability(&current).format != reading.format
        || ["version", "sha256", "size", "data_owner", "purpose"]
            .iter()
            .any(|k| row[*k] != current[*k])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Kontextdatei wurde während des Lesens geändert oder entzogen.",
        ));
    }
    tx.commit().await?;
    match parsed {
        Ok(value) => {
            let mut value =
                crate::document_source::result(&current, value, reading.format, offset)?;
            value["reading"] = reading.public();
            Ok(Json(value).into_response())
        }
        Err(crate::document_source::Error::Access(error)) => Err(error),
        Err(crate::document_source::Error::Decoder(code)) => {
            let mut response = ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                crate::document_read::detail(code),
            )
            .into_response();
            response
                .headers_mut()
                .insert("x-lumen-document-error", HeaderValue::from_static(code));
            Ok(response)
        }
    }
}
