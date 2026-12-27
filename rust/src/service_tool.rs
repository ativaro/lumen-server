//! The tools of a run whose task has services the person handed to it (`needs: services` in the tool
//! contract): `lumen_service_read` lists them and carries out one reading operation,
//! `lumen_service_propose` stores one change for the person's yes. The run is an ordinary run: the model
//! calls tools. A change is a request in `service_calls` that stands before anything is sent; the run
//! waits for the answer (`tool_dispatch::Tools::asking`) and continues in the same session after it
//! (`taskexec_resume::notice`). Sending stays with the person's yes (`service_decision.rs`); nothing
//! here decides what the model does next, and whatever a service answers is data.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    service_calls::{self, Caller},
    service_config, service_jobs,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Map, Value, json};
use uuid::Uuid;

const NOT_DELEGATED: &str =
    "Diese Operation gehört nicht zu den Diensten, die die Person diesem Auftrag übergeben hat.";
const NOT_A_READ: &str = "Diese Operation ändert etwas und wird hier nicht ausgeführt. Schlage sie mit lumen_service_propose vor.";
const NOT_A_CHANGE: &str = "Diese Operation liest nur. Lies sie mit lumen_service_read; vorgeschlagen wird nur eine Änderung.";
/// What the model reads after a request was stored: the run waits and goes on after the answer.
const WAITS: &str = "Stored exactly as written; nothing was sent. The person sees it and allows or declines it, and only an allowed change is sent, once. This run waits for her answer and goes on in this conversation afterwards, told what she decided and what the service answered. Do not propose it again and call no other tool meanwhile.";

fn forbidden(text: &'static str) -> ApiError {
    ApiError(StatusCode::FORBIDDEN, text)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Read {
    #[serde(default)]
    service_id: Option<Uuid>,
    #[serde(default)]
    operation: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Propose {
    service_id: Uuid,
    operation: String,
    #[serde(default)]
    body: Map<String, Value>,
}

/// The method of one operation of a service of this task, from its catalogue. Refused with the reason where the
/// service cannot be used now.
fn method(catalogue: &Value, service: Uuid, operation: &str) -> Result<Option<String>, ApiError> {
    let item = catalogue
        .as_array()
        .into_iter()
        .flatten()
        .find(|item| item["id"] == json!(service));
    if let Some(why) = item.and_then(|item| item["unavailable"].as_str()) {
        return Err(forbidden(if why == service_config::MISASSIGNED {
            service_config::MISASSIGNED
        } else {
            service_config::UNREADABLE
        }));
    }
    Ok(item
        .and_then(|item| item["operations"].as_array())
        .into_iter()
        .flatten()
        .find(|op| op["id"] == operation)
        .and_then(|op| op["method"].as_str().map(str::to_owned)))
}

/// One request to a service under the receipt of this call: a reading operation is sent at once, a
/// change stays a stored request for the person's answer. The call holds no lock while it waits.
async fn request(
    db: &Database,
    call: ToolCall,
    proof: &[u8],
    receipt: Uuid,
    (service, operation, body): (Uuid, String, Map<String, Value>),
) -> Result<Value, ApiError> {
    let (task, generation) = call.run().ok_or_else(invalid)?;
    let step = serde_json::from_value(json!({"id":receipt,"operation":operation,"body":body}))
        .map_err(|_| invalid())?;
    // The work place is taken after the call has let go of its transaction: the wait for one may take seconds.
    let sent = async {
        let slot = crate::notes::work_slot().await?;
        service_calls::propose_as(
            db.clone(),
            Caller::Worker(task, generation),
            service,
            step,
            slot,
        )
        .await
    };
    let (call, answer) = crate::tool::unlocked(db, call, proof, sent).await?;
    call.finish().await?;
    Ok(answer)
}

/// `lumen_service_read`: without arguments the services of this task with their operations; with a
/// service and one of its reading operations, that operation's answer.
pub(crate) async fn read(
    db: &Database,
    mut call: ToolCall,
    receipt: Uuid,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let input: Read = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let (task, generation) = call.run().ok_or_else(invalid)?;
    let (Some(service), Some(operation)) = (input.service_id, input.operation.clone()) else {
        if input.service_id.is_some() || input.operation.is_some() {
            return Err(invalid());
        }
        let catalogue = service_jobs::task_catalogue(db, task, generation).await?;
        call.finish().await?;
        return Ok(json!({"services": catalogue}));
    };
    // A service call carries text out: not once the run has read private and foreign content, while
    // nobody watches.
    if !call.watched() && crate::acts::exposed(&mut call.request, task).await? {
        return Err(forbidden(crate::acts::CLOSED));
    }
    let catalogue = service_jobs::task_catalogue(db, task, generation).await?;
    match method(&catalogue, service, &operation)?.as_deref() {
        Some("GET") => {}
        Some(_) => return Err(forbidden(NOT_A_READ)),
        None => return Err(forbidden(NOT_DELEGATED)),
    }
    let answer = request(db, call, proof, receipt, (service, operation, Map::new())).await?;
    Ok(
        json!({"request":answer["id"],"operation":answer["operation"],"state":answer["state"],
        "status":answer["status_code"],"result":answer["result"]}),
    )
}

/// `lumen_service_propose`: one change at a service, stored for the person's yes.
pub(crate) async fn propose(
    db: &Database,
    call: ToolCall,
    receipt: Uuid,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let input: Propose = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let (task, generation) = call.run().ok_or_else(invalid)?;
    let catalogue = service_jobs::task_catalogue(db, task, generation).await?;
    match method(&catalogue, input.service_id, &input.operation)?.as_deref() {
        Some("GET") => return Err(forbidden(NOT_A_CHANGE)),
        Some(_) => {}
        None => return Err(forbidden(NOT_DELEGATED)),
    }
    let stored = request(
        db,
        call,
        proof,
        receipt,
        (input.service_id, input.operation, input.body),
    )
    .await?;
    Ok(
        json!({"request":stored["id"],"operation":stored["operation"],"state":stored["state"],
        "expires":stored["expires"],"message":WAITS}),
    )
}
