//! Cross-account work discovery is restricted to pending hints; contents are read under owner RLS.
use super::{Database, Error, RequestTransaction};
use crate::api::ApiError;
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use ring::{
    rand::SystemRandom,
    signature::{ECDSA_P256_SHA256_FIXED_SIGNING, EcdsaKeyPair, KeyPair},
};
use serde_json::Value;
use sqlx::{
    ConnectOptions, PgPool,
    postgres::{PgListener, PgNotification, PgPoolOptions},
    types::Json,
};
use std::time::Duration;
use uuid::Uuid;

/// How long a listener may hear nothing before its session is asked, and how long the answer may take.
const QUIET: Duration = Duration::from_millis(if cfg!(test) { 500 } else { 30_000 });
const ANSWER: Duration = Duration::from_millis(if cfg!(test) { 2_000 } else { 5_000 });

/// The next notification, or `None` once the listener's connection no longer serves. A listener only reads: the
/// database gives up a session that went silent (`connect_options`), its goodbye is lost in the same silence, and this
/// side would wait for ever. So a quiet one is asked. What arrives while it is asked is kept for the next call.
pub(crate) async fn heard(
    listener: &mut PgListener,
) -> Result<Option<PgNotification>, sqlx::Error> {
    loop {
        if let Ok(heard) = tokio::time::timeout(QUIET, listener.try_recv()).await {
            return heard;
        }
        let asked = sqlx::query("SELECT 1").execute(&mut *listener);
        if !matches!(tokio::time::timeout(ANSWER, asked).await, Ok(Ok(_))) {
            return Ok(None);
        }
    }
}

/// Closes a side pool whose connection may have gone silent. What still holds that connection (a listener's goodbye,
/// the pool's own check of it) ends only once TCP gives up, and `close` would wait for it. The pool counts as closed
/// from the call on.
pub async fn hang_up(pool: PgPool) {
    let _ = tokio::time::timeout(Duration::from_secs(2), pool.close()).await;
}

impl Database {
    /// A connection of its own, outside the request pool: for the listeners and the sender of the commit hints.
    pub async fn side_pool(&self) -> Result<PgPool, Error> {
        let options = super::connect_options(&self.storage_url)?.disable_statement_logging();
        Ok(PgPoolOptions::new()
            .max_connections(1)
            .acquire_timeout(Duration::from_secs(2))
            .connect_with(options)
            .await?)
    }

    /// A connection of its own to listen on, outside the request pool: for push work and for open event streams.
    pub(crate) async fn push_listener(&self) -> Result<(PgPool, PgListener), Error> {
        let pool = self.side_pool().await?;
        let mut listener = PgListener::connect_with(&pool).await?;
        // A lost connection ends the listening; whoever listens starts anew and looks up what went unheard.
        listener.eager_reconnect(false);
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

impl Database {
    /// The server's own key pair for Web Push (RFC 8292), made at the first use and kept: the public key as
    /// `pushManager.subscribe` takes it, the private one as PKCS#8.
    pub(crate) async fn web_push_key(
        &self,
    ) -> Result<(String, zeroize::Zeroizing<Vec<u8>>), ApiError> {
        let read = || {
            sqlx::query_as::<_, (String, String)>(
                "SELECT public_key,private_cipher FROM web_push_key",
            )
            .fetch_optional(&self.pool)
        };
        let (public, cipher) = match read().await.map_err(Error::from)? {
            Some(found) => found,
            None => {
                let random = SystemRandom::new();
                let algorithm = &ECDSA_P256_SHA256_FIXED_SIGNING;
                let made = EcdsaKeyPair::generate_pkcs8(algorithm, &random)
                    .map_err(|_| Error::Database)?;
                let pair = EcdsaKeyPair::from_pkcs8(algorithm, made.as_ref(), &random)
                    .map_err(|_| Error::Database)?;
                sqlx::query("INSERT INTO web_push_key(public_key,private_cipher) VALUES($1,$2) ON CONFLICT DO NOTHING")
                    .bind(URL_SAFE_NO_PAD.encode(pair.public_key().as_ref()))
                    .bind(crate::file_storage::encrypt_config(made.as_ref())?)
                    .execute(&self.pool)
                    .await
                    .map_err(Error::from)?;
                read().await.map_err(Error::from)?.ok_or(Error::Database)?
            }
        };
        Ok((public, crate::file_storage::decrypt_secret(&cipher)?))
    }

    /// Whether any browser is switched on: without one and without APNs the sender has nobody to send to.
    pub(crate) async fn web_push_any(&self) -> Result<bool, Error> {
        Ok(
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM web_push_subscriptions)")
                .fetch_one(&self.pool)
                .await?,
        )
    }
}

impl RequestTransaction {
    /// Whether a browser takes a message now: its subscription and its session are there and nobody is ending them.
    /// Nothing stays held while its push service is asked, which may take long: a logout during that can still get
    /// the one message that is on its way.
    pub(crate) async fn web_push_live(
        &mut self,
        session: &str,
        cipher: &str,
    ) -> Result<bool, Error> {
        let user = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        let held: Result<Option<i32>, sqlx::Error> = sqlx::query_scalar("SELECT 1 FROM web_push_subscriptions w JOIN users u ON u.id=w.user_id JOIN sessions s ON s.token_hash=w.session_hash WHERE w.user_id=$1 AND w.session_hash=$2 AND w.subscription_cipher=$3 AND u.active AND s.device_id IS NULL FOR SHARE OF w,u,s SKIP LOCKED")
            .bind(user).bind(session).bind(cipher).fetch_optional(self.connection()).await;
        let restored = sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await;
        let held = held?;
        restored?;
        Ok(held.is_some())
    }

