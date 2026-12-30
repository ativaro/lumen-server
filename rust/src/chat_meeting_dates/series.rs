//! A shared schedule contains only times. In particular, the description, source, attendees,
//! length and reminders of a calendar exception never enter the chat or another calendar.
use super::*;

fn duration(event: &Value) -> Result<SignedDuration, ApiError> {
    let end = event["end"]
        .as_str()
        .and_then(|s| s.parse().ok())
        .ok_or_else(invalid)?;
    Ok(begins(event).ok_or_else(invalid)?.duration_until(end))
}

/// Keep the length of this person's appointment, also when the other clock changes.
fn at(mut event: Value, start: Timestamp) -> Result<Value, ApiError> {
    let length = duration(&event)?;
    event["start"] = json!(start.to_string());
    event["end"] = json!(
        start
            .checked_add(length)
            .map_err(|_| invalid())?
            .to_string()
    );
    Ok(event)
}

pub(super) fn exception(payload: &Value, start: Timestamp) -> Result<Value, ApiError> {
    let mut event = payload.clone();
    event
        .as_object_mut()
        .ok_or_else(invalid)?
        .retain(|k, _| !k.starts_with('_'));
    event["repeat"] = json!("none");
    event["recurrence"] = json!({});
    at(event, start)
}

fn actual(payload: &Value, key: &str) -> Option<Timestamp> {
    let change = &payload["_exceptions"][key];
    if change["cancelled"] == true && change["_declined"] != true {
        return None;
    }
    if change["event"].is_object() {
        return begins(&change["event"]);
    }
    key.parse().ok()
}

/// A pinned time uses the original key even after several edits. A reset unpins it again.
pub(super) fn one(
    payload: &mut Value,
    key: &str,
    sequence: i64,
    new: Timestamp,
    pin: bool,
) -> Result<(), ApiError> {
    let old = &payload["_exceptions"][key]["event"];
    if !pin && (!old.is_object() || payload["_exceptions"][key]["_followed"] == true) {
        if let Some(map) = payload["_exceptions"].as_object_mut() {
            map.remove(key);
        }
        return Ok(());
    }
    let event = if old.is_object() {
        at(old.clone(), new)?
    } else {
        exception(payload, new)?
    };
    let followed = !old.is_object() || payload["_exceptions"][key]["_followed"] == true;
    payload["_exceptions"][key] = json!({"sequence":sequence,"event":event,"_followed":followed});
    Ok(())
}

/// One move uses the actual old instant in each calendar. An entry made by
/// "I'm coming" can be a single appointment even though the meeting repeats.
fn move_one(
    payload: &mut Value,
    key: &str,
    old: Timestamp,
    new: Timestamp,
    pin: bool,
) -> Result<(), ApiError> {
    if single(payload) && begins(payload) == Some(old) {
        *payload = at(payload.clone(), new)?;
    } else if repeats(payload)
        && let Some((found, sequence)) = time_at(payload, old)
            .filter(|(found, _)| actual(payload, found) == Some(old))
            // What her "no" took out comes back with the move, also a time she had changed herself.
            .or_else(|| {
                let gone = &payload["_exceptions"][key];
                let declined = gone["cancelled"] == true && gone["_declined"] == true;
                let number = gone["sequence"].as_i64().filter(|_| declined);
                number.map(|number| (key.to_owned(), number))
            })
    {
        one(payload, &found, sequence, new, pin)?;
    }
    Ok(())
}

/// Both the calendar hint and a write require the same, still scheduled time.
pub(super) fn position(rule: &Value, key: &str, at: Timestamp) -> Option<i64> {
    let (found, n) = time_at(rule, at)?;
    (found == key && actual(rule, key) == Some(at)).then_some(n)
}

