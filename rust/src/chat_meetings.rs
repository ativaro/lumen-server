//! Lumen Chat & Meet, the meeting half: a meeting belongs to a chat, begins at once or at a set time, and everyone
//! in the chat may join. Whoever invited, or manages the group, ends it, renews the guest link, mutes and removes
//! (row security, migration 293). A guest has no account: the link opens this one meeting and nothing else of Lumen.
//! Members use it in the browser and on their own devices with the right "chat".
//! A meeting that begins at once rings the others. Each Mitteilung carries the end of the ringing (`origin.ring`);
//! reading it ends the ringing everywhere for that person. In quiet time there is no ring. Only in a chat of two
//! the open page still shows the call silently (`ring.quiet`), and the caller sees whether the other took it
//! or declined (`call` in `list`, `called`).
//! A meeting set for a time is also a Termin in the calendar of everyone in the chat (`chat_meeting_dates.rs`), and when
//! that time comes a step of the worker's clock tells them that it has begun (`begin`). Until then everyone but who set
//! it says whether they come (`answer`, migration 490): who does not has no Termin and is not called, and who set it is
//! told (`missed`).
//! One that repeats („jeden Montag um neun“, migration 491) is one row for each time under one series: the row ahead
//! holds the rule of a calendar series, the next one is made as one begins (`access/meetings.rs`), one guest link leads
//! to the time that counts (`counting`), and one time or all still to come are called off (`call_off`).
//! Sound, picture and screen go through LiveKit (`livekit.rs`); where it is not set up there are no meetings. The
//! transcript is `meeting_script.rs`.
//! No run, no model, no tool.

use crate::{
    access::{Database, RequestTransaction, meetings::Invitation},
    api::{ApiError, invalid},
    calendar_events::Event,
    calendar_recurrence, chat, chat_meeting_dates as dates,
    infrastructure_shares::act_as,
    livekit::{self, LiveKit, Missed},
    media_catalog, meeting_recording,
    notification_delivery::{self as delivery, Notice},
};
use axum::{
    Json,
    body::Bytes,
    extract::{Path, Request, State, rejection::JsonRejection},
    http::{HeaderMap, Method, StatusCode},
};
use jiff::{SignedDuration, Timestamp, civil::Date, tz::TimeZone};
use percent_encoding::percent_decode_str;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

/// A meeting `m` that has not ended. One that nobody ended falls away a day after it began or was set for.
// LiveKit's report ends an empty spontaneous one at once; the day covers set ones and a lost report.
pub(crate) const OPEN: &str =
    "m.ended IS NULL AND coalesce(m.starts,m.created)>clock_timestamp()-interval '1 day'";
/// Whether the caller invited to `m` or manages the group `c` it belongs to.
const HOST: &str = "(m.created_by=lumen_uid() OR (c.kind='group' AND lumen_chat_admin(m.chat_id)))";
/// The longest title (the column of migration 293 holds the same) and guest name.
pub(crate) const TITLE: usize = 120;
const NAME: usize = 60;
/// How many seconds a call rings.
const RING: i64 = 45;

pub(crate) const OFF: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Besprechungen sind auf diesem Server nicht eingerichtet.",
);
pub(crate) const GONE: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Besprechung gibt es nicht oder sie ist beendet.",
);
const NO_CHAT: ApiError = ApiError(StatusCode::NOT_FOUND, "Diesen Chat gibt es nicht.");
const HOSTS: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Das kann nur, wer eingeladen hat oder die Gruppe verwaltet.",
);
pub(crate) const PAST: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Der Zeitpunkt liegt in der Vergangenheit.",
);
const LINK: ApiError = ApiError(StatusCode::NOT_FOUND, "Dieser Link gilt nicht mehr.");
const NOT_IN: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Person ist nicht in der Besprechung.",
);
pub(crate) const SILENT: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Der Besprechungsdienst antwortet nicht.",
);
const ORGANIZED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Wer angesetzt hat, verschiebt oder sagt ab.",
);
const NOT_SET: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Diese Besprechung ist nicht angesetzt.",
);
const NEVER: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Diese Wiederholung ergibt keinen Termin.",
);
const NO_DAY: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "An diesem Tag findet die Besprechung nicht statt.",
);
const REPEATS: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Besprechung wiederholt sich. Lade die Seite neu, um sie abzusagen.",
);
const FULL: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Höchstens 200 einzelne Ausnahmen pro Serie.",
);
const BEGUN: ApiError = ApiError(StatusCode::CONFLICT, "Die Besprechung hat schon begonnen.");
pub(crate) const MOVED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Besprechung wurde verschoben. Sieh dir die neue Zeit an und antworte dann.",
);

impl From<Missed> for ApiError {
    fn from(missed: Missed) -> Self {
        match missed {
            Missed::NotThere => NOT_IN,
            Missed::Unreachable => SILENT,
        }
    }
}

/// One line without control characters, at most `most` characters.
pub(crate) fn line(value: &str, most: usize) -> Result<String, ApiError> {
    let plain = value.replace(char::is_control, " ");
    let text = plain.split_whitespace().collect::<Vec<_>>().join(" ");
    if text.chars().count() > most {
        return Err(invalid());
    }
    Ok(text)
}

/// An open meeting as the caller is in it: its chat, whether they host it and the number of its guest link.
pub(crate) async fn seen(
    tx: &mut RequestTransaction,
    meeting: Uuid,
) -> Result<(Uuid, bool, i32), ApiError> {
    sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.chat_id,{HOST},m.link FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE m.id=$1 AND {OPEN}")))
        .bind(meeting)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(GONE)
}

/// The same for a request that only a host may make: the chat of the meeting.
async fn hosted(
    db: &Database,
    headers: &HeaderMap,
    meeting: Uuid,
) -> Result<(RequestTransaction, Uuid), ApiError> {
    let mut tx = chat::begin(db, headers, Method::POST).await?;
    let (chat, host, _) = seen(&mut tx, meeting).await?;
    if !host {
        return Err(HOSTS);
    }
    Ok((tx, chat))
}

/// Who of a chat comes to a set meeting of it, who does not and who has not said: its members with an active account.
/// Who set it comes.
#[derive(Default, Serialize)]
pub(crate) struct Answers {
    pub(crate) coming: Vec<Uuid>,
    pub(crate) not: Vec<Uuid>,
    pub(crate) open: Vec<Uuid>,
}

pub(crate) async fn answers(
    tx: &mut RequestTransaction,
    meetings: &[Uuid],
    known: &HashMap<Uuid, String>,
) -> Result<HashMap<Uuid, Answers>, ApiError> {
    let rows: Vec<(Uuid, Uuid, Option<bool>)> = sqlx::query_as("SELECT m.id,c.user_id,CASE WHEN c.user_id=m.created_by THEN true ELSE a.coming END FROM chat_meetings m JOIN chat_members c ON c.chat_id=m.chat_id LEFT JOIN meeting_answers a ON a.meeting_id=m.id AND a.user_id=c.user_id WHERE m.id=ANY($1) ORDER BY c.joined,c.user_id")
        .bind(meetings)
        .fetch_all(tx.connection())
        .await?;
    let mut found: HashMap<Uuid, Answers> = HashMap::new();
    for (meeting, person, coming) in rows {
        if !known.contains_key(&person) {
            continue;
        }
        let said = found.entry(meeting).or_default();
        match coming {
            Some(true) => said.coming.push(person),
            Some(false) => said.not.push(person),
            None => said.open.push(person),
        }
    }
    Ok(found)
}

/// The row of such a meeting as it is read.
type Found = (
    Uuid,
    String,
    Option<String>,
    Uuid,
    Option<String>,
    Option<bool>,
    Option<Uuid>,
    Option<String>,
);

/// A repeating meeting is one row for each time. Of its open rows, the earliest first, this one counts: the one that is
/// on, else the one whose time is nearest, so that who starts late is still in today's (a weekly one for the day a
/// meeting held once stays, a daily one until halfway to the next). `rows`: see `Due`.
fn counting(rows: &[Due]) -> usize {
    rows.iter()
        .rposition(|row| row.0)
        .or_else(|| (0..rows.len()).min_by_key(|&at| rows[at].1.unsigned_abs()))
        .unwrap_or_default()
}

/// Whether a row is on, and in how many seconds its time comes (less than zero once it has).
type Due = (bool, i64);

/// The open rows of all series that do not count: (series, row, state), each series' own the earliest first.
fn passed(times: &[(Uuid, Uuid, Due)]) -> HashSet<Uuid> {
    let mut series: HashMap<Uuid, Vec<(Uuid, Due)>> = HashMap::new();
    for &(one, meeting, state) in times {
        series.entry(one).or_default().push((meeting, state));
    }
    series
        .values()
        .flat_map(|rows| {
            let states: Vec<_> = rows.iter().map(|row| row.1).collect();
            let kept = rows[counting(&states)].0;
            rows.iter()
                .map(|row| row.0)
                .filter(move |meeting| *meeting != kept)
        })
        .collect()
}

