//! Project membership never grants access to the resources linked by a project.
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

fn offset(value: Option<&String>) -> Result<i64, ApiError> {
    let value = value
        .map(String::as_str)
        .unwrap_or("0")
        .trim_matches(crate::note_unicode::whitespace);
    let integer = if let Some((integer, fraction)) = value.split_once('.') {
        if fraction.is_empty() || !fraction.bytes().all(|v| v == b'0') {
            return Err(invalid());
        }
        integer
    } else {
        value
    };
    let digits = integer
        .strip_prefix(['+', '-'])
        .unwrap_or(integer)
        .as_bytes();
    if digits.is_empty()
        || digits.iter().enumerate().any(|(i, v)| {
            !v.is_ascii_digit()
                && !(*v == b'_'
                    && i > 0
                    && i + 1 < digits.len()
                    && digits[i - 1].is_ascii_digit()
                    && digits[i + 1].is_ascii_digit())
        })
    {
        return Err(invalid());
    }
    let offset = integer
        .replace('_', "")
        .parse::<i64>()
        .map_err(|_| invalid())?;
    (0..=5000)
        .contains(&offset)
        .then_some(offset)
        .ok_or_else(invalid)
}

pub(crate) async fn list(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = if uri.path().starts_with("/bridge/") {
        db.begin_device(&headers, "projects").await?
    } else {
        db.begin(&headers, &Method::GET, Scope::Area("projects"))
            .await?
    };
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = offset(params.get("offset"))?;
    let legacy = uri.path() == "/bridge/projects";
    let limit = if legacy { 100 } else { 50 };
    let query = params.get("query").map(String::as_str).unwrap_or("");
    if !legacy && query.chars().count() > 200 {
        return Err(invalid());
    }
    let rows: Vec<SqlJson<Value>> = if legacy {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'owned',owner_id=lumen_uid(),'role',lumen_collection_role(id)) FROM project_collections ORDER BY created,id LIMIT 101 OFFSET $1").bind(after).fetch_all(tx.connection()).await?
    } else {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'archived',archived,'revision',revision,'created',created,'updated',updated,'role',lumen_collection_role(id)) FROM project_collections WHERE strpos(lower(title||' '||notes),lower($1))>0 ORDER BY updated DESC,id LIMIT 51 OFFSET $2").bind(query).bind(after).fetch_all(tx.connection()).await?
    };
    let next = (rows.len() > limit).then_some(after + limit as i64);
    let result = json!({"items":rows.into_iter().take(limit).map(|r|r.0).collect::<Vec<_>>(),"next_offset":next});
    tx.commit().await?;
    Ok(Json(result))
}
