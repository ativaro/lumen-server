//! Paired Notes share the existing versioned document rows and RLS grants.
use crate::{
    access::Database,
    api::{ApiError, invalid, reject_retired_scope},
    file_read,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
struct Cursor {
    after: Option<Uuid>,
}

pub(crate) async fn listing(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let Query(query) = Query::<Cursor>::try_from_uri(&uri).map_err(|_| invalid())?;
    let mut tx = db.begin_device(&headers, "notes").await?;
    let mut rows=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(p) FROM (SELECT id,title,revision,deleted,note_path,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM documents WHERE kind='note' AND ($1::uuid IS NULL OR id>$1) ORDER BY id LIMIT 101) p")
        .bind(query.after).fetch_all(tx.connection()).await?;
    let next = if rows.len() > 100 {
        rows[99].0["id"].clone()
    } else {
        Value::Null
    };
    rows.truncate(100);
    tx.commit().await?;
    Ok(Json(
        json!({"items":rows.into_iter().map(|v| v.0).collect::<Vec<_>>(),"next":next}),
    ))
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let mut tx = db.begin_device(&headers, "notes").await?;
    let row=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM documents d WHERE id=$1 AND kind='note'")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Notiz nicht gefunden oder nicht mehr freigegeben."))?;
    tx.commit().await?;
    Ok(Json(file_read::public(row.0)))
}