/// The rule of a repeating meeting as a series of the calendar holds it, from its first time, and when that is: the
/// first of the rule at or after what was entered. What the calendar takes as a series is taken here.
pub(crate) fn rule(
    starts: Timestamp,
    repeat: &str,
    recurrence: Option<Value>,
    zone: &str,
) -> Result<(Value, Timestamp), ApiError> {
    if repeat == "none" {
        return Err(invalid());
    }
    let end = starts
        .checked_add(SignedDuration::from_mins(dates::MINUTES))
        .map_err(|_| invalid())?;
    let mut event = json!({"title": "-", "start": starts.to_string(), "end": end.to_string(),
        "repeat": repeat, "timezone": zone});
    if let Some(recurrence) = recurrence {
        event["recurrence"] = recurrence;
    }
    let (_, _, payload, _, _) = Event::from_payload(&event, Uuid::nil(), 1)?.payload()?;
    let mut rule = json!({"_exceptions": {}});
    for key in ["start", "end", "timezone", "repeat", "recurrence"] {
        rule[key] = payload[key].clone();
    }
    let first = calendar_recurrence::next(&rule, starts)?.ok_or(NEVER)?;
    rule["start"] = first["start"].clone();
    rule["end"] = first["end"].clone();
    let starts = first["start"]
        .as_str()
        .and_then(|first| first.parse().ok())
        .ok_or_else(invalid)?;
    Ok((rule, starts))
}

/// Whether a meeting set for `starts` is on (its time has come and lasts, or somebody is in it, as `running` has it) and
/// in how many seconds that time comes. One without a time began at once.
async fn state(live: Option<&LiveKit>, meeting: Uuid, starts: Option<Timestamp>) -> Due {
    let Some(starts) = starts else {
        return (true, 0);
    };
    let wait = starts.as_second() - Timestamp::now().as_second();
    if wait > 0 {
        return (false, wait);
    }
    if -wait < dates::MINUTES * 60 {
        return (true, wait);
    }
    match live {
        Some(live) => (!live.present(meeting).await.is_empty(), wait),
        None => (false, wait),
    }
}

/// The meetings set in a chat that are on or ahead, with who is coming by name and what the caller said
/// (`lumen_chat_read`).
pub(crate) async fn set_in(
    tx: &mut RequestTransaction,
    chat: Uuid,
) -> Result<Vec<Value>, ApiError> {
    type Row = (Uuid, String, Uuid, String, Option<Uuid>, Option<String>);
    let mut rows: Vec<Row> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.id,m.title,m.created_by,to_jsonb(m.starts)#>>'{{}}',m.series,m.rule->>'repeat' FROM chat_meetings m WHERE m.chat_id=$1 AND m.starts IS NOT NULL AND {OPEN} ORDER BY m.starts,m.id")))
        .bind(chat)
        .fetch_all(tx.connection())
        .await?;
    // Of a series the time that counts.
    let live = livekit::load();
    let mut times = Vec::new();
    for row in &rows {
        if let Some(series) = row.4 {
            let state = state(live.as_ref(), row.0, row.3.parse().ok()).await;
            times.push((series, row.0, state));
        }
    }
    let past = passed(&times);
    rows.retain(|row| !past.contains(&row.0));
    if rows.is_empty() {
        return Ok(Vec::new());
    }
    let known = chat::accounts(tx).await?;
    let ids: Vec<Uuid> = rows.iter().map(|row| row.0).collect();
    let mut said = answers(tx, &ids, &known).await?;
    let me = tx.session.id;
    let names = |people: &[Uuid]| {
        people
            .iter()
            .filter_map(|id| known.get(id))
            .collect::<Vec<_>>()
    };
    Ok(rows
        .into_iter()
        .map(|(id, title, by, starts, _, repeat)| {
            let one = said.remove(&id).unwrap_or_default();
            let you = if by == me {
                "organizer"
            } else if one.coming.contains(&me) {
                "coming"
            } else if one.not.contains(&me) {
                "not_coming"
            } else {
                "open"
            };
            let mut meeting = json!({"id": id, "title": title, "starts": starts, "you": you, "coming": names(&one.coming),
                "not_coming": names(&one.not), "open": names(&one.open)});
            if let Some(repeat) = repeat {
                meeting["repeat"] = json!(repeat);
            }
            meeting
        })
        .collect())
}

/// A meeting set for a time that is yet to come, for one who may answer it.
pub(crate) struct Ahead {
    pub(crate) chat: Uuid,
    pub(crate) title: String,
    /// The name of the group it is in; `None` between two.
    pub(crate) group: Option<String>,
    pub(crate) by: Uuid,
    pub(crate) starts: Timestamp,
    /// Of one time of a series: the series and the zone its times are kept in.
    pub(crate) series: Option<Uuid>,
    pub(crate) zone: Option<String>,
}

/// The meeting as the caller may answer it: they are in its chat and did not set it, and its time is yet to come.
pub(crate) async fn ahead(tx: &mut RequestTransaction, meeting: Uuid) -> Result<Ahead, ApiError> {
    #[rustfmt::skip]
    let found: Option<Found> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.chat_id,m.title,CASE WHEN c.kind='group' THEN c.name END,m.created_by,to_jsonb(m.starts)#>>'{{}}',m.starts>clock_timestamp(),m.series,m.rule->>'timezone' FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE m.id=$1 AND {OPEN}")))
        .bind(meeting)
        .fetch_optional(tx.connection())
        .await?;
    let (chat, title, group, by, starts, yet, series, zone) = found.ok_or(GONE)?;
    let starts = starts.ok_or(NOT_SET)?;
    if by == tx.session.id {
        return Err(ORGANIZED);
    }
    if yet != Some(true) {
        return Err(BEGUN);
    }
    Ok(Ahead {
        chat,
        title,
        group,
        by,
        starts: starts.parse().map_err(|_| invalid())?,
        series,
        zone,
    })
}

/// „Ich komme“ or „Ich komme nicht“ of the caller to the meeting as it stood at `starts`. The others see it, the
/// caller's invitation is done with and their Termin follows; `false` where their calendar could not.
pub(crate) async fn answer(
    tx: &mut RequestTransaction,
    meeting: Uuid,
    coming: bool,
    starts: jiff::Timestamp,
) -> Result<bool, ApiError> {
    let (chat, _, _) = seen(tx, meeting).await?;
    // A move, the start and other answers wait: what is read from here on holds until this one is written.
    lock(tx, chat).await?;
    let set = ahead(tx, meeting).await?;
    if set.starts != starts {
        return Err(MOVED);
    }
    let before: Option<bool> = sqlx::query_scalar(
        "SELECT coming FROM meeting_answers WHERE meeting_id=$1 AND user_id=lumen_uid()",
    )
    .bind(meeting)
    .fetch_optional(tx.connection())
    .await?;
    // The same answer again is no news; it only sees to the Termin once more.
    let changed = before != Some(coming);
    if changed {
        sqlx::query("INSERT INTO meeting_answers(meeting_id,chat_id,user_id,coming) VALUES($1,$2,lumen_uid(),$3) ON CONFLICT(meeting_id,user_id) DO UPDATE SET coming=excluded.coming,answered=clock_timestamp()")
            .bind(meeting)
            .bind(set.chat)
            .bind(coming)
            .execute(tx.connection())
            .await?;
    }
    let sender = chat::names(tx).await?.remove(&set.by).unwrap_or_default();
    let meant = (set.title.as_str(), set.group.as_deref(), sender.as_str());
    let of = set
        .series
        .map(|series| (series, set.zone.as_deref().unwrap_or("UTC")));
    let held = dates::answer(tx, (set.chat, meeting), of, coming, meant, set.starts).await?;
    if changed {
        taken_up(tx, set.chat, meeting).await?;
        let me = tx.session.id;
        missed(tx, meeting, &set, coming.then_some(me)).await?;
        tx.chat_announce(set.chat, None).await?;
    }
    Ok(held)
}

/// Who set the meeting hears of a „nicht“, and nobody else: one Mitteilung under the meeting's key that names the latest
/// one (`origin.declined`, with the time of that answer, so that a later „nicht“ of the same person is news to them).
/// `back` is one whose „nicht“ no longer counts, who comes after all or has left the chat: what names them names another
/// who still is not coming, or is done with. Without it the „nicht“ is new. All of it is read as who set the meeting:
/// who has just left the chat can read none of it.
async fn missed(
    tx: &mut RequestTransaction,
    meeting: Uuid,
    set: &Ahead,
    back: Option<Uuid>,
) -> Result<(), ApiError> {
    let known = chat::accounts(tx).await?;
    if !known.contains_key(&set.by) {
        return Ok(());
    }
    let me = tx.session.id;
    act_as(tx, set.by).await?;
    word(tx, meeting, set, back, &known).await?;
    act_as(tx, me).await
}

