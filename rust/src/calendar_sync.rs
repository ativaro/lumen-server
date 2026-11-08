//! Refresh one due private calendar portion without keeping unused ranges alive.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    mail_folders::Principal,
};
use uuid::Uuid;

pub(crate) async fn enqueue(db: &Database) -> Result<bool, ApiError> {
    Ok(db.calendar_sync_candidate(None).await?.is_some())
}
pub(crate) async fn process(db: &Database, account: Option<Uuid>) -> Result<bool, ApiError> {
    let Some(mut guard) = db.source_read_guard("calendar-worker", Uuid::nil()).await? else {
        return Ok(false);
    };
    sqlx::query("SET LOCAL idle_in_transaction_session_timeout='65s'")
        .execute(&mut *guard)
        .await?;
    let Some(work) = db.calendar_sync_candidate(account).await? else {
        return Ok(false);
    };
    let actor = crate::drive_edit::id(&work, "actor")?.ok_or_else(invalid)?;
    let id = crate::drive_edit::id(&work, "id")?.ok_or_else(invalid)?;
    let principal = Principal::Observation(actor, None);
    let result = if work["kind"] == "account" {
        crate::calendar_accounts::sync_in(db, principal, id).await
    } else {
        crate::calendar_view::read_mode(
            db,
            principal,
            id,
            crate::calendar_view::Window {
                start: work["start"].as_str().ok_or_else(invalid)?.into(),
                end: work["end"].as_str().ok_or_else(invalid)?.into(),
                timezone: work["timezone"].as_str().ok_or_else(invalid)?.into(),
                after: None,
                fresh: Some("true".into()),
            },
            true,
        )
        .await
    };
    if result.is_err() {
        let mut tx = db.mcp_actor(actor).await?;
        if work["kind"] == "account" {
            sqlx::query("UPDATE calendar_accounts SET checked_at=now(),connection_error='Kalenderabgleich fehlgeschlagen. Kontoverbindung prüfen.' WHERE id=$1 AND revision=$2 AND NOT revoked").bind(id).bind(work["revision"].as_i64().ok_or_else(invalid)? as i32).execute(tx.connection()).await?;
        } else {
            let rows=sqlx::query("UPDATE calendar_external_ranges SET last_error='Kalenderabgleich fehlgeschlagen. Erneut abgleichen.',refresh_after=now()+interval '5 minutes' WHERE collection_id=$1 AND start_date=$2::text::date AND end_date=$3::text::date AND timezone=$4 AND account_revision=$5").bind(id).bind(work["start"].as_str().ok_or_else(invalid)?).bind(work["end"].as_str().ok_or_else(invalid)?).bind(work["timezone"].as_str().ok_or_else(invalid)?).bind(work["revision"].as_i64().ok_or_else(invalid)? as i32).execute(tx.connection()).await?.rows_affected();
            if rows > 0 {
                sqlx::query("UPDATE calendar_external_collections SET content_revision=content_revision+1 WHERE id=$1").bind(id).execute(tx.connection()).await?;
            }
        }
        tx.commit().await?;
    }
    Ok(true)
}
