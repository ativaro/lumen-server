//! taskexec: one turn of a Code project. OpenCode runs in the project's private runtime; this
//! body binds it to the turn: the project and its released materials stay proven, the model
//! provider is reached only through this run's listener (credentials never leave the worker),
//! and the turn has just its project's capabilities.
use super::{Body, hidden, shown};
use crate::{
    code_runtime::{turn_call, turn_materials, turn_origin},
    file_upload::python_json,
    taskexec_engine::{self as engine, Failure, Guard},
    tool_dispatch::Code,
    tool_host::{Listener, Provider},
};
use reqwest::Method;
use serde_json::{Value, json};
use std::{sync::Arc, time::Duration};
use uuid::Uuid;

const AGENT: &str = "Build and maintain real applications using the project files and normal OpenCode tools. Work only in this private working copy. Only the user applies reviewed changes. Load lumen-code for the project workflow and use other applicable skills. Use only tools exposed in this session and verify their actual results. Give short public progress updates at meaningful milestones in the user's language, without disclosing private reasoning. Finish with a concise final answer describing the actual changes, verified results and any remaining limits. Tool activity alone is not a final answer.";
const NO_TARGET: &str = " No build or test execution target is configured or available. Continue creating and editing actual project files with normal file tools. Do not run shell commands or claim executed tests, builds or a running preview. Offer the real files for review/download and explain that running commands needs an explicitly configured external target.";
const TARGET: &str = " Shell commands run on the explicitly selected external SSH build machine. Use paths relative to the shell working directory; absolute paths from file tools refer to the server copy. Each command receives the current files and returns changed files after it ends. Do not claim build success without a successful real exit code. An HTTP app must listen on 127.0.0.1:$PORT; the user can open its separate browser preview.";

/// The provider address an SDK package uses when the connection names none.
fn sdk_address(package: &str) -> Option<&'static str> {
    Some(match package {
        "@ai-sdk/openai" => "https://api.openai.com/v1",
        "@ai-sdk/anthropic" => "https://api.anthropic.com/v1",
        "@ai-sdk/google" => "https://generativelanguage.googleapis.com/v1beta",
        "@ai-sdk/mistral" => "https://api.mistral.ai/v1",
        "@ai-sdk/groq" => "https://api.groq.com/openai/v1",
        "@ai-sdk/xai" => "https://api.x.ai/v1",
        "@ai-sdk/togetherai" => "https://api.together.xyz/v1",
        "@ai-sdk/cerebras" => "https://api.cerebras.ai/v1",
        "@ai-sdk/deepinfra" => "https://api.deepinfra.com/v1",
        "@ai-sdk/perplexity" => "https://api.perplexity.ai",
        "@ai-sdk/cohere" => "https://api.cohere.com/v2",
        _ => return None,
    })
}

/// The final answer of a finished turn; tool activity alone is none.
fn answer(reply: &Value) -> Result<String, Failure> {
    if reply["info"]["finish"] == "length" {
        return Err(shown(
            "Das Modell hat sein Antwortlimit erreicht. Der Code-Auftrag ist nicht abgeschlossen; bitte im Code-Chat fortsetzen.",
        ));
    }
    let texts: Vec<&str> = reply["parts"]
        .as_array()
        .ok_or(Failure::Other)?
        .iter()
        .filter(|part| part["type"] == "text" && !truthy(&part["synthetic"]))
        .map(|part| part["text"].as_str().ok_or(Failure::Other))
        .collect::<Result<_, _>>()?;
    let answer = texts.join("\n\n");
    if answer.trim().is_empty() {
        return Err(shown(
            "OpenCode hat keine abschließende Antwort geliefert. Bisherige Dateiänderungen bleiben erhalten; bitte im Code-Chat fortsetzen.",
        ));
    }
    Ok(answer)
}

fn truthy(value: &Value) -> bool {
    !matches!(value, Value::Null | Value::Bool(false))
}

/// The turn's stored binding and what stays proven while it runs.
struct Turn {
    body: Arc<Body>,
    entry: Uuid,
    lineage: Vec<String>,
    configuration: Value,
}

