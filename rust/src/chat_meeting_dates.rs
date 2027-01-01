//! A meeting set for a time is a Termin in the calendar of everyone in the chat: an ordinary event of the person's own
//! calendar (`calendar_events.rs`), with the calendar's own reminder (`reminder_minutes`, made by the reminder worker for
//! whoever has calendar reminders on) and the payload key `_meeting`, which the calendar shows as the way back. No
//! table and no timer. The id of the event is derived from meeting and person: the same request again finds it, and
//! calling the meeting off or leaving the chat finds it again. A Termin that is taken back goes to the calendar's
//! Papierkorb like any other one taken out, and the person may restore it there. A meeting that has begun leaves its
//! Termin where it is: it happened. A meeting that begins at once is no Termin.
//! Whoever says they are not coming has theirs taken back, and "Ich komme" sees to it that one stands (`answer`).
//! A calendar that fails for one person never fails the meeting.
//! A repeating meeting is one series in the zone of its rule, `_meeting.id` the series: a time called off, or one she is
//! not coming to, is cancelled in it (`stay`), and what is taken back begins with the next time (`cut`). Her Termine are
//! found by `_meeting` among the events she made herself (`copies`): a shared calendar shows those of others.
//! The calendar's reminder is not how a meeting calls: at its time the meeting itself tells everyone in the chat that it
//! has begun, without anything switched on (`chat_meetings::begin`), except whom this reminder calls on the phone
//! (`reminded`). Any other reminder of that time gives way to the meeting's own Mitteilung (`replaced`).

pub(crate) mod series;

use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    calendar_events::Event,
    calendar_recurrence, calendar_series, chat,
    chat_meetings::Told,
    infrastructure_shares::act_as,
    notification_delivery as delivery,
};
use jiff::{SignedDuration, Timestamp, tz::TimeZone};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

/// A meeting has no end of its own: its Termin lasts as long as the calendar's own default for a new Termin.
pub(crate) const MINUTES: i64 = 30;
/// The reminder, in minutes before: the least the calendar knows (0 is "off"), so it comes as the meeting begins. From
/// that minute on every way to the meeting leads to its entrance.
pub(crate) const REMIND: i64 = 1;
/// The calendar of a person who has none yet, and what a meeting without a title is called in the calendar: German,
/// the key of the dictionary, said in the language the person chose (`english.rs`).
const CALENDAR: &str = "Kalender";
const UNTITLED: &str = "Besprechung";

/// The Termin of a person for a meeting.
fn id(meeting: Uuid, person: Uuid) -> Uuid {
    Uuid::new_v5(&meeting, person.as_bytes())
}

/// The event as the calendar takes it, with the way back: its id, payload and the two times it is stored by. With the
/// `rule` of a repeating meeting it is that series, in its zone, and `meeting` its key.
fn termin(
    (chat, meeting, person): (Uuid, Uuid, Uuid),
    (title, text, zone): (&str, &str, &str),
    starts: Timestamp,
    rule: Option<&Value>,
) -> Result<(Uuid, Value, String, String), ApiError> {
    let end = starts
        .checked_add(SignedDuration::from_mins(MINUTES))
        .map_err(|_| invalid())?;
    let zone = TimeZone::get(zone).map_or("UTC", |_| zone);
    let mut event = json!({"title": title, "start": starts.to_string(), "end": end.to_string(),
        "description": text, "timezone": zone, "reminder_minutes": REMIND});
    if let Some(rule) = rule {
        for key in ["start", "end", "timezone", "repeat", "recurrence"] {
            event[key] = rule[key].clone();
        }
    }
    let (id, _, mut payload, from, to) =
        Event::from_payload(&event, id(meeting, person), 1)?.payload()?;
    payload["_meeting"] = json!({"chat": chat, "id": meeting});
    if let Some(rule) = rule {
        let mut exceptions = rule["_exceptions"].clone();
        for change in exceptions
            .as_object_mut()
            .into_iter()
            .flat_map(|map| map.values_mut())
        {
            if let Some(start) = begins(&change["event"]) {
                change["event"] = series::exception(&payload, start)?;
            }
        }
        payload["_exceptions"] = exceptions;
    }
    Ok((id, payload, from, to))
}

/// The time of `event` that begins at `at`, cancelled or not: its key and its number in the series.
fn time_at(event: &Value, at: Timestamp) -> Option<(String, i64)> {
    for (key, change) in event["_exceptions"].as_object().into_iter().flatten() {
        if begins(&change["event"]) == Some(at) {
            return Some((key.clone(), change["sequence"].as_i64()?));
        }
    }
    let time = first_from(event, at)?;
    (time.0 == at).then_some((time.1, time.2))
}

/// Her time in the series `event` that the meeting means by `at`: the one under the key `of` it has there, also where
/// she has moved it herself. Where hers has no time of that key (split or shifted), the one that begins at `at`.
fn hers(event: &Value, of: Timestamp, at: Timestamp) -> Option<(String, i64)> {
    first_from(event, of)
        .filter(|time| time.0 == of)
        .map(|(_, key, number)| (key, number))
        .or_else(|| time_at(event, at))
}

/// The first time of `event` at or after `from`, also a cancelled one: when, its key and its number.
fn first_from(event: &Value, from: Timestamp) -> Option<(Timestamp, String, i64)> {
    let mut plain = event.clone();
    plain["_exceptions"] = json!({});
    let time = calendar_recurrence::next(&plain, from).ok()??;
    Some((
        time["start"].as_str()?.parse().ok()?,
        time["occurrence_key"].as_str()?.to_owned(),
        time["series_sequence"].as_i64()?,
    ))
}

