use super::{Database, Error};
use serde_json::Value;
use sqlx::types::Json;
use uuid::Uuid;

impl Database {
    /// The next calendar account or shown range that is due, the longest due first, the accounts in `skip` aside. A
    /// range of a changed account is left until it is shown again: there is nothing to refresh it from. A shown period
    /// is read every minute while somebody looks at it (`requested_at`, renewed by each read and by the open
    /// calendar's catalogue requests), else as often as its account. Over a connection, where Google counts every call,
    /// the list of calendars is read daily and a period every five minutes while somebody looks at it.
    pub(crate) async fn calendar_sync_candidate(
        &self,
        account: Option<Uuid>,
        skip: &[Uuid],
    ) -> Result<Option<Value>, Error> {
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind','account','id',a.id,'account',a.id,'actor',a.user_id,'revision',a.revision) FROM calendar_accounts a JOIN users u ON u.id=a.user_id WHERE NOT a.revoked AND u.active AND (a.provider IS DISTINCT FROM 'google' OR a.service_id IS NOT NULL) AND NOT lumen_sign_in_ended(a.id,'calendar') AND ($1::uuid IS NULL OR a.id=$1) AND (a.checked_at IS NULL OR a.checked_at<now()-coalesce((SELECT least(greatest(a.checked_at-g.failing_since,interval '5 minutes'),interval '1 hour') FROM account_sign_ins g WHERE g.account_id=a.id AND g.store='calendar'),CASE WHEN a.service_id IS NULL OR a.connection_error<>'' THEN interval '5 minutes' ELSE interval '1 day' END)) AND NOT a.id=ANY($2) ORDER BY a.checked_at NULLS FIRST,a.id LIMIT 1").bind(account).bind(skip).fetch_optional(&self.pool).await?;
        if let Some(row) = row {
            return Ok(Some(row.0));
        }
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind','range','id',r.collection_id,'account',a.id,'actor',r.user_id,'revision',r.account_revision,'start',r.start_date,'end',r.end_date,'timezone',r.timezone) FROM calendar_external_ranges r JOIN calendar_external_collections c ON c.id=r.collection_id JOIN calendar_accounts a ON a.id=c.account_id JOIN users u ON u.id=r.user_id WHERE u.active AND c.active AND c.account_revision=a.revision AND NOT a.revoked AND (a.provider IS DISTINCT FROM 'google' OR a.service_id IS NOT NULL) AND NOT lumen_sign_in_ended(a.id,'calendar') AND ($1::uuid IS NULL OR a.id=$1) AND r.refresh_after<=now() AND r.requested_at>now()-interval '7 days' AND CASE WHEN a.service_id IS NULL THEN r.requested_at>now()-interval '3 minutes' OR r.refreshed_at<=now()-interval '5 minutes' ELSE r.requested_at>now()-interval '3 minutes' AND r.refreshed_at<=now()-interval '5 minutes' END AND NOT a.id=ANY($2) ORDER BY r.refresh_after,r.collection_id LIMIT 1").bind(account).bind(skip).fetch_optional(&self.pool).await?;
        Ok(row.map(|v| v.0))
    }
}
