use super::{Client, LIMIT, invalid};
use crate::api::ApiError;
use crate::held::Watched as _;
use axum::http::StatusCode;
use futures_util::StreamExt;
use icalendar::{Component, Event, Property};
use jiff::{Timestamp, civil::Date, tz::TimeZone};
use serde_json::{Value, json};

fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Der Termin wurde inzwischen geändert. Bitte neu laden.",
    )
}
fn stamp(value: Timestamp) -> String {
    let value = TimeZone::UTC.to_datetime(value);
    format!(
        "{:04}{:02}{:02}T{:02}{:02}{:02}Z",
        value.year(),
        value.month(),
        value.day(),
        value.hour(),
        value.minute(),
        value.second()
    )
}
fn time(key: &str, value: &Value) -> Result<Property, ApiError> {
    let raw = value.as_str().ok_or_else(invalid)?;
    if raw.len() == 10 {
        let date: Date = raw.parse().map_err(|_| invalid())?;
        let mut property = Property::new(
            key,
            format!("{:04}{:02}{:02}", date.year(), date.month(), date.day()),
        );
        property.add_parameter("VALUE", "DATE");
        Ok(property)
    } else {
        Ok(Property::new(
            key,
            stamp(raw.parse::<Timestamp>().map_err(|_| invalid())?),
        ))
    }
}
fn same_time(original: &Value, requested: &Value) -> Result<bool, ApiError> {
    let old = original.as_str().ok_or_else(invalid)?;
    let new = requested.as_str().ok_or_else(invalid)?;
    if old.len() == 10 || new.len() == 10 {
        return Ok(old == new);
    }
    if let Ok(old) = old.parse::<Timestamp>() {
        return Ok(new.parse::<Timestamp>().is_ok_and(|new| old == new));
    }
    let old = crate::note_capture::local_time(original)?;
    let new = crate::note_capture::local_time(requested)?;
    Ok(old.date == new.date
        && old.time.hour == new.time.hour
        && old.time.minute == new.time.minute
        && old.time.second == new.time.second
        && old.time.microsecond == new.time.microsecond)
}
fn groups(raw: &str) -> Vec<String> {
    let mut groups: Vec<String> = Vec::new();
    for line in raw.split_inclusive('\n') {
        if line.starts_with([' ', '\t'])
            && let Some(previous) = groups.last_mut()
        {
            previous.push_str(line);
        } else {
            groups.push(line.to_owned());
        }
    }
    groups
}
fn key(group: &str) -> String {
    icalendar::parser::unfold(group)
        .split([';', ':', '\r', '\n'])
        .next()
        .unwrap_or("")
        .to_ascii_uppercase()
}
fn edited_document(original: Option<&str>, values: &Value) -> Result<(String, Value), ApiError> {
    let mut event = Event::new();
    let mut replaced = vec!["DTSTAMP", "SUMMARY", "DESCRIPTION", "LOCATION", "SEQUENCE"];
    let mut before = Value::Null;
    let mut sequence = 0_i64;
    let mut keep_times = false;
    if let Some(raw) = original {
        if raw.len() > LIMIT {
            return Err(invalid());
        }
        let unfolded = icalendar::parser::unfold(raw);
        let mut depth = 0usize;
        for line in unfolded.lines() {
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
        let roots = icalendar::parser::read_calendar_simple(&unfolded).map_err(|_| invalid())?;
        if roots.len() != 1 || !roots[0].name.as_str().eq_ignore_ascii_case("VCALENDAR") {
            return Err(invalid());
        }
        let events = roots[0]
            .components
            .iter()
            .filter(|v| v.name.as_str().eq_ignore_ascii_case("VEVENT"))
            .collect::<Vec<_>>();
        if events.len() != 1
            || unfolded
                .lines()
                .filter(|line| line.eq_ignore_ascii_case("BEGIN:VEVENT"))
                .count()
                != 1
        {
            return Err(conflict());
        }
        let source = events[0];
        if source.properties.iter().any(|p| {
            [
                "RRULE",
                "RDATE",
                "EXDATE",
                "RECURRENCE-ID",
                "ATTENDEE",
                "ORGANIZER",
            ]
            .iter()
            .any(|n| p.name.as_str().eq_ignore_ascii_case(n))
        }) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Serien und Einladungen bitte im ursprünglichen Kalender bearbeiten.",
            ));
        }
        let mut fields = crate::calendar_ical::events(raw)?;
        if fields.len() != 1 {
            return Err(invalid());
        }
        before = fields.remove(0);
        keep_times = same_time(&before["start"], &values["start"])?
            && same_time(&before["end"], &values["end"])?;
        sequence = crate::calendar_ical::property(source, "SEQUENCE")?
            .map(|p| p.val.as_str().parse::<i64>())
            .transpose()
            .map_err(|_| invalid())?
            .unwrap_or(0);
    }
    event.add_property("DTSTAMP", stamp(Timestamp::now()));
    event.add_property(
        "SEQUENCE",
        sequence.checked_add(1).ok_or_else(invalid)?.to_string(),
    );
    for (key, field) in [
        ("SUMMARY", "title"),
        ("DESCRIPTION", "description"),
        ("LOCATION", "location"),
    ] {
        match values[field].as_str() {
            Some(text) => {
                event.add_property(key, text);
            }
            // Not named by the change: the event keeps its own line.
            None if original.is_some() && key != "SUMMARY" => replaced.retain(|name| *name != key),
            None => return Err(invalid()),
        }
    }
    if !keep_times {
        event.append_property(time("DTSTART", &values["start"])?);
        event.append_property(time("DTEND", &values["end"])?);
        replaced.extend(["DTSTART", "DTEND", "DURATION"]);
    }
    let document = if let Some(raw) = original {
        let generated = event.try_into_string().map_err(|_| invalid())?;
        let additions = groups(&generated)
            .into_iter()
            .filter(|line| replaced.contains(&key(line).as_str()))
            .collect::<String>();
        let mut output = String::with_capacity(raw.len() + additions.len());
        let mut event_depth = 0usize;
        for group in groups(raw) {
            let unfolded = icalendar::parser::unfold(&group);
            let line = unfolded
                .lines()
                .next()
                .unwrap_or("")
                .trim_end_matches('\r')
                .to_ascii_uppercase();
            if line == "BEGIN:VEVENT" {
                event_depth = 1;
                output.push_str(&group);
                continue;
            }
            if event_depth == 1 && line == "END:VEVENT" {
                output.push_str(&additions);
                output.push_str(&group);
                event_depth = 0;
                continue;
            }
            if event_depth != 1 || !replaced.contains(&key(&group).as_str()) {
                output.push_str(&group);
            }
            if event_depth > 0 && line.starts_with("BEGIN:") {
                event_depth += 1;
            }
            if event_depth > 0 && line.starts_with("END:") {
                event_depth -= 1;
            }
        }
        output
    } else {
        let id = values["id"].as_str().ok_or_else(invalid)?;
        event.add_property("UID", format!("{id}@lumen.invalid"));
        format!(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Lumen Server//Calendar//EN\r\n{}END:VCALENDAR\r\n",
            event.try_into_string().map_err(|_| invalid())?
        )
    };
    let after = crate::calendar_ical::events(&document)?
        .into_iter()
        .next()
        .ok_or_else(invalid)?;
    Ok((document, json!({"before":before,"after":after})))
}

