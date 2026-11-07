//! Rebuildable document search and preferences use the existing source-bound RLS tables.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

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

pub(crate) async fn status(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("drive"))
        .await?;
    let enabled = enabled(&mut tx).await?;
    let rows=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('state',coalesce(p.state,'queued'),'count',count(*),'bytes',coalesce(sum(p.bytes),0)) FROM files f LEFT JOIN document_preparations p ON p.file_id=f.id WHERE f.current AND NOT f.trashed AND f.purpose='user' AND NOT lumen_photo_contains(f.data_owner,f.folder_id) GROUP BY coalesce(p.state,'queued')")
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

pub(crate) async fn settings(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(request.uri())?;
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

pub(crate) async fn retry(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("drive"))
        .await?;
    lock(&mut tx).await?;
    tx.retry_document_index().await?;
    tx.commit().await?;
    Ok(Json(json!({"queued":true})))
}

pub(crate) async fn search(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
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
    let result = crate::drive::search_files(&mut tx, query, offset, None, folder).await?;
    tx.commit().await?;
    Ok(Json(result))
}
