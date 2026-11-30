//! Calendar reads share one authorization fence with source observations.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    calendar_recurrence,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode},
};
use jiff::{civil::Date, tz::TimeZone};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) async fn guard(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    crate::calendar_shared::guard(tx, id, crate::calendar_shared::Access::Read, false).await?;
    Ok(())
}

pub(crate) async fn detail_guard(
    db: &Database,
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
    occurrence: Option<&str>,
) -> Result<(), ApiError> {
    detail_value(db, tx, calendar, id, occurrence).await?;
    Ok(())
}

fn detail_window(day: Date) -> Result<(Date, Date), ApiError> {
    let start = day
        .checked_sub(jiff::Span::new().days(1))
        .map_err(|_| invalid())?;
    let end = day
        .checked_add(jiff::Span::new().days(2))
        .map_err(|_| invalid())?;
    if start.year() < 1 || end.year() > 9999 {
        return Err(invalid());
    }
    Ok((start, end))
}

fn missing() -> ApiError {
    ApiError(
        StatusCode::NOT_FOUND,
        "Dieses Vorkommen ist nicht mehr verfügbar.",
    )
}

/// The day of an occurrence in a connected calendar; `None` for an event Lumen keeps itself.
pub(crate) async fn external_day(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
) -> Result<Option<Date>, ApiError> {
    let external: Option<String> = sqlx::query_scalar(
        "SELECT day::text FROM calendar_external_refs WHERE id=$1 AND collection_id=$2",
    )
    .bind(id)
    .bind(calendar)
    .fetch_optional(tx.connection())
    .await?;
    external
        .map(|day| day.parse::<Date>().map_err(|_| invalid()))
        .transpose()
}

/// The days around an occurrence as the connected calendar's server tells them now; it is
/// asked as `actor`, in the reader's own transactions.
pub(crate) async fn external_page(
    db: &Database,
    actor: Uuid,
    calendar: Uuid,
    day: Date,
) -> Result<Value, ApiError> {
    let (start, end) = detail_window(day)?;
    crate::calendar_view::read(
        db,
        crate::mail_folders::Principal::Observation(actor, None),
        calendar,
        crate::calendar_view::Window {
            start: start.to_string(),
            end: end.to_string(),
            after: None,
            timezone: "UTC".into(),
            fresh: Some("true".into()),
        },
    )
    .await
}

/// The occurrence in a page of its connected calendar, for a caller who may still read it.
pub(crate) async fn external_value(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
    occurrence: Option<&str>,
    page: &Value,
) -> Result<Value, ApiError> {
    // The native reader updates its own reference cache; hold authority after that write.
    crate::calendar_view::collection(tx, calendar)
        .await?
        .ok_or_else(missing)?;
    page["items"]
        .as_array()
        .and_then(|rows| {
            rows.iter()
                .find(|row| {
                    row["id"] == json!(id)
                        && occurrence.is_none_or(|key| {
                            row.get("occurrence_key").unwrap_or(&row["start"]) == key
                        })
                })
                .cloned()
        })
        .ok_or_else(missing)
}

pub(crate) async fn detail_value(
    db: &Database,
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
    occurrence: Option<&str>,
) -> Result<Value, ApiError> {
    if let Some(day) = external_day(tx, calendar, id).await? {
        let page = external_page(db, tx.session.id, calendar, day).await?;
        return external_value(tx, calendar, id, occurrence, &page).await;
    }
    local_value(tx, calendar, id, occurrence).await
}

/// An event Lumen keeps itself, or one occurrence of its series.
pub(crate) async fn local_value(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
    occurrence: Option<&str>,
) -> Result<Value, ApiError> {
    use jiff::{Timestamp, tz::Offset};
    guard(tx, calendar).await?;
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(e) FROM inbox_calendar_events e WHERE id=$1 AND calendar_id=$2 AND NOT coalesce((payload->>'_trashed')::boolean,false) FOR SHARE")
        .bind(id).bind(calendar).fetch_optional(tx.connection()).await?;
    let row = crate::drive::public_row(row.ok_or_else(missing)?);
    let Some(key) = occurrence else {
        return public(&row, &row["payload"], tx.session.id);
    };
    let (key, mut day) = if key.len() == 10 {
        let date = key.parse::<Date>().map_err(|_| invalid())?;
        (date.to_string(), date)
    } else {
        let stamp = key.parse::<Timestamp>().map_err(|_| invalid())?;
        (
            calendar_recurrence::iso(stamp, Offset::UTC),
            TimeZone::UTC.to_datetime(stamp).date(),
        )
    };
    if let Some(start) = row["payload"]["_exceptions"][&key]["event"]["start"].as_str() {
        day = start
            .get(..10)
            .ok_or_else(invalid)?
            .parse()
            .map_err(|_| invalid())?;
    }
    let (start, end) = detail_window(day)?;
    let zone = TimeZone::get(row["payload"]["timezone"].as_str().unwrap_or("UTC"))
        .map_err(|_| invalid())?;
    occurrences(&row, tx.session.id, start, end, &zone)?
        .into_iter()
        .find(|item| item.get("occurrence_key").unwrap_or(&item["start"]) == &key)
        .ok_or_else(missing)
}

