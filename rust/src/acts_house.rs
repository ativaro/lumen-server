//! The house of „Lumen handelt“: the one remote MCP connection the person named as their house.
//! A run nobody watches reads its tools and states (`lumen_house_read`) and changes something there with
//! `lumen_house_call`, a tool like any other that changes something: held for her yes (`acts::hold`), and with no way
//! back it always waits for it. Everything here runs in the API process, which holds live Vault grants.
use crate::{
    access::{Database, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    mcp_client, mcp_grants as grants,
    service_client::{self, Current, Service},
    service_config,
};
use axum::http::{HeaderMap, Method, StatusCode};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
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
/// What a call that left for the house and did not come back clearly ends as: `acts_tool` counts only a client error
/// as „nothing changed“, anything else as unclear, and an unclear call is never repeated.
const UNCLEAR: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Das Haus hat nicht eindeutig geantwortet. Ob sich etwas geändert hat, ist unklar; Lumen versucht es nicht noch einmal.",
);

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

/// The person's house now: still chosen, on, offering tools and with an approved target. A call in progress names the
/// connection and revision it began with (`expected`): another house chosen meanwhile ends it. A run reaches it only
/// while it stands (`run`); the call her yes allowed (`call`) comes after the run and has no run.
async fn house(
    db: &Database,
    tx: &mut RequestTransaction,
    expected: Option<(Uuid, i64)>,
    run: Option<(Uuid, i32)>,
) -> Result<(Uuid, Value, Value), ApiError> {
    let id = crate::acts::chosen_house(tx).await?.ok_or(NO_HOUSE)?;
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

/// An initialized client of the house; all through a call the house chosen now is asked for.
async fn connect(
    db: &Database,
    principal: &Principal,
    run: Option<(Uuid, i32)>,
) -> Result<Service, ApiError> {
    let (owned, principal) = (db.clone(), principal.clone());
    let current: Current = Arc::new(move |expected| {
        let (db, principal) = (owned.clone(), principal.clone());
        Box::pin(async move {
            let mut tx = begin(&db, &principal).await?;
            let (_, row, cfg) = house(&db, &mut tx, expected, run).await?;
            Ok((tx, row, cfg))
        })
    });
    service_client::open(db, current, false).await
}

fn timeout() -> ApiError {
    ApiError(
        StatusCode::GATEWAY_TIMEOUT,
        "Das Haus antwortet nicht rechtzeitig.",
    )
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
/// reads); with a reading tool, its answer. A change is never this.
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
        let mut service = connect(db, &principal, Some(run)).await?;
        let tools = service.tools().await?;
        let Some(name) = input.tool else {
            return Ok(
                json!({"house":service.row["title"],"tools":tools.iter().map(|tool| json!({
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
                "Hier liest Lumen nur. Eine Änderung im Haus ist ein Aufruf mit lumen_house_call.",
            ))?;
        let text = service.call(tool, Value::Object(input.arguments)).await?;
        service.check().await?;
        Ok::<_, ApiError>(json!({"tool":name,"text":text}))
    };
    // The house answers while no lock is held on the task; the call is proven again after.
    let asked = async {
        tokio::time::timeout(Duration::from_secs(30), operation)
            .await
            .map_err(|_| timeout())?
    };
    let (call, value) = crate::tool::unlocked_reading(db, call, proof, asked).await?;
    call.finish().await?;
    Ok(value)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    tool: String,
    #[serde(default)]
    arguments: Map<String, Value>,
}

/// `lumen_house_call`: one call of a tool of the house that changes something, on the person's yes to exactly this call
/// (`acts::hold` holds it, `acts_tool` runs it). The house is the one chosen now; a tool its service marks as destructive
/// is never called. Refused before the call left, nothing changed (a client error: `acts_tool` ends it as failed); any
/// error after it is unclear, and an unclear call is never repeated.
pub(crate) async fn call(
    db: &Database,
    call: ToolCall,
    operation: Option<Uuid>,
    proof: &[u8],
) -> Result<Value, ApiError> {
    crate::acts::staged(
        db,
        call,
        operation,
        |_, call| {
            Box::pin(async move {
                if !call.allowed() {
                    return Err(ApiError(
                        StatusCode::FORBIDDEN,
                        "Eine Änderung im Haus macht Lumen nur mit der Erlaubnis der Person.",
                    ));
                }
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())
            })
        },
        |call, input| change(db, call, proof, input),
    )
    .await
}

async fn change(
    db: &Database,
    call: ToolCall,
    proof: &[u8],
    input: Change,
) -> Result<Value, ApiError> {
    let principal = Principal::Actor(call.request.session.id);
    let sent = AtomicBool::new(false);
    let operation = async {
        let mut service = connect(db, &principal, None).await?;
        let tools = service.tools().await?;
        let tool = tools
            .iter()
            .find(|t| t["name"] == input.tool.as_str())
            .ok_or(ApiError(
                StatusCode::CONFLICT,
                "Dieses Werkzeug bietet das Haus nicht mehr an.",
            ))?;
        if destructive(tool) {
            return Err(DESTRUCTIVE);
        }
        let arguments = Value::Object(input.arguments.clone());
        crate::mcp_schema::validate(&tool["inputSchema"], &arguments)?;
        sent.store(true, Ordering::SeqCst);
        let text = service.call(tool, arguments).await?;
        Ok::<_, ApiError>(json!({"tool":input.tool,"text":text}))
    };
    let asked = async {
        Ok(tokio::time::timeout(Duration::from_secs(40), operation)
            .await
            .unwrap_or_else(|_| Err(timeout())))
    };
    let ended = |error: ApiError| {
        if sent.load(Ordering::SeqCst) {
            UNCLEAR
        } else if error.0.is_client_error() {
            error
        } else {
            ApiError(StatusCode::CONFLICT, error.1)
        }
    };
    let (call, value) = crate::tool::unlocked(db, call, proof, asked)
        .await
        .map_err(ended)?;
    let value = value.map_err(ended)?;
    call.finish().await.map_err(ended)?;
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn destructive_tools_are_named_as_such() {
        assert!(destructive(
            &json!({"annotations":{"destructiveHint":true}})
        ));
        assert!(!destructive(&json!({"annotations":{"readOnlyHint":false}})));
    }
}
