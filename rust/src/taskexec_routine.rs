//! taskexec: the routine behind a run. A routine run answers like any run: its answer is its
//! result, and the person is told only if the run tells her itself (`lumen_notification_send`),
//! by her setting and her quiet time. The server stores nothing of its own after it.
use crate::{access::RequestTransaction, api::ApiError};
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// The routine this run was started for, locked while its outcome is published; `None` when
/// it was changed or paused meanwhile.
pub(crate) async fn locked(
    tx: &mut RequestTransaction,
    task: &Value,
) -> Result<Option<Value>, ApiError> {
    let id: Option<Uuid> = task["routine_id"].as_str().and_then(|id| id.parse().ok());
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE id=$1 AND (enabled OR $2) AND revision=$3 FOR UPDATE")
        .bind(id).bind(task["manual_run"] == true).bind(task["routine_revision"].as_i64().map(|v| v as i32))
        .fetch_optional(tx.connection()).await?;
    Ok(row.map(|row| row.0))
}
