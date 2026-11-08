//! Explicit task and paired-device publication share the normal delivery queue.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    notification_delivery::{self, Mode, Notice},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Send {
    kind: String,
    title: String,
    body: String,
    idempotency_key: Option<Uuid>,
    task_id: Option<Uuid>,
}
pub(crate) async fn send(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    let args: Send = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let task = call.task_id();
    if !matches!(
        args.kind.as_str(),
        "result" | "question" | "suggestion" | "problem"
    ) || task.is_some()
        && (args.idempotency_key.is_some()
            || args.task_id.is_some()
            || args.title.chars().count() > 200)
    {
        return Err(invalid());
    }
    let (key, linked) = if let Some(task) = task {
        (format!("task-message:{task}"), Some(task))
    } else {
        if let Some(task) = args.task_id {
            crate::task_api::result(
                &mut call.request,
                task,
                db.origin(),
                crate::task_read::Columns::List,
            )
            .await?;
        }
        (
            format!("message:{}", args.idempotency_key.ok_or_else(invalid)?),
            args.task_id,
        )
    };
    let prefs = notification_delivery::settings(&mut call.request).await?;
    let id = notification_delivery::publish(
        &mut call.request,
        Notice {
            task_id: linked,
            title: &args.title,
            body: &args.body,
            kind: &args.kind,
            key: &key,
            origin: linked.map_or_else(|| json!({}), |id| json!({"kind":"task","id":id})),
            attention: matches!(args.kind.as_str(), "question" | "problem"),
            visible: jiff::Timestamp::now(),
        },
        &prefs,
    )
    .await?;
    let row: Json<Value> = sqlx::query_scalar(
        "SELECT to_jsonb(n) FROM notifications n WHERE id=$1 AND user_id=lumen_uid()",
    )
    .bind(id)
    .fetch_one(call.request.connection())
    .await?;
    let mut result = crate::notifications::public(row);
    if task.is_some() {
        let devices: i64 =
            sqlx::query_scalar("SELECT count(*) FROM lumen_mobile_notification_recipients()")
                .fetch_one(call.request.connection())
                .await?;
        result["eligible_mobile_devices"] = json!(devices);
        result["delivery_mode"] =
            serde_json::to_value(prefs.modes.get(&args.kind).copied().unwrap_or(Mode::Inbox))
                .map_err(|_| invalid())?;
    }
    Ok(result)
}
