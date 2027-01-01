//! Exact occurrence edits, splits and undo stay in one authorized transaction.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    calendar_events::{self as events, Event},
    calendar_shared::{self as shared, Access},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use jiff::{
    Span, Timestamp,
    civil::Date,
    tz::{Offset, TimeZone},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Change {
    operation_id: Uuid,
    revision: i32,
    scope: String,
    occurrence: Value,
    #[serde(default = "save")]
    action: String,
    event: Option<Event>,
}
fn save() -> String {
    "save".into()
}
impl Change {
    /// One time of a series: saved as `event`, or cancelled without one.
    pub(crate) fn one(
        operation_id: Uuid,
        revision: i32,
        occurrence: &str,
        event: Option<Event>,
    ) -> Self {
        Change {
            operation_id,
            revision,
            scope: "one".into(),
            occurrence: json!(occurrence),
            action: if event.is_some() { "save" } else { "cancel" }.into(),
            event,
        }
    }
}
const MISSING: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Dieses Serienvorkommen ist nicht verfügbar.",
);
const CHANGED: ApiError = ApiError(StatusCode::CONFLICT, "Die Serie wurde inzwischen geändert.");

pub(crate) fn occurrence(value: &Value) -> Result<(Value, String, Timestamp, bool), ApiError> {
    if value.as_str().is_some_and(|s| s.len() == 10) {
        let date: Date = value
            .as_str()
            .ok_or_else(invalid)?
            .parse()
            .map_err(|_| invalid())?;
        if date.year() < 1 {
            return Err(invalid());
        }
        let stamp = Offset::UTC
            .to_timestamp(date.at(0, 0, 0, 0))
            .map_err(|_| invalid())?;
        return Ok((json!(date.to_string()), date.to_string(), stamp, true));
    }
    let input = crate::note_capture::local_time(value)?;
    let date = Date::new(
        input.date.year as i16,
        input.date.month as i8,
        input.date.day as i8,
    )
    .map_err(|_| invalid())?;
    let time = date.at(
        input.time.hour as i8,
        input.time.minute as i8,
        input.time.second as i8,
        input.time.microsecond as i32 * 1000,
    );
    let offset =
        Offset::from_seconds(input.time.tz_offset.ok_or_else(invalid)?).map_err(|_| invalid())?;
    let stamp = offset.to_timestamp(time).map_err(|_| invalid())?;
    let normal = events::json_time(stamp, offset);
    Ok((
        json!(normal),
        crate::calendar_recurrence::iso(stamp, Offset::UTC),
        stamp,
        false,
    ))
}

async fn locked(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
    trash: bool,
) -> Result<Value, ApiError> {
    shared::guard(tx, calendar, Access::Write, false).await?;
    let row = events::row(tx, calendar, id)
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Termin nicht gefunden."))?;
    if !trash && row["payload"]["_trashed"] == true {
        return Err(ApiError(StatusCode::NOT_FOUND, "Termin nicht gefunden."));
    }
    Ok(row)
}
/// The stored event of `row` becomes `payload`, only while it still stands at the row's revision.
pub(crate) async fn write(
    tx: &mut RequestTransaction,
    row: &Value,
    payload: Value,
) -> Result<Value, ApiError> {
    let id = crate::drive_edit::id(row, "id")?.ok_or_else(invalid)?;
    let calendar = crate::drive_edit::id(row, "calendar_id")?.ok_or_else(invalid)?;
    let revision = row["revision"]
        .as_i64()
        .and_then(|n| i32::try_from(n).ok())
        .ok_or_else(invalid)?;
    let (_, _, _, start, end) = Event::from_payload(&payload, id, revision)?.payload()?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE inbox_calendar_events SET payload=$3,starts_at=$4::text::timestamptz,ends_at=$5::text::timestamptz,revision=revision+1,updated=now() WHERE id=$1 AND calendar_id=$2 AND revision=$6 RETURNING to_jsonb(inbox_calendar_events)")
        .bind(id).bind(calendar).bind(SqlJson(payload)).bind(start).bind(end).bind(revision).fetch_optional(tx.connection()).await?;
    let row = row.ok_or(CHANGED)?;
    crate::events::account(tx, "calendar.changed", json!({"id":calendar})).await?;
    Ok(crate::drive::public_row(row))
}
async fn result(
    tx: &mut RequestTransaction,
    row: &Value,
    following: Option<Uuid>,
) -> Result<Value, ApiError> {
    let next = if let Some(id) = following {
        let calendar = crate::drive_edit::id(row, "calendar_id")?.ok_or_else(invalid)?;
        match events::row(tx, calendar, id).await? {
            Some(row) => events::public(&row, tx.session.id)?,
            None => Value::Null,
        }
    } else {
        Value::Null
    };
    Ok(json!({"event":events::public(row,tx.session.id)?,"following":next}))
}

