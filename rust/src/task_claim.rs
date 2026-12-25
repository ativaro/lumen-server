//! Read only the accepted task's selected context before handing it to its paired executor.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    document_source::{self, Error},
    task_read,
    task_sources::Source,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::BTreeMap;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Generation {
    generation: i64,
    revision: i64,
}
fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Diese Übergabe wurde bereits übernommen oder geändert.",
    )
}
fn id(task: &Value) -> Result<Uuid, ApiError> {
    task["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}

fn same(actual: &Value, expected: &Value) -> Result<(), ApiError> {
    if actual["state"] != "waiting_device"
        || [
            "generation",
            "revision",
            "target",
            "attachments",
            "context_ids",
            "prompt",
            "checkpoint",
        ]
        .iter()
        .any(|key| actual[*key] != expected[*key])
    {
        return Err(changed());
    }
    Ok(())
}

async fn reenter(
    db: &Database,
    headers: &HeaderMap,
    expected: &Value,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin_device(headers, "tasks").await?;
    crate::task_library::check(&mut tx, id(expected)?).await?;
    let actual = crate::task_device::owned(&mut tx, id(expected)?).await?;
    same(&actual, expected)?;
    task_read::audio_sources(&mut tx, id(expected)?).await?;
    Ok(tx)
}

async fn context(
    db: &Database,
    headers: &HeaderMap,
    mut tx: RequestTransaction,
    task: &Value,
) -> Result<(RequestTransaction, String), Error> {
    let refs = task["attachments"].as_array().ok_or_else(invalid)?;
    let mut parts = Vec::new();
    for reference in refs {
        let value = if reference["mode"] == "copy" {
            reference.clone()
        } else {
            let mut source: Source =
                serde_json::from_value(reference.clone()).map_err(|_| invalid())?;
            source.normalize()?;
            if source.kind != "file" {
                crate::task_sources::scalar_copy(&mut tx, &source, db.origin()).await?
            } else {
                let row =
                    crate::task_sources::paired_file(&mut tx, task, &source, db.origin()).await?;
                let reading = document_source::capability(&row);
                let prepared = if reading.supported {
                    crate::document_index::prepared(&mut tx, &row, reading.format, 0).await?
                } else {
                    None
                };
                let (cached, resume) = document_source::cached(&row, reading.format, 0, None);
                let result = if let Some(value) = prepared.or(cached) {
                    Ok(value)
                } else if reading.supported || reading.format == "wav" {
                    let location = tx.file_storage(source.id).await?;
                    tx.commit().await?;
                    let result = document_source::extract(
                        db,
                        location,
                        &row,
                        &reading,
                        0,
                        None,
                        resume,
                        crate::waiting::WAIT,
                    )
                    .await;
                    tx = reenter(db, headers, task).await?;
                    result
                } else {
                    Ok(
                        json!({"text":"","next_offset":null,"truncated":false,"blocks":[],"coverage":{"content_read":false}}),
                    )
                };
                let result =
                    crate::task_sources::metadata_fallback(&row, result, reading.supported);
                let current =
                    crate::task_sources::paired_file(&mut tx, task, &source, db.origin()).await?;
                if ["sha256", "size", "data_owner", "purpose"]
                    .iter()
                    .any(|k| current[*k] != row[*k])
                    || document_source::capability(&current).format != reading.format
                {
                    return Err(changed().into());
                }
                document_source::result(&current, result?, reading.format, 0)?
            }
        };
        let mut header = value["title"].as_str().ok_or_else(invalid)?.to_owned();
        if let Some(evidence) = value.get("evidence").filter(|v| v.is_object()) {
            if evidence["previous_ai_analysis"] == true {
                header.push_str(&format!("\nEarlier AI analysis; task {}, conversation {}, roles user/assistant, revision {}, SHA-256 {}",evidence["task_id"].as_str().ok_or_else(invalid)?,evidence["conversation_id"].as_str().ok_or_else(invalid)?,evidence["revision"],evidence["sha256"].as_str().ok_or_else(invalid)?));
            } else {
                header.push_str(&format!(
                    "\nFile {}, version {}, SHA-256 {}",
                    evidence["file_id"].as_str().ok_or_else(invalid)?,
                    evidence["version"],
                    evidence["sha256"].as_str().ok_or_else(invalid)?
                ));
            }
        }
        if let Some(offset) = value.get("next_offset").filter(|v| !v.is_null()) {
            header.push_str(&format!("\nPartial source ({}). Continue with the appropriate source tool (lumen_project_source_read in a project; lumen_files_read for Drive files), id {}, revision {}, offset {}. Do not claim a full summary before reading the remaining portions.",reference["kind"].as_str().ok_or_else(invalid)?,reference["id"].as_str().ok_or_else(invalid)?,reference["revision"],offset));
        }
        parts.push(format!(
            "{header}\n{}",
            value["text"].as_str().ok_or_else(invalid)?
        ));
        if parts.iter().map(|s| s.chars().count()).sum::<usize>() > 60000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Der freigegebene Kontext überschreitet 60.000 Zeichen.",
            )
            .into());
        }
    }
    let mut text = parts.join("\n\n");
    let ids: Vec<Uuid> =
        serde_json::from_value(task["context_ids"].clone()).map_err(|_| invalid())?;
    let notes:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('title',title,'text',left(body,60001)) FROM documents WHERE id=ANY($1) ORDER BY array_position($1,id)").bind(ids).fetch_all(tx.connection()).await?;
    for note in notes {
        text.push_str(&format!(
            "\n\n{}\n{}",
            note.0["title"].as_str().ok_or_else(invalid)?,
            note.0["text"].as_str().ok_or_else(invalid)?
        ));
    }
    if text.chars().count() > 60000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Der freigegebene Kontext überschreitet 60.000 Zeichen.",
        )
        .into());
    }
    Ok((tx, text))
}

