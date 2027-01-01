//! The trash of the Inbox tasks: the task and its edit receipts go, their stored texts are left to the collector, and
//! what was told about it is blanked.
use super::{
    CHANGED, Found, Wanted,
    contacts::{found, ids},
    receipts,
};
use crate::{access::RequestTransaction, api::ApiError};
use uuid::Uuid;

pub const AREA: &str = "inbox";

/// Her notices of these things say nothing any more, and those of `others` who share a calendar about its events.
/// `occurrence` narrows them to one time of a series.
pub(super) async fn forget_notices(
    tx: &mut RequestTransaction,
    others: &[Uuid],
    ids: &[Uuid],
    occurrence: Option<&str>,
) -> Result<(), ApiError> {
    let ids: Vec<String> = ids.iter().map(Uuid::to_string).collect();
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    sqlx::query(
        "UPDATE notifications SET title='—',body='',resolved=true,push_pending=false,updated=clock_timestamp()
         WHERE (origin->>'id'=ANY($1) OR origin->>'item_id'=ANY($1)) AND ($2::text IS NULL OR origin->>'occurrence'=$2)
           AND (user_id=lumen_uid() OR user_id=ANY($3) AND origin->>'kind'='calendar_event')",
    )
    .bind(ids)
    .bind(occurrence)
    .bind(others)
    .execute(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(())
}

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    let chosen = (!wanted.all).then(|| ids(wanted.ids.iter())).transpose()?;
    crate::inbox_metadata::lock(tx).await?;
    // Row rules: her own tasks only.
    let rows = sqlx::query_as(
        "SELECT id,title,to_jsonb(t)::text FROM inbox_tasks t
         WHERE trashed AND ($1::uuid[] IS NULL OR id=ANY($1)) ORDER BY id FOR UPDATE",
    )
    .bind(chosen)
    .fetch_all(tx.connection())
    .await?;
    Ok(found(rows))
}

pub async fn remove(
    tx: &mut RequestTransaction,
    _kind: &str,
    found: &Found,
) -> Result<(), ApiError> {
    let ids = ids(found.items.iter().map(|e| &e.id))?;
    // The collector's table belongs to the server. `find` has already held these ids to her own.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    sqlx::query(
        "INSERT INTO storage_gc(target_id,key) SELECT body_target,body_key FROM inbox_tasks WHERE id=ANY($1)
         UNION SELECT target_id,object_key FROM inbox_task_edits WHERE task_id=ANY($1)
         -- The text a task was first stored with outlives a later one Lumen wrote (`inbox_tasks::swap`).
         UNION SELECT target,'inbox-'||replace(id::text,'-','') FROM (
           SELECT id,body_target AS target FROM inbox_tasks WHERE id=ANY($1)
           UNION SELECT task_id,target_id FROM inbox_task_edits WHERE task_id=ANY($1)) first
         ON CONFLICT DO NOTHING",
    )
    .bind(&ids)
    .execute(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    sqlx::query("DELETE FROM inbox_task_edits WHERE task_id=ANY($1)")
        .bind(&ids)
        .execute(tx.connection())
        .await?;
    let gone = sqlx::query("DELETE FROM inbox_tasks WHERE id=ANY($1) AND trashed")
        .bind(&ids)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if gone != ids.len() as u64 {
        return Err(CHANGED);
    }
    forget_notices(tx, &[], &ids, None).await?;
    receipts::blank(tx, &ids).await
}
