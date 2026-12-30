//! Audio Studio tools of the assistant: the recording library, job results and the two
//! producers. Sources keep their account, audience and device grants; nothing here plays,
//! records or sends audio anywhere.
use crate::{
    access::{Database, Device, ToolCall},
    api::{ApiError, invalid},
    audio_media::AUDIO_MIMES,
    task_read,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Result_ {
    id: Uuid,
    #[serde(default)]
    offset: usize,
}

/// Bearer callers of the paired MCP endpoint act under their device capabilities alone.
fn paired(name: &str) -> bool {
    matches!(
        name,
        "lumen_media_library" | "lumen_paired_media_transcribe" | "lumen_speak"
    )
}

/// A task's desktop tool device: the Audio device whose grant revision frames the call.
fn desktop(call: &ToolCall) -> Option<Uuid> {
    match call.request.session.device {
        Device::Paired(device) if !paired(&call.name) => Some(device),
        _ => None,
    }
}
async fn revision(call: &mut ToolCall, device: Uuid, held: Option<i32>) -> Result<i32, ApiError> {
    sqlx::query_scalar("SELECT lumen_audio_device($1,$2)")
        .bind(device)
        .bind(held)
        .fetch_one(call.request.connection())
        .await
        .map_err(|e| {
            task_read::policy(
                e,
                "Die ursprüngliche Audio-Gerätefreigabe wurde geändert oder entzogen.",
            )
        })
}

async fn list(call: &mut ToolCall) -> Result<Value, ApiError> {
    if call.arguments != json!({}) {
        return Err(invalid());
    }
    let device = desktop(call);
    let mut held = None;
    let mut areas = None;
    if let Some(device) = device {
        held = Some(revision(call, device, None).await?);
        areas = Some(crate::audio_media::source_areas(&mut call.request, device).await?);
    }
    let owners = call.file_owners().await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'mime',mime,'size',size,'created',created,'version',version,'sha256',sha256,'area',CASE WHEN folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) OR purpose='photo_locked' THEN 'photos' WHEN purpose='note_asset' THEN 'notes' WHEN purpose='context' THEN 'tasks' WHEN purpose='task_result' THEN 'artifacts' ELSE 'drive' END) FROM files WHERE current AND NOT trashed AND mime=ANY($1) AND ($2::text[] IS NULL OR data_owner::text=ANY($2)) ORDER BY created DESC LIMIT 200")
        .bind(AUDIO_MIMES).bind(owners).fetch_all(call.request.connection()).await?;
    let mobile = matches!(call.request.session.device, Device::Mobile(_));
    let mut result = Vec::new();
    for SqlJson(mut row) in rows {
        let area = row["area"].as_str().unwrap_or("").to_owned();
        if areas
            .as_ref()
            .is_some_and(|held| !held.contains(&area.as_str()))
            || mobile && !call.request.session.capabilities.contains(&area)
        {
            continue;
        }
        if !mobile && let Some(fields) = row.as_object_mut() {
            fields.remove("area");
        }
        result.push(crate::drive::public_row(SqlJson(row)));
    }
    if let (Some(device), Some(held)) = (device, held) {
        revision(call, device, Some(held)).await?;
    }
    Ok(json!(result))
}

