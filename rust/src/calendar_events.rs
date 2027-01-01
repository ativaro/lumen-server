//! Local event writes retain revision receipts, private origins and recurrence exceptions.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    calendar_shared::{self as shared, Access},
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode},
};
use jiff::{
    Timestamp,
    civil::{Date, DateTime},
    tz::{AmbiguousOffset, Offset, TimeZone},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Clone, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub(crate) struct Recurrence {
    interval: i64,
    weekdays: Vec<i64>,
    count: Option<i64>,
    until: Option<String>,
}
impl Default for Recurrence {
    fn default() -> Self {
        Self {
            interval: 1,
            weekdays: vec![],
            count: None,
            until: None,
        }
    }
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Event {
    pub id: Uuid,
    #[serde(default = "one")]
    pub revision: i32,
    title: String,
    start: Value,
    end: Value,
    #[serde(default)]
    description: String,
    #[serde(default)]
    location: String,
    pub source_id: Option<Uuid>,
    #[serde(default = "none")]
    repeat: String,
    #[serde(default)]
    recurrence: Recurrence,
    #[serde(default = "utc")]
    timezone: String,
    #[serde(default)]
    pub reminder_minutes: i64,
    #[serde(default)]
    attendees: Vec<String>,
    #[serde(default, skip_serializing)]
    local_time: bool,
}
fn one() -> i32 {
    1
}
fn none() -> String {
    "none".into()
}
fn utc() -> String {
    "UTC".into()
}

struct Moment {
    stamp: Timestamp,
    day: Date,
    all_day: bool,
    json: Value,
}

pub fn json_time(stamp: Timestamp, offset: Offset) -> String {
    let value = crate::calendar_recurrence::iso(stamp, offset);
    value
        .strip_suffix("+00:00")
        .map_or_else(|| value.clone(), |base| format!("{base}Z"))
}
fn moment(value: &Value, zone: &TimeZone, local: bool) -> Result<Moment, ApiError> {
    let input = crate::note_capture::local_time(value)?;
    let day = Date::new(
        input.date.year as i16,
        input.date.month as i8,
        input.date.day as i8,
    )
    .map_err(|_| invalid())?;
    let dt: DateTime = day.at(
        input.time.hour as i8,
        input.time.minute as i8,
        input.time.second as i8,
        input.time.microsecond as i32 * 1000,
    );
    let all_day = value.as_str().is_some_and(|s| s.len() == 10);
    let (stamp, offset) = if all_day {
        (
            Offset::UTC.to_timestamp(dt).map_err(|_| invalid())?,
            Offset::UTC,
        )
    } else if let Some(offset) = input.time.tz_offset {
        let offset = Offset::from_seconds(offset).map_err(|_| invalid())?;
        (offset.to_timestamp(dt).map_err(|_| invalid())?, offset)
    } else if local {
        let ambiguous = zone.to_ambiguous_timestamp(dt);
        if matches!(ambiguous.offset(), AmbiguousOffset::Gap { .. }) {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Diese lokale Uhrzeit existiert wegen der Zeitumstellung nicht.",
            ));
        }
        let stamp = ambiguous.earlier().map_err(|_| invalid())?;
        (stamp, zone.to_offset(stamp))
    } else {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Zeitzone erforderlich.",
        ));
    };
    Ok(Moment {
        stamp,
        day,
        all_day,
        json: if all_day {
            json!(day.to_string())
        } else {
            json!(json_time(stamp, offset))
        },
    })
}

