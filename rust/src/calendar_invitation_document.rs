//! Explicit iTIP export, including bounded timezone rules and series exceptions.
use crate::{api::ApiError, calendar_events::Event};
use axum::http::StatusCode;
use icalendar::{Component, EventLike, Property};
use jiff::{
    Timestamp,
    civil::{Date, DateTime},
    tz::{Offset, TimeZone},
};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

const INVALID: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Einladungen unterstützen den Zeitraum 1900–2099 und gültige Zeitzonen.",
);
fn compact(value: DateTime) -> String {
    format!(
        "{:04}{:02}{:02}T{:02}{:02}{:02}",
        value.year(),
        value.month(),
        value.day(),
        value.hour(),
        value.minute(),
        value.second()
    )
}
fn offset(value: Offset) -> String {
    let seconds = value.seconds();
    let sign = if seconds < 0 { '-' } else { '+' };
    let absolute = seconds.abs();
    format!(
        "{sign}{:02}{:02}{:02}",
        absolute / 3600,
        absolute / 60 % 60,
        absolute % 60
    )
}
fn time(key: &str, value: &str, zone: Option<&str>) -> Result<Property, ApiError> {
    let mut p = if value.len() == 10 {
        let date = value.parse::<Date>().map_err(|_| INVALID)?;
        if !(1900..2100).contains(&date.year()) {
            return Err(INVALID);
        }
        let mut property = Property::new(
            key,
            format!("{:04}{:02}{:02}", date.year(), date.month(), date.day()),
        );
        property.add_parameter("VALUE", "DATE");
        property
    } else {
        let stamp = value
            .replace(' ', "T")
            .parse::<Timestamp>()
            .map_err(|_| INVALID)?;
        let timezone = zone
            .map(TimeZone::get)
            .transpose()
            .map_err(|_| INVALID)?
            .unwrap_or(TimeZone::UTC);
        let local = timezone.to_datetime(stamp);
        if !(1900..2100).contains(&local.year()) {
            return Err(INVALID);
        }
        Property::new(
            key,
            format!(
                "{}{}",
                compact(local),
                if zone.is_none() { "Z" } else { "" }
            ),
        )
    };
    if let Some(zone) = zone.filter(|_| value.len() != 10) {
        p.add_parameter("TZID", zone);
    }
    Ok(p)
}
fn component(
    payload: &Value,
    uid: &str,
    sequence: i64,
    stamp: &str,
    organizer: &str,
    attendees: &[String],
    status: Option<&str>,
) -> Result<(icalendar::Event, Option<String>), ApiError> {
    Event::from_payload(payload, Uuid::nil(), 1)?.payload()?;
    let string = |key| payload[key].as_str().ok_or(INVALID);
    let repeat = string("repeat")?;
    let zone = if repeat != "none" && string("start")?.len() != 10 {
        Some(string("timezone")?)
    } else {
        None
    };
    let mut event = icalendar::Event::new();
    event
        .uid(uid)
        .append_property(time("DTSTAMP", stamp, None)?)
        .append_property(time("DTSTART", string("start")?, zone)?)
        .append_property(time("DTEND", string("end")?, zone)?)
        .append_property(Property::new("SEQUENCE", sequence.to_string()))
        .summary(string("title")?)
        .description(string("description")?)
        .location(string("location")?)
        .append_property(Property::new("ORGANIZER", format!("mailto:{organizer}")));
    for address in attendees {
        let mut person = Property::new("ATTENDEE", format!("mailto:{address}"));
        person.add_parameter("PARTSTAT", status.unwrap_or("NEEDS-ACTION"));
        if status.is_none() {
            person.add_parameter("RSVP", "TRUE");
        }
        event.append_multi_property(person);
    }
    if repeat != "none" {
        let recurrence = &payload["recurrence"];
        let mut rule = format!(
            "FREQ={};INTERVAL={}",
            repeat.to_ascii_uppercase(),
            recurrence["interval"].as_i64().ok_or(INVALID)?
        );
        if let Some(count) = recurrence["count"].as_i64() {
            rule.push_str(&format!(";COUNT={count}"));
        }
        if let Some(until) = recurrence["until"].as_str() {
            let date = until.parse::<Date>().map_err(|_| INVALID)?;
            if date.year() >= 2100 {
                return Err(INVALID);
            }
            let value = if string("start")?.len() == 10 {
                format!("{:04}{:02}{:02}", date.year(), date.month(), date.day())
            } else {
                let zone = TimeZone::get(string("timezone")?).map_err(|_| INVALID)?;
                let stamp = date
                    .at(23, 59, 59, 0)
                    .to_zoned_datetime(zone)
                    .map_err(|_| INVALID)?
                    .timestamp();
                format!("{}Z", compact(TimeZone::UTC.to_datetime(stamp)))
            };
            rule.push_str(&format!(";UNTIL={value}"));
        }
        if let Some(days) = recurrence["weekdays"].as_array().filter(|v| !v.is_empty()) {
            let days = days
                .iter()
                .map(|v| {
                    v.as_u64()
                        .and_then(|i| ["MO", "TU", "WE", "TH", "FR", "SA", "SU"].get(i as usize))
                        .copied()
                        .ok_or(INVALID)
                })
                .collect::<Result<Vec<_>, _>>()?;
            rule.push_str(&format!(";BYDAY={}", days.join(",")));
        }
        event.append_property(Property::new("RRULE", rule));
    }
    Ok((event, zone.map(str::to_owned)))
}
fn timezone(id: &str) -> Result<String, ApiError> {
    if id.chars().any(char::is_control) {
        return Err(INVALID);
    }
    let zone = TimeZone::get(id).map_err(|_| INVALID)?;
    let first = "1900-01-01T00:00:00Z"
        .parse::<Timestamp>()
        .map_err(|_| INVALID)?;
    let last = "2100-01-01T00:00:00Z"
        .parse::<Timestamp>()
        .map_err(|_| INVALID)?;
    let info = zone.to_offset_info(first);
    let mut groups = BTreeMap::<(bool, String, String, String), Vec<String>>::new();
    groups
        .entry((
            info.dst().is_dst(),
            offset(info.offset()),
            offset(info.offset()),
            info.abbreviation().to_owned(),
        ))
        .or_default()
        .push("19000101T000000".into());
    for (index, transition) in zone
        .following(first)
        .take_while(|t| t.timestamp() < last)
        .enumerate()
    {
        if index >= 1000 {
            return Err(INVALID);
        }
        let before = zone.to_offset(
            transition
                .timestamp()
                .checked_sub(jiff::SignedDuration::from_secs(1))
                .map_err(|_| INVALID)?,
        );
        groups
            .entry((
                transition.dst().is_dst(),
                offset(before),
                offset(transition.offset()),
                transition.abbreviation().to_owned(),
            ))
            .or_default()
            .push(compact(before.to_datetime(transition.timestamp())));
    }
    let mut out = format!("BEGIN:VTIMEZONE\r\nTZID:{id}\r\n");
    for ((dst, from, to, name), times) in groups {
        if name.chars().any(char::is_control) {
            return Err(INVALID);
        }
        let kind = if dst { "DAYLIGHT" } else { "STANDARD" };
        out.push_str(&format!("BEGIN:{kind}\r\nDTSTART:{}\r\nTZOFFSETFROM:{from}\r\nTZOFFSETTO:{to}\r\nTZNAME:{name}\r\n",times[0]));
        if times.len() > 1 {
            let dates = format!("RDATE:{}", times[1..].join(","));
            for (index, part) in dates.as_bytes().chunks(74).enumerate() {
                if index > 0 {
                    out.push(' ');
                }
                out.push_str(std::str::from_utf8(part).map_err(|_| INVALID)?);
                out.push_str("\r\n");
            }
        }
        out.push_str(&format!("END:{kind}\r\n"));
    }
    out.push_str("END:VTIMEZONE\r\n");
    Ok(out)
}
pub(crate) fn document(
    row: &Value,
    method: &str,
    status: &str,
    organizer: &str,
    attendees: &[String],
) -> Result<Vec<u8>, ApiError> {
    let payload = &row["payload"];
    let meta = &payload["_invitation"];
    let uid = meta["uid"]
        .as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| format!("{}@lumen.invalid", row["id"].as_str().unwrap_or("")));
    let sequence = meta["sequence"]
        .as_i64()
        .unwrap_or(0)
        .max(row["revision"].as_i64().ok_or(INVALID)? - 1);
    let stamp = row["updated"].as_str().ok_or(INVALID)?;
    let reply = (method == "REPLY").then_some(status);
    let (mut base, zone) = component(payload, &uid, sequence, stamp, organizer, attendees, reply)?;
    if method == "CANCEL" {
        base.append_property(Property::new("STATUS", "CANCELLED"));
    }
    let mut zones = BTreeSet::new();
    if let Some(zone) = zone {
        zones.insert(zone);
    }
    let mut calendar = icalendar::Calendar::empty();
    calendar
        .append_property(Property::new("VERSION", "2.0"))
        .append_property(Property::new("PRODID", "-//Lumen//Calendar//DE"))
        .append_property(Property::new("METHOD", method));
    if let Some(exceptions) = payload["_exceptions"].as_object() {
        for (key, change) in exceptions {
            if change["cancelled"] == true {
                base.append_multi_property(time("EXDATE", key, None)?);
            } else {
                let (mut item, zone) = component(
                    &change["event"],
                    &uid,
                    sequence,
                    stamp,
                    organizer,
                    attendees,
                    reply,
                )?;
                if let Some(zone) = zone {
                    zones.insert(zone);
                }
                item.append_property(time("RECURRENCE-ID", key, None)?);
                calendar.push(item);
            }
        }
    }
    calendar.push(base);
    let mut raw = calendar.to_string();
    let index = raw.rfind("END:VCALENDAR").ok_or(INVALID)?;
    let mut rules = String::new();
    for zone in zones {
        rules.push_str(&timezone(&zone)?);
    }
    raw.insert_str(index, &rules);
    if raw.len() > 262144 {
        return Err(INVALID);
    }
    Ok(raw.into_bytes())
}
