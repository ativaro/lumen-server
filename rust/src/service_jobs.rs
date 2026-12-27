//! The services handed to a running task: its current authority, the catalogue its tools show.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

fn ended() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Der zugehörige Dienstauftrag ist nicht mehr aktiv.",
    )
}
pub(crate) async fn bound(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
) -> Result<Value, ApiError> {
    let task: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND state='running' AND NOT dismissed AND lease_until>clock_timestamp() FOR SHARE")
        .bind(task).bind(generation).fetch_optional(tx.connection()).await?;
    Ok(task.ok_or_else(ended)?.0)
}
pub(crate) async fn live(
    tx: &mut RequestTransaction,
    task: Uuid,
    generation: i32,
) -> Result<(), ApiError> {
    let live: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND state='running' AND NOT dismissed AND lease_until>clock_timestamp())")
        .bind(task).bind(generation).fetch_one(tx.connection()).await?;
    if !live {
        return Err(ended());
    }
    Ok(())
}
pub(crate) async fn current(
    db: &Database,
    task_id: Uuid,
    generation: i32,
) -> Result<(RequestTransaction, Value), ApiError> {
    let mut tx = db.task_context(task_id).await?;
    let task = bound(&mut tx, task_id, generation).await?;
    if let Some(routine) = task["routine_id"].as_str() {
        let valid: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM routines WHERE id=$1 AND (enabled OR $2) AND revision=$3 FOR SHARE)")
            .bind(routine.parse::<Uuid>().map_err(|_| invalid())?).bind(task["manual_run"]==true)
            .bind(task["routine_revision"].as_i64().and_then(|v| i32::try_from(v).ok()).ok_or_else(ended)?)
            .fetch_one(tx.connection()).await?;
        if !valid {
            return Err(ended());
        }
    }
    // A Code device needs the services grant only for tasks that actually carry services.
    if task["service_refs"]
        .as_array()
        .is_some_and(|refs| !refs.is_empty())
        && let Some(device) = tx.task_device(task_id).await?
    {
        let id = device["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        sqlx::query("SELECT lumen_lock_code_area($1,'services')")
            .bind(id)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    crate::task_control::original(db, &mut tx, task_id, &task, db.origin(), true).await?;
    Ok((tx, task))
}
pub(crate) async fn configuration(
    tx: &mut RequestTransaction,
    task: &Value,
    service: Uuid,
) -> Result<(Value, Value), ApiError> {
    let revision = task["service_refs"]
        .as_array()
        .and_then(|items| items.iter().find(|item| item["id"] == json!(service)))
        .and_then(|item| item["revision"].as_i64())
        .and_then(|revision| i32::try_from(revision).ok())
        .ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Dienst ist für den Auftrag nicht freigegeben.",
        ))?;
    crate::service_decision::delegated(tx, task, service, revision).await
}
/// Whether the person handed services to this task: where she did not, the tools of services do not exist.
pub(crate) async fn delegated_to(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar(
        "SELECT jsonb_array_length(service_refs)>0 FROM tasks WHERE id=$1 AND actor_id=lumen_uid()",
    )
    .bind(task)
    .fetch_optional(tx.connection())
    .await?
    .unwrap_or(false))
}
/// A request of this task waits for the person's answer, or its answer is being carried out.
pub(crate) async fn waiting(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM service_calls WHERE task_id=$1 AND user_id=lumen_uid() AND state IN ('pending','executing')) OR EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=$1 AND actor_id=lumen_uid() AND decision_state='pending')")
        .bind(task).fetch_one(tx.connection()).await?)
}
/// The catalogue entry of a handed service whose saved data cannot be used. One that is no longer the version the
/// task was handed is refused like any changed service.
async fn unavailable(
    tx: &mut RequestTransaction,
    service: Uuid,
    revision: i32,
    error: ApiError,
) -> Result<Value, ApiError> {
    let sql = "SELECT title,revision FROM service_access WHERE id=$1 AND user_id=lumen_uid()";
    let (title, stored): (String, i32) = sqlx::query_as(sql)
        .bind(service)
        .fetch_one(tx.connection())
        .await?;
    if stored != revision {
        return Err(error);
    }
    Ok(json!({"id":service,"title":title,"unavailable":error.1}))
}
/// taskexec: the services handed to the task with their operations, by the task's current authority
/// (`service_tool.rs`).
pub(crate) async fn task_catalogue(
    db: &Database,
    task_id: Uuid,
    generation: i32,
) -> Result<Value, ApiError> {
    let (mut tx, task) = current(db, task_id, generation).await?;
    let refs = task["service_refs"]
        .as_array()
        .filter(|v| v.len() <= 5)
        .ok_or_else(invalid)?;
    let mut catalogue = vec![];
    for item in refs {
        let service = item["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let revision = item["revision"]
            .as_i64()
            .and_then(|v| i32::try_from(v).ok())
            .ok_or_else(invalid)?;
        let found = crate::service_decision::delegated(&mut tx, &task, service, revision).await;
        let (row, cfg) = match found {
            Ok(found) => found,
            // The other services of the task stay usable; this one is named with the reason.
            Err(error) if crate::service_config::broken(&error) => {
                catalogue.push(unavailable(&mut tx, service, revision, error).await?);
                continue;
            }
            Err(error) => return Err(error),
        };
        catalogue.push(crate::service_access::metadata(&row, &cfg)?);
    }
    live(&mut tx, task_id, generation).await?;
    tx.commit().await?;
    Ok(json!(catalogue))
}
