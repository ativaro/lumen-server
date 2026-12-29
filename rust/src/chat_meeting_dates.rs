//! A meeting set for a time is a Termin in the calendar of everyone in the chat: an ordinary event of the person's own
//! calendar (`calendar_events.rs`), with the calendar's own reminder (`reminder_minutes`, made by the reminder worker for
//! whoever has calendar reminders on) and the payload key `_meeting`, which the calendar shows as the way back. No
//! table and no timer. The id of the event is derived from meeting and person: the same request again finds it, and
//! calling the meeting off or leaving the chat finds it again. A Termin that is taken back goes to the calendar's
//! Papierkorb like any other one taken out, and the person may restore it there. A meeting that has begun leaves its
//! Termin where it is: it happened. A meeting that begins at once is no Termin.
//! Whoever says they are not coming has theirs taken back, and "Ich komme" sees to it that one stands (`answer`).
//! A calendar that fails for one person never fails the meeting.
//! The calendar's reminder is not how a meeting calls: at its time the meeting itself tells everyone in the chat that it
//! has begun, without anything switched on (`chat_meetings::begin`), except whom this reminder calls on the phone
//! (`reminded`). Any other reminder of that time gives way to the meeting's own Mitteilung (`replaced`).

use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    calendar_events::Event,
    chat,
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

/// The event as the calendar takes it, with the way back: its id, payload and the two times it is stored by.
fn termin(
    (chat, meeting, person): (Uuid, Uuid, Uuid),
    (title, text, zone): (&str, &str, &str),
    starts: Timestamp,
) -> Result<(Uuid, Value, String, String), ApiError> {
    let end = starts
        .checked_add(SignedDuration::from_mins(MINUTES))
        .map_err(|_| invalid())?;
    let zone = TimeZone::get(zone).map_or("UTC", |_| zone);
    let event = json!({"title": title, "start": starts.to_string(), "end": end.to_string(),
        "description": text, "timezone": zone, "reminder_minutes": REMIND});
    let (id, _, mut payload, from, to) =
        Event::from_payload(&event, id(meeting, person), 1)?.payload()?;
    payload["_meeting"] = json!({"chat": chat, "id": meeting});
    Ok((id, payload, from, to))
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
        let written = write(tx, (chat, meeting, person), (title, &text), starts).await;
        if !kept(tx, written).await? {
            failed.push(name.clone());
        }
    }
    act_as(tx, me).await?;
    Ok(failed)
}

