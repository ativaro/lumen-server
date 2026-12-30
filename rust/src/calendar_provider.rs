//! Bounded, same-origin Microsoft Graph transport, and one shape for its events and Google's
//! (`crate::calendar_google` reads those over the person's connection).
mod write;
use crate::api::ApiError;
use crate::held::Watched as _;
use axum::http::StatusCode;
use futures_util::StreamExt;
use jiff::{
    Timestamp,
    civil::Date,
    tz::{Offset, TimeZone},
};
use serde_json::{Value, json};
use std::{collections::BTreeSet, time::Duration};
pub(crate) use write::{conflict, same_time};

/// Nobody answers there, or it says itself that it cannot now: later it may.
pub(crate) fn away() -> ApiError {
    ApiError(StatusCode::BAD_GATEWAY, crate::mcp_transport::AWAY)
}
pub(crate) const SIGN_IN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Kalenderzugriff beim Anbieter prüfen oder die Kalenderanmeldung erneuern.",
);

pub(crate) fn invalid() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Der Kalenderanbieter hat keine gültige, begrenzte Antwort geliefert.",
    )
}
pub(crate) fn large() -> ApiError {
    ApiError(
        StatusCode::PAYLOAD_TOO_LARGE,
        "Kalenderzeitraum zu groß. Zeitraum verkleinern.",
    )
}
pub(crate) struct Client {
    base: reqwest::Url,
    http: reqwest::Client,
    token: String,
}
impl Client {
    pub(crate) async fn new(token: String) -> Result<Self, ApiError> {
        let origin = "https://graph.microsoft.com";
        let address = format!("{origin}/v1.0");
        // Debug builds only: the tests' stand-in for Microsoft answers, as for its sign-in.
        let stand_in = crate::inbox_calendar::provider_url(address.clone());
        let (base, addresses) = if stand_in != address {
            (
                reqwest::Url::parse(&stand_in).map_err(|_| invalid())?,
                vec![],
            )
        } else {
            crate::service_config::target(&address, origin, false).await?
        };
        let http = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .connect_timeout(Duration::from_secs(10))
            .timeout(Duration::from_secs(15))
            .resolve_to_addrs(base.host_str().ok_or_else(invalid)?, &addresses)
            .build()
            .map_err(|_| invalid())?;
        Ok(Self { base, http, token })
    }
    async fn page(&self, url: reqwest::Url) -> Result<(Value, usize), ApiError> {
        let response = self
            .http
            .get(url)
            .bearer_auth(&self.token)
            .header("accept", "application/json")
            .header("prefer", "outlook.timezone=\"UTC\"")
            .watched()
            .send()
            .await
            .map_err(|_| away())?;
        if matches!(response.status().as_u16(), 401 | 403) {
            return Err(SIGN_IN);
        }
        if response.status() == 429 || response.status().is_server_error() {
            return Err(away());
        }
        if response.status() != reqwest::StatusCode::OK {
            return Err(invalid());
        }
        let mut bytes = Vec::new();
        let mut stream = response.bytes_stream();
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| invalid())?;
            if bytes.len() + chunk.len() > 4 * 1024 * 1024 {
                return Err(large());
            }
            bytes.extend_from_slice(&chunk);
        }
        Ok((
            serde_json::from_slice(&bytes).map_err(|_| invalid())?,
            bytes.len(),
        ))
    }
    async fn pages(&self, path: &str, params: Vec<(&str, String)>) -> Result<Vec<Value>, ApiError> {
        let original =
            reqwest::Url::parse(&format!("{}{path}", self.base)).map_err(|_| invalid())?;
        let mut url = original.clone();
        url.query_pairs_mut().extend_pairs(params);
        let (mut rows, mut seen, mut bytes) = (vec![], BTreeSet::new(), 0);
        for _ in 0..25 {
            if !seen.insert(url.to_string()) {
                return Err(invalid());
            }
            let (page, size) = self.page(url.clone()).await?;
            bytes += size;
            if bytes > 8 * 1024 * 1024 {
                return Err(large());
            }
            let values = page
                .get("value")
                .and_then(Value::as_array)
                .ok_or_else(invalid)?;
            if rows.len() + values.len() > 5000 {
                return Err(large());
            }
            rows.extend(values.iter().cloned());
            let next = page.get("@odata.nextLink");
            let Some(next) = next.filter(|v| !v.is_null() && *v != "") else {
                return Ok(rows);
            };
            url = next_page(&original, next.as_str().ok_or_else(invalid)?)?;
        }
        Err(large())
    }
    pub(crate) async fn collections(&self) -> Result<Vec<Value>, ApiError> {
        let rows = self
            .pages("/me/calendars", vec![("$top", "100".into())])
            .await?;
        if rows.len() > 500 {
            return Err(large());
        }
        let mut result = vec![];
        for row in rows {
            let id = identity(&row)?;
            if row["deleted"] == true {
                continue;
            }
            result.push(json!({"path":id,"name":text(&row,"name","Kalender",200),"writable":row["canEdit"]==true}));
        }
        Ok(result)
    }
    pub(crate) async fn events(
        &self,
        calendar: &str,
        start: Date,
        end: Date,
        skipped: &mut u64,
    ) -> Result<Vec<Value>, ApiError> {
        if !self
            .collections()
            .await?
            .iter()
            .any(|v| v["path"] == calendar)
        {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Kalender beim Anbieter nicht verfügbar.",
            ));
        }
        let encoded =
            percent_encoding::utf8_percent_encode(calendar, percent_encoding::NON_ALPHANUMERIC);
        self.pages(
            &format!("/me/calendars/{encoded}/calendarView"),
            vec![
                ("startDateTime", format!("{start}T00:00:00+00:00")),
                ("endDateTime", format!("{end}T00:00:00+00:00")),
                ("$top", "500".into()),
            ],
        )
        .await?
        .into_iter()
        .filter(|v| v["status"] != "cancelled" && v["isCancelled"] != true)
        .map(|v| fields(false, &v))
        .filter(|item| readable(item, skipped))
        .collect()
    }
}
fn next_page(original: &reqwest::Url, value: &str) -> Result<reqwest::Url, ApiError> {
    if value.len() > 10000 || value.contains(['\\', '\r', '\n', '\0']) {
        return Err(invalid());
    }
    let url = reqwest::Url::parse(value).map_err(|_| invalid())?;
    if url.origin() != original.origin()
        || url.path() != original.path()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.fragment().is_some()
    {
        return Err(invalid());
    }
    Ok(url)
}
/// Only row conversion errors count. Failure to read a page still fails the entire request.
pub(crate) fn readable(event: &Result<Value, ApiError>, skipped: &mut u64) -> bool {
    *skipped += u64::from(event.is_err());
    event.is_ok()
}
pub(crate) fn identity(row: &Value) -> Result<&str, ApiError> {
    row["id"]
        .as_str()
        .filter(|s| !s.is_empty() && s.chars().count() <= 2000)
        .ok_or_else(invalid)
}
pub(crate) fn text(row: &Value, key: &str, default: &str, limit: usize) -> String {
    row[key]
        .as_str()
        .unwrap_or(default)
        .chars()
        .take(limit)
        .collect()
}
fn moment(google: bool, row: &Value, key: &str) -> Result<String, ApiError> {
    let value = &row[key];
    if google && value.get("date").is_some() || !google && row["isAllDay"] == true {
        let s = value[if google { "date" } else { "dateTime" }]
            .as_str()
            .ok_or_else(invalid)?;
        let s = if google {
            s
        } else {
            s.get(..10).ok_or_else(invalid)?
        };
        let date = s.parse::<Date>().map_err(|_| invalid())?;
        if date.year() < 1 {
            return Err(invalid());
        }
        return Ok(date.to_string());
    }
    let s = value["dateTime"].as_str().ok_or_else(invalid)?;
    let parsed = crate::note_capture::local_time(&json!(s)).map_err(|_| invalid())?;
    let (stamp, offset) = if let Some(seconds) = parsed.time.tz_offset {
        let offset = Offset::from_seconds(seconds).map_err(|_| invalid())?;
        (s.parse::<Timestamp>().map_err(|_| invalid())?, offset)
    } else if !google && value["timeZone"] == "UTC" {
        (
            s.parse::<jiff::civil::DateTime>()
                .map_err(|_| invalid())?
                .to_zoned_datetime(TimeZone::UTC)
                .map_err(|_| invalid())?
                .timestamp(),
            Offset::UTC,
        )
    } else {
        return Err(invalid());
    };
    Ok(crate::calendar_recurrence::iso(stamp, offset))
}
/// The description and location a change of a stored event does not name are the event's own.
pub(crate) fn unnamed_stay(values: &Value, before: &Value) -> Value {
    let mut values = values.clone();
    for key in ["description", "location"] {
        if values[key].is_null() {
            values[key] = before[key].clone();
        }
    }
    values
}
pub(crate) fn fields(google: bool, row: &Value) -> Result<Value, ApiError> {
    let id = identity(row)?;
    let start = moment(google, row, "start")?;
    let end = moment(google, row, "end")?;
    if (start.len() == 10) != (end.len() == 10)
        || if start.len() == 10 {
            end <= start
        } else {
            // One without a duration is an appointment too, as in a CalDAV calendar.
            end.parse::<Timestamp>().map_err(|_| invalid())?
                < start.parse::<Timestamp>().map_err(|_| invalid())?
        }
    {
        return Err(invalid());
    }
    let raw = if google {
        row["description"].as_str().unwrap_or("")
    } else {
        row["body"]["content"]
            .as_str()
            .or_else(|| row["bodyPreview"].as_str())
            .unwrap_or("")
    };
    let description = if !google
        && row["body"]["contentType"]
            .as_str()
            .is_some_and(|s| s.eq_ignore_ascii_case("html"))
    {
        crate::mail_html::extract(raw).0.trim().to_owned()
    } else {
        raw.to_owned()
    };
    let people = row
        .get("attendees")
        .filter(|v| !v.is_null())
        .map(|v| v.as_array().ok_or_else(invalid))
        .transpose()?
        .cloned()
        .unwrap_or_default();
    let attendees = people
        .iter()
        .take(100)
        .map(|v| {
            if google {
                text(v, "email", "", 320)
            } else {
                text(&v["emailAddress"], "address", "", 320)
            }
        })
        .collect::<Vec<_>>();
    Ok(
        json!({"path":id,"etag":text(row,if google {"etag"} else {"@odata.etag"},"",500),
        "uid":text(row,if google {"iCalUID"} else {"iCalUId"},"",1000),
        "title":text(row,if google {"summary"} else {"subject"},"Termin",500),"start":start,"end":end,
        "description":description.chars().take(12000).collect::<String>(),"truncated":description.chars().count()>12000,
        "location":if google {text(row,"location","",500)}else{text(&row["location"],"displayName","",500)},
        "recurring":if google {row["recurringEventId"].as_str().is_some_and(|v|!v.is_empty()) || !row["recurrence"].is_null() && row["recurrence"]!=json!([])}else{row["type"].as_str().is_some_and(|v|v!="singleInstance")},
        "invited":!people.is_empty(),"attendees":attendees,"busy":if google {row["transparency"]!="transparent"}else{row["showAs"]!="free"}}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn continuation_cannot_change_destination_or_repeat_another_resource() {
        let original = reqwest::Url::parse(
            "https://graph.microsoft.com/v1.0/me/calendars/private/calendarView",
        )
        .unwrap();
        assert!(next_page(&original, &format!("{original}?$skiptoken=next")).is_ok());
        for value in [
            "https://attacker.test/v1.0/me/calendars/private/calendarView",
            "https://graph.microsoft.com/v1.0/me/messages",
            "https://user@graph.microsoft.com/v1.0/me/calendars/private/calendarView",
            "https://graph.microsoft.com:444/v1.0/me/calendars/private/calendarView",
            "https://graph.microsoft.com/v1.0/me/calendars/private/calendarView#x",
        ] {
            assert!(next_page(&original, value).is_err());
        }
    }
    #[test]
    fn only_what_a_change_leaves_out_is_taken_from_the_event() {
        let before = json!({"description":"Karte","location":"Praxis"});
        let values = unnamed_stay(&json!({"description":null,"location":""}), &before);
        assert_eq!(values, json!({"description":"Karte","location":""}));
    }
    /// Both providers' events in the one shape, and the times a Microsoft change is written with.
    #[test]
    fn events_of_both_providers_take_one_shape() {
        let google = json!({"id":"g","iCalUID":"g","summary":"Alex","start":{"date":"2026-11-02"},"end":{"date":"2026-11-03"},"transparency":"transparent","recurringEventId":"series"});
        let microsoft = json!({"id":"m","@odata.etag":"W/\"1\"","subject":"Sam","start":{"dateTime":"2026-11-02T09:00:00.0000000","timeZone":"UTC"},"end":{"dateTime":"2026-11-02T10:00:00.0000000","timeZone":"UTC"},"body":{"contentType":"text","content":"Notiz"},"attendees":[{"emailAddress":{"address":"a@example.test"}}]});
        let read = |google, row| fields(google, row).unwrap_or_else(|_| panic!("event"));
        let (g, m) = (read(true, &google), read(false, &microsoft));
        assert_eq!(
            (&g["start"], &g["busy"], &g["recurring"]),
            (&json!("2026-11-02"), &json!(false), &json!(true))
        );
        assert_eq!(
            (&m["start"], &m["etag"], &m["invited"], &m["description"]),
            (
                &json!("2026-11-02T09:00:00+00:00"),
                &json!("W/\"1\""),
                &json!(true),
                &json!("Notiz")
            )
        );
        let written = write::stamp(&json!("2026-11-02T10:00:00+01:00")).map_err(|_| ());
        assert_eq!(
            written,
            Ok(json!({"dateTime":"2026-11-02T09:00:00","timeZone":"UTC"}))
        );
    }
}
