//! One bounded native sender. PostgreSQL hints wake it; stored requests and live rights are authority.
use crate::{
    access::{Database, RequestTransaction},
    api::ApiError,
    push_provider::{Delivery, Transport},
};
use serde_json::{Value, json};
use sqlx::{postgres::PgListener, types::Json};
use std::{
    collections::HashMap,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tokio::sync::{Notify, oneshot};
use uuid::Uuid;

async fn current_notice(tx: &mut RequestTransaction, id: i64) -> Result<Option<Value>, ApiError> {
    let Some(row) = tx.pending_push(id).await? else {
        return Ok(None);
    };
    if !crate::notification_sources::calendar_active(tx, std::slice::from_ref(&row))
        .await?
        .contains(&id)
    {
        return Ok(None);
    }
    Ok(Some(row))
}

async fn invalidate(db: &Database, user: Uuid, device: Uuid, cipher: &str) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("mobile-push:{device}"))
        .execute(tx.connection())
        .await?;
    sqlx::query("UPDATE mobile_push_tokens SET token_cipher=NULL,revision=revision+1,updated=clock_timestamp() WHERE device_id=$1 AND token_cipher=$2")
        .bind(device).bind(cipher).execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(())
}

fn token(cipher: &str) -> Option<zeroize::Zeroizing<String>> {
    let plain = crate::file_storage::decrypt_secret(cipher).ok()?;
    std::str::from_utf8(&plain)
        .ok()
        .map(|v| zeroize::Zeroizing::new(v.to_owned()))
}

async fn notify(
    db: &Database,
    transport: &mut Transport,
    user: Uuid,
    id: i64,
) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    let Some(initial) = current_notice(&mut tx, id).await? else {
        return Ok(());
    };
    let snapshots: Vec<Json<Value>> = if initial["push_mode"] == "digest" {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'state_revision',state_revision,'push_after',push_after,'push_mode',push_mode) FROM notifications WHERE user_id=lumen_uid() AND push_pending AND push_mode='digest' AND push_after=$1::text::timestamptz ORDER BY id LIMIT 500")
            .bind(initial["push_after"].as_str()).fetch_all(tx.connection()).await?
    } else {
        vec![Json(initial.clone())]
    };
    let recipients: Vec<(Uuid, String)> = sqlx::query_as(
        "SELECT device_id,token_cipher FROM lumen_mobile_notification_recipients() LIMIT 20",
    )
    .fetch_all(tx.connection())
    .await?;
    let alert = crate::english::say(
        crate::english::chosen(&mut tx).await?,
        "Lumen: Neue Mitteilungen warten auf dich.",
    );
    tx.commit().await?;
    let mut accepted = false;
    let mut deferred = false;
    for (device, cipher) in recipients {
        let mut tx = db.mcp_actor(user).await?;
        let Some(current) = current_notice(&mut tx, id).await? else {
            return Ok(());
        };
        if ["state_revision", "push_after", "push_mode"]
            .iter()
            .any(|key| current[key] != initial[key])
        {
            return Ok(());
        }
        if !tx.lock_push_recipient(device, &cipher, false).await? {
            deferred = true;
            continue;
        }
        let Some(token) = token(&cipher) else {
            deferred = true;
            continue;
        };
        let collapse = if initial["push_mode"] == "digest" {
            format!(
                "lumen-digest-{}",
                initial["expires"].as_i64().unwrap_or(86400) - 86400
            )
        } else {
            format!("lumen-notification-{id}")
        };
        let result=transport.send(&token,&json!({"aps":{"alert":alert,"sound":"default"},"lumen_notification_id":id.to_string(),"lumen_origin":db.origin().trim_end_matches('/').to_lowercase()}),initial["expires"].as_i64().unwrap_or(0),&collapse).await;
        tx.commit().await?;
        match result {
            Delivery::Accepted => accepted = true,
            Delivery::InvalidToken => invalidate(db, user, device, &cipher).await?,
            Delivery::Deferred => deferred = true,
        }
    }
    if accepted && !deferred {
        let mut tx = db.mcp_actor(user).await?;
        for row in snapshots {
            sqlx::query("UPDATE notifications SET push_pending=false WHERE user_id=lumen_uid() AND id=$1 AND state_revision=$2 AND push_after=$3::text::timestamptz AND push_mode=$4")
                .bind(row.0["id"].as_i64()).bind(row.0["state_revision"].as_i64()).bind(row.0["push_after"].as_str()).bind(row.0["push_mode"].as_str()).execute(tx.connection()).await?;
        }
        tx.commit().await?;
    }
    Ok(())
}

