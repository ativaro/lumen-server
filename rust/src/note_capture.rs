//! Template descriptors use the same current Notes visibility as document reads.
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid, reject_retired_scope},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;

pub(crate) async fn templates(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let query = params.get("q").map(String::as_str).unwrap_or("");
    if query.chars().count() > 200 || query.contains('\0') {
        return Err(invalid());
    }
    let rows: Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'revision',revision,'key',id::text) FROM documents WHERE kind='note' AND NOT deleted AND (collection='Vorlagen' OR starts_with(collection,'Vorlagen/')) AND strpos(lower(title),lower($1))>0 ORDER BY title,id LIMIT 100")
        .bind(query).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    let mut values = vec![
        json!({"key":"project","title":"Projekt","id":null,"revision":null}),
        json!({"key":"meeting","title":"Besprechung","id":null,"revision":null}),
    ];
    values.extend(rows.into_iter().map(|v| v.0));
    Ok(Json(json!(values)))
}
