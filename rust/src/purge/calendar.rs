//! The trash of one calendar (`wanted.calendar`), its owner's to empty. An event keeps its row, emptied (`purged`); a
//! cancelled time of a series (`<event id>/<occurrence key>`) stays cancelled and loses its content. Only Lumen's own
//! calendars have a bin: nothing at a provider is touched.
use super::{Entry, Found, Stays, Wanted, inbox_tasks::forget_notices, receipts};
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    calendar_events::Event,
    calendar_shared::{self as shared, Access},
};
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, HashSet};
use uuid::Uuid;

pub const AREA: &str = "inbox";
const NOT_HERS: &str = "„{0}“ kann nur endgültig löschen, wem es gehört.";

fn name(title: &Value, start: &str) -> String {
    let title = title.as_str().unwrap_or("—");
    match start
        .get(..10)
        .and_then(|day| day.parse::<jiff::civil::Date>().ok())
    {
        Some(day) => format!("{title} · {}", day.strftime("%d.%m.%Y")),
        None => title.to_owned(),
    }
}

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    let calendar = wanted.calendar.ok_or_else(invalid)?;
    let hers = shared::guard(tx, calendar, Access::Write, false).await?["role"] == "owner";
    let rows: Vec<(Uuid, i32, SqlJson<Value>)> = sqlx::query_as(
        r#"SELECT id,revision,payload FROM inbox_calendar_events WHERE calendar_id=$1 AND purged IS NULL
         AND (payload->>'_trashed'='true' OR jsonb_path_exists(payload,'$."_exceptions".* ? (@.cancelled == true && !exists(@.purged))'))
         ORDER BY id FOR UPDATE"#,
    )
    .bind(calendar)
    .fetch_all(tx.connection())
    .await?;
    let mut entries = Vec::new();
    for (id, revision, SqlJson(payload)) in rows {
        let start = payload["start"].as_str().unwrap_or("");
        if payload["_trashed"] == true {
            entries.push(Entry {
                id: id.to_string(),
                name: name(&payload["title"], start),
                stamp: format!("{revision}{payload}"),
            });
            continue;
        }
        for (key, value) in payload["_exceptions"].as_object().into_iter().flatten() {
            if value["cancelled"] == true && value["purged"] != true {
                let event = &value["event"];
                entries.push(Entry {
                    id: format!("{id}/{key}"),
                    name: name(
                        event.get("title").unwrap_or(&payload["title"]),
                        event["start"].as_str().unwrap_or(key),
                    ),
                    stamp: format!("{revision}{value}"),
                });
            }
        }
    }
    if !wanted.all {
        let named: HashSet<&String> = wanted.ids.iter().collect();
        entries.retain(|entry| named.contains(&entry.id));
    }
    if hers {
        return Ok(Found {
            goes: 0,
            items: entries,
            stays: vec![],
        });
    }
    Ok(Found {
        goes: 0,
        items: vec![],
        stays: entries
            .into_iter()
            .map(|entry| Stays {
                id: entry.id,
                name: entry.name,
                reason: NOT_HERS,
            })
            .collect(),
    })
}

/// What an emptied event still says: when it was, and that it lies in the bin.
fn emptied(payload: &Value, id: Uuid) -> Result<Value, ApiError> {
    let bare = json!({"title":"—","start":payload["start"],"end":payload["end"],"timezone":payload["timezone"]});
    let mut bare = Event::from_payload(&bare, id, 1)?.payload()?.2;
    bare["_trashed"] = json!(true);
    Ok(bare)
}

async fn payload_of(tx: &mut RequestTransaction, id: Uuid) -> Result<Option<Value>, ApiError> {
    let payload: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT payload FROM inbox_calendar_events WHERE id=$1 AND purged IS NULL FOR UPDATE",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    Ok(payload.map(|p| p.0))
}

