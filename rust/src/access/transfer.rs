//! Private catalogue access for one authenticated resumable-upload principal.
use super::{Database, RequestTransaction};
use crate::{
    api::ApiError,
    drive_upload::{Transfer, principal},
    file_upload::Owner,
};
use axum::http::StatusCode;
use sqlx::{Row, types::Json};
use uuid::Uuid;

impl RequestTransaction {
    pub(crate) async fn transfer(&mut self, id: Uuid) -> Result<Transfer, ApiError> {
        let locked: bool =
            sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,1))")
                .bind(id.to_string())
                .fetch_one(self.connection())
                .await?;
        if !locked {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Übertragung wird gerade verarbeitet. Bitte kurz warten.",
            ));
        }
        let user = self.session.id;
        let device = principal(&self.session);
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let row = sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,metadata,size,received,completed FROM drive_uploads WHERE id=$1 AND user_id=$2 AND device_id=$3")
            .bind(id).bind(user).bind(device).fetch_optional(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        let row = row.ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Übertragung nicht gefunden.",
        ))?;
        Ok(Transfer {
            id,
            user,
            owner: Owner::row(&row)?,
            metadata: row.try_get::<Json<_>, _>("metadata")?.0,
            size: row.try_get("size")?,
            received: row.try_get("received")?,
            completed: row.try_get("completed")?,
        })
    }

    pub(crate) async fn received_transfer(
        &mut self,
        id: Uuid,
        offset: i64,
    ) -> Result<(), ApiError> {
        let user = self.session.id;
        let device = principal(&self.session);
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let changed = sqlx::query("UPDATE drive_uploads SET received=$4,updated=now() WHERE id=$1 AND user_id=$2 AND device_id=$3 AND NOT completed")
            .bind(id).bind(user).bind(device).bind(offset).execute(self.connection()).await?.rows_affected();
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if changed != 1 {
            return Err(super::Error::Database.into());
        }
        Ok(())
    }

    pub(crate) async fn complete_transfer(&mut self, id: Uuid) -> Result<(), ApiError> {
        let user = self.session.id;
        let device = principal(&self.session);
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let changed = sqlx::query("UPDATE drive_uploads SET completed=true,updated=now() WHERE id=$1 AND user_id=$2 AND device_id=$3 AND received=size")
            .bind(id).bind(user).bind(device).execute(self.connection()).await?.rows_affected();
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if changed != 1 {
            return Err(super::Error::Database.into());
        }
        Ok(())
    }

    pub(crate) async fn previous_transfer(
        &mut self,
        request: Uuid,
        wait: bool,
    ) -> Result<Option<Uuid>, ApiError> {
        let user = self.session.id;
        let device = principal(&self.session);
        let key = format!("drive-request:{device}:{request}");
        if wait {
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,1))")
                .bind(key)
                .execute(self.connection())
                .await?;
        } else {
            let locked: bool =
                sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,1))")
                    .bind(key)
                    .fetch_one(self.connection())
                    .await?;
            if !locked {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Diese Übertragung wird gerade verarbeitet.",
                ));
            }
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let keys: Vec<Uuid> = sqlx::query_scalar("SELECT id FROM drive_uploads WHERE user_id=$1 AND device_id=$2 AND metadata->>'request_id'=$3 LIMIT 2")
            .bind(user).bind(device).bind(request.to_string()).fetch_all(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if keys.len() > 1 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Anfragekennung bereits anders verwendet.",
            ));
        }
        Ok(keys.first().copied())
    }

    pub(crate) async fn insert_transfer(&mut self, row: &Transfer) -> Result<(), ApiError> {
        let device = principal(&self.session);
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        sqlx::query("INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,metadata) VALUES($1,$2,$3,$4::text::lumen_data_owner,$5,$6)")
            .bind(row.id).bind(row.user).bind(device).bind(row.owner.sql()).bind(row.size).bind(Json(&row.metadata)).execute(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok(())
    }

    pub(crate) async fn transfer_quota(
        &mut self,
        row: &Transfer,
        limit: u64,
    ) -> Result<(), ApiError> {
        let device = principal(&self.session);
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let size: i64 = sqlx::query_scalar("SELECT coalesce(sum(size),0)::bigint FROM drive_uploads WHERE data_owner=$1::text::lumen_data_owner AND NOT completed")
            .bind(row.owner.sql()).fetch_one(self.connection()).await?;
        let count: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM drive_uploads WHERE device_id=$1 AND NOT completed",
        )
        .bind(device)
        .fetch_one(self.connection())
        .await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        if count > 128 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte zuerst laufende Übertragungen abschließen oder abbrechen.",
            ));
        }
        self.upload_quota(&row.owner, size as u64, limit).await
    }

    pub(crate) async fn staging_reservations(
        &mut self,
        device: u64,
    ) -> Result<(i64, i64), ApiError> {
        for resource in ["drive-staging".to_owned(), format!("filesystem:{device}")] {
            let locked: bool =
                sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,0))")
                    .bind(resource)
                    .fetch_one(self.connection())
                    .await?;
            if !locked {
                return Err(ApiError(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Zwischenspeicher ist beschäftigt. Bitte erneut versuchen.",
                ));
            }
        }
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let row = sqlx::query("SELECT coalesce(sum(size),0)::bigint AS reserved,coalesce(sum(size-received),0)::bigint AS remaining FROM drive_uploads WHERE NOT completed")
            .fetch_one(self.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await?;
        Ok((row.try_get("reserved")?, row.try_get("remaining")?))
    }
}