impl Guard for Turn {
    async fn check(&self) -> Result<(), Failure> {
        let body = &self.body;
        Body::check(body).await?;
        let mut tx = body.actor().await?;
        turn_origin(&mut tx, body.id, self.entry)
            .await
            .map_err(hidden)?;
        turn_materials(
            &mut tx,
            body.db.origin(),
            self.entry,
            None,
            Some(self.lineage.clone()),
        )
        .await
        .map_err(hidden)?;
        tx.commit().await?;
        if engine::config(&body.db, body.actor).await? != self.configuration {
            return Err(shown(
                "Die Modellanbindung wurde geändert. Bitte erneut senden.",
            ));
        }
        engine::origin(&body.db, body.actor, &self.configuration)
            .await
            .map_err(|_| shown("Die Modelladresse ist nicht mehr freigegeben."))
    }
    async fn progress(&self, text: &str) -> Result<(), Failure> {
        self.check().await?;
        Body::progress(&self.body, text).await
    }
}

impl Body {
    /// Run the turn to its completed answer; the task is settled here, with no follow-ups.
    pub(super) async fn coding(self: &Arc<Self>) -> Result<(), Failure> {
        let task = self.row();
        let mut tx = self.actor().await?;
        let (entry, session, mode): (Uuid, String, String) = sqlx::query_as(
            "SELECT entry_id,session_id,mode FROM code_native_turns WHERE task_id=$1",
        )
        .bind(self.id)
        .fetch_one(tx.connection())
        .await?;
        turn_origin(&mut tx, self.id, entry).await.map_err(hidden)?;
        let lineage = turn_materials(&mut tx, self.db.origin(), entry, Some(&session), None)
            .await
            .map_err(hidden)?;
        tx.commit().await?;
        let materials: Vec<Value> = task["attachments"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|row| json!({"id":row["id"],"kind":row["kind"],"revision":row["revision"],"title":row["title"]}))
            .collect();
        let turn = Arc::new(Turn {
            body: self.clone(),
            entry,
            lineage,
            configuration: engine::config(&self.db, self.actor).await?,
        });
        let cfg = &turn.configuration;
        let text = |key| crate::provider::text(cfg, key);
        let model = task["model"]
            .as_str()
            .filter(|model| !model.is_empty())
            .unwrap_or(text("model"));
        if model.is_empty() {
            return Err(shown("Bitte zuerst ein Modell in Lumen auswählen."));
        }
        if engine::anonymous(cfg, model) {
            return Err(shown(
                "Der anonyme OpenCode-Zugang ist derzeit deaktiviert. Bitte eine eigene KI-Anbindung mit Schlüssel oder freigegebener Anbieteradresse einrichten.",
            ));
        }
        let (provider, name) = model.split_once('/').ok_or(Failure::Other)?;
        let configured = match text("provider") {
            "" => text("model").split('/').next().unwrap_or(""),
            provider => provider,
        };
        if provider
            != if configured.is_empty() {
                "opencode"
            } else {
                configured
            }
        {
            return Err(shown(
                "Die Anbieteranbindung dieses Auftrags wurde geändert. Bitte den passenden Anbieter wieder verbinden oder einen neuen Auftrag mit dem gewünschten Modell senden.",
            ));
        }
        let call = |method: Method, path: &'static str, body: Option<Value>| async move {
            let mut tx = self.actor().await?;
            turn_origin(&mut tx, self.id, entry).await.map_err(hidden)?;
            // Every project operation except the execution status is bound to the saved head.
            let head = match path {
                "execution" => None,
                _ => Some(
                    crate::code_preview::head(&mut tx, entry)
                        .await
                        .map_err(hidden)?,
                ),
            };
            tx.commit().await?;
            turn_call(self.actor, entry, method, path, body, head.as_deref())
                .await
                .map_err(hidden)
        };
        let (mut package, mut address) = (
            "@ai-sdk/openai-compatible".to_owned(),
            text("base_url").to_owned(),
        );
        if address.is_empty() {
            let info = call(
                Method::POST,
                "model-info",
                Some(json!({"provider":provider,"model":model,"mode":mode})),
            )
            .await?;
            package = info["npm"].as_str().ok_or(Failure::Other)?.to_owned();
            address = match info["url"].as_str().filter(|url| !url.is_empty()) {
                Some(url) => url.to_owned(),
                None => sdk_address(&package)
                    .ok_or_else(|| {
                        shown("Bitte die Basisadresse dieser Anbieteranbindung in Lumen ergänzen.")
                    })?
                    .to_owned(),
            };
        }
        if !address.starts_with("https://") {
            return Err(shown(
                "Der Modellanbieter benötigt eine freigegebene HTTPS-Verbindung.",
            ));
        }
        let build = mode == "build";
        let stdio = if build {
            Some(call(Method::GET, "stdio", None).await?)
        } else {
            None
        };
        let names: Vec<String> = stdio
            .as_ref()
            .and_then(|stdio| serde_json::from_value(stdio["names"].clone()).ok())
            .unwrap_or_default();
        let token = crate::access::secret(32).map_err(engine::shown)?;
        let mut remote = crate::tool_remote::configuration(
            &self.db,
            crate::tool_remote::Run {
                task: self.id,
                actor: self.actor,
                generation: self.generation,
            },
        )
        .await
        .map_err(hidden)?;
        let code = Code {
            entry,
            build,
            stdio,
            kept: Default::default(),
        };
        let guard = turn.clone();
        let check: crate::tool_dispatch::Check = Arc::new(move || {
            let guard = guard.clone();
            Box::pin(async move { guard.check().await })
        });
        let tools = self
            .dispatcher_for(std::mem::take(&mut remote.refs), Some(code), check)
            .await?;
        tools.validate().await.map_err(hidden)?;
        let hook = tools.clone();
        let listener = Listener::start_with(
            token.clone(),
            std::mem::take(&mut remote.relays),
            names.clone(),
            Some(Provider {
                base_url: address,
                api_key: text("api_key").to_owned(),
            }),
            Arc::new(move |operation, data| {
                let tools = hook.clone();
                Box::pin(async move { tools.dispatch(&operation, data).await })
            }),
        )
        .await
        .map_err(engine::shown)?;
        let port = listener.host.port;
        let bearer = json!({"Authorization": format!("Bearer {token}")});
        let mut servers = serde_json::Map::new();
        servers.insert(
            "lumen".into(),
            json!({"type":"remote","url":format!("http://127.0.0.1:{port}/mcp"),"enabled":true,"oauth":false,"headers":bearer}),
        );
        for (alias, mut entry) in remote.entries {
            let id = entry["url"].as_str().and_then(|url| url.split_once(':'));
            let id = id.map(|(_, id)| id.to_owned()).ok_or(Failure::Other)?;
            entry["url"] = json!(format!("http://127.0.0.1:{port}/remote/{id}"));
            entry["headers"] = bearer.clone();
            servers.insert(alias, entry);
        }
        for name in &names {
            servers.insert(
                format!("s_{name}"),
                json!({"type":"remote","url":format!("http://127.0.0.1:{port}/stdio/{name}"),"headers":bearer,"enabled":true,"oauth":false}),
            );
        }
        let run = async {
            let execution = call(Method::GET, "execution", None).await?;
            let available = truthy(&execution["available"]);
            let mut permission = json!({"*":"allow","external_directory":"deny","lumen_*":"allow"});
            if !build {
                permission["edit"] = json!("deny");
            }
            if !available {
                permission["bash"] = json!("deny");
            }
            let options = json!({
                "skills":{"paths":["/runner/skills/lumen-code","/runner/skills/lumen-service-access","/runner/skills/lumen-browser"]},
                "permission":permission,
                "enabled_providers":[provider],
                "model":model,
                "provider":{provider:{"npm":package,"options":{"baseURL":format!("http://127.0.0.1:{port}/model"),"apiKey":token},
                    "models":{name:{"name":name}}}},
                "mcp":servers,
                "agent":{"lumen-code":{"mode":"primary","description":"Lumen Code",
                    "prompt":format!("{AGENT}{}", if available { TARGET } else { NO_TARGET })}}});
            call(
                Method::POST,
                "open",
                Some(json!({"configuration":options,"mode":mode,"broker_port":port,"session_id":session})),
            )
            .await?;
            let mut parts = vec![json!({"type":"text","text":task["prompt"]})];
            if !materials.is_empty() {
                parts.push(json!({"type":"text","synthetic":true,"text":format!(
                    "Selected Lumen material references. Read the relevant source portions with the material tool:\n{}",
                    python_json(&json!(materials)))}));
            }
            turn.check().await?;
            turn.progress("OpenCode arbeitet in deiner privaten Projektfassung.").await?;
            let engine_url = crate::code_preview::runtime_url(&format!(
                "{}/session/{session}",
                crate::code_preview::endpoint(self.actor, entry, "engine")
            ));
            let client = crate::code_preview::runtime_client();
            let runtime_token = crate::code_preview::runtime_token();
            let message = client
                .post(format!("{engine_url}/message"))
                .bearer_auth(&runtime_token)
                .header("content-type", "application/json")
                .body(
                    serde_json::to_vec(&json!({"agent":"lumen-code","model":{"providerID":provider,"modelID":name},"parts":parts}))
                        .map_err(|_| Failure::Other)?,
                )
                .send();
            tokio::pin!(message);
            let answered: Result<reqwest::Response, Failure> = async {
                loop {
                    // No deadline of its own: the turn lasts as long as its consent does.
                    let intact = || shown("Native Werkzeugverbindung ist beendet oder fehlgeschlagen.");
                    tools.validate().await.map_err(|_| intact())?;
                    engine::origin(&self.db, self.actor, &turn.configuration).await?;
                    if let Ok(response) = tokio::time::timeout(Duration::from_secs(1), &mut message).await {
                        // An answer counts only while the tool connection is still intact.
                        tools.validate().await.map_err(|_| intact())?;
                        break response.map_err(|_| Failure::Other);
                    }
                }
            }
            .await;
            // However the exchange ended, the session stops working for this turn.
            let _ = tokio::time::timeout(
                Duration::from_secs(5),
                client.post(format!("{engine_url}/abort")).bearer_auth(&runtime_token).send(),
            )
            .await;
            let response = answered?;
            if !response.status().is_success() {
                return Err(Failure::Shown(format!(
                    "OpenCode hat den Auftrag mit HTTP {} beendet.",
                    response.status().as_u16()
                )));
            }
            let reply: Value =
                serde_json::from_slice(&response.bytes().await.map_err(|_| Failure::Other)?)
                    .map_err(|_| Failure::Other)?;
            let error = &reply["info"]["error"];
            if truthy(error) {
                let message = match &error["data"]["message"] {
                    Value::Null => error["name"].as_str().unwrap_or("Modellanfrage fehlgeschlagen.").to_owned(),
                    Value::String(text) => text.clone(),
                    other => other.to_string(),
                };
                return Err(Failure::Shown(format!("OpenCode: {message}")));
            }
            let result = answer(&reply)?;
            turn.check().await?;
            let mut tx = self.actor().await?;
            turn_origin(&mut tx, self.id, entry).await.map_err(hidden)?;
            let changed: Option<Uuid> = sqlx::query_scalar("UPDATE tasks SET state='completed',result=$1,lease_until=NULL,revision=revision+1,updated=now() WHERE id=$2 AND generation=$3 AND state='running' AND lease_until>clock_timestamp() RETURNING id")
                .bind(&result).bind(self.id).bind(self.generation).fetch_optional(tx.connection()).await?;
            if changed.is_none() {
                return Err(shown("Der Code-Auftrag wurde inzwischen beendet."));
            }
            self.answered(&mut tx, &task).await.map_err(hidden)?;
            crate::drive_edit::event(&mut tx, &self.owner, "task.completed", json!({"id":self.id}))
                .await
                .map_err(hidden)?;
            tx.commit().await?;
            Ok(())
        }
        .await;
        if !names.is_empty() {
            // The commands of this turn end with it; a lost request only leaves a short lease.
            let path = format!("stdio/{}", tools.identity);
            let head = async {
                let mut tx = self.actor().await.ok()?;
                let head = crate::code_preview::head(&mut tx, entry).await.ok()?;
                tx.commit().await.ok()?;
                Some(head)
            }
            .await;
            if turn_call(
                self.actor,
                entry,
                Method::DELETE,
                &path,
                None,
                head.as_deref(),
            )
            .await
            .is_err()
            {
                crate::worker::log("task.code.stdio_cleanup", &self.id.to_string());
            }
        }
        drop(listener);
        run
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_real_final_text_is_an_answer() {
        let reply = json!({"info":{},"parts":[{"type":"tool"},{"type":"text","text":"Fertig."},
            {"type":"text","synthetic":true,"text":"intern"},{"type":"text","text":"Geprüft."}]});
        assert_eq!(answer(&reply).unwrap(), "Fertig.\n\nGeprüft.");
        assert!(
            matches!(answer(&json!({"info":{"finish":"length"},"parts":[]})), Err(Failure::Shown(text)) if text.contains("Antwortlimit"))
        );
        assert!(
            matches!(answer(&json!({"info":{},"parts":[{"type":"tool"}]})), Err(Failure::Shown(text)) if text.contains("keine abschließende Antwort"))
        );
        assert_eq!(
            sdk_address("@ai-sdk/groq"),
            Some("https://api.groq.com/openai/v1")
        );
        assert_eq!(sdk_address("@ai-sdk/openai-compatible"), None);
    }
}
