//! Person-approved tool effects. Preparing a call only records the immutable preview.
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Entscheidung ist abgelaufen oder der Auftrag hat sich geändert.",
);
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Maintenance {
    id: Uuid,
    operation: String,
    check_id: Option<Uuid>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Answer {
    allow: bool,
    fingerprint: Option<String>,
}

pub(crate) async fn prepare(
    call: &mut ToolCall,
    id: Uuid,
    handler: &str,
) -> Result<Value, ApiError> {
    let (task, generation) = call
        .run()
        .filter(|_| call.watched())
        .ok_or(crate::access::Error::Scope)?;
    let plan = match handler {
        "desktop_management" => {
            let args: Maintenance =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            crate::ops_tools::target(call, args.id)?;
            if let Some(check) = args.check_id {
                let known:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM assistant_tool_calls WHERE id=$1 AND task_id=$2 AND actor_id=lumen_uid() AND name='lumen_desktop_check' AND state='completed' AND arguments->>'operation'='update-check' AND arguments->>'id'=$3)")
                    .bind(check).bind(task).bind(args.id.to_string()).fetch_one(call.request.connection()).await?;
                if !known {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Zuerst das Update in diesem Auftrag auf diesem Rechner prüfen.",
                    ));
                }
            }
            let (plan, _) = crate::device_management::maintenance_plan(
                &mut call.request,
                args.id,
                &args.operation,
                args.check_id,
            )
            .await?;
            plan
        }
        _ => return Err(invalid()),
    };
    record(call, id, task, generation, plan).await
}

pub(crate) async fn record(
    call: &mut ToolCall,
    id: Uuid,
    task: Uuid,
    generation: i32,
    plan: Value,
) -> Result<Value, ApiError> {
    let count=sqlx::query("UPDATE assistant_tool_calls SET confirmation=$1,decision_state='pending',decision_generation=$2,decision_expires=clock_timestamp()+make_interval(days=>$3) WHERE id=$4 AND task_id=$5 AND actor_id=lumen_uid() AND state='started' AND confirmation IS NULL")
        .bind(SqlJson(&plan)).bind(generation).bind(crate::service_calls::RUN_WAITS_DAYS).bind(id).bind(task).execute(call.request.connection()).await?.rows_affected();
    if count != 1 {
        return Err(CHANGED);
    }
    Ok(json!({"state":"waiting_approval","request_id":id,"preview":plan["body"]}))
}

pub(crate) async fn pending(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<Vec<SqlJson<Value>>, ApiError> {
    Ok(sqlx::query_scalar("SELECT jsonb_build_object('kind','tool','id',c.id,'title',confirmation->>'title','body',confirmation->>'body','operation',confirmation->>'operation','device',confirmation->>'device','device_name',confirmation->>'name','owner_name',confirmation->>'owner_name','revision',confirmation->>'revision') FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE c.task_id=$1 AND c.actor_id=lumen_uid() AND decision_state='pending' AND c.confirmation->>'kind' IS DISTINCT FROM 'computer_effect' AND decision_expires>clock_timestamp() AND t.state='waiting_approval' AND t.generation=decision_generation ORDER BY c.created,c.id").bind(task).fetch_all(tx.connection()).await?)
}

pub(crate) async fn listing(
    State(db): State<Database>,
    Path(task): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    if uri.query() == Some("view=effects") {
        return crate::computer_effect::listing(&db, &headers, task, false).await;
    }
    let mut tx = crate::proposal_api::begin(&db, &headers, &Method::GET).await?;
    crate::task_read::result_area(&mut tx, task, db.origin(), "tasks").await?;
    let list = pending(&mut tx, task).await?;
    tx.commit().await?;
    Ok(Json(json!(
        list.into_iter().map(|x| x.0).collect::<Vec<_>>()
    )))
}

pub(crate) async fn reply(
    State(db): State<Database>,
    Path((task, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
    Json(answer): Json<Answer>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::task_approvals::receiver(
        &db,
        &headers,
        &Method::POST,
        uri.path().starts_with("/bridge/"),
    )
    .await?;
    crate::task_read::result_area(&mut tx, task, db.origin(), "tasks").await?;
    // A paired desktop locks its own row for each of its requests and then reads her tasks, or answers this very
    // request. A yes that goes to a desktop takes that row before the request and the task, in the same order, or
    // the two wait for each other. The recorded preview that names the desktop never changes.
    if answer.allow {
        let target: Option<Option<Uuid>> = sqlx::query_scalar("SELECT (confirmation->>'device')::uuid FROM assistant_tool_calls WHERE id=$1 AND task_id=$2 AND actor_id=lumen_uid()")
            .bind(id).bind(task).fetch_optional(tx.connection()).await?;
        if let Some(target) = target.flatten() {
            let user = tx.session.id;
            sqlx::query("SELECT id FROM devices WHERE id=$1 AND user_id=$2 FOR UPDATE")
                .bind(target)
                .bind(user)
                .execute(tx.registry().await?)
                .await?;
            tx.actor_role().await?;
        }
    }
    let (plan,generation,name):(SqlJson<Value>,i32,String)=sqlx::query_as("SELECT confirmation,decision_generation,name FROM assistant_tool_calls WHERE id=$1 AND task_id=$2 AND actor_id=lumen_uid() AND decision_state='pending' AND decision_expires>clock_timestamp() FOR UPDATE")
        .bind(id).bind(task).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?;
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND state='waiting_approval' AND watched AND generation=$2 FOR UPDATE")
        .bind(task).bind(generation).fetch_optional(tx.connection()).await?.ok_or(CHANGED)?;
    crate::task_control::original(&db, &mut tx, task, &row.0, db.origin(), true).await?;
    let outcome = if answer.allow {
        let source =
            crate::access::confirmation_authority(&mut tx, task, generation, &name).await?;
        match crate::tool_contract::get(&name)?["confirmation"].as_str() {
            Some("desktop_effect") => {
                let target =
                    serde_json::from_value(plan.0["device"].clone()).map_err(|_| invalid())?;
                crate::ops_tools::permitted_target(&source, target)?;
                crate::ops_tools::permitted_target(&tx.session, target)?;
                crate::computer_effect::queue(
                    &mut tx,
                    task,
                    id,
                    target,
                    answer.fingerprint.as_deref(),
                )
                .await?
            }
            Some("desktop_management") => {
                let target =
                    serde_json::from_value(plan.0["device"].clone()).map_err(|_| invalid())?;
                crate::ops_tools::permitted_target(&source, target)?;
                crate::ops_tools::permitted_target(&tx.session, target)?;
                queue_maintenance(&mut tx, id, &plan.0).await?
            }
            _ => return Err(invalid()),
        }
    } else {
        "declined"
    };
    let stored = sqlx::query(
        "UPDATE assistant_tool_calls SET decision_state=$2 WHERE id=$1 AND actor_id=lumen_uid() AND decision_expires>clock_timestamp()",
    )
    .bind(id)
    .bind(outcome)
    .execute(tx.connection())
    .await?;
    if stored.rows_affected() != 1 {
        return Err(CHANGED);
    }
    crate::service_decision::resume(
        &mut tx,
        &json!({"task_id":task,"task_generation":generation}),
    )
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"state":outcome})))
}

