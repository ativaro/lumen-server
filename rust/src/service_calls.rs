//! Fixed service operations share the task transport, reservation and completion receipts.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    service_access, service_config, service_decision,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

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
    headers: HeaderMap,
    uri: Uri,
    id: Uuid,
    read_only: bool,
) -> Result<Value, ApiError> {
    crate::telemetry::owned_request(async move {
        let mut tx = service_access::begin(&db, &headers, &Method::POST, &uri).await?;
        let initial = owned(&mut tx, id).await?;
        let cfg = authorize(&db, &mut tx, &initial, "pending").await?;
        let read = operation(&cfg, &initial)?["method"] == "GET";
        if read_only && !read {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Schreibaktion benötigt deine Browserbestätigung.",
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
            let mut tx = service_access::begin(&db, &headers, &Method::POST, &uri).await?;
            let current = owned(&mut tx, id).await?;
            let cfg = authorize(&db, &mut tx, &current, "executing").await?;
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
        service_access::begin(&db, &headers, &Method::POST, &uri)
            .await?
            .commit()
            .await?;
        Ok(service_decision::public(result))
    })
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Call {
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
    let uri = request.uri().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        65536,
        Some(Scope::Area("services")),
        "services",
    )
    .await?;
    let body: Call = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.operation.chars().count() > 60 {
        return Err(invalid());
    }
    if serde_json::to_vec(&body.body).map_err(|_| invalid())?.len() > 32000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Maximal 32 KB pro Dienstanfrage.",
        ));
    }
    let mut tx = service_access::begin(&db, &headers, &Method::POST, &uri).await?;
    let (_, cfg) = service_access::owned(&mut tx, id).await?;
    let op = operation(&cfg, &json!({"operation":body.operation}))?;
    let read = op["method"] == "GET";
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
        if previous.0["service_id"] != json!(id)
            || previous.0["operation"] != body.operation
            || previous.0["body"] != json!(body.body)
        {
            return Err(changed());
        }
        tx.commit().await?;
        return Ok(Json(service_decision::public(previous.0)));
    }
    let count:i64=sqlx::query_scalar("SELECT count(*) FROM service_calls WHERE user_id=lumen_uid() AND created>now()-interval '1 hour'").fetch_one(tx.connection()).await?;
    if count >= 100 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Maximal 100 Dienstanfragen pro Stunde.",
        ));
    }
    let proposal:SqlJson<Value>=sqlx::query_scalar("INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body) SELECT $1,id,user_id,data_owner,revision,$3,$4 FROM service_access WHERE id=$2 AND user_id=lumen_uid() AND NOT revoked ON CONFLICT DO NOTHING RETURNING to_jsonb(service_calls)")
        .bind(body.id).bind(id).bind(body.operation).bind(SqlJson(body.body)).fetch_optional(tx.connection()).await?.ok_or_else(changed)?;
    tx.commit().await?;
    drop(_slot);
    if read {
        Ok(Json(execute(db, headers, uri, body.id, true).await?))
    } else {
        Ok(Json(service_decision::public(proposal.0)))
    }
}
pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    Ok(Json(execute(db, headers, uri, id, false).await?))
}
pub(crate) async fn decline(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    decline_action(&db, &headers, &uri, id).await?;
    Ok(Json(json!({"ok":true})))
}
pub(crate) async fn decline_action(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
    id: Uuid,
) -> Result<(), ApiError> {
    let mut tx = service_access::begin(db, headers, &Method::POST, uri).await?;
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
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = service_access::begin(&db, &headers, &Method::GET, &uri).await?;
    let expired:Vec<SqlJson<Value>>=sqlx::query_scalar("WITH overdue AS (SELECT id FROM service_calls WHERE user_id=lumen_uid() AND state='executing' AND started<now()-interval '2 minutes' ORDER BY started LIMIT 100 FOR UPDATE SKIP LOCKED) UPDATE service_calls SET state='uncertain' FROM overdue WHERE service_calls.id=overdue.id RETURNING to_jsonb(service_calls)")
        .fetch_all(tx.connection()).await?;
    for call in expired {
        service_decision::resume(&mut tx, &call.0).await?;
    }
    let calls:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(c)||jsonb_build_object('title',s.title,'origin',s.origin) FROM service_calls c JOIN service_access s ON s.id=c.service_id WHERE c.user_id=lumen_uid() ORDER BY c.created DESC,c.id LIMIT 50")
        .fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        calls
            .into_iter()
            .map(|row| service_decision::public(row.0))
            .collect::<Vec<_>>()
    )))
}
