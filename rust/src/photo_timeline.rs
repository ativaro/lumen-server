//! Capture dates and preparation counters read the visible metadata once per request.
use crate::{
    access::{Database, Error, Scope},
    api::{ApiError, invalid},
    photo_catalog::{CAPTURE_DAY, LISTED, SEEN, TILE, mimes},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, Uri},
};
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;

pub(crate) async fn timeline(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let zone = params.get("timezone").map_or("UTC", String::as_str);
    if zone.chars().count() > 100 {
        return Err(invalid());
    }
    let after = params
        .get("after")
        .map_or(Ok(10000), |s| s.parse::<i32>())
        .map_err(|_| invalid())?;
    if !(1..=10000).contains(&after) {
        return Err(invalid());
    }
    let known: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM pg_timezone_names WHERE name=$1)")
            .bind(zone)
            .fetch_one(tx.connection())
            .await?;
    if !known {
        return Err(ApiError(
            axum::http::StatusCode::UNPROCESSABLE_ENTITY,
            "Unbekannte Zeitzone.",
        ));
    }
    // Grouping fragments are compiled constants; timezone and cursor are parameters.
    let sql = format!(
        "WITH dated AS MATERIALIZED (SELECT f.id,f.taken,{CAPTURE_DAY} AS day,f.id IN (SELECT file_id FROM lumen_photo_data WHERE thumbnail_id IS NOT NULL) AS shown FROM lumen_visible_photos f WHERE {SEEN} AND NOT f.trashed AND f.mime=ANY($1) AND {TILE}), clock AS MATERIALIZED (SELECT (clock_timestamp() AT TIME ZONE $2::text)::date AS today), years AS MATERIALIZED (SELECT extract(year FROM day)::int AS year,count(*) AS count,(array_agg(id ORDER BY shown DESC,taken DESC,id DESC))[1] AS cover_id FROM dated WHERE day IS NOT NULL AND extract(year FROM day)<$3 GROUP BY year ORDER BY year DESC LIMIT 41), memory AS (SELECT count(*) AS count,(array_agg(id ORDER BY shown DESC,taken DESC,id DESC))[1] AS cover_id FROM dated CROSS JOIN clock WHERE to_char(day,'MM-DD')=to_char(today,'MM-DD') AND extract(year FROM day)<extract(year FROM today)) SELECT jsonb_build_object('today',c.today,'timezone',$2::text,'years',coalesce((SELECT jsonb_agg(to_jsonb(y) ORDER BY year DESC) FROM (SELECT * FROM years ORDER BY year DESC LIMIT 40)y),'[]'),'next_cursor',CASE WHEN (SELECT count(*) FROM years)>40 THEN (SELECT year FROM years ORDER BY year DESC OFFSET 39 LIMIT 1) END,'undated',(SELECT count(*) FROM dated WHERE day IS NULL),'memory',(SELECT to_jsonb(m) FROM memory m)) FROM clock c"
    );
    let value: SqlJson<Value> = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(zone)
        .bind(after)
        .fetch_one(tx.connection())
        .await?;
    Ok(Json(value.0))
}

pub(crate) async fn comparisons(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let sql = format!(
        "WITH eligible AS MATERIALIZED (SELECT f.id,coalesce(p.metadata->>'comparison_version','')!='1' AS missing FROM files f LEFT JOIN photos p ON p.file_id=f.id WHERE {LISTED}), attempts AS MATERIALIZED (SELECT DISTINCT media_file FROM tasks WHERE media_file=ANY((SELECT array_agg(id) FROM eligible)::uuid[]) AND starts_with(idempotency_key,'photo-compare-v1:')) SELECT jsonb_build_object('total',count(*),'missing',count(*) FILTER(WHERE e.missing),'attempted',count(*) FILTER(WHERE e.missing AND a.media_file IS NOT NULL)) FROM eligible e LEFT JOIN attempts a ON a.media_file=e.id"
    );
    let value: SqlJson<Value> = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .fetch_one(tx.connection())
        .await?;
    Ok(Json(value.0))
}
