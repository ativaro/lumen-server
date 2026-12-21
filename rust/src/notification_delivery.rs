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
    /// A chat message to the person, one to one or naming her, goes to the phone at once unless she chose a mode
    /// for "message" herself. Nothing is stored: without a choice this default holds, with one the choice.
    pub(crate) fn for_her(mut self) -> Self {
        self.modes
            .entry("message".into())
            .or_insert(Mode::Immediate);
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

/// taskexec: a task's notice stays with the task's data owner, as its events do.
pub(crate) async fn publish_in(
    tx: &mut RequestTransaction,
    notice: Notice<'_>,
    prefs: &Delivery,
    owner: &crate::file_upload::Owner,
) -> Result<i64, ApiError> {
    if notice.title.is_empty()
        || notice.title.chars().count() > 300
        || notice.body.chars().count() > 2000
        || notice.key.is_empty()
        || notice.key.chars().count() > 256
        || notice.title.contains('\0')
        || notice.body.contains('\0')
        || !matches!(
            notice.kind,
            "message" | "result" | "question" | "decision" | "suggestion" | "problem" | "reminder"
        )
    {
        return Err(crate::api::invalid());
    }
    let user = tx.session.id;
    let id:Option<i64>=sqlx::query_scalar("INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,origin,attention,proactive,visible_after,task_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7,$8,$9,$10::text::timestamptz,$11) ON CONFLICT(user_id,source_key) WHERE source_key IS NOT NULL DO UPDATE SET title=excluded.title,body=excluded.body,kind=excluded.kind,task_id=excluded.task_id,origin=excluded.origin,attention=excluded.attention,proactive=excluded.proactive,visible_after=excluded.visible_after,updated=clock_timestamp(),read=false,archived=false,resolved=false,snoozed_until=NULL WHERE ROW(notifications.title,notifications.body,notifications.kind,notifications.origin,notifications.attention,notifications.task_id,notifications.proactive) IS DISTINCT FROM ROW(excluded.title,excluded.body,excluded.kind,excluded.origin,excluded.attention,excluded.task_id,excluded.proactive) RETURNING id")
        .bind(user).bind(owner.sql()).bind(notice.title).bind(notice.body).bind(notice.kind).bind(notice.key).bind(Json(notice.origin)).bind(notice.attention).bind(notice.proactive).bind(notice.visible.to_string()).bind(notice.task_id).fetch_optional(tx.connection()).await?;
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
