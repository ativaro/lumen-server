//! One bounded native sender. PostgreSQL hints wake it; stored requests and live rights are authority. Her phones
//! (APNs) and the browsers she switched on (Web Push, `web_push`) are recipients of the same Mitteilung. Phones are
//! told one after the other in the sender's own step; browsers in tasks of their own, so that no push service, a
//! stranger's address, keeps a phone or another browser waiting.
use crate::{
    access::{Database, RequestTransaction},
    api::ApiError,
    push_provider::{Delivery, Transport},
    web_push::{Gate, Outcome, Subscription, Vapid},
};
use serde_json::{Value, json};
use sqlx::{postgres::PgListener, types::Json};
use std::{
    collections::{HashMap, HashSet},
    sync::{Arc, Mutex, MutexGuard, PoisonError},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tokio::{
    sync::{Notify, oneshot},
    task::JoinSet,
};
use uuid::Uuid;

async fn current_notice(tx: &mut RequestTransaction, id: i64) -> Result<Option<Value>, ApiError> {
    let Some(mut row) = tx.pending_push(id).await? else {
        return Ok(None);
    };
    crate::notification_sources::chats_left(tx, std::slice::from_mut(&mut row)).await?;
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
        json!({"meeting":notice["origin"]["meeting"],"chat":notice["origin"]["id"],"caller":caller,"title":row.1,"lumen_notification_id":id.to_string()}),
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
/// The second fixed sentence: a question of Lumen or a step that waits for her Erlaubnis, without content or names.
const ASKS: &str = "Lumen hat eine Frage an dich.";
/// The longest name the hint gives Apple: the longest a chat may be called.
const NAME: usize = 60;

/// A name as the lock screen shows it.
fn shown(name: &str) -> String {
    shortened(name, NAME)
}

/// A name or text on one line, at most `most` letters, cut with "…".
pub(crate) fn shortened(text: &str, most: usize) -> String {
    let flat = text
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect::<String>();
    let one = flat.split_whitespace().collect::<Vec<_>>().join(" ");
    if one.chars().count() <= most {
        return one;
    }
    let cut = one.chars().take(most - 1).collect::<String>();
    format!("{}…", cut.trim_end())
}

/// The words of the hint, and the chat it can be answered into: that of a message it names. About a message of a chat
/// it says where (a group) or from whom (a direct chat), about a meeting who calls, and once its time has come
/// (`origin.begun`) where or with whom it has begun; never what was written, nor a meeting's title. A digest,
/// every other kind and a chat she is no longer in say the fixed sentence. The chat is read as it is now: a renamed one
/// has its new name.
async fn alert(
    tx: &mut RequestTransaction,
    notice: &Value,
    english: bool,
) -> Result<(String, Option<Uuid>), ApiError> {
    let fixed = || (crate::english::say(english, FIXED), None);
    let key = notice["source_key"].as_str().unwrap_or_default();
    let origin = &notice["origin"];
    if notice["push_mode"] != "digest"
        && matches!(notice["kind"].as_str(), Some("question" | "decision"))
    {
        return Ok((crate::english::say(english, ASKS), None));
    }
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
    let meant = key.starts_with("meeting:");
    // That somebody is not coming, or that a time of a series is off: who and when is for her to read behind the lock
    // screen.
    if meant && (origin["declined"].is_string() || origin["skipped"].is_string()) {
        return Ok(fixed());
    }
    // That its time has come is said like a message: where, or with whom, and not who calls.
    let begun = meant && origin["begun"] == true;
    // Quiet time may hold it back for hours. Past the meeting's Termin „hat begonnen“ is no news any more.
    if begun
        && sqlx::query("SELECT 1 FROM chat_meetings WHERE id=$1::text::uuid AND chat_id=$2 AND ended IS NULL AND starts>clock_timestamp()-make_interval(mins=>$3::int)")
            .bind(origin["meeting"].as_str())
            .bind(chat)
            .bind(crate::chat_meeting_dates::MINUTES)
            .fetch_optional(tx.connection())
            .await?
            .is_none()
    {
        return Ok(fixed());
    }
    let (who, what) = if meant && !begun {
        let Some((caller, set)): Option<(Uuid, bool)> = sqlx::query_as("SELECT created_by,starts IS NOT NULL FROM chat_meetings WHERE id=$1::text::uuid AND chat_id=$2 AND ended IS NULL")
            .bind(origin["meeting"].as_str())
            .bind(chat)
            .fetch_optional(tx.connection())
            .await?
        else {
            return Ok(fixed());
        };
        let what = match (origin["moved"].is_string(), set) {
            (true, _) => "verschoben",
            (_, true) => "angesetzt",
            _ => "gestartet",
        };
        (caller, Some(what))
    } else {
        // Who the other one is counts between two; a group names itself, also where nobody else is left in it.
        match other {
            Some(other) => (other, None),
            None if group => (tx.session.id, None),
            None => return Ok(fixed()),
        }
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
        (None, true, _) if begun => format!("Besprechung in „{name}“ hat begonnen"),
        (None, false, Some(person)) if begun => {
            format!("Deine Besprechung mit {person} hat begonnen")
        }
        (None, true, _) => format!("Neue Nachricht in „{name}“"),
        (None, false, Some(person)) => format!("Neue Nachricht von {person}"),
        (Some("gestartet"), false, Some(person)) => format!("{person} ruft an"),
        (Some(what), _, Some(person)) => format!("{person} hat eine Besprechung {what}"),
        (_, _, None) => return Ok(fixed()),
    };
    let title = if english && meant {
        crate::english::meeting_title(&text)
    } else {
        crate::english::say(english, &text)
    };
    Ok((format!("Lumen: {title}"), (!meant).then_some(chat)))
}

/// The notice is still the one the sender set out with.
fn unchanged(current: &Value, initial: &Value) -> bool {
    ["state_revision", "push_after", "push_mode"]
        .iter()
        .all(|key| current[key] == initial[key])
}

/// Under this name a push service and a phone replace an undelivered hint with the newer one.
fn collapse(notice: &Value, id: i64) -> String {
    if notice["push_mode"] == "digest" {
        format!(
            "lumen-digest-{}",
            notice["expires"].as_i64().unwrap_or(86400) - 86400
        )
    } else {
        format!("lumen-notification-{id}")
    }
}

/// In a browser a newer message of a chat takes the place of its earlier one; a meeting keeps its own.
fn tag(notice: &Value, id: i64) -> String {
    let origin = &notice["origin"];
    if notice["push_mode"] != "digest"
        && origin["kind"] == "chat"
        && origin["meeting"].is_null()
        && let Some(chat) = origin["id"].as_str()
    {
        format!("lumen-chat-{chat}")
    } else {
        collapse(notice, id)
    }
}

/// What a click on the browser's Mitteilung opens (`web/src/app-routes.ts`).
fn page(notice: &Value) -> String {
    if notice["push_mode"] != "digest"
        && notice["source_key"]
            .as_str()
            .is_some_and(|key| key.starts_with("server-update:"))
    {
        return "/?app=settings&section=updates".into();
    }
    let origin = &notice["origin"];
    let id = |value: &Value| value.as_str().and_then(|v| v.parse::<Uuid>().ok());
    if notice["push_mode"] != "digest" {
        if origin["kind"] == "chat"
            && let Some(chat) = id(&origin["id"])
        {
            let at = if let Some(meeting) = id(&origin["meeting"]) {
                format!("&meeting={meeting}")
            } else if origin["new"] == true {
                "&message=new".into()
            } else {
                origin["item_ref"]
                    .as_str()
                    .and_then(|v| v.parse::<i64>().ok())
                    .map_or_else(String::new, |seq| format!("&message={seq}"))
            };
            return format!("/?app=chat&chat={chat}{at}");
        }
        if origin["kind"] == "service_question"
            && let Some(notice) = notice["id"].as_i64()
        {
            return format!("/?app=notifications&notice={notice}&action=review");
        }
        if origin["kind"] == "inbox_account"
            && let Some(account) = id(&origin["id"])
            && let Some(store @ ("mail" | "calendar" | "contacts")) = origin["item_ref"].as_str()
        {
            return format!("/?app=inbox&account={account}&sign_in={store}");
        }
        if let Some(task) = id(&notice["task_id"])
            && matches!(
                origin["kind"].as_str(),
                None | Some("task" | "service_call")
            )
        {
            // A run of a chat is told there: at her question's message, or in her own window beside the chat.
            if let Some(chat) = id(&origin["chat"]) {
                let at = origin["chat_message"]
                    .as_i64()
                    .map_or_else(|| "lumen".to_owned(), |seq| seq.to_string());
                return format!("/?app=chat&chat={chat}&message={at}");
            }
            return format!("/?app=conversations&task={task}");
        }
    }
    "/?app=notifications".into()
}

/// How many messages are on their way to one push service at once. A service that hangs holds up only its own.
/// no bound over all services, there are at most as many as signed-in browsers; a bound for the server if
/// that ever weighs.
const AT_ONCE: usize = 16;
/// How long a ringing call waits before it asks a busy push service again.
const AGAIN: Duration = Duration::from_secs(5);
/// Longer than a notice can stay open.
const TOLD: Duration = Duration::from_secs(90_000);

/// What the sender and the messages on their way share. Never held across an await.
#[derive(Default)]
struct Shared {
    /// Which session's browser has which state of a notice: a retry for another device does not tell it again.
    told: HashMap<(i64, String, String), Instant>,
    /// Addresses left alone for a while after their push service did not answer or refused.
    paused: HashMap<String, (Instant, u32)>,
    /// The states of notices whose messages are on their way: no other pass takes them up.
    flying: HashSet<(i64, String)>,
}

impl Shared {
    fn pause(&mut self, address: String, least: Duration) {
        let now = Instant::now();
        let entry = self.paused.entry(address).or_insert((now, 0));
        // Messages that were on their way together count as one failure.
        if entry.0 <= now {
            entry.1 = entry.1.saturating_add(1);
        }
        let delay = least.max(Duration::from_secs(30 * (1_u64 << entry.1.min(5))));
        entry.0 = entry.0.max(now + delay.min(Duration::from_secs(900)));
    }
}

fn locked(shared: &Mutex<Shared>) -> MutexGuard<'_, Shared> {
    shared.lock().unwrap_or_else(PoisonError::into_inner)
}

/// The state of a notice: a newer one is another message.
fn state(row: &Value) -> String {
    format!("{}/{}", row["state_revision"], row["push_after"])
}

/// Holds the states of one notice (of all rows of a digest) as long as its messages are on their way.
struct Flight {
    shared: Arc<Mutex<Shared>>,
    states: Vec<(i64, String)>,
}

impl Drop for Flight {
    fn drop(&mut self) {
        let mut shared = locked(&self.shared);
        for state in &self.states {
            shared.flying.remove(state);
        }
    }
}

/// Somebody has it and no phone is still owed it: the notice, or the rows of the digest, are done.
async fn close(db: &Database, user: Uuid, rows: &[Json<Value>]) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    for row in rows {
        sqlx::query("UPDATE notifications SET push_pending=false WHERE user_id=lumen_uid() AND id=$1 AND state_revision=$2 AND push_after=$3::text::timestamptz AND push_mode=$4")
            .bind(row.0["id"].as_i64()).bind(row.0["state_revision"].as_i64()).bind(row.0["push_after"].as_str()).bind(row.0["push_mode"].as_str()).execute(tx.connection()).await?;
    }
    tx.commit().await?;
    Ok(())
}

