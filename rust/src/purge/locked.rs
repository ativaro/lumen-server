//! The protected bin of the locked folder. The server knows neither names nor previews: the page that has the folder
//! open names the entries itself. Locking a photo left its former rows pointing at the same sealed object, so they go
//! with it, or the object would stay for ever.
use super::{CHANGED, Entry, Found, Stays, Wanted, receipts};
use crate::{
    access::{Error, RequestTransaction},
    api::{ApiError, invalid},
};
use uuid::Uuid;

pub const AREA: &str = "photos";

fn ids<'a>(named: impl Iterator<Item = &'a String>) -> Result<Vec<Uuid>, ApiError> {
    named.map(|id| id.parse().map_err(|_| invalid())).collect()
}

/// The former rows of a sealed photo that something else still holds (019, 025, 132 do not cascade).
const HELD: &str = "SELECT a.id FROM photo_locked_assets a JOIN files s ON s.id=a.id
    JOIN files f ON f.storage_target=s.storage_target AND coalesce(f.storage_key,f.id::text)=coalesce(s.storage_key,s.id::text)
    WHERE a.id=ANY($1) AND a.user_id=lumen_uid() AND (EXISTS(SELECT 1 FROM desktop_actions x WHERE x.file_id=f.id)
      OR EXISTS(SELECT 1 FROM handoffs x WHERE x.artifact_id=f.id)
      OR EXISTS(SELECT 1 FROM compose_pdf_jobs x WHERE x.input_id=f.id OR x.output_id=f.id))";

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    // As every route of the folder: no phone.
    if tx.session.device.phone_like() {
        return Err(Error::Scope.into());
    }
    let chosen = (!wanted.all).then(|| ids(wanted.ids.iter())).transpose()?;
    let rows: Vec<(Uuid, String)> = sqlx::query_as(
        "SELECT id,jsonb_build_array(revision,created,lock_id)::text FROM photo_locked_assets
         WHERE trashed AND ($1::uuid[] IS NULL OR id=ANY($1)) ORDER BY id FOR UPDATE",
    )
    .bind(chosen)
    .fetch_all(tx.connection())
    .await?;
    let all: Vec<Uuid> = rows.iter().map(|r| r.0).collect();
    // Row rules hide some of those holders from her; only whether there is one is read.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let held: Vec<Uuid> = sqlx::query_scalar(HELD)
        .bind(&all)
        .fetch_all(tx.connection())
        .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let name = crate::english::say(crate::english::chosen(tx).await?, "Geschütztes Foto");
    let mut found = Found::default();
    for (id, stamp) in rows {
        if held.contains(&id) {
            found.stays.push(Stays {
                id: id.to_string(),
                name: name.to_string(),
                reason: "„{0}“ wird noch verwendet. Es bleibt im Papierkorb.",
            });
        } else {
            found.items.push(Entry {
                id: id.to_string(),
                name: name.to_string(),
                stamp,
            });
        }
    }
    Ok(found)
}

pub async fn remove(
    tx: &mut RequestTransaction,
    _kind: &str,
    found: &Found,
) -> Result<(), ApiError> {
    let assets = ids(found.items.iter().map(|e| &e.id))?;
    // The former rows may lie in a project she has since left; they are named by her own sealed object alone.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let (targets, keys): (Vec<String>, Vec<String>) = sqlx::query_as(
        "SELECT f.storage_target,coalesce(f.storage_key,f.id::text) FROM photo_locked_assets a JOIN files f ON f.id=a.id
         WHERE a.id=ANY($1) AND a.user_id=lumen_uid() AND a.trashed AND f.purpose='photo_locked'",
    )
    .bind(&assets)
    .fetch_all(tx.connection())
    .await?
    .into_iter()
    .unzip();
    let gone = sqlx::query(
        "DELETE FROM photo_locked_assets WHERE id=ANY($1) AND user_id=lumen_uid() AND trashed",
    )
    .bind(&assets)
    .execute(tx.connection())
    .await?
    .rows_affected();
    if gone != assets.len() as u64 || keys.len() != assets.len() {
        return Err(CHANGED);
    }
    let files: Vec<Uuid> = sqlx::query_scalar(
        "DELETE FROM files f WHERE f.purpose='photo_locked'
           AND (f.storage_target,coalesce(f.storage_key,f.id::text)) IN (SELECT * FROM unnest($1::text[],$2::text[]))
           AND NOT EXISTS(SELECT 1 FROM photo_locked_assets a WHERE a.id=f.id)
         RETURNING f.id",
    )
    .bind(&targets)
    .bind(&keys)
    .fetch_all(tx.connection())
    .await?;
    sqlx::query(
        "INSERT INTO storage_gc(target_id,key) SELECT * FROM unnest($1::text[],$2::text[]) ON CONFLICT DO NOTHING",
    )
    .bind(&targets)
    .bind(&keys)
    .execute(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    receipts::blank(tx, &files).await
}
