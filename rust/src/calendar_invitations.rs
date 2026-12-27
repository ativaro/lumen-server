//! iTIP import preserves the original document and requires an exact local revision.
use crate::{
    access::Database,
    api::ApiError,
    calendar_events::{self as events, Event},
    calendar_ical::{moment, property},
    calendar_shared::{self as shared, Access},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use jiff::{Timestamp, civil::Date, tz::TimeZone};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use tokio::io::{AsyncSeekExt, AsyncWriteExt};
use uuid::Uuid;

const INVALID: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Diese ICS-Datei kann nicht verlustfrei übernommen werden. Einzelnen Termin mit unterstützter Wiederholung wählen; das Original bleibt erhalten.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "UID, Absender oder Terminstand passen nicht zur Einladung. Es wurde nichts geändert.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Document {
    ics: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Import {
    ics: String,
    id: Uuid,
    #[serde(default)]
    revision: i32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Invitation {
    id: Uuid,
    account_id: Uuid,
    revision: i32,
    #[serde(default = "request")]
    method: String,
    #[serde(default = "accepted")]
    status: String,
}
fn request() -> String {
    "REQUEST".into()
}
fn accepted() -> String {
    "ACCEPTED".into()
}

pub(crate) async fn draft(
    State(db): State<Database>,
    Path((calendar, event)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    Json(body): Json<Invitation>,
) -> Result<Json<Value>, ApiError> {
    crate::telemetry::owned_request(draft_action(db, calendar, event, headers, body)).await
}
async fn draft_action(
    db: Database,
    calendar: Uuid,
    event: Uuid,
    headers: HeaderMap,
    body: Invitation,
) -> Result<Json<Value>, ApiError> {
    if body.revision < 1
        || !matches!(body.method.as_str(), "REQUEST" | "REPLY" | "CANCEL")
        || !matches!(body.status.as_str(), "ACCEPTED" | "TENTATIVE" | "DECLINED")
    {
        return Err(INVALID);
    }
    shared::begin(&db, &headers, &Method::POST)
        .await?
        .commit()
        .await?;
    let _slot = db.upload_slot().await?;
    let attachment = Uuid::new_v5(&body.id, b"calendar.ics");
    let binding = json!({"calendar":calendar,"event":event,"revision":body.revision,"method":body.method,"status":body.status,"attachment":attachment});
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    shared::guard(&mut tx, calendar, Access::Write, false).await?;
    let row = events::row(&mut tx, calendar, event)
        .await?
        .ok_or(CHANGED)?;
    if row["creator_id"] != json!(tx.session.id) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Einladungen aus deinen eigenen Terminen vorbereiten.",
        ));
    }
    if row["revision"] != body.revision
        || row["payload"]["_closed"] == true
        || row["payload"]["_trashed"] == true && body.method != "CANCEL"
    {
        return Err(CHANGED);
    }
    crate::inbox_messages::account(&mut tx, body.account_id).await?;
    let sender: String = sqlx::query_scalar("SELECT address FROM mail_accounts WHERE id=$1")
        .bind(body.account_id)
        .fetch_one(tx.connection())
        .await?;
    let payload = &row["payload"];
    let origin = &payload["_invitation"];
    let organizer = origin["organizer"]
        .as_str()
        .or_else(|| payload["_organizer"].as_str())
        .unwrap_or(&sender);
    let people = payload["attendees"]
        .as_array()
        .ok_or(INVALID)?
        .iter()
        .map(|v| v.as_str().map(str::to_owned).ok_or(INVALID))
        .collect::<Result<Vec<_>, _>>()?;
    let (recipients, attendees) = if body.method == "REPLY" {
        if origin["organizer"].as_str().is_none()
            || !people.iter().any(|v| v.eq_ignore_ascii_case(&sender))
        {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Eine Antwort benötigt eine ursprüngliche Einladung an dieses Mailkonto.",
            ));
        }
        (vec![organizer.to_owned()], vec![sender.clone()])
    } else {
        if !organizer.eq_ignore_ascii_case(&sender) || people.is_empty() {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Einladungen benötigen den ursprünglichen Organisator und gespeicherte Teilnehmende.",
            ));
        }
        (people.clone(), people)
    };
    let old = crate::inbox_drafts::optional(&mut tx, body.id, true).await?;
    if let Some(old) = &old {
        if old["details"]["calendar"] != binding || old["account_id"] != json!(body.account_id) {
            return Err(CHANGED);
        }
        if old["details"]["attachments"]
            .as_array()
            .is_some_and(|v| v.iter().any(|v| v["id"] == json!(attachment)))
        {
            crate::inbox_send::calendar(&mut tx, old).await?;
            let value = crate::inbox_drafts::public(old.clone(), true)?;
            tx.commit().await?;
            return Ok(Json(value));
        }
    }
    let raw = crate::calendar_invitation_document::document(
        &row,
        &body.method,
        &body.status,
        organizer,
        &attendees,
    )?;
    let size = raw.len() as u64;
    let target = tx.app_data_target().await?;
    crate::inbox_attachment_upload::capacity(&mut tx, &target, size, old.is_some()).await?;
    let draft = if let Some(old) = old {
        crate::inbox_drafts::public(old, true)?
    } else {
        let english = crate::english::chosen(&mut tx).await?;
        let prefix = crate::english::say(
            english,
            if body.method == "REPLY" {
                "Antwort: "
            } else if body.method == "CANCEL" {
                "Absage: "
            } else {
                "Einladung: "
            },
        );
        let text = format!(
            "{}\n{} – {}\n{}\n\n{}",
            payload["title"].as_str().ok_or(INVALID)?,
            payload["start"].as_str().ok_or(INVALID)?,
            payload["end"].as_str().ok_or(INVALID)?,
            payload["location"].as_str().unwrap_or(""),
            payload["description"].as_str().unwrap_or("")
        );
        let args = json!({"account_id":body.account_id,"recipients":recipients,"subject":format!("{prefix}{}",payload["title"].as_str().ok_or(INVALID)?).chars().take(200).collect::<String>(),"body":text});
        let (draft, _) =
            crate::inbox_draft_write::create_in(&mut tx, body.id, args, &Value::Null).await?;
        sqlx::query(
            "UPDATE mail_drafts SET details=jsonb_set(details,'{calendar}',$2) WHERE id=$1",
        )
        .bind(body.id)
        .bind(SqlJson(binding))
        .execute(tx.connection())
        .await?;
        draft
    };
    let mut meta = json!({});
    if payload["_organizer"].is_null() && origin.is_null() {
        meta["_organizer"] = json!(organizer);
    }
    if body.method != "REPLY" {
        meta["_sequence"] = json!(
            origin["sequence"]
                .as_i64()
                .unwrap_or(0)
                .max(i64::from(body.revision) - 1)
        );
    }
    sqlx::query("UPDATE inbox_calendar_events SET payload=payload||$2 WHERE id=$1")
        .bind(event)
        .bind(SqlJson(meta))
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    let file = tokio::task::spawn_blocking(tempfile::tempfile)
        .await
        .map_err(|_| INVALID)?
        .map_err(crate::file_write::io_error)?;
    crate::inbox_attachment_upload::reserve(&file, size)?;
    let mut file = tokio::fs::File::from_std(file);
    file.write_all(&raw)
        .await
        .map_err(crate::file_write::io_error)?;
    file.rewind().await.map_err(crate::file_write::io_error)?;
    let sha = Sha256::digest(&raw)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    let upload = crate::inbox_attachment_upload::Upload {
        draft: body.id,
        id: attachment,
        revision: i32::try_from(draft["revision"].as_i64().ok_or(INVALID)?).map_err(|_| INVALID)?,
        name: "einladung.ics".into(),
        size,
        sha,
        inline: false,
        mime: None,
        source: None,
    };
    let result = crate::inbox_attachment_upload::save(&db, &headers, upload, file).await?;
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    let row = crate::inbox_drafts::record(&mut tx, body.id, false).await?;
    crate::inbox_send::calendar(&mut tx, &row).await?;
    tx.commit().await?;
    Ok(result)
}