/// One Mitteilung on its way to her browsers.
struct Message {
    db: Database,
    user: Uuid,
    id: i64,
    initial: Value,
    title: String,
    actions: Option<Value>,
    missed: Option<String>,
    /// A phone did not take it: it stays open for the next pass, so nothing waits here.
    deferred: bool,
    /// Until when it rings.
    until: Option<Instant>,
    vapid: Arc<Vapid>,
    shared: Arc<Mutex<Shared>>,
}

impl Message {
    /// To one browser. `true` if it has this notice. No connection of the database is held while its push service is
    /// asked.
    async fn tell(
        self: Arc<Self>,
        session: String,
        cipher: String,
        subscription: Subscription,
        gate: Arc<Gate>,
    ) -> Result<bool, ApiError> {
        let (address, id) = (subscription.address(), self.id);
        loop {
            let Ok(turn) = gate.free.acquire().await else {
                return Ok(false);
            };
            // A call that rings is asked for also in a pause: the pause is longer than the call.
            if self.until.is_none_or(|end| end <= Instant::now())
                && locked(&self.shared)
                    .paused
                    .get(&address)
                    .is_some_and(|(until, _)| *until > Instant::now())
            {
                return Ok(false);
            }
            // The name is looked up before the database is asked: what it says then is what goes out.
            let outcome = match gate.service(&subscription).await {
                None => Outcome::Later,
                Some(service) => {
                    let mut tx = self.db.mcp_actor(self.user).await?;
                    let Some(current) = current_notice(&mut tx, id).await? else {
                        return Ok(false);
                    };
                    if !unchanged(&current, &self.initial)
                        || !tx.web_push_live(&session, &cipher).await?
                    {
                        return Ok(false);
                    }
                    tx.commit().await?;
                    let ring = ringing(&current);
                    // It stopped ringing meanwhile: the next pass tells it as what it is now.
                    if self.until.is_some() && ring.is_none() {
                        return Ok(false);
                    }
                    // `id`: the open page takes the Mitteilung from the screen once she has read the notice.
                    let mut message = json!({"id":id,"title":self.title,"tag":tag(&current, id),"url":page(&current),"ring":ring.is_some(),"always":subscription.apple()});
                    if ring.is_some() {
                        if let Some(actions) = &self.actions {
                            message["actions"] = actions.clone();
                        }
                        if let Some(missed) = &self.missed {
                            message["missed"] = json!(missed);
                        }
                    }
                    let ttl = ring.unwrap_or_else(|| {
                        current["expires"].as_i64().unwrap_or(0)
                            - jiff::Timestamp::now().as_second()
                    });
                    let topic = collapse(&current, id);
                    self.vapid
                        .send(&subscription, &service, &message, ttl, &topic, 5)
                        .await
                }
            };
            drop(turn);
            match outcome {
                Outcome::Accepted => {
                    let mut shared = locked(&self.shared);
                    shared
                        .told
                        .insert((id, state(&self.initial), session), Instant::now());
                    shared.paused.remove(&address);
                    return Ok(true);
                }
                Outcome::Gone => {
                    locked(&self.shared).paused.remove(&address);
                    let mut tx = self.db.mcp_actor(self.user).await?;
                    // Only the subscription that was asked: one she renewed meanwhile stays.
                    sqlx::query("DELETE FROM web_push_subscriptions WHERE session_hash=$1 AND subscription_cipher=$2")
                        .bind(&session)
                        .bind(&cipher)
                        .execute(tx.connection())
                        .await?;
                    tx.commit().await?;
                    return Ok(false);
                }
                Outcome::Refused => {
                    locked(&self.shared).pause(address, Duration::from_secs(900));
                    return Ok(false);
                }
                Outcome::Later => {
                    gate.forget();
                    locked(&self.shared).pause(address.clone(), Duration::ZERO);
                }
            }
            if self.deferred || self.until.is_none_or(|end| end <= Instant::now() + AGAIN) {
                return Ok(false);
            }
            tokio::time::sleep(AGAIN).await;
        }
    }
}