    /// `None` where the phone takes nothing now; else whether it may use the chat, and then its VoIP token, if it has
    /// one to be rung with for a meeting, and the address registered by this phone.
    pub(crate) async fn lock_push_recipient(
        &mut self,
        device: Uuid,
        cipher: &str,
        vault: bool,
    ) -> Result<Option<(bool, Option<String>, String)>, Error> {
        let user = self.session.id;
        sqlx::query("RESET ROLE").execute(self.connection()).await?;
        // Hints retry via push_pending instead of blocking a device revocation or token rotation.
        let checked:Result<Option<(bool, Option<String>, String)>,sqlx::Error> = sqlx::query_as("SELECT 'chat'=ANY(d.capabilities),CASE WHEN 'chat'=ANY(d.capabilities) THEN p.voip_cipher END,p.server_address FROM mobile_push_tokens p JOIN devices d ON d.id=p.device_id JOIN users u ON u.id=p.user_id JOIN sessions s ON s.token_hash=p.session_hash WHERE p.user_id=$1 AND p.device_id=$2 AND p.token_cipher=$3 AND p.device_id IN (SELECT device_id FROM lumen_mobile_notification_recipients()) AND (NOT $4 OR p.device_id IN (SELECT device_id FROM lumen_mobile_push_recipients())) FOR SHARE OF p,d,u,s SKIP LOCKED")
            .bind(user).bind(device).bind(cipher).bind(vault).fetch_optional(self.connection()).await;
        let restored = sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(self.connection())
            .await;
        let found = checked?;
        restored?;
        let Some(phone) = found else {
            return Ok(None);
        };
        // Confirm the current binding after taking the available row locks.
        let current:bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM lumen_mobile_notification_recipients() p WHERE p.device_id=$1 AND p.token_cipher=$2) AND (NOT $3 OR EXISTS(SELECT 1 FROM lumen_mobile_push_recipients() p WHERE p.device_id=$1 AND p.token_cipher=$2))")
            .bind(device).bind(cipher).bind(vault).fetch_one(self.connection()).await?;
        Ok(current.then_some(phone))
    }

    pub(crate) async fn pending_push(&mut self, id: i64) -> Result<Option<Value>, Error> {
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(n)||jsonb_build_object('expires',extract(epoch FROM lumen_deliverable(n.user_id,n.origin,n.push_after)+interval '24 hours')::bigint) FROM notifications n LEFT JOIN notification_preferences p ON p.user_id=n.user_id WHERE n.id=$1 AND (NOT n.proactive OR p.proactive_push) AND n.push_pending AND lumen_quiet_until(n.origin) IS NULL AND NOT n.read AND NOT n.archived AND NOT n.resolved AND n.visible_after<=clock_timestamp() AND n.push_after<=clock_timestamp() AND lumen_deliverable(n.user_id,n.origin,n.push_after)>clock_timestamp()-interval '24 hours' AND (n.kind='reminder' OR lumen_deliverable(n.user_id,n.origin,n.visible_after)>clock_timestamp()-interval '24 hours') AND (n.snoozed_until IS NULL OR n.snoozed_until<=clock_timestamp()) AND (n.origin->>'kind' IS DISTINCT FROM 'project' OR NOT n.origin ? 'item_id' OR lumen_project_task_reminder_current(n.id))")
            .bind(id).fetch_optional(self.connection()).await?;
        Ok(row.map(|v| v.0))
    }
}
