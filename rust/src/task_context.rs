//! Fixed worker-only task metadata and bounded waiting; identities come from the stored task.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::{
    io::{Read, Write},
    time::Duration,
};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    parent: i32,
    name: String,
    task: Uuid,
    generation: i32,
    device: Option<Uuid>,
    arguments: Value,
}
fn ended() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Auftragsfreigabe ist nicht mehr gültig.",
    )
}
async fn current(
    db: &Database,
    input: &Input,
    running: bool,
) -> Result<(RequestTransaction, Value), ApiError> {
    let mut tx = db.task_context(input.task).await?;
    // A call for the running task holds only a key lock, as every tool call does (access/tool.rs).
    let task:Json<Value>=sqlx::query_scalar(if running {
        "SELECT to_jsonb(t)||jsonb_build_object('lease_valid',lease_until>clock_timestamp()) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND tool_device_id IS NOT DISTINCT FROM $3 AND NOT dismissed FOR KEY SHARE"
    } else {
        "SELECT to_jsonb(t)||jsonb_build_object('lease_valid',lease_until>clock_timestamp()) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND tool_device_id IS NOT DISTINCT FROM $3 AND NOT dismissed FOR SHARE"
    }).bind(input.task).bind(input.generation).bind(input.device).fetch_optional(tx.connection()).await?.ok_or_else(ended)?;
    if running && (task.0["state"] != "running" || task.0["lease_valid"] != true) {
        return Err(ended());
    }
    if let Some(device) = input.device {
        sqlx::query("SELECT lumen_lock_code_area($1,'tasks')")
            .bind(device)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    crate::task_control::original(db, &mut tx, input.task, &task.0, db.origin(), running).await?;
    Ok((tx, task.0))
}
async fn execute(db: &Database, input: Input) -> Result<Value, ApiError> {
    if input.generation < 1 {
        return Err(invalid());
    }
    if input.name == "proposal_finish" && input.arguments == json!({}) {
        let (mut tx, task) = current(db, &input, false).await?;
        let result = crate::proposal_decision::finish(db, &mut tx, &task).await?;
        tx.commit().await?;
        return Ok(result);
    }
    if matches!(
        input.name.as_str(),
        "memory_recall" | "memory_sources_record" | "memory_sources_check"
    ) {
        let (mut tx, task) = current(db, &input, true).await?;
        let result = match input.name.as_str() {
            "memory_recall" if input.arguments == json!({}) => {
                crate::memory_sources::recall(&mut tx, &task, true).await?
            }
            "memory_sources_record" => {
                crate::memory_sources::record(&mut tx, &task, input.arguments).await?
            }
            "memory_sources_check" => {
                crate::memory_sources::validate(&mut tx, &task, input.arguments).await?
            }
            _ => return Err(invalid()),
        };
        tx.commit().await?;
        return Ok(result);
    }
    if input.name == "lumen_conversation_read" {
        let (mut tx, task) = current(db, &input, false).await?;
        let result = crate::conversation_read::execute(db, &mut tx, &task, input.arguments).await?;
        tx.commit().await?;
        return Ok(result);
    }
    if input.name == "lumen_tasks_list" {
        if input.arguments != json!({}) {
            return Err(invalid());
        }
        let (mut tx, task) = current(db, &input, false).await?;
        let destination = crate::photo_publish::owner(&task)?.sql();
        let result = recent(&mut tx, &destination).await?;
        tx.commit().await?;
        return Ok(result);
    }
    if input.name != "lumen_wait" || input.arguments.as_object().is_none_or(|v| v.len() != 1) {
        return Err(invalid());
    }
    let seconds = input.arguments["seconds"]
        .as_f64()
        .filter(|v| v.is_finite() && (0.0..=30.0).contains(v))
        .ok_or_else(invalid)?;
    let start = tokio::time::Instant::now();
    loop {
        let (tx, _) = current(db, &input, true).await?;
        tx.commit().await?;
        let elapsed = start.elapsed().as_secs_f64();
        if elapsed >= seconds {
            return Ok(json!({"requested_seconds":seconds,"elapsed_seconds":elapsed}));
        }
        tokio::time::sleep(Duration::from_secs_f64((seconds - elapsed).min(0.25))).await;
    }
}
/// Recent tasks of the accessible destinations; the reason of a failed run only for the caller's own
/// runs, in the fixed words the app shows (`tasks.error`), never the provider's quote.
pub(crate) async fn recent(
    tx: &mut RequestTransaction,
    destination: &str,
) -> Result<Value, ApiError> {
    let rows: Vec<Json<Value>> = sqlx::query_scalar(concat!("WITH source AS (SELECT lumen_data_destinations() AS owner) SELECT jsonb_build_object('id',id,'title',title,'state',state,'kind',kind,'created',created,'updated',updated)||CASE WHEN actor_id=lumen_uid() AND state IN ('failed','cancelled','interrupted') THEN jsonb_strip_nulls(jsonb_build_object('error',error,'provider_refused',CASE WHEN engine_trace->'provider'->>'state'='refused' THEN true END)) ELSE '{}' END FROM tasks WHERE NOT dismissed AND ", crate::task_read::listed!("tasks"), " AND data_owner IN (SELECT owner FROM source WHERE NOT EXISTS (SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) recipient WHERE NOT EXISTS (SELECT 1 FROM lumen_data_members(source.owner) allowed WHERE allowed.user_id=recipient.user_id))) ORDER BY created DESC LIMIT 50")).bind(destination).fetch_all(tx.connection()).await?;
    Ok(json!(rows.into_iter().map(|r| r.0).collect::<Vec<_>>()))
}

pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut raw = vec![];
    std::io::stdin().take(8193).read_to_end(&mut raw)?;
    let result = async {
        if raw.len() > 8192 {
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
        let result = execute(&db, input).await;
        db.close().await;
        result
    }
    .await;
    let value = match result {
        Ok(result) => json!({"result":result}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&value)?)?;
    Ok(())
}
