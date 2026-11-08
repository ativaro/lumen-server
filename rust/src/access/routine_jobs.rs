//! Global scheduler coordination exposes no arbitrary cross-account query path.
use super::{Database, Error, Postgres, Transaction};
use serde_json::Value;
use sqlx::types::Json;
use uuid::Uuid;

impl Database {
    pub(crate) async fn watch_seed(&self, id: Uuid, revision: i32) -> Result<Option<Value>, Error> {
        let row: Option<Json<Value>> = sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r JOIN users u ON u.id=r.user_id WHERE r.id=$1 AND r.revision=$2 AND r.enabled AND r.watch_project AND u.active AND lumen_data_actor_role(r.data_owner,u.id) IN ('manager','editor')")
            .bind(id).bind(revision).fetch_optional(&self.pool).await?;
        Ok(row.map(|v| v.0))
    }

    pub(crate) async fn routine_gate(&self) -> Result<Transaction<'static, Postgres>, Error> {
        let mut tx = self.transaction().await?;
        sqlx::query("SELECT pg_advisory_xact_lock(86249003)")
            .execute(&mut *tx)
            .await?;
        Ok(tx)
    }
}
