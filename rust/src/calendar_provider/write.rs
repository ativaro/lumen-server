use super::{Client, fields, invalid, unnamed_stay};
use crate::api::ApiError;
use crate::held::Watched as _;
use axum::http::StatusCode;
use jiff::{Timestamp, tz::TimeZone};
use serde_json::{Value, json};

pub(crate) fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Termin geändert, Serie oder Einladung. Im ursprünglichen Kalender prüfen.",
    )
}
pub(crate) fn same_time(left: &Value, right: &Value) -> bool {
    left == right
        || left
            .as_str()
            .and_then(|v| v.parse::<Timestamp>().ok())
            .zip(right.as_str().and_then(|v| v.parse::<Timestamp>().ok()))
            .is_some_and(|(a, b)| a == b)
}
pub(super) fn stamp(value: &Value) -> Result<Value, ApiError> {
    let value = value.as_str().ok_or_else(invalid)?;
    if value.len() == 10 {
        Ok(json!({"dateTime":format!("{value}T00:00:00"),"timeZone":"UTC"}))
    } else {
        let time = value.parse::<Timestamp>().map_err(|_| invalid())?;
        Ok(json!({"dateTime":TimeZone::UTC.to_datetime(time).to_string(),"timeZone":"UTC"}))
    }
}
impl Client {
    fn endpoint(&self, calendar: &str, event: &str) -> Result<reqwest::Url, ApiError> {
        let encode = |s: &str| {
            percent_encoding::utf8_percent_encode(s, percent_encoding::NON_ALPHANUMERIC).to_string()
        };
        let path = format!("/me/calendars/{}/events", encode(calendar));
        let suffix = if event.is_empty() {
            String::new()
        } else {
            format!("/{}", encode(event))
        };
        reqwest::Url::parse(&format!("{}{path}{suffix}", self.base)).map_err(|_| invalid())
    }
    async fn writable(&self, calendar: &str) -> Result<(), ApiError> {
        if self
            .collections()
            .await?
            .iter()
            .any(|v| v["path"] == calendar && v["writable"] == true)
        {
            Ok(())
        } else {
            Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Anbieter-Kalender erlaubt keine Terminänderungen.",
            ))
        }
    }
    pub(crate) async fn prepare(&self, values: &Value) -> Result<Value, ApiError> {
        let calendar = values["calendar"].as_str().ok_or_else(invalid)?;
        let path = values["path"].as_str().ok_or_else(invalid)?;
        self.writable(calendar).await?;
        let mut before = Value::Null;
        let filled;
        let mut values = values;
        if !path.is_empty() {
            let (original, _) = self.page(self.endpoint(calendar, path)?).await?;
            before = fields(false, &original)?;
            filled = unnamed_stay(values, &before);
            values = &filled;
            if before["etag"] != values["etag"]
                || before["recurring"] == true
                || before["invited"] == true
                || before["truncated"] == true
                || (original["isOnlineMeeting"] == true
                    || original.get("onlineMeeting").is_some_and(|v| !v.is_null()))
                    && values["description"] != before["description"]
            {
                return Err(conflict());
            }
        }
        let mut content = json!({
            "subject":values["title"],
            "start":stamp(&values["start"])?,"end":stamp(&values["end"])?,
            "body":{"contentType":"text","content":values["description"]},
            "location":{"displayName":values["location"]},
            "isAllDay":values["start"].as_str().is_some_and(|s| s.len() == 10)
        });
        if before.is_null() {
            let id = values["id"]
                .as_str()
                .and_then(|v| v.parse::<uuid::Uuid>().ok())
                .ok_or_else(invalid)?;
            content["transactionId"] = json!(id.to_string());
        } else {
            for (local, remote) in [
                ("title", "subject"),
                ("description", "body"),
                ("location", "location"),
                ("start", "start"),
                ("end", "end"),
            ] {
                let same = if matches!(local, "start" | "end") {
                    same_time(&before[local], &values[local])
                } else {
                    before[local] == values[local]
                };
                if same {
                    content.as_object_mut().ok_or_else(invalid)?.remove(remote);
                }
            }
            if content.get("start").is_none() && content.get("end").is_none() {
                content
                    .as_object_mut()
                    .ok_or_else(invalid)?
                    .remove("isAllDay");
            }
        }
        let after = ["title", "start", "end", "description", "location"]
            .into_iter()
            .map(|k| (k.to_owned(), values[k].clone()))
            .collect::<serde_json::Map<_, _>>();
        Ok(
            json!({"before":before,"after":after,"calendar":calendar,"path":path,"etag":values["etag"],"content":content,"provider":"microsoft"}),
        )
    }
    pub(crate) async fn apply(&self, payload: &Value) -> Result<u16, ApiError> {
        if payload["provider"] != "microsoft" {
            return Err(conflict());
        }
        let calendar = payload["calendar"].as_str().ok_or_else(invalid)?;
        self.writable(calendar).await?;
        let event = payload["path"].as_str().ok_or_else(invalid)?;
        let url = self.endpoint(calendar, event)?;
        let method = if event.is_empty() {
            reqwest::Method::POST
        } else {
            reqwest::Method::PATCH
        };
        let mut request = self
            .http
            .request(method, url)
            .bearer_auth(&self.token)
            .header("accept", "application/json")
            .header("prefer", "outlook.timezone=\"UTC\"")
            .header("content-type", "application/json")
            .body(serde_json::to_vec(&payload["content"]).map_err(|_| invalid())?);
        if !event.is_empty() {
            request = request.header("If-Match", payload["etag"].as_str().ok_or_else(invalid)?);
        }
        let response = request.watched().send().await.map_err(|_| invalid())?;
        Ok(response.status().as_u16())
    }
}
