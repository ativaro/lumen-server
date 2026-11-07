//! Exact duplicate and capture-series pages keep the existing group keys and Photos scope.
use crate::{
    access::{Database, Device, Error, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    photo_catalog::{ELIGIBLE, SERIES, mimes},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;

pub(crate) async fn groups(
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
    let series = uri.path() == "/api/photos/series";
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = params.get("after").map_or("", String::as_str);
    let max = if series { 32 } else { 64 };
    if after.len() > max
        || !after
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    {
        return Err(invalid());
    }
    // Only compiled grouping expressions are interpolated; request cursors are bound.
    let sql = if series {
        format!(
            "WITH candidates AS (SELECT {SERIES} AS id,f.size,p.metadata->>'captured_local' AS captured_local FROM files f JOIN photos p ON p.file_id=f.id WHERE {ELIGIBLE}) SELECT jsonb_build_object('id',id,'count',count(*),'size',sum(size),'captured_local',min(captured_local)) FROM candidates WHERE id>$2 GROUP BY id HAVING count(*)>1 ORDER BY id LIMIT 41"
        )
    } else {
        format!(
            "SELECT jsonb_build_object('sha256',f.sha256,'count',count(*),'size',min(f.size)) FROM files f WHERE {ELIGIBLE} AND f.sha256>$2 GROUP BY f.sha256 HAVING count(*)>1 ORDER BY f.sha256 LIMIT 41"
        )
    };
    let mut rows = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(after)
        .fetch_all(tx.connection())
        .await?
        .into_iter()
        .map(|v| v.0)
        .collect::<Vec<_>>();
    let next = if rows.len() > 40 {
        rows.truncate(40);
        rows.last()
            .map(|r| r[if series { "id" } else { "sha256" }].clone())
    } else {
        None
    };
    Ok(Json(json!({"items":rows,"next_cursor":next})))
}

pub(crate) async fn similar(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    use crate::photo_catalog::{PROJECTION, original};
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let identity = uri
        .path()
        .strip_prefix("/api/photos/")
        .and_then(|s| s.strip_suffix("/similar"))
        .and_then(|s| uuid::Uuid::parse_str(s).ok())
        .ok_or_else(invalid)?;
    let source = original(&mut tx, identity, db.origin()).await?;
    let meta = sqlx::query_scalar::<_, SqlJson<Value>>("SELECT jsonb_build_object('metadata',metadata,'width',width,'height',height) FROM photos WHERE file_id=$1")
        .bind(identity).fetch_optional(tx.connection()).await?.map_or(Value::Null, |r| r.0);
    let prepared = meta["metadata"]["comparison_version"].as_f64() == Some(1.0);
    let hash = meta["metadata"]["comparison_hash"].as_str().unwrap_or("");
    if hash.len() != 128 || !hash.bytes().all(|c| c == b'0' || c == b'1') {
        return Ok(Json(
            json!({"prepared":prepared,"comparable":false,"items":[],"more":false}),
        ));
    }
    let width = meta["width"]
        .as_f64()
        .filter(|v| *v > 0.0)
        .ok_or_else(invalid)?;
    let height = meta["height"]
        .as_f64()
        .filter(|v| *v > 0.0)
        .ok_or_else(invalid)?;
    const DISTANCE: &str = "bit_count((CASE WHEN p.metadata->>'comparison_hash' ~ '^[01]{128}$' THEN (p.metadata->>'comparison_hash')::bit(128) END) # $2::bit(128))";
    // Only compiled SQL fragments are composed; hashes, identities and aspect limits stay bound.
    let projection = PROJECTION.replacen(
        "SELECT f.id",
        &format!("SELECT {DISTANCE} AS difference,f.id"),
        1,
    );
    let details = include_str!("photo_page_details.sql").replace(
        "ORDER BY p.created DESC,p.id DESC",
        "ORDER BY p.difference,p.created DESC,p.id DESC",
    );
    let sql = format!(
        "WITH page AS MATERIALIZED ({projection} WHERE {ELIGIBLE} AND f.id!=$3 AND f.sha256!=$4 AND p.metadata->>'comparison_version'='1' AND p.width::double precision/nullif(p.height,0) BETWEEN $5 AND $6 AND {DISTANCE}<=10 ORDER BY difference,f.created DESC,f.id DESC LIMIT 31{details}"
    );
    let mut rows = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(hash)
        .bind(identity)
        .bind(source["sha256"].as_str().ok_or_else(invalid)?)
        .bind(width / height * 0.9)
        .bind(width / height * 1.1)
        .fetch_all(tx.connection())
        .await?
        .into_iter()
        .map(crate::drive::public_row)
        .collect::<Vec<_>>();
    let more = rows.len() > 30;
    rows.truncate(30);
    Ok(Json(
        json!({"prepared":true,"comparable":true,"items":rows,"more":more}),
    ))
}
