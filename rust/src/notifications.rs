//! Account-owned notifications retain durable ids and retry-safe reminder receipts.
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
};
use jiff::Timestamp;
use serde::Deserialize;
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) fn public(row: SqlJson<Value>) -> Value {
    let mut row = crate::drive::public_row(row);
    if let Some(fields) = row.as_object_mut() {
        for key in ["data_owner", "owner_user_id", "owner_project_id"] {
            fields.remove(key);
        }
    }
    row
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reminder {
    title: String,
    due: String,
    idempotency_key: Uuid,
}

pub(crate) async fn remind(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let uri = request.uri().clone();
    let bridge = uri.path().starts_with("/bridge/notifications");
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        8192,
        if bridge {
            None
        } else {
            Some(Scope::Area("notifications"))
        },
        "notifications",
    )
    .await?;
    let body: Reminder = serde_json::from_value(value).map_err(|_| invalid())?;
    let due: Timestamp = body.due.parse().map_err(|_| invalid())?;
    let now = Timestamp::now();
    if body.title.is_empty()
        || body.title.chars().count() > 300
        || body.title.contains('\0')
        || due <= now
        || now.duration_until(due) > jiff::SignedDuration::from_secs(366 * 86400)
    {
        return Err(invalid());
    }
    let mut tx = crate::notification_preferences::begin(&db, &headers, &method, &uri).await?;
    let user = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!(
            "notification-reminder:{user}:{}",
            body.idempotency_key
        ))
        .execute(tx.connection())
        .await?;
    let existing: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(n) FROM notifications n WHERE user_id=lumen_uid() AND reminder_key=$1",
    )
    .bind(body.idempotency_key)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(row) = existing {
        tx.commit().await?;
        return Ok(Json(public(row)));
    }
    let prefs = crate::notification_delivery::settings(&mut tx).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO notifications(user_id,data_owner,title,snoozed_until,reminder_key,kind) VALUES(lumen_uid(),$1::text::lumen_data_owner,$2,$3::text::timestamptz,$4,'reminder') RETURNING to_jsonb(notifications)")
        .bind(crate::file_upload::Owner(user,None).sql()).bind(body.title).bind(due.to_string())
        .bind(body.idempotency_key).fetch_one(tx.connection()).await?;
    let id = row.0["id"].as_i64().ok_or_else(invalid)?;
    crate::notification_delivery::schedule(&mut tx, id, "reminder", due, &prefs).await?;
    let row = sqlx::query_scalar("SELECT to_jsonb(n) FROM notifications n WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(public(row)))
}