impl Event {
    pub fn from_payload(payload: &Value, id: Uuid, revision: i32) -> Result<Self, ApiError> {
        let mut value = payload
            .as_object()
            .ok_or_else(invalid)?
            .iter()
            .filter(|(key, _)| !key.starts_with('_'))
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect::<serde_json::Map<_, _>>();
        value.insert("id".into(), json!(id));
        value.insert("revision".into(), json!(revision));
        serde_json::from_value(value.into()).map_err(|_| invalid())
    }
    pub fn normalized(self) -> Result<Self, ApiError> {
        let (id, revision, payload, _, _) = self.payload()?;
        Self::from_payload(&payload, id, revision)
    }
    pub fn payload(self) -> Result<(Uuid, i32, Value, String, String), ApiError> {
        self.payload_with_title_limit(200)
    }
    pub(crate) fn payload_with_title_limit(
        mut self,
        title_limit: usize,
    ) -> Result<(Uuid, i32, Value, String, String), ApiError> {
        if self.revision < 1
            || self.title.chars().count() > title_limit
            || self.title.trim().is_empty()
            || self.description.chars().count() > 12000
            || self.location.chars().count() > 500
            || [&self.title, &self.description, &self.location]
                .iter()
                .any(|s| s.contains('\0'))
            || self.timezone.chars().count() > 100
            || !(0..=43200).contains(&self.reminder_minutes)
            || self.attendees.len() > 100
            || !matches!(
                self.repeat.as_str(),
                "none" | "daily" | "weekly" | "monthly" | "yearly"
            )
        {
            return Err(invalid());
        }
        let zone = TimeZone::get(&self.timezone).map_err(|_| invalid())?;
        let start = moment(&self.start, &zone, self.local_time)?;
        let end = moment(&self.end, &zone, self.local_time)?;
        if start.all_day != end.all_day || end.stamp <= start.stamp {
            return Err(invalid());
        }
        for value in &self.attendees {
            crate::inbox_identity::address(value)?;
        }
        let repeat = self.repeat != "none";
        if repeat
            && (start.day.year() < 1900
                || start.stamp.duration_until(end.stamp)
                    > jiff::SignedDuration::from_secs(366 * 86400))
        {
            return Err(invalid());
        }
        let rule = &self.recurrence;
        let weekdays = rule
            .weekdays
            .iter()
            .copied()
            .collect::<std::collections::HashSet<_>>();
        if !(1..=366).contains(&rule.interval)
            || rule.count.is_some_and(|n| !(1..=10000).contains(&n))
            || rule.count.is_some() && rule.until.is_some()
            || weekdays.len() != rule.weekdays.len()
            || rule.weekdays.len() > 7
            || rule.weekdays.iter().any(|d| !(0..=6).contains(d))
            || !rule.weekdays.is_empty() && self.repeat != "weekly"
            || !repeat
                && (rule.interval != 1
                    || rule.count.is_some()
                    || rule.until.is_some()
                    || !rule.weekdays.is_empty())
        {
            return Err(invalid());
        }
        if let Some(until) = &rule.until {
            let until = until.parse::<Date>().map_err(|_| invalid())?;
            if until.year() < 1
                || until
                    < if start.all_day {
                        start.day
                    } else {
                        zone.to_datetime(start.stamp).date()
                    }
            {
                return Err(invalid());
            }
        }
        self.title = self.title.trim().to_owned();
        self.start = start.json;
        self.end = end.json;
        let mut payload = serde_json::to_value(&self).map_err(|_| invalid())?;
        let object = payload.as_object_mut().ok_or_else(invalid)?;
        object.remove("id");
        object.remove("revision");
        Ok((
            self.id,
            self.revision,
            payload,
            start.stamp.to_string(),
            end.stamp.to_string(),
        ))
    }
}

