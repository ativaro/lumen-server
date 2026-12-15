//! vault2: storage administration. Storage tables have no `lumen_app` grant, so the handler
//! proves a live administrator browser session before it receives this privileged transaction.
use sqlx::{Postgres, Transaction};

use super::{Database, RequestTransaction};
use crate::api::ApiError;

impl Database {
    pub(crate) async fn storage_admin(
        &self,
        proof: RequestTransaction,
    ) -> Result<Transaction<'static, Postgres>, ApiError> {
        if !proof.session.admin {
            return Err(ApiError(
                axum::http::StatusCode::FORBIDDEN,
                "Nur für die Serververwaltung.",
            ));
        }
        // Keep the session and account fences until the privileged query commits.
        let mut tx = proof.transaction;
        sqlx::query("RESET ROLE").execute(&mut *tx).await?;
        Ok(tx)
    }

    /// The single verified object writer (reservation, budget, encoding, readback).
    pub(crate) async fn storage_admin_write(
        &self,
        target: &str,
        key: &str,
        source: std::fs::File,
        encrypt: bool,
    ) -> Result<(), ApiError> {
        crate::file_write::put(&self.storage_url, target, key, source, encrypt, false).await
    }
}
