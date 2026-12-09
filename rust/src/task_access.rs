//! App-specific task readers; the visible app never grants another app's results.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::ApiError,
    task_read,
};
use axum::http::{StatusCode, Uri};
use serde_json::Value;
use sqlx::{Row, types::Json};
use uuid::Uuid;
fn denied() -> ApiError {
    ApiError(StatusCode::FORBIDDEN, task_read::DENIED)
}

pub(crate) async fn reader(
    db: &Database,
    tx: &mut RequestTransaction,
    uri: &Uri,
) -> Result<(), ApiError> {
    let origin = db.origin();
    let Device::Desktop { id, ref app } = tx.session.device else {
        return task_read::check_reader_area(tx, origin, "tasks").await;
    };
    let app = app.clone();
    let segments = uri
        .path()
        .split('/')
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    let details = segments.len() == 3 && segments[1] == "tasks";
    // assistant-tools: tool evidence follows the history reader apps.
    let history =
        segments.len() == 4 && segments[1] == "tasks" && matches!(segments[3], "history" | "tools");
    let activity = segments.len() == 4 && segments[1] == "tasks" && segments[3] == "events";
    let latest = segments.len() == 3 && segments[1] == "conversations";
    if !(details
        && matches!(
            app.as_str(),
            "projects" | "code" | "audio" | "compose" | "inbox" | "photos"
        )
        || history && matches!(app.as_str(), "projects" | "code" | "audio" | "inbox")
        || activity && matches!(app.as_str(), "projects" | "code" | "audio" | "photos")
        || latest && app == "projects")
    {
        return Err(denied());
    }
    app_reader(tx, id, &app, origin).await?;
    match segments[2].parse() {
        Ok(task) if app == "code" => tool_sources(db, tx, task).await,
        _ => Ok(()),
    }
}

