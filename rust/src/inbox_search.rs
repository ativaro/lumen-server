//! Typed provider search keeps folder/UID cursors opaque and message publication atomic.
use crate::{
    access::Database,
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Uri},
};
use base64::Engine;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use uuid::Uuid;

#[derive(Deserialize, Serialize, Default)]
#[serde(default, deny_unknown_fields)]
pub(crate) struct Search {
    pub query: String,
    sender: String,
    recipient: String,
    after_date: Option<String>,
    before_date: Option<String>,
    status: Option<String>,
    flagged: bool,
    pub folder: Option<String>,
    cursor: Option<String>,
}
pub(crate) struct Resume {
    pub folder: String,
    pub before: Option<u32>,
    pub validity: Option<u32>,
}
impl Search {
    pub(crate) fn criteria(&self) -> Result<String, ApiError> {
        for (value, max) in [
            (&self.query, 300),
            (&self.sender, 254),
            (&self.recipient, 254),
        ] {
            if value.chars().count() > max || value.chars().any(|c| c < ' ') {
                return Err(invalid());
            }
        }
        if let Some(folder) = &self.folder {
            crate::mail_transport::mailbox_name(folder).map_err(|_| invalid())?;
        }
        let date = |v: &Option<String>| {
            v.as_deref()
                .map(|v| v.parse::<jiff::civil::Date>().map_err(|_| invalid()))
                .transpose()
        };
        let after = date(&self.after_date)?;
        let before = date(&self.before_date)?;
        if [after, before].into_iter().flatten().any(|v| v.year() < 1) {
            return Err(invalid());
        }
        if after.is_some_and(|a| before.is_some_and(|b| a >= b)) {
            return Err(invalid());
        }
        let mut criteria = Vec::new();
        for (name, value) in [("FROM", &self.sender), ("TO", &self.recipient)] {
            if !value.is_empty() {
                criteria.push(format!(
                    "{name} \"{}\"",
                    value.replace('\\', "\\\\").replace('"', "\\\"")
                ));
            }
        }
        for (name, value) in [("SINCE", after), ("BEFORE", before)] {
            if let Some(value) = value {
                let months = [
                    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                    "Dec",
                ];
                criteria.push(format!(
                    "{name} {:02}-{}-{}",
                    value.day(),
                    months[value.month() as usize - 1],
                    value.year()
                ));
            }
        }
        match self.status.as_deref().unwrap_or("any") {
            "any" => {}
            "read" => criteria.push("SEEN".into()),
            "unread" => criteria.push("UNSEEN".into()),
            _ => return Err(invalid()),
        }
        if self.flagged {
            criteria.push("FLAGGED".into());
        }
        Ok(criteria.join(" "))
    }
    pub(crate) fn resume(&self) -> Result<Option<Resume>, ApiError> {
        let Some(value) = &self.cursor else {
            return Ok(None);
        };
        if value.is_empty() {
            return Ok(None);
        }
        if value.len() > 2200 {
            return Err(invalid());
        }
        use base64::engine::{DecodePaddingMode, GeneralPurpose, GeneralPurposeConfig};
        let raw = GeneralPurpose::new(
            &base64::alphabet::URL_SAFE,
            GeneralPurposeConfig::new().with_decode_padding_mode(DecodePaddingMode::Indifferent),
        )
        .decode(value)
        .map_err(|_| invalid())?;
        let parsed = crate::mcp_frames::json(&raw).map_err(|_| invalid())?;
        let values = parsed
            .as_array()
            .filter(|v| v.len() == 3)
            .ok_or_else(invalid)?;
        let folder = values[0].as_str().ok_or_else(invalid)?.to_owned();
        crate::mail_transport::mailbox_name(&folder).map_err(|_| invalid())?;
        let before = if values[1].is_null() {
            None
        } else {
            Some(
                values[1]
                    .as_u64()
                    .and_then(|v| u32::try_from(v).ok())
                    .filter(|v| *v >= 2)
                    .ok_or_else(invalid)?,
            )
        };
        let validity = if values[2].is_null() {
            None
        } else {
            Some(
                values[2]
                    .as_str()
                    .and_then(|v| v.parse::<u32>().ok())
                    .filter(|v| *v > 0)
                    .ok_or_else(invalid)?,
            )
        };
        Ok(Some(Resume {
            folder,
            before,
            validity,
        }))
    }
}
pub(crate) async fn search(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    uri: Uri,
    Query(options): Query<Search>,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    options.criteria()?;
    options.resume()?;
    let (mut tx, _, mut result) = crate::mail_folders::request(
        &db,
        &headers,
        id,
        crate::mail_folders::Read::Search(options),
    )
    .await?;
    crate::mail_messages::remember(
        &mut tx,
        id,
        result["messages"].as_array_mut().ok_or_else(invalid)?,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(result))
}
