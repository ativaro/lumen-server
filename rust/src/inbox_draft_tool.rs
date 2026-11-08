//! Inbox draft tools share the HTTP writer; observed sources remain fenced through commit.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    note_watch::Watch,
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{Read, Write};
use uuid::Uuid;

pub(crate) async fn create(call: &mut ToolCall, id: Uuid) -> Result<Value, ApiError> {
    let (mut value, created) =
        crate::inbox_draft_write::create_in(&mut call.request, id, call.arguments.clone()).await?;
    value["created"] = json!(created);
    value["url"] = json!(format!("/?app=inbox&area=mail&draft={id}"));
    Ok(value)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proof {
    task: Uuid,
    call: Uuid,
    generation: i32,
    parent: i32,
}

async fn execute(input: &[u8]) -> Result<Value, ApiError> {
    let proof: Proof = serde_json::from_slice(input).map_err(|_| invalid())?;
    if proof.generation < 1
        || rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(proof.parent)
    {
        return Err(invalid());
    }
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
        &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
    )
    .await?;
    let mut call = db
        .tool_call(proof.task, proof.call, proof.generation, true)
        .await?;
    if call.name != "lumen_inbox_draft" {
        return Err(invalid());
    }
    if Watch::load(&mut call).await?.is_some() {
        return Err(ApiError(
            axum::http::StatusCode::FORBIDDEN,
            "Beobachtungs-Vorbereitungen benötigen den laufenden Beobachtungsdienst.",
        ));
    }
    let result = create(&mut call, proof.call).await?;
    call.finish().await?;
    db.close().await;
    Ok(result)
}
pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut input = vec![];
    std::io::stdin().take(8193).read_to_end(&mut input)?;
    let result = if input.len() > 8192 {
        Err(invalid())
    } else {
        tokio::time::timeout(std::time::Duration::from_secs(18), execute(&input))
            .await
            .unwrap_or(Err(ApiError(
                axum::http::StatusCode::GATEWAY_TIMEOUT,
                "Die Mailvorbereitung hat zu lange gedauert.",
            )))
    };
    let value = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&value)?)?;
    Ok(())
}
