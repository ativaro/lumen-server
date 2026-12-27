//! A reply and its notification acknowledgement commit with the same durable task.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use futures_util::{FutureExt, TryFutureExt};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

fn capability(tx: &crate::access::RequestTransaction, area: &str) -> Result<(), ApiError> {
    if !matches!(tx.session.device, Device::Browser | Device::Worker)
        && !tx.session.capabilities.iter().any(|v| v == area)
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Funktion ist für das Gerät nicht freigegeben.",
        ));
    }
    Ok(())
}
async fn review(
    db: &Database,
    tx: &mut crate::access::RequestTransaction,
    id: i64,
) -> Result<(Value, Value, Value), ApiError> {
    let row = crate::notifications::owned(tx, id, false).await?;
    if !matches!(row["kind"].as_str(), Some("decision" | "problem"))
        || row["origin"]["kind"] != "service_call"
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Meldung enthält keine Dienstfreigabe.",
        ));
    }
    capability(tx, "services")?;
    let call_id = row["origin"]["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let call = crate::service_calls::owned(tx, call_id).await?;
    let task = call["task_id"]
        .as_str()
        .map(str::parse::<Uuid>)
        .transpose()
        .map_err(|_| invalid())?;
    if let Some(task) = task {
        capability(tx, "tasks")?;
        crate::task_read::result_area(tx, task, db.origin(), "tasks").await?;
        let original: SqlJson<Value> = sqlx::query_scalar(
            "SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() FOR SHARE",
        )
        .bind(task)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden."))?;
        crate::task_control::original(db, tx, task, &original.0, db.origin(), false).await?;
    }
    let (service, cfg) = crate::service_access::owned(
        tx,
        call["service_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
    )
    .await?;
    let op = cfg["operations"]
        .as_array()
        .and_then(|v| v.iter().find(|v| v["id"] == call["operation"]));
    let current = service["revision"] == call["service_revision"] && op.is_some();
    let unlocked = crate::service_access::unlocked(&service, &cfg)?;
    let origins = crate::service_config::allowed(tx).await?;
    let can_approve = call["state"] == "pending"
        && call["valid"] == true
        && current
        && unlocked
        && origins.contains(service["origin"].as_str().ok_or_else(invalid)?);
    if can_approve && let Some(task) = task {
        crate::service_decision::authorize(db, tx, task, &call, "pending").await?;
    }
    let body = if current {
        crate::service_decision::clean(
            call["body"].clone(),
            &crate::service_decision::secrets(&cfg)?,
        )
    } else {
        json!({})
    };
    let detail = json!({"id":call["id"],"title":service["title"],"origin":service["origin"],"state":call["state"],
        "method":if current{op.map(|v|v["method"].clone()).unwrap_or_default()}else{json!("")},
        "path":if current{op.map(|v|v["path"].clone()).unwrap_or_default()}else{json!("")},
        "body_text":serde_json::to_string_pretty(&body).map_err(|_|invalid())?,"body":body,"expires":call["expires"],"can_approve":can_approve,"unlocked":unlocked,"current":current});
    Ok((row, call, detail))
}
pub(crate) async fn preview(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let id = crate::notifications::identity(&id)?;
    let mut tx = crate::notification_preferences::begin(&db, &headers, &Method::GET, &uri).await?;
    let (row, _, detail) = review(&db, &mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"revision":row["state_revision"],"call":detail}),
    ))
}

