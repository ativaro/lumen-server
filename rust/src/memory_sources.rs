//! Source receipts expose current metadata, never retained copies of the text.
use crate::{
    access::{Database, Device, Scope},
    api::{ApiError, invalid, reject_retired_scope},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

pub(crate) async fn listing(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    let task_uri: Uri = format!("/api/tasks/{id}").parse().map_err(|_| invalid())?;
    crate::task_access::reader(&mut tx, db.origin(), &task_uri).await?;
    crate::task_api::result(&mut tx, id, db.origin(), crate::task_read::Columns::List).await?;
    let source: SqlJson<Value> =
        sqlx::query_scalar("SELECT context_sources FROM tasks WHERE id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    let mut refs = BTreeMap::<Uuid, BTreeSet<i64>>::new();
    for item in source.0.as_array().into_iter().flatten() {
        let id = item["id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?;
        refs.entry(id)
            .or_default()
            .insert(item["revision"].as_i64().ok_or_else(invalid)?);
    }
    let calls: Vec<SqlJson<Value>> =
        sqlx::query_scalar("SELECT source_revisions FROM assistant_tool_calls WHERE task_id=$1")
            .bind(id)
            .fetch_all(tx.connection())
            .await?;
    for revisions in calls {
        for (key, revision) in revisions.0.as_object().into_iter().flatten() {
            if key.contains(':') {
                continue;
            }
            refs.entry(key.parse().map_err(|_| invalid())?)
                .or_default()
                .insert(revision.as_i64().ok_or_else(invalid)?);
        }
    }
    if !refs.is_empty()
        && let Device::Desktop { id, ref app } = tx.session.device
        && app == "code"
    {
        sqlx::query("SELECT lumen_lock_code_area($1,'memory')")
            .bind(id)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    let ids: Vec<_> = refs.keys().copied().collect();
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'kind',kind,'revision',revision,'memory_meta',memory_meta) FROM documents WHERE id=ANY($1) AND NOT deleted AND ((kind='memory' AND confirmed) OR (kind='note' AND ai_allowed)) ORDER BY id")
        .bind(&ids).fetch_all(tx.connection()).await?;
    let preferences = crate::memory_preferences::load(&mut tx).await?;
    let mut items = Vec::new();
    for SqlJson(row) in rows {
        if row["kind"] == "memory"
            && (preferences["enabled"] != true
                || preferences["solutions"] != true && row["memory_meta"]["kind"] == "solution")
        {
            continue;
        }
        let id: Uuid = row["id"]
            .as_str()
            .ok_or_else(invalid)?
            .parse()
            .map_err(|_| invalid())?;
        let revision = row["revision"].as_i64().ok_or_else(invalid)?;
        let current = refs
            .get(&id)
            .is_some_and(|r| r.len() == 1 && r.contains(&revision));
        items.push(json!({"id":id,"title":row["title"],"kind":row["kind"],"revision":revision,"state":if current{"current"}else{"changed"}}));
    }
    crate::task_api::result(&mut tx, id, db.origin(), crate::task_read::Columns::List).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"unavailable":refs.len()-items.len(),"items":items}),
    ))
}
