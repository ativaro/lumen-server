//! Import manifests and edit history expose bounded pages under the same source-file visibility.
use crate::{
    access::{Database, Device, Error, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    drive::public_row,
    file_read,
    photo_catalog::{ELIGIBLE, mimes, original},
};
use axum::{
    Json,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) async fn imports(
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
    let Some(identity) = uri.path().strip_prefix("/api/photos/imports/") else {
        let rows=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('id',id,'source_path',source_path,'created',created) FROM photo_imports ORDER BY created DESC,id DESC LIMIT 50")
            .fetch_all(tx.connection()).await?.into_iter().map(public_row).collect::<Vec<_>>();
        return Ok(Json(json!(rows)));
    };
    let id = Uuid::parse_str(identity).map_err(|_| invalid())?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = params
        .get("after")
        .map_or(Ok(-1), |v| v.parse::<i64>())
        .map_err(|_| invalid())?;
    if after < -1 {
        return Err(invalid());
    }
    let row=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(i)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM photo_imports i WHERE id=$1")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Import nicht gefunden."))?;
    let mut result = file_read::public(row.0);
    let summary=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('state',state,'count',count(*),'bytes',coalesce(sum(size),0)) FROM photo_import_items WHERE import_id=$1 GROUP BY state")
        .bind(id).fetch_all(tx.connection()).await?.into_iter().map(|v|v.0).collect::<Vec<_>>();
    let mut items=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('position',position,'path',path,'size',size,'mime',mime,'state',state,'error',error,'file_id',file_id,'sha256',sha256) FROM photo_import_items WHERE import_id=$1 AND position>$2 ORDER BY position LIMIT 101")
        .bind(id).bind(after).fetch_all(tx.connection()).await?.into_iter().map(|v|v.0).collect::<Vec<_>>();
    let next = if items.len() > 100 {
        items.truncate(100);
        items.last().map(|v| v["position"].clone())
    } else {
        None
    };
    let task=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT jsonb_build_object('id',id,'state',state,'error',error) FROM tasks WHERE photo_import_id=$1 ORDER BY created DESC,id DESC LIMIT 1")
        .bind(id).fetch_optional(tx.connection()).await?.map_or(Value::Null,|v|v.0);
    // The shared eligibility fragment is compiled; IDs and MIME values remain parameters.
    let sql = format!(
        "SELECT count(DISTINCT i.file_id) FROM photo_import_items i JOIN files f ON f.id=i.file_id LEFT JOIN photos p ON p.file_id=f.id WHERE i.import_id=$2 AND {ELIGIBLE} AND p.file_id IS NULL"
    );
    let pending: i64 = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    result["storage_name"] = json!(tx.photo_import_storage_name(id).await?);
    result["summary"] = json!(summary);
    result["items"] = json!(items);
    result["next_cursor"] = json!(next);
    result["previews_pending"] = json!(pending);
    result["task"] = task;
    Ok(Json(result))
}

pub(crate) async fn variants(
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
    let id = uri
        .path()
        .strip_prefix("/api/photos/")
        .and_then(|s| s.strip_suffix("/variants"))
        .and_then(|s| Uuid::parse_str(s).ok())
        .ok_or_else(invalid)?;
    original(&mut tx, id, db.origin()).await?;
    let sql = format!(
        "WITH RECURSIVE descendants(id,depth) AS (SELECT $2::uuid,0 UNION ALL SELECT v.file_id,d.depth+1 FROM photo_variants v JOIN descendants d ON v.source_id=d.id JOIN files source ON source.id=$2 WHERE v.data_owner=source.data_owner AND d.depth<16) SELECT jsonb_build_object('file_id',v.file_id,'source_id',v.source_id,'task_id',v.task_id,'recipe',v.recipe,'created',v.created,'name',f.name,'current',f.current,'trashed',f.trashed) FROM photo_variants v JOIN descendants d ON d.id=v.file_id JOIN files f ON f.id=v.file_id JOIN files source ON source.id=$2 WHERE v.data_owner=source.data_owner AND {ELIGIBLE} ORDER BY v.created DESC LIMIT 100"
    );
    let rows = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(id)
        .fetch_all(tx.connection())
        .await?
        .into_iter()
        .map(public_row)
        .collect::<Vec<_>>();
    Ok(Json(json!(rows)))
}

pub(crate) async fn latest_text(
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
    let id = uri
        .path()
        .strip_prefix("/api/photos/")
        .and_then(|s| s.strip_suffix("/text"))
        .and_then(|s| Uuid::parse_str(s).ok())
        .ok_or_else(invalid)?;
    original(&mut tx, id, db.origin()).await?;
    let sql = format!(
        "SELECT to_jsonb(t) FROM tasks t JOIN files f ON f.id=t.media_file AND f.data_owner=t.data_owner WHERE t.media_file=$2 AND t.kind='photo_ocr' AND {ELIGIBLE} ORDER BY t.created DESC LIMIT 1"
    );
    let mut row = sqlx::query_scalar::<_, SqlJson<Value>>(sqlx::AssertSqlSafe(sql))
        .bind(mimes())
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .map_or(Value::Null, |v| file_read::public(v.0));
    if let Some(fields) = row.as_object_mut() {
        fields.remove("legacy_receipt_owner");
        fields.remove("photo_background");
    }
    Ok(Json(row))
}

pub(crate) async fn text_capabilities(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let tx = db
        .begin(&headers, &Method::GET, Scope::Area("photos"))
        .await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(Error::Scope.into());
    }
    let binary =
        std::env::var_os("LUMEN_PHOTO_OCR_BIN").unwrap_or_else(|| "/usr/bin/tesseract".into());
    let ready = std::path::Path::new(&binary).is_file();
    Ok(Json(json!({"ready":ready,"languages":["deu","eng"]})))
}