/// Only a single occurrence edit carries a key. The chat and the invitation
/// were locked before the calendar row, including on undo.
pub(crate) async fn follow(
    tx: &mut RequestTransaction,
    old: &Value,
    saved: &Value,
    undo: bool,
) -> Result<bool, ApiError> {
    let me = tx.session.id;
    let change = if undo { old } else { saved };
    let Some(key) = change["payload"]["_change"]["key"].as_str() else {
        return Ok(false);
    };
    let payload = &old["payload"];
    let Some(series) = crate::drive_edit::id(&payload["_meeting"], "id")? else {
        return Ok(false);
    };
    if !may_move(tx) || old["creator_id"] != json!(me) || old["id"] != json!(id(series, me)) {
        return Ok(false);
    }
    let Some(previous) = actual(payload, key).filter(|at| *at > Timestamp::now()) else {
        return Ok(false);
    };
    let Some(new) = actual(&saved["payload"], key).filter(|at| *at != previous) else {
        return Ok(false);
    };
    type Pending = (Uuid, Uuid, String, SqlJson<Value>, Option<String>);
    let row:Option<Pending> = sqlx::query_as(
        "SELECT m.id,m.chat_id,to_jsonb(m.starts)#>>'{}',m.rule,CASE WHEN c.kind='group' THEN c.name END
         FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE m.series=$1 AND m.created_by=lumen_uid()
         AND m.begun IS NULL AND m.ended IS NULL AND m.starts>clock_timestamp() AND m.rule IS NOT NULL")
        .bind(series).fetch_optional(tx.connection()).await?;
    let Some((meeting, chat, starts, SqlJson(mut rule), group)) = row else {
        return Ok(false);
    };
    let Some(sequence) = position(&rule, key, previous) else {
        return Ok(false);
    };
    let pin = saved["payload"]["_exceptions"][key]["event"].is_object();
    if new <= Timestamp::now() {
        if undo || !pin {
            return Err(ApiError(
                axum::http::StatusCode::CONFLICT,
                "Die Besprechung lässt sich nicht mehr zurückverschieben.",
            ));
        }
        return Ok(false);
    }
    one(&mut rule, key, sequence, new, pin)?;
    let next = calendar_recurrence::next(&rule, Timestamp::now())?
        .as_ref()
        .and_then(begins)
        .ok_or_else(invalid)?;
    let current = starts.parse::<Timestamp>().map_err(|_| invalid())?;
    let upcoming = tx
        .reschedule(meeting, &rule, next, current, previous)
        .await?;
    if current != next {
        crate::chat_meetings::answered(tx, chat, meeting, true).await?;
    }
    let people:Vec<Uuid>=sqlx::query_scalar("SELECT user_id FROM chat_members WHERE chat_id=$1 AND user_id<>lumen_uid() ORDER BY user_id")
        .bind(chat).fetch_all(tx.connection()).await?;
    for person in people {
        act_as(tx, person).await?;
        // Another row stands for the series now: what told of the one before is done with.
        if upcoming != meeting {
            crate::chat_meetings::answered(tx, chat, meeting, true).await?;
        }
        for row in copies(tx, series, true).await? {
            let mut copy = row["payload"].clone();
            move_one(&mut copy, key, previous, new, pin)?;
            if copy != row["payload"] {
                calendar_series::write(tx, &row, copy).await?;
            }
        }
    }
    act_as(tx, me).await?;
    // Its day before any move: moved once more, the same word again.
    let zone = TimeZone::get(rule["timezone"].as_str().unwrap_or("UTC")).unwrap_or(TimeZone::UTC);
    let day = key.parse::<Timestamp>().map_err(|_| invalid())?;
    let own = format!(
        "meeting:{series}:moved:{}",
        day.to_zoned_datetime(zone).date()
    );
    crate::chat_meetings::invite(
        tx,
        chat,
        upcoming,
        group.as_deref(),
        Told::Rescheduled(previous, new, &own, next == new),
    )
    .await?;
    tx.chat_announce(chat, None).await?;
    Ok(true)
}
