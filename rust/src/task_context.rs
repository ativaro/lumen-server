//! Fixed worker-only task metadata and waiting; identities come from the stored task.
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
    if !task.0["quellen"].is_null()
        && !matches!(
            input.name.as_str(),
            "memory_recall" | "memory_sources_check"
        )
    {
        return Err(ended());
    }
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
    if let Some(work) = input.arguments.get("task") {
        let work = work
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?;
        return wait_for(db, &input, work).await;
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
/// `lumen_wait` with `task`: work of hers that answers „queued“ and is no run itself (a transcription, speech). Open, it
/// is noted on this run (`engine_trace.awaits`): the run ends its exchange and waits like for a subtask
/// (`subtask::waiting`), and the clock continues it once all it waits for has ended, however. A run is not waited for: so
/// no two wait for each other. Only kind, state and reason go back, never a title or a word of what it made, and only
/// what everyone who reads this conversation may see. The reason is no key `error`: the wait itself did not fail.
async fn wait_for(db: &Database, input: &Input, work: Uuid) -> Result<Value, ApiError> {
    use crate::project_chat::Readers;
    let (mut tx, task) = current(db, input, true).await?;
    // A chat owns no data: a question standing there is read by others, so nothing of hers is answered in it.
    if matches!(
        crate::project_chat::readers(&mut tx, input.task).await?,
        Readers::Chat(_) | Readers::Guests(_)
    ) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Hier lesen andere mit. Auf deine Aufträge wartet Lumen nur in einem persönlichen Gespräch.",
        ));
    }
    let row: Option<(Json<Value>, String)> = sqlx::query_as("SELECT jsonb_strip_nulls(jsonb_build_object('id',id,'kind',kind,'state',state,'reason',CASE WHEN state IN ('failed','cancelled','interrupted') THEN nullif(error,'') END)),data_owner::text FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND kind<>'assistant' AND NOT dismissed")
        .bind(work)
        .fetch_optional(tx.connection())
        .await?;
    let Some((Json(mut answer), owner)) = row else {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Auf diesen Auftrag kann Lumen nicht warten.",
        ));
    };
    let destination = crate::photo_publish::owner(&task)?.sql();
    crate::task_read::audience(&mut tx, &owner, &destination).await?;
    if !matches!(
        answer["state"].as_str(),
        Some("completed" | "failed" | "cancelled" | "interrupted")
    ) {
        let noted = sqlx::query("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}'::jsonb)||jsonb_build_object('awaits',jsonb_build_object('generation',generation,'tasks',CASE WHEN engine_trace#>'{awaits,generation}'=to_jsonb(generation) THEN (engine_trace#>'{awaits,tasks}')-$3::text ELSE '[]'::jsonb END||to_jsonb($3::text))) WHERE id=$1 AND generation=$2 AND state='running' AND lease_until>clock_timestamp()")
            .bind(input.task)
            .bind(input.generation)
            .bind(work.to_string())
            .execute(tx.connection())
            .await?;
        if noted.rows_affected() != 1 {
            return Err(ended());
        }
        answer["text"] = json!(
            "Still open. Your turn ends with this step; this run goes on by itself once everything it waits for has ended. Do not poll, and start nothing else; you may only wait for more work."
        );
    }
    tx.commit().await?;
    Ok(answer)
}

/// Recent tasks of the accessible destinations; the reason of a failed run only for the caller's own
/// runs, in the fixed words the app shows (`tasks.error`), never the provider's quote.
pub(crate) async fn recent(
    tx: &mut RequestTransaction,
    destination: &str,
) -> Result<Value, ApiError> {
    let rows: Vec<Json<Value>> = sqlx::query_scalar(concat!("SELECT jsonb_build_object('id',id,'title',title,'state',state,'kind',kind,'created',created,'updated',updated)||CASE WHEN actor_id=lumen_uid() AND state IN ('failed','cancelled','interrupted') THEN jsonb_strip_nulls(jsonb_build_object('error',error,'provider_refused',CASE WHEN engine_trace->'provider'->>'state'='refused' THEN true END)) ELSE '{}' END FROM tasks WHERE NOT dismissed AND ", crate::task_read::listed!("tasks"), " AND data_owner IN ", crate::task_read::shown_to!("$1"), " ORDER BY created DESC LIMIT 50")).bind(destination).fetch_all(tx.connection()).await?;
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
