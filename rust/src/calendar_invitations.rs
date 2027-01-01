//! iTIP import preserves the original document and requires an exact local revision.
use crate::{
    access::{Database, RequestTransaction},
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
use icalendar::parser::{Component, Property};
use jiff::{SignedDuration, Timestamp, civil::Date, tz::TimeZone};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, HashSet};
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
const fn refused(sentence: &'static str) -> ApiError {
    ApiError(StatusCode::UNPROCESSABLE_ENTITY, sentence)
}
const SEVERAL: ApiError = refused(
    "Diese Datei enthält mehrere Termine, etwa eine Serie mit verschobenen Malen. Das kann Lumen noch nicht übernehmen.",
);
const ONE_TIME: ApiError = refused(
    "Diese Datei betrifft nur ein einzelnes Mal einer Serie. Das kann Lumen noch nicht übernehmen: dieses Mal im Kalender selbst ändern.",
);
const SKIPPED: ApiError = refused(
    "Diese Serie hat ausgelassene oder zusätzliche Male. Das kann Lumen noch nicht übernehmen: die Termine selbst eintragen.",
);
const RULE: ApiError = refused(
    "Diese Wiederholung kann Lumen noch nicht übernehmen, etwa „jeden zweiten Dienstag im Monat“. Die Termine selbst eintragen.",
);
const ZONE: ApiError = refused(
    "Die Datei nennt eine unbekannte Zeitzone, ohne deren Regeln mitzuschicken. Den Termin selbst eintragen.",
);
const CLOCK: ApiError = refused(
    "Diese Serie läuft in einer Zeitzone, deren Uhr anders geht als deine. Das kann Lumen noch nicht übernehmen: die Termine selbst eintragen.",
);
const fn kept(sentence: &'static str) -> ApiError {
    ApiError(StatusCode::CONFLICT, sentence)
}
const NOT_NEWER: ApiError =
    kept("Diese Datei ist nicht neuer als der Stand im Kalender. Es wurde nichts geändert.");
const OWN_TIMES: ApiError = kept(
    "Einzelne Male dieser Serie sind hier schon geändert. Die neue Datei würde das überschreiben, darum wurde nichts geändert.",
);
const THERE: ApiError = kept(
    "Dieser Termin steht schon in diesem Kalender. Zum Ändern den Termin öffnen und die Datei dort übernehmen.",
);
const THERE_OTHERS: ApiError = kept(
    "Dieser Termin steht schon in diesem Kalender. Die Datei dort übernehmen kann nur, wer ihn eingetragen hat.",
);
const IN_BIN: ApiError =
    kept("Dieser Termin liegt im Papierkorb dieses Kalenders. Dort zuerst wiederherstellen.");
const IN_BIN_OTHERS: ApiError = kept(
    "Dieser Termin liegt im Papierkorb dieses Kalenders. Die Datei dort übernehmen kann nur, wer ihn eingetragen hat.",
);
const GONE: ApiError =
    kept("Dieser Termin liegt schon im Papierkorb dieses Kalenders. Es gibt nichts zu ändern.");
