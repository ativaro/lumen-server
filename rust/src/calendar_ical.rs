//! Expanded iCalendar values; recurrence remains the CalDAV server's responsibility.
use crate::api::ApiError;
use axum::http::StatusCode;
use icalendar::parser::{Component, Property};
use jiff::{
    Span,
    civil::{Date, DateTime},
    tz::TimeZone,
};
use serde_json::{Value, json};
fn invalid() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Der Kalender enthält ungültige oder nicht expandierte Termine.",
    )
}
fn property<'a>(
    event: &'a Component<'a>,
    name: &str,
) -> Result<Option<&'a Property<'a>>, ApiError> {
    let mut values = event
        .properties
        .iter()
        .filter(|p| p.name.as_str().eq_ignore_ascii_case(name));
    let first = values.next();
    if values.next().is_some() {
        return Err(invalid());
    }
    Ok(first)
}
fn text(event: &Component<'_>, name: &str, limit: usize) -> Result<String, ApiError> {
    Ok(property(event, name)?
        .map(|p| p.val.as_str().chars().take(limit).collect())
        .unwrap_or_default())
}
enum Moment {
    Date(Date),
    Time(DateTime, Option<TimeZone>),
}
impl Moment {
    fn value(&self) -> Result<String, ApiError> {
        match self {
            Self::Date(value) => Ok(value.to_string()),
            Self::Time(value, None) => Ok(value.to_string()),
            Self::Time(value, Some(zone)) => {
                let zoned = value.to_zoned(zone.clone()).map_err(|_| invalid())?;
                if zoned.datetime() != *value {
                    return Err(invalid());
                }
                Ok(crate::calendar_recurrence::iso(
                    zoned.timestamp(),
                    zoned.offset(),
                ))
            }
        }
    }
    fn add(&self, span: Span) -> Result<Self, ApiError> {
        match self {
            Self::Date(v) => Ok(Self::Date(v.checked_add(span).map_err(|_| invalid())?)),
            Self::Time(v, z) => Ok(Self::Time(
                v.checked_add(span).map_err(|_| invalid())?,
                z.clone(),
            )),
        }
    }
}
fn moment(p: &Property<'_>) -> Result<Moment, ApiError> {
    let value = p.val.as_str();
    let raw = value.strip_suffix('Z').unwrap_or(value);
    if !matches!(raw.len(), 8 | 15) || !raw.is_ascii() {
        return Err(invalid());
    }
    let date = format!("{}-{}-{}", &raw[..4], &raw[4..6], &raw[6..8]);
    if raw.len() == 8 {
        return Ok(Moment::Date(date.parse().map_err(|_| invalid())?));
    }
    if raw.as_bytes()[8] != b'T' {
        return Err(invalid());
    }
    let civil = format!("{date}T{}:{}:{}", &raw[9..11], &raw[11..13], &raw[13..15])
        .parse()
        .map_err(|_| invalid())?;
    let zone = if value.ends_with('Z') {
        Some(TimeZone::UTC)
    } else {
        p.params
            .iter()
            .find(|p| p.key.as_str().eq_ignore_ascii_case("TZID"))
            .map(|p| {
                TimeZone::get(p.val.as_ref().ok_or_else(invalid)?.as_str()).map_err(|_| invalid())
            })
            .transpose()?
    };
    Ok(Moment::Time(civil, zone))
}
pub(crate) fn events(raw: &str) -> Result<Vec<Value>, ApiError> {
    if raw.len() > 4 * 1024 * 1024 {
        return Err(invalid());
    }
    let raw = icalendar::parser::unfold(raw);
    let mut depth = 0usize;
    for line in raw.lines() {
        if line.to_ascii_uppercase().starts_with("BEGIN:") {
            depth += 1;
            if depth > 32 {
                return Err(invalid());
            }
        }
        if line.to_ascii_uppercase().starts_with("END:") {
            depth = depth.checked_sub(1).ok_or_else(invalid)?;
        }
    }
    if depth != 0 {
        return Err(invalid());
    }
    let roots = icalendar::parser::read_calendar_simple(&raw).map_err(|_| invalid())?;
    let mut result = vec![];
    for calendar in roots {
        if !calendar.name.as_str().eq_ignore_ascii_case("VCALENDAR") {
            return Err(invalid());
        }
        for event in calendar
            .components
            .iter()
            .filter(|c| c.name.as_str().eq_ignore_ascii_case("VEVENT"))
        {
            if property(event, "RRULE")?.is_some() || property(event, "RDATE")?.is_some() {
                return Err(invalid());
            }
            let start = moment(property(event, "DTSTART")?.ok_or_else(invalid)?)?;
            let end = if let Some(p) = property(event, "DTEND")? {
                moment(p)?
            } else {
                let duration = property(event, "DURATION")?
                    .map(|p| p.val.as_str().parse::<Span>().map_err(|_| invalid()))
                    .transpose()?
                    .unwrap_or_else(|| match start {
                        Moment::Date(_) => Span::new().days(1),
                        _ => Span::new(),
                    });
                if duration.get_years() != 0 || duration.get_months() != 0 {
                    return Err(invalid());
                }
                start.add(duration)?
            };
            let recurrence = property(event, "RECURRENCE-ID")?;
            let mut value = json!({"uid":text(event,"UID",500)?,"title":text(event,"SUMMARY",500)?,"start":start.value()?,"end":end.value()?,"description":text(event,"DESCRIPTION",12000)?,"location":text(event,"LOCATION",500)?,"recurring":recurrence.is_some()||event.properties.iter().any(|p|p.name.as_str().eq_ignore_ascii_case("EXDATE")),"invited":event.properties.iter().any(|p|p.name.as_str().eq_ignore_ascii_case("ATTENDEE")||p.name.as_str().eq_ignore_ascii_case("ORGANIZER")),"busy":!text(event,"TRANSP",100)?.eq_ignore_ascii_case("TRANSPARENT")});
            if let Some(p) = recurrence {
                value["occurrence_key"] = json!(moment(p)?.value()?);
            }
            result.push(value);
            if result.len() > 500 {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Zu viele Termine. Bitte einen kürzeren Zeitraum wählen.",
                ));
            }
        }
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn event(fields: &str) -> String {
        format!(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:sample\r\n{fields}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
    }
    #[test]
    fn text_unfolding_and_date_only_end() {
        let rows=events(&event("DTSTART;VALUE=DATE:20261029\r\nSUMMARY:Grüsse\\, Welt\r\n  und mehr\r\nDESCRIPTION:Erste\\nZweite\\\\Zeile")).map_err(|e|e.0).unwrap();
        assert_eq!(rows[0]["title"], "Grüsse, Welt und mehr");
        assert_eq!(rows[0]["description"], "Erste\nZweite\\Zeile");
        assert_eq!(rows[0]["start"], "2026-10-29");
        assert_eq!(rows[0]["end"], "2026-10-30");
    }
    #[test]
    fn duration_and_explicit_zone_cross_dst() {
        let rows = events(&event(
            "DTSTART;TZID=Europe/Zurich:20261025T013000\r\nDURATION:PT2H",
        ))
        .map_err(|e| e.0)
        .unwrap();
        assert_eq!(rows[0]["start"], "2026-10-25T01:30:00+02:00");
        assert_eq!(rows[0]["end"], "2026-10-25T03:30:00+01:00");
    }
    #[test]
    fn repeated_exclusions_and_case_insensitive_attendees() {
        let rows=events(&event("DTSTART:20261029T100000Z\r\nEXDATE:20261030T100000Z\r\nEXDATE:20261031T100000Z\r\nattendee:mailto:person@example.test")).map_err(|e|e.0).unwrap();
        assert_eq!(rows[0]["recurring"], true);
        assert_eq!(rows[0]["invited"], true);
    }
    #[test]
    fn rejects_unexpanded_or_invalid_dates() {
        for fields in [
            "DTSTART:20261029T100000Z\r\nRRULE:FREQ=DAILY",
            "DTSTART:20260230T100000Z",
            "DTSTART;TZID=Europe/Zurich:20260329T023000",
        ] {
            assert!(events(&event(fields)).is_err());
        }
        assert!(
            events(&format!(
                "{}{}",
                "BEGIN:VCALENDAR\r\n".repeat(33),
                "END:VCALENDAR\r\n".repeat(33)
            ))
            .is_err()
        );
    }
}
