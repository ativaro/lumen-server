//! Privileged storage metadata stays behind the actor transaction boundary.
use axum::http::StatusCode;
use sqlx::{Row, types::Json};
use uuid::Uuid;

use super::{Database, RequestTransaction};
use crate::{api::ApiError, file_upload::Owner};

impl Database {
    pub(crate) async fn write_inbox_task(
        &self,
        target: &str,
        key: &str,
        source: std::fs::File,
    ) -> Result<(), ApiError> {
        crate::file_write::put(&self.storage_url, target, key, source, false, true).await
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
            true,
        )
        .await
    }
    pub(crate) fn upload_slot(&self) -> Result<tokio::sync::OwnedSemaphorePermit, ApiError> {
        // Leave pool capacity for readers and each publisher's separate committed GC marker.
        self.upload_slots.clone().try_acquire_owned().map_err(|_| {
            ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Übertragungen sind ausgelastet. Bitte kurz warten und erneut versuchen.",
            )
        })
    }
    pub(crate) async fn register_upload(&self, target: &str, id: Uuid) -> Result<(), ApiError> {
        let mut tx = self.transaction().await?;
        let occupied: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE id=$1)")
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

    pub(crate) async fn write_upload(
        &self,
        target: &str,
        id: Uuid,
        source: std::fs::File,
        dedicated: bool,
    ) -> Result<(), ApiError> {
        crate::file_write::put(
            &self.storage_url,
            target,
            &id.to_string(),
            source,
            false,
            dedicated,
        )
        .await
    }
}

impl RequestTransaction {
    pub(crate) async fn app_data_target(&mut self) -> Result<String, ApiError> {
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
        if matches!(self.session.device, super::Device::Desktop { .. }) {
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

    pub(crate) async fn upload_quota(
        &mut self,
        owner: &Owner,
        size: u64,
        limit: u64,
    ) -> Result<(), ApiError> {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(owner.key())
            .execute(self.connection())
            .await?;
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

    pub(crate) async fn upload_target(&mut self, photos: bool) -> Result<String, ApiError> {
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

    pub(crate) async fn upload_publication_lock(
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
        // The owned publication task has a 240s deadline, including storage verification.
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub(crate) async fn complete_upload(&mut self, target: &str, id: Uuid) -> Result<(), ApiError> {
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

    pub(crate) async fn upload_receipt(
        &mut self,
        device: Uuid,
        id: Uuid,
        fingerprint: &str,
    ) -> Result<(), ApiError> {
        let actor = self.session.id;
        let row: Option<Json<serde_json::Value>> = sqlx::query_scalar("SELECT item FROM drive_binding_receipts r,jsonb_array_elements(coalesce(r.result->'uploads','[]'::jsonb)) item WHERE r.user_id=$1 AND r.device_id=$2 AND item->>'id'=$3 AND item ? 'approved_upload_fingerprint' ORDER BY r.created DESC LIMIT 1")
            .bind(actor).bind(device).bind(id.to_string()).fetch_optional(self.connection()).await?;
        if row.is_some_and(|r| r.0["approved_upload_fingerprint"] != fingerprint) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Übertragung wurde ausdrücklich einem Ordner zugeordnet. Den bestätigten Umstellungsstand verwenden.",
            ));
        }
        Ok(())
    }
}
