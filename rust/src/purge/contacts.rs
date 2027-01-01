//! The trash of the contacts: the row goes. Recipient groups keep their own addresses and name no contact.
use super::{CHANGED, Entry, Found, Wanted, receipts};
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
};
use uuid::Uuid;

pub const AREA: &str = "inbox";

pub(super) fn ids<'a>(named: impl Iterator<Item = &'a String>) -> Result<Vec<Uuid>, ApiError> {
    named.map(|id| id.parse().map_err(|_| invalid())).collect()
}

/// `(id, name, stamp)` rows as the entries of a bin.
pub(super) fn found(rows: Vec<(Uuid, String, String)>) -> Found {
    Found {
        goes: 0,
        items: rows
            .into_iter()
            .map(|(id, name, stamp)| Entry {
                id: id.to_string(),
                name,
                stamp,
            })
            .collect(),
        stays: vec![],
    }
}

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    let chosen = (!wanted.all).then(|| ids(wanted.ids.iter())).transpose()?;
    // A save does not lock the row itself.
    crate::inbox_contacts::write_lock(tx).await?;
    // Row rules: her own contacts only.
    let rows = sqlx::query_as(
        "SELECT id,payload->>'name',revision::text||payload::text FROM inbox_contacts
         WHERE coalesce((payload->>'trashed')::boolean,false) AND ($1::uuid[] IS NULL OR id=ANY($1))
         ORDER BY id FOR UPDATE",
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
    let gone = sqlx::query(
        "DELETE FROM inbox_contacts WHERE id=ANY($1) AND coalesce((payload->>'trashed')::boolean,false)",
    )
    .bind(&ids)
    .execute(tx.connection())
    .await?
    .rows_affected();
    if gone != ids.len() as u64 {
        return Err(CHANGED);
    }
    receipts::blank(tx, &ids).await
}
