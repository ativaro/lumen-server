//! Exact duplicate and capture-series pages keep the existing group keys and Photos scope.
use crate::{
    access::{Database, Device, Error, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    photo_catalog::{SERIES, mimes},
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
    let eligible = "f.current AND f.purpose='user' AND f.mime=ANY($1) AND NOT f.trashed AND lumen_photo_contains(f.data_owner,f.folder_id)";
    // Only compiled grouping expressions are interpolated; request cursors are bound.
    let sql = if series {
        format!(
            "WITH candidates AS (SELECT {SERIES} AS id,f.size,p.metadata->>'captured_local' AS captured_local FROM files f JOIN photos p ON p.file_id=f.id WHERE {eligible}) SELECT jsonb_build_object('id',id,'count',count(*),'size',sum(size),'captured_local',min(captured_local)) FROM candidates WHERE id>$2 GROUP BY id HAVING count(*)>1 ORDER BY id LIMIT 41"
        )
    } else {
        format!(
            "SELECT jsonb_build_object('sha256',f.sha256,'count',count(*),'size',min(f.size)) FROM files f WHERE {eligible} AND f.sha256>$2 GROUP BY f.sha256 HAVING count(*)>1 ORDER BY f.sha256 LIMIT 41"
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
