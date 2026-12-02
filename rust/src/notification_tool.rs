//! Explicit task and paired-device publication share the normal delivery queue.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    notification_delivery::{self, Notice},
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
    // A run nobody watches speaks on its own, and so does a program on a paired computer: its notice is
    // proactive, so the person's choice for those holds, and it waits for her quiet time. One she
    // watches answers her at once.
    let now = jiff::Timestamp::now();
    let alone = !call.watched();
    let visible = if alone {
        notification_delivery::after_quiet(&mut call.request, now)
            .await?
            .unwrap_or(now)
    } else {
        now
    };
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
            proactive: alone,
            visible,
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
        // What was stored is what happens: the rule that held for this notice, also the one a notice nobody asked for
        // takes from the switch "also to the phone" (`notification_delivery::schedule`).
        result["delivery_mode"] = result["push_mode"].clone();
    }
    Ok(result)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Page {
    #[serde(default)]
    after: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reminder {
    title: String,
    due: String,
    idempotency_key: Option<Uuid>,
}
pub(crate) async fn execute(
    db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    match call.name.as_str() {
        "lumen_notification_send" => send(db, call).await,
        "lumen_notifications_list" => {
            let args: Page =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            crate::notifications::page_value(&mut call.request, args.after, true).await
        }
        "lumen_notification_state" => {
            crate::code_source::fields(
                &call.arguments,
                &[
                    "identity",
                    "revision",
                    "read",
                    "archived",
                    "resolved",
                    "snoozed_until",
                ],
            )?;
            let id = call.arguments["identity"].as_i64().ok_or_else(invalid)?;
            let revision = call.arguments["revision"].as_i64().ok_or_else(invalid)?;
            let mut value = json!({"revision":revision});
            for field in ["read", "archived", "resolved"] {
                if !call.arguments[field].is_null() {
                    value[field] = json!(call.arguments[field].as_bool().ok_or_else(invalid)?);
                }
            }
            if !call.arguments["snoozed_until"].is_null() {
                let due = call.arguments["snoozed_until"]
                    .as_str()
                    .filter(|s| s.len() <= 64)
                    .ok_or_else(invalid)?;
                value["snoozed_until"] = if due == "now" {
                    Value::Null
                } else {
                    json!(due)
                };
            }
            crate::notifications::change_value(&mut call.request, id, value).await
        }
        "lumen_notification_remind" => {
            let args: Reminder =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            let key = if let Some(task) = call.task_id() {
                if args.idempotency_key.is_some() || args.title.chars().count() > 200 {
                    return Err(invalid());
                }
                Uuid::new_v5(&task, operation.ok_or_else(invalid)?.to_string().as_bytes())
            } else {
                args.idempotency_key.ok_or_else(invalid)?
            };
            crate::notifications::remind_value(
                &mut call.request,
                json!({"title":args.title,"due":args.due,"idempotency_key":key}),
            )
            .await
        }
        _ => Err(invalid()),
    }
}
