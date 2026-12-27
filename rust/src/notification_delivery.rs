//! Durable notification delivery uses the same system IANA zone data as existing schedules.
use crate::{access::RequestTransaction, api::ApiError};
use axum::http::StatusCode;
use jiff::{
    Timestamp,
    civil::DateTime,
    tz::{AmbiguousOffset, TimeZone},
};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sqlx::types::Json;
use std::collections::HashMap;

#[derive(Clone, Copy, Default, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Mode {
    #[default]
    Inbox,
    Immediate,
    Digest,
}
impl Mode {
    /// What `notifications.push_mode` says of a notice: how it goes to the phone, `inbox` if it does not. The one
    /// place that decides it, for a new notice (`schedule`) and for one whose rule the person changed; the tool
    /// `lumen_notification_send` reads it back as its `delivery_mode`.
    pub(crate) fn stored(self) -> &'static str {
        match self {
            Mode::Inbox => "inbox",
            Mode::Immediate => "immediate",
            Mode::Digest => "digest",
        }
    }
}
#[derive(Clone, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub(crate) struct Delivery {
    pub modes: HashMap<String, Mode>,
    timezone: String,
    quiet_from: i8,
    quiet_until: i8,
    digest_hour: i8,
}
impl Default for Delivery {
    fn default() -> Self {
        Self {
            modes: HashMap::new(),
            timezone: "UTC".into(),
            quiet_from: 22,
            quiet_until: 8,
            digest_hour: 9,
        }
    }
}
impl Delivery {
    /// A notice nobody asked for takes the one switch "also to the phone" for its kind where the
    /// person chose no mode of her own: the one rule for every proactive notice.
    pub(crate) fn proactive(mut self, kind: &str, push: bool) -> Self {
        self.modes
            .entry(kind.into())
            .or_insert(if push { Mode::Immediate } else { Mode::Inbox });
        self
    }
    /// What is for her goes to the phone at once unless she chose a mode for its kind herself: a message of a chat
    /// she is in (a muted one: only if it names her), and what comes of something she asked from her phone. Nothing is
    /// stored: without a choice this default holds, with one the choice.
    pub(crate) fn for_her(mut self, kind: &str) -> Self {
        self.modes.entry(kind.into()).or_insert(Mode::Immediate);
        self
    }
    /// The quiet hours and zone: the one quiet time.
    pub(crate) fn quiet(&self) -> (i8, i8, &str) {
        (self.quiet_from, self.quiet_until, &self.timezone)
    }
    pub(crate) fn check(&self) -> Result<(), ApiError> {
        if self.timezone.chars().count() > 100
            || ![self.quiet_from, self.quiet_until, self.digest_hour]
                .iter()
                .all(|v| (0..=23).contains(v))
            || self.modes.keys().any(|v| {
                !matches!(
                    v.as_str(),
                    "message"
                        | "result"
                        | "question"
                        | "decision"
                        | "suggestion"
                        | "problem"
                        | "reminder"
                )
            })
            || TimeZone::get(&self.timezone).is_err()
        {
            return Err(crate::api::invalid());
        }
        Ok(())
    }
}
fn unavailable() -> ApiError {
    ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Die Zustellungseinstellungen sind derzeit nicht verfügbar.",
    )
}

impl Delivery {
    /// The person's time zone, as the notices name times.
    pub(crate) fn zone(&self) -> &str {
        &self.timezone
    }
}

pub(crate) async fn settings(tx: &mut RequestTransaction) -> Result<Delivery, ApiError> {
    let user = tx.session.id;
    let row: Option<Json<Value>> = sqlx::query_scalar(
        "SELECT delivery FROM notification_preferences WHERE user_id=$1 FOR SHARE",
    )
    .bind(user)
    .fetch_optional(tx.connection())
    .await?;
    let value: Delivery =
        serde_json::from_value(row.map(|v| v.0).unwrap_or_else(|| serde_json::json!({})))
            .map_err(|_| unavailable())?;
    value.check().map_err(|_| unavailable())?;
    Ok(value)
}

