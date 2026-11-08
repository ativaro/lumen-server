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

async fn device(tx: &mut RequestTransaction, row: &Value) -> Result<bool, ApiError> {
    let Some(device) = crate::drive_edit::id(row, "approved_device")? else {
        return Ok(true);
    };
    let revision = row["approved_device_revision"]
        .as_i64()
        .map(i32::try_from)
        .transpose()
        .map_err(|_| invalid())?;
    sqlx::query("SAVEPOINT inbox_send_device")
        .execute(tx.connection())
        .await?;
    let result = sqlx::query_scalar::<_, i32>("SELECT lumen_inbox_analysis_device($1,$2)")
        .bind(device)
        .bind(revision)
        .fetch_one(tx.connection())
        .await;
    if result.is_err() {
        sqlx::query("ROLLBACK TO SAVEPOINT inbox_send_device")
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("RELEASE SAVEPOINT inbox_send_device")
        .execute(tx.connection())
        .await?;
    Ok(result.is_ok())
}
async fn target(tx: &mut RequestTransaction, account: &Value) -> Result<Value, ApiError> {
    let id = crate::drive_edit::id(account, "smtp_target")?.ok_or_else(invalid)?;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM mail_targets t WHERE id=$1 AND protocol='smtp' AND NOT revoked FOR SHARE").bind(id).fetch_optional(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    row.map(|v| v.0).ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Dieses Mailziel ist nicht freigegeben.",
    ))
}
async fn finish(
    tx: &mut RequestTransaction,
    id: Uuid,
    state: &str,
    detail: &str,
    revision: i32,
) -> Result<Value, ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("UPDATE mail_drafts SET state=$2,detail=$3,revision=CASE WHEN state IN ('queued','scheduled') AND $2='pending' THEN revision+1 ELSE revision END,approved_revision=CASE WHEN $2='pending' THEN NULL ELSE approved_revision END,scheduled_at=CASE WHEN $2='pending' THEN NULL ELSE scheduled_at END WHERE id=$1 AND revision=$4 AND state IN ('queued','scheduled','sending') RETURNING to_jsonb(mail_drafts)")
        .bind(id).bind(state).bind(detail).bind(revision).fetch_optional(tx.connection()).await?;
    let row = match row {
        Some(row) => row.0,
        None => inbox_drafts::record(tx, id, false).await?,
    };
    inbox_drafts::public(row, true)
}
async fn dispatch(db: &Database, actor: Uuid, id: Uuid, expected: i32) -> Result<Value, ApiError> {
    let mut tx = db.mcp_actor(actor).await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    let row = inbox_drafts::active(&mut tx, id).await?;
    if row["revision"] != expected
        || !matches!(row["state"].as_str(), Some("queued" | "scheduled"))
        || row["approved_revision"] != expected
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieser Entwurf wurde inzwischen geändert oder bereits freigegeben.",
        ));
    }
    let when = row["scheduled_at"]
        .as_str()
        .ok_or_else(invalid)?
        .replace(' ', "T")
        .parse::<jiff::Timestamp>()
        .map_err(|_| invalid())?;
    if when > jiff::Timestamp::now() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der geplante Versand ist noch nicht fällig.",
        ));
    }
    complete(&row)?;
    let account_id = crate::drive_edit::id(&row, "account_id")?.ok_or_else(invalid)?;
    let (account, _) = crate::mail_folders::account(&mut tx, account_id, false).await?;
    let approved = calendar(&mut tx, &row).await;
    if let Err(error) = approved {
        if !matches!(error.0.as_u16(), 403 | 404 | 409) {
            return Err(error);
        }
        let result = finish(
            &mut tx,
            id,
            "pending",
            "Termin oder Freigabe geändert. Einladung im Kalender neu vorbereiten.",
            expected,
        )
        .await?;
        tx.commit().await?;
        return Ok(result);
    }
    if row["account_revision"] != account["revision"] || !device(&mut tx, &row).await? {
        let result = finish(
            &mut tx,
            id,
            "pending",
            "Mailkonto oder Gerätefreigabe geändert. Versand bitte erneut prüfen.",
            expected,
        )
        .await?;
        tx.commit().await?;
        return Ok(result);
    }
    crate::inbox_attachments::selected(&mut tx, &row).await?;
    let destination = target(&mut tx, &account).await?;
    sqlx::query(
        "UPDATE mail_drafts SET state='sending',started=now(),revision=revision+1 WHERE id=$1",
    )
    .bind(id)
    .execute(tx.connection())
    .await?;
    tx.commit().await?;
    let delivery = async {
        let mut tx = db.mcp_actor(actor).await.map_err(ApiError::from)?;
        crate::inbox_metadata::lock(&mut tx).await?;
        let (current, cfg) = crate::mail_folders::account(&mut tx, account_id, false).await?;
        let live = inbox_drafts::record(&mut tx, id, false).await?;
        if current["revision"] != account["revision"]
            || live["revision"] != expected + 1
            || live["state"] != "sending"
            || target(&mut tx, &current).await? != destination
            || !device(&mut tx, &row).await?
        {
            return Err(crate::mail_smtp::DeliveryError::Refused(
                "Mailkonto oder Gerätefreigabe geändert. Versand bitte erneut prüfen.",
            ));
        }
        if calendar(&mut tx, &row).await.is_err() {
            return Err(crate::mail_smtp::DeliveryError::Refused(
                "Termin oder Freigabe geändert. Einladung im Kalender neu vorbereiten.",
            ));
        }
        let files = crate::inbox_attachments::files(&mut tx, &row).await?;
        let address = current["address"].as_str().ok_or_else(invalid)?;
        let message = crate::mail_outbound::prepare(&row, address, files)?;
        let provider = cfg["auth_provider"].as_str().unwrap_or("");
        let password = if provider.is_empty() {
            cfg["password"].as_str().ok_or_else(invalid)?.to_owned()
        } else {
            crate::mail_oauth::access_token(&mut tx, account_id, provider, &destination).await?
        };
        let username = cfg["username"].as_str().ok_or_else(invalid)?;
        let mut recipients = std::collections::BTreeSet::new();
        for list in [
            &row["recipients"],
            &row["details"]["cc"],
            &row["details"]["bcc"],
        ] {
            for value in list.as_array().map(Vec::as_slice).unwrap_or_default() {
                recipients.insert(value.as_str().ok_or_else(invalid)?.to_owned());
            }
        }
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout='610s'")
            .execute(tx.connection())
            .await
            .map_err(ApiError::from)?;
        let mut next = std::time::Instant::now();
        let progress = || {
            let due = std::time::Instant::now() >= next;
            if due {
                next = std::time::Instant::now() + std::time::Duration::from_secs(15);
            }
            async move {
                if due {
                    let mut beat = db.mcp_actor(actor).await?;
                    sqlx::query(
                        "UPDATE mail_drafts SET started=now() WHERE id=$1 AND state='sending'",
                    )
                    .bind(id)
                    .execute(beat.connection())
                    .await?;
                    beat.commit().await?;
                }
                Ok(())
            }
        };
        crate::mail_smtp::send(
            &destination,
            (username, &password, !provider.is_empty()),
            address,
            &recipients.into_iter().collect::<Vec<_>>(),
            message,
            progress,
        )
        .await?;
        let result = finish(&mut tx, id, "accepted", "", expected + 1).await?;
        tx.commit().await.map_err(ApiError::from)?;
        Ok::<_, crate::mail_smtp::DeliveryError>(result)
    }
    .await;
    match delivery {
        Ok(value) => Ok(value),
        Err(error) => {
            let (state, detail) = match error {
                crate::mail_smtp::DeliveryError::Refused(detail) => ("pending", detail),
                crate::mail_smtp::DeliveryError::Uncertain => (
                    "uncertain",
                    "Versand unklar. Im Postfach prüfen; kein automatischer erneuter Versand.",
                ),
            };
            let mut tx = db.mcp_actor(actor).await?;
            let result = finish(&mut tx, id, state, detail, expected + 1).await?;
            tx.commit().await?;
            Ok(result)
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Delivery {
    parent: i32,
    actor: Uuid,
    id: Uuid,
    revision: i32,
}
pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    use std::io::{Read, Write};
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut raw = Vec::new();
    std::io::stdin().take(8193).read_to_end(&mut raw)?;
    let result = async {
        if raw.len() > 8192 {
            return Err(invalid());
        }
        let request: Delivery = serde_json::from_slice(&raw).map_err(|_| invalid())?;
        if request.revision < 1
            || rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(request.parent)
        {
            return Err(invalid());
        }
        let db = Database::connect(
            &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
            &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
        )
        .await?;
        let result = dispatch(&db, request.actor, request.id, request.revision).await;
        db.close().await;
        result
    }
    .await;
    let result = match result {
        Ok(value) => serde_json::json!({"result":value}),
        Err(error) => serde_json::json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&result)?)?;
    Ok(())
}