/// `missed`, while the transaction acts for who set the meeting.
async fn word(
    tx: &mut RequestTransaction,
    meeting: Uuid,
    set: &Ahead,
    back: Option<Uuid>,
    known: &HashMap<Uuid, String>,
) -> Result<(), ApiError> {
    let muted: Option<bool> = sqlx::query_scalar(
        "SELECT muted FROM chat_members WHERE chat_id=$1 AND user_id=lumen_uid()",
    )
    .bind(set.chat)
    .fetch_optional(tx.connection())
    .await?;
    if muted != Some(false) {
        return Ok(());
    }
    let not: Vec<(Uuid, String)> = sqlx::query_as("SELECT user_id,to_jsonb(answered)#>>'{}' FROM meeting_answers WHERE meeting_id=$1 AND NOT coming ORDER BY answered DESC,user_id")
        .bind(meeting)
        .fetch_all(tx.connection())
        .await?;
    let latest = not
        .into_iter()
        .find_map(|(person, at)| known.get(&person).map(|name| (person, name, at)));
    let key = format!("meeting:{meeting}");
    // Taking a „nicht“ back touches only what names the one whose it was.
    if let Some(back) = back {
        let named: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM notifications WHERE user_id=lumen_uid() AND source_key=$1 AND NOT (read AND resolved) AND origin->>'declined'=$2)")
            .bind(&key)
            .bind(back.to_string())
            .fetch_one(tx.connection())
            .await?;
        if !named {
            return Ok(());
        }
    }
    let Some((person, name, at)) = latest else {
        return answered(tx, set.chat, meeting, true).await;
    };
    let name: String = name.chars().take(100).collect();
    let title = match &set.group {
        Some(group) => format!("{name} kommt nicht zur Besprechung in „{group}“"),
        None => format!("{name} kommt nicht zu deiner Besprechung"),
    };
    let origin = json!({"kind": "chat", "id": set.chat, "meeting": meeting, "declined": person, "answered": at});
    if back.is_some() {
        // No news to her: what stands names another one now, stays read or unread, and calls no device.
        let id: i64 = sqlx::query_scalar("UPDATE notifications SET title=$2,origin=$3 WHERE user_id=lumen_uid() AND source_key=$1 RETURNING id")
            .bind(&key)
            .bind(&title)
            .bind(SqlJson(&origin))
            .fetch_one(tx.connection())
            .await?;
        crate::events::account(tx, "notification.changed", json!({"id": id})).await?;
        return Ok(());
    }
    let prefs = delivery::settings(tx).await?;
    let notice = Notice {
        task_id: None,
        title: &title,
        body: &set.title,
        kind: "message",
        key: &key,
        origin,
        attention: false,
        proactive: false,
        visible: jiff::Timestamp::now(),
    };
    delivery::publish(tx, notice, &prefs).await?;
    Ok(())
}

/// The set meetings of a chat that are yet to begin to which this person said they are not coming, read while they are
/// still in it: their answers go with the membership.
pub(crate) async fn said_no(
    tx: &mut RequestTransaction,
    chat: Uuid,
    person: Uuid,
) -> Result<Vec<(Uuid, Ahead)>, ApiError> {
    #[rustfmt::skip]
    let found: Vec<(Uuid, String, Option<String>, Uuid, String)> = sqlx::query_as("SELECT m.id,m.title,CASE WHEN c.kind='group' THEN c.name END,m.created_by,to_jsonb(m.starts)#>>'{}' FROM meeting_answers a JOIN chat_meetings m ON m.id=a.meeting_id JOIN chats c ON c.id=m.chat_id WHERE m.chat_id=$1 AND a.user_id=$2 AND NOT a.coming AND m.ended IS NULL AND m.starts>clock_timestamp() ORDER BY m.id")
        .bind(chat)
        .bind(person)
        .fetch_all(tx.connection())
        .await?;
    found
        .into_iter()
        .map(|(meeting, title, group, by, starts)| {
            let starts = starts.parse().map_err(|_| invalid())?;
            // The word about a „nicht“ asks nothing of the series.
            let (series, zone) = (None, None);
            Ok((
                meeting,
                Ahead {
                    chat,
                    title,
                    group,
                    by,
                    starts,
                    series,
                    zone,
                },
            ))
        })
        .collect()
}

