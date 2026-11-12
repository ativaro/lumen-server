//! Read-only extension inventory; credentials and runtime configuration stay private.
use crate::{
    access::{Database, Scope},
    api::ApiError,
    engine_process::Engine,
    provider,
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use std::{path::PathBuf, time::Duration};

const UNKNOWN: &str =
    "OpenCode konnte nicht ausgelesen werden. Die Plugin-Liste ist derzeit unbekannt.";

fn row(name: &str, description: &str, status: &str, source: &str, content: &str) -> Value {
    json!({"name":name,"description":description,"status":status,"source":source,"content":content})
}
fn truncated(value: Option<&Value>, limit: usize) -> String {
    let text = match value {
        None => String::new(),
        Some(Value::String(text)) => text.clone(),
        Some(other) => other.to_string(),
    };
    text.chars().take(limit).collect()
}
/// Only package names are shown; URLs, paths and options of other plugin specs stay private.
fn plugin_name(value: &Value) -> Option<String> {
    let spec = match value {
        Value::Array(items) => items.first()?,
        other => other,
    }
    .as_str()?;
    let name = |part: &str, extra: &str| {
        !part.is_empty()
            && part
                .chars()
                .all(|c| c.is_alphanumeric() || c == '_' || extra.contains(c))
    };
    let package = {
        let rest = match spec.strip_prefix('@') {
            Some(scoped) => scoped
                .split_once('/')
                .filter(|(scope, _)| name(scope, ".-"))
                .map(|(_, rest)| rest),
            None => Some(spec),
        };
        rest.is_some_and(|rest| match rest.split_once('@') {
            Some((package, version)) => name(package, ".-") && name(version, ".^~+*-"),
            None => name(rest, ".-"),
        })
    };
    Some(if package {
        spec.chars().take(200).collect()
    } else if spec.contains("://") && !spec.starts_with("file:") {
        "Externes Plugin".into()
    } else {
        "Lokales Plugin".into()
    })
}
fn failed() -> ApiError {
    ApiError(StatusCode::INTERNAL_SERVER_ERROR, "Interner Fehler.")
}
fn skills() -> Result<Vec<Value>, ApiError> {
    let names: Value = serde_json::from_str(include_str!("../../server/native_skills.json"))
        .map_err(|_| failed())?;
    let source = PathBuf::from(
        std::env::var_os("LUMEN_ENGINE_SKILLS").unwrap_or_else(|| "/app/server/skills".into()),
    );
    let mut out = Vec::new();
    for name in names["normal"].as_array().ok_or_else(failed)? {
        let name = name.as_str().ok_or_else(failed)?;
        let text =
            std::fs::read_to_string(source.join(name).join("SKILL.md")).map_err(|_| failed())?;
        let header = text.split("---").nth(1).ok_or_else(failed)?;
        let description = header
            .lines()
            .find_map(|line| line.strip_prefix("description:"))
            .unwrap_or("")
            .trim()
            .trim_matches(|c| c == '"' || c == '\'');
        out.push(row(name, description, "configured", "Lumen", &text));
    }
    Ok(out)
}
async fn engine(user: uuid::Uuid, cfg: &Value) -> Result<(Value, Value), ApiError> {
    let mut engine = Engine::spawn(user, cfg)?;
    let result = async {
        engine.ready().await?;
        let config = engine.request(Method::GET, "/config", None).await?;
        let skills = engine.request(Method::GET, "/skill", None).await?;
        Ok((config, skills))
    }
    .await;
    engine.close().await;
    result
}

pub(crate) async fn inventory(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    crate::code_content_preferences::browser(&tx)?;
    let user = tx.session.id;
    let mut mcp = vec![row(
        "Lumen",
        "Interne Lumen-Werkzeuge. Inhalte und Aktionen werden für jeden Auftrag freigegeben.",
        "configured",
        "Lumen Server",
        "",
    )];
    for value in crate::mcp_connections::values(&db, &mut tx).await? {
        let status = if value["enabled"] != true {
            "disabled"
        } else if value["target_approval_required"] == true {
            "approval_required"
        } else if value["oauth"] == true && value["oauth_ready"] != true {
            "auth_required"
        } else {
            "configured"
        };
        let source = if value["credential_source"] == "vault" {
            "Vault"
        } else {
            "Dienstzugänge"
        };
        mcp.push(row(
            value["title"].as_str().unwrap_or(""),
            "Die Verbindung und ihre Freigaben werden beim Auftrag geprüft.",
            status,
            source,
            "",
        ));
    }
    // The ordinary account setup profile has no delegated service credentials or remote MCPs.
    let (_, cfg) = provider::config(&mut tx, false).await?;
    let url = provider::text(&cfg, "base_url");
    let allowed = match url.split_once("://") {
        _ if url.is_empty() => true,
        Some((_, address)) => {
            let authority = address.split('/').next().unwrap_or("");
            provider::origin_allowed(&mut tx, &format!("https://{authority}")).await?
        }
        None => false,
    };
    tx.commit().await?;
    let mut skills = skills()?;
    let mut issues = Vec::new();
    let probe = if allowed {
        tokio::time::timeout(Duration::from_secs(30), engine(user, &cfg))
            .await
            .ok()
            .and_then(Result::ok)
    } else {
        None
    };
    let plugins = match probe {
        Some((config, rows))
            if config.is_object()
                && (config.get("plugin").is_none() || config["plugin"].is_array())
                && rows.is_array() =>
        {
            let known: Vec<String> = skills
                .iter()
                .filter_map(|r| r["name"].as_str().map(str::to_owned))
                .collect();
            for value in rows.as_array().into_iter().flatten() {
                if let Some(name) = value["name"].as_str()
                    && !known.iter().any(|k| k == name)
                {
                    skills.push(row(
                        &name.chars().take(200).collect::<String>(),
                        &truncated(value.get("description"), 2000),
                        "not_granted",
                        "OpenCode",
                        &truncated(value.get("content"), 32000),
                    ));
                }
            }
            json!(
                config["plugin"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(plugin_name)
                    .map(|name| row(
                        &name,
                        "Zusätzlich konfiguriertes Plugin.",
                        "configured",
                        "OpenCode",
                        ""
                    ))
                    .collect::<Vec<_>>()
            )
        }
        _ => {
            issues.push(UNKNOWN);
            Value::Null
        }
    };
    Ok(Json(
        json!({"mcp":mcp,"skills":skills,"plugins":plugins,"issues":issues}),
    ))
}

#[cfg(test)]
mod tests {
    use super::plugin_name;
    use serde_json::json;

    #[test]
    fn plugin_specs_never_reveal_urls_or_paths() {
        assert_eq!(
            plugin_name(&json!("@example/plugin@1.2.3")).as_deref(),
            Some("@example/plugin@1.2.3")
        );
        assert_eq!(
            plugin_name(&json!(["opencode-plugin", {"secret": "x"}])).as_deref(),
            Some("opencode-plugin")
        );
        assert_eq!(
            plugin_name(&json!("https://user:pw@plugin.test/path?token=t")).as_deref(),
            Some("Externes Plugin")
        );
        assert_eq!(
            plugin_name(&json!("file:///private/plugin")).as_deref(),
            Some("Lokales Plugin")
        );
        assert_eq!(
            plugin_name(&json!("./local/plugin")).as_deref(),
            Some("Lokales Plugin")
        );
        assert_eq!(plugin_name(&json!([])), None);
        assert_eq!(plugin_name(&json!(7)), None);
    }
}