/// The Code app reads a saved tool's task only while the tool's recorded sources still hold,
/// as the former owner checked on every Code app read: a manual edit (409) or a withdrawn
/// source (403) closes it. Its own approved revisions stay readable.
pub(crate) async fn tool_sources(
    db: &Database,
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<(), ApiError> {
    let tool: bool = sqlx::query_scalar("SELECT lumen_lock_code_tool_task($1)")
        .bind(task)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    if !tool {
        return Ok(());
    }
    let row: Json<Value> = sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    crate::proposal_sources::validate(db, tx, &row.0).await
}

pub(crate) async fn app_reader(
    tx: &mut RequestTransaction,
    id: Uuid,
    app: &str,
    origin: &str,
) -> Result<(), ApiError> {
    let area = match app {
        "compose" => "translate",
        "audio" => "media",
        other => other,
    };
    sqlx::query("SELECT lumen_lock_desktop_session($1,$2,$3,$4)")
        .bind(id)
        .bind(&tx.session.csrf)
        .bind(origin)
        .bind(area)
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    let query = match app {
        "projects" => "SELECT lumen_lock_project_chat_device($1,NULL)",
        "code" => "SELECT lumen_lock_code_workflow_device($1,NULL)",
        "audio" => "SELECT lumen_audio_device($1,NULL)",
        "inbox" => "SELECT lumen_lock_inbox_task($1)",
        "compose" => return task_read::check_reader_area(tx, origin, "tasks").await,
        "photos" => "SELECT lumen_lock_desktop_device($1,'tasks')",
        _ => return Err(denied()),
    };
    sqlx::query(query)
        .bind(id)
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    if app == "inbox"
        && tx
            .project_resource_grants()
            .await?
            .is_none_or(|v| !v.iter().any(|g| g == "tasks"))
    {
        return Err(denied());
    }
    Ok(())
}

pub(crate) async fn bound(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
) -> Result<bool, ApiError> {
    let Device::Desktop {
        id: device,
        ref app,
    } = tx.session.device
    else {
        return Err(denied());
    };
    let app = app.clone();
    app_reader(tx, device, &app, origin).await?;
    match app.as_str() {
        "photos" => {
            let row = sqlx::query("SELECT media_file,photo_import_id FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND kind IN ('photo_process','photo_ocr','photo_analyze','photo_edit','photo_import') AND target='server' AND NOT tools_enabled")
                .bind(id).fetch_optional(tx.connection()).await?.ok_or_else(denied)?;
            if let Some(file) = row.try_get::<Option<Uuid>, _>("media_file")? {
                crate::photo_catalog::original(tx, file).await?;
            } else if let Some(import) = row.try_get::<Option<Uuid>, _>("photo_import_id")? {
                crate::photo_submit::manifest(tx, import).await?;
            } else {
                return Err(denied());
            }
            let csrf = tx.session.csrf.clone();
            return sqlx::query_scalar(
                "SELECT lumen_lock_desktop_task_result($1,$2,'photos',$3,$4,'tasks')",
            )
            .bind(id)
            .bind(origin)
            .bind(device)
            .bind(csrf)
            .fetch_one(tx.connection())
            .await
            .map_err(|e| task_read::policy(e, task_read::DENIED));
        }
        "projects" => {
            let project:Option<Uuid>=sqlx::query_scalar("SELECT p.project_id FROM tasks t JOIN project_chat_contexts p ON p.task_id=t.id WHERE t.id=$1 AND t.actor_id=lumen_uid()")
                .bind(id).fetch_optional(tx.connection()).await?;
            let project = project.ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Dieses Gespräch gehört nicht zum Projekt.",
            ))?;
            crate::project_collections::current(tx, project).await?;
            sqlx::query("SELECT lumen_lock_project_chat_task($1,$2)")
                .bind(id)
                .bind(origin)
                .execute(tx.connection())
                .await
                .map_err(|e| task_read::policy(e, task_read::DENIED))?;
        }
        "audio" => {
            let task:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND (kind IN ('transcription','speech','radio_script','meeting_summary') AND NOT tools_enabled OR jsonb_exists(engine_trace,'audio')) AND target='server'")
                .bind(id).fetch_optional(tx.connection()).await?;
            let task = task.ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Dieser Auftrag gehört nicht zu Audio Studio.",
            ))?;
            sqlx::query("SELECT lumen_audio_task($1,false)")
                .bind(id)
                .execute(tx.connection())
                .await
                .map_err(|e| task_read::policy(e, task_read::DENIED))?;
            task_read::audio_sources(tx, id).await?;
            let mut required = std::collections::HashSet::new();
            let kinds:Vec<String>=sqlx::query_scalar("SELECT DISTINCT kind FROM documents WHERE id IN(SELECT jsonb_array_elements_text(context_ids)::uuid FROM tasks WHERE id=$1)").bind(id).fetch_all(tx.connection()).await?;
            for kind in &kinds {
                required.insert(match kind.as_str() {
                    "note" => "memory",
                    "memory" => "memory_sync",
                    "project" => "projects",
                    _ => return Err(denied()),
                });
            }
            for r in task.0["attachments"].as_array().ok_or_else(denied)? {
                required.insert(match r["kind"].as_str() {
                    Some("note") => "memory",
                    Some("file") => "artifacts",
                    Some("conversation") => "tasks",
                    _ => return Err(denied()),
                });
            }
            let areas:Vec<String>=sqlx::query_scalar("SELECT CASE WHEN lumen_photo_contains(data_owner,folder_id) OR purpose='photo_locked' THEN 'photos' WHEN purpose='note_asset' THEN 'notes' WHEN purpose='context' THEN 'tasks' WHEN purpose='task_result' THEN 'artifacts' ELSE 'drive' END FROM files WHERE id IN(SELECT (ref->>'id')::uuid FROM tasks t,jsonb_array_elements(t.attachments) ref WHERE t.id=$1 AND ref->>'kind'='file') OR id=(SELECT media_file FROM tasks WHERE id=$1)").bind(id).fetch_all(tx.connection()).await?;
            required.extend(areas.iter().map(String::as_str));
            for area in required {
                sqlx::query("SELECT lumen_lock_desktop_device($1,$2)")
                    .bind(device)
                    .bind(area)
                    .execute(tx.connection())
                    .await
                    .map_err(|e| task_read::policy(e, task_read::DENIED))?;
            }
            app_reader(tx, device, &app, origin).await?;
            return Ok(task.0["kind"] != "speech");
        }
        "code" => {
            let native: bool = sqlx::query_scalar("SELECT lumen_lock_code_native_turn($1,false)")
                .bind(id)
                .fetch_one(tx.connection())
                .await
                .map_err(|e| task_read::policy(e, task_read::DENIED))?;
            if native {
                let entry=sqlx::query("SELECT c.id,c.kind,c.archived,c.project_id FROM code_native_turns n JOIN code_library c ON c.id=n.entry_id WHERE n.task_id=$1").bind(id).fetch_one(tx.connection()).await?;
                if entry.try_get::<bool, _>("archived")?
                    || entry.try_get::<&str, _>("kind")? != "code"
                {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Das Code-Projekt ist nicht zur Bearbeitung verfügbar.",
                    ));
                }
                if let Some(project) = entry.try_get::<Option<Uuid>, _>("project_id")? {
                    crate::project_collections::current(tx, project).await?;
                }
            } else {
                // A PDF task is never a Code result, whatever its request key looks like.
                let pdf: bool = sqlx::query_scalar(
                    "SELECT EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND kind='compose_pdf')",
                )
                .bind(id)
                .fetch_one(tx.connection())
                .await?;
                if pdf {
                    return Err(denied());
                }
                let tool: bool = sqlx::query_scalar("SELECT lumen_lock_code_tool_task($1)")
                    .bind(id)
                    .fetch_one(tx.connection())
                    .await
                    .map_err(|e| task_read::policy(e, task_read::DENIED))?;
                let plan: Option<bool> =
                    sqlx::query_scalar("SELECT lumen_code_plan_task_readable($1)")
                        .bind(id)
                        .fetch_one(tx.connection())
                        .await?;
                if plan == Some(false) {
                    return Err(denied());
                }
                let entry:bool=sqlx::query_scalar("WITH RECURSIVE lineage AS(SELECT id,rerun_of,routine_id,idempotency_key,actor_id FROM tasks WHERE id=$1 UNION SELECT t.id,t.rerun_of,t.routine_id,t.idempotency_key,t.actor_id FROM tasks t JOIN lineage l ON t.id=l.rerun_of) SELECT EXISTS(SELECT 1 FROM code_library e WHERE EXISTS(SELECT 1 FROM lineage l WHERE l.id=e.last_task OR l.routine_id::text=e.definition->>'routine_id' OR (l.actor_id=e.owner_id AND l.idempotency_key LIKE ANY(ARRAY['code:'||e.id||':%','code-native:'||e.id||':%','tool-test:'||e.id||':%','block-proposal:'||e.id||':%'])) OR (l.actor_id=e.owner_id AND EXISTS(SELECT 1 FROM code_block_runs b WHERE b.entry_id=e.id AND l.idempotency_key LIKE 'block:'||b.id||':%')) OR l.id::text IN(SELECT s->>'task_id' FROM code_block_runs b,LATERAL jsonb_array_elements(b.value->'steps') s WHERE b.entry_id=e.id))) AND EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND actor_id=lumen_uid())")
                    .bind(id).fetch_one(tx.connection()).await?;
                if !tool && plan.is_none() && !entry {
                    return Err(ApiError(
                        StatusCode::NOT_FOUND,
                        "Dieser Auftrag gehört nicht zur Code-Sammlung.",
                    ));
                }
            }
        }
        "inbox" => {
            let row = sqlx::query("SELECT kind,target,tools_enabled,attachments,conversation_id FROM tasks WHERE id=$1 FOR SHARE")
                .bind(id).fetch_optional(tx.connection()).await?.ok_or_else(denied)?;
            let mut proof =
                task_read::inbox_context(&row.try_get::<Json<Value>, _>("attachments")?.0)?;
            let root: Uuid = row.try_get("conversation_id")?;
            if !proof
                && root != id
                && let Some(refs) = sqlx::query_scalar::<_, Json<Value>>(
                    "SELECT attachments FROM tasks WHERE id=$1 FOR SHARE",
                )
                .bind(root)
                .fetch_optional(tx.connection())
                .await?
            {
                proof = task_read::inbox_context(&refs.0)?;
            }
            if !proof
                || row.try_get::<&str, _>("kind")? != "assistant"
                || row.try_get::<&str, _>("target")? != "server"
                || !row.try_get::<bool, _>("tools_enabled")?
            {
                return Err(denied());
            }
            return Ok(false);
        }
        _ => return Err(denied()),
    }
    app_reader(tx, device, &app, origin).await?;
    Ok(true)
}
