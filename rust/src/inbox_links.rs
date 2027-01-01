//! What already hangs on a mail: things made from it and rules that ran for it.
use crate::{
    access::{Database, Scope},
    api::ApiError,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// Tasks, events and handoffs made from this mail, and the rule runs it started.
/// Only the caller's own rows are read; a mail the caller cannot open answers 404.
pub(crate) async fn links(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("inbox"))
        .await?;
    crate::inbox_messages::reference(&mut tx, id, false).await?;
    // the source columns have no index, so each opened mail scans the caller's own tasks,
    // events, receipts and runs. Add expression indexes when one account holds many thousands.
    let mut items: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT item FROM (
          SELECT jsonb_build_object('kind','task','id',id,'title',title,'done',done) item,created
           FROM inbox_tasks WHERE source_id=$1 AND NOT trashed
          UNION ALL
          SELECT jsonb_build_object('kind','event','id',id,'calendar',calendar_id,'title',payload->>'title'),created
           FROM inbox_calendar_events WHERE creator_id=lumen_uid() AND payload->>'source_id'=$1::text
            AND NOT coalesce((payload->>'_trashed')::boolean,false)
          UNION ALL
          SELECT jsonb_build_object('kind',CASE WHEN result->>'url' LIKE '%project_task=%' THEN 'project_task'
            WHEN result->>'url' LIKE '%app=projects%' THEN 'project' WHEN result->>'url' LIKE '%app=note%' THEN 'note'
            WHEN result->>'url' LIKE '%app=conversations%' THEN 'conversation' ELSE 'file' END,
            'id',result->>'id','url',result->>'url'),created
           FROM inbox_handoff_receipts WHERE message_id=$1
         ) linked ORDER BY created LIMIT 20",
    )
    .bind(id)
    .fetch_all(tx.connection())
    .await?;
    // Rules live with Code; a device without that right still sees the links above.
    sqlx::query("SAVEPOINT rules")
        .execute(tx.connection())
        .await?;
    match crate::code_library::authority(&mut tx).await {
        Ok(()) => {
            let runs: Vec<SqlJson<Value>> = sqlx::query_scalar(
                "SELECT jsonb_build_object('kind','rule','id',e.id,'title',e.title,'state',r.state,'run',r.id)
                 FROM code_block_runs r JOIN code_library e ON e.id=r.entry_id
                 WHERE e.purged IS NULL AND NOT r.testing AND r.value->'remote_proof'->>'message_id'=$1::text
                 ORDER BY r.created DESC LIMIT 5",
            )
            .bind(id)
            .fetch_all(tx.connection())
            .await?;
            items.extend(runs);
        }
        Err(ApiError(StatusCode::FORBIDDEN, _)) => {
            sqlx::query("ROLLBACK TO SAVEPOINT rules")
                .execute(tx.connection())
                .await?;
        }
        Err(error) => return Err(error),
    }
    tx.commit().await?;
    Ok(Json(
        json!({"items":items.into_iter().map(|item| item.0).collect::<Vec<_>>()}),
    ))
}
