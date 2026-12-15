//! worker: trusted clock/dispatcher transactions. They run as the database owner like the
//! retired Python dispatcher and never execute user content.
use super::{Database, Device, Error, RequestTransaction, Session};
use sqlx::{Postgres, Transaction};
use uuid::Uuid;

impl Database {
    pub(crate) async fn worker_transaction(&self) -> Result<Transaction<'static, Postgres>, Error> {
        self.transaction().await
    }

    /// The advisory lock `key` for as long as the returned transaction lives, also while it stands idle: without this
    /// the pool's 15 s limit on idle transactions ends it and frees the lock. `None`: held elsewhere.
    pub(crate) async fn worker_lock(
        &self,
        key: i64,
    ) -> Result<Option<Transaction<'static, Postgres>>, Error> {
        let mut tx = self.transaction().await?;
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout=0")
            .execute(&mut *tx)
            .await?;
        let free: bool = sqlx::query_scalar("SELECT pg_try_advisory_xact_lock($1)")
            .bind(key)
            .fetch_one(&mut *tx)
            .await?;
        Ok(free.then_some(tx))
    }

    /// taskexec: settle a task for its actor when the actor's own rights may be gone. The
    /// transaction stays privileged; it writes task state, events and the actor's notice only.
    pub(crate) async fn worker_actor(&self, actor: Uuid) -> Result<RequestTransaction, Error> {
        let mut tx = self.transaction().await?;
        sqlx::query("SELECT set_config('lumen.user_id',$1,true)")
            .bind(actor.to_string())
            .execute(&mut *tx)
            .await?;
        Ok(RequestTransaction {
            session: Session {
                id: actor,
                name: String::new(),
                email: String::new(),
                admin: false,
                csrf: String::new(),
                device: Device::Worker,
                capabilities: vec![],
            },
            transaction: tx,
            automation_origin: vec![],
            tool_scope: None,
        })
    }
}