/// `rule` as it stands from its time at `from` on, for who gets the series only now: what a `count` still allows, and the
/// times called off from there. `None` where nothing is left.
fn from_next(rule: &Value, from: Timestamp) -> Option<Value> {
    // A postponed time may have an original key before the day she came in.
    let earliest = rule["_exceptions"]
        .as_object()
        .into_iter()
        .flatten()
        .filter(|(_, one)| begins(&one["event"]).is_some_and(|at| at >= from))
        .filter_map(|(key, _)| key.parse::<Timestamp>().ok())
        .min()
        .unwrap_or(from)
        .min(from);
    let (at, _, sequence) = first_from(rule, earliest)?;
    let before = sequence - 1;
    let mut plain = rule.clone();
    plain["_exceptions"] = json!({});
    let time = calendar_recurrence::next(&plain, at).ok()??;
    let mut left = rule.clone();
    left["start"] = time["start"].clone();
    left["end"] = time["end"].clone();
    if let Some(count) = rule["recurrence"]["count"].as_i64() {
        left["recurrence"]["count"] = json!(count - before);
    }
    left["_exceptions"] = rule["_exceptions"]
        .as_object()
        .into_iter()
        .flatten()
        .filter_map(|(key, value)| {
            let number = value["sequence"].as_i64()? - before;
            (number > 0).then(|| {
                let mut value = value.clone();
                value["sequence"] = json!(number);
                (key.clone(), value)
            })
        })
        .collect::<serde_json::Map<_, _>>()
        .into();
    // Late arrivals get no history. If a postponement needs an earlier anchor,
    // omit ordinary times in between and any time brought forward into the past.
    for one in left["_exceptions"].as_object_mut()?.values_mut() {
        if begins(&one["event"]).is_some_and(|time| time < from) {
            *one = json!({"sequence":one["sequence"],"cancelled":true});
        }
    }
    let mut cursor = at;
    while cursor < from {
        let Some((time, key, number)) = first_from(&left, cursor) else {
            break;
        };
        if time >= from {
            break;
        }
        if !left["_exceptions"][&key]["event"].is_object() {
            left["_exceptions"][&key] = json!({"sequence":number,"cancelled":true});
        }
        cursor = time.checked_add(SignedDuration::from_micros(1)).ok()?;
    }
    Some(left)
}

fn repeats(payload: &Value) -> bool {
    payload["repeat"] != "none"
}