/// They are out of the chat: what told who set one of these meetings of their „nicht“ names another, or is done with.
pub(crate) async fn gone(
    tx: &mut RequestTransaction,
    meetings: Vec<(Uuid, Ahead)>,
    person: Uuid,
) -> Result<(), ApiError> {
    for (meeting, set) in meetings {
        missed(tx, meeting, &set, Some(person)).await?;
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Answering {
    coming: bool,
    /// The meeting's time as the page shows it: moved meanwhile, nothing is answered.
    starts: String,
}

pub async fn reply(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Answering>(&db, request).await?;
    let starts = body.starts.parse().map_err(|_| invalid())?;
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    livekit::load().ok_or(OFF)?;
    let held = answer(&mut tx, meeting, body.coming, starts).await?;
    tx.commit().await?;
    let mut result = json!({"id": meeting});
    if !held {
        result["calendar_failed"] = json!(true);
    }
    Ok(Json(result))
}

fn uuid(value: &Value) -> Option<Uuid> {
    value.as_str()?.parse().ok()
}

/// The meetings of the caller's chats that are on or set. `on` is false where meetings are not set up, and then
/// there is nothing to show. `hears`: what is said can be written, so the page offers the transcript.
pub async fn list(State(db): State<Database>, headers: HeaderMap) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::GET).await?;
    let Some(live) = livekit::load() else {
        tx.commit().await?;
        return Ok(Json(json!({"on": false, "meetings": []})));
    };
    let lasts = dates::MINUTES * 60;
    let rows: Vec<(Uuid, i32, SqlJson<Value>)> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.id,m.link,jsonb_build_object('id',m.id,'chat',m.chat_id,'title',m.title,'starts',m.starts,'begins_in',ceil(extract(epoch FROM m.starts-clock_timestamp()))::bigint,'waits',m.starts-make_interval(mins=>$1::int)>clock_timestamp(),'ends_in',ceil(extract(epoch FROM m.starts-clock_timestamp()))::bigint+{lasts},'created',m.created,'by',m.created_by,'host',{HOST},'script',m.script,'series',m.series,'repeat',m.rule->>'repeat','recurrence',m.rule->'recurrence','zone',m.rule->>'timezone','call',CASE WHEN m.starts IS NULL AND m.created_by=lumen_uid() AND c.kind<>'group' THEN jsonb_build_object('seconds',ceil(extract(epoch FROM m.created+{RING}*interval '1 second'-clock_timestamp()))::int,'to',(SELECT o.user_id FROM chat_members o WHERE o.chat_id=m.chat_id AND o.user_id<>lumen_uid()),'answered',(SELECT a.coming FROM meeting_answers a WHERE a.meeting_id=m.id AND a.user_id<>lumen_uid())) END,
        'ring',CASE WHEN m.starts IS NULL AND m.created_by<>lumen_uid() THEN (
            SELECT jsonb_build_object('seconds',ceil(extract(epoch FROM r.ends-clock_timestamp()))::int)
                || CASE WHEN c.kind='group' THEN jsonb_build_object('group',c.name) ELSE jsonb_build_object('quiet',r.quiet) END
            FROM (SELECT coalesce((n.origin->>'ring')::timestamptz,m.created+{RING}*interval '1 second') AS ends,
                         n.origin->>'ring' IS NULL AS quiet
                  FROM notifications n WHERE n.user_id=lumen_uid() AND n.source_key='meeting:'||m.id
                    AND NOT n.read AND NOT n.resolved AND NOT n.archived AND n.snoozed_until IS NULL) r
            WHERE r.ends>clock_timestamp() AND (c.kind<>'group' OR NOT r.quiet)
        ) END) FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE {OPEN} ORDER BY coalesce(m.starts,m.created),m.id")))
        .bind(dates::REMIND)
        .fetch_all(tx.connection())
        .await?;
    let taped = meeting_recording::taping();
    let mut meetings: Vec<Value> = rows
        .into_iter()
        .map(|(id, link, row)| {
            let mut meeting = row.0;
            // One guest link for every time of a series.
            let of = uuid(&meeting["series"]).unwrap_or(id);
            meeting["key"] = json!(live.guest_key(of, link));
            meeting["recording"] = json!(taped.contains(&id));
            meeting
        })
        .collect();
    crate::chat_guests::links(&db, &mut tx, &mut meetings).await?;
    dates::mark(&mut tx, &mut meetings).await?;
    let id_of = |meeting: &Value| {
        meeting["id"]
            .as_str()
            .and_then(|id| id.parse::<Uuid>().ok())
    };
    let set: Vec<Uuid> = meetings
        .iter()
        .filter(|meeting| !meeting["starts"].is_null())
        .filter_map(id_of)
        .collect();
    if !set.is_empty() {
        let known = chat::accounts(&mut tx).await?;
        let mut said = answers(&mut tx, &set, &known).await?;
        for meeting in &mut meetings {
            if let Some(one) = id_of(meeting).and_then(|id| said.remove(&id)) {
                meeting["answers"] = json!(one);
            }
        }
    }
    let calls = |meeting: &Value| !meeting["ring"].is_null() || !meeting["call"].is_null();
    if meetings.iter().any(calls) {
        let known = chat::names(&mut tx).await?;
        let name = |id: &Value| uuid(id).and_then(|id| known.get(&id));
        for meeting in meetings.iter_mut() {
            if !meeting["ring"].is_null() {
                meeting["ring"]["from"] = json!(name(&meeting["by"]));
            }
            if let Some(call) = meeting["call"].as_object_mut() {
                let to = call.remove("to").unwrap_or_default();
                call.insert("name".into(), json!(name(&to)));
            }
        }
    }
    tx.commit().await?;
    // `on` as `running` has it, so the page offers „Beitreten“ alone: only one past its time asks LiveKit who is there.
    let live = &live;
    futures_util::future::join_all(meetings.iter_mut().map(|meeting| async move {
        let on = match meeting["ends_in"].as_i64() {
            Some(left) if left <= 0 => {
                let id = meeting["id"].as_str().and_then(|id| id.parse().ok());
                !live.present(id.unwrap_or_default()).await.is_empty()
            }
            _ => meeting["begins_in"].as_i64().is_none_or(|wait| wait <= 0),
        };
        meeting["on"] = json!(on);
    }))
    .await;
    // A repeating meeting stands once, with the time that counts.
    let times: Vec<_> = meetings
        .iter()
        .filter_map(|meeting| {
            let wait = meeting["begins_in"].as_i64().unwrap_or_default();
            let state = (meeting["on"] == true, wait);
            Some((uuid(&meeting["series"])?, uuid(&meeting["id"])?, state))
        })
        .collect();
    let past = passed(&times);
    meetings.retain(|meeting| uuid(&meeting["id"]).is_none_or(|id| !past.contains(&id)));
    Ok(Json(
        json!({"on": true, "hears": media_catalog::speech_ready(), "meetings": meetings}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Opening {
    #[serde(default)]
    title: String,
    /// RFC 3339; without it the meeting begins now.
    starts: Option<String>,
    /// A new one for each meeting that is meant; the same again, after a lost answer, finds that meeting.
    key: Option<Uuid>,
    /// Of a meeting that repeats, as a Termin of the calendar says it, in the zone `timezone` ("UTC" without one).
    repeat: Option<String>,
    recurrence: Option<Value>,
    timezone: Option<String>,
}

/// Starts a meeting in a chat, or sets one for a time. Starting while one is on (`running`) answers that one: a chat
/// has one at a time.
pub async fn start(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Opening>(&db, request).await?;
    let title = line(&body.title, TITLE)?;
    let starts = body
        .starts
        .map(|value| value.parse::<jiff::Timestamp>().map_err(|_| invalid()))
        .transpose()?;
    let (starts, rule) = match (body.repeat, starts) {
        (None, starts) if body.recurrence.is_none() => (starts, None),
        (Some(repeat), Some(at)) => {
            let zone = body.timezone.as_deref().unwrap_or("UTC");
            let (rule, first) = rule(at, &repeat, body.recurrence, zone)?;
            (Some(first), Some(rule))
        }
        _ => return Err(invalid()),
    };
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    livekit::load().ok_or(OFF)?;
    let set = (starts, rule.as_ref());
    let (id, _, failed) = open(&mut tx, chat, &title, set, body.key).await?;
    tx.commit().await?;
    // Only the organizer's reply, never the meeting shared with the chat.
    let mut result = json!({"id": id});
    if !failed.is_empty() {
        result["calendar_failed"] = json!(failed);
    }
    Ok(Json(result))
}

/// The meeting of this chat that is on: one begun at once and not ended, or a set one whose time has come and lasts
/// (`dates::MINUTES`), or else that somebody is still in. „Besprechung starten“ leads into it.
pub(crate) async fn running(
    tx: &mut RequestTransaction,
    chat: Uuid,
) -> Result<Option<Uuid>, ApiError> {
    // Those on by the clock stand first: the one begun at once, then the set one that began last.
    let began: Vec<(Uuid, bool)> = sqlx::query_as(sqlx::AssertSqlSafe(format!(
        "SELECT m.id,coalesce(m.starts>clock_timestamp()-$2*interval '1 minute',true) FROM chat_meetings m WHERE m.chat_id=$1 AND (m.starts IS NULL OR m.starts<=clock_timestamp()) AND {OPEN} ORDER BY 2 DESC,m.starts DESC NULLS FIRST"
    )))
    .bind(chat)
    .bind(dates::MINUTES)
    .fetch_all(tx.connection())
    .await?;
    if let Some(&(id, true)) = began.first() {
        return Ok(Some(id));
    }
    // LiveKit is asked about one overdue meeting after the other (2 s each at most, only where somebody set
    // one in the past day and nobody ended it), also while `open` holds the chat's meeting lock.
    if let Some(live) = livekit::load() {
        for (id, _) in began {
            if !live.present(id).await.is_empty() {
                return Ok(Some(id));
            }
        }
    }
    Ok(None)
}

/// Serialize inviting the members with a member muting the chat.
pub(crate) async fn lock(tx: &mut RequestTransaction, chat: Uuid) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended('lumen-meeting:'||$1,0))")
        .bind(chat.to_string())
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Sets a meeting in a chat the person is in for `starts`, or begins one now (`None`), which rings the others. `key`
/// names one that is meant: the same again finds it. With a `rule` (and its first time) it repeats. Answers the meeting that is meant and whether that is another one,
/// already on, so that this one was not made. The last value names calendar writes that failed on this request.
pub(crate) async fn open(
    tx: &mut RequestTransaction,
    chat: Uuid,
    title: &str,
    (starts, rule): (Option<jiff::Timestamp>, Option<&Value>),
    key: Option<Uuid>,
) -> Result<(Uuid, bool, Vec<String>), ApiError> {
    lock(tx, chat).await?;
    // Row security answers only a chat the caller is in.
    let (group, name): (bool, String) =
        sqlx::query_as("SELECT kind='group',name FROM chats WHERE id=$1")
            .bind(chat)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(NO_CHAT)?;
    let sent: Option<Uuid> = sqlx::query_scalar(
        "SELECT id FROM chat_meetings WHERE chat_id=$1 AND created_by=lumen_uid() AND client_key=$2",
    )
    .bind(chat)
    .bind(key)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(id) = sent {
        return Ok((id, false, Vec::new()));
    }
    if starts.is_some_and(|time| time <= jiff::Timestamp::now()) {
        return Err(PAST);
    }
    if starts.is_none()
        && let Some(id) = running(tx, chat).await?
    {
        return Ok((id, true, Vec::new()));
    }
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO chat_meetings(id,chat_id,created_by,title,starts,client_key,series,rule) VALUES($1,$2,lumen_uid(),$3,$4::text::timestamptz,$5,$6,$7)")
        .bind(id)
        .bind(chat)
        .bind(title)
        .bind(starts.map(|time| time.to_string()))
        .bind(key)
        .bind(rule.map(|_| id))
        .bind(rule.map(SqlJson))
        .execute(tx.connection())
        .await?;
    let told = if starts.is_some() {
        Told::Set
    } else {
        Told::Started
    };
    invite(tx, chat, id, group.then_some(name.as_str()), told).await?;
    let failed = if let Some(time) = starts {
        dates::set(
            tx,
            (chat, id),
            (title, group.then_some(name.as_str())),
            time,
            rule,
        )
        .await?
    } else {
        Vec::new()
    };
    tx.chat_announce(chat, None).await?;
    Ok((id, false, failed))
}

/// What the Mitteilung of a meeting says: that it began at once, was set for a time or moved to another one, or that
/// its time has come.
#[derive(Clone, Copy)]
pub(crate) enum Told<'a> {
    Started,
    Set,
    Moved(&'a str),
    /// One time of a series: from and to when, the key of the word about that time alone, and whether it is now the
    /// time ahead.
    Rescheduled(Timestamp, Timestamp, &'a str, bool),
    /// With its title, the time it was set for and who is in its room already.
    Begun {
        title: &'a str,
        starts: &'a str,
        inside: &'a [String],
    },
}

/// A Mitteilung to everyone else who has not muted the chat; it is settled when they join or the meeting ends.
/// One that begins at once also rings them, unless it is their quiet time or one they allowed Lumen ("Ruhe bis")
/// holds this chat back. Each new time of a set one is told anew. That its time has come is told to everyone, also who
/// set it, except to who is in the room or whom the calendar's reminder of that time calls: to the phone at once
/// like a call, without ringing. One key for all of these: each takes the place of the one before. Only a later time of
/// a series that was moved is told under a key of its own, so that it takes the place of no word about another time.
pub(crate) async fn invite(
    tx: &mut RequestTransaction,
    chat: Uuid,
    meeting: Uuid,
    group: Option<&str>,
    told: Told<'_>,
) -> Result<(), ApiError> {
    let known = chat::names(tx).await?;
    let me = tx.session.id;
    let named = |id: Uuid| -> Option<String> {
        known.get(&id).map(|name| name.chars().take(100).collect())
    };
    let members: Vec<(Uuid, bool)> =
        sqlx::query_as("SELECT user_id,muted FROM chat_members WHERE chat_id=$1 ORDER BY user_id")
            .bind(chat)
            .fetch_all(tx.connection())
            .await?;
    let key = match told {
        Told::Rescheduled(_, _, own, false) => own.to_owned(),
        _ => format!("meeting:{meeting}"),
    };
    let begun = matches!(told, Told::Begun { .. });
    // Who said they are not coming is not called; who set it neither, once all the others said so.
    let (mut absent, mut organizer) = (HashSet::new(), None);
    if let Told::Begun { inside, .. } = told {
        let by: Uuid = sqlx::query_scalar("SELECT created_by FROM chat_meetings WHERE id=$1")
            .bind(meeting)
            .fetch_one(tx.connection())
            .await?;
        let said = answers(tx, &[meeting], &known)
            .await?
            .remove(&meeting)
            .unwrap_or_default();
        // A guest never said so: with one in the chat, or in the room already (a guest by link is known only there),
        // who set it is called.
        if !said.not.is_empty()
            && said.open.is_empty()
            && said.coming.iter().all(|one| *one == by)
            && inside.iter().all(|one| *one == by.to_string())
            && crate::chat_guests::reading_along(tx, chat)
                .await?
                .is_empty()
        {
            absent.insert(by);
        }
        absent.extend(said.not);
        organizer = Some(by);
    }
    // one round per member inside the request, like a message; a job once groups have hundreds.
    for &(person, muted) in &members {
        if muted || !known.contains_key(&person) || person == me && !begun {
            continue;
        }
        act_as(tx, person).await?;
        // The word of the meeting tells of the moved time now: an earlier one about that time alone is done with.
        if let Told::Rescheduled(_, _, own, true) = told {
            put_away(tx, chat, own, true).await?;
        }
        // Whether or not who set it is called: the word that somebody is not coming is done with. The call replaces it.
        if organizer == Some(person) {
            answered(tx, chat, meeting, true).await?;
        }
        if let Told::Begun { starts, inside, .. } = told
            && (absent.contains(&person)
                || inside.contains(&person.to_string())
                || dates::reminded(tx, (chat, meeting), starts).await?)
        {
            continue;
        }
        let (title, body) = match (told, group) {
            (Told::Begun { title, .. }, Some(name)) => (
                format!("Besprechung in „{name}“ hat begonnen"),
                title.to_owned(),
            ),
            (Told::Begun { title, .. }, None) => {
                // Between two each reads the name of the other; with no account there is nobody to meet.
                let Some(other) = members
                    .iter()
                    .find(|(id, _)| *id != person)
                    .and_then(|(id, _)| named(*id))
                else {
                    continue;
                };
                (
                    format!("Deine Besprechung mit {other} hat begonnen"),
                    title.to_owned(),
                )
            }
            (_, group) => {
                let what = match told {
                    Told::Set => "angesetzt",
                    Told::Moved(_) | Told::Rescheduled(..) => "verschoben",
                    _ => "gestartet",
                };
                let sender = named(me).unwrap_or_default();
                match group {
                    Some(name) => (
                        format!("Besprechung in „{name}“ {what}"),
                        format!("Von {sender}"),
                    ),
                    None if matches!(told, Told::Started) => {
                        (format!("{sender} ruft an"), String::new())
                    }
                    None => (
                        format!("{sender} hat eine Besprechung {what}"),
                        String::new(),
                    ),
                }
            }
        };
        let mut prefs = delivery::settings(tx).await?;
        let mut origin = json!({"kind": "chat", "id": chat, "meeting": meeting});
        let mut body = body;
        match told {
            Told::Moved(start) => origin["moved"] = json!(start),
            Told::Rescheduled(old, new, ..) => {
                let zone = TimeZone::get(prefs.zone()).unwrap_or(TimeZone::UTC);
                let local = |at: Timestamp| {
                    at.to_zoned_datetime(zone.clone())
                        .strftime("%d.%m.%Y um %H:%M")
                        .to_string()
                };
                origin["moved"] = json!(new.to_string());
                // Moved there again after it was moved back, it is news again.
                origin["changed"] = json!(Timestamp::now().to_string());
                body = format!("Bisher {}, neu {}.", local(old), local(new));
            }
            Told::Begun { .. } => origin["begun"] = json!(true),
            _ => {}
        }
        if matches!(told, Told::Started | Told::Begun { .. }) {
            // A call is meant for her: to the phone at once, unless she chose otherwise.
            prefs = prefs.for_her("message");
        }
        if matches!(told, Told::Started) {
            let (from, until, zone) = prefs.quiet();
            let now = jiff::Timestamp::now();
            let held: bool = sqlx::query_scalar("SELECT lumen_quiet_until($1) IS NOT NULL")
                .bind(SqlJson(&origin))
                .fetch_one(tx.connection())
                .await?;
            if !held && delivery::quiet(zone, from, until, now)? == now {
                let end =
                    jiff::Timestamp::from_second(now.as_second() + RING).map_err(|_| invalid())?;
                origin["ring"] = json!(end.to_string());
            }
        }
        let notice = Notice {
            task_id: None,
            title: &title,
            body: &body,
            kind: "message",
            key: &key,
            origin,
            attention: false,
            proactive: false,
            visible: jiff::Timestamp::now(),
        };
        delivery::publish(tx, notice, &prefs).await?;
        if let Told::Begun { starts, .. } = told {
            dates::replaced(tx, meeting, starts).await?;
        }
    }
    act_as(tx, me).await
}

/// The step of the worker's clock: a meeting set for a time has come to it. Everyone in its chat is told, once
/// (`chat_meetings.begun`); after a server that was off, only while its Termin still lasts. How many it took up.
pub(crate) async fn begin(db: &Database) -> Result<usize, ApiError> {
    let (mut taken, mut failed) = (0, None);
    for (meeting, chat, actor) in db.meetings_due().await? {
        // Each alone, so that one that cannot be told holds up no other.
        match begins(db, meeting, chat, actor).await {
            Ok(done) => taken += usize::from(done),
            Err(error) => failed = Some(error),
        }
    }
    failed.map_or(Ok(taken), Err)
}

async fn begins(db: &Database, meeting: Uuid, chat: Uuid, actor: Uuid) -> Result<bool, ApiError> {
    // Who is in the room needs no telling. Asked before the transaction; without an answer everyone is told.
    let inside = match livekit::load() {
        Some(live) => live.present(meeting).await,
        None => Vec::new(),
    };
    let mut tx = db.mcp_actor(actor).await?;
    lock(&mut tx, chat).await?;
    let Some((title, starts, lasts, unheld)) = tx.meeting_begins(meeting, dates::MINUTES).await?
    else {
        return Ok(false);
    };
    // Nobody can call this series off any more: it ends here, in the calendars too.
    if let Some(series) = unheld {
        let rule: SqlJson<Value> = sqlx::query_scalar("SELECT rule FROM chat_meetings WHERE id=$1")
            .bind(meeting)
            .fetch_one(tx.connection())
            .await?;
        let now = Timestamp::now();
        let next = calendar_recurrence::next(&rule.0, now)?;
        tx.series_rule(series, None).await?;
        dates::series_off(&mut tx, chat, series, now, None).await?;
        // The word names the first time that will not be; of a rule that ends with this one there is none.
        if let Some(next) = next {
            let zone = TimeZone::get(rule.0["timezone"].as_str().unwrap_or("UTC"))
                .unwrap_or(TimeZone::UTC);
            let at: Timestamp = next["start"]
                .as_str()
                .and_then(|start| start.parse().ok())
                .ok_or_else(invalid)?;
            let day = at.to_zoned_datetime(zone).date();
            off(&mut tx, chat, series, (day, at), true, None).await?;
        }
    }
    if lasts {
        let (group, name): (bool, String) =
            sqlx::query_as("SELECT kind='group',name FROM chats WHERE id=$1")
                .bind(chat)
                .fetch_one(tx.connection())
                .await?;
        let told = Told::Begun {
            title: &title,
            starts: &starts,
            inside: &inside,
        };
        invite(&mut tx, chat, meeting, group.then_some(name.as_str()), told).await?;
    }
    tx.commit().await?;
    Ok(true)
}

/// What opens the room: the address and token of LiveKit, and the ticket under which one's speech is taken.
pub(crate) fn entry(
    live: &LiveKit,
    meeting: Uuid,
    identity: &str,
    name: &str,
    script: bool,
) -> Value {
    json!({"url": live.url, "token": live.pass(meeting, identity, name), "identity": identity, "meeting": meeting,
        "ticket": live.speak_ticket(meeting, identity, name), "script": script, "ports": live.ports})
}

/// The way into the room for a member of the chat. A second device of the same person takes the first one's place.
pub async fn join(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let live = livekit::load()
        .ok_or(OFF)?
        .for_request(&db, &headers)
        .await?;
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    let (chat, host, _) = seen(&mut tx, meeting).await?;
    taken_up(&mut tx, chat, meeting).await?;
    called(&mut tx, chat, meeting, true).await?;
    let script: bool = sqlx::query_scalar("SELECT script FROM chat_meetings WHERE id=$1")
        .bind(meeting)
        .fetch_one(tx.connection())
        .await?;
    let me = tx.session.id.to_string();
    let mut value = entry(&live, meeting, &me, &tx.session.name, script);
    value["host"] = json!(host);
    tx.commit().await?;
    Ok(Json(value))
}

/// The caller has answered the call: their Mitteilung is read, and settled once they are in. That ends the ringing
/// on all their devices.
pub(crate) async fn answered(
    tx: &mut RequestTransaction,
    chat: Uuid,
    meeting: Uuid,
    joined: bool,
) -> Result<(), ApiError> {
    put_away(tx, chat, &format!("meeting:{meeting}"), joined).await
}

/// The caller answered this time or goes into it: also the word that it had been moved here is done with.
async fn taken_up(tx: &mut RequestTransaction, chat: Uuid, meeting: Uuid) -> Result<(), ApiError> {
    answered(tx, chat, meeting, true).await?;
    let moved: Vec<String> = sqlx::query_scalar("SELECT n.source_key FROM notifications n JOIN chat_meetings m ON m.id=$1 WHERE n.user_id=lumen_uid() AND n.source_key LIKE 'meeting:'||m.series||':moved:%' AND (n.origin->>'moved')::timestamptz=m.starts")
        .bind(meeting)
        .fetch_all(tx.connection())
        .await?;
    for key in moved {
        put_away(tx, chat, &key, true).await?;
    }
    Ok(())
}

/// `answered`, for the Mitteilung under this key.
async fn put_away(
    tx: &mut RequestTransaction,
    chat: Uuid,
    key: &str,
    joined: bool,
) -> Result<(), ApiError> {
    let read: Vec<i64> = sqlx::query_scalar("UPDATE notifications SET read=true,resolved=resolved OR $2,push_pending=false WHERE user_id=lumen_uid() AND source_key=$1 AND NOT (read AND (resolved OR NOT $2)) RETURNING id")
        .bind(key)
        .bind(joined)
        .fetch_all(tx.connection())
        .await?;
    if read.is_empty() {
        return Ok(());
    }
    for id in read {
        crate::events::account(tx, "notification.changed", json!({"id": id})).await?;
    }
    // A window with the right "chat" alone hears nothing of Mitteilungen.
    crate::events::account(tx, "chat.changed", json!({"id": chat})).await
}

/// What the one who was called said, for who called to read (`list`): taken or declined. Only for a call, so never in
/// a group and never of a set meeting; a „no“ of another page never takes a „yes“ back.
async fn called(
    tx: &mut RequestTransaction,
    chat: Uuid,
    meeting: Uuid,
    coming: bool,
) -> Result<(), ApiError> {
    let said = sqlx::query("INSERT INTO meeting_answers(meeting_id,chat_id,user_id,coming) SELECT m.id,m.chat_id,lumen_uid(),$2 FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE m.id=$1 AND m.starts IS NULL AND c.kind<>'group' AND m.created_by<>lumen_uid() ON CONFLICT (meeting_id,user_id) DO UPDATE SET coming=true,answered=clock_timestamp() WHERE excluded.coming AND NOT meeting_answers.coming")
        .bind(meeting)
        .bind(coming)
        .execute(tx.connection())
        .await?;
    if said.rows_affected() > 0 {
        tx.chat_announce(chat, None).await?;
    }
    Ok(())
}

/// What „Ablehnen“ says with it. A page or an app that only stops the ringing sends nothing.
#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct Stopping {
    #[serde(default)]
    declined: bool,
}

/// Stops the ringing on the recipient's devices: "Später", "Ablehnen", and both buttons of the iPhone.
/// The Mitteilung stays open, to join from later.
pub async fn later(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let Stopping { declined } = if body.is_empty() {
        Stopping::default()
    } else {
        serde_json::from_slice(&body).map_err(|_| invalid())?
    };
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    let (chat, _, _) = seen(&mut tx, meeting).await?;
    answered(&mut tx, chat, meeting, false).await?;
    if declined {
        called(&mut tx, chat, meeting, false).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"id": meeting})))
}

