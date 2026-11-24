//! Bounded, same-origin Google Calendar and Microsoft Graph transport.
mod write;
use crate::api::ApiError;
use axum::http::StatusCode;
use futures_util::StreamExt;
use jiff::{
    Timestamp,
    civil::Date,
    tz::{Offset, TimeZone},
};
use serde_json::{Value, json};
use std::{collections::BTreeSet, time::Duration};

fn invalid() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Der Kalenderanbieter hat keine gültige, begrenzte Antwort geliefert.",
    )
}
fn large() -> ApiError {
    ApiError(
        StatusCode::PAYLOAD_TOO_LARGE,
        "Kalenderzeitraum zu groß. Zeitraum verkleinern.",
    )
}
pub(crate) struct Client {
    base: reqwest::Url,
    http: reqwest::Client,
    token: String,
    google: bool,
}
impl Client {
    pub(crate) async fn new(provider: &str, token: String) -> Result<Self, ApiError> {
        let (origin, path, google) = match provider {
            "google" => ("https://www.googleapis.com", "/calendar/v3", true),
            "microsoft" => ("https://graph.microsoft.com", "/v1.0", false),
            _ => return Err(invalid()),
        };
        let (base, addresses) =
            crate::service_config::target(&format!("{origin}{path}"), origin, false).await?;
        let http = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .connect_timeout(Duration::from_secs(10))
            .timeout(Duration::from_secs(15))
            .resolve_to_addrs(base.host_str().ok_or_else(invalid)?, &addresses)
            .build()
            .map_err(|_| invalid())?;
        Ok(Self {
            base,
            http,
            token,
            google,
        })
    }
    async fn page(&self, url: reqwest::Url) -> Result<(Value, usize), ApiError> {
        let response = self
            .http
            .get(url)
            .bearer_auth(&self.token)
            .header("accept", "application/json")
            .header("prefer", "outlook.timezone=\"UTC\"")
            .send()
            .await
            .map_err(|_| invalid())?;
        if matches!(response.status().as_u16(), 401 | 403) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Kalenderzugriff beim Anbieter prüfen oder die Kalenderanmeldung erneuern.",
            ));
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
                .get(if self.google { "items" } else { "value" })
                .and_then(Value::as_array)
                .ok_or_else(invalid)?;
            if rows.len() + values.len() > 5000 {
                return Err(large());
            }
            rows.extend(values.iter().cloned());
            let key = if self.google {
                "nextPageToken"
            } else {
                "@odata.nextLink"
            };
            let Some(next) = page.get(key).filter(|v| !v.is_null() && *v != "") else {
                return Ok(rows);
            };
            let next = next.as_str().ok_or_else(invalid)?;
            if self.google {
                if next.len() > 4000 {
                    return Err(invalid());
                }
                let mut pairs = url
                    .query_pairs()
                    .filter(|(k, _)| k != "pageToken")
                    .map(|(k, v)| (k.into_owned(), v.into_owned()))
                    .collect::<Vec<_>>();
                pairs.push(("pageToken".into(), next.into()));
                url.set_query(None);
                url.query_pairs_mut().extend_pairs(pairs);
            } else {
                url = next_page(&original, next)?;
            }
        }
        Err(large())
    }
    pub(crate) async fn collections(&self) -> Result<Vec<Value>, ApiError> {
        let rows = self
            .pages(
                if self.google {
                    "/users/me/calendarList"
                } else {
                    "/me/calendars"
                },
                vec![(
                    if self.google { "maxResults" } else { "$top" },
                    if self.google { "250" } else { "100" }.into(),
                )],
            )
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
            result.push(json!({"path":id,"name":text(&row,if self.google {"summary"} else {"name"},"Kalender",200),
                "writable":if self.google {matches!(row["accessRole"].as_str(),Some("owner"|"writer"))} else {row["canEdit"]==true}}));
        }
        Ok(result)
    }
    pub(crate) async fn events(
        &self,
        calendar: &str,
        start: Date,
        end: Date,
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
        let first = format!("{start}T00:00:00+00:00");
        let last = format!("{end}T00:00:00+00:00");
        let (path, params) = if self.google {
            (
                format!("/calendars/{encoded}/events"),
                vec![
                    ("timeMin", first),
                    ("timeMax", last),
                    ("singleEvents", "true".into()),
                    ("showDeleted", "false".into()),
                    ("maxResults", "2500".into()),
                ],
            )
        } else {
            (
                format!("/me/calendars/{encoded}/calendarView"),
                vec![
                    ("startDateTime", first),
                    ("endDateTime", last),
                    ("$top", "500".into()),
                ],
            )
        };
        self.pages(&path, params)
            .await?
            .into_iter()
            .filter(|v| v["status"] != "cancelled" && v["isCancelled"] != true)
            .map(|v| fields(self.google, &v))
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
fn identity(row: &Value) -> Result<&str, ApiError> {
    row["id"]
        .as_str()
        .filter(|s| !s.is_empty() && s.chars().count() <= 2000)
        .ok_or_else(invalid)
}
fn text(row: &Value, key: &str, default: &str, limit: usize) -> String {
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
fn fields(google: bool, row: &Value) -> Result<Value, ApiError> {
    let id = identity(row)?;
    let start = moment(google, row, "start")?;
    let end = moment(google, row, "end")?;
    if (start.len() == 10) != (end.len() == 10)
        || if start.len() == 10 {
            end <= start
        } else {
            end.parse::<Timestamp>().map_err(|_| invalid())?
                <= start.parse::<Timestamp>().map_err(|_| invalid())?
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
    #[tokio::test]
    #[ignore = "Uses isolated PostgreSQL and verified TLS fixture through test_rust_calendar_provider.py"]
    async fn calendar_provider_contract() {
        let _ = rustls::crypto::ring::default_provider().install_default();
        let fixture: Value = serde_json::from_slice(
            &std::fs::read(std::env::var("LUMEN_RUST_TEST_FIXTURE").unwrap()).unwrap(),
        )
        .unwrap();
        crate::calendar_oauth::test_contract(&fixture).await;
        let google = fixture["provider"] == "google";
        for case in fixture["fields"].as_array().unwrap() {
            assert_eq!(
                fields(google, &case["raw"])
                    .unwrap_or_else(|_| panic!("provider event rejected"))
                    .to_string(),
                case["expected"].to_string()
            );
        }
        assert!(fields(google, &fixture["bad"]).is_err());
        let base = reqwest::Url::parse(fixture["base"].as_str().unwrap()).unwrap();
        assert_eq!(base.scheme(), "https");
        assert!(base.host_str().unwrap().parse::<std::net::IpAddr>().is_ok());
        let client = Client {
            base,
            http: reqwest::Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .timeout(Duration::from_secs(5))
                .build()
                .unwrap(),
            token: "synthetic-access".into(),
            google,
        };
        assert_eq!(
            json!(
                client
                    .collections()
                    .await
                    .unwrap_or_else(|_| panic!("provider list rejected"))
            ),
            fixture["collections"]
        );
        assert_eq!(
            json!(
                client
                    .events(
                        "private",
                        "2026-11-02".parse().unwrap(),
                        "2026-11-03".parse().unwrap()
                    )
                    .await
                    .unwrap_or_else(|_| panic!("provider events rejected"))
            ),
            fixture["events"]
        );
        for case in fixture["preparations"].as_array().unwrap() {
            let value = client
                .prepare(&case["values"])
                .await
                .unwrap_or_else(|_| panic!("provider preparation rejected"));
            assert_eq!(value, case["expected"]);
            assert!(matches!(
                client
                    .apply(&value)
                    .await
                    .unwrap_or_else(|_| panic!("provider write rejected")),
                200 | 201
            ));
        }
        for path in ["recurring", "invited"] {
            let mut value = fixture["preparations"][1]["values"].clone();
            value["path"] = json!(path);
            assert!(client.prepare(&value).await.is_err());
        }
        let mut value = fixture["preparations"][1]["expected"].clone();
        value["path"] = json!("rejected");
        assert_eq!(
            client
                .apply(&value)
                .await
                .unwrap_or_else(|_| panic!("provider conflict rejected")),
            412
        );
        for fault in [
            "redirect",
            "auth",
            "malformed",
            "oversized",
            "loop",
            "escape",
        ] {
            assert!(
                client
                    .pages("/fault", vec![("fault", fault.into())])
                    .await
                    .is_err(),
                "provider boundary accepted: {fault}"
            );
        }
    }
}