/// The Termine of the meeting `meeting` (of a repeating one: its series) that the person the transaction acts for made
/// and that stand: the series, a half of it that she split off, or a single time put there again. Who writes them
/// `hold`s them; who only reads them locks nothing.
async fn copies(
    tx: &mut RequestTransaction,
    meeting: Uuid,
    hold: bool,
) -> Result<Vec<Value>, ApiError> {
    let lock = if hold { " FOR UPDATE" } else { "" };
    let sql = format!(
        "SELECT to_jsonb(e) FROM inbox_calendar_events e WHERE payload->'_meeting'->>'id'=$1 AND creator_id=lumen_uid() AND NOT coalesce((payload->>'_trashed')::boolean,false) AND NOT coalesce((payload->>'_closed')::boolean,false) ORDER BY id{lock}"
    );
    // Who holds them reads a second time: a half she split off while this waited for its row stands only then.
    if hold {
        sqlx::query(sqlx::AssertSqlSafe(sql.clone()))
            .bind(meeting.to_string())
            .execute(tx.connection())
            .await?;
    }
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
        .bind(meeting.to_string())
        .fetch_all(tx.connection())
        .await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

/// Takes a Termin out, as a person does: into the Papierkorb of its calendar.
async fn trash(tx: &mut RequestTransaction, row: &Value) -> Result<(), ApiError> {
    let mut payload = row["payload"].clone();
    payload["_trashed"] = json!(true);
    payload["_trashed_from"] = row["revision"].clone();
    calendar_series::write(tx, row, payload).await?;
    Ok(())
}

/// She is not at the time of the series that begins at `at`: it is cancelled in her series, or her single Termin of it
/// is taken out. A time of her series goes also where she moved it (`hers`); a single Termin she moved is left.
async fn stay(
    tx: &mut RequestTransaction,
    series: Uuid,
    of: Timestamp,
    at: Timestamp,
    declined: bool,
) -> Result<(), ApiError> {
    for row in copies(tx, series, true).await? {
        let mut payload = row["payload"].clone();
        if !repeats(&payload) {
            if begins(&payload) == Some(at) {
                trash(tx, &row).await?;
            }
            continue;
        }
        let Some((key, sequence)) = hers(&payload, of, at) else {
            continue;
        };
        if payload["_exceptions"][&key]["cancelled"] == true {
            continue;
        }
        payload["_exceptions"][&key]["sequence"] = json!(sequence);
        payload["_exceptions"][&key]["cancelled"] = json!(true);
        if declined {
            payload["_exceptions"][&key]["_declined"] = json!(true);
        }
        calendar_series::write(tx, &row, payload).await?;
    }
    Ok(())
}

fn begins(payload: &Value) -> Option<Timestamp> {
    payload["start"].as_str()?.parse().ok()
}

/// She comes to the time at `starts` after all: it is no longer cancelled in her series. Where no series of hers has that
/// time (taken out, cut short before it, or none) that one time stands as a Termin of its own.
async fn come(
    tx: &mut RequestTransaction,
    (chat, series, meeting): (Uuid, Uuid, Uuid),
    (title, text, zone): (&str, &str, &str),
    (of, starts): (Timestamp, Timestamp),
) -> Result<(), ApiError> {
    let (mut held, me) = (false, tx.session.id);
    for row in copies(tx, series, true).await? {
        let mut payload = row["payload"].clone();
        if !repeats(&payload) {
            held |= begins(&payload) == Some(starts);
            continue;
        }
        let Some((key, sequence)) = hers(&payload, of, starts) else {
            continue;
        };
        let one = &payload["_exceptions"][&key];
        // Deleted for good there: this time stands as a Termin of its own below.
        if one["purged"] == true {
            continue;
        }
        held = true;
        if one["cancelled"] != true {
            continue;
        }
        // Her own time of it stays as she made it; else it stands at the time the meeting has now.
        if one["event"].is_object() && one["_followed"] != true {
            if let Some(one) = payload["_exceptions"][&key].as_object_mut() {
                one.remove("cancelled");
                one.remove("_declined");
            }
        } else {
            let moved = key.parse::<Timestamp>().ok() != Some(starts);
            series::one(&mut payload, &key, sequence, starts, moved)?;
        }
        calendar_series::write(tx, &row, payload).await?;
    }
    if held {
        return Ok(());
    }
    let once = Uuid::new_v5(&id(meeting, me), b"once");
    put(
        tx,
        (chat, series, me),
        Some(once),
        (title, text),
        zone,
        starts,
        None,
    )
    .await
}

/// Nothing of the series is left to her from `from` on: what had begun before stays.
async fn cut(tx: &mut RequestTransaction, series: Uuid, from: Timestamp) -> Result<(), ApiError> {
    for row in copies(tx, series, true).await? {
        let mut payload = row["payload"].clone();
        if !repeats(&payload) {
            if begins(&payload).is_some_and(|starts| starts >= from) {
                trash(tx, &row).await?;
            }
            continue;
        }
        let future = first_from(&payload, from);
        let mut past = false;
        if let Some(exceptions) = payload["_exceptions"].as_object_mut() {
            exceptions.retain(|_, one| {
                let earlier = future
                    .as_ref()
                    .is_none_or(|(_, _, n)| one["sequence"].as_i64().is_some_and(|i| i < *n));
                if let Some(time) = begins(&one["event"]) {
                    if time < from {
                        past = true;
                        return true;
                    }
                    if earlier {
                        *one = json!({"sequence":one["sequence"],"cancelled":true});
                    }
                }
                earlier
            });
        }
        if let Some((_, key, sequence)) = future {
            if sequence == 1 {
                if !past {
                    trash(tx, &row).await?;
                    continue;
                }
                if payload["_exceptions"].get(&key).is_none() {
                    payload["_exceptions"][&key] = json!({"sequence":1,"cancelled":true});
                }
            }
            payload["recurrence"]["count"] = json!((sequence - 1).max(1));
            payload["recurrence"]["until"] = Value::Null;
        }
        if payload == row["payload"] {
            continue;
        }
        calendar_series::write(tx, &row, payload).await?;
    }
    Ok(())
}

/// Moves an appointment to the start `$2`, with its own length, and `payload` as it then says. The length is added in
/// UTC, also across a change of daylight saving time.
macro_rules! moved_to {
    ($payload:literal) => {
        concat!(
            "UPDATE inbox_calendar_events
             SET (starts_at,ends_at,payload) = (
                 SELECT begins,finishes,",
            $payload,
            "||jsonb_build_object('start',begins,'end',finishes)
                 FROM (SELECT $2::text::timestamptz AS begins,
                      (($2::text::timestamptz AT TIME ZONE 'UTC')+(ends_at-starts_at)) AT TIME ZONE 'UTC' AS finishes) moved
             ), revision=revision+1,updated=now()"
        )
    };
}

/// What a Termin says of where it comes from; `sender` set the meeting.
fn described(group: Option<&str>, sender: &str) -> String {
    match group {
        Some(name) => format!("Besprechung in „{name}“. Angesetzt von {sender}."),
        None => format!("Angesetzt von {sender}."),
    }
}

/// Before a calendar write of one person, which fails nothing beside it; `kept` follows it.
async fn savepoint(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    sqlx::query("SAVEPOINT meeting_date")
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Whether the write held. A failed one is taken back and only logged.
async fn kept(
    tx: &mut RequestTransaction,
    written: Result<(), ApiError>,
) -> Result<bool, ApiError> {
    let held = written.is_ok();
    if let Err(error) = written {
        sqlx::query("ROLLBACK TO SAVEPOINT meeting_date")
            .execute(tx.connection())
            .await?;
        eprintln!(
            "lumen-backend warning: a Termin of a meeting could not be written ({}): {}",
            error.0, error.1
        );
    }
    sqlx::query("RELEASE SAVEPOINT meeting_date")
        .execute(tx.connection())
        .await?;
    Ok(held)
}

/// A Termin for each member of the chat who has an account, the one who set the meeting too. Not for a guest, who has
/// no calendar, nor for anyone outside the chat. Report only the names whose calendar write failed.
pub(crate) async fn set(
    tx: &mut RequestTransaction,
    (chat, meeting): (Uuid, Uuid),
    (title, group): (&str, Option<&str>),
    starts: Timestamp,
    rule: Option<&Value>,
) -> Result<Vec<String>, ApiError> {
    let known = chat::names(tx).await?;
    let me = tx.session.id;
    let text = described(group, known.get(&me).map_or("", String::as_str));
    let people: Vec<Uuid> =
        sqlx::query_scalar("SELECT user_id FROM chat_members WHERE chat_id=$1 ORDER BY user_id")
            .bind(chat)
            .fetch_all(tx.connection())
            .await?;
    // one round per member inside the request, like the Mitteilungen of the same request.
    let mut failed = Vec::new();
    for person in people {
        let Some(name) = known.get(&person) else {
            continue;
        };
        act_as(tx, person).await?;
        savepoint(tx).await?;
        let written = write(tx, (chat, meeting, person), (title, &text), starts, rule).await;
        if !kept(tx, written).await? {
            failed.push(name.clone());
        }
    }
    act_as(tx, me).await?;
    Ok(failed)
}

/// One person's Termin of a meeting, or of a repeating one its series, in the zone of its `rule`.
async fn write(
    tx: &mut RequestTransaction,
    who: (Uuid, Uuid, Uuid),
    (title, text): (&str, &str),
    starts: Timestamp,
    rule: Option<&Value>,
) -> Result<(), ApiError> {
    let zone = delivery::settings(tx).await?.quiet().2.to_owned();
    put(tx, who, None, (title, text), &zone, starts, rule).await
}

/// `write` into the first calendar they made that is still shown, or into one made now; `under` another id than the one
/// of meeting and person.
async fn put(
    tx: &mut RequestTransaction,
    who: (Uuid, Uuid, Uuid),
    under: Option<Uuid>,
    (title, text): (&str, &str),
    zone: &str,
    starts: Timestamp,
    rule: Option<&Value>,
) -> Result<(), ApiError> {
    let person = who.2;
    let english = crate::english::chosen(tx).await?;
    let said = |german: &str| crate::english::say(english, german);
    let title = if title.is_empty() {
        said(UNTITLED)
    } else {
        title.to_owned()
    };
    let (id, payload, from, to) = termin(who, (&title, &said(text), zone), starts, rule)?;
    let id = under.unwrap_or(id);
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended('lumen-meeting-date:'||$1,0))")
        .bind(person.to_string())
        .execute(tx.connection())
        .await?;
    let calendar: Option<Uuid> = sqlx::query_scalar("SELECT id FROM inbox_calendars WHERE owner_id=lumen_uid() AND NOT archived ORDER BY created,id LIMIT 1")
        .fetch_optional(tx.connection())
        .await?;
    let calendar = match calendar {
        Some(calendar) => calendar,
        None => {
            let calendar = Uuid::new_v4();
            sqlx::query("INSERT INTO inbox_calendars(id,owner_id,title) VALUES($1,lumen_uid(),$2)")
                .bind(calendar)
                .bind(said(CALENDAR))
                .execute(tx.connection())
                .await?;
            calendar
        }
    };
    let made = sqlx::query("INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at) VALUES($1,$2,lumen_uid(),$3,$4::text::timestamptz,$5::text::timestamptz) ON CONFLICT DO NOTHING")
        .bind(id)
        .bind(calendar)
        .bind(SqlJson(&payload))
        .bind(from)
        .bind(to)
        .execute(tx.connection())
        .await?
        .rows_affected();
    if made > 0 {
        crate::events::account(tx, "calendar.changed", json!({"id": calendar})).await?;
    } else if under.is_some() {
        // Her single Termin of that time lies in the Papierkorb.
        restore(tx, id, starts).await?;
    }
    Ok(())
}

/// The Termin of the person the transaction acts for stands for the meeting: one that stands stays as it is, one in the
/// Papierkorb comes back to the time of the meeting with its title, note and length, and a missing one is made.
async fn stand(
    tx: &mut RequestTransaction,
    who: (Uuid, Uuid, Uuid),
    (title, text): (&str, &str),
    starts: Timestamp,
) -> Result<(), ApiError> {
    let event = id(who.1, who.2);
    let purged: Option<bool> = sqlx::query_scalar(
        "SELECT purged IS NOT NULL FROM inbox_calendar_events WHERE id=$1 AND creator_id=lumen_uid() FOR UPDATE",
    )
    .bind(event)
    .fetch_optional(tx.connection())
    .await?;
    match purged {
        None => write(tx, who, (title, text), starts, None).await,
        Some(false) => restore(tx, event, starts).await,
        // Deleted for good: its id stays taken, the Termin stands under the other one.
        Some(true) => {
            let once = Some(Uuid::new_v5(&event, b"once"));
            let zone = delivery::settings(tx).await?.quiet().2.to_owned();
            put(tx, who, once, (title, text), &zone, starts, None).await
        }
    }
}

/// A Termin of the person the transaction acts for that lies in the Papierkorb comes back to `starts`, with its title,
/// note and length. One that stands stays as it is, and none is made.
async fn restore(
    tx: &mut RequestTransaction,
    event: Uuid,
    starts: Timestamp,
) -> Result<(), ApiError> {
    let calendar: Option<Uuid> = sqlx::query_scalar(concat!(
        moved_to!(
            "(payload-'_trashed'-'_trashed_from')||jsonb_build_object('_restored_from',revision)"
        ),
        " WHERE id=$1 AND creator_id=lumen_uid() AND purged IS NULL AND payload->>'_trashed'='true' RETURNING calendar_id"
    ))
    .bind(event)
    .bind(starts.to_string())
    .fetch_optional(tx.connection())
    .await?;
    if let Some(calendar) = calendar {
        crate::events::account(tx, "calendar.changed", json!({"id": calendar})).await?;
    }
    Ok(())
}

/// The Termin of the person the transaction acts for follows their answer; `false` where their calendar could not.
pub(crate) async fn answer(
    tx: &mut RequestTransaction,
    (chat, meeting): (Uuid, Uuid),
    series: Option<(Uuid, &str)>,
    coming: bool,
    (title, group, sender): (&str, Option<&str>, &str),
    starts: Timestamp,
) -> Result<bool, ApiError> {
    let me = tx.session.id;
    let rule: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT rule FROM chat_meetings WHERE id=$1")
            .bind(meeting)
            .fetch_one(tx.connection())
            .await?;
    // The key of that time in the series: hers may be moved, and the meeting's too.
    let of = rule
        .and_then(|rule| time_at(&rule.0, starts))
        .and_then(|(key, _)| key.parse().ok())
        .unwrap_or(starts);
    savepoint(tx).await?;
    let text = described(group, sender);
    let written = match series {
        Some((series, zone)) if coming => {
            let meant = (title, text.as_str(), zone);
            come(tx, (chat, series, meeting), meant, (of, starts)).await
        }
        Some((series, _)) => stay(tx, series, of, starts, true).await,
        None if coming => stand(tx, (chat, meeting, me), (title, &text), starts).await,
        None => take_back(tx, me, &[meeting]).await,
    };
    kept(tx, written).await
}

fn single(payload: &Value) -> bool {
    payload["repeat"] == "none" && payload["start"].as_str().is_some_and(|s| s.len() > 10)
}

pub(crate) fn may_move(tx: &RequestTransaction) -> bool {
    matches!(
        tx.session.device,
        crate::access::Device::Browser | crate::access::Device::Worker
    ) || tx.session.capabilities.iter().any(|right| right == "chat")
}

/// The same for the run `task`, whoever asks: her yes to a step of it runs with the rights of its device
/// (`task_authority`), without one with all.
pub(crate) async fn run_may_move(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<bool, ApiError> {
    let rights = tx.task_device_rights(task).await?;
    Ok(rights.is_none_or(|rights| rights.iter().any(|right| right == "chat")))
}

/// Mark only the organizer's original appointments. Check the current meetings also for
/// proposals made earlier, without recording a permission in a proposal or calendar.
pub(crate) async fn show_moves<'a>(
    tx: &mut RequestTransaction,
    events: impl Iterator<Item = &'a mut Value>,
) -> Result<(), ApiError> {
    if !may_move(tx) {
        return Ok(());
    }
    mark_moves(tx, events).await
}

/// `show_moves` where the right to move is already settled.
pub(crate) async fn mark_moves<'a>(
    tx: &mut RequestTransaction,
    events: impl Iterator<Item = &'a mut Value>,
) -> Result<(), ApiError> {
    let me = tx.session.id;
    let now = Timestamp::now();
    let candidates: Vec<_> = events
        .filter_map(|event| {
            let meeting = event["meeting"]["id"].as_str()?.parse().ok()?;
            (event["can_invite"] == true && event["id"] == json!(id(meeting, me)))
                .then_some((meeting, event))
        })
        .collect();
    if candidates.is_empty() {
        return Ok(());
    }
    let scheduled: Vec<(Uuid,Option<SqlJson<Value>>)> = sqlx::query_as(
        "SELECT coalesce(series,id),rule FROM chat_meetings WHERE coalesce(series,id)=ANY($1)
         AND created_by=lumen_uid() AND ended IS NULL AND begun IS NULL AND starts>clock_timestamp()")
        .bind(candidates.iter().map(|(meeting, _)| *meeting).collect::<Vec<_>>())
        .fetch_all(tx.connection()).await?;
    for (meeting, event) in candidates {
        if scheduled.iter().any(|(key, rule)| {
            *key == meeting
                && match rule {
                    None => single(event),
                    Some(rule) => {
                        repeats(event)
                            && event["occurrence_key"].as_str().is_some_and(|key| {
                                begins(event)
                                    .filter(|at| *at > now)
                                    .and_then(|at| series::position(&rule.0, key, at))
                                    .is_some()
                            })
                    }
                }
        }) {
            event["can_move_meeting"] = json!(true);
        }
    }
    Ok(())
}

/// Before the row of an appointment is locked. Moving her meeting waits for its chat, and who holds that chat
/// („Absagen“, taking her out of the group) takes her appointment: so the chat comes first. Only for the Termin of a
/// meeting the person set themselves and that is yet to begin; who saves a copy of one waits for no chat.
pub(crate) async fn chat_first(tx: &mut RequestTransaction, event: Uuid) -> Result<(), ApiError> {
    let found:Option<(Uuid,Uuid)>=sqlx::query_as("SELECT m.chat_id,coalesce(m.series,m.id) FROM inbox_calendar_events e JOIN chat_meetings m ON e.payload->'_meeting'->>'id'=coalesce(m.series,m.id)::text WHERE e.id=$1 AND e.creator_id=lumen_uid() AND m.created_by=lumen_uid() AND m.begun IS NULL AND m.ended IS NULL")
        .bind(event).fetch_optional(tx.connection()).await?;
    if let Some((chat, key)) = found {
        crate::chat_meetings::lock(tx, chat).await?;
        sqlx::query("SELECT id FROM chat_meetings WHERE coalesce(series,id)=$1 AND created_by=lumen_uid() AND begun IS NULL AND (ended IS NULL OR rule->>'_waiting'='true') ORDER BY id FOR UPDATE")
            .bind(key).execute(tx.connection()).await?;
    }
    Ok(())
}

/// Only moving the organizer's timed single appointment moves the meeting. Calendar
/// deletion is personal. Copies still at the old start follow it and keep their own duration.
/// Every answer is open again, so who had said they are not coming has their Termin back.
pub(crate) async fn follow(
    tx: &mut RequestTransaction,
    old: &Value,
    saved: &Value,
) -> Result<bool, ApiError> {
    let payload = &saved["payload"];
    let Some(meeting) = payload["_meeting"]["id"]
        .as_str()
        .and_then(|s| s.parse().ok())
    else {
        return Ok(false);
    };
    let me = tx.session.id;
    if !may_move(tx)
        || !single(&old["payload"])
        || !single(payload)
        || saved["id"] != json!(id(meeting, me))
        || saved["creator_id"] != json!(me)
    {
        return Ok(false);
    }
    let start = saved["starts_at"].as_str().ok_or_else(invalid)?;
    let old_start = old["starts_at"].as_str().ok_or_else(invalid)?;
    let starts: Timestamp = start.parse().map_err(|_| invalid())?;
    // Only who set it moves it. Its chat was taken before her appointment (`chat_first`), and so before the meeting's
    // row, which the move locks.
    let Some(chat): Option<Uuid> = sqlx::query_scalar(
        "SELECT chat_id FROM chat_meetings WHERE id=$1 AND created_by=lumen_uid()",
    )
    .bind(meeting)
    .fetch_optional(tx.connection())
    .await?
    else {
        return Ok(false);
    };
    let Some((previous, declined)) = tx.move_meeting(meeting, old_start, start).await? else {
        return Ok(false);
    };
    // Who was said to be missing answers anew.
    crate::chat_meetings::answered(tx, chat, meeting, true).await?;
    let group: Option<String> =
        sqlx::query_scalar("SELECT CASE WHEN kind='group' THEN name END FROM chats WHERE id=$1")
            .bind(chat)
            .fetch_one(tx.connection())
            .await?;
    let people: Vec<Uuid> = sqlx::query_scalar(
        "SELECT user_id FROM chat_members WHERE chat_id=$1 AND user_id<>lumen_uid() ORDER BY user_id",
    ).bind(chat).fetch_all(tx.connection()).await?;
    for person in people {
        act_as(tx, person).await?;
        let calendar: Option<Uuid> = sqlx::query_scalar(concat!(
            moved_to!("payload"),
            " WHERE id=$1 AND creator_id=lumen_uid() AND payload->'_meeting'=$3
             AND starts_at=$4::text::timestamptz AND payload->>'repeat'='none'
             AND length(payload->>'start')>10 AND payload->>'_trashed' IS DISTINCT FROM 'true'
             RETURNING calendar_id"
        ))
        .bind(id(meeting, person))
        .bind(start)
        .bind(SqlJson(&payload["_meeting"]))
        .bind(&previous)
        .fetch_optional(tx.connection())
        .await?;
        if let Some(calendar) = calendar {
            crate::events::account(tx, "calendar.changed", json!({"id": calendar})).await?;
        }
        if declined.contains(&person) {
            savepoint(tx).await?;
            let written = restore(tx, id(meeting, person), starts).await;
            kept(tx, written).await?;
        }
    }
    act_as(tx, me).await?;
    crate::chat_meetings::invite(tx, chat, meeting, group.as_deref(), Told::Moved(start)).await?;
    tx.chat_announce(chat, None).await?;
    Ok(true)
}

/// The events of the person the transaction acts for that are Termine of this meeting (of a repeating one: of its
/// series), as their reminders name them.
async fn own(tx: &mut RequestTransaction, meeting: Uuid) -> Result<Vec<String>, ApiError> {
    Ok(sqlx::query_scalar("SELECT id::text FROM inbox_calendar_events WHERE creator_id=lumen_uid() AND payload->'_meeting'->>'id'=(SELECT coalesce(series,id)::text FROM chat_meetings WHERE id=$1)")
        .bind(meeting)
        .fetch_all(tx.connection())
        .await?)
}

/// Whether the calendar's reminder of the Termin of this meeting at `starts` calls the person the transaction acts for:
/// one that still holds (reminders on, the Termin in place), is the meeting's own (a minute before, not an earlier one
/// she chose) and goes to her phone at once, also after her quiet time. Not one her "Ruhe bis" still holds back while
/// the meeting's own Mitteilung would call her now, because she lets this chat through.
pub(crate) async fn reminded(
    tx: &mut RequestTransaction,
    (chat, meeting): (Uuid, Uuid),
    starts: &str,
) -> Result<bool, ApiError> {
    // The chat through which the meeting's own Mitteilung would call her, if her choice for messages calls at all.
    let passes = matches!(
        delivery::settings(tx)
            .await?
            .for_her("message")
            .modes
            .get("message"),
        Some(delivery::Mode::Immediate)
    )
    .then_some(chat);
    let termine = own(tx, meeting).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(n) FROM notifications n WHERE user_id=lumen_uid() AND origin->>'kind'='calendar_event' AND origin->>'item_id'=ANY($1) AND (origin->>'starts_at')::timestamptz=$2::text::timestamptz AND push_mode='immediate' AND (origin->>'due')::timestamptz>=$2::text::timestamptz-make_interval(mins=>$3::int) AND NOT ($4::uuid IS NOT NULL AND push_pending AND lumen_quiet_until(origin) IS NOT NULL AND lumen_quiet_until(jsonb_build_object('kind','chat','id',$4::uuid)) IS NULL)")
        .bind(termine)
        .bind(starts)
        .bind(REMIND)
        .bind(passes)
        .fetch_all(tx.connection())
        .await?;
    let rows: Vec<Value> = rows.into_iter().map(|row| row.0).collect();
    Ok(!crate::notification_sources::calendar_active(tx, &rows)
        .await?
        .is_empty())
}

/// The meeting's own Mitteilung is out: the calendar's reminders of its Termin at `starts`, of the person the
/// transaction acts for, are done with, so that one card stays open. The calendar stays as it is.
pub(crate) async fn replaced(
    tx: &mut RequestTransaction,
    meeting: Uuid,
    starts: &str,
) -> Result<(), ApiError> {
    let termine = own(tx, meeting).await?;
    let done: Vec<i64> = sqlx::query_scalar("UPDATE notifications SET read=true,resolved=true,push_pending=false WHERE user_id=lumen_uid() AND origin->>'kind'='calendar_event' AND origin->>'item_id'=ANY($1) AND (origin->>'starts_at')::timestamptz=$2::text::timestamptz AND NOT (read AND resolved) RETURNING id")
        .bind(termine)
        .bind(starts)
        .fetch_all(tx.connection())
        .await?;
    for id in done {
        crate::events::account(tx, "notification.changed", json!({"id": id})).await?;
    }
    Ok(())
}

/// Takes the Termine of these meetings out of the calendar of the person the transaction acts for.
async fn take_back(
    tx: &mut RequestTransaction,
    person: Uuid,
    meetings: &[Uuid],
) -> Result<(), ApiError> {
    let ids: Vec<Uuid> = meetings
        .iter()
        .flat_map(|meeting| {
            let event = id(*meeting, person);
            [event, Uuid::new_v5(&event, b"once")]
        })
        .collect();
    let mut calendars: Vec<Uuid> = sqlx::query_scalar("UPDATE inbox_calendar_events SET payload=payload||jsonb_build_object('_trashed',true,'_trashed_from',revision),revision=revision+1,updated=now() WHERE id=ANY($1) AND NOT coalesce((payload->>'_trashed')::boolean,false) RETURNING calendar_id")
        .bind(ids)
        .fetch_all(tx.connection())
        .await?;
    calendars.sort_unstable();
    calendars.dedup();
    for calendar in calendars {
        crate::events::account(tx, "calendar.changed", json!({"id": calendar})).await?;
    }
    Ok(())
}

/// The time of a series that begins at `at` is called off in every member's calendar; `of` is its key in the meeting's
/// rule. Without `of`: every time from `at` on.
pub(crate) async fn series_off(
    tx: &mut RequestTransaction,
    chat: Uuid,
    series: Uuid,
    at: Timestamp,
    of: Option<Timestamp>,
) -> Result<(), ApiError> {
    let me = tx.session.id;
    let people: Vec<Uuid> =
        sqlx::query_scalar("SELECT user_id FROM chat_members WHERE chat_id=$1 ORDER BY user_id")
            .bind(chat)
            .fetch_all(tx.connection())
            .await?;
    for person in people {
        act_as(tx, person).await?;
        savepoint(tx).await?;
        let written = match of {
            Some(of) => stay(tx, series, of, at, false).await,
            None => cut(tx, series, at).await,
        };
        kept(tx, written).await?;
    }
    act_as(tx, me).await
}

/// The meeting is called off before it begins: its Termin leaves every member's calendar.
pub(crate) async fn called_off(
    tx: &mut RequestTransaction,
    chat: Uuid,
    meeting: Uuid,
) -> Result<(), ApiError> {
    let me = tx.session.id;
    let people: Vec<Uuid> =
        sqlx::query_scalar("SELECT user_id FROM chat_members WHERE chat_id=$1 ORDER BY user_id")
            .bind(chat)
            .fetch_all(tx.connection())
            .await?;
    for person in people {
        act_as(tx, person).await?;
        take_back(tx, person, &[meeting]).await?;
    }
    act_as(tx, me).await
}

/// A member leaves the chat or is taken out of it, and the caller is still in it: the Termine of the meetings
/// of the chat that are yet to begin leave that person's calendar, those of a repeating one from its next time on.
pub(crate) async fn left(
    tx: &mut RequestTransaction,
    chat: Uuid,
    person: Uuid,
) -> Result<(), ApiError> {
    // Of a series also the time that has come and of which the clock has told nobody yet: more follow it.
    let ahead: Vec<(Uuid, Option<Uuid>)> = sqlx::query_as(
        "SELECT id,series FROM chat_meetings WHERE chat_id=$1 AND ended IS NULL AND (starts>clock_timestamp() OR series IS NOT NULL AND begun IS NULL) ORDER BY starts,id",
    )
    .bind(chat)
    .fetch_all(tx.connection())
    .await?;
    if ahead.is_empty() {
        return Ok(());
    }
    let me = tx.session.id;
    act_as(tx, person).await?;
    let once: Vec<Uuid> = ahead
        .iter()
        .filter(|(_, series)| series.is_none())
        .map(|(meeting, _)| *meeting)
        .collect();
    take_back(tx, person, &once).await?;
    for series in ahead.iter().filter_map(|(_, series)| *series) {
        savepoint(tx).await?;
        let written = cut(tx, series, Timestamp::now()).await;
        kept(tx, written).await?;
    }
    act_as(tx, me).await
}

/// Someone came into the chat: the set meetings that are yet to begin are a Termin in their calendar too, a repeating
/// one from its next time on.
pub(crate) async fn joined(
    tx: &mut RequestTransaction,
    chat: Uuid,
    person: Uuid,
) -> Result<(), ApiError> {
    type Row = (
        Uuid,
        Option<Uuid>,
        String,
        Uuid,
        Option<String>,
        String,
        Option<SqlJson<Value>>,
    );
    let ahead: Vec<Row> = sqlx::query_as("SELECT m.id,m.series,m.title,m.created_by,CASE WHEN c.kind='group' THEN c.name END,to_jsonb(m.starts)#>>'{}',m.rule FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE m.chat_id=$1 AND m.ended IS NULL AND (m.starts>clock_timestamp() OR m.series IS NOT NULL AND m.begun IS NULL) ORDER BY m.starts")
        .bind(chat)
        .fetch_all(tx.connection())
        .await?;
    if ahead.is_empty() {
        return Ok(());
    }
    let known = chat::names(tx).await?;
    if !known.contains_key(&person) {
        return Ok(());
    }
    let me = tx.session.id;
    act_as(tx, person).await?;
    for (meeting, series, title, by, group, starts, rule) in ahead {
        let starts: Timestamp = starts.parse().map_err(|_| invalid())?;
        let text = described(group.as_deref(), known.get(&by).map_or("", String::as_str));
        savepoint(tx).await?;
        let written = match series.zip(rule) {
            None => stand(tx, (chat, meeting, person), (&title, &text), starts).await,
            // From the next time of the rule: what has passed, after a server that was off, is not theirs.
            Some((series, rule)) => {
                follow_on(
                    tx,
                    (chat, series, person),
                    (&title, &text),
                    starts.max(Timestamp::now()),
                    &rule.0,
                )
                .await
            }
        };
        kept(tx, written).await?;
    }
    act_as(tx, me).await
}

/// The series from its time at `starts` on, for who has none of it that reaches that far. An earlier one of theirs, cut
/// short or taken out, keeps its place; this one gets an id of its own then.
async fn follow_on(
    tx: &mut RequestTransaction,
    (chat, series, person): (Uuid, Uuid, Uuid),
    (title, text): (&str, &str),
    starts: Timestamp,
    rule: &Value,
) -> Result<(), ApiError> {
    let held = copies(tx, series, true)
        .await?
        .iter()
        .any(|row| time_at(&row["payload"], starts).is_some());
    let Some(rule) = from_next(rule, starts).filter(|_| !held) else {
        return Ok(());
    };
    let taken: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_calendar_events WHERE id=$1)")
            .bind(id(series, person))
            .fetch_one(tx.connection())
            .await?;
    let zone = rule["timezone"].as_str().unwrap_or("UTC").to_owned();
    let under = taken.then(Uuid::new_v4);
    put(
        tx,
        (chat, series, person),
        under,
        (title, text),
        &zone,
        starts,
        Some(&rule),
    )
    .await
}

