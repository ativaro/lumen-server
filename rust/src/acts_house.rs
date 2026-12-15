//! The house of „Lumen handelt“: the one remote MCP connection the person named as their house.
//! Lumen reads its tools and states, and changes something there only as a step (`acts`) that
//! carries the call taking it back. A tool its service marks as destructive is never a step.
//! Everything here runs in the API process, which holds live Vault grants.
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    mcp_client::{self, Client},
    mcp_grants as grants,
    mcp_transport::{Authority, Credential},
    service_config,
};
use axum::http::{HeaderMap, HeaderName, HeaderValue, Method, StatusCode};
use futures_util::future::BoxFuture;
use serde::Deserialize;
use serde_json::{Map, Value, json};
use std::{
    sync::{Arc, Mutex},
    time::Duration,
};
use uuid::Uuid;

#[derive(Clone)]
pub(crate) enum Principal {
    /// The person in their browser: a yes or „Zurücknehmen“.
    Session(HeaderMap),
    /// The person's own run.
    Actor(Uuid),
}

const NO_HOUSE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Unter „Lumen bleibt dran“ ist keine Verbindung als Haus gewählt.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Das Haus oder seine Verbindung wurde inzwischen geändert.",
);
const DESTRUCTIVE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Ein Werkzeug, das sein Dienst als zerstörend kennzeichnet, nutzt Lumen nie von sich aus.",
);

/// A tool name as MCP receipts accept it.
pub(crate) fn name(tool: &str) -> bool {
    !tool.is_empty()
        && tool.len() <= 128
        && tool
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
}

fn destructive(tool: &Value) -> bool {
    tool["annotations"]["destructiveHint"] == true
}

pub(crate) async fn begin(
    db: &Database,
    principal: &Principal,
) -> Result<RequestTransaction, ApiError> {
    Ok(match principal {
        Principal::Session(headers) => {
            db.begin(headers, &Method::POST, Scope::Area("tasks"))
                .await?
        }
        Principal::Actor(actor) => db.mcp_actor(*actor).await?,
    })
}

/// The person's house now: still chosen, on, offering tools and with an approved target. A stored
/// step names the connection and revision it was made for.
async fn house(
    db: &Database,
    tx: &mut RequestTransaction,
    expected: Option<(Uuid, i64)>,
    run: Option<(Uuid, i32)>,
) -> Result<(Uuid, Value, Value), ApiError> {
    // A removed connection is no house; the stored choice stays as it is.
    let chosen: Option<Uuid> = sqlx::query_scalar("SELECT l.house_service FROM action_levels l JOIN service_access s ON s.id=l.house_service AND NOT s.revoked WHERE l.user_id=lumen_uid()")
        .fetch_optional(tx.connection())
        .await?;
    let id = chosen.ok_or(NO_HOUSE)?;
    let (row, cfg) = grants::service(tx, id, false).await?;
    if cfg["enabled"] != true
        || cfg["allow_tools"] != true
        || expected.is_some_and(|(service, revision)| service != id || row["revision"] != revision)
    {
        return Err(CHANGED);
    }
    if let Some((task, generation)) = run {
        let scope = crate::mcp_tasks::authority(db, tx, task, generation, false).await?;
        crate::mcp_tasks::connection(tx, task, id, &cfg, Some(scope)).await?;
    }
    service_config::approved(tx, row["origin"].as_str().ok_or_else(invalid)?).await?;
    Ok((id, row, cfg))
}

struct House {
    db: Database,
    principal: Principal,
    run: Option<(Uuid, i32)>,
    id: Uuid,
    revision: i64,
    nonce: Option<Uuid>,
    selected: Mutex<Option<String>>,
}
impl Authority for House {
    fn check(&self) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async {
            let mut tx = begin(&self.db, &self.principal).await?;
            let (_, _, cfg) =
                house(&self.db, &mut tx, Some((self.id, self.revision)), self.run).await?;
            tx.commit().await?;
            if let Some(nonce) = self.nonce {
                if grants::live(&self.db, self.id, self.revision).await?.nonce != nonce {
                    return Err(grants::ended());
                }
            } else if cfg["vault_ref"].is_object() {
                return Err(grants::ended());
            }
            Ok(())
        })
    }
    fn start(&self, request: Value) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async move {
            let selected = self
                .selected
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .clone();
            if selected.is_none() || request["params"]["name"].as_str() != selected.as_deref() {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Nur das gewählte Werkzeug des Hauses ist freigegeben.",
                ));
            }
            self.check().await
        })
    }
    fn accept(&self, _: Value) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async { Ok(()) })
    }
    fn finish(&self) -> BoxFuture<'_, ()> {
        Box::pin(async {})
    }
}