async fn write(
    tx: &mut RequestTransaction,
    id: Uuid,
    payload: Value,
    purged: bool,
) -> Result<(), ApiError> {
    // The revision stays: a cancellation that waits to be sent is bound to it.
    sqlx::query("UPDATE inbox_calendar_events SET payload=$2,purged=CASE WHEN $3 THEN now() END,updated=now() WHERE id=$1")
        .bind(id)
        .bind(SqlJson(payload))
        .bind(purged)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// The series this one was split off from keep the last change to take back, with the later times as they were; one
/// that went on in the new row from its first time keeps all of it. The first loses its way back, the second its content.
async fn forget_before(
    tx: &mut RequestTransaction,
    mut parent: Option<Uuid>,
    whole: &mut Vec<Uuid>,
) -> Result<(), ApiError> {
    let mut seen = HashSet::new();
    while let Some(id) = parent.filter(|id| seen.insert(*id)) {
        let Some(mut payload) = payload_of(tx, id).await? else {
            break;
        };
        parent = crate::drive_edit::id(&payload, "_series_parent")?;
        if payload["_closed"] == true {
            let bare = emptied(&payload, id)?;
            write(tx, id, bare, true).await?;
            whole.push(id);
        } else if let Some(map) = payload.as_object_mut() {
            map.remove("_change");
            map.remove("_undo");
            write(tx, id, payload, false).await?;
        }
    }
    Ok(())
}

pub async fn remove(
    tx: &mut RequestTransaction,
    _kind: &str,
    found: &Found,
) -> Result<(), ApiError> {
    let mut rows: BTreeMap<Uuid, Vec<&str>> = BTreeMap::new();
    for entry in &found.items {
        let (id, key) = entry.id.split_once('/').unwrap_or((&entry.id, ""));
        let keys = rows.entry(id.parse().map_err(|_| invalid())?).or_default();
        if !key.is_empty() {
            keys.push(key);
        }
    }
    let first = *rows.keys().next().ok_or_else(invalid)?;
    let calendar: Uuid =
        sqlx::query_scalar("SELECT calendar_id FROM inbox_calendar_events WHERE id=$1")
            .bind(first)
            .fetch_one(tx.connection())
            .await?;
    let people: Vec<Uuid> = sqlx::query_scalar(
        "SELECT owner_id FROM inbox_calendars WHERE id=$1
         UNION SELECT recipient_id FROM inbox_calendar_members WHERE calendar_id=$1 AND state='accepted'",
    )
    .bind(calendar)
    .fetch_all(tx.connection())
    .await?;
    let mut whole = Vec::new();
    let mut times = Vec::new();
    for (id, keys) in rows {
        // Already emptied as the series another one of this set was split off from.
        let Some(mut payload) = payload_of(tx, id).await? else {
            continue;
        };
        let parent = crate::drive_edit::id(&payload, "_series_parent")?;
        if keys.is_empty() {
            let bare = emptied(&payload, id)?;
            write(tx, id, bare, true).await?;
            whole.push(id);
        } else {
            let map: &mut Map<String, Value> = payload.as_object_mut().ok_or_else(invalid)?;
            map.remove("_change");
            map.remove("_undo");
            for key in keys {
                let one = &mut payload["_exceptions"][key];
                *one = json!({"sequence":one["sequence"],"cancelled":true,"purged":true});
                forget_notices(tx, &people, &[id], Some(key)).await?;
                times.push((id, key.to_owned()));
            }
            write(tx, id, payload, false).await?;
        }
        forget_before(tx, parent, &mut whole).await?;
    }
    crate::events::account(tx, "calendar.changed", json!({"id":calendar})).await?;
    forget_notices(tx, &people, &whole, None).await?;
    // A single time has no id of its own in the receipts, only its key beside that of the living series.
    let who = receipts::Who::calendar(people);
    receipts::blank_times(tx, &who, &times).await?;
    receipts::blank_shared(tx, &who, &whole).await
}