/// What the sender remembers about the browsers, as the transport remembers whom it rang.
#[derive(Default)]
struct Browsers {
    vapid: Option<Arc<Vapid>>,
    /// By host.
    services: HashMap<String, Arc<Gate>>,
    shared: Arc<Mutex<Shared>>,
    /// One task for each notice on its way; dropping them ends them.
    sending: JoinSet<()>,
}

impl Browsers {
    /// Her browsers with Mitteilungen switched on, after her phones and beside the sender, which goes on. What no
    /// browser takes stays open only as long as nothing at all has it: else the phones would ring again.
    async fn notify(
        &mut self,
        message: Outgoing,
        found: Vec<(String, String)>,
        rows: Vec<Json<Value>>,
    ) -> Result<(), ApiError> {
        let Outgoing {
            db,
            user,
            id,
            initial,
            title,
            actions,
            missed,
            accepted,
            deferred,
        } = message;
        let main = db.main_address().await?;
        if self.vapid.as_ref().is_some_and(|v| v.subject != main) {
            self.vapid = None;
        }
        let vapid = match &self.vapid {
            Some(vapid) => Some(vapid.clone()),
            None => match Vapid::load(&db).await {
                Ok(vapid) => Some(self.vapid.insert(Arc::new(vapid)).clone()),
                Err(_) => {
                    eprintln!("lumen.push.web.deferred");
                    None
                }
            },
        };
        let mut has = false;
        let mut ask = Vec::new();
        if vapid.is_some() {
            let shared = locked(&self.shared);
            for (session, cipher) in found {
                if shared
                    .told
                    .contains_key(&(id, state(&initial), session.clone()))
                {
                    has = true;
                    continue;
                }
                let Some(subscription) = Subscription::opened(&cipher) else {
                    continue;
                };
                // Lumen's app on a phone took this one or is still owed it: her iPhone would say it a second time.
                // Where the app's token is gone, nothing else tells the iPhone.
                if (accepted || deferred) && subscription.iphone {
                    continue;
                }
                let Some(host) = subscription.host() else {
                    continue;
                };
                let gate = self
                    .services
                    .entry(host)
                    .or_insert_with(|| Arc::new(Gate::new(AT_ONCE)))
                    .clone();
                ask.push((session, cipher, subscription, gate));
            }
        }
        let Some(vapid) = vapid.filter(|_| !ask.is_empty()) else {
            if (accepted || has) && !deferred {
                close(&db, user, &rows).await?;
            }
            return Ok(());
        };
        let states: Vec<(i64, String)> = rows
            .iter()
            .filter_map(|row| Some((row.0["id"].as_i64()?, state(&row.0))))
            .collect();
        locked(&self.shared).flying.extend(states.iter().cloned());
        let flight = Flight {
            shared: self.shared.clone(),
            states,
        };
        let until = ringing(&initial).map(|left| Instant::now() + Duration::from_secs(left as u64));
        let message = Arc::new(Message {
            until,
            db,
            user,
            id,
            initial,
            title,
            actions,
            missed,
            deferred,
            vapid,
            shared: self.shared.clone(),
        });
        self.sending.spawn(async move {
            let _flight = flight;
            let mut each = JoinSet::new();
            for (session, cipher, subscription, gate) in ask {
                each.spawn(message.clone().tell(session, cipher, subscription, gate));
            }
            while let Some(told) = each.join_next().await {
                match told {
                    Ok(Ok(told)) => has |= told,
                    _ => eprintln!("lumen.push.web.deferred"),
                }
            }
            if (accepted || has)
                && !message.deferred
                && close(&message.db, message.user, &rows).await.is_err()
            {
                eprintln!("lumen.push.notification.deferred");
            }
        });
        Ok(())
    }
}