/// An initialized client of the house and every tool it offers.
async fn connect(
    db: &Database,
    principal: &Principal,
    expected: Option<(Uuid, i64)>,
    run: Option<(Uuid, i32)>,
) -> Result<(Client, Arc<House>, Vec<Value>, Value), ApiError> {
    let mut tx = begin(db, principal).await?;
    let (id, row, cfg) = house(db, &mut tx, expected, run).await?;
    tx.commit().await?;
    let revision = row["revision"].as_i64().ok_or_else(invalid)?;
    let mut values = HeaderMap::new();
    let (url, secrets, nonce, scope) = if cfg["vault_ref"].is_object() {
        let grant = grants::live(db, id, revision).await?;
        values.insert(
            "authorization",
            HeaderValue::from_str(&format!("Bearer {}", grant.token)).map_err(|_| invalid())?,
        );
        (
            grant.url.clone(),
            vec![grant.token.clone()],
            Some(grant.nonce),
            grant.nonce.to_string(),
        )
    } else {
        let authority = Arc::new(House {
            db: db.clone(),
            principal: principal.clone(),
            run,
            id,
            revision,
            nonce: None,
            selected: Mutex::new(None),
        });
        if cfg["oauth"] == true {
            let (db, principal) = (db.clone(), principal.clone());
            let token = crate::mcp_oauth_tokens::ensure(
                id,
                || {
                    let (db, principal) = (db.clone(), principal.clone());
                    async move {
                        let mut tx = begin(&db, &principal).await?;
                        let (_, row, cfg) = house(&db, &mut tx, Some((id, revision)), run).await?;
                        Ok((tx, row, cfg))
                    }
                },
                authority,
            )
            .await?;
            values.insert(
                "authorization",
                HeaderValue::from_str(&format!("Bearer {token}")).map_err(|_| invalid())?,
            );
        } else {
            for (name, value) in cfg["headers"].as_object().ok_or_else(invalid)? {
                values.append(
                    HeaderName::from_bytes(name.as_bytes()).map_err(|_| invalid())?,
                    HeaderValue::from_str(value.as_str().ok_or_else(invalid)?)
                        .map_err(|_| invalid())?,
                );
            }
        }
        (
            cfg["url"].as_str().ok_or_else(invalid)?.to_owned(),
            vec![],
            None,
            format!("stored:{id}:{revision}"),
        )
    };
    let authority = Arc::new(House {
        db: db.clone(),
        principal: principal.clone(),
        run,
        id,
        revision,
        nonce,
        selected: Mutex::new(None),
    });
    let credential = Credential {
        url,
        origin: row["origin"].as_str().ok_or_else(invalid)?.to_owned(),
        plaintext: cfg["allow_plaintext"] == true,
        headers: values,
        secrets,
        scope: crate::mcp_sessions::Scope {
            grant: scope,
            task: format!("house:{id}:{}", Uuid::new_v4()),
        },
        authority: authority.clone(),
        program: None,
    };
    let mut client = Client::new(credential, grants::hub().sessions.clone());
    client.initialize().await?;
    let tools = client.catalogue().await?;
    Ok((client, authority, tools, row))
}

fn timeout() -> ApiError {
    ApiError(
        StatusCode::GATEWAY_TIMEOUT,
        "Das Haus antwortet nicht rechtzeitig.",
    )
}

/// Binds a stored house step to the house as it is now: a yes or „Zurücknehmen“ later reaches
/// exactly this connection at this revision, or nothing.
pub(crate) async fn prepare(
    db: &Database,
    call: &mut ToolCall,
    step: &mut Value,
) -> Result<(), ApiError> {
    let run = call.run().ok_or_else(invalid)?;
    let (id, row, _) = house(db, &mut call.request, None, Some(run)).await?;
    step["service"] = json!(id);
    step["revision"] = row["revision"].clone();
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Read {
    #[serde(default)]
    tool: Option<String>,
    #[serde(default)]
    arguments: Map<String, Value>,
}

/// `lumen_house_read`: without a tool, what the house offers (each tool with whether it only
/// reads); with a reading tool, its answer. Changes are steps (`lumen_act`), never this.
pub(crate) async fn read(db: &Database, call: ToolCall, proof: &[u8]) -> Result<Value, ApiError> {
    if call.watched() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Das Haus liest Lumen nur in einem Lauf, dem niemand zuschaut.",
        ));
    }
    let input: Read = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let actor = call.request.session.id;
    let principal = Principal::Actor(actor);
    let run = call.run().ok_or_else(invalid)?;
    let operation = async {
        let (mut client, authority, tools, row) = connect(db, &principal, None, Some(run)).await?;
        let Some(name) = input.tool else {
            return Ok(
                json!({"house":row["title"],"tools":tools.iter().map(|tool| json!({
                "name":tool["name"],"description":tool["description"],"inputSchema":tool["inputSchema"],
                "reads":mcp_client::read_only(tool),"destructive":destructive(tool)})).collect::<Vec<_>>()}),
            );
        };
        let tool = tools
            .iter()
            .find(|t| t["name"] == name)
            .filter(|t| mcp_client::read_only(t))
            .ok_or(ApiError(
                StatusCode::FORBIDDEN,
                "Hier liest Lumen nur. Eine Änderung im Haus ist ein Schritt mit lumen_act.",
            ))?;
        *authority.selected.lock().unwrap_or_else(|e| e.into_inner()) = Some(name.clone());
        let text = client.call(tool, Value::Object(input.arguments)).await?;
        authority.check().await?;
        Ok::<_, ApiError>(json!({"tool":name,"text":text}))
    };
    // The house answers while no lock is held on the task; the call is proven again after.
    let asked = async {
        tokio::time::timeout(Duration::from_secs(30), operation)
            .await
            .map_err(|_| timeout())?
    };
    let (call, value) = crate::tool::unlocked(db, call, proof, asked).await?;
    call.finish().await?;
    Ok(value)
}

