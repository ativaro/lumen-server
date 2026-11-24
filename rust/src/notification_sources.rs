//! Recheck current source authority without rewriting stored notification history.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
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
         AND n.visible_after<=now() AND NOT n.read AND NOT n.archived AND NOT n.resolved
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

async fn preparations(
    tx: &mut RequestTransaction,
    tasks: &[Uuid],
) -> Result<HashMap<Uuid, Vec<Value>>, ApiError> {
    let rows:Vec<(Uuid,String,SqlJson<Value>)>=sqlx::query_as("SELECT c.task_id,c.name,c.result FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id WHERE c.task_id=ANY($1) AND t.actor_id=lumen_uid() AND c.state='completed' AND jsonb_typeof(c.result)='object' AND c.name IN ('lumen_notes_create','lumen_inbox_draft') ORDER BY c.created,c.id")
        .bind(tasks).fetch_all(tx.connection()).await?;
    let ids = rows
        .iter()
        .filter_map(|(_, _, r)| id(&r.0["id"]))
        .collect::<Vec<_>>();
    let mut visible:Vec<(Uuid,String,String)>=sqlx::query_as("SELECT id,title,'note'::text FROM documents WHERE id=ANY($1) AND NOT deleted AND ai_allowed FOR SHARE")
        .bind(&ids).fetch_all(tx.connection()).await?;
    let drafts=sqlx::query_as("SELECT id,subject,'inbox_draft'::text FROM mail_drafts WHERE id=ANY($1) AND state='pending' FOR SHARE")
        .bind(&ids).fetch_all(tx.connection()).await?;
    visible.extend(drafts);
    let visible = visible
        .into_iter()
        .map(|(id, title, kind)| ((id, kind), title))
        .collect::<HashMap<_, _>>();
    let mut result: HashMap<Uuid, Vec<Value>> = HashMap::new();
    for (task, name, row) in rows {
        let note = name == "lumen_notes_create";
        let capability = if note {
            if matches!(tx.session.device, Device::Mobile(_)) {
                "notes"
            } else {
                "memory"
            }
        } else {
            "inbox"
        };
        if !matches!(tx.session.device, Device::Browser | Device::Worker)
            && !tx.session.capabilities.iter().any(|v| v == capability)
        {
            continue;
        }
        let kind = if note { "note" } else { "inbox_draft" };
        let Some(id) = id(&row.0["id"]) else { continue };
        let Some(title) = visible.get(&(id, kind.into())) else {
            continue;
        };
        let entry = json!({"kind":kind,"id":id,"title":title,"created":row.0.get("created").cloned().unwrap_or(json!(false))});
        let entries = result.entry(task).or_default();
        if let Some(old) = entries
            .iter_mut()
            .find(|v| v["kind"] == kind && v["id"] == json!(id))
        {
            *old = entry;
        } else {
            entries.push(entry);
        }
    }
    Ok(result)
}