const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Termin inzwischen geändert. Bitte neu laden.",
);
const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Termin nicht gefunden.");
pub async fn row(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
) -> Result<Option<Value>, ApiError> {
    crate::chat_meeting_dates::chat_first(tx, id).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(e) FROM inbox_calendar_events e WHERE id=$1 AND calendar_id=$2 FOR UPDATE",
    )
    .bind(id)
    .bind(calendar)
    .fetch_optional(tx.connection())
    .await?;
    Ok(row.map(crate::drive::public_row))
}
pub fn public(row: &Value, actor: Uuid) -> Result<Value, ApiError> {
    crate::calendar_read::public(row, &row["payload"], actor)
}
pub async fn save(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    event: Event,
    update: bool,
) -> Result<Value, ApiError> {
    let (id, revision, mut payload, start, end) = event.payload()?;
    shared::guard(tx, calendar, Access::Write, false).await?;
    // A link that stays may lead to a mail since deleted or moved: only one named anew must be there.
    if let Some(source) = payload["source_id"].as_str()
        && !sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT 1 FROM inbox_calendar_events WHERE calendar_id=$1 AND id=$2 AND payload->>'source_id'=$3)")
            .bind(calendar)
            .bind(id)
            .bind(source)
            .fetch_one(tx.connection())
            .await?
    {
        crate::inbox_messages::reference(tx, source.parse().map_err(|_| invalid())?, false).await?;
    }
    if update {
        let previous = row(tx, calendar, id).await?;
        if let Some(old) = &previous {
            if old["payload"]["_trashed"] == true {
                return Err(MISSING);
            }
            if old["creator_id"] != tx.session.id.to_string() {
                if !payload["source_id"].is_null() {
                    return Err(ApiError(
                        StatusCode::FORBIDDEN,
                        "Die private Originalquelle bleibt beim Ersteller des Termins.",
                    ));
                }
                payload["source_id"] = old["payload"]["source_id"].clone();
            }
            for (key, value) in old["payload"].as_object().ok_or_else(invalid)? {
                if key.starts_with('_') {
                    payload[key] = value.clone();
                }
            }
            if old["payload"]["_exceptions"]
                .as_object()
                .is_some_and(|v| !v.is_empty())
                && ["start", "end", "repeat", "recurrence", "timezone"]
                    .iter()
                    .any(|k| payload[*k] != old["payload"][*k])
            {
                payload["_exceptions"] =
                    crate::calendar_recurrence::remap(&payload, &old["payload"]["_exceptions"])?;
            }
            if old["revision"].as_i64() == Some(i64::from(revision) + 1)
                && old["payload"] == payload
            {
                return public(old, tx.session.id);
            }
        }
        let updated: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE inbox_calendar_events SET payload=$3,starts_at=$4::text::timestamptz,ends_at=$5::text::timestamptz,revision=revision+1,updated=now() WHERE calendar_id=$1 AND id=$2 AND revision=$6 RETURNING to_jsonb(inbox_calendar_events)")
            .bind(calendar).bind(id).bind(SqlJson(payload)).bind(start).bind(end).bind(revision).fetch_optional(tx.connection()).await?;
        let saved = crate::drive::public_row(updated.ok_or(CHANGED)?);
        let mut value = public(&saved, tx.session.id)?;
        if let Some(old) = previous
            && crate::chat_meeting_dates::follow(tx, &old, &saved).await?
        {
            value["meeting_moved"] = json!(true);
        }
        crate::events::account(tx, "calendar.changed", json!({"id":calendar})).await?;
        Ok(value)
    } else {
        let created: Option<SqlJson<Value>> = sqlx::query_scalar("INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at) VALUES($1,$2,lumen_uid(),$3,$4::text::timestamptz,$5::text::timestamptz) ON CONFLICT DO NOTHING RETURNING to_jsonb(inbox_calendar_events)")
            .bind(id).bind(calendar).bind(SqlJson(&payload)).bind(start).bind(end).fetch_optional(tx.connection()).await?;
        if let Some(created) = created {
            crate::events::account(tx, "calendar.changed", json!({"id":calendar})).await?;
            return public(&crate::drive::public_row(created), tx.session.id);
        }
        let old = row(tx, calendar, id).await?.ok_or(CHANGED)?;
        if old["creator_id"] != tx.session.id.to_string() || old["payload"] != payload {
            return Err(CHANGED);
        }
        public(&old, tx.session.id)
    }
}