fn address(value: &str) -> Result<String, ApiError> {
    let value = if value
        .get(..7)
        .is_some_and(|v| v.eq_ignore_ascii_case("mailto:"))
    {
        &value[7..]
    } else {
        value
    };
    crate::inbox_identity::address(value)
        .map(str::to_owned)
        .map_err(|_| INVALID)
}
fn date(value: &str) -> Result<String, ApiError> {
    if value.len() != 8 || !value.is_ascii() {
        return Err(INVALID);
    }
    format!("{}-{}-{}", &value[..4], &value[4..6], &value[6..])
        .parse::<Date>()
        .map(|d| d.to_string())
        .map_err(|_| INVALID)
}
fn parse(raw: &str) -> Result<(Option<Event>, Value), ApiError> {
    if raw.is_empty() || raw.chars().count() > 262144 || raw.contains('\0') {
        return Err(INVALID);
    }
    let unfolded = icalendar::parser::unfold(raw);
    let mut depth = 0usize;
    let mut count = 0usize;
    for line in unfolded.lines() {
        if line.to_ascii_uppercase().starts_with("BEGIN:") {
            depth += 1;
            count += 1;
        }
        if depth > 12 || count > 12 {
            return Err(INVALID);
        }
        if line.to_ascii_uppercase().starts_with("END:") {
            depth = depth.checked_sub(1).ok_or(INVALID)?;
        }
    }
    if depth != 0 {
        return Err(INVALID);
    }
    let roots = icalendar::parser::read_calendar_simple(&unfolded).map_err(|_| INVALID)?;
    if roots.len() != 1 || !roots[0].name.as_str().eq_ignore_ascii_case("VCALENDAR") {
        return Err(INVALID);
    }
    let root = &roots[0];
    let parts = root
        .components
        .iter()
        .filter(|v| v.name.as_str().eq_ignore_ascii_case("VEVENT"))
        .collect::<Vec<_>>();
    if parts.len() != 1 {
        return Err(INVALID);
    }
    let part = parts[0];
    let field = |name| property(part, name).map_err(|_| INVALID);
    let text = |name| field(name).map(|p| p.map(|p| p.val.as_str()).unwrap_or(""));
    let method = property(root, "METHOD")
        .map_err(|_| INVALID)?
        .map(|p| p.val.as_str())
        .unwrap_or("PUBLISH")
        .to_ascii_uppercase();
    let uid = text("UID")?;
    let sequence = text("SEQUENCE")?;
    let sequence = if sequence.is_empty() {
        0
    } else {
        sequence.parse::<i64>().map_err(|_| INVALID)?
    };
    if uid.is_empty()
        || uid.chars().count() > 1000
        || uid.chars().any(char::is_control)
        || sequence < 0
    {
        return Err(INVALID);
    }
    let organizer = field("ORGANIZER")?
        .map(|p| address(p.val.as_str()))
        .transpose()?;
    let people = part
        .properties
        .iter()
        .filter(|p| p.name.as_str().eq_ignore_ascii_case("ATTENDEE"))
        .collect::<Vec<_>>();
    if people.len() > 100 {
        return Err(INVALID);
    }
    let mut meta =
        json!({"uid":uid,"organizer":organizer,"sequence":sequence,"method":method,"ics":raw});
    if method == "REPLY" {
        if people.len() != 1
            || organizer.is_none()
            || field("RECURRENCE-ID")?.is_some()
            || field("RRULE")?.is_some()
        {
            return Err(INVALID);
        }
        let person = people[0];
        let status = person
            .params
            .iter()
            .find(|p| p.key.as_str().eq_ignore_ascii_case("PARTSTAT"))
            .and_then(|p| p.val.as_ref())
            .map(|s| s.as_str())
            .ok_or(INVALID)?;
        if !matches!(status, "ACCEPTED" | "DECLINED" | "TENTATIVE") {
            return Err(INVALID);
        }
        meta["response"] = json!({"email":address(person.val.as_str())?,"status":status});
        return Ok((None, meta));
    }
    if !matches!(method.as_str(), "REQUEST" | "PUBLISH" | "CANCEL")
        || method != "PUBLISH" && organizer.is_none()
    {
        return Err(INVALID);
    }
    for name in ["RECURRENCE-ID", "EXRULE", "RDATE", "EXDATE"] {
        if field(name)?.is_some() {
            return Err(INVALID);
        }
    }
    if field("DTEND")?.is_some() && field("DURATION")?.is_some() {
        return Err(INVALID);
    }
    let start_property = field("DTSTART")?.ok_or(INVALID)?;
    let zones = crate::calendar_timezone::embedded(root, 2100).map_err(|_| INVALID)?;
    let start = moment(start_property, &zones).map_err(|_| INVALID)?;
    let end = if let Some(value) = field("DTEND")? {
        moment(value, &zones).map_err(|_| INVALID)?
    } else if let Some(value) = field("DURATION")? {
        start
            .add(
                value
                    .val
                    .as_str()
                    .parse::<jiff::Span>()
                    .map_err(|_| INVALID)?,
            )
            .map_err(|_| INVALID)?
    } else if matches!(start, crate::calendar_ical::Moment::Date(_)) {
        start.add(jiff::Span::new().days(1)).map_err(|_| INVALID)?
    } else {
        return Err(INVALID);
    };
    let timezone = start_property
        .params
        .iter()
        .find(|p| p.key.as_str().eq_ignore_ascii_case("TZID"))
        .and_then(|p| p.val.as_ref())
        .map(|v| v.as_str())
        .unwrap_or("UTC");
    let zone = TimeZone::get(timezone).map_err(|_| INVALID)?;
    let mut rule = std::collections::BTreeMap::new();
    if let Some(value) = field("RRULE")? {
        for piece in value.val.as_str().split(';') {
            let (key, value) = piece.split_once('=').ok_or(INVALID)?;
            if !matches!(key, "FREQ" | "INTERVAL" | "BYDAY" | "COUNT" | "UNTIL")
                || rule.insert(key, value).is_some()
            {
                return Err(INVALID);
            }
        }
    }
    let frequency = rule
        .get("FREQ")
        .copied()
        .unwrap_or("none")
        .to_ascii_lowercase();
    let number = |key, default| {
        rule.get(key)
            .map(|v| v.parse::<i64>().map_err(|_| INVALID))
            .unwrap_or(Ok(default))
    };
    let weekdays = rule
        .get("BYDAY")
        .map(|v| {
            v.split(',')
                .map(|s| {
                    ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
                        .iter()
                        .position(|d| *d == s)
                        .ok_or(INVALID)
                })
                .collect::<Result<Vec<_>, _>>()
        })
        .transpose()?
        .unwrap_or_default();
    let until = rule
        .get("UNTIL")
        .map(|value| {
            if value.len() == 8 {
                return date(value);
            }
            if value.len() != 16 || !value.ends_with('Z') || !value.is_ascii() {
                return Err(INVALID);
            }
            let stamp = format!(
                "{}T{}:{}:{}Z",
                date(&value[..8])?,
                &value[9..11],
                &value[11..13],
                &value[13..15]
            )
            .parse::<Timestamp>()
            .map_err(|_| INVALID)?;
            let local = zone.to_datetime(stamp);
            if local.time() != jiff::civil::time(23, 59, 59, 0) {
                return Err(INVALID);
            }
            Ok(local.date().to_string())
        })
        .transpose()?;
    let body = json!({"id":Uuid::new_v4(),"title":if text("SUMMARY")?.is_empty(){"Termin"}else{text("SUMMARY")?},
        "start":start.value().map_err(|_|INVALID)?,"end":end.value().map_err(|_|INVALID)?,"description":text("DESCRIPTION")?,"location":text("LOCATION")?,"repeat":frequency,"timezone":timezone,
        "attendees":people.iter().map(|p|address(p.val.as_str())).collect::<Result<Vec<_>,_>>()?,
        "recurrence":{"interval":number("INTERVAL",1)?,"weekdays":weekdays,"count":rule.get("COUNT").map(|v|v.parse::<i64>().map_err(|_|INVALID)).transpose()?,"until":until}});
    let event: Event = serde_json::from_value(body).map_err(|_| INVALID)?;
    Ok((Some(event.normalized().map_err(|_| INVALID)?), meta))
}