const NOT_THERE: ApiError = kept(
    "In diesem Kalender stammt kein Termin aus dieser Einladung. Einen selbst oder von Lumen eingetragenen Termin dort selbst löschen.",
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
        || !row["purged"].is_null()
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
/// The file as it reads for this person: her time zone, and her own addresses first among many invitees.
fn parse(
    raw: &str,
    person: &str,
    own: &HashSet<String>,
) -> Result<(Option<Event>, Value), ApiError> {
    if raw.is_empty() || raw.chars().count() > 262144 || raw.contains('\0') {
        return Err(INVALID);
    }
    let unfolded = icalendar::parser::unfold(raw);
    let mut depth = 0usize;
    let mut count = 0usize;
    for line in unfolded.lines() {
        if line.to_ascii_uppercase().starts_with("BEGIN:") {
            depth += 1;
            // The count bounds the rules of zones that are worked through, not the times a cancellation names.
            let time = ["BEGIN:VEVENT", "BEGIN:VALARM"]
                .contains(&line.trim_end().to_ascii_uppercase().as_str());
            count += usize::from(!time);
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
    let method = property(root, "METHOD")
        .map_err(|_| INVALID)?
        .map(|p| p.val.as_str())
        .unwrap_or("PUBLISH")
        .to_ascii_uppercase();
    let parts = root
        .components
        .iter()
        .filter(|v| v.name.as_str().eq_ignore_ascii_case("VEVENT"))
        .collect::<Vec<_>>();
    let part = match parts[..] {
        [] => return Err(INVALID),
        [part] => part,
        // A cancellation of a series with moved times names those beside the series itself: the series goes.
        _ => {
            let mut whole = parts
                .iter()
                .filter(|part| matches!(property(part, "RECURRENCE-ID"), Ok(None)));
            match (whole.next(), whole.next()) {
                (Some(series), None)
                    if method == "CANCEL"
                        && parts.iter().all(|other| {
                            matches!((property(series, "UID"), property(other, "UID")),
                                (Ok(Some(a)), Ok(Some(b))) if a.val.as_str() == b.val.as_str())
                        }) =>
                {
                    *series
                }
                _ => return Err(SEVERAL),
            }
        }
    };
    let field = |name| property(part, name).map_err(|_| INVALID);
    let text = |name| field(name).map(|p| p.map(|p| p.val.as_str()).unwrap_or(""));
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
    // A file about one time of a series is not about the series: cancelling that time must not take all of them.
    if field("RECURRENCE-ID")?.is_some() {
        return Err(ONE_TIME);
    }
    let event = appointment(root, part, &people, person, own);
    // A cancellation only has to say which appointment it takes away: its times are there to be shown.
    if method == "CANCEL" {
        return Ok((event.ok(), meta));
    }
    Ok((Some(event?), meta))
}

fn zone_name<'a>(of: &'a Property<'_>) -> Option<&'a str> {
    of.params
        .iter()
        .find(|p| p.key.as_str().eq_ignore_ascii_case("TZID"))
        .and_then(|p| p.val.as_ref())
        .map(|v| v.as_str())
}

/// Whether two zones show the same time for a year from `from` on. Hour by hour: after the last change of a zone
/// read from a file, jiff names that change again and again, so its changes are not walked.
fn same_clock(a: &TimeZone, b: &TimeZone, from: Timestamp) -> bool {
    (0..366 * 24).all(|hour| {
        from.checked_add(SignedDuration::from_hours(hour))
            .is_ok_and(|at| a.to_offset(at) == b.to_offset(at))
    })
}

/// The appointment a file describes, as Lumen keeps one.
fn appointment(
    root: &Component<'_>,
    part: &Component<'_>,
    people: &[&Property<'_>],
    person: &str,
    own: &HashSet<String>,
) -> Result<Event, ApiError> {
    let field = |name| property(part, name).map_err(|_| INVALID);
    let text = |name| field(name).map(|p| p.map(|p| p.val.as_str()).unwrap_or(""));
    if part.properties.iter().any(|p| {
        ["EXRULE", "RDATE", "EXDATE"]
            .iter()
            .any(|name| p.name.as_str().eq_ignore_ascii_case(name))
    }) {
        return Err(SKIPPED);
    }
    if field("DTEND")?.is_some() && field("DURATION")?.is_some() {
        return Err(INVALID);
    }
    let start_property = field("DTSTART")?.ok_or(INVALID)?;
    let zones = crate::calendar_timezone::embedded(root, 2100).map_err(|_| INVALID)?;
    if [Some(start_property), field("DTEND")?]
        .into_iter()
        .flatten()
        .filter_map(zone_name)
        .any(|name| !zones.contains_key(name) && TimeZone::get(name).is_err())
    {
        return Err(ZONE);
    }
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
    let named = zone_name(start_property).unwrap_or("UTC");
    // Outlook calls zones its own way ("W. Europe Standard Time") and sends their rules along: such an appointment
    // is kept in her zone, at the same moment.
    let theirs = zones.get(named).filter(|_| TimeZone::get(named).is_err());
    let timezone = if theirs.is_some() { person } else { named };
    let zone = TimeZone::get(timezone).map_err(|_| INVALID)?;
    let value = |at: &crate::calendar_ical::Moment| -> Result<String, ApiError> {
        let value = at.value().map_err(|_| INVALID)?;
        Ok(match value.parse::<Timestamp>() {
            Ok(stamp) if theirs.is_some() => events::json_time(stamp, zone.to_offset(stamp)),
            _ => value,
        })
    };
    let (starts, ends) = (value(&start)?, value(&end)?);
    let begins = match starts.parse::<Timestamp>() {
        Ok(stamp) => zone.to_datetime(stamp),
        Err(_) => starts.parse::<Date>().map_err(|_| INVALID)?.at(0, 0, 0, 0),
    };
    if let (Some(theirs), Ok(from)) = (theirs, starts.parse::<Timestamp>())
        && field("RRULE")?.is_some()
        && !same_clock(theirs, &zone, from)
    {
        return Err(CLOCK);
    }
    let mut rule = BTreeMap::new();
    if let Some(value) = field("RRULE")? {
        for piece in value.val.as_str().split(';') {
            let (key, value) = piece.split_once('=').ok_or(RULE)?;
            if !matches!(
                key,
                "FREQ" | "INTERVAL" | "BYDAY" | "COUNT" | "UNTIL" | "WKST" | "BYMONTHDAY"
            ) || rule.insert(key, value).is_some()
            {
                return Err(RULE);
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
                        .ok_or(RULE)
                })
                .collect::<Result<Vec<_>, _>>()
        })
        .transpose()?
        .unwrap_or_default();
    let interval = number("INTERVAL", 1)?;
    // Where a week begins matters only when weeks are skipped and a listed day is not the one the series begins on.
    // The day of the month says nothing new when it is that day.
    let first = begins.weekday().to_monday_zero_offset() as usize;
    if rule.get("WKST").is_some_and(|day| *day != "MO")
        && interval > 1
        && weekdays.iter().any(|day| *day != first)
        || rule
            .get("BYMONTHDAY")
            .is_some_and(|day| frequency != "monthly" || day.parse() != Ok(begins.day()))
    {
        return Err(RULE);
    }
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
            // The last moment a time of the series may begin: the last day whose beginning is not after it.
            let local = zone.to_datetime(stamp);
            let last = if local.time() < begins.time() {
                local.date().yesterday().map_err(|_| INVALID)?
            } else {
                local.date()
            };
            Ok(last.to_string())
        })
        .transpose()?;
    let mut invited = people
        .iter()
        .map(|p| address(p.val.as_str()))
        .collect::<Result<Vec<_>, _>>()?;
    // Lumen keeps 100 names, hers first; the file stays whole beside the appointment.
    if invited.len() > 100 {
        invited.sort_by_key(|name| !own.contains(&name.to_lowercase()));
        invited.truncate(100);
    }
    let body = json!({"id":Uuid::new_v4(),"title":if text("SUMMARY")?.is_empty(){"Termin"}else{text("SUMMARY")?},
        "start":starts,"end":ends,"description":text("DESCRIPTION")?,"location":text("LOCATION")?,"repeat":frequency,"timezone":timezone,
        "attendees":invited,
        "recurrence":{"interval":interval,"weekdays":weekdays,"count":rule.get("COUNT").map(|v|v.parse::<i64>().map_err(|_|INVALID)).transpose()?,"until":until}});
    let event: Event = serde_json::from_value(body).map_err(|_| INVALID)?;
    event.normalized().map_err(|_| INVALID)
}

/// When a file was written: with its SEQUENCE this says which of two files of one appointment is the newer one.
/// Of several blocks the newest one counts.
fn written(ics: &str) -> String {
    icalendar::parser::unfold(ics)
        .lines()
        .filter_map(|line| line.strip_prefix("DTSTAMP:"))
        .max()
        .unwrap_or_default()
        .to_owned()
}

/// `parse` with the zone and the mail addresses of who asks.
async fn read(tx: &mut RequestTransaction, raw: &str) -> Result<(Option<Event>, Value), ApiError> {
    let zone = crate::notification_delivery::settings(tx)
        .await?
        .zone()
        .to_owned();
    let own = crate::inbox_recipients::own_addresses(tx).await?;
    parse(raw, &zone, &own)
}

/// Whether a series that "this and following" has split no longer runs as the file taken last says. Its later times go on
/// in a row of their own, or are deleted: a newer file would run them twice or bring them back.
async fn reshaped(
    tx: &mut RequestTransaction,
    calendar: Uuid,
    id: Uuid,
    stands: &Value,
    origin: &Value,
) -> Result<bool, ApiError> {
    let split = stands["_series_parent"].is_string()
        || sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM inbox_calendar_events WHERE calendar_id=$1 AND payload->>'_series_parent'=$2)")
            .bind(calendar)
            .bind(id.to_string())
            .fetch_one(tx.connection())
            .await?;
    if !split {
        return Ok(false);
    }
    let rule = |event: Event| {
        let payload = event.payload()?.2;
        Ok::<_, ApiError>([payload["repeat"].clone(), payload["recurrence"].clone()])
    };
    let stands = rule(Event::from_payload(stands, id, 1)?)?;
    // A file that can no longer be read for her cannot vouch for the series.
    let said = read(tx, origin["ics"].as_str().unwrap_or_default()).await;
    Ok(said.ok().and_then(|(event, _)| rule(event?).ok()) != Some(stands))
}