pub(crate) fn due(
    prefs: &Delivery,
    kind: &str,
    now: Timestamp,
) -> Result<(Mode, Timestamp), ApiError> {
    if ![prefs.quiet_from, prefs.quiet_until, prefs.digest_hour]
        .iter()
        .all(|v| (0..=23).contains(v))
    {
        return Err(unavailable());
    }
    let zone = TimeZone::get(&prefs.timezone).map_err(|_| unavailable())?;
    let mode = prefs.modes.get(kind).copied().unwrap_or_default();
    let local = now.to_zoned_datetime(zone.clone()).datetime();
    let ambiguity = zone.to_ambiguous_timestamp(local);
    let mut fold = matches!(ambiguity.offset(), AmbiguousOffset::Fold { .. })
        && ambiguity.earlier().map_err(|_| unavailable())? != now;
    let hour = |value: DateTime, hour: i8| {
        value
            .with()
            .hour(hour)
            .minute(0)
            .second(0)
            .subsec_nanosecond(0)
            .build()
            .map_err(|_| unavailable())
    };
    let next_day = |value: DateTime| {
        value
            .checked_add(jiff::Span::new().days(1))
            .map_err(|_| unavailable())
    };
    let mut ready = local;
    if matches!(mode, Mode::Digest) {
        ready = hour(local, prefs.digest_hour)?;
        if ready < local {
            ready = next_day(ready)?;
            fold = false;
        }
    }
    let (start, end) = (prefs.quiet_from, prefs.quiet_until);
    let quiet = start != end
        && if start < end {
            start <= ready.hour() && ready.hour() < end
        } else {
            ready.hour() >= start || ready.hour() < end
        };
    if quiet {
        if start > end && ready.hour() >= start {
            ready = next_day(ready)?;
            fold = false;
        }
        ready = hour(ready, end)?;
    }
    let ambiguity = zone.to_ambiguous_timestamp(ready);
    let resolved = match ambiguity.offset() {
        AmbiguousOffset::Fold { .. } if fold => ambiguity.later(),
        AmbiguousOffset::Gap { .. } if fold => ambiguity.earlier(),
        _ => ambiguity.compatible(),
    }
    .map_err(|_| unavailable())?;
    Ok((mode, resolved))
}