/// Takes a stored house step (`back` false) or takes it back. The state is already `executing`
/// or `undoing` and committed; refused before the house is contacted, nothing changed; refused or
/// broken after, the outcome stays unclear and is never retried.
pub(crate) async fn run(
    db: &Database,
    principal: Principal,
    run: Option<(Uuid, i32)>,
    id: Uuid,
    back: bool,
) -> Result<Value, ApiError> {
    let mut tx = begin(db, &principal).await?;
    let row = crate::acts::act(&mut tx, id, false)
        .await?
        .ok_or_else(invalid)?;
    if row["state"] != if back { "undoing" } else { "executing" } {
        return Err(CHANGED);
    }
    tx.commit().await?;
    let step = &row["step"];
    let expected = (
        step["service"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?,
        step["revision"].as_i64().ok_or_else(invalid)?,
    );
    let call = if back {
        step["undo"].clone()
    } else {
        json!({"tool":step["tool"],"arguments":step["arguments"]})
    };
    let tool_name = call["tool"].as_str().ok_or_else(invalid)?.to_owned();
    let arguments = call["arguments"].clone();
    let mut sent = false;
    let outcome = tokio::time::timeout(Duration::from_secs(40), async {
        let (mut client, authority, tools, _) =
            connect(db, &principal, Some(expected), run).await?;
        let tool = tools
            .iter()
            .find(|t| t["name"] == tool_name.as_str())
            .ok_or(ApiError(
                StatusCode::CONFLICT,
                "Dieses Werkzeug bietet das Haus nicht mehr an.",
            ))?;
        if destructive(tool) {
            return Err(DESTRUCTIVE);
        }
        crate::mcp_schema::validate(&tool["inputSchema"], &arguments)?;
        *authority.selected.lock().unwrap_or_else(|e| e.into_inner()) = Some(tool_name.clone());
        sent = true;
        client.call(tool, arguments.clone()).await
    })
    .await
    .unwrap_or_else(|_| Err(timeout()));
    let mut tx = begin(db, &principal).await?;
    let (state, result, error) = match outcome {
        Ok(text) => (
            if back { "undone" } else { "done" },
            json!({"text":text.chars().take(2000).collect::<String>()}),
            String::new(),
        ),
        // Nothing reached the house: a step failed, a way back is still open.
        Err(error) if !sent => (
            if back { "done" } else { "failed" },
            row["result"].clone(),
            error.1.to_owned(),
        ),
        Err(_) => (
            if back { "undo_failed" } else { "uncertain" },
            row["result"].clone(),
            "Das Haus hat nicht eindeutig geantwortet. Ob sich etwas geändert hat, ist unklar; Lumen versucht es nicht noch einmal."
                .to_owned(),
        ),
    };
    let undo = json!({"call":step["undo"],"title":step["undo_title"]});
    let value = crate::acts::settle(
        &mut tx,
        id,
        state,
        &result,
        (!back).then_some(&undo),
        &error,
    )
    .await?;
    tx.commit().await?;
    if back && state == "done" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Zurücknehmen ist nicht gelungen; nichts wurde geändert.",
        ));
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_and_destructive_tools() {
        assert!(name("HassTurnOff") && name("climate.set_temperature") && name("a-b_c"));
        assert!(!name("") && !name("rm -rf") && !name(&"x".repeat(129)));
        assert!(destructive(
            &json!({"annotations":{"destructiveHint":true}})
        ));
        assert!(!destructive(&json!({"annotations":{"readOnlyHint":false}})));
    }
}