/// „Ton und Bild prüfen“ of the administration: the way into a room of its own that is no meeting, so nobody is told
/// and nothing is written. The page goes in without microphone or camera and out again (`reach` in meeting.tsx).
pub async fn check(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let live = livekit::load()
        .ok_or(OFF)?
        .for_request(&db, &headers)
        .await?;
    let tx = chat::begin(&db, &headers, Method::POST).await?;
    crate::inbox_calendar::admin(&tx)?;
    let me = tx.session.id.to_string();
    let token = live.pass(Uuid::new_v4(), &me, &tx.session.name);
    let value = json!({"url": live.url, "token": token, "ports": live.ports});
    tx.commit().await?;
    Ok(Json(value))
}

/// What „beenden“ and „absagen“ may say of a repeating meeting; a meeting held once reads nothing of it.
#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct Ending {
    scope: Option<Scope>,
    /// With "once": the day of that time in the zone of the series. Without it the day of the meeting asked of.
    day: Option<String>,
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Scope {
    /// One time of the series.
    Once,
    /// All that are still to come.
    All,
}

/// Ends a meeting for everyone. It has ended even where LiveKit does not answer; `closed` says whether its room is.
/// Of a repeating one nothing is called off without a `scope`: ahead of its time only its room closes, so that a page
/// or an app that knows nothing of series can lose no time of it. With nobody in that room such a page meant „Absagen“,
/// and is told to load anew.
pub async fn end(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let ending: Ending = if body.is_empty() {
        Ending::default()
    } else {
        serde_json::from_slice(&body).map_err(|_| invalid())?
    };
    let day = ending
        .day
        .map(|day| day.parse::<Date>().map_err(|_| invalid()))
        .transpose()?;
    let (mut tx, chat) = hosted(&db, &headers, meeting).await?;
    let live = livekit::load().ok_or(OFF)?;
    // Answers and a move of the meeting wait until it has ended, and then find it gone.
    lock(&mut tx, chat).await?;
    let (series, ahead): (Option<Uuid>, bool) = sqlx::query_as(
        "SELECT series,coalesce(starts>clock_timestamp(),false) FROM chat_meetings WHERE id=$1",
    )
    .bind(meeting)
    .fetch_one(tx.connection())
    .await?;
    let stays = series.is_some() && ahead && ending.scope.is_none();
    let room = match (series, ending.scope) {
        (Some(series), Some(Scope::Once)) => once(&mut tx, chat, (series, meeting), day).await?,
        (Some(series), Some(Scope::All)) => all(&mut tx, chat, series).await?,
        (Some(_), None) if ahead => Some(meeting),
        _ => {
            // Called off before it begins: its Termin goes from the calendars. One that has begun leaves it: it happened.
            if ahead {
                dates::called_off(&mut tx, chat, meeting).await?;
            }
            tx.end_meeting(meeting).await?;
            Some(meeting)
        }
    };
    tx.commit().await?;
    if stays && live.present(meeting).await.is_empty() {
        return Err(REPEATS);
    }
    let closed = match room {
        Some(room) => !matches!(
            live.call("DeleteRoom", room, json!({})).await,
            Err(Missed::Unreachable)
        ),
        None => true,
    };
    let mut answer = json!({"id": meeting, "closed": closed});
    if stays {
        answer["stays"] = json!(true);
    }
    Ok(Json(answer))
}

