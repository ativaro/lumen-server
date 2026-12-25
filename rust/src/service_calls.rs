//! Fixed service operations share the task transport, reservation and completion receipts.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    service_access, service_config, service_decision,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

#[derive(Clone)]
pub(crate) enum Caller {
    Http(HeaderMap),
    Mcp(Uuid),
    Worker(Uuid, i32),
}
impl Caller {
    async fn begin(&self, db: &Database) -> Result<RequestTransaction, ApiError> {
        match self {
            Self::Http(headers) => service_access::begin(db, headers, &Method::POST).await,
            Self::Mcp(device) => Ok(db
                .reader_tool(*device, "lumen_service_catalogue".into(), json!({}), false)
                .await?
                .request),
            Self::Worker(task, generation) => {
                Ok(crate::service_jobs::current(db, *task, *generation)
                    .await?
                    .0)
            }
        }
    }
    async fn authorize(
        &self,
        db: &Database,
        tx: &mut RequestTransaction,
        call: &Value,
        state: &str,
    ) -> Result<Value, ApiError> {
        let Self::Worker(id, generation) = self else {
            return authorize(db, tx, call, state).await;
        };
        if call["task_id"] != json!(id)
            || call["task_generation"] != *generation
            || call["state"] != state
            || call["valid"] != true
        {
            return Err(changed());
        }
        let task = crate::service_jobs::bound(tx, *id, *generation).await?;
        let (row, cfg) = crate::service_jobs::configuration(
            tx,
            &task,
            call["service_id"]
                .as_str()
                .and_then(|v| v.parse().ok())
                .ok_or_else(invalid)?,
        )
        .await?;
        if row["revision"] != call["service_revision"] {
            return Err(changed());
        }
        if operation(&cfg, call)?["method"] != "GET" {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Eine Schreibaktion erlaubst du im Browser.",
            ));
        }
        crate::task_read::audience(
            tx,
            &crate::photo_publish::owner(call)?.sql(),
            &crate::photo_publish::owner(&task)?.sql(),
        )
        .await?;
        crate::service_jobs::live(tx, *id, *generation).await?;
        Ok(cfg)
    }
}

fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Anfrage ist abgelaufen, geändert oder bereits übernommen.",
    )
}
pub(crate) async fn owned(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    Ok(sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(c)||jsonb_build_object('valid',expires>clock_timestamp()) FROM service_calls c WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Dienstanfrage nicht gefunden."))?.0)
}
async fn read_receipt(
    db: &Database,
    tx: &mut RequestTransaction,
    call: &Value,
) -> Result<(), ApiError> {
    let Some(id) = call["task_id"].as_str() else {
        return Ok(());
    };
    if (tx.session.device.phone_like() || matches!(tx.session.device, Device::Paired(_)))
        && !tx.session.capabilities.iter().any(|value| value == "tasks")
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Auftragsinhalte sind für dieses Gerät nicht freigegeben.",
        ));
    }
    let task = id.parse::<Uuid>().map_err(|_| invalid())?;
    crate::task_read::result_area(tx, task, db.origin(), "tasks").await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() FOR SHARE",
    )
    .bind(task)
    .fetch_optional(tx.connection())
    .await?;
    let row = row
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden."))?
        .0;
    crate::task_control::original(db, tx, task, &row, db.origin(), false).await?;
    Ok(())
}
async fn visible_receipt(
    db: &Database,
    tx: &mut RequestTransaction,
    call: &Value,
) -> Result<bool, ApiError> {
    sqlx::query("SAVEPOINT service_receipt_visibility")
        .execute(tx.connection())
        .await?;
    let result = read_receipt(db, tx, call).await;
    if result.is_err() {
        sqlx::query("ROLLBACK TO SAVEPOINT service_receipt_visibility")
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("RELEASE SAVEPOINT service_receipt_visibility")
        .execute(tx.connection())
        .await?;
    match result {
        Ok(()) => Ok(true),
        Err(error)
            if matches!(
                error.0,
                StatusCode::UNAUTHORIZED
                    | StatusCode::FORBIDDEN
                    | StatusCode::NOT_FOUND
                    | StatusCode::CONFLICT
                    | StatusCode::UNPROCESSABLE_ENTITY
            ) =>
        {
            Ok(false)
        }
        Err(error) => Err(error),
    }
}
async fn authorize(
    db: &Database,
    tx: &mut RequestTransaction,
    call: &Value,
    state: &str,
) -> Result<Value, ApiError> {
    if let Some(task) = call["task_id"].as_str() {
        return service_decision::authorize(
            db,
            tx,
            task.parse().map_err(|_| invalid())?,
            call,
            state,
        )
        .await;
    }
    let (row, cfg) = service_access::owned(
        tx,
        call["service_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
    )
    .await?;
    if call["state"] != state
        || call["valid"] != true
        || row["revision"] != call["service_revision"]
    {
        return Err(changed());
    }
    if !service_access::unlocked(&row, &cfg)? {
        return Err(ApiError(
            StatusCode::LOCKED,
            "Dienstzugang gesperrt. Bitte in Einstellungen entsperren.",
        ));
    }
    service_config::approved(tx, cfg["origin"].as_str().ok_or_else(invalid)?).await?;
    Ok(cfg)
}
fn operation<'a>(cfg: &'a Value, call: &Value) -> Result<&'a Value, ApiError> {
    cfg["operations"]
        .as_array()
        .and_then(|ops| ops.iter().find(|op| op["id"] == call["operation"]))
        .ok_or(ApiError(
            StatusCode::BAD_REQUEST,
            "Operation nicht freigegeben.",
        ))
}