pub(crate) async fn schedule(
    tx: &mut RequestTransaction,
    id: i64,
    kind: &str,
    visible: Timestamp,
    prefs: &Delivery,
) -> Result<(), ApiError> {
    let (mode, ready) = due(prefs, kind, visible.max(Timestamp::now()))?;
    sqlx::query("UPDATE notifications SET push_pending=$2,push_after=$3::text::timestamptz,push_mode=$4 WHERE id=$1")
        .bind(id).bind(!matches!(mode,Mode::Inbox)).bind(ready.to_string()).bind(mode.stored()).execute(tx.connection()).await?;
    if !matches!(mode, Mode::Inbox) {
        sqlx::query("SELECT pg_notify('lumen_push','')")
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

/// Past the quiet: out at once, also in the quiet hours and during a quiet time (the mark, migration 390). The one way
/// a published notice passes either of them.
pub(crate) async fn past_quiet(tx: &mut RequestTransaction, id: i64) -> Result<(), ApiError> {
    sqlx::query("UPDATE notifications SET push_pending=true,push_after=visible_after,push_mode='immediate',origin=coalesce(origin,'{}')||'{\"past_quiet\":true}' WHERE id=$1")
        .bind(id)
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT pg_notify('lumen_push','')")
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// SQL: the task is one she asked for herself from a phone of hers that receives push, not one of a routine, or the
/// report about what she allowed of such a one, which carries that phone as `asked_on` (`wake::publish`).
macro_rules! asked_from_phone {
    ($task:literal) => {
        concat!(
            "EXISTS(SELECT 1 FROM tasks t JOIN lumen_mobile_notification_recipients() p ON p.device_id=coalesce((t.engine_trace->>'asked_on')::uuid,t.tool_device_id) WHERE t.id=",
            $task,
            " AND t.kind='assistant' AND (t.asked AND t.routine_id IS NULL OR t.engine_trace ? 'asked_on'))"
        )
    };
}
pub(crate) use asked_from_phone;

/// SQL: the same for a question from a browser: she typed it in a session that had Web Push switched on
/// (`task_create::mark` notes `asked_browser`), and some device of hers can be told. `wake::publish` notes it for the
/// report about what she allowed of such a one, and where her switch sent the question to her devices because the
/// place she asked could not be told.
macro_rules! asked_in_browser {
    ($task:literal) => {
        concat!(
            "EXISTS(SELECT 1 FROM tasks t WHERE t.id=",
            $task,
            " AND t.kind='assistant' AND t.engine_trace ? 'asked_browser' AND (EXISTS(SELECT 1 FROM lumen_web_push_recipients()) OR EXISTS(SELECT 1 FROM lumen_mobile_notification_recipients())))"
        )
    };
}
pub(crate) use asked_in_browser;

/// SQL over a notice of a run she asked in a browser: her phones hear it as well, as they heard of it before. That is
/// what waits for her and the report about what she allowed, while „Zusätzlich auf deine Geräte“ is on or she chose a
/// delivery for the kind. So a window that shows one does not take it from her phone before it went out
/// (`notifications::shown`).
macro_rules! also_phones {
    ($notice:literal) => {
        concat!(
            "((",
            $notice,
            ".source_key LIKE 'task-approval:%' OR EXISTS(SELECT 1 FROM tasks r WHERE r.id=",
            $notice,
            ".task_id AND r.engine_trace ? 'woken')) AND EXISTS(SELECT 1 FROM lumen_mobile_notification_recipients()) AND EXISTS(SELECT 1 FROM notification_preferences WHERE user_id=lumen_uid() AND (proactive_push OR delivery->'modes'->>",
            $notice,
            ".kind IN ('immediate','digest'))))"
        )
    };
}
pub(crate) use also_phones;

/// SQL: she asked for it from a device that can be told.
macro_rules! asked_from_device {
    ($task:literal) => {
        concat!(
            "(",
            crate::notification_delivery::asked_from_phone!($task),
            " OR ",
            crate::notification_delivery::asked_in_browser!($task),
            ")"
        )
    };
}
pub(crate) use asked_from_device;

pub(crate) async fn from_device(
    tx: &mut RequestTransaction,
    task: uuid::Uuid,
) -> Result<bool, ApiError> {
    Ok(
        sqlx::query_scalar(concat!("SELECT ", asked_from_device!("$1")))
            .bind(task)
            .fetch_one(tx.connection())
            .await?,
    )
}

/// Which of her devices a notice goes to: (phones, browsers). What a run has to tell about her question goes back to
/// the kind of device she asked it on. A delivery she chose for a kind sends the run's other notices to both, but not
/// what waits for her: asked on her phone, that goes to her phones alone; asked in a browser, to her browsers, and to
/// her phones as well where `also_phones` says so. Without APNs no phone is a recipient, and what would go to phones
/// alone goes to the browsers.
pub(crate) async fn devices(
    tx: &mut RequestTransaction,
    notice: &Value,
    apns: bool,
) -> Result<(bool, bool), ApiError> {
    let both = (apns, true);
    let key = notice["source_key"].as_str().unwrap_or_default();
    let task = notice["task_id"]
        .as_str()
        .and_then(|v| v.parse::<uuid::Uuid>().ok());
    let Some(task) = task.filter(|_| key.starts_with("task-")) else {
        return Ok(both);
    };
    let kind = notice["kind"].as_str().unwrap_or_default();
    if !key.starts_with("task-approval:") && settings(tx).await?.modes.contains_key(kind) {
        return Ok(both);
    }
    let (phone, browser, also): (bool, bool, bool) = sqlx::query_as(concat!(
        "SELECT ",
        asked_from_phone!("$1"),
        ",",
        asked_in_browser!("$1"),
        ",EXISTS(SELECT 1 FROM notifications n WHERE n.id=$2 AND ",
        also_phones!("n"),
        ")"
    ))
    .bind(task)
    .bind(notice["id"].as_i64())
    .fetch_one(tx.connection())
    .await?;
    Ok(match (phone, browser) {
        (true, _) => (apns, !apns),
        (_, true) => (apns && also, true),
        _ => both,
    })
}

/// What a run has to tell her: its answer, that it waits for her Erlaubnis, or that it could not be done. For
/// something she asked from her phone, or in a browser with Web Push, that goes there, also with the app or the tab
/// closed: at once unless she chose otherwise for the kind, and a few seconds later. A phone or a visible window that
/// shows the run by then has fetched it, which counts as seen (`notifications::shown`), and nothing goes out.
pub(crate) async fn publish_run(
    tx: &mut RequestTransaction,
    notice: Notice<'_>,
    prefs: &Delivery,
    owner: &crate::file_upload::Owner,
) -> Result<i64, ApiError> {
    let hers = match notice.task_id {
        Some(task) => from_device(tx, task).await?,
        None => false,
    };
    if !hers {
        return publish_in(tx, notice, prefs, owner).await;
    }
    let prefs = prefs.clone().for_her(notice.kind);
    let id = publish_in(tx, notice, &prefs, owner).await?;
    sqlx::query("UPDATE notifications SET push_after=push_after+interval '5 seconds' WHERE id=$1 AND push_pending AND push_mode='immediate'")
        .bind(id)
        .execute(tx.connection())
        .await?;
    Ok(id)
}

/// The task has left the decision step. Keep its history and its other
/// notices intact. A later request gets attention again through publish_in.
pub(crate) async fn settle_approval(
    tx: &mut RequestTransaction,
    task: uuid::Uuid,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false
        WHERE user_id=lumen_uid() AND task_id=$1 AND source_key=$2 AND kind='decision' AND NOT resolved")
        .bind(task)
        .bind(format!("task-approval:{task}"))
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The task no longer waits for itself, but a step of it still does: the notice is about that step then, not about what
/// was allowed or has ended. Only its words change, it was said already. A run she asked from a device says it anew when
/// it ends (`taskexec`, the second time it rings there): while it goes on, its notice stays as it is.
pub(crate) async fn held_approval(
    tx: &mut RequestTransaction,
    task: uuid::Uuid,
) -> Result<(), ApiError> {
    let hers = from_device(tx, task).await?;
    sqlx::query("UPDATE notifications n SET title=coalesce(nullif(left(t.title,300),''),'Dein Auftrag'),body=$3,
        origin=jsonb_build_object('kind','task','id',t.id)||jsonb_strip_nulls(jsonb_build_object('chat',n.origin->'chat','chat_message',n.origin->'chat_message')),updated=clock_timestamp() FROM tasks t
        WHERE t.id=$1 AND n.user_id=lumen_uid() AND n.task_id=$1 AND n.source_key=$2 AND n.kind='decision' AND NOT n.resolved
        AND n.origin->>'kind' IS DISTINCT FROM 'task' AND NOT ($4 AND t.state IN ('queued','running'))")
        .bind(task)
        .bind(format!("task-approval:{task}"))
        .bind(crate::taskexec::WAITS)
        .bind(hers)
        .execute(tx.connection())
        .await?;
    Ok(())
}

pub(crate) struct Notice<'a> {
    pub task_id: Option<uuid::Uuid>,
    pub title: &'a str,
    pub body: &'a str,
    pub kind: &'a str,
    pub key: &'a str,
    pub origin: Value,
    pub attention: bool,
    pub proactive: bool,
    pub visible: Timestamp,
}

pub(crate) async fn publish(
    tx: &mut RequestTransaction,
    notice: Notice<'_>,
    prefs: &Delivery,
) -> Result<i64, ApiError> {
    let owner = crate::file_upload::Owner(tx.session.id, None);
    publish_in(tx, notice, prefs, &owner).await
}

/// `publish` with a delivery of its own for this one notice; the account's quiet hours and
/// digest hour still hold. Every other notice keeps the account's choice per kind.
pub(crate) async fn publish_as(
    tx: &mut RequestTransaction,
    notice: Notice<'_>,
    prefs: &Delivery,
    mode: Mode,
) -> Result<i64, ApiError> {
    let mut prefs = prefs.clone();
    prefs.modes.insert(notice.kind.to_owned(), mode);
    publish(tx, notice, &prefs).await
}

/// What a notice renews that is there under its key, and when it does: the same for one and for many.
macro_rules! renewed {
    ($set:literal) => {
        concat!(
            " ON CONFLICT(user_id,source_key) WHERE source_key IS NOT NULL DO UPDATE SET title=excluded.title,body=excluded.body,kind=excluded.kind,task_id=excluded.task_id,origin=excluded.origin,attention=excluded.attention,proactive=excluded.proactive,visible_after=excluded.visible_after,updated=clock_timestamp(),read=false,archived=false,resolved=false,snoozed_until=NULL",
            $set,
            " WHERE ROW(notifications.title,notifications.body,notifications.kind,notifications.origin,notifications.attention,notifications.task_id,notifications.proactive) IS DISTINCT FROM ROW(excluded.title,excluded.body,excluded.kind,excluded.origin,excluded.attention,excluded.task_id,excluded.proactive)"
        )
    };
}

/// One person's share of a notice that many get (`publish_each`); it is for her (`Delivery::for_her`).
pub(crate) struct Each<'a> {
    pub user: uuid::Uuid,
    pub title: &'a str,
    pub body: &'a str,
    pub key: &'a str,
}

/// `publish` and its event for each of many people, to her own data, in a fixed number of statements: one round per
/// member of a chat made a message into a chat of 70 several hundred statements long, all under that chat's lock.
/// The people are the caller's to name: row security shows and writes only one's own, so the owner of the tables does
/// this. Not for a notice of a task or one nobody asked for.
pub(crate) async fn publish_each(
    tx: &mut RequestTransaction,
    kind: &str,
    origin: Value,
    each: &[Each<'_>],
) -> Result<(), ApiError> {
    if each.is_empty() {
        return Ok(());
    }
    for one in each {
        check(one.title, one.body, one.key, kind)?;
    }
    let users: Vec<uuid::Uuid> = each.iter().map(|one| one.user).collect();
    let payload = tx.event_payload(serde_json::json!({}));
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let chosen: Vec<(uuid::Uuid, Json<Value>)> = sqlx::query_as(
        "SELECT user_id,delivery FROM notification_preferences WHERE user_id=ANY($1) ORDER BY user_id FOR SHARE",
    )
    .bind(&users)
    .fetch_all(tx.connection())
    .await?;
    let mut chosen: HashMap<uuid::Uuid, Value> = chosen
        .into_iter()
        .map(|(user, row)| (user, row.0))
        .collect();
    let now = Timestamp::now();
    let (mut pending, mut after, mut modes) = (Vec::new(), Vec::new(), Vec::new());
    for one in each {
        let value = chosen
            .remove(&one.user)
            .unwrap_or_else(|| serde_json::json!({}));
        let prefs: Delivery = serde_json::from_value(value).map_err(|_| unavailable())?;
        prefs.check().map_err(|_| unavailable())?;
        let (mode, ready) = due(&prefs.for_her(kind), kind, now)?;
        pending.push(!matches!(mode, Mode::Inbox));
        after.push(ready.to_string());
        modes.push(mode.stored());
    }
    let titles: Vec<&str> = each.iter().map(|one| one.title).collect();
    let bodies: Vec<&str> = each.iter().map(|one| one.body).collect();
    let keys: Vec<&str> = each.iter().map(|one| one.key).collect();
    // In the order of the people, as every writer of several notices takes their rows.
    let push: bool = sqlx::query_scalar(concat!(
        "WITH put AS (INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,origin,visible_after,push_pending,push_after,push_mode) SELECT who,ROW(who,NULL)::lumen_data_owner,title,body,$1,key,$2,$3::text::timestamptz,pending,ready::timestamptz,mode FROM unnest($4::uuid[],$5::text[],$6::text[],$7::text[],$8::bool[],$9::text[],$10::text[]) AS n(who,title,body,key,pending,ready,mode) ORDER BY who",
        renewed!(",push_pending=excluded.push_pending,push_after=excluded.push_after,push_mode=excluded.push_mode"),
        " RETURNING id,user_id,push_pending), told AS (INSERT INTO events(data_owner,kind,payload) SELECT ROW(user_id,NULL)::lumen_data_owner,'notification.created',$11||jsonb_build_object('id',id) FROM put) SELECT coalesce(bool_or(push_pending),false) FROM put"
    ))
    .bind(kind)
    .bind(Json(origin))
    .bind(now.to_string())
    .bind(&users)
    .bind(titles)
    .bind(bodies)
    .bind(keys)
    .bind(pending)
    .bind(after)
    .bind(modes)
    .bind(Json(payload))
    .fetch_one(tx.connection())
    .await?;
    if push {
        sqlx::query("SELECT pg_notify('lumen_push','')")
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The most characters the text of a Mitteilung holds.
pub(crate) const BODY: usize = 2000;

fn check(title: &str, body: &str, key: &str, kind: &str) -> Result<(), ApiError> {
    if title.is_empty()
        || title.chars().count() > 300
        || body.chars().count() > BODY
        || key.is_empty()
        || key.chars().count() > 256
        || title.contains('\0')
        || body.contains('\0')
        || !matches!(
            kind,
            "message" | "result" | "question" | "decision" | "suggestion" | "problem" | "reminder"
        )
    {
        return Err(crate::api::invalid());
    }
    Ok(())
}

/// taskexec: a task's notice stays with the task's data owner, as its events do.
pub(crate) async fn publish_in(
    tx: &mut RequestTransaction,
    notice: Notice<'_>,
    prefs: &Delivery,
    owner: &crate::file_upload::Owner,
) -> Result<i64, ApiError> {
    check(notice.title, notice.body, notice.key, notice.kind)?;
    let user = tx.session.id;
    let mut origin = notice.origin;
    // A job of a chat, and what Lumen goes on with there on its own, is told where she looks for it (`chat::job`): in
    // that chat, at her question's message where the question stands there. `kind` stays as it is: to everything else it
    // is still a Mitteilung of the task. So is the answer to what she asked herself.
    if let Some(task) = notice.task_id
        && matches!(origin["kind"].as_str(), None | Some("task"))
    {
        let place: Option<Json<Value>> = sqlx::query_scalar("SELECT jsonb_strip_nulls(jsonb_build_object('chat',r.chat_id,'chat_message',m.seq)) FROM chat_runs r JOIN tasks t ON t.id=r.task_id LEFT JOIN chat_messages m ON m.id=r.message_id WHERE r.task_id=$1 AND r.user_id=lumen_uid() AND t.routine_id IS NOT NULL AND lumen_chat_since(r.chat_id) IS NOT NULL")
            .bind(task)
            .fetch_optional(tx.connection())
            .await?;
        if let (Some(Json(Value::Object(place))), Some(fields)) = (place, origin.as_object_mut()) {
            fields.extend(place);
        }
    }
    let id:Option<i64>=sqlx::query_scalar(concat!("INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,origin,attention,proactive,visible_after,task_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7,$8,$9,$10::text::timestamptz,$11)", renewed!(""), " RETURNING id"))
        .bind(user).bind(owner.sql()).bind(notice.title).bind(notice.body).bind(notice.kind).bind(notice.key).bind(Json(origin)).bind(notice.attention).bind(notice.proactive).bind(notice.visible.to_string()).bind(notice.task_id).fetch_optional(tx.connection()).await?;
    if let Some(id) = id {
        let chosen;
        let prefs = if notice.proactive && !prefs.modes.contains_key(notice.kind) {
            let push: Option<bool> = sqlx::query_scalar(
                "SELECT proactive_push FROM notification_preferences WHERE user_id=$1",
            )
            .bind(user)
            .fetch_optional(tx.connection())
            .await?;
            chosen = prefs.clone().proactive(notice.kind, push.unwrap_or(false));
            &chosen
        } else {
            prefs
        };
        schedule(tx, id, notice.kind, notice.visible, prefs).await?;
        crate::drive_edit::event(
            tx,
            owner,
            "notification.created",
            serde_json::json!({"id":id}),
        )
        .await?;
        Ok(id)
    } else {
        Ok(
            sqlx::query_scalar("SELECT id FROM notifications WHERE user_id=$1 AND source_key=$2")
                .bind(user)
                .bind(notice.key)
                .fetch_one(tx.connection())
                .await?,
        )
    }
}

/// When the person's one quiet time ends, if `now` lies in it: notices of routines and the Inbox
/// wait until then. Equal hours mean no quiet time.
pub(crate) async fn after_quiet(
    tx: &mut RequestTransaction,
    now: Timestamp,
) -> Result<Option<Timestamp>, ApiError> {
    let prefs = settings(tx).await?;
    let ready = quiet(&prefs.timezone, prefs.quiet_from, prefs.quiet_until, now)?;
    Ok((ready != now).then_some(ready))
}

pub(crate) fn quiet(
    zone: &str,
    start: i8,
    end: i8,
    point: Timestamp,
) -> Result<Timestamp, ApiError> {
    due(
        &Delivery {
            timezone: zone.into(),
            quiet_from: start,
            quiet_until: end,
            modes: HashMap::from([("review".into(), Mode::Immediate)]),
            ..Default::default()
        },
        "review",
        point,
    )
    .map(|(_, time)| time)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scheduling_keeps_midnight_and_dst_transitions() {
        for (zone, from, until, input, expected) in [
            (
                "Europe/Zurich",
                22,
                8,
                "2026-11-07T22:30:00Z",
                "2026-11-08T07:00:00Z",
            ),
            (
                "Europe/Zurich",
                22,
                2,
                "2026-03-28T23:30:00Z",
                "2026-03-29T01:00:00Z",
            ),
            (
                "Europe/Zurich",
                22,
                2,
                "2026-10-25T01:15:00Z",
                "2026-10-25T01:15:00Z",
            ),
            // Her zone in winter and in summer: the quiet time ends at 8 of her clock.
            (
                "Europe/Berlin",
                22,
                8,
                "2026-12-23T22:30:00Z",
                "2026-12-24T07:00:00Z",
            ),
            (
                "Europe/Berlin",
                22,
                8,
                "2027-07-01T22:30:00Z",
                "2027-07-02T06:00:00Z",
            ),
            (
                "Australia/Lord_Howe",
                22,
                2,
                "2026-10-03T14:30:00Z",
                "2026-10-03T15:30:00Z",
            ),
        ] {
            let prefs = Delivery {
                timezone: zone.into(),
                quiet_from: from,
                quiet_until: until,
                ..Default::default()
            };
            assert_eq!(
                due(&prefs, "reminder", input.parse().unwrap())
                    .map_err(|e| e.1)
                    .unwrap()
                    .1,
                expected.parse::<Timestamp>().unwrap()
            );
        }
    }
}