/// A notice after her phones had their turn.
struct Outgoing {
    db: Database,
    user: Uuid,
    id: i64,
    initial: Value,
    title: String,
    actions: Option<Value>,
    missed: Option<String>,
    /// A phone took it.
    accepted: bool,
    /// A phone is still owed it.
    deferred: bool,
}

async fn notify(db: &Database, sender: &mut Sender, user: Uuid, id: i64) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    let Some(initial) = current_notice(&mut tx, id).await? else {
        return Ok(());
    };
    // Its messages are on their way to her browsers.
    if locked(&sender.browsers.shared)
        .flying
        .contains(&(id, state(&initial)))
    {
        return Ok(());
    }
    let snapshots: Vec<Json<Value>> = if initial["push_mode"] == "digest" {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'state_revision',state_revision,'push_after',push_after,'push_mode',push_mode) FROM notifications WHERE user_id=lumen_uid() AND push_pending AND push_mode='digest' AND push_after=$1::text::timestamptz ORDER BY id LIMIT 500")
            .bind(initial["push_after"].as_str()).fetch_all(tx.connection()).await?
    } else {
        vec![Json(initial.clone())]
    };
    // Without APNs no phone is a recipient: a token left over would hold every notice open. APNs that is set up but
    // does not work right now keeps the phones: they are owed the notice.
    let apns = sender.transport.connect() || std::env::var_os("LUMEN_APNS_KEY_FILE").is_some();
    let (phones, browsers) = crate::notification_delivery::devices(&mut tx, &initial, apns).await?;
    let recipients: Vec<(Uuid, String)> = if phones {
        sqlx::query_as(
            "SELECT device_id,token_cipher FROM lumen_mobile_notification_recipients() LIMIT 20",
        )
        .fetch_all(tx.connection())
        .await?
    } else {
        Vec::new()
    };
    let found: Vec<(String, String)> = if browsers {
        sqlx::query_as(
            "SELECT session_hash,subscription_cipher FROM lumen_web_push_recipients() LIMIT 20",
        )
        .fetch_all(tx.connection())
        .await?
    } else {
        Vec::new()
    };
    // Nobody to tell: nothing more is read for it, and it waits for her first device.
    if recipients.is_empty() && found.is_empty() {
        return Ok(());
    }
    let english = crate::english::chosen(&mut tx).await?;
    let (alert, answer) = alert(&mut tx, &initial, english).await?;
    // One number for every phone of her, counted once: the one the app shows.
    let unread = crate::notifications::unread(&mut tx).await?;
    let origin = db.origin().trim_end_matches('/').to_lowercase();
    let call = call(&mut tx, &initial, id).await?;
    tx.commit().await?;
    let mut accepted = false;
    let mut deferred = false;
    let transport = &mut sender.transport;
    for (device, cipher) in recipients {
        let mut tx = db.mcp_actor(user).await?;
        let Some(current) = current_notice(&mut tx, id).await? else {
            return Ok(());
        };
        if !unchanged(&current, &initial) {
            return Ok(());
        }
        let Some((chats, voip, address)) = tx.lock_push_recipient(device, &cipher, false).await?
        else {
            deferred = true;
            continue;
        };
        let origin = if address.is_empty() {
            origin.as_str()
        } else {
            address.as_str()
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
            payload["lumen_origin"] = json!(origin);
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
        let mut hint = payload(&current, id, &alert, origin, unread);
        // Under this category the app offers "Antworten" below the hint: only on a phone that may use the chat.
        if let Some(chat) = answer.filter(|_| chats) {
            hint["aps"]["category"] = json!("lumen_chat");
            hint["lumen_chat"] = json!(chat);
        }
        let result = transport
            .send(
                &token,
                &hint,
                initial["expires"].as_i64().unwrap_or(0),
                &collapse(&initial, id),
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
    if found.is_empty() {
        if accepted && !deferred {
            close(db, user, &snapshots).await?;
        }
        return Ok(());
    }
    // What the browser leaves once a call to one person rang out unread (`public/sw.js`), worded as `ends` renames the
    // kept entry. Every other ringing notice keeps its own words.
    let missed = call
        .as_ref()
        .and(initial["title"].as_str())
        .and_then(|title| title.strip_suffix(" ruft an"))
        .map(|name| {
            let text = format!("Verpasster Anruf von {}", shown(name));
            format!("Lumen: {}", crate::english::say(english, &text))
        });
    // The same call names the group for the phone and determines the second button for the browser.
    let actions = call.map(|call| {
        let (action, title) = if call["title"].is_string() {
            ("later", "Später")
        } else {
            ("decline", "Ablehnen")
        };
        json!([
            {"action":"accept","title":crate::english::say(english, "Annehmen")},
            {"action":action,"title":crate::english::say(english, title)},
        ])
    });
    let message = Outgoing {
        db: db.clone(),
        user,
        id,
        initial,
        title: alert,
        actions,
        missed,
        accepted,
        deferred,
    };
    sender.browsers.notify(message, found, snapshots).await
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
        let Some((_, _, address)) = tx.lock_push_recipient(device, &cipher, true).await? else {
            deferred = true;
            continue;
        };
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
        payload["lumen_origin"] = json!(if address.is_empty() {
            db.origin()
        } else {
            address.as_str()
        });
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
    browsers: Browsers,
    after_notice: i64,
    after_vault: Uuid,
    after_vault_kind: String,
    sent: HashMap<(Uuid, String), i64>,
}

impl Sender {
    /// Waits for what is on its way to browsers.
    #[cfg(test)]
    async fn settle(&mut self) {
        while self.browsers.sending.join_next().await.is_some() {}
    }

    async fn poll(&mut self, db: &Database) -> Result<(), ApiError> {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs() as i64;
        self.sent.retain(|_, expiry| *expiry > now);
        while self.browsers.sending.try_join_next().is_some() {}
        {
            let mut shared = locked(&self.browsers.shared);
            shared.told.retain(|_, at| at.elapsed() < TOLD);
            shared
                .paused
                .retain(|_, (until, _)| until.elapsed() < Duration::from_secs(3600));
        }
        self.browsers
            .services
            .retain(|_, gate| Arc::strong_count(gate) > 1 || gate.kept());
        let notices = db.push_candidates(self.after_notice).await?;
        self.after_notice = notices.last().map(|v| v.0).unwrap_or(0);
        for (id, user) in notices {
            if notify(db, self, user, id).await.is_err() {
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
        // A hint may be of a push that waits a few seconds (`notification_delivery::publish_run`): look again then.
        let mut wait = Duration::from_secs(15);
        loop {
            if !wanted(db).await {
                sender.transport = Transport::default();
                return Ok::<(), ApiError>(());
            }
            sender.poll(db).await?;
            // Read on while there is more right behind: nobody waits behind notices that reach nobody.
            if sender.after_notice == 0 {
                let hinted = tokio::time::timeout(wait, hints.notified()).await.is_ok();
                wait = Duration::from_secs(if hinted { 5 } else { 15 });
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
    };
    tokio::select! { result=listen=>result,result=send=>result }
}

/// APNs is configured or a browser is switched on: else there is nobody to send to.
async fn wanted(db: &Database) -> bool {
    crate::push_provider::load().is_some() || db.web_push_any().await.unwrap_or(false)
}

/// The API owns this task and drains its dedicated leader connection before closing its pool.
pub async fn run(db: Database, mut stopped: oneshot::Receiver<()>) {
    let mut sender = Sender::default();
    loop {
        // While an installed stage has not opened yet, nothing goes out: a way back would forget it was sent.
        if crate::server_updates::maintenance() || !wanted(&db).await {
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
            // What is on its way ends with the lease.
            sender.browsers.sending.shutdown().await;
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
