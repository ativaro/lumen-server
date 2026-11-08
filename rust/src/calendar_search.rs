//! Search and availability share the permission-checked occurrence reader.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    mail_folders::Principal,
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method, Uri},
};
use jiff::{
    SignedDuration, Span, Timestamp,
    civil::{Date, Time},
    tz::{AmbiguousOffset, TimeZone},
};
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

struct Range {
    calendars: Vec<Uuid>,
    start: Date,
    end: Date,
    zone: TimeZone,
    timezone: String,
}
fn range(
    calendars: Vec<Uuid>,
    start: &str,
    end: &str,
    timezone: String,
) -> Result<Range, ApiError> {
    let start: Date = start.parse().map_err(|_| invalid())?;
    let end: Date = end.parse().map_err(|_| invalid())?;
    if calendars.is_empty()
        || calendars.len() > 50
        || calendars
            .iter()
            .collect::<std::collections::HashSet<_>>()
            .len()
            != calendars.len()
        || timezone.chars().count() > 100
        || start.year() < 1
        || end.year() > 9999
    {
        return Err(invalid());
    }
    let zone = TimeZone::get(&timezone).map_err(|_| invalid())?;
    let days = start.duration_until(end).as_secs() / 86400;
    if !(1..=366).contains(&days) {
        return Err(invalid());
    }
    Ok(Range {
        calendars,
        start,
        end,
        zone,
        timezone,
    })
}
fn utc() -> String {
    "UTC".into()
}

