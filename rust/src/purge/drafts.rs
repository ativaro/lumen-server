//! The trash of the mail drafts: the row stays, emptied (`purged`), so a late save or an offline copy finds its id
//! taken. Attachment rows go, their stored files are left to the collector. Only a discarded draft is touched: one
//! that waits to be sent or was sent is not in this bin. The account need not live: removing one discards its drafts.
use super::{
    CHANGED, Found, Wanted,
    contacts::{found, ids},
    inbox_tasks::forget_notices,
    receipts,
};
use crate::{access::RequestTransaction, api::ApiError};

pub const AREA: &str = "inbox";

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    let chosen = (!wanted.all).then(|| ids(wanted.ids.iter())).transpose()?;
    crate::inbox_metadata::lock(tx).await?;
    // Row rules: her own drafts only.
    let rows = sqlx::query_as(
        "SELECT id,coalesce(nullif(subject,''),recipients->>0,'—'),to_jsonb(d)::text FROM mail_drafts d
         WHERE state='declined' AND purged IS NULL AND ($1::uuid[] IS NULL OR id=ANY($1)) ORDER BY id FOR UPDATE",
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
    // Every file of it, also one taken out of the draft earlier.
    let files: Vec<(String, String)> = sqlx::query_as(
        "DELETE FROM inbox_draft_attachments WHERE draft_id=ANY($1) RETURNING target_id,object_key",
    )
    .bind(&ids)
    .fetch_all(tx.connection())
    .await?;
    let (targets, keys): (Vec<String>, Vec<String>) = files.into_iter().unzip();
    // The collector's table belongs to the server.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    sqlx::query(
        "INSERT INTO storage_gc(target_id,key) SELECT * FROM unnest($1::text[],$2::text[]) ON CONFLICT DO NOTHING",
    )
    .bind(targets)
    .bind(keys)
    .execute(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let gone = sqlx::query(
        "UPDATE mail_drafts SET recipients='[]',subject='—',body='',details='{}',detail='',purged=now()
         WHERE id=ANY($1) AND state='declined' AND purged IS NULL",
    )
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
