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
    // The cipher is the push token's or the VoIP token's; only the one Apple rejected goes.
    sqlx::query("UPDATE mobile_push_tokens SET token_cipher=NULLIF(token_cipher,$2),voip_cipher=NULLIF(voip_cipher,$2),revision=revision+1,updated=clock_timestamp() WHERE device_id=$1 AND (token_cipher=$2 OR voip_cipher=$2)")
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

/// How many seconds the meeting of a Mitteilung still rings (`origin.ring`, set where mute, Ruhezeit and "Ruhe bis"
/// let it ring at all).
fn ringing(notice: &Value) -> Option<i64> {
    let end = notice["origin"]["ring"]
        .as_str()?
        .parse::<jiff::Timestamp>()
        .ok()?;
    let left = end.as_second() - jiff::Timestamp::now().as_second();
    (left > 0).then_some(left)
}

/// What rings an iPhone for a meeting: who calls, the group, and where the meeting is. `None` where it does not ring.
async fn call(
    tx: &mut RequestTransaction,
    notice: &Value,
    id: i64,
    origin: &str,
) -> Result<Option<Value>, ApiError> {
    if ringing(notice).is_none() || notice["push_mode"] == "digest" {
        return Ok(None);
    }
    let Some(row): Option<(Uuid, Option<String>)> = sqlx::query_as("SELECT m.created_by,CASE WHEN c.kind='group' THEN c.name END FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE m.id=$1::text::uuid AND m.ended IS NULL")
        .bind(notice["origin"]["meeting"].as_str())
        .fetch_optional(tx.connection())
        .await?
    else {
        return Ok(None);
    };
    let caller = crate::chat::names(tx).await?.remove(&row.0);
    Ok(Some(
        json!({"meeting":notice["origin"]["meeting"],"chat":notice["origin"]["id"],"caller":caller,"title":row.1,"lumen_notification_id":id.to_string(),"lumen_origin":origin}),
    ))
}

/// What the phone is sent for a Mitteilung. A meeting that still rings gets the category under which the app offers
/// "Annehmen" and "Später". `unread` is the number the app itself counts for the person (0 empties the icon).
fn payload(notice: &Value, id: i64, alert: &str, origin: &str, unread: i64) -> Value {
    let mut payload = json!({"aps":{"alert":alert,"sound":"default","badge":unread},"lumen_notification_id":id.to_string(),"lumen_origin":origin});
    if ringing(notice).is_some() {
        payload["aps"]["category"] = json!("lumen_ring");
    }
    payload
}

const FIXED: &str = "Lumen: Neue Mitteilungen warten auf dich.";
/// The longest name the hint gives Apple: the longest a chat may be called.
const NAME: usize = 60;

/// A name as the lock screen shows it: on one line, at most `NAME` letters, cut with "…".
fn shown(name: &str) -> String {
    let flat = name
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect::<String>();
    let one = flat.split_whitespace().collect::<Vec<_>>().join(" ");
    if one.chars().count() <= NAME {
        return one;
    }
    let cut = one.chars().take(NAME - 1).collect::<String>();
    format!("{}…", cut.trim_end())
}

/// The words of the hint. About a message of a chat it says where (a group) or from whom (a direct chat), about a
/// meeting who calls; never what was written. A digest, every other kind and a chat she is no longer in say
/// the fixed sentence. The chat is read as it is now: a renamed one has its new name.
async fn alert(
    tx: &mut RequestTransaction,
    notice: &Value,
    english: bool,
) -> Result<String, ApiError> {
    let fixed = || crate::english::say(english, FIXED);
    let key = notice["source_key"].as_str().unwrap_or_default();
    let origin = &notice["origin"];
    let Some(chat) = origin["id"].as_str().and_then(|v| v.parse::<Uuid>().ok()) else {
        return Ok(fixed());
    };
    if notice["push_mode"] == "digest"
        || notice["kind"] != "message"
        || origin["kind"] != "chat"
        || !(key.starts_with("chat:") || key.starts_with("meeting:"))
    {
        return Ok(fixed());
    }
    let Some((group, name, other)): Option<(bool, String, Option<Uuid>)> = sqlx::query_as("SELECT c.kind='group',c.name,(SELECT o.user_id FROM chat_members o WHERE o.chat_id=c.id AND o.user_id<>lumen_uid() ORDER BY o.joined,o.user_id LIMIT 1) FROM chats c JOIN chat_members me ON me.chat_id=c.id AND me.user_id=lumen_uid() WHERE c.id=$1")
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?
    else {
        return Ok(fixed());
    };
    let (who, what) = if key.starts_with("meeting:") {
        let Some((caller, set)): Option<(Uuid, bool)> = sqlx::query_as("SELECT created_by,starts IS NOT NULL FROM chat_meetings WHERE id=$1::text::uuid AND chat_id=$2 AND ended IS NULL")
            .bind(origin["meeting"].as_str())
            .bind(chat)
            .fetch_optional(tx.connection())
            .await?
        else {
            return Ok(fixed());
        };
        (caller, Some(if set { "angesetzt" } else { "gestartet" }))
    } else {
        let Some(other) = other else {
            return Ok(fixed());
        };
        (other, None)
    };
    // A direct chat names the other person and a meeting who calls; a group names itself.
    let person = if group && what.is_none() {
        None
    } else {
        crate::chat::names(tx)
            .await?
            .remove(&who)
            .map(|v| shown(&v))
            .filter(|v| !v.is_empty())
    };
    let name = shown(&name);
    let text = match (what, group, person) {
        (None, true, _) => format!("Neue Nachricht in „{name}“"),
        (None, false, Some(person)) => format!("Neue Nachricht von {person}"),
        (Some(what), _, Some(person)) => format!("{person} hat eine Besprechung {what}"),
        (_, _, None) => return Ok(fixed()),
    };
    Ok(format!("Lumen: {}", crate::english::say(english, &text)))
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
    let english = crate::english::chosen(&mut tx).await?;
    let alert = alert(&mut tx, &initial, english).await?;
    // One number for every phone of her, counted once: the one the app shows.
    let unread = crate::notifications::unread(&mut tx).await?;
    let origin = db.origin().trim_end_matches('/').to_lowercase();
    let call = call(&mut tx, &initial, id, &origin).await?;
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
        let Some(voip) = tx.lock_push_recipient(device, &cipher, false).await? else {
            deferred = true;
            continue;
        };
        // A meeting that rings reaches a phone with a VoIP token as a call instead of the hint. Where the call does
        // not go through, the hint follows at once.
        let mut rejected = None;
        if let Some(call) = &call
            && let Some(left) = ringing(&current)
            && let Some(voip) = voip
            && let Some(ring_token) = token(&voip)
        {
            let mut payload = call.clone();
            payload["seconds"] = json!(left);
            match transport.ring(&ring_token, &payload, (id, device)).await {
                Delivery::Accepted => {
                    tx.commit().await?;
                    accepted = true;
                    continue;
                }
                Delivery::InvalidToken => rejected = Some(voip),
                Delivery::Deferred => {}
            }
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
        let result = transport
            .send(
                &token,
                &payload(&current, id, &alert, &origin, unread),
                initial["expires"].as_i64().unwrap_or(0),
                &collapse,
            )
            .await;
        tx.commit().await?;
        if let Some(voip) = rejected {
            invalidate(db, user, device, &voip).await?;
        }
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
        if tx
            .lock_push_recipient(device, &cipher, true)
            .await?
            .is_none()
        {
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