/// State and finished text of one Audio Studio job, paged; never a running job's partial text.
async fn result(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    let args: Result_ = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let device = desktop(call);
    let held = match device {
        Some(device) => Some(revision(call, device, None).await?),
        None => None,
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND NOT dismissed AND kind IN ('transcription','speech','radio_script','meeting_summary') FOR SHARE")
        .bind(args.id).fetch_optional(call.request.connection()).await?;
    let Some(SqlJson(row)) = row else {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Audio-Ergebnis nicht gefunden.",
        ));
    };
    // The task's original Audio grant and every live source reference, without its authority.
    sqlx::query("SELECT lumen_audio_task($1,false)")
        .bind(args.id)
        .execute(call.request.connection())
        .await
        .map_err(|e| {
            task_read::policy(
                e,
                "Die ursprüngliche Audio-Auftragsfreigabe ist nicht mehr gültig.",
            )
        })?;
    task_read::audio_sources(&mut call.request, args.id).await?;
    let owner = crate::photo_publish::owner(&row)?;
    task_read::audience(&mut call.request, &owner.sql(), &call.destination.clone()).await?;
    let sources: Vec<crate::task_sources::Source> =
        serde_json::from_value(row["attachments"].clone()).map_err(|_| invalid())?;
    let ids: Vec<Uuid> =
        serde_json::from_value(row["context_ids"].clone()).map_err(|_| invalid())?;
    if let Some(device) = device {
        crate::audio_media::source_access(&mut call.request, device, &sources).await?;
    }
    let references: Vec<_> = sources
        .into_iter()
        .filter(|source| source.mode == "reference")
        .collect();
    let destination = crate::file_upload::Owner::row(
        &sqlx::query("SELECT (o).user_id AS owner,(o).project_id AS project FROM (SELECT $1::text::lumen_data_owner o) d")
            .bind(&call.destination)
            .fetch_one(call.request.connection())
            .await?,
    )?;
    crate::task_sources::validate(
        &mut call.request,
        &references,
        &ids,
        &destination,
        db.origin(),
    )
    .await?;
    if let Some(media) = row["media_file"]
        .as_str()
        .and_then(|id| id.parse::<Uuid>().ok())
    {
        const GONE: ApiError = ApiError(
            StatusCode::FORBIDDEN,
            "Die Aufnahme ist nicht mehr freigegeben.",
        );
        // A trashed recording ends access to its transcript, as before.
        let area: Option<String> = sqlx::query_scalar(crate::task_create::AUDIO_MEDIA_AREA)
            .bind(media)
            .fetch_optional(call.request.connection())
            .await?;
        let area = area.ok_or(GONE)?;
        // A phone reads the transcript only while it may still read the recording's area.
        if let Device::Mobile(phone) = call.request.session.device {
            sqlx::query("SELECT lumen_lock_mobile($1,$2)")
                .bind(phone)
                .bind(&area)
                .execute(call.request.connection())
                .await
                .map_err(|e| task_read::policy(e, GONE.1))?;
        }
    }
    if let (Some(device), Some(held)) = (device, held) {
        revision(call, device, Some(held)).await?;
    }
    let text = if row["state"] == "completed" {
        row["result"].as_str().unwrap_or("")
    } else {
        ""
    };
    let end = args.offset + 12000;
    let mut answer = json!({"id":row["id"],"title":row["title"],"kind":row["kind"],"state":row["state"],
        "revision":row["revision"],
        "text":text.chars().skip(args.offset).take(12000).collect::<String>(),
        "next_offset":if text.chars().count() > end { Some(end) } else { None },
        "open_url":"/?app=media"});
    // A key `error` marks the call itself as failed (`tool_dispatch`): only a job that has a reason carries one.
    if row["error"]
        .as_str()
        .is_some_and(|reason| !reason.is_empty())
    {
        answer["error"] = row["error"].clone();
    }
    Ok(answer)
}

pub(crate) async fn execute(
    db: &Database,
    mut call: ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    let producer = match call.name.as_str() {
        "lumen_media_list" | "lumen_media_library" => {
            call.workflow(db).await?;
            let value = list(&mut call).await?;
            call.finish().await?;
            return Ok(value);
        }
        "lumen_media_result" => {
            call.workflow(db).await?;
            let value = result(db, &mut call).await?;
            call.finish().await?;
            return Ok(value);
        }
        "lumen_media_transcribe" | "lumen_paired_media_transcribe" => "transcribe",
        "lumen_media_speak" | "lumen_speak" => "speak",
        _ => return Err(invalid()),
    };
    let paired = paired(&call.name);
    crate::acts::staged(
        db,
        call,
        operation,
        |db, call| {
            Box::pin(async move {
                call.workflow(db).await?;
                // A paired MCP caller names its own retry key; a task's tool call is its own.
                let audio = desktop(call);
                let mut body = call.arguments.clone();
                let fields = body.as_object_mut().ok_or_else(invalid)?;
                let key = match (paired, fields.remove("request_id"), operation) {
                    (true, Some(Value::String(key)), None) => key,
                    (false, None, Some(operation)) => operation.to_string(),
                    _ => return Err(invalid()),
                };
                if fields.contains_key("idempotency_key") {
                    return Err(invalid());
                }
                fields.insert("idempotency_key".into(), json!(key));
                let intent = crate::audio::intent(producer, body)?;
                crate::task_create::media_tool(&mut call.request, db.origin(), intent, audio).await
            })
        },
        |mut call, (row, inserted)| async move {
            if inserted {
                let kind = row["kind"].as_str().ok_or_else(invalid)?;
                crate::task_create::media_ready(&mut call.request, kind).await?;
            }
            call.finish().await?;
            Ok(if paired {
                crate::task_api::public(row)
            } else {
                json!({"id":row["id"],"title":row["title"],"state":row["state"],"kind":row["kind"],
            "open_url":"/?app=media"})
            })
        },
    )
    .await
}