/// The viewer of a result notice and the run it shows, proven on a new transaction.
async fn reviewed(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
    id: i64,
) -> Result<(RequestTransaction, Value), ApiError> {
    let mut tx = crate::notification_preferences::begin(db, headers, &Method::GET, uri).await?;
    capability(&tx, "code")?;
    capability(&tx, "tasks")?;
    crate::code_library::authority(&mut tx).await?;
    let row = crate::notifications::owned(&mut tx, id, false).await?;
    if row["origin"]["kind"] != "code_run" {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Kein Durchlauf zugeordnet.",
        ));
    }
    let run_id = row["origin"]["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let run: SqlJson<Value> = sqlx::query_scalar(
        "SELECT to_jsonb(r) FROM code_block_runs r WHERE id=$1 AND owner_id=lumen_uid() FOR SHARE",
    )
    .bind(run_id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Durchlauf nicht mehr vorhanden.",
    ))?;
    crate::code_library::entry(
        &mut tx,
        run.0["entry_id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
    )
    .await?;
    Ok((tx, run.0))
}
pub(crate) async fn run_source(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let id = crate::notifications::identity(&id)?;
    let again = || {
        reviewed(&db, &headers, &uri, id)
            .map_ok(|(tx, _)| tx)
            .boxed()
    };
    let (tx, run) = reviewed(&db, &headers, &uri, id).await?;
    let (tx, checked) = crate::code_flow::public(&db, tx, &again, run).await?;
    if checked["value"]["redacted"] == true {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die Quellen dieses Ergebnisses sind nicht mehr freigegeben.",
        ));
    }
    let result = json!({"id":checked["id"],"entry_id":checked["entry_id"],"state":checked["state"],"updated":checked["updated"],"result":checked["value"]["text"].as_str().unwrap_or("")});
    tx.commit().await?;
    Ok(Json(result))
}
#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
enum Choice {
    Approve,
    Decline,
    Acknowledge,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Decision {
    revision: i64,
    choice: Choice,
}
pub(crate) async fn decide(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = crate::notifications::identity(&id)?;
    let method = request.method().clone();
    let uri = request.uri().clone();
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        8192,
        Some(Scope::Area("notifications")),
        "notifications",
    )
    .await?;
    let body: Decision = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 {
        return Err(invalid());
    }
    drop(slot);
    crate::telemetry::owned_request(async move {
        let mut tx=crate::notification_preferences::begin(&db,&headers,&method,&uri).await?;
        let (row,call,detail)=review(&db,&mut tx,id).await?;
        if call["state"]=="pending" && (row["state_revision"].as_i64()!=Some(body.revision) || body.choice==Choice::Acknowledge || body.choice==Choice::Approve && detail["can_approve"]!=true) {
                return Err(ApiError(StatusCode::CONFLICT,"Die Anfrage ist geändert, abgelaufen oder gesperrt. Bitte erneut prüfen."));
        }
        tx.commit().await?;
        let call_id=call["id"].as_str().and_then(|v|v.parse().ok()).ok_or_else(invalid)?;
        if call["state"]=="pending" {
            if body.choice==Choice::Approve {
                crate::service_calls::execute(db.clone(),crate::service_calls::Caller::Http(headers.clone()),call_id,false).await?;
            } else {
                crate::service_calls::decline_action(&db,&headers,call_id).await?;
            }
        }
        let mut tx=crate::notification_preferences::begin(&db,&headers,&method,&uri).await?;
        let current=crate::service_calls::owned(&mut tx,call_id).await?;
        let finished=matches!(current["state"].as_str(),Some("completed"|"declined"));
        let updated:Option<SqlJson<Value>>=sqlx::query_scalar("UPDATE notifications SET resolved=$2,read=true,kind=$3 WHERE id=$1 AND user_id=lumen_uid() AND origin=$4 RETURNING to_jsonb(notifications)")
            .bind(id).bind(finished).bind(if finished{"decision"}else{"problem"}).bind(SqlJson(&row["origin"])).fetch_optional(tx.connection()).await?;
        let updated=match updated {Some(row)=>row,None=>SqlJson(crate::notifications::owned(&mut tx,id,false).await?)};
        tx.commit().await?;
        Ok(Json(json!({"state":current["state"],"notification":crate::notifications::public(updated)})))
    }).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reply {
    revision: i64,
    text: String,
    request_id: Uuid,
}

pub(crate) async fn reply(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = crate::notifications::identity(&id)?;
    let method = request.method().clone();
    let uri = request.uri().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        crate::task_create::PROMPT_BODY,
        Some(Scope::Area("notifications")),
        "notifications",
    )
    .await?;
    let mut body: Reply = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 || body.text.contains('\0') {
        return Err(invalid());
    }
    body.text = body.text.trim().into();
    if body.text.is_empty() {
        return Err(invalid());
    }
    let mut tx = crate::notification_preferences::begin(&db, &headers, &method, &uri).await?;
    if !matches!(tx.session.device, Device::Browser | Device::Worker)
        && !tx.session.capabilities.iter().any(|v| v == "tasks")
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Aufgaben sind für dieses Gerät nicht freigegeben.",
        ));
    }
    // Follow the normal task writer order before taking parent/source read locks.
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("task-user:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    let row = crate::notifications::owned(&mut tx, id, true).await?;
    let key = format!("notification:{id}:reply:{}", body.request_id);
    let replay: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM tasks WHERE actor_id=lumen_uid() AND idempotency_key=$1)",
    )
    .bind(&key)
    .fetch_one(tx.connection())
    .await?;
    if row["kind"] != "question"
        || ((row["resolved"] == true || row["state_revision"].as_i64() != Some(body.revision))
            && !replay)
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Rückfrage wurde inzwischen geändert oder beantwortet. Bitte neu laden.",
        ));
    }
    let mut owner = Owner(tx.session.id, None);
    if let Some(task) = row["task_id"].as_str().and_then(|v| v.parse::<Uuid>().ok()) {
        let source=sqlx::query("SELECT kind,(data_owner).user_id AS owner,(data_owner).project_id AS project FROM tasks WHERE id=$1")
            .bind(task).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Auftrag nicht gefunden."))?;
        if source.try_get::<&str, _>("kind")? == "assistant" {
            owner = Owner::row(&source)?;
        }
    }
    crate::task_create::lock_submission(&mut tx, &owner).await?;
    let context = crate::notifications::context_value(&db, &mut tx, id).await?;
    let parent = context["parent_id"]
        .as_str()
        .map(str::parse::<Uuid>)
        .transpose()
        .map_err(|_| invalid())?;
    // Outside the conversation of its run the server writes the text around her answer: only the answer is hers.
    let answer = (parent.is_none() && !replay).then(|| body.text.clone());
    let prompt = if parent.is_some() {
        body.text
    } else {
        format!(
            "{}\n\nMeine Antwort:\n{}",
            context["prompt"].as_str().ok_or_else(invalid)?,
            body.text
        )
    };
    let task =
        crate::task_create::notification_reply(&mut tx, parent, prompt, key, db.origin()).await?;
    if let Some(answer) = answer {
        crate::outflow::stated(&mut tx, task, json!({"words":answer})).await?;
    }
    let updated:SqlJson<Value>=sqlx::query_scalar("UPDATE notifications SET resolved=true,read=true WHERE id=$1 AND user_id=lumen_uid() RETURNING to_jsonb(notifications)")
        .bind(id).fetch_one(tx.connection()).await?;
    let result =
        crate::task_api::result(&mut tx, task, db.origin(), crate::task_read::Columns::Full)
            .await?;
    tx.commit().await?;
    Ok(Json(
        json!({"task":result,"notification":crate::notifications::public(updated)}),
    ))
}
