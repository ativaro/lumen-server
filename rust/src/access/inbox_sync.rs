use super::{Database, Error, Postgres, Transaction};
use uuid::Uuid;

impl Database {
    pub(crate) async fn inbox_sync_candidate(
        &self,
        selected: Option<Uuid>,
    ) -> Result<Option<(Uuid, Uuid)>, Error> {
        Ok(sqlx::query_as("SELECT s.account_id,s.user_id FROM inbox_sync_state s JOIN mail_accounts a ON a.id=s.account_id JOIN users u ON u.id=s.user_id LEFT JOIN inbox_preferences p ON p.owner_id=s.user_id WHERE NOT a.revoked AND u.active AND ($1::uuid IS NULL OR s.account_id=$1) AND ($1::uuid IS NOT NULL OR s.next_due<=now()) AND (s.requested OR coalesce((p.payload->>'poll_minutes')::int,5)>0) ORDER BY s.next_due,s.account_id LIMIT 1")
            .bind(selected).fetch_optional(&self.pool).await?)
    }
    pub(crate) async fn inbox_sync_enqueue(&self) -> Result<bool, Error> {
        sqlx::query("INSERT INTO inbox_sync_state(account_id,user_id) SELECT a.id,a.user_id FROM mail_accounts a JOIN users u ON u.id=a.user_id LEFT JOIN inbox_preferences p ON p.owner_id=a.user_id WHERE NOT a.revoked AND u.active AND coalesce((p.payload->>'poll_minutes')::int,5)>0 AND NOT EXISTS(SELECT 1 FROM inbox_sync_state s WHERE s.account_id=a.id) ORDER BY a.id LIMIT 100 ON CONFLICT DO NOTHING").execute(&self.pool).await?;
        Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_sync_state s JOIN mail_accounts a ON a.id=s.account_id JOIN users u ON u.id=s.user_id LEFT JOIN inbox_preferences p ON p.owner_id=s.user_id WHERE s.next_due<=now() AND NOT a.revoked AND u.active AND (s.requested OR coalesce((p.payload->>'poll_minutes')::int,5)>0))").fetch_one(&self.pool).await?)
    }
    pub(crate) async fn inbox_sync_slot(
        &self,
        id: Uuid,
    ) -> Result<Option<Transaction<'static, Postgres>>, Error> {
        let mut tx = self.transaction().await?;
        let acquired: bool =
            sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("inbox-sync:{id}"))
                .fetch_one(&mut *tx)
                .await?;
        if !acquired {
            return Ok(None);
        }
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout='65s'")
            .execute(&mut *tx)
            .await?;
        Ok(Some(tx))
    }
}