pub async fn create(
    State(db): State<Database>,
    Path(calendar): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Event>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    let value = save(&mut tx, calendar, body, false).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub async fn edit(
    State(db): State<Database>,
    Path((calendar, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    Json(body): Json<Event>,
) -> Result<Json<Value>, ApiError> {
    if body.id != id {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Die Terminkennung stimmt nicht überein.",
        ));
    }
    let mut tx = shared::begin(&db, &headers, &Method::PUT).await?;
    let value = save(&mut tx, calendar, body, true).await?;
    tx.commit().await?;
    Ok(Json(value))
}
pub async fn detail(
    State(db): State<Database>,
    Path((calendar, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::GET).await?;
    shared::guard(&mut tx, calendar, Access::Read, false).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(e) FROM inbox_calendar_events e WHERE id=$1 AND calendar_id=$2",
    )
    .bind(id)
    .bind(calendar)
    .fetch_optional(tx.connection())
    .await?;
    let row = crate::drive::public_row(row.ok_or(MISSING)?);
    if row["payload"]["_trashed"] == true {
        return Err(MISSING);
    }
    let value = public(&row, tx.session.id)?;
    tx.commit().await?;
    Ok(Json(value))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Revision {
    revision: i32,
}
async fn trash_change(
    db: Database,
    calendar: Uuid,
    id: Uuid,
    headers: HeaderMap,
    revision: i32,
    restore: bool,
) -> Result<Json<Value>, ApiError> {
    let method = if restore {
        &Method::POST
    } else {
        &Method::DELETE
    };
    let mut tx = shared::begin(&db, &headers, method).await?;
    let value = move_to_bin(&mut tx, calendar, id, revision, restore).await?;
    tx.commit().await?;
    Ok(Json(value))
}
/// Into the calendar's bin or out of it, for the app and for a cancellation she allows.
pub async fn move_to_bin(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
    revision: i32,
    restore: bool,
) -> Result<Value, ApiError> {
    if revision < 1 {
        return Err(invalid());
    }
    shared::guard(tx, calendar, Access::Write, false).await?;
    let mut row = row(tx, calendar, id).await?.ok_or(CHANGED)?;
    let marker = if restore {
        "_restored_from"
    } else {
        "_trashed_from"
    };
    // Deleted for good: it lies in the bin for ever.
    if !row["purged"].is_null() {
        return Err(CHANGED);
    }
    let previous = row["payload"][marker] == revision
        && row["revision"].as_i64() == Some(i64::from(revision) + 1);
    let trashed = row["payload"]["_trashed"] == true;
    if previous && trashed != restore {
        return public(&row, tx.session.id);
    }
    if row["revision"] != revision || trashed != restore {
        return Err(CHANGED);
    }
    let payload = row["payload"].as_object_mut().ok_or_else(invalid)?;
    if restore {
        payload.remove("_trashed");
        payload.remove("_trashed_from");
    } else {
        payload.insert("_trashed".into(), json!(true));
    }
    payload.insert(marker.into(), json!(revision));
    let saved: SqlJson<Value> = sqlx::query_scalar("UPDATE inbox_calendar_events SET payload=$2,revision=revision+1,updated=now() WHERE id=$1 RETURNING to_jsonb(inbox_calendar_events)")
        .bind(id).bind(SqlJson(&row["payload"])).fetch_one(tx.connection()).await?;
    let result = public(&crate::drive::public_row(saved), tx.session.id)?;
    crate::events::account(tx, "calendar.changed", json!({"id":calendar})).await?;
    Ok(result)
}
pub async fn remove(
    State(db): State<Database>,
    Path((calendar, id)): Path<(Uuid, Uuid)>,
    Query(body): Query<Revision>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    trash_change(db, calendar, id, headers, body.revision, false).await
}
pub async fn restore(
    State(db): State<Database>,
    Path((calendar, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    Json(body): Json<Revision>,
) -> Result<Json<Value>, ApiError> {
    trash_change(db, calendar, id, headers, body.revision, true).await
}
#[derive(Deserialize)]
pub struct Page {
    after: Option<Uuid>,
}
pub async fn bin(
    State(db): State<Database>,
    Path(calendar): Path<Uuid>,
    Query(page): Query<Page>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::GET).await?;
    shared::guard(&mut tx, calendar, Access::Write, false).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(e) FROM inbox_calendar_events e WHERE calendar_id=$1 AND purged IS NULL AND (payload->>'_trashed'='true' OR EXISTS(SELECT 1 FROM jsonb_each(coalesce(payload->'_exceptions','{}'::jsonb)) x WHERE x.value->>'cancelled'='true' AND x.value->>'purged' IS NULL)) AND ($2::uuid IS NULL OR id>$2) ORDER BY id LIMIT 21")
        .bind(calendar).bind(page.after).fetch_all(tx.connection()).await?;
    let mut items = Vec::new();
    for row in rows.iter().take(20) {
        let row = crate::drive::public_row(row.clone());
        if row["payload"]["_trashed"] == true {
            items.push(public(&row, tx.session.id)?);
        } else if let Some(exceptions) = row["payload"]["_exceptions"].as_object() {
            let mut entries = exceptions.iter().collect::<Vec<_>>();
            entries.sort_by(|(a, _), (b, _)| a.len().cmp(&b.len()).then_with(|| a.cmp(b)));
            for (key, value) in entries {
                if value["cancelled"] == true && value["purged"] != true {
                    let event = &value["event"];
                    items.push(json!({"id":row["id"],"calendar_id":calendar,"revision":row["revision"],"occurrence_key":key,"title":event.get("title").unwrap_or(&row["payload"]["title"]),"start":event.get("start").unwrap_or(&json!(key)),"end":event["end"],"repeat":"none"}));
                }
            }
        }
    }
    let next = if rows.len() > 20 {
        rows[19].0["id"].clone()
    } else {
        Value::Null
    };
    tx.commit().await?;
    Ok(Json(json!({"items":items,"next":next})))
}