pub(crate) async fn preview(
    State(db): State<Database>,
    headers: HeaderMap,
    Json(body): Json<Document>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    let (event, mut meta) = read(&mut tx, &body.ics).await?;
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
    let mut tx = shared::begin(&db, &headers, &Method::POST).await?;
    let (event, meta) = read(&mut tx, &body.ics).await?;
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
        {
            return Err(CHANGED);
        }
        let age = |meta: &Value, ics: &str| (meta["sequence"].as_i64().unwrap_or(0), written(ics));
        if age(&meta, &body.ics) <= age(origin, origin["ics"].as_str().unwrap_or_default()) {
            return Err(NOT_NEWER);
        }
        // A cancellation takes the whole series, changed times and all.
        if meta["method"] != "CANCEL"
            && (old["payload"]["_exceptions"]
                .as_object()
                .is_some_and(|v| !v.is_empty())
                || reshaped(&mut tx, calendar, body.id, &old["payload"], origin).await?)
        {
            return Err(OWN_TIMES);
        }
    } else {
        let found: Option<(bool, bool, bool)> = sqlx::query_as("SELECT coalesce((payload->>'_trashed')::boolean,false),coalesce((payload->>'_closed')::boolean,false),coalesce(creator_id=lumen_uid(),false) FROM inbox_calendar_events WHERE calendar_id=$1 AND payload->'_invitation'->>'uid'=$2 ORDER BY 1,2,3 DESC LIMIT 1").bind(calendar).bind(meta["uid"].as_str().ok_or(INVALID)?).fetch_optional(tx.connection()).await?;
        if let Some((binned, closed, hers)) = found {
            return Err(match (binned, meta["method"] == "CANCEL") {
                (true, true) => GONE,
                (true, false) if hers => IN_BIN,
                (true, false) => IN_BIN_OTHERS,
                // Changed from its first time on without the invitation: nobody can open that row.
                (false, _) if closed => OWN_TIMES,
                (false, _) if hers => THERE,
                (false, _) => THERE_OTHERS,
            });
        }
        if meta["method"] == "CANCEL" {
            return Err(NOT_THERE);
        }
        if body.revision != 0 {
            return Err(CHANGED);
        }
    }
    if meta["method"] == "CANCEL" {
        // Only into the bin: what stands in the appointment stays, her own changes with it.
        events::move_to_bin(&mut tx, calendar, body.id, body.revision, false).await?;
    } else {
        let mut event = event.ok_or(INVALID)?;
        event.id = body.id;
        event.revision = body.revision.max(1);
        // Her reminder and the mail it came from are hers, not the file's.
        if let Some(old) = &old {
            event.reminder_minutes = old["payload"]["reminder_minutes"].as_i64().unwrap_or(0);
            event.source_id = old["payload"]["source_id"]
                .as_str()
                .and_then(|id| id.parse().ok());
        }
        events::save(&mut tx, calendar, event, old.is_some()).await?;
    }
    let row: SqlJson<Value> = sqlx::query_scalar("UPDATE inbox_calendar_events SET payload=jsonb_set(payload,'{_invitation}',$2) WHERE id=$1 RETURNING to_jsonb(inbox_calendar_events)").bind(body.id).bind(SqlJson(meta)).fetch_one(tx.connection()).await?;
    let value = events::public(&crate::drive::public_row(row), tx.session.id)?;
    tx.commit().await?;
    Ok(Json(value))
}
