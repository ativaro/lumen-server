use super::{Database, Error};
use serde_json::Value;
use sqlx::types::Json;
use uuid::Uuid;

impl Database {
    pub(crate) async fn calendar_sync_candidate(
        &self,
        account: Option<Uuid>,
    ) -> Result<Option<Value>, Error> {
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind','account','id',a.id,'actor',a.user_id,'revision',a.revision) FROM calendar_accounts a JOIN users u ON u.id=a.user_id WHERE NOT a.revoked AND u.active AND ($1::uuid IS NULL OR a.id=$1) AND (a.checked_at IS NULL OR a.checked_at<now()-interval '5 minutes') ORDER BY a.checked_at NULLS FIRST,a.id LIMIT 1").bind(account).fetch_optional(&self.pool).await?;
        if let Some(row) = row {
            return Ok(Some(row.0));
        }
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind','range','id',r.collection_id,'actor',r.user_id,'revision',r.account_revision,'start',r.start_date,'end',r.end_date,'timezone',r.timezone) FROM calendar_external_ranges r JOIN calendar_external_collections c ON c.id=r.collection_id JOIN calendar_accounts a ON a.id=c.account_id JOIN users u ON u.id=r.user_id WHERE u.active AND c.active AND NOT a.revoked AND ($1::uuid IS NULL OR a.id=$1) AND r.refresh_after<=now() AND r.requested_at>now()-interval '7 days' ORDER BY r.refresh_after,r.collection_id LIMIT 1").bind(account).fetch_optional(&self.pool).await?;
        Ok(row.map(|v| v.0))
    }
}