async fn vault_live(
    tx: &mut RequestTransaction,
    kind: &str,
    id: Uuid,
    origin: &str,
) -> Result<Option<i64>, ApiError> {
    if kind == "unlock" {
        Ok(sqlx::query_scalar("SELECT extract(epoch FROM r.expires)::bigint FROM vault_unlock_requests r JOIN vault_versions v ON v.id=r.version_id AND v.current JOIN LATERAL lumen_vault_unlock_session(r.requester_session,$2) s ON s.device_id IS NOT DISTINCT FROM r.requester_device AND s.permissions_revision IS NOT DISTINCT FROM r.requester_revision WHERE r.id=$1 AND r.state='pending' AND r.expires>clock_timestamp()")
            .bind(id).bind(origin).fetch_optional(tx.connection()).await?)
    } else {
        Ok(sqlx::query_scalar("SELECT extract(epoch FROM r.expires)::bigint FROM vault_use_requests r JOIN vault_catalogues c ON c.user_id=r.user_id AND c.scope=r.scope AND c.version_id=r.version_id WHERE r.id=$1 AND r.state='pending' AND r.expires>clock_timestamp() AND EXISTS(SELECT 1 FROM jsonb_array_elements(c.entries) e WHERE e->>'id'=r.entry_id AND e->>'origin'=r.origin AND (e->>'kind'='token' OR (r.action->>'kind'='http' AND e->>'kind'='login'))) AND ((r.scope='personal' AND EXISTS(SELECT 1 FROM vault_versions v WHERE v.id=r.version_id AND v.current)) OR EXISTS(SELECT 1 FROM shared_vault_versions v WHERE 'shared/'||v.vault_id::text=r.scope AND v.id=r.version_id AND v.current))")
            .bind(id).fetch_optional(tx.connection()).await?)
    }
}

async fn vault(
    db: &Database,
    transport: &mut Transport,
    user: Uuid,
    id: Uuid,
    kind: &str,
) -> Result<Option<i64>, ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    let Some(expiry) = vault_live(&mut tx, kind, id, db.origin()).await? else {
        return Ok(None);
    };
    let recipients: Vec<(Uuid, String)> = sqlx::query_as(
        "SELECT device_id,token_cipher FROM lumen_mobile_push_recipients() LIMIT 20",
    )
    .fetch_all(tx.connection())
    .await?;
    let english = crate::english::chosen(&mut tx).await?;
    tx.commit().await?;
    let mut accepted = false;
    let mut deferred = false;
    for (device, cipher) in recipients {
        let mut tx = db.mcp_actor(user).await?;
        if vault_live(&mut tx, kind, id, db.origin()).await?.is_none() {
            return Ok(Some(expiry));
        }
        if !tx.lock_push_recipient(device, &cipher, true).await? {
            deferred = true;
            continue;
        }
        let Some(token) = token(&cipher) else {
            deferred = true;
            continue;
        };
        let (field, message) = if kind == "unlock" {
            (
                "lumen_vault_unlock_request",
                "Lumen: Eine Entsperranfrage wartet auf deine Erlaubnis.",
            )
        } else {
            (
                "lumen_vault_use_request",
                "Lumen: Eine Vault-Werkzeuganfrage wartet auf deine Erlaubnis.",
            )
        };
        let mut payload =
            json!({"aps":{"alert":crate::english::say(english, message),"sound":"default"}});
        payload[field] = json!(id);
        let result = transport
            .send(
                &token,
                &payload,
                expiry,
                &format!("lumen-vault-{kind}-{id}"),
            )
            .await;
        tx.commit().await?;
        match result {
            Delivery::Accepted => accepted = true,
            Delivery::InvalidToken => invalidate(db, user, device, &cipher).await?,
            Delivery::Deferred => deferred = true,
        }
    }
    Ok((accepted && !deferred).then_some(expiry))
}

