//! Privileged storage metadata stays behind the actor transaction boundary.
use axum::http::StatusCode;
use sqlx::Row;
use uuid::Uuid;

use super::{Database, RequestTransaction};
use crate::{api::ApiError, file_upload::Owner};

/// How many transfers may wait for one of the two that run (`waiting::WAIT` for a place or a lock).
// fixed, sized for 70 people on one server. A sender holds its place while it sends.
static UPLOAD_LINE: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(100);
const UPLOADS_BUSY: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Übertragungen sind ausgelastet. Bitte kurz warten und erneut versuchen.",
);

impl Database {
    pub(crate) async fn write_inbox_task(
        &self,
        target: &str,
        key: &str,
        source: std::fs::File,
    ) -> Result<(), ApiError> {
        crate::file_write::put(&self.storage_url, target, key, source, false).await
    }
    pub(crate) async fn write_inbox_attachment(
        &self,
        target: &str,
        id: Uuid,
        source: std::fs::File,
    ) -> Result<(), ApiError> {
        crate::file_write::put(
            &self.storage_url,
            target,
            &format!("inbox-attachment-{}", id.simple()),
            source,
            true,
        )
        .await
    }
    /// One of the two transfers that run at once; who finds both taken waits in line. Only for a caller that holds no
    /// transaction: whoever waits must not keep a connection of the pool.
    pub async fn upload_slot(&self) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        // Leave pool capacity for readers and each publisher's separate committed GC marker.
        crate::waiting::turn(&self.upload_slots, &UPLOAD_LINE, crate::waiting::WAIT)
            .await
            .ok_or(UPLOADS_BUSY)
    }
    /// Finishing a transfer reads and writes the whole file, for a large one over minutes: places of their own, so
    /// that no part and no other save waits behind it.
    // four, each holds a connection of the pool as long as its file takes.
    pub(crate) async fn finish_slot(&self) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        crate::waiting::turn(&self.finish_slots, &UPLOAD_LINE, crate::waiting::WAIT)
            .await
            .ok_or(UPLOADS_BUSY)
    }
    /// Beginning a transfer and keeping its parts. Adding a photo library does this for hours, three files at a time:
    /// with places of its own it leaves the two of `upload_slots` to every other save.
    pub(crate) async fn part_slot(&self) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        crate::waiting::turn(&self.part_slots, &UPLOAD_LINE, crate::waiting::WAIT)
            .await
            .ok_or(UPLOADS_BUSY)
    }
    /// A part on its way in takes as long as the sender's line does. It holds memory and no connection, so somebody
    /// far away holds up nobody else.
    // 48 parts of 4 MiB, 192 MiB; count them per person if a few people ever fill it.
    pub(crate) async fn arriving_part(
        &self,
    ) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        crate::waiting::turn(&self.arriving_parts, &UPLOAD_LINE, crate::waiting::WAIT)
            .await
            .ok_or(UPLOADS_BUSY)
    }
    /// For a caller inside a transaction, which is refused at once instead of waiting with it.
    pub(crate) fn upload_slot_now(&self) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        self.upload_slots
            .clone()
            .try_acquire_owned()
            .map_err(|_| UPLOADS_BUSY)
    }
    pub async fn register_upload(&self, target: &str, id: Uuid) -> Result<(), ApiError> {
        let mut tx = self.transaction().await?;
        let occupied: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM files WHERE id=$1)
             OR EXISTS(SELECT 1 FROM events WHERE subject=$1::uuid::text AND kind='file.purged')",
        )
        .bind(id)
        .fetch_one(&mut *tx)
        .await?;
        if occupied {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Dateikennung ist bereits belegt.",
            ));
        }
        sqlx::query("INSERT INTO storage_gc(target_id,key) VALUES($1,$2) ON CONFLICT DO NOTHING")
            .bind(target)
            .bind(id.to_string())
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        Ok(())
    }

    pub async fn write_upload(
        &self,
        target: &str,
        id: Uuid,
        source: std::fs::File,
    ) -> Result<(), ApiError> {
        crate::file_write::put(&self.storage_url, target, &id.to_string(), source, false).await
    }
}