pub(crate) async fn execute(
    db: Database,
    caller: Caller,
    id: Uuid,
    read_only: bool,
) -> Result<Value, ApiError> {
    crate::telemetry::owned_request(async move {
        let mut tx = caller.begin(&db).await?;
        let initial = owned(&mut tx, id).await?;
        let cfg = caller.authorize(&db, &mut tx, &initial, "pending").await?;
        let read = operation(&cfg, &initial)?["method"] == "GET";
        if read_only && !read {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Eine Schreibaktion erlaubst du im Browser.",
            ));
        }
        let actor = tx.session.id;
        let task = initial["task_id"]
            .as_str()
            .map(str::parse::<Uuid>)
            .transpose()
            .map_err(|_| invalid())?;
        sqlx::query("UPDATE service_calls SET state='executing',started=now() WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        tx.commit().await?;
        let outcome = async {
            let mut tx = caller.begin(&db).await?;
            let current = owned(&mut tx, id).await?;
            let cfg = caller
                .authorize(&db, &mut tx, &current, "executing")
                .await?;
            sqlx::query("SET LOCAL idle_in_transaction_session_timeout='30s'")
                .execute(tx.connection())
                .await?;
            let result = service_decision::send(&cfg, &current).await;
            tx.commit().await?;
            result
        }
        .await;
        let (state, status, result) = match outcome {
            Ok((status, result)) => (
                if (200..300).contains(&status) {
                    "completed"
                } else if read {
                    "failed"
                } else {
                    "uncertain"
                },
                Some(i32::from(status)),
                result,
            ),
            Err(_) => (if read { "failed" } else { "uncertain" }, None, Value::Null),
        };
        let result = db
            .settle_service_call(actor, id, task, state, status, result)
            .await?;
        caller.begin(&db).await?.commit().await?;
        Ok(service_decision::public(result))
    })
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Call {
    id: Uuid,
    operation: String,
    #[serde(default)]
    body: serde_json::Map<String, Value>,
}
pub(crate) async fn propose(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        65536,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Call = serde_json::from_value(value).map_err(|_| invalid())?;
    Ok(Json(
        propose_as(db, Caller::Http(headers), id, body, _slot).await?,
    ))
}
pub(crate) async fn propose_as(
    db: Database,
    caller: Caller,
    id: Uuid,
    body: Call,
    slot: tokio::sync::SemaphorePermit<'static>,
) -> Result<Value, ApiError> {
    if body.operation.chars().count() > 60 {
        return Err(invalid());
    }
    if serde_json::to_vec(&body.body).map_err(|_| invalid())?.len() > 32000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Maximal 32 KB pro Dienstanfrage.",
        ));
    }
    let mut tx = caller.begin(&db).await?;
    let binding = if let Caller::Worker(task, generation) = &caller {
        Some((*task, *generation))
    } else {
        None
    };
    let task = if let Some((task, generation)) = binding {
        Some(crate::service_jobs::bound(&mut tx, task, generation).await?)
    } else {
        None
    };
    let (_, cfg) = if let Some(task) = &task {
        crate::service_jobs::configuration(&mut tx, task, id).await?
    } else {
        service_access::owned(&mut tx, id).await?
    };
    let op = operation(&cfg, &json!({"operation":body.operation}))?;
    let read = op["method"] == "GET";
    // The same for every run: where nobody watches, a change is not stored for sending but left to the
    // person to ask for (`tasks.watched`, written when the task was created). Nobody watches the access
    // of a paired computer either (`Database::reader_tool`).
    if task.as_ref().is_some_and(|task| task["watched"] != true) && !read {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "In einem Lauf, dem niemand zuschaut, ändert Lumen nichts an einem Dienst und sendet nichts. Schlage die Änderung der Person in deiner Meldung vor.",
        ));
    }
    if matches!(caller, Caller::Mcp(_)) {
        // Classify the registered operation, never a method supplied by the client.
        let tool = if read {
            "lumen_service_read"
        } else {
            "lumen_service_propose"
        };
        let watched = matches!(tx.session.device, Device::Mobile(_));
        crate::acts::offered(&mut tx, tool, watched, None).await?;
    }
    if read && !body.body.is_empty() {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Lesende Anfragen verwenden den festgelegten Pfad.",
        ));
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("service-call:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    let previous: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(c) FROM service_calls c WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(body.id)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(previous) = previous {
        if let Some((task, generation)) = binding {
            if previous.0["task_id"] != json!(task) || previous.0["task_generation"] != generation {
                return Err(changed());
            }
            crate::service_jobs::live(&mut tx, task, generation).await?;
        } else {
            read_receipt(&db, &mut tx, &previous.0).await?;
        }
        if previous.0["service_id"] != json!(id)
            || previous.0["operation"] != body.operation
            || previous.0["body"] != json!(body.body)
        {
            return Err(changed());
        }
        tx.commit().await?;
        return Ok(service_decision::public(previous.0));
    }
    if let Some((task, _)) = binding {
        let (count,pending):(i64,bool)=sqlx::query_as("SELECT count(*),coalesce(bool_or(state IN ('pending','executing')),false) FROM service_calls WHERE task_id=$1 AND user_id=lumen_uid()")
            .bind(task).fetch_one(tx.connection()).await?;
        if pending {
            return Err(changed());
        }
        if count >= 6 {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Das Limit von sechs Dienstanfragen wurde erreicht.",
            ));
        }
        if !read && sqlx::query_scalar::<_,bool>("SELECT EXISTS(SELECT 1 FROM service_calls WHERE task_id=$1 AND user_id=lumen_uid() AND service_id=$2 AND operation=$3 AND body=$4)")
            .bind(task).bind(id).bind(&body.operation).bind(SqlJson(&body.body)).fetch_one(tx.connection()).await? {
            return Err(ApiError(StatusCode::CONFLICT,"Diese Änderung wurde bereits vorgeschlagen. Prüfe den Dienst und erteile bei Bedarf einen neuen Auftrag."));
        }
    }
    let count:i64=sqlx::query_scalar("SELECT count(*) FROM service_calls WHERE user_id=lumen_uid() AND created>now()-interval '1 hour'").fetch_one(tx.connection()).await?;
    if count >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 100 Dienstanfragen pro Stunde.",
        ));
    }
    let proposal:SqlJson<Value>=sqlx::query_scalar("INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,task_id,task_generation) SELECT $1,id,user_id,data_owner,revision,$3,$4,$5,$6 FROM service_access WHERE id=$2 AND user_id=lumen_uid() AND NOT revoked ON CONFLICT DO NOTHING RETURNING to_jsonb(service_calls)")
        .bind(body.id).bind(id).bind(body.operation).bind(SqlJson(body.body)).bind(binding.map(|v|v.0)).bind(binding.map(|v|v.1)).fetch_optional(tx.connection()).await?.ok_or_else(changed)?;
    // A run waits for the answer to a request it made: the request stays open as long as the run
    // may wait. A request nobody waits for lasts what its column says, fifteen minutes.
    let proposal = if binding.is_some() {
        sqlx::query_scalar::<_, SqlJson<Value>>("UPDATE service_calls SET expires=now()+make_interval(days=>$2) WHERE id=$1 RETURNING to_jsonb(service_calls)")
            .bind(body.id).bind(RUN_WAITS_DAYS).fetch_one(tx.connection()).await?
    } else {
        proposal
    };
    if let Some((task, generation)) = binding {
        crate::service_jobs::live(&mut tx, task, generation).await?;
    }
    tx.commit().await?;
    drop(slot);
    if read {
        execute(db, caller, body.id, true).await
    } else {
        Ok(service_decision::public(proposal.0))
    }
}
/// How many days a request stays open that a run waits for the answer to.
pub(crate) const RUN_WAITS_DAYS: i32 = 7;
/// What a request says that nobody answered in that time, and what one says whose task ended first.
pub(crate) const UNANSWERED: &str = "keine Antwort innerhalb von sieben Tagen";
const ENDED: &str = "Auftrag beendet";

