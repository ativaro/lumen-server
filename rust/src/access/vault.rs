//! Privileged Vault storage metadata. Ciphertext stays opaque; only locators and fences pass here.
use axum::http::StatusCode;
use sqlx::{Postgres, Row, Transaction};
use uuid::Uuid;

use super::{Database, RequestTransaction};
use crate::{
    api::ApiError,
    file_storage::{Location, UNAVAILABLE, config, local_target},
};

const BUSY: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Eine Tresorübertragung läuft bereits. Bitte erneut versuchen.",
);

/// Holds the single global Vault transfer slot until dropped (transaction rollback releases it).
pub(crate) struct VaultSlot(#[allow(dead_code)] Transaction<'static, Postgres>);

pub struct Destination {
    pub id: String,
    pub name: String,
    pub kind: String,
    pub config: Option<String>,
    pub budget: i64,
    pub reserve_bytes: i64,
    pub reserve_percent: i32,
}

impl Destination {
    fn location(&self, key: &str) -> Location {
        Location {
            target: self.id.clone(),
            kind: self.kind.clone(),
            checked: true,
            config: self.config.clone(),
            key: key.to_owned(),
            header: None,
        }
    }
}

impl Database {
    pub(crate) async fn vault_slot(&self) -> Result<VaultSlot, ApiError> {
        let mut tx = self.transaction().await?;
        let locked: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(86249061)")
            .fetch_one(&mut *tx)
            .await?;
        if !locked {
            return Err(BUSY);
        }
        Ok(VaultSlot(tx))
    }

    /// The assigned Vault destination, by default the storage of user files; never a fallback.
    pub async fn vault_destination(&self) -> Result<Destination, ApiError> {
        let mut tx = self.transaction().await?;
        let id: String =
            sqlx::query_scalar("SELECT target_id FROM storage_classes WHERE name='vault'")
                .fetch_optional(&mut *tx)
                .await?
                .ok_or(ApiError(
                    StatusCode::CONFLICT,
                    "Bitte zuerst Speicher einrichten: Vault.",
                ))?;
        let row = sqlx::query("SELECT name,kind,checked_at IS NOT NULL AS checked,config_cipher,budget_bytes,reserve_bytes,reserve_percent FROM storage_targets WHERE id=$1")
            .bind(&id).fetch_optional(&mut *tx).await?
            .ok_or(ApiError(StatusCode::SERVICE_UNAVAILABLE, "Speicherziel nicht verfügbar."))?;
        tx.rollback().await?;
        let target = Destination {
            name: row.try_get("name")?,
            kind: row.try_get("kind")?,
            config: row.try_get("config_cipher")?,
            budget: row.try_get("budget_bytes")?,
            reserve_bytes: row.try_get("reserve_bytes")?,
            reserve_percent: row.try_get("reserve_percent")?,
            id,
        };
        let external = crate::storage_admin::external_only();
        let usable = match target.kind.as_str() {
            "local" => !external,
            "filesystem" | "s3" => row.try_get("checked")?,
            _ => false,
        };
        if !usable {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte zuerst zusätzlichen geprüften Speicher einrichten.",
            ));
        }
        let cfg = config(target.config.as_deref())?;
        if target.kind == "filesystem" {
            let location = target.location("probe");
            tokio::task::spawn_blocking(move || {
                local_target(&location, &cfg, external, true).map(|_| ())
            })
            .await
            .map_err(|_| UNAVAILABLE)??;
        }
        Ok(target)
    }

    /// Whether the Vault shares the storage of user files, so losing that one loses both.
    pub(crate) async fn vault_beside_files(&self, target: &Destination) -> Result<bool, ApiError> {
        let mut tx = self.transaction().await?;
        let files: Option<String> =
            sqlx::query_scalar("SELECT target_id FROM storage_classes WHERE name='data'")
                .fetch_optional(&mut *tx)
                .await?;
        tx.rollback().await?;
        Ok(files.as_deref() == Some(&target.id))
    }

    /// Only the `state` of the shared storage capacity rule; Vault status exposes nothing else.
    pub(crate) async fn vault_capacity(
        &self,
        target: &Destination,
    ) -> Result<&'static str, ApiError> {
        let mut used: i64 = 0;
        if target.budget < crate::file_storage::NO_BUDGET {
            let mut tx = self.transaction().await?;
            used = sqlx::query_scalar("SELECT coalesce(sum(size + CASE WHEN header IS NULL THEN 0 ELSE 48+16*greatest(1,(size+65535)/65536) END),0)::bigint FROM storage_objects WHERE target_id=$1")
                .bind(&target.id).fetch_one(&mut *tx).await?;
            tx.rollback().await?;
        }
        let mut state = "ok";
        if target.kind != "rest"
            && !crate::file_storage::in_s3(&target.kind, &config(target.config.as_deref())?)
        {
            let location = target.location("probe");
            let cfg = config(target.config.as_deref())?;
            let (free, total) = tokio::task::spawn_blocking(move || {
                let (dir, _) = local_target(&location, &cfg, false, true)?;
                let stats = rustix::fs::fstatvfs(&dir).map_err(|_| UNAVAILABLE)?;
                Ok::<_, ApiError>((
                    stats.f_bavail * stats.f_frsize,
                    stats.f_blocks * stats.f_frsize,
                ))
            })
            .await
            .map_err(|_| UNAVAILABLE)??;
            let reserve = crate::file_storage::free_floor(
                total,
                target.reserve_bytes.max(0) as u64,
                target.reserve_percent.max(0) as u64,
            );
            if free <= reserve {
                state = "full";
            } else if free < total / 5 {
                state = "warning";
            }
        }
        if used >= target.budget {
            state = "full";
        } else if used as f64 >= target.budget as f64 * 0.8 && state != "full" {
            state = "warning";
        }
        Ok(state)
    }

    /// Committed GC marker before any object I/O; a failed publication is collected later.
    pub(crate) async fn register_object_publication(
        &self,
        target: &str,
        key: &str,
    ) -> Result<(), ApiError> {
        let mut tx = self.transaction().await?;
        sqlx::query("INSERT INTO storage_gc(target_id,key) VALUES($1,$2) ON CONFLICT DO NOTHING")
            .bind(target)
            .bind(key)
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        Ok(())
    }

    pub(crate) async fn write_vault_object(
        &self,
        target: &str,
        key: &str,
        source: std::fs::File,
    ) -> Result<(), ApiError> {
        crate::file_write::put(&self.storage_url, target, key, source, false).await
    }

    /// Administrator transaction for the explicit legacy migration; never used for an actor's data.
    pub(crate) async fn vault_admin(&self) -> Result<Transaction<'static, Postgres>, ApiError> {
        Ok(self.transaction().await?)
    }
}