impl Database {
    pub(crate) async fn reconcile_transfers(&self) -> Result<(), ApiError> {
        let mut keys = tokio::task::spawn_blocking(crate::drive_upload::stage_keys)
            .await
            .map_err(|_| super::Error::Database)??;
        let mut tx = self.transaction().await?;
        // Active stages need no per-file transaction on every new upload.
        let active: Vec<Uuid> = sqlx::query_scalar("SELECT id FROM drive_uploads t WHERE id=ANY($1) AND NOT completed AND (device_id=user_id OR EXISTS(SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=t.device_id AND NOT d.revoked AND u.active AND 'drive'=ANY(d.capabilities)))")
            .bind(&keys).fetch_all(&mut *tx).await?;
        let active: std::collections::HashSet<Uuid> = active.into_iter().collect();
        keys.retain(|key| !active.contains(key));
        let revoked: Vec<Uuid> = sqlx::query_scalar("SELECT t.id FROM drive_uploads t WHERE NOT completed AND t.device_id<>t.user_id AND NOT EXISTS(SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=t.device_id AND NOT d.revoked AND u.active AND 'drive'=ANY(d.capabilities))")
            .fetch_all(&mut *tx).await?;
        tx.commit().await?;
        keys.extend(revoked);
        keys.sort_unstable();
        keys.dedup();
        for id in keys {
            let mut tx = self.transaction().await?;
            let locked: bool =
                sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,1))")
                    .bind(id.to_string())
                    .fetch_one(&mut *tx)
                    .await?;
            if !locked {
                continue;
            }
            let row = sqlx::query("SELECT completed,device_id<>user_id AND NOT EXISTS(SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=t.device_id AND NOT d.revoked AND u.active AND 'drive'=ANY(d.capabilities)) AS revoked FROM drive_uploads t WHERE id=$1")
                .bind(id).fetch_optional(&mut *tx).await?;
            let (completed, revoked) = if let Some(row) = row {
                (
                    row.try_get::<bool, _>("completed")?,
                    row.try_get::<bool, _>("revoked")?,
                )
            } else {
                (true, false)
            };
            if completed || revoked {
                sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
                    .execute(&mut *tx)
                    .await?;
                tokio::task::spawn_blocking(move || crate::drive_upload::discard(id))
                    .await
                    .map_err(|_| super::Error::Database)??;
                if revoked && !completed {
                    sqlx::query("DELETE FROM drive_uploads WHERE id=$1 AND NOT completed")
                        .bind(id)
                        .execute(&mut *tx)
                        .await?;
                }
            }
            tx.commit().await?;
        }
        Ok(())
    }
}
