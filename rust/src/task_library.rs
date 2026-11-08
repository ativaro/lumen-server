//! A repeated task cannot escape the archived Code entry that originally created it.
use crate::{access::RequestTransaction, api::ApiError, task_read};
use axum::http::StatusCode;
use serde_json::Value;
use sqlx::types::Json;
use uuid::Uuid;

const ENTRIES: &str = "WITH RECURSIVE lineage AS (SELECT id,rerun_of,routine_id,idempotency_key,actor_id FROM tasks WHERE id=$1 UNION SELECT t.id,t.rerun_of,t.routine_id,t.idempotency_key,t.actor_id FROM tasks t JOIN lineage l ON t.id=l.rerun_of) SELECT e.id,e.definition FROM code_library e WHERE EXISTS (SELECT 1 FROM lineage l WHERE l.id=e.last_task OR l.routine_id::text=e.definition->>'routine_id' OR (l.actor_id=e.owner_id AND l.idempotency_key LIKE ANY(ARRAY['code:'||e.id||':%','code-native:'||e.id||':%','tool-test:'||e.id||':%','block-proposal:'||e.id||':%'])) OR (l.actor_id=e.owner_id AND EXISTS(SELECT 1 FROM code_block_runs b WHERE b.entry_id=e.id AND l.idempotency_key LIKE 'block:'||b.id||':%')) OR l.id::text IN (SELECT s->>'task_id' FROM code_block_runs b,LATERAL jsonb_array_elements(b.value->'steps') s WHERE b.entry_id=e.id)) LIMIT 1001";
fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Routine inzwischen geändert. Bitte neu laden.",
    )
}
async fn entries(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<Vec<(Uuid, Json<Value>)>, ApiError> {
    let rows = sqlx::query_as(ENTRIES)
        .bind(id)
        .fetch_all(tx.connection())
        .await?;
    Ok(rows)
}
pub(crate) async fn check(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    let first = entries(tx, id).await?;
    let mut bound = first
        .iter()
        .filter_map(|(_, v)| v.0["routine_id"].as_str().map(str::to_owned))
        .collect::<std::collections::BTreeSet<_>>();
    let routines:Vec<String>=sqlx::query_scalar("WITH RECURSIVE lineage AS (SELECT id,rerun_of,routine_id,idempotency_key,actor_id FROM tasks WHERE id=$1 UNION SELECT t.id,t.rerun_of,t.routine_id,t.idempotency_key,t.actor_id FROM tasks t JOIN lineage l ON t.id=l.rerun_of) SELECT DISTINCT routine_id::text FROM lineage WHERE routine_id IS NOT NULL LIMIT 1001").bind(id).fetch_all(tx.connection()).await?;
    bound.extend(routines);
    if bound.len() > 1000 || first.len() > 1000 {
        return Err(changed());
    }
    let bound = bound.into_iter().collect::<Vec<_>>();
    if !bound.is_empty() {
        sqlx::query("SELECT id FROM routines WHERE id::text=ANY($1) AND user_id=lumen_uid() AND project_item_id IS NULL AND NOT watch_project ORDER BY id FOR UPDATE NOWAIT")
            .bind(&bound).fetch_all(tx.connection()).await.map_err(|e|task_read::policy(e,task_read::DENIED))?;
    }
    let current = entries(tx, id).await?;
    if current.len() > 1000 {
        return Err(changed());
    }
    let ids = current.into_iter().map(|(id, _)| id).collect::<Vec<_>>();
    if ids.is_empty() {
        return Ok(());
    }
    let rows:Vec<(bool,Json<Value>)>=sqlx::query_as("SELECT archived,definition FROM code_library WHERE id=ANY($1) ORDER BY id FOR SHARE NOWAIT")
        .bind(ids).fetch_all(tx.connection()).await.map_err(|e|task_read::policy(e,task_read::DENIED))?;
    for (archived, definition) in rows {
        if definition.0["routine_id"]
            .as_str()
            .is_some_and(|r| !bound.iter().any(|v| v == r))
        {
            return Err(changed());
        }
        if archived {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Code-Eintrag liegt im Papierkorb. Zuerst wiederherstellen.",
            ));
        }
    }
    Ok(())
}