/// Says in each meeting row of the list, for the caller, where their Termin stands (`date`), or `null`.
pub(crate) async fn mark(
    tx: &mut RequestTransaction,
    meetings: &mut [Value],
) -> Result<(), ApiError> {
    let me = tx.session.id;
    let by_event: HashMap<Uuid, usize> = meetings
        .iter()
        .enumerate()
        .filter(|(_, row)| !row["starts"].is_null() && row["series"].is_null())
        .filter_map(|(at, row)| Some((id(row["id"].as_str()?.parse().ok()?, me), at)))
        .collect();
    let standing: Vec<(Uuid, Uuid)> = sqlx::query_as("SELECT id,calendar_id FROM inbox_calendar_events WHERE id=ANY($1) AND NOT coalesce((payload->>'_trashed')::boolean,false)")
        .bind(by_event.keys().copied().collect::<Vec<_>>())
        .fetch_all(tx.connection())
        .await?;
    let mut standing: HashMap<usize, (Uuid, Uuid)> = standing
        .into_iter()
        .filter_map(|(event, calendar)| Some((*by_event.get(&event)?, (calendar, event))))
        .collect();
    for (at, row) in meetings.iter().enumerate() {
        let series: Option<Uuid> = row["series"].as_str().and_then(|one| one.parse().ok());
        let starts: Option<Timestamp> = row["starts"].as_str().and_then(|one| one.parse().ok());
        let Some((series, starts)) = series.zip(starts) else {
            continue;
        };
        let held = copies(tx, series, false).await?.into_iter().find(|copy| {
            let payload = &copy["payload"];
            if !repeats(payload) {
                return begins(payload) == Some(starts);
            }
            time_at(payload, starts)
                .is_some_and(|(key, _)| payload["_exceptions"][key]["cancelled"] != true)
        });
        let place = |name: &str| held.as_ref()?[name].as_str()?.parse().ok();
        if let Some(pair) = place("calendar_id").zip(place("id")) {
            standing.insert(at, pair);
        }
    }
    for (at, row) in meetings.iter_mut().enumerate() {
        row["date"] = standing.get(&at).map_or(
            Value::Null,
            |(calendar, event)| json!({"calendar": calendar, "event": event}),
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_termin_of_a_person_is_the_same_each_time_and_theirs_alone() {
        let (meeting, anna, ben) = (Uuid::new_v4(), Uuid::new_v4(), Uuid::new_v4());
        assert_eq!(id(meeting, anna), id(meeting, anna));
        assert_ne!(id(meeting, anna), id(meeting, ben));
        assert_ne!(id(meeting, anna), id(Uuid::new_v4(), anna));
    }

    #[test]
    fn a_termin_has_a_length_a_reminder_and_the_way_back() {
        let (chat, meeting, person) = (Uuid::new_v4(), Uuid::new_v4(), Uuid::new_v4());
        let starts: Timestamp = "2026-12-24T10:00:00Z".parse().unwrap();
        let (event, payload, from, to) = termin(
            (chat, meeting, person),
            ("Besprechung", "Angesetzt von Anna.", "Europe/Zurich"),
            starts,
            None,
        )
        .map_err(|refused| refused.1)
        .unwrap();
        assert_eq!(event, id(meeting, person));
        assert_eq!(payload["title"], "Besprechung");
        assert_eq!(payload["reminder_minutes"], REMIND);
        assert_eq!(payload["timezone"], "Europe/Zurich");
        assert_eq!(payload["_meeting"], json!({"chat": chat, "id": meeting}));
        assert_eq!(from, "2026-12-24T10:00:00Z");
        assert_eq!(to, "2026-12-24T10:30:00Z");
        // A zone the calendar does not know does not stop it.
        let (_, payload, _, _) = termin(
            (chat, meeting, person),
            ("Plan", "", "Nirgendwo/Nie"),
            starts,
            None,
        )
        .map_err(|refused| refused.1)
        .unwrap();
        assert_eq!(
            (payload["title"].as_str(), payload["timezone"].as_str()),
            (Some("Plan"), Some("UTC"))
        );
    }
}
