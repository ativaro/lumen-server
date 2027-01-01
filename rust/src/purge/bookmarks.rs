//! The trash of the bookmarks: the row goes, its logo with it.
use super::{CHANGED, Entry, Found, Wanted, receipts};
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
};
use uuid::Uuid;

pub const AREA: &str = "tasks";

pub(super) fn ids<'a>(named: impl Iterator<Item = &'a String>) -> Result<Vec<Uuid>, ApiError> {
    named.map(|id| id.parse().map_err(|_| invalid())).collect()
}

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    let chosen = (!wanted.all).then(|| ids(wanted.ids.iter())).transpose()?;
    // Row rules: her own bookmarks only.
    let rows: Vec<(Uuid, String, String)> = sqlx::query_as(
        "SELECT id,name,(to_jsonb(b)-'icon')::text FROM bookmarks b
         WHERE deleted IS NOT NULL AND ($1::uuid[] IS NULL OR id=ANY($1)) ORDER BY id FOR UPDATE",
    )
    .bind(chosen)
    .fetch_all(tx.connection())
    .await?;
    Ok(Found {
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
    })
}

pub async fn remove(
    tx: &mut RequestTransaction,
    _kind: &str,
    found: &Found,
) -> Result<(), ApiError> {
    let named = ids(found.items.iter().map(|e| &e.id))?;
    let gone = sqlx::query("DELETE FROM bookmarks WHERE id=ANY($1) AND deleted IS NOT NULL")
        .bind(&named)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if gone != found.items.len() as u64 {
        return Err(CHANGED);
    }
    receipts::blank(tx, &named).await
}