/// One person's Termin, in the first calendar they made that is still shown, or in one made now.
async fn write(
    tx: &mut RequestTransaction,
    who: (Uuid, Uuid, Uuid),
    (title, text): (&str, &str),
    starts: Timestamp,
) -> Result<(), ApiError> {
    let person = who.2;
    let prefs = delivery::settings(tx).await?;
    let english = crate::english::chosen(tx).await?;
    let said = |german: &str| crate::english::say(english, german);
    let title = if title.is_empty() {
        said(UNTITLED)
    } else {
        title.to_owned()
    };
    let (id, payload, from, to) = termin(who, (&title, &said(text), prefs.quiet().2), starts)?;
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
    let there: Option<Uuid> = sqlx::query_scalar(
        "SELECT id FROM inbox_calendar_events WHERE id=$1 AND creator_id=lumen_uid() FOR UPDATE",
    )
    .bind(event)
    .fetch_optional(tx.connection())
    .await?;
    match there {
        None => write(tx, who, (title, text), starts).await,
        Some(_) => restore(tx, event, starts).await,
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
        " WHERE id=$1 AND creator_id=lumen_uid() AND payload->>'_trashed'='true' RETURNING calendar_id"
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
    coming: bool,
    (title, group, sender): (&str, Option<&str>, &str),
    starts: Timestamp,
) -> Result<bool, ApiError> {
    let me = tx.session.id;
    savepoint(tx).await?;
    let written = if coming {
        let text = described(group, sender);
        stand(tx, (chat, meeting, me), (title, &text), starts).await
    } else {
        take_back(tx, me, &[meeting]).await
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
    let candidates: Vec<_> = events
        .filter_map(|event| {
            let meeting = event["meeting"]["id"].as_str()?.parse().ok()?;
            (single(event) && event["can_invite"] == true && event["id"] == json!(id(meeting, me)))
                .then_some((meeting, event))
        })
        .collect();
    if candidates.is_empty() {
        return Ok(());
    }
    let scheduled: Vec<Uuid> = sqlx::query_scalar("SELECT id FROM chat_meetings WHERE id=ANY($1) AND created_by=lumen_uid() AND ended IS NULL AND starts>clock_timestamp()")
        .bind(candidates.iter().map(|(meeting, _)| *meeting).collect::<Vec<_>>())
        .fetch_all(tx.connection()).await?;
    for (meeting, event) in candidates {
        if scheduled.contains(&meeting) {
            event["can_move_meeting"] = json!(true);
        }
    }
    Ok(())
}

/// Before the row of an appointment is locked. Moving her meeting waits for its chat, and who holds that chat
/// („Absagen“, taking her out of the group) takes her appointment: so the chat comes first. Only for the Termin of a
/// meeting the person set themselves and that is yet to begin; who saves a copy of one waits for no chat.
pub(crate) async fn chat_first(tx: &mut RequestTransaction, event: Uuid) -> Result<(), ApiError> {
    let ahead: Vec<(Uuid, Uuid)> = sqlx::query_as("SELECT id,chat_id FROM chat_meetings WHERE created_by=lumen_uid() AND ended IS NULL AND starts>clock_timestamp()")
        .fetch_all(tx.connection())
        .await?;
    let me = tx.session.id;
    if let Some((_, chat)) = ahead
        .into_iter()
        .find(|(meeting, _)| id(*meeting, me) == event)
    {
        crate::chat_meetings::lock(tx, chat).await?;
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
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(n) FROM notifications n WHERE user_id=lumen_uid() AND origin->>'kind'='calendar_event' AND origin->>'item_id'=$1 AND (origin->>'starts_at')::timestamptz=$2::text::timestamptz AND push_mode='immediate' AND (origin->>'due')::timestamptz>=$2::text::timestamptz-make_interval(mins=>$3::int) AND NOT ($4::uuid IS NOT NULL AND push_pending AND lumen_quiet_until(origin) IS NOT NULL AND lumen_quiet_until(jsonb_build_object('kind','chat','id',$4::uuid)) IS NULL)")
        .bind(id(meeting, tx.session.id).to_string())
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
    let done: Vec<i64> = sqlx::query_scalar("UPDATE notifications SET read=true,resolved=true,push_pending=false WHERE user_id=lumen_uid() AND origin->>'kind'='calendar_event' AND origin->>'item_id'=$1 AND (origin->>'starts_at')::timestamptz=$2::text::timestamptz AND NOT (read AND resolved) RETURNING id")
        .bind(id(meeting, tx.session.id).to_string())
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
        .map(|meeting| id(*meeting, person))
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
/// of the chat that are yet to begin leave that person's calendar.
pub(crate) async fn left(
    tx: &mut RequestTransaction,
    chat: Uuid,
    person: Uuid,
) -> Result<(), ApiError> {
    let ahead: Vec<Uuid> = sqlx::query_scalar(
        "SELECT id FROM chat_meetings WHERE chat_id=$1 AND ended IS NULL AND starts>clock_timestamp()",
    )
    .bind(chat)
    .fetch_all(tx.connection())
    .await?;
    if ahead.is_empty() {
        return Ok(());
    }
    let me = tx.session.id;
    act_as(tx, person).await?;
    take_back(tx, person, &ahead).await?;
    act_as(tx, me).await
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
        .filter(|(_, row)| !row["starts"].is_null())
        .filter_map(|(at, row)| Some((id(row["id"].as_str()?.parse().ok()?, me), at)))
        .collect();
    let standing: Vec<(Uuid, Uuid)> = sqlx::query_as("SELECT id,calendar_id FROM inbox_calendar_events WHERE id=ANY($1) AND NOT coalesce((payload->>'_trashed')::boolean,false)")
        .bind(by_event.keys().copied().collect::<Vec<_>>())
        .fetch_all(tx.connection())
        .await?;
    let standing: HashMap<usize, (Uuid, Uuid)> = standing
        .into_iter()
        .filter_map(|(event, calendar)| Some((*by_event.get(&event)?, (calendar, event))))
        .collect();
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
        )
        .map_err(|refused| refused.1)
        .unwrap();
        assert_eq!(
            (payload["title"].as_str(), payload["timezone"].as_str()),
            (Some("Plan"), Some("UTC"))
        );
    }
}