/// The time of a series on `day` that is still to come (`ahead` is the next one) and not called off.
fn time_of(
    rule: &Value,
    zone: &TimeZone,
    ahead: Timestamp,
    day: Date,
) -> Result<(Timestamp, Value), ApiError> {
    let midnight = zone
        .to_ambiguous_timestamp(day.at(0, 0, 0, 0))
        .compatible()
        .map_err(|_| invalid())?;
    let time = calendar_recurrence::next(rule, midnight.max(ahead))?.ok_or(NO_DAY)?;
    let at: Timestamp = time["start"]
        .as_str()
        .and_then(|start| start.parse().ok())
        .ok_or_else(invalid)?;
    if at.to_zoned_datetime(zone.clone()).date() != day {
        return Err(NO_DAY);
    }
    Ok((at, time))
}

/// A set meeting the caller may call off (who set it, or who manages the group), as Lumen's card shows it: one held once,
/// or a repeating one, named by its series or by one of its open meetings.
pub(crate) struct Calloff {
    /// Of one held once, its own id.
    pub(crate) series: Uuid,
    pub(crate) once: bool,
    pub(crate) chat: Uuid,
    pub(crate) title: String,
    /// The time that is to be called off: that of the day asked for, else the next one.
    pub(crate) at: Timestamp,
}