pub(crate) async fn project_sources(
    db: &Database,
    tx: &mut RequestTransaction,
    rows: &mut [Value],
) -> Result<(), ApiError> {
    let identities = rows
        .iter()
        .filter(|r| r["proactive"] == true)
        .filter_map(|r| id(&r["task_id"]))
        .collect::<Vec<_>>();
    if identities.is_empty() {
        return Ok(());
    }
    let tasks:Vec<(Uuid,SqlJson<Value>)>=sqlx::query_as("SELECT id,jsonb_build_object('id',id,'routine_id',routine_id,'routine_revision',routine_revision,'watch_snapshot',watch_snapshot) FROM tasks WHERE id=ANY($1) AND actor_id=lumen_uid()")
        .bind(&identities).fetch_all(tx.connection()).await?;
    let tasks = tasks
        .into_iter()
        .map(|(id, v)| (id, v.0))
        .collect::<HashMap<_, _>>();
    let routine_ids = tasks
        .values()
        .filter_map(|v| id(&v["routine_id"]))
        .collect::<Vec<_>>();
    let routines:Vec<(Uuid,SqlJson<Value>)>=sqlx::query_as("SELECT id,jsonb_build_object('id',id,'project_id',project_id,'source_ids',source_ids,'prompt',prompt,'revision',revision) FROM routines WHERE id=ANY($1) AND user_id=lumen_uid()")
        .bind(&routine_ids).fetch_all(tx.connection()).await?;
    let routines = routines
        .into_iter()
        .map(|(id, v)| (id, v.0))
        .collect::<HashMap<_, _>>();
    let findings: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as(
        "SELECT task_id,evidence FROM routine_findings WHERE task_id=ANY($1) AND active",
    )
    .bind(&identities)
    .fetch_all(tx.connection())
    .await?;
    let mut evidence: HashMap<Uuid, Vec<Value>> = HashMap::new();
    for (task, value) in findings {
        evidence
            .entry(task)
            .or_default()
            .extend(value.0.as_array().ok_or_else(invalid)?.iter().cloned());
    }
    let previous:Vec<(Uuid,Option<Uuid>)>=sqlx::query_as("SELECT current.id,(SELECT t.id FROM tasks t WHERE t.routine_id=current.routine_id AND t.routine_revision BETWEEN coalesce((SELECT (payload->>'preparation_revision')::integer FROM events WHERE data_owner=current.data_owner AND kind='observation.rescheduled' AND subject=current.routine_id::text AND payload->>'revision'=current.routine_revision::text ORDER BY id DESC LIMIT 1),current.routine_revision) AND current.routine_revision AND t.id<>current.id AND t.created<=current.created AND t.state IN ('completed','failed','interrupted') AND EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id AND c.state='completed' AND jsonb_typeof(c.result)='object' AND c.name IN ('lumen_notes_create','lumen_inbox_draft')) ORDER BY t.created DESC,t.id DESC LIMIT 1) FROM tasks current WHERE current.id=ANY($1) AND current.actor_id=lumen_uid()")
        .bind(&identities).fetch_all(tx.connection()).await?;
    let previous = previous.into_iter().collect::<HashMap<_, _>>();
    let mut prepared_ids = identities.clone();
    prepared_ids.extend(previous.values().flatten().copied());
    let prepared = preparations(tx, &prepared_ids).await?;
    // The check depends only on the routine and the captured view; runs of an unchanged view share it.
    let mut valid: HashMap<String, bool> = HashMap::new();
    for row in rows {
        if row["proactive"] != true {
            continue;
        }
        let Some(task_id) = id(&row["task_id"]) else {
            continue;
        };
        let task = tasks.get(&task_id);
        if task.is_some_and(|t| {
            t["watch_snapshot"].is_null()
                || t["watch_snapshot"]
                    .as_object()
                    .is_some_and(|v| v.is_empty())
        }) {
            continue;
        }
        let routine = task
            .and_then(|t| id(&t["routine_id"]))
            .and_then(|id| routines.get(&id));
        let key = format!(
            "{}:{}:{}",
            routine.map(|r| r["id"].to_string()).unwrap_or_default(),
            routine
                .map(|r| r["revision"].to_string())
                .unwrap_or_default(),
            task.map(|t| t["watch_snapshot"].to_string())
                .unwrap_or_default()
        );
        let is_valid = if let Some(previous) = valid.get(&key) {
            *previous
        } else {
            let check = if let (Some(task), Some(routine)) = (task, routine) {
                crate::project_watch::validate_snapshot(
                    db,
                    tx,
                    id(&routine["project_id"]),
                    routine,
                    &task["watch_snapshot"],
                )
                .await
            } else {
                Err(invalid())
            };
            let passed = match check {
                Ok(()) => true,
                Err(error) if error.0.is_client_error() => false,
                Err(error) => return Err(error),
            };
            valid.insert(key, passed);
            passed
        };
        if is_valid {
            let routine = routine.ok_or_else(invalid)?;
            row["origin"] = id(&routine["project_id"])
                .map(|p| json!({"kind":"project","id":p}))
                .unwrap_or(json!({}));
            if routine["project_id"].is_null() {
                row["observation_id"] = routine["id"].clone();
            }
            row["evidence"] = json!(evidence.get(&task_id).cloned().unwrap_or_default());
            let values = prepared
                .get(&task_id)
                .filter(|v| !v.is_empty())
                .or_else(|| {
                    previous
                        .get(&task_id)
                        .and_then(|v| v.and_then(|id| prepared.get(&id)))
                });
            row["prepared"] = json!(values.cloned().unwrap_or_default());
            row["source_current"] = json!(true);
        } else {
            for (key,value) in json!({"title":"Ergebnis nicht mehr aktuell","body":"Eine verwendete Quelle wurde geändert oder ist nicht mehr freigegeben. Lumen muss den aktuellen Stand erneut prüfen.","origin":{},"task_id":null,"evidence":[],"prepared":[],"source_current":false}).as_object().ok_or_else(invalid)? {
                row[key]=value.clone();
            }
        }
    }
    Ok(())
}

pub(crate) async fn decorate(
    db: &Database,
    tx: &mut RequestTransaction,
    rows: &mut [Value],
) -> Result<(), ApiError> {
    let active = calendar_active(tx, rows).await?;
    for row in rows
        .iter_mut()
        .filter(|v| v["origin"]["kind"] == "calendar_event")
    {
        let current = row["id"].as_i64().is_some_and(|id| active.contains(&id));
        row["source_current"] = json!(current);
        row["resolved"] = json!(row["resolved"] == true || !current);
    }
    project_sources(db, tx, rows).await
}
