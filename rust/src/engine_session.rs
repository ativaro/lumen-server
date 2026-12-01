//! One response owns its session permissions, connection checks and bounded cleanup.
use crate::{
    api::{ApiError, invalid},
    engine_process::Engine,
    engine_response::{Observer, TIMEOUT},
};
use axum::http::{Method, StatusCode};
use serde_json::{Value, json};
use std::time::Duration;
use tokio::time::Instant;

pub(crate) struct Setup {
    pub title: String,
    pub native: bool,
    pub learning: bool,
    pub ephemeral: bool,
    pub remote: Vec<String>,
    /// The session of an earlier exchange of this run: it continues there, no new one is made.
    pub resume: Option<String>,
}

/// The session a run continues in is gone. The run ends: a new start could repeat what it did.
const GONE: ApiError = ApiError(StatusCode::CONFLICT, crate::taskexec_resume::NO_SESSION);

pub(crate) fn id(value: &Value) -> Result<String, ApiError> {
    value
        .as_str()
        .filter(|v| {
            !v.is_empty()
                && v.len() <= 512
                && !matches!(*v, "." | "..")
                && !v.chars().any(|c| c.is_control() || matches!(c, '/' | '\\'))
        })
        .map(str::to_owned)
        .ok_or_else(invalid)
}

async fn request(
    engine: &Engine,
    method: Method,
    path: &str,
    body: Option<Value>,
    deadline: Option<Instant>,
) -> Result<Value, ApiError> {
    let request = engine.request(method, path, body);
    match deadline {
        Some(deadline) => tokio::time::timeout_at(deadline, request)
            .await
            .map_err(|_| TIMEOUT)?,
        // The engine client bounds each request itself.
        None => request.await,
    }
}

pub(crate) async fn create(
    engine: &Engine,
    setup: &Setup,
    payload: &mut Value,
    deadline: impl Into<Option<Instant>>,
    observer: &impl Observer<Error = ApiError>,
) -> Result<String, ApiError> {
    if setup.title.chars().count() > 200
        || setup.remote.len() > 32
        || setup.learning && !setup.native
        || (!setup.native || setup.learning || setup.ephemeral) && setup.resume.is_some()
        || (!setup.native || setup.learning) && !setup.remote.is_empty()
        || setup.remote.iter().any(|s| {
            s.is_empty()
                || s == "lumen"
                || s.len() > 80
                || !s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        })
    {
        return Err(invalid());
    }
    let deadline = deadline.into();
    let mut permissions = vec![json!({"permission":"*","pattern":"*","action":"deny"})];
    if setup.native {
        let (statuses, skills) = tokio::try_join!(
            request(engine, Method::GET, "/mcp", None, deadline),
            request(engine, Method::GET, "/skill", None, deadline)
        )?;
        observer.phase("mcp_ready").await?;
        let connected = |name: &str| statuses[name]["status"] == "connected";
        if !connected("lumen") {
            return Err(ApiError(
                StatusCode::BAD_GATEWAY,
                "Die Engine unterstützt die native Werkzeugverbindung nicht oder konnte sie nicht öffnen.",
            ));
        }
        let known: Value = serde_json::from_str(include_str!("../../server/native_skills.json"))
            .map_err(|_| invalid())?;
        let selected = known[if setup.learning { "learning" } else { "normal" }]
            .as_array()
            .ok_or_else(invalid)?;
        if selected.iter().any(|name| {
            skills
                .as_array()
                .is_none_or(|rows| !rows.iter().any(|r| r["name"] == *name))
        }) {
            return Err(ApiError(
                StatusCode::BAD_GATEWAY,
                "Die Engine hat einen freigegebenen Lumen-Skill nicht erkannt.",
            ));
        }
        observer.phase("skills_ready").await?;
        permissions.extend(
            selected
                .iter()
                .map(|name| json!({"permission":"skill","pattern":name,"action":"allow"})),
        );
        permissions.push(json!({"permission":"lumen_*","pattern":"*","action":"allow"}));
        let mut unavailable = serde_json::Map::new();
        for name in &setup.remote {
            permissions
                .push(json!({"permission":format!("{name}_*"),"pattern":"*","action":"allow"}));
            if !connected(name) {
                let status = statuses[name]["status"]
                    .as_str()
                    .filter(|s| {
                        matches!(
                            *s,
                            "failed" | "disabled" | "needs_auth" | "needs_client_registration"
                        )
                    })
                    .unwrap_or("unavailable");
                unavailable.insert(name.clone(), json!(status));
            }
        }
        if !unavailable.is_empty() {
            let system = payload["system"].as_str().ok_or_else(invalid)?;
            payload["system"] = json!(format!(
                "{system}\nUnavailable remote MCP connections: {}. Their tools are unavailable. Continue with the available tools when they support the user's task; explain the reported state and link Settings → Service connections (?app=settings&section=connections) if it prevents the requested action. A failed connection does not prove a missing context grant. Never claim an unavailable action succeeded.",
                Value::Object(unavailable)
            ));
        }
    }
    if payload.get("format").is_some() {
        if payload["format"]["type"] != "json_schema" {
            return Err(invalid());
        }
        permissions.push(json!({"permission":"StructuredOutput","pattern":"*","action":"allow"}));
    }
    observer.check().await?;
    if let Some(session) = &setup.resume {
        let path = format!(
            "/session/{}",
            percent_encoding::utf8_percent_encode(session, percent_encoding::NON_ALPHANUMERIC)
        );
        let found = request(engine, Method::GET, &path, None, deadline)
            .await
            .map_err(|_| GONE)?;
        return match id(&found["id"]) {
            Ok(id) if id == *session => Ok(id),
            _ => Err(GONE),
        };
    }
    let response = request(
        engine,
        Method::POST,
        "/session",
        Some(json!({"title":setup.title,"permission":permissions})),
        deadline,
    )
    .await?;
    id(&response["id"])
}