#[derive(Default, Deserialize)]
pub(crate) struct DetailQuery {
    occurrence: Option<String>,
}

pub(crate) async fn detail(
    State(db): State<Database>,
    Path((calendar, id)): Path<(Uuid, Uuid)>,
    Query(query): Query<DetailQuery>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    if query
        .occurrence
        .as_ref()
        .is_some_and(|s| s.chars().count() > 100)
    {
        return Err(invalid());
    }
    let mut tx = crate::calendar_shared::begin(&db, &headers, &Method::GET).await?;
    let value = detail_value(&db, &mut tx, calendar, id, query.occurrence.as_deref()).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn calendars(
    tx: &mut RequestTransaction,
    include_archived: bool,
) -> Result<Vec<Value>, ApiError> {
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',c.id,'owner_id',c.owner_id,'title',c.title,'revision',c.revision,'archived',c.archived,'created',c.created,'updated',c.updated,'role',CASE WHEN c.owner_id=lumen_uid() THEN 'owner' ELSE lumen_calendar_role(c.id) END,'grant_id',m.id,'invited_role',m.role) FROM inbox_calendars c LEFT JOIN inbox_calendar_members m ON m.calendar_id=c.id AND m.recipient_id=lumen_uid() WHERE NOT c.archived OR ($1 AND c.owner_id=lumen_uid()) ORDER BY c.created,c.id").bind(include_archived).fetch_all(tx.connection()).await?;
    let ids = rows
        .iter()
        .map(|row| {
            row.0["owner_id"]
                .as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
                .ok_or_else(invalid)
        })
        .collect::<Result<Vec<_>, _>>()?;
    // Lookup names only for owners of calendars already admitted by the current RLS scope.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let names: std::collections::HashMap<Uuid, String> =
        sqlx::query_as("SELECT id,name FROM users WHERE id=ANY($1)")
            .bind(&ids)
            .fetch_all(tx.connection())
            .await?
            .into_iter()
            .collect();
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(rows
        .into_iter()
        .zip(ids)
        .map(|(row, id)| {
            let mut row = crate::drive::public_row(row);
            row["owner_name"] = json!(names.get(&id).map(String::as_str).unwrap_or(""));
            row
        })
        .collect())
}

#[derive(Default, Deserialize)]
pub(crate) struct CalendarList {
    #[serde(default)]
    pub(crate) include_archived: Option<String>,
}

pub(crate) async fn list(
    State(db): State<Database>,
    Query(input): Query<CalendarList>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("inbox"))
        .await?;
    let include_archived = match input.include_archived {
        Some(value) => crate::drive_edit::boolean(
            &json!({"include_archived":value}),
            "include_archived",
            None,
        )?,
        None => false,
    };
    let values = calendars(&mut tx, include_archived).await?;
    tx.commit().await?;
    Ok(Json(json!(values)))
}

pub(crate) fn public(row: &Value, payload: &Value, actor: Uuid) -> Result<Value, ApiError> {
    let mut result = payload
        .as_object()
        .ok_or_else(invalid)?
        .iter()
        .filter(|(k, _)| !k.starts_with('_'))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect::<serde_json::Map<_, _>>();
    let creator = row["creator_id"] == json!(actor);
    result.insert("can_invite".into(), json!(creator));
    if !creator {
        result.remove("source_id");
    }
    if let Some(responses) = payload["_responses"].as_object().filter(|r| !r.is_empty()) {
        let mut entries = responses.iter().collect::<Vec<_>>();
        entries.sort_by(|(a, _), (b, _)| a.len().cmp(&b.len()).then_with(|| a.cmp(b)));
        result.insert(
            "responses".into(),
            json!(
                entries
                    .into_iter()
                    .map(
                        |(email, value)| json!({"email":email,"status":value["response"]["status"]})
                    )
                    .collect::<Vec<_>>()
            ),
        );
    }
    if payload["_invitation"]
        .as_object()
        .is_some_and(|v| !v.is_empty())
    {
        result.insert(
            "invitation".into(),
            ["uid", "organizer", "sequence", "method"]
                .into_iter()
                .map(|k| (k.into(), payload["_invitation"][k].clone()))
                .collect::<serde_json::Map<_, _>>()
                .into(),
        );
    }
    if payload["_series_parent"]
        .as_str()
        .is_some_and(|v| !v.is_empty())
    {
        result.insert("series_parent".into(), payload["_series_parent"].clone());
    }
    for key in ["id", "calendar_id", "revision", "created", "updated"] {
        result.insert(key.into(), row[key].clone());
    }
    if payload["_trashed"] == true {
        result.insert("trashed".into(), json!(true));
    }
    if payload["_closed"] == true {
        result.insert("series_closed".into(), json!(true));
    }
    Ok(result.into())
}

