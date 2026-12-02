//! The paired MCP transport calls the same native handlers as the HTTP bridge.
use crate::{
    access::{Database, McpIdentity},
    api::{ApiError, invalid},
};
use axum::{body::to_bytes, http::StatusCode};
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{Read, Write};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Method {
    Submit,
    Task,
    Cancel,
    Complete,
    OpenArtifact,
}
impl Method {
    fn device_only(&self) -> bool {
        matches!(self, Self::Cancel | Self::Complete)
    }

    pub(crate) fn offered_to_program(tool: &Value) -> bool {
        tool["name"]
            .as_str()
            .and_then(|name| name.strip_prefix("lumen_server_"))
            .and_then(|name| serde_json::from_value::<Self>(json!(name)).ok())
            .is_none_or(|method| !method.device_only())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Input {
    parent: i32,
    bearer: String,
    method: Method,
    arguments: Value,
}
fn identity(args: &mut Value) -> Result<Uuid, ApiError> {
    let id: Uuid = serde_json::from_value(
        args.as_object_mut()
            .ok_or_else(invalid)?
            .remove("task_id")
            .ok_or_else(invalid)?,
    )
    .map_err(|_| invalid())?;
    Ok(id)
}
pub(crate) async fn execute(
    db: &Database,
    caller: McpIdentity,
    method: Method,
    mut arguments: Value,
) -> Result<Value, ApiError> {
    if caller.program && method.device_only() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Programme dürfen Aufträge weder abbrechen noch als Gerät abschließen.",
        ));
    }
    match method {
        Method::OpenArtifact => crate::desktop_artifact::paired(db, caller, arguments).await,
        Method::Submit => {
            let response = crate::task_create::create_by_program(db, caller, arguments).await?;
            let status = response.status();
            let raw = to_bytes(response.into_body(), 2 * 1024 * 1024)
                .await
                .map_err(|_| invalid())?;
            if status.is_success() {
                serde_json::from_slice(&raw).map_err(|_| invalid())
            } else {
                Err(ApiError(
                    status,
                    "Die Anfrage konnte nicht ausgeführt werden.",
                ))
            }
        }
        Method::Task | Method::Cancel | Method::Complete => {
            let id = identity(&mut arguments)?;
            let mut tx = caller.begin(db, Some("tasks")).await?;
            if matches!(method, Method::Complete) {
                return Ok(
                    crate::task_device::change_in(db, tx, id, "complete", arguments)
                        .await?
                        .0,
                );
            }
            if arguments != json!({}) {
                return Err(invalid());
            }
            if matches!(method, Method::Cancel) {
                return Ok(crate::task_control::change_in(db, tx, id, "cancel")
                    .await?
                    .0);
            }
            crate::task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
            let value =
                crate::task_api::result(&mut tx, id, db.origin(), crate::task_read::Columns::Full)
                    .await?;
            tx.commit().await?;
            Ok(value)
        }
    }
}
pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut raw = Vec::new();
    std::io::stdin()
        .take(256 * 1024 + 1)
        .read_to_end(&mut raw)?;
    let result = async {
        if raw.len() > 256 * 1024 {
            return Err(invalid());
        }
        let input: Input = serde_json::from_slice(&raw).map_err(|_| invalid())?;
        if rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(input.parent) {
            return Err(invalid());
        }
        let db = Database::connect(
            &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
            &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
        )
        .await?;
        let (caller, _) = db.paired_mcp_caller(&input.bearer).await?;
        let result = execute(&db, caller, input.method, input.arguments).await;
        db.close().await;
        result
    }
    .await;
    let response = match result {
        Ok(value) => json!({"result":value}),
        Err(e) => json!({"status":e.0.as_u16(),"detail":e.1}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&response)?)?;
    Ok(())
}
