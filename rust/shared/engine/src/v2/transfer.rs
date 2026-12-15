//! Transfer one root conversation between fresh in-memory engine processes.
//! The caller authenticates the stored bytes and rechecks authority before import.
use super::{Client, Error, FAILED, Method, StatusCode, Value, check_owner, list, segment, string};
use std::collections::HashSet;

// Applies only to the dedicated export response and import body.
pub const TRANSFER_LIMIT: usize = 128 * 1024 * 1024;

/// No Debug or automatic serialization: conversation data must never enter diagnostics.
pub struct SessionSnapshot(Value);

impl SessionSnapshot {
    fn checked(sid: &str, data: Value) -> Result<Self, Error> {
        let info = &data["info"];
        if data.as_object().ok_or(FAILED)?.len() != 2
            || !sid.starts_with("ses_")
            || string(&info["id"])? != sid
            || !info["parentID"].is_null()
        {
            return Err(FAILED);
        }
        for field in [
            &info["agent"],
            &info["projectID"],
            &info["model"]["id"],
            &info["model"]["providerID"],
            &info["location"]["directory"],
        ] {
            string(field)?;
        }
        list(&info["permissions"])?;
        let mut ids = HashSet::new();
        for row in list(&data["messages"])? {
            let id = string(&row["id"])?;
            check_owner(row, sid, id)?;
            if !ids.insert(id) {
                return Err(FAILED);
            }
            let parts = match string(&row["type"])? {
                "assistant" if row["error"].is_null() => Some(&row["content"]),
                "user" => row.get("files"),
                _ => None,
            };
            if let Some(parts) = parts {
                for part in list(parts)? {
                    check_owner(part, sid, id)?;
                }
            }
        }
        Ok(Self(data))
    }

    /// Check the expected session again after the caller authenticated the stored envelope.
    pub fn decode(sid: &str, bytes: &[u8]) -> Result<Self, Error> {
        if bytes.len() > TRANSFER_LIMIT {
            return Err(FAILED);
        }
        Self::checked(sid, serde_json::from_slice(bytes).map_err(|_| FAILED)?)
    }

    pub fn encode(&self) -> Result<Vec<u8>, Error> {
        let bytes = serde_json::to_vec(&self.0).map_err(|_| FAILED)?;
        if bytes.len() > TRANSFER_LIMIT {
            return Err(FAILED);
        }
        Ok(bytes)
    }

    /// The owner checks model, agent, location and permission rules against its current policy.
    pub fn info(&self) -> &Value {
        &self.0["info"]
    }

    /// Project an authenticated export with the same filtering as live messages.
    pub fn messages(&self) -> Result<Value, Error> {
        super::project_messages(
            string(&self.info()["id"])?,
            list(&self.0["messages"])?.iter(),
        )
    }

    fn matches_info(&self, mut actual: Value) -> bool {
        // Import advances updated and clears the busy timestamp of an in-flight
        // process. A replacement timestamp, null or any other change is not a reset.
        if self.info()["time"]["busy"].is_u64()
            && actual["time"]
                .as_object()
                .is_some_and(|t| !t.contains_key("busy"))
        {
            actual["time"]["busy"] = self.info()["time"]["busy"].clone();
        }
        if actual["time"]["updated"].is_u64() {
            actual["time"]["updated"] = self.info()["time"]["updated"].clone();
        }
        &actual == self.info()
    }
}

impl Client {
    pub async fn export_session(&self, sid: &str) -> Result<SessionSnapshot, Error> {
        if !self.is_v2() || !sid.starts_with("ses_") {
            return Err(FAILED);
        }
        let path = format!("/api/experimental/session/{}/export", segment(sid));
        let answer = self
            .exchange_bytes(Method::GET, &path, None, TRANSFER_LIMIT)
            .await?;
        SessionSnapshot::checked(sid, answer.json()?["data"].take())
    }

    /// Only on a new, exclusively owned process. Any error requires discarding that process.
    pub async fn import_session(&self, sid: &str, saved: &SessionSnapshot) -> Result<(), Error> {
        if !self.is_v2() || saved.info()["id"] != sid {
            return Err(FAILED);
        }
        let path = format!("/api/session/{}", segment(sid));
        let check = self.wire(Method::GET, &path, None).await?;
        if check.status != StatusCode::NOT_FOUND {
            return Err(FAILED);
        }
        let missing: Value = serde_json::from_slice(&check.body).map_err(|_| FAILED)?;
        if missing["_tag"] != "SessionNotFoundError" || missing["sessionID"] != sid {
            return Err(FAILED);
        }
        let ack = self
            .exchange_bytes(
                Method::POST,
                "/api/experimental/session/import",
                Some(saved.encode()?),
                self.limit,
            )
            .await?;
        if !saved.matches_info(ack.json()?["data"].take()) {
            return Err(FAILED);
        }
        let mut restored = self.export_session(sid).await?;
        if !saved.matches_info(restored.0["info"].take())
            || restored.0["messages"] != saved.0["messages"]
        {
            return Err(FAILED);
        }
        Ok(())
    }
}