impl RequestTransaction {
    /// Locator and LUMOBJ01 header of an object referenced by an RLS-visible version row.
    pub(crate) async fn vault_object(
        &mut self,
        target: &str,
        key: &str,
    ) -> Result<Location, ApiError> {
        vault_location(&mut self.transaction, target, key).await
    }

    pub(crate) async fn vault_publication_lock(
        &mut self,
        target: &str,
        key: &str,
    ) -> Result<(), ApiError> {
        sqlx::query("RESET ROLE")
            .execute(&mut *self.transaction)
            .await?;
        let pending =
            sqlx::query("SELECT 1 FROM storage_gc WHERE target_id=$1 AND key=$2 FOR UPDATE")
                .bind(target)
                .bind(key)
                .fetch_optional(&mut *self.transaction)
                .await?
                .is_some();
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *self.transaction)
            .await?;
        if !pending {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Die Übertragung wurde bereinigt. Bitte erneut versuchen.",
            ));
        }
        Ok(())
    }

    /// Clears the GC marker only after the version row references the object in this transaction.
    pub async fn vault_publish(&mut self, target: &str, key: &str) -> Result<(), ApiError> {
        sqlx::query("RESET ROLE")
            .execute(&mut *self.transaction)
            .await?;
        let published = sqlx::query("SELECT 1 FROM vault_versions WHERE storage_target=$1 AND object_key=$2 UNION ALL SELECT 1 FROM shared_vault_versions WHERE storage_target=$1 AND object_key=$2")
            .bind(target).bind(key).fetch_optional(&mut *self.transaction).await?.is_some();
        if !published {
            return Err(ApiError(
                StatusCode::INTERNAL_SERVER_ERROR,
                "Die Tresorfassung wurde nicht veröffentlicht.",
            ));
        }
        sqlx::query("DELETE FROM storage_gc WHERE target_id=$1 AND key=$2")
            .bind(target)
            .bind(key)
            .execute(&mut *self.transaction)
            .await?;
        Ok(())
    }

    /// Exact active-account lookup after the caller authorized the owner; never a directory.
    pub async fn vault_account(&mut self, email: &str) -> Result<Option<(Uuid, String)>, ApiError> {
        sqlx::query("RESET ROLE")
            .execute(&mut *self.transaction)
            .await?;
        let row = sqlx::query("SELECT id,name FROM users WHERE email=$1 AND active")
            .bind(email)
            .fetch_optional(&mut *self.transaction)
            .await;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *self.transaction)
            .await?;
        Ok(match row? {
            Some(row) => Some((row.try_get("id")?, row.try_get("name")?)),
            None => None,
        })
    }
}

pub(crate) async fn vault_location(
    tx: &mut sqlx::PgConnection,
    target: &str,
    key: &str,
) -> Result<Location, ApiError> {
    let role: String = sqlx::query_scalar("SELECT current_role::text")
        .fetch_one(&mut *tx)
        .await?;
    sqlx::query("RESET ROLE").execute(&mut *tx).await?;
    let row = sqlx::query("SELECT t.kind,t.checked_at IS NOT NULL AS checked,t.config_cipher,o.header FROM storage_targets t LEFT JOIN storage_objects o ON o.target_id=t.id AND o.key=$2 WHERE t.id=$1")
        .bind(target).bind(key).fetch_optional(&mut *tx).await;
    if role == "lumen_app" {
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(&mut *tx)
            .await?;
    }
    let row = row?.ok_or(ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Speicherziel nicht verfügbar.",
    ))?;
    Ok(Location {
        target: target.to_owned(),
        key: key.to_owned(),
        kind: row.try_get("kind")?,
        checked: row.try_get("checked")?,
        config: row.try_get("config_cipher")?,
        header: row.try_get("header")?,
    })
}
