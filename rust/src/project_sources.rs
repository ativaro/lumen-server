//! Bounded metadata lookup under the caller's resource RLS and current device grants.
use crate::{
    access::{Device, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde_json::Value;
use sqlx::types::Json;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) fn area(kind: &str) -> Result<&'static str, ApiError> {
    match kind {
        "note" => Ok("notes"),
        "file" | "folder" => Ok("drive"),
        "task" | "conversation" => Ok("tasks"),
        "project_task" | "url" => Ok("projects"),
        _ => Err(invalid()),
    }
}

pub(crate) async fn require(
    tx: &mut RequestTransaction,
    kind: &str,
    id: Uuid,
) -> Result<(), ApiError> {
    let mut area = area(kind)?;
    let grants = tx.project_resource_grants().await?;
    if matches!(tx.session.device, Device::Mobile(_)) && matches!(kind, "file" | "folder") {
        let query = if kind == "file" {
            "SELECT lumen_photo_contains(data_owner,folder_id) FROM files WHERE id=$1 AND current AND NOT trashed AND purpose='user'"
        } else {
            "SELECT lumen_photo_contains(data_owner,id) FROM file_folders WHERE id=$1 AND NOT trashed"
        };
        let photo: Option<bool> = sqlx::query_scalar(query)
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
        if photo.ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Inhalt nicht verfügbar oder nicht freigegeben.",
        ))? {
            area = "photos";
        }
    }
    if grants.is_some_and(|v| !v.iter().any(|g| g == area)) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    Ok(())
}

pub(crate) async fn resolve(
    tx: &mut RequestTransaction,
    references: &[(String, Uuid)],
) -> Result<HashMap<(String, Uuid), Value>, ApiError> {
    let grants = tx.project_resource_grants().await?;
    let allowed = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|g| g == area));
    let mobile = matches!(tx.session.device, Device::Mobile(_));
    let mut result = HashMap::new();
    for (kind, area, query) in [
        (
            "note",
            "notes",
            "SELECT id,jsonb_build_object('id',id,'title',title,'revision',revision,'ai_allowed',ai_allowed) FROM documents WHERE id=ANY($1) AND kind='note' AND NOT deleted",
        ),
        (
            "file",
            "drive",
            "SELECT a.id,jsonb_build_object('id',f.id,'anchor_id',f.family,'title',f.name,'mime',f.mime,'size',f.size,'revision',f.version) FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE a.id=ANY($1) AND a.purpose='user' AND NOT a.trashed AND f.purpose='user' AND f.current AND NOT f.trashed AND (NOT $2 OR CASE WHEN lumen_photo_contains(f.data_owner,f.folder_id) THEN $3 ELSE $4 END)",
        ),
        (
            "folder",
            "drive",
            "SELECT id,jsonb_build_object('id',id,'title',name,'revision',revision) FROM file_folders WHERE id=ANY($1) AND NOT trashed AND (NOT $2 OR CASE WHEN lumen_photo_contains(data_owner,id) THEN $3 ELSE $4 END)",
        ),
        (
            "task",
            "tasks",
            "SELECT id,jsonb_build_object('id',id,'title',title,'kind',kind,'state',state,'revision',revision) FROM tasks WHERE id=ANY($1) AND kind!='assistant' AND NOT dismissed",
        ),
        (
            "url",
            "projects",
            "SELECT id,jsonb_build_object('id',id,'title',title,'url',url,'revision',revision) FROM project_web_links WHERE id=ANY($1)",
        ),
        (
            "conversation",
            "tasks",
            "SELECT DISTINCT ON (conversation_id) conversation_id,jsonb_build_object('id',id,'conversation_id',conversation_id,'title',title,'state',state,'revision',revision,'kind',coalesce((SELECT CASE WHEN metadata->>'purpose' IN ('analysis','research') THEN metadata->>'purpose' ELSE 'assistant' END FROM project_chat_contexts WHERE task_id=tasks.id),'assistant')) FROM tasks WHERE conversation_id=ANY($1) AND kind='assistant' AND NOT dismissed ORDER BY conversation_id,created DESC,id DESC",
        ),
        (
            "project_task",
            "projects",
            "SELECT id,jsonb_build_object('id',id,'title',title,'kind',kind,'done',done,'archived',archived,'revision',revision,'state',CASE WHEN done THEN 'completed' ELSE coalesce((SELECT state FROM lumen_project_run_states(project_id) WHERE item_id=project_items.id),'open') END) FROM project_items WHERE id=ANY($1) AND kind!='project'",
        ),
    ] {
        let ids = references
            .iter()
            .filter(|(k, _)| k == kind)
            .map(|(_, id)| *id)
            .collect::<Vec<_>>();
        if ids.is_empty()
            || (!allowed(area)
                && !(mobile && matches!(kind, "file" | "folder") && allowed("photos")))
        {
            continue;
        }
        let rows: Vec<(Uuid, Json<Value>)> = if matches!(kind, "file" | "folder") {
            sqlx::query_as(query)
                .bind(&ids)
                .bind(mobile)
                .bind(allowed("photos"))
                .bind(allowed("drive"))
                .fetch_all(tx.connection())
                .await?
        } else {
            sqlx::query_as(query)
                .bind(&ids)
                .fetch_all(tx.connection())
                .await?
        };
        for (id, value) in rows {
            result.insert((kind.to_owned(), id), value.0);
        }
    }
    Ok(result)
}
