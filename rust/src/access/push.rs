//! Cross-account work discovery is restricted to pending hints; contents are read under owner RLS.
use super::{Database, Error, RequestTransaction};
use serde_json::Value;
use sqlx::{
    ConnectOptions, PgPool,
    postgres::{PgListener, PgPoolOptions},
    types::Json,
};
use std::{str::FromStr, time::Duration};
use uuid::Uuid;

impl Database {
    /// A connection of its own, outside the request pool: for the listeners and the sender of the commit hints.
    pub(crate) async fn side_pool(&self) -> Result<PgPool, Error> {
        let options = sqlx::postgres::PgConnectOptions::from_str(&self.storage_url)?
            .disable_statement_logging();
        Ok(PgPoolOptions::new()
            .max_connections(1)
            .acquire_timeout(Duration::from_secs(2))
            .connect_with(options)
            .await?)
    }

    /// A connection of its own to listen on, outside the request pool: for push work and for open event streams.
    pub(crate) async fn push_listener(&self) -> Result<(PgPool, PgListener), Error> {
        let pool = self.side_pool().await?;
        let listener = PgListener::connect_with(&pool).await?;
        Ok((pool, listener))
    }

    pub(crate) async fn push_candidates(&self, after: i64) -> Result<Vec<(i64, Uuid)>, Error> {
        sqlx::query("UPDATE notifications SET push_pending=false WHERE push_pending AND (read OR archived OR resolved OR push_after<clock_timestamp()-interval '24 hours' AND lumen_deliverable(user_id,origin,push_after)<clock_timestamp()-interval '24 hours')")
            .execute(&self.pool).await?;
        Ok(sqlx::query_as("SELECT n.id,n.user_id FROM notifications n JOIN users u ON u.id=n.user_id AND u.active WHERE n.push_pending AND n.id>$1 AND n.visible_after<=clock_timestamp() AND n.push_after<=clock_timestamp() AND (n.snoozed_until IS NULL OR n.snoozed_until<=clock_timestamp()) ORDER BY n.id LIMIT 20")
            .bind(after).fetch_all(&self.pool).await?)
    }

    pub(crate) async fn push_vault_candidates(
        &self,
        after: Uuid,
        kind: &str,
    ) -> Result<Vec<(Uuid, Uuid, String)>, Error> {
        Ok(sqlx::query_as("SELECT id,user_id,kind FROM (SELECT r.id,r.user_id,'unlock'::text kind FROM vault_unlock_requests r JOIN users u ON u.id=r.user_id AND u.active WHERE r.state='pending' AND r.expires>clock_timestamp() UNION ALL SELECT r.id,r.user_id,'use'::text kind FROM vault_use_requests r JOIN users u ON u.id=r.user_id AND u.active WHERE r.state='pending' AND r.expires>clock_timestamp()) q WHERE (id,kind)>($1,$2) ORDER BY id,kind LIMIT 20")
            .bind(after).bind(kind).fetch_all(&self.pool).await?)
    }
}

impl RequestTransaction {
    /// `None` where the phone takes nothing now; else its VoIP token, if it may be rung for a meeting.
    pub(crate) async fn lock_push_recipient(
        &mut self,
        device: Uuid,
        cipher: &str,
        vault: bool,
    ) -> Result<Option<Option<String>>, Error> {
        let user = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        // Hints retry via push_pending instead of blocking a device revocation or token rotation.
        let checked:Result<Option<Option<String>>,sqlx::Error> = sqlx::query_scalar("SELECT CASE WHEN 'chat'=ANY(d.capabilities) THEN p.voip_cipher END FROM mobile_push_tokens p JOIN devices d ON d.id=p.device_id JOIN users u ON u.id=p.user_id JOIN sessions s ON s.token_hash=p.session_hash WHERE p.user_id=$1 AND p.device_id=$2 AND p.token_cipher=$3 AND p.device_id IN (SELECT device_id FROM lumen_mobile_notification_recipients()) AND (NOT $4 OR p.device_id IN (SELECT device_id FROM lumen_mobile_push_recipients())) FOR SHARE OF p,d,u,s SKIP LOCKED")
            .bind(user).bind(device).bind(cipher).bind(vault).fetch_optional(self.connection()).await;
        let restored = sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await;
        let found = checked?;
        restored?;
        let Some(voip) = found else {
            return Ok(None);
        };
        // Confirm the current binding after taking the available row locks.
        let current:bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM lumen_mobile_notification_recipients() p WHERE p.device_id=$1 AND p.token_cipher=$2) AND (NOT $3 OR EXISTS(SELECT 1 FROM lumen_mobile_push_recipients() p WHERE p.device_id=$1 AND p.token_cipher=$2))")
            .bind(device).bind(cipher).bind(vault).fetch_one(self.connection()).await?;
        Ok(current.then_some(voip))
    }

    pub(crate) async fn pending_push(&mut self, id: i64) -> Result<Option<Value>, Error> {
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(n)||jsonb_build_object('expires',extract(epoch FROM lumen_deliverable(n.user_id,n.origin,n.push_after)+interval '24 hours')::bigint) FROM notifications n LEFT JOIN notification_preferences p ON p.user_id=n.user_id WHERE n.id=$1 AND (NOT n.proactive OR p.proactive_push) AND n.push_pending AND lumen_quiet_until(n.origin) IS NULL AND NOT n.read AND NOT n.archived AND NOT n.resolved AND n.visible_after<=clock_timestamp() AND n.push_after<=clock_timestamp() AND lumen_deliverable(n.user_id,n.origin,n.push_after)>clock_timestamp()-interval '24 hours' AND (n.kind='reminder' OR lumen_deliverable(n.user_id,n.origin,n.visible_after)>clock_timestamp()-interval '24 hours') AND (n.snoozed_until IS NULL OR n.snoozed_until<=clock_timestamp()) AND (n.origin->>'kind' IS DISTINCT FROM 'project' OR NOT n.origin ? 'item_id' OR lumen_project_task_reminder_current(n.id))")
            .bind(id).fetch_optional(self.connection()).await?;
        Ok(row.map(|v| v.0))
    }
}