impl RequestTransaction {
    pub async fn app_data_target(&mut self) -> Result<String, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let target: Option<String> =
            sqlx::query_scalar("SELECT target_id FROM storage_classes WHERE name='app_data'")
                .fetch_optional(self.connection())
                .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        target.ok_or(ApiError(
            StatusCode::CONFLICT,
            "Bitte zuerst Speicher einrichten: Anwendungsdaten.",
        ))
    }
    /// Verify the reservation of an already visible immutable receipt, never a caller locator.
    pub(crate) async fn copy_reservation(
        &mut self,
        identity: Uuid,
        size: i64,
        sha: &str,
    ) -> Result<bool, ApiError> {
        let row = sqlx::query(
            "SELECT storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE id=$1",
        )
        .bind(identity)
        .fetch_one(self.connection())
        .await?;
        let target: String = row.try_get("storage_target")?;
        let key: String = row.try_get("key")?;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let matches:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM storage_objects WHERE target_id=$1 AND key=$2 AND size=$3 AND sha256=$4)").bind(target).bind(key).bind(size).bind(sha).fetch_one(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(matches)
    }
    /// Called after the INSERT, so a concurrent deletion of this ID has committed.
    pub(crate) async fn retired_folder(&mut self, id: Uuid) -> Result<bool, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let retired = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM events WHERE subject=$1::uuid::text AND kind='folder.purged')"
        ).bind(id).fetch_one(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(retired)
    }

    /// An FK cascade would also erase private reader marks invisible to the file owner.
    /// Only called for authorized versions already locked FOR UPDATE.
    pub(crate) async fn has_reader_marks(&mut self, versions: &[Uuid]) -> Result<bool, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let marked =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM reader_marks WHERE file_id=ANY($1))")
                .bind(versions)
                .fetch_one(self.connection())
                .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(marked)
    }

    /// A video that was read only for its date has a photo row without previews. Nothing else hangs on that row, and
    /// the role of the app may not delete it. Only called for authorized versions already locked FOR UPDATE.
    pub(crate) async fn forget_captures(&mut self, versions: &[Uuid]) -> Result<(), ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("DELETE FROM photos WHERE file_id=ANY($1) AND thumbnail_id IS NULL")
            .bind(versions)
            .execute(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    /// Private ancestry validation after the caller has locked an authorized owner's mutation.
    pub(crate) async fn folder_tree(
        &mut self,
        owner: &Owner,
    ) -> Result<std::collections::HashMap<Uuid, (Option<Uuid>, bool)>, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let rows=sqlx::query("SELECT id,parent_id,trashed FROM file_folders WHERE data_owner=$1::text::lumen_data_owner LIMIT 10001")
            .bind(owner.sql()).fetch_all(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if rows.len() > 10000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Maximal 10000 Drive-Ordner pro Bereich.",
            ));
        }
        rows.iter()
            .map(|r| {
                Ok((
                    r.try_get("id")?,
                    (r.try_get("parent_id")?, r.try_get("trashed")?),
                ))
            })
            .collect()
    }
    pub(crate) async fn cancel_transfer(&mut self, id: Uuid) -> Result<bool, ApiError> {
        if matches!(&self.session.device, super::Device::Desktop { app, .. } if app != "chat" && app != "photos")
        {
            return Err(super::Error::Scope.into());
        }
        let completed = self.transfer(id).await?.completed;
        let user = self.session.id;
        let principal = crate::drive_upload::principal(&self.session);
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
            .execute(self.connection())
            .await?;
        tokio::task::spawn_blocking(move || crate::drive_upload::discard(id))
            .await
            .map_err(|_| ApiError::from(super::Error::Database))??;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("DELETE FROM drive_uploads WHERE id=$1 AND user_id=$2 AND device_id=$3")
            .bind(id)
            .bind(user)
            .bind(principal)
            .execute(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(completed)
    }

    /// An advisory lock a transfer waits for (PostgreSQL grants it in the order asked), instead of failing at once or
    /// after the two seconds of an ordinary request.
    pub(crate) async fn transfer_turn(&mut self, key: &str) -> Result<(), ApiError> {
        sqlx::raw_sql(crate::waiting::wait_for_locks("SET LOCAL"))
            .execute(self.connection())
            .await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(self.connection())
            .await
            .map_err(|error| {
                let waited_out = error
                    .as_database_error()
                    .is_some_and(|e| e.code().as_deref() == Some("55P03"));
                if waited_out {
                    UPLOADS_BUSY
                } else {
                    error.into()
                }
            })?;
        // Back to the pool's own limits (`access::reset_sql`).
        sqlx::raw_sql("SET LOCAL statement_timeout='5s'; SET LOCAL lock_timeout='2s'")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub async fn upload_quota(
        &mut self,
        owner: &Owner,
        size: u64,
        limit: u64,
    ) -> Result<(), ApiError> {
        self.transfer_turn(&owner.key()).await?;
        // Publishers also rely on the owner lock when there is no quota to check.
        if limit == crate::file_upload::NO_QUOTA {
            return Ok(());
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let stored: i64 = sqlx::query_scalar("SELECT coalesce(sum(size),0)::bigint FROM files WHERE data_owner=$1::text::lumen_data_owner")
            .bind(owner.sql()).fetch_one(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if (stored as u64).saturating_add(size) > limit {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Speicherlimit erreicht.",
            ));
        }
        Ok(())
    }

    pub async fn upload_target(&mut self, photos: bool) -> Result<String, ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let target: Option<String> =
            sqlx::query_scalar("SELECT target_id FROM storage_classes WHERE name=$1")
                .bind(if photos { "photos" } else { "data" })
                .fetch_optional(self.connection())
                .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        target.ok_or(ApiError(
            StatusCode::CONFLICT,
            if photos {
                "Bitte zuerst Speicher einrichten: Photos."
            } else {
                "Bitte zuerst Speicher einrichten: Drive."
            },
        ))
    }

    pub async fn upload_publication_lock(
        &mut self,
        target: &str,
        id: Uuid,
    ) -> Result<(), ApiError> {
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let exists =
            sqlx::query("SELECT 1 FROM storage_gc WHERE target_id=$1 AND key=$2 FOR UPDATE")
                .bind(target)
                .bind(id.to_string())
                .fetch_optional(self.connection())
                .await?
                .is_some();
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if !exists {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Übertragung wurde bereinigt. Bitte erneut versuchen.",
            ));
        }
        // Writing and reading back a large file takes longer than any fixed time: the transaction waits for it. Where a
        // publication has a deadline, its own task holds it.
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub async fn complete_upload(&mut self, target: &str, id: Uuid) -> Result<(), ApiError> {
        // Resolve the result through RLS before retiring the committed recovery marker.
        let row = sqlx::query(
            "SELECT storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE id=$1",
        )
        .bind(id)
        .fetch_one(self.connection())
        .await?;
        if row.try_get::<String, _>("storage_target")? != target
            || row.try_get::<String, _>("key")? != id.to_string()
        {
            return Err(super::Error::Database.into());
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("DELETE FROM storage_gc WHERE target_id=$1 AND key=$2")
            .bind(target)
            .bind(id.to_string())
            .execute(self.connection())
            .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub(crate) async fn upload_folder_exists(
        &mut self,
        owner: &Owner,
        folder: Uuid,
        existing: bool,
    ) -> Result<bool, ApiError> {
        if existing {
            sqlx::query("RESET ROLE").execute(self.connection()).await?;
        }
        let found = sqlx::query("SELECT 1 FROM file_folders WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND NOT trashed")
            .bind(folder).bind(owner.sql()).fetch_optional(self.connection()).await?.is_some();
        if existing {
            sqlx::query("SET LOCAL ROLE lumen_app")
                .execute(self.connection())
                .await?;
        }
        Ok(found)
    }
}
