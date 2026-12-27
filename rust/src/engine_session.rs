//! One response owns its session permissions, connection checks and bounded cleanup.
use crate::{
    api::{ApiError, invalid},
    engine_process::{Engine, SLOW},
    engine_response::{Observer, TIMEOUT},
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use std::{future::Future, time::Duration};
use tokio::time::Instant;

pub(crate) struct Setup {
    pub title: String,
    pub native: bool,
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

/// The JSON of one engine call, within the exchange's deadline.
async fn within(
    deadline: Option<Instant>,
    call: impl Future<Output = Result<lumen_engine::Answer, lumen_engine::Error>>,
) -> Result<Value, ApiError> {
    let answered = async { Ok::<_, ApiError>(call.await?.json()?) };
    match deadline {
        Some(deadline) => tokio::time::timeout_at(deadline, answered)
            .await
            .map_err(|_| TIMEOUT)?,
        // The engine client bounds each request itself.
        None => answered.await,
    }
}

pub(crate) fn selected_skills() -> Result<Vec<Value>, ApiError> {
    let known: Value = serde_json::from_str(include_str!("../../server/native_skills.json"))
        .map_err(|_| invalid())?;
    let selected = known["normal"].as_array().ok_or_else(invalid)?;
    Ok(selected.clone())
}

pub(crate) fn rules(selected: &[Value], remote: &[String]) -> Vec<Value> {
    let mut permissions = vec![json!({"permission":"*","pattern":"*","action":"deny"})];
    permissions.extend(
        selected
            .iter()
            .map(|name| json!({"permission":"skill","pattern":name,"action":"allow"})),
    );
    permissions.push(json!({"permission":"lumen_*","pattern":"*","action":"allow"}));
    for name in remote {
        permissions.push(json!({"permission":format!("{name}_*"),"pattern":"*","action":"allow"}));
    }
    permissions
}

/// How soon a starting engine is asked again. A question waits for it, and on the loopback asking costs next to
/// nothing.
pub(crate) const STARTING: Duration = Duration::from_millis(5);

/// What the engine says of its tool connections once Lumen's own is up and every other one has answered. V2 reports
/// pending while it negotiates MCP, so only outstanding connections are waited for, until `limit`: a service that has
/// not answered by then is left out and named to the model like a failed one. The question still open at the limit
/// counts for nothing: what the engine said before it holds.
async fn settled<F>(
    remote: &[String],
    limit: Instant,
    ask: impl Fn() -> F,
) -> Result<Value, ApiError>
where
    F: Future<Output = Result<Value, ApiError>>,
{
    let mut statuses = json!({"lumen":{"status":"pending"}});
    loop {
        let answer = tokio::time::timeout_at(limit, ask()).await;
        let over = answer.is_err() || Instant::now() + STARTING >= limit;
        if let Ok(answer) = answer {
            statuses = answer?;
        }
        let pending = |name: &str| statuses[name]["status"] == "pending";
        if !pending("lumen") {
            let waits = statuses["lumen"]["status"] == "connected"
                && remote.iter().any(|name| pending(name));
            if over || !waits {
                return Ok(statuses);
            }
        } else if over {
            return Err(SLOW);
        }
        tokio::time::sleep(STARTING).await;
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
        || (!setup.native || setup.ephemeral) && setup.resume.is_some()
        || !setup.native && !setup.remote.is_empty()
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
        let limit = Instant::now() + Duration::from_secs(15);
        let connections = settled(&setup.remote, limit, || within(deadline, engine.mcp()));
        let (statuses, skills) = tokio::try_join!(connections, within(deadline, engine.skills()))?;
        observer.phase("mcp_ready").await?;
        let connected = |name: &str| statuses[name]["status"] == "connected";
        if !connected("lumen") {
            return Err(ApiError(
                StatusCode::BAD_GATEWAY,
                "Die Engine unterstützt die native Werkzeugverbindung nicht oder konnte sie nicht öffnen.",
            ));
        }
        let selected = selected_skills()?;
        if selected.iter().any(|name| {
            skills.as_array().is_none_or(|rows| {
                !rows
                    .iter()
                    .any(|r| r.get("id").unwrap_or(&r["name"]) == name)
            })
        }) {
            return Err(ApiError(
                StatusCode::BAD_GATEWAY,
                "Die Engine hat einen freigegebenen Lumen-Skill nicht erkannt.",
            ));
        }
        observer.phase("skills_ready").await?;
        permissions = rules(&selected, &setup.remote);
        let mut unavailable = serde_json::Map::new();
        for name in &setup.remote {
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
    observer.check().await?;
    let mut request = json!({"title":setup.title,"permission":permissions});
    if engine.is_v2() {
        if payload["messageID"].is_null() {
            payload["messageID"] = json!(crate::taskexec_resume::message_id(&[]));
        }
        if payload["agent"].is_null() {
            payload["agent"] = json!("lumen-native");
        }
        let provider = id(&payload["model"]["providerID"])?;
        let model = payload["model"]["modelID"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or_else(invalid)?;
        request["model"] = json!({"providerID":provider,"id":model});
        request["agent"] = payload["agent"].clone();
    }
    if let Some(session) = &setup.resume {
        let found = within(deadline, engine.session(session))
            .await
            .map_err(|_| GONE)?;
        return match id(&found["id"]) {
            Ok(id) if id == *session => Ok(id),
            _ => Err(GONE),
        };
    }
    let response = within(deadline, engine.create_session(request)).await?;
    id(&response["id"])
}

fn usage(value: &Value, session: &str) -> Option<Value> {
    let data = value.get("data").unwrap_or(value);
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
    // Every submitted session reports its counters once: the token usage per account.
    if submitted {
        let value = tokio::time::timeout(Duration::from_secs(1), engine.session_usage(session))
            .await
            .ok()
            .and_then(Result::ok)
            .and_then(|answer| answer.json().ok());
        let value = value.as_ref().and_then(|v| usage(v, session));
        let _ = observer.usage(session, value).await;
    }
    let _ = tokio::time::timeout(Duration::from_millis(250), engine.abort_session(session)).await;
    if setup.ephemeral {
        let _ =
            tokio::time::timeout(Duration::from_millis(250), engine.delete_session(session)).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn a_silent_service_holds_nobody_back_when_the_last_question_runs_out_of_time() {
        let silent = json!({"lumen":{"status":"connected"},"m_silent":{"status":"pending"}});
        let starting = json!({"lumen":{"status":"pending"},"m_silent":{"status":"pending"}});
        for (said, expected) in [(silent.clone(), Ok(silent)), (starting, Err(SLOW.1))] {
            let (begun, limit) = (Instant::now(), Instant::now() + Duration::from_millis(80));
            // The engine answers at once, but the question asked last is still open at the limit.
            let ask = || async {
                if begun.elapsed() > Duration::from_millis(40) {
                    std::future::pending::<()>().await;
                }
                Ok(said.clone())
            };
            let found = settled(&["m_silent".into()], limit, ask).await;
            assert_eq!(found.map_err(|error| error.1), expected);
        }
    }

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