/// Requests that stayed `executing` for two minutes: the service may have been written to and the answer
/// was lost, so they count as unclear, which is never sent again.
const OVERDUE: &str = "WITH overdue AS (SELECT id FROM service_calls WHERE user_id=lumen_uid() AND state='executing' AND started<now()-interval '2 minutes' ORDER BY started LIMIT 100 FOR UPDATE SKIP LOCKED) UPDATE service_calls SET state='uncertain' FROM overdue WHERE service_calls.id=overdue.id RETURNING to_jsonb(service_calls)";

/// A request of a run that nobody answered in time counts as declined, and the task comes back as
/// after a No; a request whose task is over is declined with it. The clock calls this, for every
/// run alike. Returns how many requests it declined and how many it closed as unclear.
pub(crate) async fn lapse(db: &Database) -> Result<(usize, usize), ApiError> {
    let ended = overdue(db).await;
    // Held steps and the Mitteilungen of what waits: after what was due has ended, and also where that failed for one.
    crate::acts::tidy(db).await?;
    ended
}

async fn overdue(db: &Database) -> Result<(usize, usize), ApiError> {
    let mut tx = db.worker_transaction().await?;
    let due: Vec<(Uuid, Uuid, bool)> = sqlx::query_as("SELECT c.id,c.user_id,t.state IN ('cancelled','failed','interrupted','completed') FROM service_calls c JOIN tasks t ON t.id=c.task_id JOIN users u ON u.id=c.user_id WHERE u.active AND c.state='pending' AND (c.expires<clock_timestamp() OR t.state IN ('cancelled','failed','interrupted','completed')) ORDER BY c.expires,c.id LIMIT 100")
        .fetch_all(&mut *tx).await?;
    let stale: Vec<Uuid> = sqlx::query_scalar("SELECT DISTINCT c.user_id FROM service_calls c JOIN users u ON u.id=c.user_id WHERE u.active AND c.state='executing' AND c.started<now()-interval '2 minutes'")
        .fetch_all(&mut *tx).await?;
    // Apply the existing expiry rules to the plans a task waits for even when nobody opens the app.
    let plan_owners: Vec<Uuid> = sqlx::query_scalar("SELECT DISTINCT p.user_id FROM infrastructure_proposals p JOIN tasks t ON t.id=p.task_id JOIN users u ON u.id=p.user_id WHERE u.active AND t.state='waiting_approval' AND p.task_generation=t.generation AND (p.state='pending' AND p.expires<=clock_timestamp() OR p.state='executing')")
        .fetch_all(&mut *tx).await?;
    tx.commit().await?;
    let mut declined = crate::tool_approval::expire(db).await?;
    for owner in plan_owners {
        let mut tx = db.mcp_actor(owner).await?;
        crate::infrastructure_changes::expire(&mut tx).await?;
        tx.commit().await?;
    }
    for (id, user, ended) in due {
        let result = if ended {
            json!({"reason": ENDED})
        } else {
            json!({"expired": true, "reason": UNANSWERED})
        };
        let mut tx = db.mcp_actor(user).await?;
        let call: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE service_calls SET state='declined',result=$2 WHERE id=$1 AND state='pending' RETURNING to_jsonb(service_calls)")
            .bind(id).bind(SqlJson(result)).fetch_optional(tx.connection()).await?;
        if let Some(SqlJson(call)) = call {
            service_decision::resume(&mut tx, &call).await?;
            if let Some(task) = call["task_id"]
                .as_str()
                .and_then(|task| task.parse::<Uuid>().ok())
            {
                crate::drive_edit::event(
                    &mut tx,
                    &crate::photo_publish::owner(&call)?,
                    "task.changed",
                    json!({"id": task}),
                )
                .await?;
            }
            declined += 1;
        }
        tx.commit().await?;
    }
    // A request that stayed `executing` (the service was written to and settling failed, or the worker
    // died after sending) is closed as unclear and its task comes back, as the list of requests does.
    let mut unclear = 0;
    for user in stale {
        let mut tx = db.mcp_actor(user).await?;
        let overdue: Vec<SqlJson<Value>> = sqlx::query_scalar(OVERDUE)
            .fetch_all(tx.connection())
            .await?;
        for call in overdue {
            service_decision::resume(&mut tx, &call.0).await?;
            unclear += 1;
        }
        tx.commit().await?;
    }
    Ok((declined, unclear))
}

pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    Ok(Json(execute(db, Caller::Http(headers), id, false).await?))
}
pub(crate) async fn decline(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    decline_action(&db, &headers, id).await?;
    Ok(Json(json!({"ok":true})))
}
pub(crate) async fn decline_action(
    db: &Database,
    headers: &HeaderMap,
    id: Uuid,
) -> Result<(), ApiError> {
    let mut tx = service_access::begin(db, headers, &Method::POST).await?;
    let call = owned(&mut tx, id).await?;
    if let Some(task) = call["task_id"].as_str() {
        crate::task_read::result_area(
            &mut tx,
            task.parse().map_err(|_| invalid())?,
            db.origin(),
            "tasks",
        )
        .await?;
    }
    if call["state"] == "pending" {
        sqlx::query("UPDATE service_calls SET state='declined' WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        service_decision::resume(&mut tx, &call).await?;
    }
    tx.commit().await?;
    Ok(())
}
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = service_access::begin(&db, &headers, &Method::GET).await?;
    let expired: Vec<SqlJson<Value>> = sqlx::query_scalar(OVERDUE)
        .fetch_all(tx.connection())
        .await?;
    for call in expired {
        service_decision::resume(&mut tx, &call.0).await?;
    }
    let calls:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(c)||jsonb_build_object('title',s.title,'origin',s.origin) FROM service_calls c JOIN service_access s ON s.id=c.service_id WHERE c.user_id=lumen_uid() ORDER BY c.created DESC,c.id LIMIT 50")
        .fetch_all(tx.connection()).await?;
    let mut visibility = HashMap::new();
    let mut values = vec![];
    for SqlJson(call) in calls {
        let allowed = if let Some(task) = call["task_id"].as_str() {
            let task = task.parse::<Uuid>().map_err(|_| invalid())?;
            if let Some(allowed) = visibility.get(&task) {
                *allowed
            } else {
                let allowed = visible_receipt(&db, &mut tx, &call).await?;
                visibility.insert(task, allowed);
                allowed
            }
        } else {
            true
        };
        if allowed {
            values.push(service_decision::public(call));
        }
    }
    tx.commit().await?;
    Ok(Json(json!(values)))
}

#[cfg(test)]
mod lapse_tests {
    use super::*;

    #[test]
    fn a_request_a_run_waits_for_lasts_seven_days_and_says_so() {
        assert_eq!(RUN_WAITS_DAYS, 7);
        assert!(UNANSWERED.contains("sieben Tagen"));
    }
}