pub(crate) async fn callable(
    tx: &mut RequestTransaction,
    meeting: Uuid,
    day: Option<Date>,
) -> Result<Calloff, ApiError> {
    type Row = (
        Option<Uuid>,
        Uuid,
        String,
        bool,
        Option<SqlJson<Value>>,
        Option<String>,
        bool,
    );
    let rows: Vec<Row> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.series,m.chat_id,m.title,{HOST},m.rule,to_jsonb(m.starts)#>>'{{}}',m.begun IS NOT NULL FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE coalesce(m.series,m.id)=(SELECT coalesce(series,id) FROM chat_meetings WHERE id=$1) AND {OPEN} ORDER BY m.starts")))
        .bind(meeting)
        .fetch_all(tx.connection())
        .await?;
    let first = rows.first().ok_or(GONE)?;
    if !first.3 {
        return Err(HOSTS);
    }
    let when = |text: &Option<String>| {
        let text = text.as_deref().ok_or(GONE)?;
        text.parse::<Timestamp>().map_err(|_| invalid())
    };
    let Some(series) = first.0 else {
        // Held once: it is called off as a whole, while it is still to come; a day must be its own, in her zone.
        let at = when(&first.5)?;
        if at <= Timestamp::now() {
            return Err(GONE);
        }
        let mine = crate::notification_delivery::settings(tx).await?;
        let zone = TimeZone::get(mine.zone()).unwrap_or(TimeZone::UTC);
        if day.is_some_and(|day| day != at.to_zoned_datetime(zone).date()) {
            return Err(NO_DAY);
        }
        return Ok(Calloff {
            series: meeting,
            once: true,
            chat: first.1,
            title: first.2.clone(),
            at,
        });
    };
    let next = rows.iter().find(|row| !row.6);
    let rule = &next.unwrap_or(first).4.as_ref().ok_or(GONE)?.0;
    let zone = TimeZone::get(rule["timezone"].as_str().unwrap_or("UTC")).unwrap_or(TimeZone::UTC);
    let at = match day {
        None => when(&next.ok_or(GONE)?.5)?,
        Some(day) => {
            // One that has begun is not called off, as one held once is not: it is ended in its room or on its card.
            // So a card asked for before its time, and allowed once it is on, ends nothing.
            for row in rows.iter().filter(|row| row.6) {
                if when(&row.5)?.to_zoned_datetime(zone.clone()).date() == day {
                    return Err(BEGUN);
                }
            }
            let at = time_of(rule, &zone, when(&next.ok_or(NO_DAY)?.5)?, day)?.0;
            if at <= Timestamp::now() {
                return Err(BEGUN);
            }
            at
        }
    };
    Ok(Calloff {
        series,
        once: false,
        chat: first.1,
        title: first.2.clone(),
        at,
    })
}

/// Calls off what `callable` says the caller may, as `end` does: the meeting held once, or the time of `day` or all
/// still to come of a series. Answers the room to close.
pub(crate) async fn call_off(
    tx: &mut RequestTransaction,
    off: &Calloff,
    day: Option<Date>,
) -> Result<Option<Uuid>, ApiError> {
    let (chat, series) = (off.chat, off.series);
    lock(tx, chat).await?;
    match day {
        _ if off.once => {
            dates::called_off(tx, chat, series).await?;
            tx.end_meeting(series).await?;
            Ok(Some(series))
        }
        Some(day) => once(tx, chat, (series, series), Some(day)).await,
        None => all(tx, chat, series).await,
    }
}

/// One time of a series is off: the one of `day`, else of the day of `meeting`. One that has begun is ended as it is.
/// One still to come is cancelled in the rule and in every calendar and everyone is told; where it is the next one, the
/// one after it is made at once. Answers the room to close.
async fn once(
    tx: &mut RequestTransaction,
    chat: Uuid,
    (series, meeting): (Uuid, Uuid),
    day: Option<Date>,
) -> Result<Option<Uuid>, ApiError> {
    type Row = (Uuid, String, Option<SqlJson<Value>>, bool);
    // One that began and was never ended is one no more once it has fallen away (`OPEN`).
    let rows: Vec<Row> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.id,to_jsonb(m.starts)#>>'{{}}',m.rule,m.begun IS NOT NULL FROM chat_meetings m WHERE m.series=$1 AND m.ended IS NULL AND (m.begun IS NULL OR {OPEN}) ORDER BY m.starts")))
        .bind(series)
        .fetch_all(tx.connection())
        .await?;
    let mut rule = rows
        .iter()
        .find(|row| !row.3)
        .or_else(|| rows.first())
        .and_then(|row| row.2.as_ref().map(|rule| rule.0.clone()));
    let zone = rule
        .as_ref()
        .and_then(|rule| TimeZone::get(rule["timezone"].as_str()?).ok())
        .unwrap_or(TimeZone::UTC);
    let when = |text: &str| text.parse::<Timestamp>().map_err(|_| invalid());
    let on = |at: Timestamp| at.to_zoned_datetime(zone.clone()).date();
    let day = match (day, rows.iter().find(|row| row.0 == meeting)) {
        (Some(day), _) => day,
        (None, Some(row)) => on(when(&row.1)?),
        (None, None) => return Err(NO_DAY),
    };
    for row in rows.iter().filter(|row| row.3) {
        if on(when(&row.1)?) == day {
            tx.end_meeting(row.0).await?;
            return Ok(Some(row.0));
        }
    }
    let next = rows.iter().find(|row| !row.3).ok_or(NO_DAY)?;
    let rule = rule.as_mut().ok_or(NO_DAY)?;
    let ahead = when(&next.1)?;
    let (at, time) = time_of(rule, &zone, ahead, day)?;
    if rule["_exceptions"]
        .as_object()
        .is_some_and(|all| all.len() >= 200)
    {
        return Err(FULL);
    }
    let key = time["occurrence_key"].as_str().ok_or_else(invalid)?;
    rule["_exceptions"][key] = json!({"sequence": time["series_sequence"], "cancelled": true});
    tx.series_rule(series, Some(rule)).await?;
    let of = key.parse().map_err(|_| invalid())?;
    dates::series_off(tx, chat, series, at, Some(of)).await?;
    let room = if at == ahead {
        tx.end_meeting(next.0).await?;
        Some(next.0)
    } else {
        None
    };
    let me = tx.session.id;
    off(tx, chat, series, (day, at), false, Some(me)).await?;
    tx.chat_announce(chat, None).await?;
    Ok(room)
}

/// Every time of a series still to come is off: no further one is made, the calendars lose them and everyone is told,
/// with the time of the first that will not be. The one that is on stays as it is.
async fn all(
    tx: &mut RequestTransaction,
    chat: Uuid,
    series: Uuid,
) -> Result<Option<Uuid>, ApiError> {
    let next: Option<(Uuid, String, Option<String>)> = sqlx::query_as("SELECT id,to_jsonb(starts)#>>'{}',rule->>'timezone' FROM chat_meetings WHERE series=$1 AND ended IS NULL AND begun IS NULL")
        .bind(series)
        .fetch_optional(tx.connection())
        .await?;
    // Nothing is to come: called off already, or the last time of a series that ends is on. No second word.
    let Some((next, starts, zone)) = next else {
        return Ok(None);
    };
    tx.series_rule(series, None).await?;
    let zone = TimeZone::get(zone.as_deref().unwrap_or("UTC")).unwrap_or(TimeZone::UTC);
    let at: Timestamp = starts.parse().map_err(|_| invalid())?;
    tx.end_meeting(next).await?;
    dates::series_off(tx, chat, series, Timestamp::now(), None).await?;
    let me = tx.session.id;
    let day = at.to_zoned_datetime(zone).date();
    off(tx, chat, series, (day, at), true, Some(me)).await?;
    tx.chat_announce(chat, None).await?;
    Ok(Some(next))
}

/// Tells everyone in the chat that the time of a series on `day` (at `at`) is off, or all from `at` on: under the key of
/// the series, one for each day, so that no later word takes its place. Not who called it off (`skip`), nor who muted
/// the chat.
async fn off(
    tx: &mut RequestTransaction,
    chat: Uuid,
    series: Uuid,
    (day, at): (Date, Timestamp),
    all: bool,
    skip: Option<Uuid>,
) -> Result<(), ApiError> {
    let known = chat::names(tx).await?;
    let me = tx.session.id;
    let (group, name): (bool, String) =
        sqlx::query_as("SELECT kind='group',name FROM chats WHERE id=$1")
            .bind(chat)
            .fetch_one(tx.connection())
            .await?;
    let members: Vec<(Uuid, bool)> =
        sqlx::query_as("SELECT user_id,muted FROM chat_members WHERE chat_id=$1 ORDER BY user_id")
            .bind(chat)
            .fetch_all(tx.connection())
            .await?;
    let key = if all {
        format!("meeting:{series}:ended")
    } else {
        format!("meeting:{series}:{day}")
    };
    for &(person, muted) in &members {
        if muted || !known.contains_key(&person) {
            continue;
        }
        act_as(tx, person).await?;
        // What told that one of these times had been moved is done with.
        let moved: Vec<i64> = sqlx::query_scalar("UPDATE notifications SET read=true,resolved=true,push_pending=false WHERE user_id=lumen_uid() AND source_key LIKE $1 AND NOT (read AND resolved) AND ((origin->>'moved')::timestamptz=$2::text::timestamptz OR $3 AND (origin->>'moved')::timestamptz>$2::text::timestamptz) RETURNING id")
            .bind(format!("meeting:{series}:moved:%"))
            .bind(at.to_string())
            .bind(all)
            .fetch_all(tx.connection())
            .await?;
        for id in moved {
            crate::events::account(tx, "notification.changed", json!({"id": id})).await?;
        }
        if skip == Some(person) {
            continue;
        }
        let title = if group {
            if all {
                format!("Besprechung in „{name}“ fällt künftig aus")
            } else {
                format!("Besprechung in „{name}“ fällt aus")
            }
        } else {
            // Where the account of the other one is gone, the word comes all the same, without a name.
            let other: Option<String> = members
                .iter()
                .find(|(id, _)| *id != person)
                .and_then(|(id, _)| known.get(id))
                .map(|name| name.chars().take(100).collect());
            match (other, all) {
                (Some(other), true) => format!("Deine Besprechung mit {other} fällt künftig aus"),
                (Some(other), false) => format!("Deine Besprechung mit {other} fällt aus"),
                (None, true) => "Deine Besprechung fällt künftig aus".to_owned(),
                (None, false) => "Deine Besprechung fällt aus".to_owned(),
            }
        };
        let prefs = delivery::settings(tx).await?;
        let zone = TimeZone::get(prefs.quiet().2).unwrap_or(TimeZone::UTC);
        let when = at.to_zoned_datetime(zone).strftime("%d.%m.%Y um %H:%M");
        let body = if all {
            format!("Ab {when} findet sie nicht mehr statt.")
        } else {
            format!("Am {when} findet sie nicht statt.")
        };
        let notice = Notice {
            task_id: None,
            title: &title,
            body: &body,
            kind: "message",
            key: &key,
            origin: json!({"kind": "chat", "id": chat, "meeting": series, "skipped": day.to_string()}),
            attention: false,
            proactive: false,
            visible: Timestamp::now(),
        };
        delivery::publish(tx, notice, &prefs).await?;
    }
    act_as(tx, me).await
}