impl Client {
    async fn selected_write(&self, root: &str, requested: &str) -> Result<String, ApiError> {
        let path = self.path(requested)?;
        let calendars = self.collections(root).await?;
        let selected = calendars
            .iter()
            .find(|c| c["path"] == path)
            .ok_or_else(conflict)?;
        if selected["writable"] == false {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Anbieter-Kalender erlaubt keine Terminänderungen.",
            ));
        }
        Ok(path)
    }
    pub(crate) async fn prepare(&self, root: &str, values: &Value) -> Result<Value, ApiError> {
        let calendar = self
            .selected_write(root, values["calendar"].as_str().ok_or_else(invalid)?)
            .await?;
        let given = values["path"].as_str().ok_or_else(invalid)?;
        let etag = values["etag"].as_str().ok_or_else(invalid)?;
        let mut original = None;
        let path = if given.is_empty() {
            format!(
                "{}/{}.ics",
                calendar.trim_end_matches('/'),
                values["id"].as_str().ok_or_else(invalid)?
            )
        } else {
            let path = self.path(given)?;
            if !path.starts_with(&format!("{}/", calendar.trim_end_matches('/')))
                || !etag.starts_with('"')
            {
                return Err(conflict());
            }
            let response = self
                .http
                .get(self.base.join(&path).map_err(|_| invalid())?)
                .header("Authorization", &self.authorization)
                .watched()
                .send()
                .await
                .map_err(|_| invalid())?;
            if response.status() != reqwest::StatusCode::OK
                || response.headers().get("etag").and_then(|v| v.to_str().ok()) != Some(etag)
            {
                return Err(conflict());
            }
            let mut raw = Vec::new();
            let mut stream = response.bytes_stream();
            while let Some(chunk) = stream.next().await {
                let chunk = chunk.map_err(|_| invalid())?;
                if raw.len() + chunk.len() > LIMIT {
                    return Err(invalid());
                }
                raw.extend_from_slice(&chunk);
            }
            original = Some(String::from_utf8(raw).map_err(|_| invalid())?);
            path
        };
        let (document, mut value) = edited_document(original.as_deref(), values)?;
        value["path"] = json!(path);
        value["etag"] = json!(etag);
        value["ics"] = json!(document);
        Ok(value)
    }
    /// The write of an allowed payload, checked against the calendars as they are now and not yet sent.
    pub(crate) async fn write(
        &self,
        root: &str,
        payload: &Value,
    ) -> Result<reqwest::RequestBuilder, ApiError> {
        let path = self.path(payload["path"].as_str().ok_or_else(invalid)?)?;
        if !self.collections(root).await?.iter().any(|calendar| {
            calendar["writable"] != false
                && calendar["path"].as_str().is_some_and(|base| {
                    path.starts_with(&format!("{}/", base.trim_end_matches('/')))
                })
        }) {
            return Err(conflict());
        }
        let etag = payload["etag"].as_str().ok_or_else(invalid)?;
        let document = payload["ics"]
            .as_str()
            .filter(|s| s.len() <= LIMIT)
            .ok_or_else(invalid)?;
        let mut request = self
            .http
            .put(self.base.join(&path).map_err(|_| invalid())?)
            .header("Authorization", &self.authorization)
            .header("Content-Type", "text/calendar; charset=utf-8")
            .body(document.to_owned());
        if etag.is_empty() {
            request = request.header("If-None-Match", "*");
        } else {
            request = request.header("If-Match", etag);
        }
        Ok(request)
    }
}
