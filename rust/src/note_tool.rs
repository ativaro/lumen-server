//! AI note access is narrower than the human Notes app and checks the whole audience.
use crate::{
    access::ToolCall,
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Read {
    id: Uuid,
}

const TARGET_DENIED: &str =
    "Das Ziel des Vorschlags ist für das ursprüngliche Code-Gerät nicht freigegeben.";

pub(crate) async fn read(call: &mut ToolCall) -> Result<Value, ApiError> {
    let args: Read = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    crate::infrastructure_guides::note_read_scope(call, args.id).await?;
    read_note(call, args.id).await
}
async fn read_note(call: &mut ToolCall, id: Uuid) -> Result<Value, ApiError> {
    let result:Option<(SqlJson<Value>,bool)>=sqlx::query_as(r#"
        SELECT jsonb_build_object('id',id,'title',title,'body',left(body,16000),'revision',revision,'holds_foreign',lumen_document_foreign(d)),
          NOT EXISTS(SELECT 1 FROM lumen_data_members($2::text::lumen_data_owner) recipient
            WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members(d.data_owner) allowed WHERE allowed.user_id=recipient.user_id))
        FROM documents d WHERE id=$1 AND kind='note' AND ai_allowed AND NOT deleted
    "#).bind(id).bind(&call.destination).fetch_optional(call.request.connection()).await?;
    let (result, allowed) = result.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Notiz nicht für Lumen freigegeben.",
    ))?;
    if !allowed {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.",
        ));
    }
    Ok(result.0)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    id: Uuid,
    revision: i64,
    title: String,
    body: String,
    #[serde(default)]
    reason: String,
    #[serde(default)]
    manual_review: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Connections {
    id: Uuid,
    revision: i64,
    targets: Vec<Uuid>,
    reason: String,
}

pub(crate) async fn propose(call: &mut ToolCall) -> Result<Value, ApiError> {
    let (edit, targets) = if call.name == "lumen_notes_propose_connections" {
        let args: Connections =
            serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
        if args.targets.is_empty()
            || args.targets.len() > 8
            || args.reason.is_empty()
            || args.reason.chars().count() > 2000
        {
            return Err(invalid());
        }
        let source = read_note(call, args.id).await?;
        let mut links = Vec::new();
        let mut seen = std::collections::HashSet::new();
        for target in &args.targets {
            if !seen.insert(*target) {
                continue;
            }
            let target = read_note(call, *target).await?;
            let url = format!("/?document={}", target["id"].as_str().ok_or_else(invalid)?);
            if !source["body"].as_str().unwrap_or("").contains(&url) {
                let title = target["title"]
                    .as_str()
                    .unwrap_or("")
                    .replace('\\', "\\\\")
                    .replace('[', "\\[")
                    .replace(']', "\\]")
                    .replace('\n', " ");
                links.push(format!("- [{title}]({url})"));
            }
        }
        if links.is_empty() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Verknüpfungen bestehen bereits.",
            ));
        }
        (
            Edit {
                id: args.id,
                revision: args.revision,
                title: source["title"].as_str().unwrap_or("").into(),
                body: format!(
                    "{}\n\n{}",
                    source["body"]
                        .as_str()
                        .unwrap_or("")
                        .trim_end_matches(lumen_memory::unicode::whitespace),
                    links.join("\n")
                ),
                reason: args.reason,
                manual_review: true,
            },
            args.targets,
        )
    } else {
        (
            serde_json::from_value::<Edit>(call.arguments.clone()).map_err(|_| invalid())?,
            vec![],
        )
    };
    crate::infrastructure_guides::note_scope(call, None, Some(edit.id)).await?;
    if edit.revision < 1
        || edit.title.is_empty()
        || edit.title.chars().count() > 200
        || edit.body.chars().count() > 16000
        || edit.reason.chars().count() > 2000
        || edit.title.contains('\0')
        || edit.body.contains('\0')
    {
        return Err(invalid());
    }
    let task = call.task_id().ok_or_else(invalid)?;
    // A saved Code tool proposes a note change only while its original device still holds
    // both the memory and the notes area.
    let tool: bool = sqlx::query_scalar("SELECT lumen_lock_code_tool_task($1)")
        .bind(task)
        .fetch_one(call.request.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    if tool {
        let device: Option<Uuid> =
            sqlx::query_scalar("SELECT tool_device_id FROM tasks WHERE id=$1")
                .bind(task)
                .fetch_one(call.request.connection())
                .await?;
        for area in ["memory", "notes"] {
            sqlx::query("SELECT lumen_lock_desktop_device($1,$2)")
                .bind(device.ok_or_else(invalid)?)
                .bind(area)
                .execute(call.request.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, TARGET_DENIED))?;
        }
    }
    crate::memory_proposals::create(
        &mut call.request,
        task,
        crate::memory_proposals::Proposal {
            operation: "remember".into(),
            memory_meta: None,
            document_id: Some(edit.id),
            document_revision: edit.revision,
            title: edit.title,
            body: edit.body,
            reason: edit.reason,
            manual_review: edit.manual_review,
            related_notes: targets,
        },
    )
    .await
}