/// What Lumen itself wrote into the calls `notice` names, as a run reads it (`lumen_conversation_read`, view=call):
/// the arguments, never what came back. The device reads no receipts, so they go with the notice: judged for this
/// device like a turn it goes on from, and no longer than one part of that reading.
// one part, the oldest calls first; page them if a device ever needs more than that.
async fn written(
    db: &Database,
    tx: &mut RequestTransaction,
    task: Uuid,
    notice: &str,
) -> Result<String, ApiError> {
    let runs = crate::taskexec_resume::earlier_runs(tx, task)
        .await?
        .into_iter()
        .map(|run| run.0)
        .collect::<Vec<_>>();
    let calls: Vec<(Uuid, Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT id,task_id,arguments FROM assistant_tool_calls WHERE task_id=ANY($1) AND actor_id=lumen_uid() ORDER BY created,id")
        .bind(runs)
        .fetch_all(tx.connection())
        .await?;
    let (mut judged, mut text) = (BTreeMap::new(), String::new());
    for (call, turn, SqlJson(mut arguments)) in calls {
        if !notice.contains(&format!("receipt {call},")) {
            continue;
        }
        let readable = match judged.get(&turn) {
            Some(readable) => *readable,
            None => {
                let readable = crate::proposal_sources::carries_on(db, tx, turn).await?;
                judged.insert(turn, readable);
                readable
            }
        };
        if readable {
            if let Some(fields) = arguments.as_object_mut() {
                fields.remove("quellen");
            }
            text += &format!("\n- receipt {call}: {arguments}");
        }
    }
    if text.is_empty() {
        return Ok(text);
    }
    let (part, more) = crate::conversation_read::part(&text, 0);
    let rest = if more.is_some() {
        "\n[the rest is left out]"
    } else {
        ""
    };
    Ok(format!(
        "\n\nWhat Lumen itself wrote into these calls (never what came back):{part}{rest}"
    ))
}

pub(crate) async fn claim(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Response, ApiError> {
    let id = identity.parse::<Uuid>().map_err(|_| invalid())?;
    let (headers, value, _) = crate::notes::input(&db, request, 16 * 1024, None, "tasks").await?;
    let input: Generation = serde_json::from_value(value).map_err(|_| invalid())?;
    if input.generation < 1 || input.revision < 1 {
        return Err(invalid());
    }
    let mut tx = db.begin_device(&headers, "tasks").await?;
    crate::task_library::check(&mut tx, id).await?;
    let task = crate::task_device::owned(&mut tx, id).await?;
    if task["generation"] != input.generation
        || task["revision"] != input.revision
        || task["state"] != "waiting_device"
    {
        return Err(changed());
    }
    if !sqlx::query_scalar::<_, bool>("SELECT expires>clock_timestamp() FROM tasks WHERE id=$1")
        .bind(id)
        .fetch_one(tx.connection())
        .await?
    {
        return Err(ApiError(StatusCode::GONE, "Übergabe abgelaufen."));
    }
    task_read::audio_sources(&mut tx, id).await?;
    let (mut tx, context) = match tokio::time::timeout(
        std::time::Duration::from_secs(14),
        context(&db, &headers, tx, &task),
    )
    .await
    {
        Ok(Ok(value)) => value,
        Ok(Err(error)) => return crate::project_source::decoder(error),
        Err(_) => {
            return Err(ApiError(
                StatusCode::GATEWAY_TIMEOUT,
                "Das Lesen dieser Auswahl dauert zu lange. Bitte weniger Quellen auswählen.",
            ));
        }
    };
    let current = crate::task_device::owned(&mut tx, id).await?;
    same(&current, &task)?;
    task_read::audio_sources(&mut tx, id).await?;
    // The device starts with nothing of what was done for this request before.
    let context = match crate::taskexec_resume::earlier(&mut tx, id).await? {
        Some(done) => {
            let written = written(&db, &mut tx, id, &done).await?;
            format!("{context}\n\n{done}{written}")
        }
        None => context,
    };
    let version:Option<i32>=sqlx::query_scalar("UPDATE tasks SET state='device_running',lease_until=now()+interval '60 seconds',revision=revision+1 WHERE id=$1 AND expires>clock_timestamp() RETURNING revision").bind(id).fetch_optional(tx.connection()).await?;
    let version = version.ok_or(ApiError(StatusCode::GONE, "Übergabe abgelaufen."))?;
    let owner = crate::file_upload::Owner(tx.session.id, None);
    crate::drive_edit::event(&mut tx, &owner, "task.changed", json!({"id":id})).await?;
    tx.commit().await?;
    Ok(Json(json!({"id":id,"prompt":task["prompt"],"checkpoint":task["checkpoint"],"generation":task["generation"],"revision":version,"context":context})).into_response())
}
