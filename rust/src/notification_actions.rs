//! A reply and its notification acknowledgement commit with the same durable task.
use crate::{
    access::{Database, Device, Scope},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::StatusCode,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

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
        80 * 1024,
        Some(Scope::Area("notifications")),
        "notifications",
    )
    .await?;
    let mut body: Reply = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 || body.text.chars().count() > 16000 || body.text.contains('\0') {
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
