//! Recheck current source authority without rewriting stored notification history.
use crate::{
    access::{Device, RequestTransaction},
    api::ApiError,
};
use jiff::{SignedDuration, Span, Timestamp, civil::Date, tz::TimeZone};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

fn id(value: &Value) -> Option<Uuid> {
    value.as_str().and_then(|v| v.parse().ok())
}
fn stamp(value: &Value) -> Option<Timestamp> {
    value.as_str().and_then(|v| v.parse().ok())
}

/// A Mitteilung of a run of a chat leads into that chat only while she is in it, then to its task again.
pub(crate) async fn chats_left(
    tx: &mut RequestTransaction,
    rows: &mut [Value],
) -> Result<(), ApiError> {
    let chats: Vec<Uuid> = rows
        .iter()
        .filter_map(|row| id(&row["origin"]["chat"]))
        .collect();
    if chats.is_empty() {
        return Ok(());
    }
    let left: Vec<Uuid> = sqlx::query_scalar(
        "SELECT chat FROM unnest($1::uuid[]) chat WHERE lumen_chat_since(chat) IS NULL",
    )
    .bind(&chats)
    .fetch_all(tx.connection())
    .await?;
    for row in rows {
        if id(&row["origin"]["chat"]).is_some_and(|chat| left.contains(&chat))
            && let Some(origin) = row["origin"].as_object_mut()
        {
            origin.remove("chat");
            origin.remove("chat_message");
        }
    }
    Ok(())
}

pub(crate) fn timing(event: &Value) -> Option<(Timestamp, Timestamp)> {
    let minutes = event["reminder_minutes"].as_i64().filter(|v| *v > 0)?;
    let value = event["start"].as_str()?;
    let start = if value.len() == 10 {
        let day: Date = value.parse().ok()?;
        TimeZone::get(event["timezone"].as_str().unwrap_or("UTC"))
            .ok()?
            .to_ambiguous_timestamp(day.at(0, 0, 0, 0))
            .compatible()
            .ok()?
    } else {
        value.parse().ok()?
    };
    Some((
        start.checked_sub(SignedDuration::from_mins(minutes)).ok()?,
        start,
    ))
}

fn current(event: &Value, reference: &Value, actor: Uuid) -> bool {
    let check = || -> Option<bool> {
        if !reference.is_object()
            || reference.as_object()?.keys().any(|k| {
                ![
                    "kind",
                    "id",
                    "item_id",
                    "occurrence",
                    "due",
                    "event_revision",
                    "starts_at",
                ]
                .contains(&k.as_str())
            })
        {
            return Some(false);
        }
        if event["calendar_id"] != reference["id"]
            || event["payload"]["_trashed"] == true
            || event["payload"]["_closed"] == true
        {
            return Some(false);
        }
        let occurrence = reference["occurrence"].as_str()?;
        let (_, key, _, _) = crate::calendar_series::occurrence(&reference["occurrence"]).ok()?;
        let due = stamp(&reference["due"])?;
        if due >= stamp(&reference["starts_at"])? || reference["event_revision"].as_i64()? < 1 {
            return Some(false);
        }
        let change = &event["payload"]["_exceptions"][&key];
        if change["cancelled"] == true {
            return Some(false);
        }
        let expected = if change["event"].is_object() {
            &change["event"]
        } else {
            &event["payload"]
        };
        let minutes = expected["reminder_minutes"].as_i64().filter(|v| *v > 0)?;
        if event["revision"] == reference["event_revision"] {
            return Some(true);
        }
        let zone = TimeZone::get(expected["timezone"].as_str().unwrap_or("UTC")).ok()?;
        let anchor = due
            .checked_add(SignedDuration::from_mins(minutes))
            .ok()?
            .to_zoned_datetime(zone.clone())
            .date();
        let start = anchor.checked_sub(Span::new().days(1)).ok()?;
        let end = anchor.checked_add(Span::new().days(2)).ok()?;
        let events = crate::calendar_read::occurrences(event, actor, start, end, &zone).ok()?;
        Some(events.iter().any(|value| {
            value["occurrence_key"] == occurrence
                && timing(value).is_some_and(|(value, _)| value == due)
        }))
    };
    check().unwrap_or(false)
}

pub(crate) async fn calendar_active(
    tx: &mut RequestTransaction,
    rows: &[Value],
) -> Result<HashSet<i64>, ApiError> {
    let ids = rows
        .iter()
        .filter(|r| r["origin"]["kind"] == "calendar_event")
        .filter_map(|r| id(&r["origin"]["item_id"]))
        .collect::<Vec<_>>();
    let mut events = HashMap::new();
    if !ids.is_empty() {
        let enabled:bool=sqlx::query_scalar("SELECT coalesce((SELECT (payload->>'notify_calendar')::boolean FROM inbox_preferences WHERE owner_id=lumen_uid()),false)")
            .fetch_one(tx.connection()).await?;
        if enabled {
            let found: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as(
                "SELECT id,to_jsonb(e) FROM inbox_calendar_events e WHERE id=ANY($1)",
            )
            .bind(ids)
            .fetch_all(tx.connection())
            .await?;
            events.extend(found.into_iter().map(|(id, v)| (id, v.0)));
        }
    }
    let actor = tx.session.id;
    Ok(rows
        .iter()
        .filter(|row| {
            row["origin"]["kind"] != "calendar_event"
                || id(&row["origin"]["item_id"])
                    .and_then(|id| events.get(&id))
                    .is_some_and(|e| current(e, &row["origin"], actor))
        })
        .filter_map(|row| row["id"].as_i64())
        .collect())
}