fn interval(event: &Value, zone: &TimeZone) -> Result<(Timestamp, Timestamp), ApiError> {
    let at = |key| {
        let value = event[key].as_str().ok_or_else(invalid)?;
        if value.len() == 10 {
            let date: Date = value.parse().map_err(|_| invalid())?;
            zone.to_ambiguous_timestamp(date.at(0, 0, 0, 0))
                .compatible()
                .map_err(|_| invalid())
        } else {
            value.parse::<Timestamp>().map_err(|_| invalid())
        }
    };
    Ok((at("start")?, at("end")?))
}
async fn collect(
    db: &Database,
    principal: Principal<'_>,
    range: &Range,
) -> Result<Vec<Value>, ApiError> {
    let mut calendars = range.calendars.clone();
    calendars.sort_unstable();
    let mut items = Vec::new();
    let mut size = 0;
    for id in calendars {
        let mut after = None;
        loop {
            let page = crate::calendar_view::read(
                db,
                principal,
                id,
                crate::calendar_view::Window {
                    start: range.start.to_string(),
                    end: range.end.to_string(),
                    after,
                    timezone: range.timezone.clone(),
                    fresh: Some("true".into()),
                },
            )
            .await?;
            let values = page["items"].as_array().ok_or_else(invalid)?;
            size +=
                crate::file_upload::python_ascii(&crate::file_upload::python_json(&page["items"]))
                    .len();
            if size > 8 * 1024 * 1024 || items.len() + values.len() > 20000 {
                return Err(ApiError(
                    axum::http::StatusCode::PAYLOAD_TOO_LARGE,
                    "Zu viele Termine für eine vollständige Prüfung. Zeitraum oder Kalenderauswahl verkleinern.",
                ));
            }
            items.extend(values.iter().cloned());
            let next = crate::drive_edit::id(&page, "next")?;
            if next.is_none() {
                break;
            }
            if after.zip(next).is_some_and(|(a, n)| n <= a) {
                return Err(ApiError(
                    axum::http::StatusCode::SERVICE_UNAVAILABLE,
                    "Kalenderliste inzwischen geändert. Bitte erneut laden.",
                ));
            }
            after = next;
        }
    }
    let mut keyed = items
        .into_iter()
        .map(|value| {
            let stamp = interval(&value, &range.zone)?.0;
            let calendar = crate::drive_edit::id(&value, "calendar_id")?.ok_or_else(invalid)?;
            let id = crate::drive_edit::id(&value, "id")?.ok_or_else(invalid)?;
            let occurrence = value
                .get("occurrence_key")
                .unwrap_or(&value["start"])
                .as_str()
                .ok_or_else(invalid)?
                .to_owned();
            Ok(((stamp, calendar, id, occurrence), value))
        })
        .collect::<Result<Vec<_>, ApiError>>()?;
    keyed.sort_by(|(a, _), (b, _)| a.cmp(b));
    Ok(keyed.into_iter().map(|(_, value)| value).collect())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Search {
    calendars: Vec<Uuid>,
    start: String,
    end: String,
    #[serde(default = "utc")]
    timezone: String,
    #[serde(default)]
    query: String,
    #[serde(default)]
    offset: usize,
}
fn attendee_text(value: &Value) -> String {
    match value {
        Value::Array(items) => format!(
            "[{}]",
            items
                .iter()
                .map(|item| {
                    let s = item.as_str().unwrap_or("");
                    if s.contains('\'') {
                        json!(s).to_string()
                    } else {
                        format!(
                            "'{}'",
                            s.replace('\\', "\\\\")
                                .replace('\n', "\\n")
                                .replace('\r', "\\r")
                                .replace('\t', "\\t")
                        )
                    }
                })
                .collect::<Vec<_>>()
                .join(", ")
        ),
        Value::String(s) => s.clone(),
        Value::Null => "None".into(),
        _ => value.to_string(),
    }
}
pub(crate) async fn search(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<Search>,
) -> Result<Json<Value>, ApiError> {
    crate::calendar_shared::begin(&db, &headers, &Method::POST, &uri)
        .await?
        .commit()
        .await?;
    search_in(&db, Principal::Inbox(&headers), body)
        .await
        .map(Json)
}
pub(crate) async fn search_in(
    db: &Database,
    principal: Principal<'_>,
    body: Search,
) -> Result<Value, ApiError> {
    if body.offset > 20000 || body.query.chars().count() > 200 {
        return Err(invalid());
    }
    let range = range(body.calendars, &body.start, &body.end, body.timezone)?;
    let query = caseless::default_case_fold_str(body.query.trim());
    let mut rows = collect(db, principal, &range).await?;
    rows.retain(|v| {
        query.is_empty()
            || caseless::default_case_fold_str(&format!(
                "{}\n{}\n{}\n{}",
                v["title"].as_str().unwrap_or(""),
                v["description"].as_str().unwrap_or(""),
                v["location"].as_str().unwrap_or(""),
                attendee_text(v.get("attendees").unwrap_or(&json!("")))
            ))
            .contains(&query)
    });
    let total = rows.len();
    let stop = body.offset + 100;
    let items = rows
        .into_iter()
        .skip(body.offset)
        .take(100)
        .collect::<Vec<_>>();
    Ok(
        json!({"items":items,"next":if total > stop { Some(stop) } else { None },"total":total,"complete":true}),
    )
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Availability {
    calendars: Vec<Uuid>,
    start: String,
    end: String,
    #[serde(default = "utc")]
    timezone: String,
    #[serde(default = "duration")]
    duration: i64,
    #[serde(default = "morning")]
    start_time: String,
    #[serde(default = "evening")]
    end_time: String,
    #[serde(default = "weekdays")]
    weekdays: Vec<i8>,
}
fn duration() -> i64 {
    30
}
fn morning() -> String {
    "09:00:00".into()
}
fn evening() -> String {
    "17:00:00".into()
}
fn weekdays() -> Vec<i8> {
    vec![0, 1, 2, 3, 4]
}

fn free_windows(
    events: &[Value],
    range: &Range,
    body: &Availability,
    start: Time,
    end: Time,
) -> Result<Vec<Value>, ApiError> {
    let mut busy = events
        .iter()
        .filter(|e| e["busy"] != false)
        .map(|e| interval(e, &range.zone))
        .collect::<Result<Vec<_>, _>>()?;
    busy.sort_unstable();
    let mut merged: Vec<(Timestamp, Timestamp)> = Vec::new();
    for (start, end) in busy {
        if let Some(last) = merged.last_mut().filter(|last| start <= last.1) {
            last.1 = last.1.max(end);
        } else {
            merged.push((start, end));
        }
    }
    let duration = SignedDuration::from_secs(body.duration * 60);
    let mut free = Vec::new();
    let mut day = range.start;
    let window = |day: Date, time: Time| {
        let at = range.zone.to_ambiguous_timestamp(day.to_datetime(time));
        if matches!(at.offset(), AmbiguousOffset::Gap { .. }) {
            return Err(ApiError(
                axum::http::StatusCode::UNPROCESSABLE_ENTITY,
                "Die gewählte Tageszeit existiert an einem Tag nicht. Zeitfenster anpassen.",
            ));
        }
        at.earlier().map_err(|_| invalid())
    };
    let format = |start: Timestamp, end: Timestamp| json!({"start":crate::calendar_recurrence::iso(start, range.zone.to_offset(start)),"end":crate::calendar_recurrence::iso(end, range.zone.to_offset(end))});
    while day < range.end {
        if body
            .weekdays
            .contains(&day.weekday().to_monday_zero_offset())
        {
            let mut cursor = window(day, start)?;
            let end = window(day, end)?;
            for &(first, last) in &merged {
                if last <= cursor || first >= end {
                    continue;
                }
                if cursor.duration_until(first) >= duration {
                    free.push(format(cursor, first.min(end)));
                }
                cursor = cursor.max(last);
                if cursor >= end {
                    break;
                }
            }
            if cursor.duration_until(end) >= duration {
                free.push(format(cursor, end));
            }
        }
        day = day
            .checked_add(Span::new().days(1))
            .map_err(|_| invalid())?;
    }
    Ok(free)
}
pub(crate) async fn availability(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
    Json(body): Json<Availability>,
) -> Result<Json<Value>, ApiError> {
    crate::calendar_shared::begin(&db, &headers, &Method::POST, &uri)
        .await?
        .commit()
        .await?;
    availability_in(&db, Principal::Inbox(&headers), body)
        .await
        .map(Json)
}
pub(crate) async fn availability_in(
    db: &Database,
    principal: Principal<'_>,
    body: Availability,
) -> Result<Value, ApiError> {
    let range = range(
        body.calendars.clone(),
        &body.start,
        &body.end,
        body.timezone.clone(),
    )?;
    let start: Time = body.start_time.parse().map_err(|_| invalid())?;
    let end: Time = body.end_time.parse().map_err(|_| invalid())?;
    if !(1..=1440).contains(&body.duration)
        || start >= end
        || range.start.duration_until(range.end).as_secs() > 31 * 86400
        || body.weekdays.is_empty()
        || body.weekdays.len() > 7
        || body.weekdays.iter().any(|d| !(0..=6).contains(d))
        || body
            .weekdays
            .iter()
            .collect::<std::collections::HashSet<_>>()
            .len()
            != body.weekdays.len()
    {
        return Err(invalid());
    }
    let rows = collect(db, principal, &range).await?;
    let free = free_windows(&rows, &range, &body, start, end)?;
    Ok(
        json!({"free":free,"checked":range.calendars,"complete":true,"as_of":Timestamp::now().to_string()}),
    )
}
