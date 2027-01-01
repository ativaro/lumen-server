//! The trash of Audio Studio: the record goes with every saved version of its text, each a file of its own in app data.
//! The recording it was made from is a file of Drive and stays.
use super::{CHANGED, Entry, Found, Wanted, receipts};
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
};
use uuid::Uuid;

pub const AREA: &str = "media";

fn ids<'a>(named: impl Iterator<Item = &'a String>) -> Result<Vec<Uuid>, ApiError> {
    named.map(|id| id.parse().map_err(|_| invalid())).collect()
}

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    let chosen = (!wanted.all).then(|| ids(wanted.ids.iter())).transpose()?;
    // Row rules: her own records only. No task writes into a record, so none can still be running for one.
    let rows: Vec<(Uuid, String, String)> = sqlx::query_as(
        "SELECT id,title,to_jsonb(r)::text FROM audio_records r
         WHERE archived AND ($1::uuid[] IS NULL OR id=ANY($1)) ORDER BY id FOR UPDATE",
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
    let records = ids(found.items.iter().map(|e| &e.id))?;
    let gone: Vec<(Uuid, i32)> = sqlx::query_as(
        "DELETE FROM audio_records WHERE id=ANY($1) AND archived RETURNING id,revision",
    )
    .bind(&records)
    .fetch_all(tx.connection())
    .await?;
    if gone.len() != records.len() {
        return Err(CHANGED);
    }
    // A version's file is named by the record and its revision; the bin and back count revisions without a file.
    let versions: Vec<Uuid> = gone
        .iter()
        .flat_map(|(id, last)| {
            (1..=*last).map(|n| Uuid::new_v5(id, format!("audio-record:{n}").as_bytes()))
        })
        .collect();
    let (targets, keys): (Vec<String>, Vec<String>) = sqlx::query_as(
        "DELETE FROM files WHERE id=ANY($1) AND data_owner=ROW(lumen_uid(),NULL)::lumen_data_owner
           AND author_id=lumen_uid() AND purpose='context'
         RETURNING storage_target,coalesce(storage_key,id::text)",
    )
    .bind(&versions)
    .fetch_all(tx.connection())
    .await?
    .into_iter()
    .unzip();
    sqlx::query(
        "INSERT INTO storage_gc(target_id,key) SELECT * FROM unnest($1::text[],$2::text[]) ON CONFLICT DO NOTHING",
    )
    .bind(&targets)
    .bind(&keys)
    .execute(tx.connection())
    .await?;
    receipts::blank(tx, &records).await?;
    for (id, revision) in gone {
        crate::audio_records::changed(tx, id, &serde_json::json!(revision)).await?;
    }
    Ok(())
}