async fn queue_maintenance(
    tx: &mut RequestTransaction,
    id: Uuid,
    plan: &Value,
) -> Result<&'static str, ApiError> {
    let device = serde_json::from_value(plan["device"].clone()).map_err(|_| invalid())?;
    let check = serde_json::from_value(plan["check_id"].clone()).map_err(|_| invalid())?;
    let op = plan["operation"].as_str().ok_or_else(invalid)?;
    let fresh = crate::device_management::maintenance_plan(tx, device, op, check).await;
    tx.actor_role().await?;
    match fresh {
        Ok((current, _)) if current != *plan => Ok("changed"),
        Err(ApiError(StatusCode::CONFLICT | StatusCode::FORBIDDEN | StatusCode::NOT_FOUND, _)) => {
            Ok("changed")
        }
        Err(e) => Err(e),
        Ok((_, false)) => Ok("unreachable"),
        Ok((_, true)) => {
            crate::device_management::manage_as(tx,&json!({"request_id":id,"devices":[device],"operation":op,"revision":plan["revision"]})).await?;
            sqlx::query("UPDATE desktop_actions SET management=management || '{\"task_approval\":true}'::jsonb,expires=LEAST(expires,clock_timestamp()+interval '90 seconds') WHERE requested_by=$1 AND device_id=$2 AND management->>'request_id'=$3 AND state='pending'")
                .bind(tx.session.id).bind(device).bind(id.to_string()).execute(tx.registry().await?).await?;
            tx.actor_role().await?;
            Ok("queued")
        }
    }
}

pub(crate) async fn expire(db: &Database) -> Result<usize, ApiError> {
    let mut worker = db.worker_transaction().await?;
    let due:Vec<(Uuid,Uuid)>=sqlx::query_as("SELECT c.id,c.actor_id FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE decision_state='pending' AND (decision_expires<=clock_timestamp() OR t.state IN ('completed','failed','cancelled','interrupted')) ORDER BY decision_expires,c.id LIMIT 100").fetch_all(&mut *worker).await?;
    worker.commit().await?;
    let mut count = 0;
    for (id, actor) in due {
        let mut tx = db.mcp_actor(actor).await?;
        let closed:Option<(Uuid,i32)>=sqlx::query_as("UPDATE assistant_tool_calls c SET decision_state='expired' FROM tasks t WHERE c.id=$1 AND t.id=c.task_id AND c.actor_id=lumen_uid() AND c.decision_state='pending' AND (c.decision_expires<=clock_timestamp() OR t.state IN ('completed','failed','cancelled','interrupted')) RETURNING c.task_id,c.decision_generation")
            .bind(id).fetch_optional(tx.connection()).await?;
        if let Some((task, generation)) = closed {
            crate::service_decision::resume(
                &mut tx,
                &json!({"task_id":task,"task_generation":generation}),
            )
            .await?;
            count += 1;
        }
        tx.commit().await?;
    }
    Ok(count)
}
