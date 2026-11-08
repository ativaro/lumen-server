//! A displayed draft revision is approved explicitly before asynchronous delivery.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    inbox_drafts,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) fn complete(row: &Value) -> Result<(), ApiError> {
    if row["details"]["recipients_valid"] == false
        || row["recipients"].as_array().is_none_or(Vec::is_empty)
        || row["subject"].as_str().is_none_or(|v| v.trim().is_empty())
        || row["body"].as_str().is_none_or(|v| v.trim().is_empty())
            && row["details"]["forwarded"]
                .as_object()
                .is_none_or(|v| v.is_empty())
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Empfänger, Betreff und Nachricht vor dem Senden ergänzen.",
        ));
    }
    Ok(())
}

pub(crate) async fn calendar(tx: &mut RequestTransaction, row: &Value) -> Result<(), ApiError> {
    let Some(reference) = row["details"]["calendar"]
        .as_object()
        .filter(|v| !v.is_empty())
    else {
        return Ok(());
    };
    let reference = Value::Object(reference.clone());
    let calendar = crate::drive_edit::id(&reference, "calendar")?.ok_or_else(invalid)?;
    let event = crate::drive_edit::id(&reference, "event")?.ok_or_else(invalid)?;
    crate::calendar_read::guard(tx, calendar).await?;
    let allowed:bool=sqlx::query_scalar("SELECT owner_id=lumen_uid() OR lumen_calendar_role(id)='editor' FROM inbox_calendars WHERE id=$1").bind(calendar).fetch_one(tx.connection()).await?;
    if !allowed {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Kalender ist nur zum Ansehen freigegeben.",
        ));
    }
    let current: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(e) FROM inbox_calendar_events e WHERE id=$1 AND calendar_id=$2 FOR SHARE",
    )
    .bind(event)
    .bind(calendar)
    .fetch_optional(tx.connection())
    .await?;
    if current.is_none_or(|v| {
        v.0["creator_id"] != tx.session.id.to_string()
            || v.0["revision"] != reference["revision"]
            || v.0["payload"]["_trashed"] == true && reference["method"] != "CANCEL"
    }) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Termin oder Kalenderfreigabe geändert. Einladung bitte neu vorbereiten.",
        ));
    }
    if row["details"]["attachments"]
        .as_array()
        .is_none_or(|v| !v.iter().any(|a| a["id"] == reference["attachment"]))
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Kalenderanhang fehlt. Einladung bitte neu vorbereiten.",
        ));
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Approval {
    revision: i32,
    send_at: Option<String>,
}

pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<Approval>,
) -> Result<Json<Value>, ApiError> {
    if body.revision < 1 {
        return Err(invalid());
    }
    let now = jiff::Timestamp::now();
    let when = match body.send_at.as_deref() {
        Some(value) => value.parse::<jiff::Timestamp>().map_err(|_| invalid())?,
        None => now
            .checked_add(std::time::Duration::from_secs(8))
            .map_err(|_| invalid())?,
    };
    let delay = when.as_nanosecond() - now.as_nanosecond();
    if body.send_at.is_some()
        && !(5_000_000_000..=366_i128 * 86400 * 1_000_000_000).contains(&delay)
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Versandzeit muss in der Zukunft und innerhalb eines Jahres liegen.",
        ));
    }
    let mut tx = inbox_drafts::begin(&db, &headers, &Method::POST, &uri).await?;
    let row = inbox_drafts::active(&mut tx, id).await?;
    if row["revision"] != body.revision || row["state"] != "pending" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Entwurf inzwischen geändert oder bereits freigegeben.",
        ));
    }
    let expires = row["expires"]
        .as_str()
        .ok_or_else(invalid)?
        .replace(' ', "T")
        .parse::<jiff::Timestamp>()
        .map_err(|_| invalid())?;
    if expires <= now {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Entwurf abgelaufen. Zum erneuten Prüfen bearbeiten und speichern.",
        ));
    }
    complete(&row)?;
    crate::inbox_attachments::selected(&mut tx, &row).await?;
    calendar(&mut tx, &row).await?;
    let account = crate::drive_edit::id(&row, "account_id")?.ok_or_else(invalid)?;
    let (account, _) = crate::mail_folders::account(&mut tx, account, false).await?;
    let revision =
        i32::try_from(account["revision"].as_i64().ok_or_else(invalid)?).map_err(|_| invalid())?;
    let device = crate::task_read::device(&tx);
    let device_revision: Option<i32> = if let Some(device) = device {
        Some(
            sqlx::query_scalar("SELECT lumen_inbox_analysis_device($1,NULL)")
                .bind(device)
                .fetch_one(tx.connection())
                .await?,
        )
    } else {
        None
    };
    let result:SqlJson<Value>=sqlx::query_scalar("UPDATE mail_drafts SET state=$2,scheduled_at=$3::text::timestamptz,revision=revision+1,approved_revision=revision+1,account_revision=$4,approved_device=$5,approved_device_revision=$6 WHERE id=$1 RETURNING to_jsonb(mail_drafts)")
        .bind(id).bind(if body.send_at.is_some(){"scheduled"}else{"queued"}).bind(when.to_string()).bind(revision).bind(device).bind(device_revision).fetch_one(tx.connection()).await?;
    let value = inbox_drafts::public(result.0, true)?;
    tx.commit().await?;
    Ok(Json(value))
}