#[derive(Default)]
struct Sender {
    transport: Transport,
    after_notice: i64,
    after_vault: Uuid,
    after_vault_kind: String,
    sent: HashMap<(Uuid, String), i64>,
}

impl Sender {
    async fn poll(&mut self, db: &Database) -> Result<(), ApiError> {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs() as i64;
        self.sent.retain(|_, expiry| *expiry > now);
        let notices = db.push_candidates(self.after_notice).await?;
        self.after_notice = notices.last().map(|v| v.0).unwrap_or(0);
        for (id, user) in notices {
            if notify(db, &mut self.transport, user, id).await.is_err() {
                eprintln!("lumen.push.notification.deferred");
            }
        }
        let requests = db
            .push_vault_candidates(self.after_vault, &self.after_vault_kind)
            .await?;
        self.after_vault = requests.last().map(|v| v.0).unwrap_or_default();
        self.after_vault_kind = requests.last().map(|v| v.2.clone()).unwrap_or_default();
        for (id, user, kind) in requests {
            if self.sent.contains_key(&(id, kind.clone())) {
                continue;
            }
            match vault(db, &mut self.transport, user, id, &kind).await {
                Ok(Some(expiry)) => {
                    if self.sent.len() >= 512
                        && let Some(key) = self
                            .sent
                            .iter()
                            .min_by_key(|(_, v)| *v)
                            .map(|(key, _)| key.clone())
                    {
                        self.sent.remove(&key);
                    }
                    self.sent.insert((id, kind), expiry);
                }
                Ok(None) => {}
                Err(_) => eprintln!("lumen.push.vault.deferred"),
            }
        }
        Ok(())
    }
}

async fn lead(
    db: &Database,
    sender: &mut Sender,
    listener: &mut PgListener,
) -> Result<(), ApiError> {
    let leader: bool = sqlx::query_scalar(
        "SELECT pg_try_advisory_lock(hashtextextended('lumen-vault-use-push',0))",
    )
    .fetch_one(&mut *listener)
    .await?;
    if !leader {
        tokio::time::sleep(Duration::from_secs(2)).await;
        return Ok(());
    }
    listener.eager_reconnect(false);
    listener
        .listen_all(["lumen_vault_use", "lumen_vault_unlock", "lumen_push"])
        .await?;
    // Coalesce arbitrary database hints into one permit; a lost listener cancels the sender.
    let hints = Notify::new();
    let listen = async {
        loop {
            match listener.try_recv().await? {
                Some(_) => hints.notify_one(),
                None => return Ok::<(), ApiError>(()),
            }
        }
    };
    let send = async {
        loop {
            if crate::push_provider::load().is_none() {
                sender.transport = Transport::default();
                return Ok::<(), ApiError>(());
            }
            sender.poll(db).await?;
            let _ = tokio::time::timeout(Duration::from_secs(15), hints.notified()).await;
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
    };
    tokio::select! { result=listen=>result,result=send=>result }
}

/// The API owns this task and drains its dedicated leader connection before closing its pool.
pub async fn run(db: Database, mut stopped: oneshot::Receiver<()>) {
    let mut sender = Sender::default();
    loop {
        if crate::push_provider::load().is_none() {
            sender.transport = Transport::default();
            tokio::select! { _=&mut stopped=>return, _=tokio::time::sleep(Duration::from_secs(2))=>{} }
            continue;
        }
        let opened = tokio::select! { _=&mut stopped=>return, result=db.push_listener()=>result };
        if let Ok((pool, mut listener)) = opened {
            let stopping = tokio::select! { _=&mut stopped=>true, result=lead(&db,&mut sender,&mut listener)=>{
                if result.is_err() { eprintln!("lumen.push.listener.reconnecting"); }
                false
            }};
            let _ = tokio::time::timeout(
                Duration::from_secs(2),
                sqlx::query("SELECT pg_advisory_unlock_all()").execute(&mut listener),
            )
            .await;
            drop(listener);
            pool.close().await;
            if stopping {
                return;
            }
        } else {
            eprintln!("lumen.push.listener.reconnecting");
        }
        tokio::select! { _=&mut stopped=>return, _=tokio::time::sleep(Duration::from_secs(2))=>{} }
    }
}

#[cfg(test)]
mod tests;
