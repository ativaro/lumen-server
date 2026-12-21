//! Inbox draft tools share the HTTP writer.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::io::{Read, Write};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Existing {
    id: Uuid,
    revision: i32,
}

const CHANGED: ApiError = ApiError(
    axum::http::StatusCode::CONFLICT,
    "Entwurf inzwischen geändert oder bereits freigegeben. Bitte neu laden.",
);

fn replay(row: &Value, operation: Uuid, ids: &[Uuid]) -> Result<bool, ApiError> {
    let Some(saved) = row["details"]["attachment_calls"].get(operation.to_string()) else {
        return Ok(false);
    };
    let attached = row["details"]["attachments"]
        .as_array()
        .ok_or_else(invalid)?;
    if saved != &json!(ids)
        || ids
            .iter()
            .any(|id| !attached.iter().any(|a| a["id"] == json!(id)))
    {
        return Err(CHANGED);
    }
    Ok(true)
}

pub(crate) async fn create(
    db: &Database,
    mut call: ToolCall,
    operation: Uuid,
    proof: &[u8],
) -> Result<Value, ApiError> {
    use crate::inbox_draft_files::{self as files, Source};
    use sqlx::types::Json;

    let mut args = call.arguments.clone();
    let sources = files::sources(&mut args)?;
    let existing: Option<Existing> = args
        .as_object_mut()
        .ok_or_else(invalid)?
        .remove("draft")
        .map(serde_json::from_value)
        .transpose()
        .map_err(|_| invalid())?;
    if existing.is_none()
        && ["account_id", "recipients", "subject", "body"]
            .iter()
            .any(|key| args.get(key).is_none())
    {
        return Err(invalid());
    }
    let id = existing.as_ref().map_or(operation, |d| d.id);
    if existing
        .as_ref()
        .is_some_and(|d| d.revision < 1 || sources.is_empty() || args != json!({}))
    {
        return Err(invalid());
    }
    let ids = sources
        .iter()
        .map(|s| s.attachment_id(operation))
        .collect::<Result<Vec<_>, _>>()?;
    let mut mail = std::collections::HashMap::new();
    if !sources.is_empty() {
        call.workflow(db).await?;
        // A retry reads the saved copy even when the original has since gone away.
        let previous = crate::inbox_drafts::optional(&mut call.request, id, false).await?;
        if let Some(target) = &existing {
            let row = previous.as_ref().ok_or(ApiError(
                axum::http::StatusCode::NOT_FOUND,
                "Entwurf nicht gefunden.",
            ))?;
            if row["state"] != "pending"
                || !replay(row, operation, &ids)? && row["revision"] != target.revision
            {
                return Err(CHANGED);
            }
        }
        let needs_files = match (&existing, previous) {
            (_, None) => true,
            (Some(_), Some(row)) => !replay(&row, operation, &ids)?,
            (None, Some(_)) => false,
        };
        if needs_files {
            for source in &sources {
                if let Source::Mail { message_id, part } = *source {
                    let run = call.run();
                    let copy = files::fetch_mail(db, call, proof, message_id, part).await?;
                    call = match run {
                        Some((task, generation)) => {
                            db.tool_call(task, operation, generation, true).await?
                        }
                        None => crate::tool::authorize(db, proof).await?.0,
                    };
                    call.workflow(db).await?;
                    mail.insert((message_id, part), copy);
                }
            }
        }
    }
    let created = if existing.is_some() {
        false
    } else {
        crate::inbox_draft_write::create_in(&mut call.request, id, args)
            .await?
            .1
    };
    let mut row = crate::inbox_drafts::active(&mut call.request, id).await?;
    let repeated = replay(&row, operation, &ids)?;
    if let Some(target) = &existing {
        if row["state"] != "pending" || !repeated && row["revision"] != target.revision {
            return Err(CHANGED);
        }
    } else if !created && !repeated && !ids.is_empty() {
        return Err(CHANGED);
    }
    if !repeated && !sources.is_empty() {
        let _slot = db.upload_slot_now()?;
        sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
            .execute(call.request.connection())
            .await?;
        let target = call.request.app_data_target().await?;
        let mut details = row["details"].clone();
        let mut items = details["attachments"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        if items.len() + sources.len() > crate::inbox_attachment_upload::MAX_ATTACHMENTS {
            return Err(ApiError(
                axum::http::StatusCode::UNPROCESSABLE_ENTITY,
                "Für mehr als 1000 Anhänge mehrere Nachrichten verwenden.",
            ));
        }
        for (source, attachment_id) in sources.iter().zip(&ids) {
            let fetched = match source {
                Source::Mail { message_id, part } => mail.remove(&(*message_id, *part)),
                _ => None,
            };
            let copy = source.copy(db, &mut call, fetched).await?;
            let (item, drive) =
                files::publish(db, &mut call, id, *attachment_id, &target, copy).await?;
            items.push(item);
            if let Some(drive) = drive {
                details["attachment_sources"][attachment_id.to_string()] = drive;
            }
        }
        details["attachments"] = json!(items);
        details["attachment_calls"][operation.to_string()] = json!(ids);
        let changed: Json<Value> = sqlx::query_scalar("UPDATE mail_drafts SET details=$2,revision=revision+$3,approved_revision=NULL,expires=now()+interval '24 hours' WHERE id=$1 RETURNING to_jsonb(mail_drafts)")
            .bind(id).bind(Json(details)).bind(i32::from(existing.is_some())).fetch_one(call.request.connection()).await?;
        row = changed.0;
    }
    let mut value = crate::inbox_drafts::public(row, true)?;
    value["created"] = json!(created);
    value["url"] = json!(format!("/?app=inbox&area=mail&draft={id}"));
    // A new draft of a run about a message leads back to it, like what a step made.
    if let (true, Some(task)) = (created, call.task_id()) {
        crate::chat_links::made_in_run(&mut call.request, task, "mail_draft", id).await?;
    }
    call.finish().await?;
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
    let call = db
        .tool_call(proof.task, proof.call, proof.generation, true)
        .await?;
    if call.name != "lumen_inbox_draft" {
        return Err(invalid());
    }
    let invocation = serde_json::to_vec(
        &json!({"task":proof.task,"call":proof.call,"generation":proof.generation}),
    )
    .map_err(|_| invalid())?;
    let result = create(&db, call, proof.call, &invocation).await?;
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
        tokio::time::timeout(std::time::Duration::from_secs(240), execute(&input))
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
