//! The existing worker owns the lease. A part is released only after its inventory and objects commit.
use super::{archive, check};
use crate::{
    access::{Database, Error, RequestTransaction},
    api::{ApiError, invalid},
    drive_upload, file_upload,
    photo_import_copy::{self, CHANGED, id},
    photo_publish,
};
use serde_json::{Value, json};
use sqlx::types::Json;
use std::collections::HashSet;
use uuid::Uuid;

pub(super) struct Delivery<'a> {
    pub db: &'a Database,
    pub task: &'a Value,
    pub import: Uuid,
    pub target: &'a str,
}
impl Delivery<'_> {
    pub async fn transaction(&self) -> Result<RequestTransaction, ApiError> {
        let (mut tx, _) = self
            .db
            .begin_photo_publication(
                id(self.task, "id")?,
                self.task["generation"].as_i64().ok_or_else(invalid)? as i32,
                None,
            )
            .await?;
        let (header, _) = photo_import_copy::manifest(&mut tx, self.task, true).await?;
        if header["abandoned"] == true || header["storage_target"] != self.target {
            return Err(CHANGED);
        }
        Ok(tx)
    }
    async fn save(&self, part: Uuid, mut batch: archive::Batch) -> Result<(), ApiError> {
        let mut tx = self.transaction().await?;
        let owner = photo_publish::owner(self.task)?;
        let mut staged = None;
        if let Some(file) = batch.file {
            let item = batch.rows.last_mut().ok_or(CHANGED)?;
            let known:bool=sqlx::query_scalar("SELECT EXISTS(SELECT FROM photo_import_items WHERE import_id=$1 AND sha256=$2 AND size=$3 AND (staged IS NOT NULL OR file_id IS NOT NULL))
                OR EXISTS(SELECT FROM files WHERE owner_user_id=$4 AND owner_project_id IS NOT DISTINCT FROM $5 AND size=$3 AND sha256=$2 AND current AND purpose='user'
                    AND mime=ANY($6) AND folder_id=ANY(ARRAY(SELECT lumen_photo_folders())))")
            .bind(self.import).bind(item["sha256"].as_str()).bind(item["size"].as_i64()).bind(owner.0).bind(owner.1).bind(crate::photo_catalog::mimes()).fetch_one(tx.connection()).await?;
            if !known {
                tx.upload_quota(
                    &owner,
                    item["size"].as_u64().ok_or(CHANGED)?,
                    file_upload::quota()?,
                )
                .await?;
                let key = Uuid::new_v4();
                photo_publish::store(self.db, &mut tx, self.target, key, &file, true).await?;
                item["staged"] = json!(key);
                staged = Some(key);
            }
        }
        sqlx::query("INSERT INTO photo_import_items(import_id,data_owner,part,ordinal,position,path,size,mime,stamp,role,facts,sha256,staged,state,error)
       SELECT $1,$2::text::lumen_data_owner,$3,ordinal,
       (SELECT coalesce(max(position),-1) FROM photo_import_items WHERE import_id=$1)+row_number() OVER(ORDER BY ordinal),
       path,size,mime,'{}',role,facts,sha256,staged,state,error
       FROM jsonb_to_recordset($4) x(ordinal bigint,path text,size bigint,mime text,role text,facts jsonb,sha256 text,staged uuid,state text,error text)")
        .bind(self.import).bind(owner.sql()).bind(part).bind(Json(batch.rows)).execute(tx.connection()).await?;
        if let Some(key) = staged {
            tx.retire_photo_marker(self.target, key, self.import)
                .await?;
        }
        tx.commit().await?;
        Ok(())
    }
    /// The entries an earlier copy of the same part brought. Read a second time, a picture or note would stand there
    /// twice, and neither could be told to belong to the other any more.
    async fn arrived(&self, part: Uuid, listing: &str) -> Result<HashSet<i64>, ApiError> {
        let mut tx = self.transaction().await?;
        // Known from here on: a copy read while this one waits for its next turn asks it too.
        sqlx::query("UPDATE photo_import_parts SET listing=$2 WHERE id=$1")
            .bind(part)
            .bind(listing)
            .execute(tx.connection())
            .await?;
        let entries: Vec<i64> = sqlx::query_scalar("SELECT i.ordinal FROM photo_import_parts a JOIN photo_import_items i ON i.part=a.id
            WHERE a.import_id=$1 AND a.listing=$2 AND a.id<>$3 AND i.state NOT IN ('failed','skipped')")
            .bind(self.import)
            .bind(listing)
            .bind(part)
            .fetch_all(tx.connection())
            .await?;
        tx.commit().await?;
        Ok(entries.into_iter().collect())
    }
    /// `true` when the photo place went to who waits for it before all parts were read.
    pub async fn read(&self) -> Result<bool, ApiError> {
        loop {
            let mut tx = self.transaction().await?;
            let Some(Json(part))=sqlx::query_scalar::<_,Json<Value>>("SELECT to_jsonb(p) FROM photo_import_parts p WHERE import_id=$1 AND NOT processed ORDER BY created,id LIMIT 1")
            .bind(self.import).fetch_optional(tx.connection()).await? else {return Ok(false)};
            let key = id(&part, "id")?;
            let size = part["size"].as_i64().ok_or(CHANGED)?;
            let after: i64 = sqlx::query_scalar(
                "SELECT coalesce(max(ordinal),-1) FROM photo_import_items WHERE part=$1",
            )
            .bind(key)
            .fetch_one(tx.connection())
            .await?;
            let damaged: Vec<(i64, String)> = sqlx::query_as("SELECT size,sha256 FROM photo_import_parts WHERE import_id=$1 AND error<>'' AND NOT replaced")
                .bind(self.import)
                .fetch_all(tx.connection())
                .await?;
            tx.commit().await?;
            let (sender, mut receive) = tokio::sync::mpsc::channel(1);
            let limit = file_upload::quota()?;
            // Held until the comparison with damaged copies is done too: the lease is renewed as long as this is open.
            let alive = sender.clone();
            let reader = tokio::task::spawn_blocking(move || {
                let file = drive_upload::open_source(key, size)?;
                let copy = file.try_clone().map_err(crate::file_write::io_error)?;
                let read = archive::read(
                    file,
                    part["stamp"].clone(),
                    part["name"].as_str().ok_or(CHANGED)?,
                    after,
                    limit,
                    sender,
                )?;
                read.map(|(listing, first)| {
                    let found = if listing.is_empty() {
                        Vec::new()
                    } else {
                        archive::begins(&copy, first, damaged, &alive)?
                    };
                    Ok::<_, ApiError>((listing, found))
                })
                .transpose()
            });
            let mut heartbeat = tokio::time::interval(std::time::Duration::from_secs(2));
            loop {
                tokio::select! {
                    batch=receive.recv()=>match batch{
                        Some(archive::Found::Listing(listing,answer))=>{
                            let _ = answer.send(self.arrived(key,&listing).await?);
                        }
                        Some(archive::Found::Entries(rows))=>{
                            self.save(key,rows).await?;
                            // What is saved is not read again: the next turn goes on behind it.
                            if super::awaited(self.db,self.task).await? {
                                drop(receive);
                                // Its send fails now and ends it.
                                let _ = reader.await;
                                return Ok(true);
                            }
                        }
                        None=>break,
                    },
                    _=heartbeat.tick()=>check(self.db,self.task,None,Some("Fotoimport: ZIP-Datei wird gelesen …")).await?,
                }
            }
            let read = reader.await.map_err(|_| Error::Database)??;
            let (listing, found) = read.map_or((None, Vec::new()), |v| (Some(v.0), v.1));
            let mut tx = self.transaction().await?;
            sqlx::query("UPDATE photo_import_parts SET replaced=true WHERE import_id=$1 AND error<>'' AND sha256=ANY($2)")
                .bind(self.import)
                .bind(found)
                .execute(tx.connection())
                .await?;
            sqlx::query(
                "UPDATE photo_import_parts SET processed=true,error=$2,listing=$3 WHERE id=$1",
            )
            .bind(key)
            .bind(if listing.is_some() {
                ""
            } else {
                "ZIP-Verzeichnis beschädigt oder nicht lesbar."
            })
            .bind(listing.as_deref().filter(|listed| !listed.is_empty()))
            .execute(tx.connection())
            .await?;
            // What an earlier copy of this part had not brought was read again: the new row takes its place, unless only the
            // earlier one could be read.
            sqlx::query("DELETE FROM photo_import_items d USING photo_import_parts a,photo_import_items w
                WHERE a.import_id=$1 AND a.listing=$2 AND a.id<>$3 AND d.part=$3 AND d.state='failed' AND w.part=a.id AND w.ordinal=d.ordinal AND w.state='skipped'")
                .bind(self.import)
                .bind(&listing)
                .bind(key)
                .execute(tx.connection())
                .await?;
            sqlx::query("DELETE FROM photo_import_items d USING photo_import_parts a,photo_import_items w
                WHERE a.import_id=$1 AND a.listing=$2 AND a.id<>$3 AND d.part=a.id AND d.state IN ('failed','skipped') AND w.part=$3 AND w.ordinal=d.ordinal")
                .bind(self.import)
                .bind(listing)
                .bind(key)
                .execute(tx.connection())
                .await?;
            // Its entries may belong to pictures already passed: the assignment starts over.
            sqlx::query("UPDATE photo_imports SET resume=NULL WHERE id=$1")
                .bind(self.import)
                .execute(tx.connection())
                .await?;
            tx.complete_transfer(key).await?;
            tx.commit().await?;
            tokio::task::spawn_blocking(move || drive_upload::discard(key))
                .await
                .map_err(|_| Error::Database)??;
        }
    }
}