/// A new guest link; the earlier one opens nothing from now on. Who is already in stays until removed.
pub async fn renew(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, chat) = hosted(&db, &headers, meeting).await?;
    let live = livekit::load().ok_or(OFF)?;
    // The next time of a series is made under this lock or finds the new link on the row it is made of.
    lock(&mut tx, chat).await?;
    // Every open time of a series has one link.
    let renewed: Vec<(i32, Uuid)> = sqlx::query_as("WITH one AS (SELECT series,link+1 AS link FROM chat_meetings WHERE id=$1) UPDATE chat_meetings m SET link=one.link FROM one WHERE m.id=$1 OR m.series=one.series AND m.ended IS NULL RETURNING m.link,coalesce(m.series,m.id)")
        .bind(meeting)
        .fetch_all(tx.connection())
        .await?;
    let &(link, of) = renewed.first().ok_or(GONE)?;
    tx.chat_announce(chat, None).await?;
    let mut invitation = json!({"key": live.guest_key(of, link)});
    crate::chat_guests::links(&db, &mut tx, std::slice::from_mut(&mut invitation)).await?;
    tx.commit().await?;
    Ok(Json(invitation))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Removing {
    identity: String,
}

/// Takes someone out of the room. They can come back as long as they may join: for a guest, renew the link too.
pub async fn remove(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _) = chat::input::<Removing>(&db, request).await?;
    let (tx, _) = hosted(&db, &headers, meeting).await?;
    let live = livekit::load().ok_or(OFF)?;
    tx.commit().await?;
    live.call(
        "RemoveParticipant",
        meeting,
        json!({"identity": body.identity}),
    )
    .await?;
    Ok(Json(json!({"id": meeting})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Muting {
    identity: String,
    /// LiveKit's id of the microphone track, as the page of the host knows it.
    track: String,
}

/// Mutes someone's microphone; only they switch it on again.
pub async fn mute(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _) = chat::input::<Muting>(&db, request).await?;
    let (tx, _) = hosted(&db, &headers, meeting).await?;
    let live = livekit::load().ok_or(OFF)?;
    tx.commit().await?;
    live.call(
        "MutePublishedTrack",
        meeting,
        json!({"identity": body.identity, "track_sid": body.track, "muted": true}),
    )
    .await?;
    Ok(Json(json!({"id": meeting})))
}

/// Someone was taken out of a chat or left it, or a guest's access ended: they also leave its meetings. A member who
/// goes takes their guests along (migration 360).
pub(crate) async fn left(db: &Database, chat: Uuid, person: Option<Uuid>) {
    let Some(live) = livekit::load() else { return };
    let (Ok(meetings), Ok(guests)) = (db.meetings_of(chat).await, db.guests_ended(chat).await)
    else {
        eprintln!("lumen-backend warning: a former member may still be in a meeting");
        return;
    };
    let gone: Vec<String> = person
        .map(|person| person.to_string())
        .into_iter()
        .chain(guests.into_iter().map(|guest| format!("guest:{guest}")))
        .collect();
    for meeting in meetings {
        for identity in &gone {
            put_out(&live, meeting, identity).await;
        }
    }
}

/// A disabled account takes its guests with it (`lumen_guest_now`): whoever of them is in a meeting leaves it.
pub(crate) async fn host_gone(db: &Database, person: Uuid) {
    let Ok(chats) = db.chats_hosted(person).await else {
        eprintln!("lumen-backend warning: a former guest may still be in a meeting");
        return;
    };
    for chat in chats {
        left(db, chat, None).await;
    }
}

/// What the web server asks before it hands a meeting's signalling to LiveKit (`deploy/Caddyfile`). The pass a chat
/// guest was given stays good at LiveKit after their access ended; here they are not let back in with it.
pub async fn gate(State(db): State<Database>, headers: HeaderMap) -> Result<StatusCode, ApiError> {
    let Some(live) = livekit::load() else {
        return Ok(StatusCode::NO_CONTENT);
    };
    let header = |name: &str| {
        headers
            .get(name)
            .and_then(|value| value.to_str().ok())
            .unwrap_or_default()
    };
    let asked = format!(
        "{} {}",
        percent_decode_str(header("x-forwarded-uri")).decode_utf8_lossy(),
        header("authorization")
    );
    let guests = live.guests_in(&asked);
    if !guests.is_empty() {
        let _slot = crate::chat_guests::turn().await?;
        for guest in guests {
            if db.guest_barred(guest).await? {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieser Zugang ist beendet.",
                ));
            }
        }
    }
    Ok(StatusCode::NO_CONTENT)
}

/// Takes one identity out of one room; not being in it is the usual answer.
async fn put_out(live: &LiveKit, meeting: Uuid, identity: &str) {
    let gone = live
        .call("RemoveParticipant", meeting, json!({"identity": identity}))
        .await;
    if matches!(gone, Err(Missed::Unreachable)) {
        eprintln!("lumen-backend warning: a former member may still be in a meeting");
    }
}

// The guest requests carry no session and no cookie: the link in the body is all the right there is, so they ask for
// no particular origin and work under whatever public name the page was opened.

/// The open meeting a guest link leads to.
async fn guest(db: &Database, live: &LiveKit, key: &str) -> Result<(Uuid, Invitation), ApiError> {
    let of = livekit::claimed(key).ok_or(LINK)?;
    let mut found = db.meeting_invitations(of).await?;
    // Every open time of a series has the same link: the proof first, then who is where.
    if !found
        .first()
        .is_some_and(|one| live.guest_key_fits(key, of, one.link))
    {
        return Err(LINK);
    }
    let mut states = Vec::new();
    if found.len() > 1 {
        for one in &found {
            let starts = one.starts.as_deref().and_then(|starts| starts.parse().ok());
            states.push(state(Some(live), one.meeting, starts).await);
        }
    }
    let invitation = found.swap_remove(counting(&states));
    Ok((invitation.meeting, invitation))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Asking {
    key: String,
}

/// What a guest sees before joining: the title, who invited and the set time. Nothing of the chat.
pub async fn invitation(
    State(db): State<Database>,
    body: Result<Json<Asking>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(body) = body.map_err(|_| invalid())?;
    let live = livekit::load().ok_or(OFF)?;
    let (meeting, found) = guest(&db, &live, &body.key).await?;
    let recording = meeting_recording::taping().contains(&meeting);
    Ok(Json(
        json!({"title": found.title, "by": found.by, "starts": found.starts, "script": found.script, "recording": recording}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Entering {
    key: String,
    name: String,
}

/// The way into the room for a guest, under the name they give. Their identity says that they are one.
pub async fn enter(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Result<Json<Entering>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(body) = body.map_err(|_| invalid())?;
    let name = line(&body.name, NAME)?;
    if name.is_empty() {
        return Err(invalid());
    }
    let live = livekit::load()
        .ok_or(OFF)?
        .for_request(&db, &headers)
        .await?;
    let (meeting, found) = guest(&db, &live, &body.key).await?;
    let identity = format!("guest:{}", Uuid::new_v4());
    Ok(Json(entry(&live, meeting, &identity, &name, found.script)))
}

/// LiveKit's report. An empty room ends the meeting; whoever comes in as an ended guest of the chat (a token lasts
/// ten minutes) is put out again.
pub async fn report(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let live = livekit::load().ok_or(OFF)?;
    let proof = headers
        .get("authorization")
        .and_then(|value| value.to_str().ok())
        .unwrap_or_default();
    if !live.proven(proof, &body) {
        return Err(ApiError(StatusCode::UNAUTHORIZED, "Nicht von LiveKit."));
    }
    let event: Value = serde_json::from_slice(&body).map_err(|_| invalid())?;
    let Some(meeting) = event["room"]["name"].as_str().and_then(livekit::meeting_of) else {
        return Ok(Json(json!({})));
    };
    if event["event"] == "room_finished" {
        db.meeting_end(meeting, true).await?;
    }
    if event["event"] == "participant_joined"
        && let Some(identity) = event["participant"]["identity"].as_str()
        && let Some(guest) = identity
            .strip_prefix("guest:")
            .and_then(|id| id.parse().ok())
        && db.guest_barred(guest).await?
    {
        put_out(&live, meeting, identity).await;
    }
    Ok(Json(json!({})))
}