fn usage(value: &Value, session: &str) -> Option<Value> {
    let data = &value["data"];
    if data["id"] != session {
        return None;
    }
    let mut result = serde_json::Map::new();
    for (name, value) in [
        ("input", &data["tokens"]["input"]),
        ("output", &data["tokens"]["output"]),
        ("reasoning", &data["tokens"]["reasoning"]),
        ("cache_read", &data["tokens"]["cache"]["read"]),
        ("cache_write", &data["tokens"]["cache"]["write"]),
    ] {
        let count = value.as_u64().filter(|v| *v < 1 << 53)?;
        result.insert(name.into(), json!(count));
    }
    Some(Value::Object(result))
}

pub(crate) async fn finish(
    engine: &Engine,
    session: &str,
    setup: &Setup,
    submitted: bool,
    observer: &impl Observer<Error = ApiError>,
) {
    let path = format!(
        "/session/{}",
        percent_encoding::utf8_percent_encode(session, percent_encoding::NON_ALPHANUMERIC)
    );
    // Every submitted session reports its counters once: the token usage per account.
    if submitted {
        let value = tokio::time::timeout(
            Duration::from_secs(1),
            engine.request(Method::GET, &format!("/api{path}"), None),
        )
        .await
        .ok()
        .and_then(Result::ok);
        let value = value.as_ref().and_then(|v| usage(v, session));
        let _ = observer.usage(session, value).await;
    }
    let _ = tokio::time::timeout(
        Duration::from_millis(250),
        engine.request(Method::POST, &format!("{path}/abort"), None),
    )
    .await;
    if setup.ephemeral || setup.learning {
        let _ = tokio::time::timeout(
            Duration::from_millis(250),
            engine.request(Method::DELETE, &path, None),
        )
        .await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn usage_requires_exact_session_and_integer_counters() {
        let mut value = json!({"data":{"id":"one","title":"Private text","tokens":{"input":2,"output":3,"reasoning":4,"cache":{"read":5,"write":0}}}});
        assert_eq!(
            usage(&value, "one"),
            Some(json!({"input":2,"output":3,"reasoning":4,"cache_read":5,"cache_write":0}))
        );
        assert!(usage(&value, "other").is_none());
        value["data"]["tokens"]["input"] = json!(true);
        assert!(usage(&value, "one").is_none());
        value["data"]["tokens"]["input"] = json!(-1);
        assert!(usage(&value, "one").is_none());
    }
}