pub(crate) fn occurrences(
    row: &Value,
    actor: Uuid,
    start: Date,
    end: Date,
    zone: &TimeZone,
) -> Result<Vec<Value>, ApiError> {
    let spec = &row["payload"];
    let event = public(row, spec, actor)?;
    let mut result = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let mut push = |payload: &Value,
                    instance: Value,
                    exception: Option<(&str, &Value)>|
     -> Result<(), ApiError> {
        let mut value = public(row, payload, actor)?;
        value
            .as_object_mut()
            .ok_or_else(invalid)?
            .extend(instance.as_object().ok_or_else(invalid)?.clone());
        if spec["repeat"].as_str().unwrap_or("none") != "none" {
            value["series_start"] = event["start"].clone();
            value["series_end"] = event["end"].clone();
        }
        value["is_exception"] = json!(exception.is_some());
        if let Some((key, change)) = exception {
            let seq = change["sequence"].as_i64().ok_or_else(invalid)?;
            value["occurrence_key"] = json!(key);
            value["series_sequence"] = json!(seq);
            value["series_remaining"] = json!(
                spec["recurrence"]["count"]
                    .as_i64()
                    .map(|count| count - seq + 1)
            );
            value["repeat"] = spec["repeat"].clone();
            value["recurrence"] = spec["recurrence"].clone();
        }
        result.push(value);
        if result.len() > 1000 {
            return Err(too_large());
        }
        Ok(())
    };
    for instance in calendar_recurrence::expanded(spec, start, end, zone)? {
        let key = instance["occurrence_key"]
            .as_str()
            .ok_or_else(invalid)?
            .to_owned();
        seen.insert(key.clone());
        if let Some(change) = spec["_exceptions"].get(&key) {
            if change["cancelled"] != true {
                for replacement in
                    calendar_recurrence::expanded(&change["event"], start, end, zone)?
                {
                    push(&change["event"], replacement, Some((&key, change)))?;
                }
            }
        } else {
            push(spec, instance, None)?;
        }
    }
    // An exception moved into this window need not have its original date inside the window.
    if let Some(exceptions) = spec["_exceptions"].as_object() {
        for (key, change) in exceptions {
            if !seen.contains(key) && change["cancelled"] != true {
                for replacement in
                    calendar_recurrence::expanded(&change["event"], start, end, zone)?
                {
                    push(&change["event"], replacement, Some((key, change)))?;
                }
            }
        }
    }
    result.sort_by(|a, b| a["start"].as_str().cmp(&b["start"].as_str()));
    Ok(result)
}

fn too_large() -> ApiError {
    ApiError(
        StatusCode::PAYLOAD_TOO_LARGE,
        "Diese Serie enthält zu viel Inhalt. Bitte einen kürzeren Zeitraum wählen.",
    )
}

pub(crate) async fn read(
    tx: &mut RequestTransaction,
    id: Uuid,
    start: Date,
    end: Date,
    after: Option<Uuid>,
    zone: &TimeZone,
) -> Result<Value, ApiError> {
    let (lower, upper) = calendar_recurrence::window(start, end, zone)?;
    guard(tx, id).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'calendar_id',calendar_id,'creator_id',creator_id,'revision',revision,'created',created,'updated',updated,'payload',payload) FROM inbox_calendar_events WHERE calendar_id=$1 AND ((starts_at<$2::text::timestamptz AND (ends_at>$3::text::timestamptz OR payload->>'repeat' IN ('daily','weekly','monthly','yearly'))) OR COALESCE(payload->'_exceptions','{}'::jsonb)<>'{}'::jsonb) AND NOT coalesce((payload->>'_trashed')::boolean,false) AND NOT coalesce((payload->>'_closed')::boolean,false) AND ($4::uuid IS NULL OR id>$4) ORDER BY id LIMIT 201")
        .bind(id).bind(upper.to_string()).bind(lower.to_string()).bind(after).fetch_all(tx.connection()).await?;
    let mut items = Vec::new();
    let mut size = 0;
    let mut last = None;
    for row in rows.iter().take(200) {
        let row = crate::drive::public_row(row.clone());
        let instances = match occurrences(&row, tx.session.id, start, end, zone) {
            Err(e) if e.0 == StatusCode::PAYLOAD_TOO_LARGE && last.is_some() => {
                return Ok(json!({"items":items,"next":last}));
            }
            other => other?,
        };
        let added = crate::file_upload::python_json(&json!(instances))
            .chars()
            .map(|c| if c.is_ascii() { 1 } else { c.len_utf16() * 6 })
            .sum::<usize>();
        if items.len() + instances.len() > 1000 || size + added > 4 * 1024 * 1024 {
            if last.is_none() {
                return Err(too_large());
            }
            return Ok(json!({"items":items,"next":last}));
        }
        size += added;
        items.extend(instances);
        last = row["id"].as_str().map(str::to_owned);
    }
    Ok(json!({"items":items,"next":if rows.len()>200{last}else{None}}))
}

