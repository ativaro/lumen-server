//! Signed worker service requests derive all authority from the current persisted task.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::StatusCode,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Worker {
    purpose: String,
    operation: String,
    task: Uuid,
    generation: i32,
    content_sha256: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Mcp {
    purpose: String,
    operation: String,
    device: Uuid,
    content_sha256: Option<String>,
}
#[derive(Deserialize)]
#[serde(untagged)]
enum Input {
    Worker(Worker),
    Mcp(Mcp),
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proposal {
    service_id: Uuid,
    call: crate::service_calls::Call,
}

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
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM service_calls WHERE task_id=$1 AND user_id=lumen_uid() AND state IN ('pending','executing'))")
        .bind(task).fetch_one(tx.connection()).await?)
}
async fn catalogue(db: &Database, input: &Worker) -> Result<Value, ApiError> {
    let (mut tx, task) = current(db, input.task, input.generation).await?;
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
        let (row, cfg) =
            crate::service_decision::delegated(&mut tx, &task, service, revision).await?;
        let mut metadata = crate::service_access::metadata(&row, &cfg)?;
        // Nobody watching: nothing is sent to a service that changes something (`service_calls::propose_as`).
        if task["watched"] != true {
            metadata["operations"]
                .as_array_mut()
                .ok_or_else(invalid)?
                .retain(|op| op["method"] == "GET");
        }
        catalogue.push(metadata);
    }
    let calls: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'service_id',service_id,'operation',operation,'body',body,'state',state,'status_code',status_code,'result',left(coalesce(result::text,'null'),12000)) FROM (SELECT id,service_id,operation,body,state,status_code,result,created FROM service_calls WHERE task_id=$1 AND user_id=lumen_uid() ORDER BY created DESC,id DESC LIMIT 7) c ORDER BY created,id")
        .bind(input.task).fetch_all(tx.connection()).await?;
    let pending = waiting(&mut tx, input.task).await?;
    live(&mut tx, input.task, input.generation).await?;
    tx.commit().await?;
    Ok(
        json!({"catalogue":catalogue,"pending":pending,"calls":calls.into_iter().map(|v| v.0).collect::<Vec<_>>()}),
    )
}
/// taskexec: the delegated service catalogue, earlier calls and pending approvals of a task.
pub(crate) async fn task_catalogue(
    db: &Database,
    task: Uuid,
    generation: i32,
) -> Result<Value, ApiError> {
    let input = Worker {
        purpose: "service-job".into(),
        operation: "catalogue".into(),
        task,
        generation,
        content_sha256: None,
    };
    catalogue(db, &input).await
}

pub(crate) async fn internal(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let denied = || ApiError(StatusCode::FORBIDDEN, "Ungültiger Dienstauftrag.");
    let mut values = request.headers().get_all("authorization").iter();
    let token = values
        .next()
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .ok_or_else(denied)?;
    if values.next().is_some() {
        return Err(denied());
    }
    let input: Input =
        serde_json::from_value(crate::service_config::ticket(token, 60)?).map_err(|_| denied())?;
    let proposing = match &input {
        Input::Mcp(input) => input.purpose == "service-job" && input.operation == "mcp-propose",
        Input::Worker(input) => {
            input.purpose == "service-job" && input.operation == "propose" && input.generation > 0
        }
    };
    let slot = if proposing {
        Some(crate::notes::work_slot().await?)
    } else {
        None
    };
    let body = tokio::time::timeout(
        std::time::Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), if proposing { 65536 } else { 1 }),
    )
    .await
    .map_err(|_| denied())?
    .map_err(|_| denied())?;
    if !proposing && !body.is_empty() {
        return Err(denied());
    }
    let proposal = if proposing {
        let expected = match &input {
            Input::Mcp(input) => &input.content_sha256,
            Input::Worker(input) => &input.content_sha256,
        };
        let digest: String = Sha256::digest(&body)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        if expected.as_deref() != Some(digest.as_str()) {
            return Err(denied());
        }
        Some(serde_json::from_slice::<Proposal>(&body).map_err(|_| denied())?)
    } else {
        None
    };
    let value = match input {
        Input::Worker(input)
            if input.purpose == "service-job"
                && input.operation == "catalogue"
                && input.generation > 0
                && input.content_sha256.is_none() =>
        {
            catalogue(&db, &input).await?
        }
        Input::Mcp(input)
            if input.purpose == "service-job"
                && input.operation == "mcp-catalogue"
                && input.content_sha256.is_none() =>
        {
            let mut call = db
                .reader_tool(
                    input.device,
                    "lumen_service_catalogue".into(),
                    json!({}),
                    false,
                )
                .await?;
            let values = crate::service_access::list_values(&mut call.request).await?;
            call.finish().await?;
            json!({"catalogue":values})
        }
        Input::Mcp(input) if input.purpose == "service-job" && input.operation == "mcp-propose" => {
            let proposal = proposal.ok_or_else(denied)?;
            crate::service_calls::propose_as(
                db,
                crate::service_calls::Caller::Mcp(input.device),
                proposal.service_id,
                proposal.call,
                slot.ok_or_else(denied)?,
            )
            .await?
        }
        Input::Worker(input)
            if input.purpose == "service-job"
                && input.operation == "propose"
                && input.generation > 0 =>
        {
            let proposal = proposal.ok_or_else(denied)?;
            crate::service_calls::propose_as(
                db,
                crate::service_calls::Caller::Worker(input.task, input.generation),
                proposal.service_id,
                proposal.call,
                slot.ok_or_else(denied)?,
            )
            .await?
        }
        _ => return Err(denied()),
    };
    Ok(Json(value))
}
