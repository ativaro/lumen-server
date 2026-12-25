//! Refresh one due private calendar portion without keeping unused ranges alive.
use crate::{
    access::Database,
    account_sign_in,
    api::{ApiError, invalid},
    mail_folders::Principal,
    mail_oauth::Store,
};
use serde_json::Value;
use uuid::Uuid;

pub(crate) async fn enqueue(db: &Database) -> Result<bool, ApiError> {
    Ok(db.calendar_sync_candidate(None, &[]).await?.is_some())
}
/// One account's calendar list or one shown range. The caller holds the account's place (`crate::due_work`).
pub(crate) async fn portion(db: &Database, actor: Uuid, work: &Value) -> Result<bool, ApiError> {
    let id = crate::drive_edit::id(work, "id")?.ok_or_else(invalid)?;
    let principal = Principal::Sync(actor);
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
    if let Err(error) = result {
        crate::worker::log("sync.calendar_failed", &error.0.as_u16().to_string());
        let mut tx = db.mcp_actor(actor).await?;
        let account = crate::drive_edit::id(work, "account")?.ok_or_else(invalid)?;
        account_sign_in::failing(&mut tx, Store::Calendar, account).await?;
        let ended = account_sign_in::is_ended(&error).then_some(error.1);
        if work["kind"] == "account" {
            sqlx::query("UPDATE calendar_accounts SET checked_at=now(),connection_error=$3 WHERE id=$1 AND revision=$2 AND NOT revoked").bind(id).bind(work["revision"].as_i64().ok_or_else(invalid)? as i32).bind(ended.unwrap_or("Kalenderabgleich fehlgeschlagen. Kontoverbindung prüfen.")).execute(tx.connection()).await?;
        } else {
            let rows=sqlx::query("UPDATE calendar_external_ranges SET last_error=$6,refresh_after=now()+(SELECT least(greatest(now()-failing_since,interval '5 minutes'),interval '1 hour') FROM account_sign_ins WHERE account_id=$7 AND store='calendar') WHERE collection_id=$1 AND start_date=$2::text::date AND end_date=$3::text::date AND timezone=$4 AND account_revision=$5").bind(id).bind(work["start"].as_str().ok_or_else(invalid)?).bind(work["end"].as_str().ok_or_else(invalid)?).bind(work["timezone"].as_str().ok_or_else(invalid)?).bind(work["revision"].as_i64().ok_or_else(invalid)? as i32).bind(ended.unwrap_or("Kalenderabgleich fehlgeschlagen. Erneut abgleichen.")).bind(account).execute(tx.connection()).await?.rows_affected();
            if rows > 0 {
                sqlx::query("UPDATE calendar_external_collections SET content_revision=content_revision+1 WHERE id=$1").bind(id).execute(tx.connection()).await?;
            }
        }
        tx.commit().await?;
    }
    Ok(true)
}