pub async fn edit(
    State(db): State<Database>,
    Path((calendar, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    Json(body): Json<Change>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::PATCH).await?;
    let value = apply(&mut tx, calendar, id, body).await?;
    tx.commit().await?;
    Ok(Json(value))
}
/// The one change of a series, for the editor and for a proposal she allows.
pub(crate) async fn apply(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
    mut body: Change,
) -> Result<Value, ApiError> {
    if body.revision < 1
        || !matches!(body.scope.as_str(), "one" | "following")
        || !matches!(
            body.action.as_str(),
            "save" | "cancel" | "reset" | "restore"
        )
        || (body.action == "save") != body.event.is_some()
        || body.scope == "following" && matches!(body.action.as_str(), "reset" | "restore")
    {
        return Err(invalid());
    }
    let (normal, key, stamp, all_day) = occurrence(&body.occurrence)?;
    body.occurrence = normal;
    body.event = body.event.map(Event::normalized).transpose()?;
    let event_payload = body
        .event
        .as_ref()
        .map(|e| e.clone().payload())
        .transpose()?;
    if body.scope == "one"
        && event_payload
            .as_ref()
            .is_some_and(|(_, _, v, _, _)| v["repeat"] != "none")
    {
        return Err(invalid());
    }
    // Struct field order and normalized values retain the existing Pydantic receipt digest.
    let digest = Sha256::digest(serde_json::to_vec(&body).map_err(|_| invalid())?)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    let row = locked(tx, calendar, id, false).await?;
    let last = &row["payload"]["_change"];
    if last["operation_id"] == body.operation_id.to_string() {
        if last["request_hash"] != digest
            || last["actor_id"] != tx.session.id.to_string()
            || last["revision"] != row["revision"]
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Änderungsauftrag wurde bereits anders verwendet.",
            ));
        }
        let following = crate::drive_edit::id(last, "following_id")?;
        return result(tx, &row, following).await;
    }
    if row["revision"] != body.revision {
        return Err(CHANGED);
    }
    let spec = &row["payload"];
    if spec["repeat"] == "none"
        || spec["_closed"] == true
        || spec["start"].as_str().is_some_and(|s| s.len() == 10) != all_day
    {
        return Err(MISSING);
    }
    let zone =
        TimeZone::get(spec["timezone"].as_str().ok_or_else(invalid)?).map_err(|_| invalid())?;
    let day = if all_day {
        body.occurrence
            .as_str()
            .ok_or_else(invalid)?
            .parse::<Date>()
            .map_err(|_| invalid())?
    } else {
        zone.to_datetime(stamp).date()
    };
    let end = day
        .checked_add(Span::new().days(1))
        .map_err(|_| invalid())?;
    if end.year() > 9999 {
        return Err(invalid());
    }
    let instance = crate::calendar_recurrence::expanded(spec, day, end, &zone)?
        .into_iter()
        .find(|v| v["occurrence_key"] == key)
        .ok_or(MISSING)?;
    let sequence = instance["series_sequence"].as_i64().ok_or_else(invalid)?;
    let before = spec
        .as_object()
        .ok_or_else(invalid)?
        .iter()
        .filter(|(k, _)| !matches!(k.as_str(), "_change" | "_undo"))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect::<serde_json::Map<_, _>>();
    let mut payload = Value::Object(before.clone());
    if payload.get("_exceptions").is_none() {
        payload["_exceptions"] = json!({});
    }
    let creator = row["creator_id"] == tx.session.id.to_string();
    let mut values = event_payload.as_ref().map(|(_, _, v, _, _)| v.clone());
    if let Some(values) = &mut values {
        if body.scope == "one" && body.event.as_ref().is_none_or(|event| event.id != id) {
            return Err(invalid());
        }
        if !creator {
            if !values["source_id"].is_null() {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Die private Originalquelle bleibt beim Ersteller.",
                ));
            }
            values["source_id"] = if body.scope == "one" {
                spec["source_id"].clone()
            } else {
                Value::Null
            };
        } else if let Some(source) = crate::drive_edit::id(values, "source_id")?
            // A link the series or this time has already stays, whether its mail is still there or not.
            && ![&spec["source_id"], &spec["_exceptions"][&key]["event"]["source_id"]]
                .contains(&&values["source_id"])
        {
            crate::inbox_messages::reference(tx, source, false).await?;
        }
    }
    // A time deleted for good stays cancelled: nothing restores, resets or rewrites it.
    if body.scope == "one" && spec["_exceptions"][&key]["purged"] == true {
        return Err(CHANGED);
    }
    let mut following = None;
    if body.scope == "one" {
        let exceptions = payload["_exceptions"].as_object_mut().ok_or_else(invalid)?;
        match body.action.as_str() {
            "reset" => {
                exceptions.remove(&key);
            }
            "restore" => {
                let value = exceptions
                    .get_mut(&key)
                    .filter(|v| v["cancelled"] == true)
                    .ok_or(ApiError(
                        StatusCode::CONFLICT,
                        "Dieses Vorkommen liegt nicht mehr im Papierkorb.",
                    ))?;
                if value["event"].as_object().is_some_and(|v| !v.is_empty()) {
                    value
                        .as_object_mut()
                        .ok_or_else(invalid)?
                        .remove("cancelled");
                } else {
                    exceptions.remove(&key);
                }
            }
            "cancel" => {
                let value = exceptions.entry(key.clone()).or_insert_with(|| json!({}));
                value["sequence"] = json!(sequence);
                value["cancelled"] = json!(true);
                // Her own deletion is not her "no" to a meeting, which a move of it takes back.
                if let Some(value) = value.as_object_mut() {
                    value.remove("_declined");
                }
            }
            _ => {
                exceptions.insert(key.clone(), json!({"sequence":sequence,"event":values}));
            }
        }
        if exceptions.len() > 200 {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Höchstens 200 einzelne Ausnahmen pro Serie.",
            ));
        }
    } else {
        let exceptions = payload["_exceptions"].as_object().ok_or_else(invalid)?;
        let mut future = serde_json::Map::new();
        let mut earlier = serde_json::Map::new();
        for (key, value) in exceptions {
            if value["sequence"].as_i64().ok_or_else(invalid)? >= sequence {
                let mut value = value.clone();
                value["sequence"] =
                    json!(value["sequence"].as_i64().ok_or_else(invalid)? - sequence + 1);
                future.insert(key.clone(), value);
            } else {
                earlier.insert(key.clone(), value.clone());
            }
        }
        payload["_exceptions"] = earlier.into();
        if sequence == 1 {
            payload["_closed"] = json!(true);
        } else {
            payload["recurrence"]["count"] = json!(sequence - 1);
            payload["recurrence"]["until"] = Value::Null;
        }
        let next = if body.action == "cancel" {
            let mut values = spec.clone();
            values["start"] = instance["start"].clone();
            values["end"] = instance["end"].clone();
            if let Some(count) = values["recurrence"]["count"].as_i64() {
                values["recurrence"]["count"] = json!(count - sequence + 1);
            }
            Event::from_payload(&values, Uuid::new_v4(), body.revision)?.normalized()?
        } else {
            body.event.take().ok_or_else(invalid)?
        };
        if next.id == id {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Die Folgeserie benötigt eine eigene Termin-ID.",
            ));
        }
        let (next_id, _, mut values, mut start, mut end) = next.payload()?;
        // Editing details from a moved occurrence keeps the regular clock
        // for the rest, with the length as it is now. Only the first
        // occurrence has the exceptional time. A new rhythm is meant to
        // start where the form says.
        if body.action == "save"
            && start != stamp.to_string()
            && let Some(first) = future.get_mut(&key)
            && let Some(moved) = first["event"].get("start")
            && occurrence(moved)?.2.to_string() == start
            && values["repeat"] == spec["repeat"]
            && ["interval", "weekdays"]
                .iter()
                .all(|k| values["recurrence"][k] == spec["recurrence"][k])
        {
            let mut event = values.clone();
            event["repeat"] = json!("none");
            event["recurrence"] = json!({});
            *first = json!({"sequence":1,"event":event});
            let length = occurrence(&values["start"])?
                .2
                .duration_until(occurrence(&values["end"])?.2);
            let until = stamp.checked_add(length).map_err(|_| invalid())?;
            values["start"] = instance["start"].clone();
            values["end"] = if all_day {
                json!(until.to_zoned_datetime(TimeZone::UTC).date().to_string())
            } else {
                json!(until.to_string())
            };
            (_, _, values, start, end) = Event::from_payload(&values, next_id, 1)?.payload()?;
        }
        let mut mapped = crate::calendar_recurrence::remap(&values, &future.into())?;
        if !creator {
            for value in mapped.as_object_mut().ok_or_else(invalid)?.values_mut() {
                if value["event"].is_object() {
                    value["event"]["source_id"] = Value::Null;
                }
            }
            values["source_id"] = Value::Null;
        }
        values["_exceptions"] = mapped;
        values["_series_parent"] = json!(id);
        // From her first time on the whole series goes on in the new row, and the invitation it came from with it.
        // Somebody else's change leaves it with her: the new row is theirs. It stays, too, once she has sent from this
        // row: what goes out is numbered by the row's revisions, which start over in a new one.
        if creator
            && sequence == 1
            && payload["_sequence"].is_null()
            && let Some(invitation) = payload
                .as_object_mut()
                .and_then(|v| v.remove("_invitation"))
        {
            values["_invitation"] = invitation;
        }
        // The later half of her own Termin of a meeting is still hers of that meeting. Who splits another's is the
        // creator of the new half, and it is none of theirs.
        if creator && spec["_meeting"].is_object() {
            values["_meeting"] = spec["_meeting"].clone();
        }
        if body.action == "cancel" {
            values["_trashed"] = json!(true);
        }
        let inserted = sqlx::query("INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at) VALUES($1,$2,lumen_uid(),$3,$4::text::timestamptz,$5::text::timestamptz) ON CONFLICT DO NOTHING")
            .bind(next_id).bind(calendar).bind(SqlJson(values)).bind(start).bind(end).execute(tx.connection()).await?.rows_affected();
        if inserted != 1 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Kennung der Folgeserie wird bereits verwendet.",
            ));
        }
        following = Some(next_id);
    }
    payload["_change"] = json!({"operation_id":body.operation_id,"actor_id":tx.session.id,"request_hash":digest,"revision":body.revision+1,"before":before,"following_id":following,"following_revision":following.map(|_|1)});
    if creator
        && spec["_meeting"].is_object()
        && body.scope == "one"
        && matches!(body.action.as_str(), "save" | "reset")
    {
        payload["_change"]["key"] = json!(key);
    }
    let saved = write(tx, &row, payload).await?;
    let mut value = result(tx, &saved, following).await?;
    if crate::chat_meeting_dates::series::follow(tx, &row, &saved, false).await? {
        value["event"]["meeting_moved"] = json!(true);
    }
    Ok(value)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Undo {
    operation_id: Uuid,
    revision: i32,
}
pub async fn undo(
    State(db): State<Database>,
    Path((calendar, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    Json(body): Json<Undo>,
) -> Result<Json<Value>, ApiError> {
    if body.revision < 1 {
        return Err(invalid());
    }
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    let row = locked(&mut tx, calendar, id, false).await?;
    let receipt = &row["payload"]["_undo"];
    if receipt["operation_id"] == body.operation_id.to_string()
        && receipt["actor_id"] == tx.session.id.to_string()
        && row["revision"] == receipt["revision"]
        && receipt["revision"].as_i64() == Some(i64::from(body.revision) + 1)
    {
        let value = result(&mut tx, &row, None).await?;
        tx.commit().await?;
        return Ok(Json(value));
    }
    let change = &row["payload"]["_change"];
    if change["operation_id"] != body.operation_id.to_string()
        || row["revision"] != body.revision
        || change["revision"] != body.revision
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Änderung kann nach einer weiteren Bearbeitung nicht zurückgenommen werden.",
        ));
    }
    if change["actor_id"] != tx.session.id.to_string() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur eigene letzte Änderungen zurücknehmen.",
        ));
    }
    if let Some(id) = crate::drive_edit::id(change, "following_id")? {
        let mut following = locked(&mut tx, calendar, id, true).await?;
        if following["revision"] != change["following_revision"] {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Folgeserie wurde inzwischen bearbeitet. Es wurde nichts geändert.",
            ));
        }
        if following["payload"]["_trashed"] != true {
            following["payload"]["_trashed"] = json!(true);
            write(&mut tx, &following, following["payload"].clone()).await?;
        }
    }
    let mut payload = change["before"].clone();
    payload["_undo"] = json!({"operation_id":body.operation_id,"actor_id":tx.session.id,"revision":body.revision+1});
    let saved = write(&mut tx, &row, payload).await?;
    crate::chat_meeting_dates::series::follow(&mut tx, &row, &saved, true).await?;
    let value = result(&mut tx, &saved, None).await?;
    tx.commit().await?;
    Ok(Json(value))
}