pub(crate) async fn preview(
    State(db): State<Database>,
    headers: HeaderMap,
    Json(body): Json<Document>,
) -> Result<Json<Value>, ApiError> {
    let tx = shared::begin(&db, &headers, &Method::POST).await?;
    let (event, mut meta) = parse(&body.ics)?;
    meta.as_object_mut().ok_or(INVALID)?.remove("ics");
    meta["event"] = serde_json::to_value(event).map_err(|_| INVALID)?;
    tx.commit().await?;
    Ok(Json(meta))
}

pub(crate) async fn import(
    State(db): State<Database>,
    Path(calendar): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Import>,
) -> Result<Json<Value>, ApiError> {
    if body.revision < 0 {
        return Err(INVALID);
    }
    let (event, meta) = parse(&body.ics)?;
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    shared::guard(&mut tx, calendar, Access::Write, false).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!(
            "calendar-invitation:{calendar}:{}",
            meta["uid"].as_str().ok_or(INVALID)?
        ))
        .execute(tx.connection())
        .await?;
    let old = events::row(&mut tx, calendar, body.id).await?;
    if meta["method"] == "REPLY" {
        let old = old.ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Den ursprünglichen eigenen Termin zum Zuordnen öffnen.",
        ))?;
        if old["creator_id"] != json!(tx.session.id) || old["payload"]["_trashed"] == true {
            return Err(CHANGED);
        }
        let mut payload = old["payload"].clone();
        let origin = &payload["_invitation"];
        let person = meta["response"]["email"]
            .as_str()
            .ok_or(INVALID)?
            .to_lowercase();
        if payload["_responses"][&person]["ics"] == body.ics {
            let value = events::public(&old, tx.session.id)?;
            tx.commit().await?;
            return Ok(Json(value));
        }
        let uid = origin["uid"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| format!("{}@lumen.invalid", body.id));
        let organizer = origin
            .get("organizer")
            .filter(|v| !v.is_null())
            .unwrap_or(&payload["_organizer"]);
        let sequence = payload
            .get("_sequence")
            .unwrap_or_else(|| origin.get("sequence").unwrap_or(&Value::Null))
            .as_i64()
            .unwrap_or(0);
        if old["revision"] != body.revision
            || meta["uid"] != uid
            || meta["organizer"] != *organizer
            || meta["sequence"] != sequence
            || !payload["attendees"].as_array().is_some_and(|v| {
                v.iter()
                    .any(|v| v.as_str().is_some_and(|s| s.eq_ignore_ascii_case(&person)))
            })
        {
            return Err(CHANGED);
        }
        if !payload["_responses"].is_object() {
            payload["_responses"] = json!({});
        }
        payload["_responses"][person] = meta;
        let row:SqlJson<Value>=sqlx::query_scalar("UPDATE inbox_calendar_events SET payload=$2,revision=revision+1,updated=now() WHERE id=$1 RETURNING to_jsonb(inbox_calendar_events)").bind(body.id).bind(SqlJson(payload)).fetch_one(tx.connection()).await?;
        let value = events::public(&crate::drive::public_row(row), tx.session.id)?;
        crate::events::account(&mut tx, "calendar.changed", json!({"id":calendar})).await?;
        tx.commit().await?;
        return Ok(Json(value));
    }
    if let Some(old) = &old {
        if old["payload"]["_invitation"]["ics"] == body.ics {
            let value = events::public(old, tx.session.id)?;
            tx.commit().await?;
            return Ok(Json(value));
        }
        let origin = &old["payload"]["_invitation"];
        if old["creator_id"] != json!(tx.session.id)
            || old["revision"] != body.revision
            || origin["uid"] != meta["uid"]
            || origin["organizer"] != meta["organizer"]
            || meta["sequence"].as_i64().unwrap_or(0) <= origin["sequence"].as_i64().unwrap_or(-1)
            || old["payload"]["_exceptions"]
                .as_object()
                .is_some_and(|v| !v.is_empty())
        {
            return Err(CHANGED);
        }
    } else {
        if body.revision != 0 || meta["method"] == "CANCEL" {
            return Err(CHANGED);
        }
        let duplicate:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_calendar_events WHERE calendar_id=$1 AND payload->'_invitation'->>'uid'=$2)").bind(calendar).bind(meta["uid"].as_str().ok_or(INVALID)?).fetch_one(tx.connection()).await?;
        if duplicate {
            return Err(CHANGED);
        }
    }
    let mut event = event.ok_or(INVALID)?;
    event.id = body.id;
    event.revision = body.revision.max(1);
    events::save(&mut tx, calendar, event, old.is_some()).await?;
    let mut payload = events::row(&mut tx, calendar, body.id)
        .await?
        .ok_or(CHANGED)?["payload"]
        .clone();
    if meta["method"] == "CANCEL" {
        payload["_trashed"] = json!(true);
    }
    payload["_invitation"] = meta;
    let row:SqlJson<Value>=sqlx::query_scalar("UPDATE inbox_calendar_events SET payload=$2 WHERE id=$1 RETURNING to_jsonb(inbox_calendar_events)").bind(body.id).bind(SqlJson(payload)).fetch_one(tx.connection()).await?;
    let value = events::public(&crate::drive::public_row(row), tx.session.id)?;
    tx.commit().await?;
    Ok(Json(value))
}