pub(crate) async fn capture(
    tx: &mut RequestTransaction,
    selection: &Value,
) -> Result<(Value, Value), ApiError> {
    let id = selection["calendar_id"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let start = selection["start"]
        .as_str()
        .and_then(|s| s.parse::<Date>().ok())
        .ok_or_else(invalid)?;
    let end = selection["end"]
        .as_str()
        .and_then(|s| s.parse::<Date>().ok())
        .ok_or_else(invalid)?;
    let page = read(tx, id, start, end, None, &TimeZone::UTC).await?;
    if !page["next"].is_null() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Kalenderzeitraum enthält zu viele Termine. Bitte die Auswahl verkleinern.",
        ));
    }
    let mut entries = page["items"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .map(|item| {
            let mut entry = ["id", "title", "start", "end", "description", "location"]
                .into_iter()
                .map(|k| (k.to_owned(), item[k].clone()))
                .collect::<serde_json::Map<_, _>>();
            let mut attendees = item["attendees"].as_array().cloned().unwrap_or_default();
            attendees.sort_by(|a, b| a.as_str().cmp(&b.as_str()));
            let mut responses = item["responses"].as_array().cloned().unwrap_or_default();
            responses.sort_by(|a, b| {
                a["email"]
                    .as_str()
                    .cmp(&b["email"].as_str())
                    .then_with(|| a["status"].as_str().cmp(&b["status"].as_str()))
            });
            entry.insert("attendees".into(), json!(attendees));
            entry.insert("responses".into(), json!(responses));
            entry.insert(
                "invitation".into(),
                ["uid", "organizer", "method"]
                    .into_iter()
                    .filter(|k| item["invitation"].get(k).is_some())
                    .map(|k| (k.to_owned(), item["invitation"][k].clone()))
                    .collect::<serde_json::Map<_, _>>()
                    .into(),
            );
            Value::Object(entry)
        })
        .collect::<Vec<_>>();
    entries.sort_by(|a, b| {
        a["id"]
            .as_str()
            .cmp(&b["id"].as_str())
            .then_with(|| a["start"].as_str().cmp(&b["start"].as_str()))
    });
    let ids = entries
        .iter()
        .filter_map(|v| v["id"].as_str())
        .collect::<std::collections::BTreeSet<_>>();
    let body = crate::file_upload::python_json(&json!(entries));
    let digest = Sha256::digest(body.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    let anchor = Uuid::new_v5(
        &Uuid::NAMESPACE_URL,
        format!("lumen:project-watch:{selection}").as_bytes(),
    );
    let revision = i64::from_str_radix(&digest[..12], 16).map_err(|_| invalid())? + 1;
    Ok((
        json!({"id":anchor,"sha256":digest,"entries":ids}),
        json!({"id":id,"kind":"calendar","anchor_id":anchor,"title":format!("Kalender: {start} – {end}"),"revision":revision,"body":body}),
    ))
}

#[derive(Deserialize)]
pub(crate) struct Window {
    start: String,
    end: String,
    after: Option<Uuid>,
    #[serde(default = "utc")]
    timezone: String,
}
fn utc() -> String {
    "UTC".into()
}
pub(crate) async fn events(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    Query(input): Query<Window>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("inbox"))
        .await?;
    if input.timezone.len() > 100 {
        return Err(invalid());
    }
    let zone = TimeZone::get(&input.timezone).map_err(|_| {
        ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Ungültige Anzeigezeitzone.",
        )
    })?;
    let value = read(
        &mut tx,
        id,
        input.start.parse().map_err(|_| invalid())?,
        input.end.parse().map_err(|_| invalid())?,
        input.after,
        &zone,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(value))
}