/// One streamed join, independent of history length; use the same recurrence/authority check.
pub(crate) async fn calendar_unread(tx: &mut RequestTransaction) -> Result<i64, ApiError> {
    use futures_util::TryStreamExt;
    let enabled: bool = sqlx::query_scalar("SELECT coalesce((SELECT (payload->>'notify_calendar')::boolean FROM inbox_preferences WHERE owner_id=lumen_uid()),false)")
        .fetch_one(tx.connection()).await?;
    if !enabled {
        return Ok(0);
    }
    let actor = tx.session.id;
    let mut stream = sqlx::query_as::<_, (SqlJson<Value>, SqlJson<Value>)>(
        "SELECT n.origin,to_jsonb(e) FROM notifications n JOIN inbox_calendar_events e
         ON e.id=CASE WHEN pg_input_is_valid(n.origin->>'item_id','uuid') THEN (n.origin->>'item_id')::uuid END
         WHERE n.user_id=lumen_uid() AND n.origin->>'kind'='calendar_event'
         AND n.visible_after<=now() AND lumen_quiet_until(n.origin) IS NULL AND NOT n.read AND NOT n.archived AND NOT n.resolved
         AND (n.snoozed_until IS NULL OR n.snoozed_until<=now())"
    ).fetch(tx.connection());
    let mut count = 0;
    while let Some((origin, event)) = stream.try_next().await? {
        if current(&event.0, &origin.0, actor) {
            count += 1;
        }
    }
    Ok(count)
}

/// Her phone opens the card of what waits by the origin `act` and the run a notice names; by `task` it opens the
/// conversation, which has no card there. The one notice that speaks for a run's steps (`acts::covered`) leads to it
/// for as long as one of them waits.
async fn cards_on_phones(tx: &mut RequestTransaction, rows: &mut [Value]) -> Result<(), ApiError> {
    if !matches!(tx.session.device, Device::Mobile(_)) {
        return Ok(());
    }
    let asks = |row: &Value| {
        id(&row["task_id"]).filter(|_| row["kind"] == "decision" && row["origin"]["kind"] == "task")
    };
    let runs: Vec<Uuid> = rows.iter().filter_map(asks).collect();
    if runs.is_empty() {
        return Ok(());
    }
    let waiting: HashSet<Uuid> = sqlx::query_scalar("SELECT task_id FROM acts WHERE user_id=lumen_uid() AND task_id=ANY($1) AND state='proposed' AND expires>clock_timestamp()")
        .bind(&runs)
        .fetch_all(tx.connection())
        .await?
        .into_iter()
        .collect();
    for row in rows {
        if asks(row).is_some_and(|run| waiting.contains(&run)) {
            row["origin"]["kind"] = json!("act");
        }
    }
    Ok(())
}

pub(crate) async fn decorate(
    tx: &mut RequestTransaction,
    rows: &mut [Value],
    origin: &str,
) -> Result<(), ApiError> {
    chats_left(tx, rows).await?;
    cards_on_phones(tx, rows).await?;
    // A stored outcome never grants a device or a later reader access to the underlying task.
    let outcomes = rows
        .iter_mut()
        .filter(|r| r["origin"]["evidence"].is_array())
        .collect::<Vec<_>>();
    if !outcomes.is_empty() {
        let mut allowed = HashSet::new();
        if matches!(tx.session.device, Device::Browser | Device::Worker)
            || tx.session.capabilities.iter().any(|v| v == "tasks")
        {
            let mut ids = outcomes
                .iter()
                .filter_map(|r| id(&r["task_id"]))
                .collect::<Vec<_>>();
            ids.sort_unstable();
            ids.dedup();
            let checked =
                crate::task_api::page(tx, &ids, origin, crate::task_read::Columns::Id).await?;
            allowed.extend(
                ids.into_iter()
                    .zip(checked)
                    .filter_map(|(task, row)| row.map(|_| task)),
            );
        }
        for row in outcomes {
            if !id(&row["task_id"]).is_some_and(|task| allowed.contains(&task)) {
                row["task_id"] = Value::Null;
                row["title"] = json!("");
                row["body"] = json!("");
                row["origin"] = json!({});
                row["resolved"] = json!(true);
                row["source_current"] = json!(false);
                if let Some(fields) = row.as_object_mut() {
                    fields.remove("source_key");
                }
            }
        }
    }
    let active = calendar_active(tx, rows).await?;
    for row in rows
        .iter_mut()
        .filter(|v| v["origin"]["kind"] == "calendar_event")
    {
        let current = row["id"].as_i64().is_some_and(|id| active.contains(&id));
        row["source_current"] = json!(current);
        row["resolved"] = json!(row["resolved"] == true || !current);
    }
    Ok(())
}
