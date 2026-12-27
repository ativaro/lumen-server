use super::{Database, Error};
use serde_json::Value;
use sqlx::types::Json;
use uuid::Uuid;

impl Database {
    /// The next mail account that is due, `skip` aside: the look at an inbox before the other folders, then the longest
    /// due.
    pub(crate) async fn inbox_sync_candidate(
        &self,
        selected: Option<Uuid>,
        skip: &[Uuid],
    ) -> Result<Option<Value>, Error> {
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('account',s.account_id,'actor',s.user_id) FROM inbox_sync_state s JOIN mail_accounts a ON a.id=s.account_id JOIN users u ON u.id=s.user_id LEFT JOIN inbox_preferences p ON p.owner_id=s.user_id WHERE NOT a.revoked AND u.active AND a.auth_provider<>'google' AND NOT lumen_sign_in_ended(a.id,'mail') AND ($1::uuid IS NULL OR s.account_id=$1) AND ($1::uuid IS NOT NULL OR s.next_due<=now()) AND (s.requested OR coalesce((p.payload->>'poll_minutes')::int,5)>0) AND NOT s.account_id=ANY($2) ORDER BY EXISTS(SELECT 1 FROM inbox_sync_folders f WHERE f.account_id=s.account_id AND NOT f.complete) AND NOT EXISTS(SELECT 1 FROM inbox_sync_folders f WHERE f.account_id=s.account_id AND f.folder='INBOX' AND NOT f.complete AND f.before_uid IS NULL),s.next_due,s.account_id LIMIT 1")
            .bind(selected).bind(skip).fetch_optional(&self.pool).await?;
        Ok(row.map(|v| v.0))
    }
    /// The mailboxes with a watch (`worker::mail_watch`): what the background sync reads over IMAP, and how each is
    /// signed in to, so that a change of it begins a new watch.
    pub(crate) async fn watched_mailboxes(&self) -> Result<Vec<(Uuid, Uuid, String)>, Error> {
        Ok(sqlx::query_as("SELECT a.id,a.user_id,a.revision||' '||t.host||' '||t.port||' '||t.tls FROM inbox_sync_state s JOIN mail_accounts a ON a.id=s.account_id JOIN users u ON u.id=a.user_id JOIN mail_targets t ON t.id=a.imap_target LEFT JOIN inbox_preferences p ON p.owner_id=a.user_id WHERE NOT a.revoked AND u.active AND NOT t.revoked AND a.auth_provider<>'google' AND a.service_id IS NULL AND NOT lumen_sign_in_ended(a.id,'mail') AND coalesce((p.payload->>'poll_minutes')::int,5)>0 ORDER BY a.id")
            .fetch_all(&self.pool)
            .await?)
    }
    pub(crate) async fn inbox_sync_enqueue(&self) -> Result<bool, Error> {
        sqlx::query("INSERT INTO inbox_sync_state(account_id,user_id) SELECT a.id,a.user_id FROM mail_accounts a JOIN users u ON u.id=a.user_id LEFT JOIN inbox_preferences p ON p.owner_id=a.user_id WHERE NOT a.revoked AND u.active AND a.auth_provider<>'google' AND coalesce((p.payload->>'poll_minutes')::int,5)>0 AND NOT EXISTS(SELECT 1 FROM inbox_sync_state s WHERE s.account_id=a.id) ORDER BY a.id LIMIT 100 ON CONFLICT DO NOTHING").execute(&self.pool).await?;
        Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_sync_state s JOIN mail_accounts a ON a.id=s.account_id JOIN users u ON u.id=s.user_id LEFT JOIN inbox_preferences p ON p.owner_id=s.user_id WHERE s.next_due<=now() AND NOT a.revoked AND u.active AND a.auth_provider<>'google' AND NOT lumen_sign_in_ended(a.id,'mail') AND (s.requested OR coalesce((p.payload->>'poll_minutes')::int,5)>0))").fetch_one(&self.pool).await?)
    }
    /// The people with a resting account of the former Google sign-in who have not heard of it (`key`), or who have a
    /// mail released on one.
    pub(crate) async fn moved_people(&self, key: &str) -> Result<Vec<Uuid>, Error> {
        Ok(sqlx::query_scalar("SELECT a.user_id FROM mail_accounts a JOIN users u ON u.id=a.user_id WHERE NOT a.revoked AND u.active AND a.auth_provider='google' AND (NOT EXISTS(SELECT 1 FROM notifications n WHERE n.user_id=a.user_id AND n.source_key=$1) OR EXISTS(SELECT 1 FROM mail_drafts d WHERE d.account_id=a.id AND d.state IN ('queued','scheduled'))) UNION SELECT a.user_id FROM calendar_accounts a JOIN users u ON u.id=a.user_id WHERE NOT a.revoked AND u.active AND a.provider='google' AND a.service_id IS NULL AND NOT EXISTS(SELECT 1 FROM notifications n WHERE n.user_id=a.user_id AND n.source_key=$1) LIMIT 100").bind(key).fetch_all(&self.pool).await?)
    }
}
