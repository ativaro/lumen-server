//! Bounded metadata lookup under the caller's resource RLS and current device grants.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::{
    Json as ResponseJson,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) async fn search(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<ResponseJson<Value>, ApiError> {
    let mut tx = crate::project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let kind = params.get("kind").map(String::as_str).ok_or_else(invalid)?;
    let query = params.get("query").map(String::as_str).unwrap_or("");
    let after = crate::project_collections::offset(params.get("offset"))?;
    let category = params.get("category").map(String::as_str).unwrap_or("all");
    let result = search_values(&mut tx, kind, query, after, category).await?;
    tx.commit().await?;
    Ok(ResponseJson(result))
}

/// What a project can take as material, searched by name.
pub(crate) async fn search_values(
    tx: &mut RequestTransaction,
    kind: &str,
    query: &str,
    after: i64,
    category: &str,
) -> Result<Value, ApiError> {
    area(kind)?;
    lookup(tx, kind, query, after, category).await
}

/// The same search over everything that has a name here: also projects, Inbox tasks and appointments, which Chat
/// links to but a project does not take as material.
pub(crate) async fn lookup(
    tx: &mut RequestTransaction,
    kind: &str,
    query: &str,
    after: i64,
    category: &str,
) -> Result<Value, ApiError> {
    let required = match kind {
        "project" => "projects",
        "inbox_task" | "event" | "mail" => "inbox",
        "recording" => "audio",
        "code" => "code",
        "system" | "incident" => "infrastructure",
        "bookmark" => "bookmarks",
        "household" => "household",
        _ => area(kind)?,
    };
    if !(0..=5000).contains(&after) {
        return Err(invalid());
    }
    if query.chars().count() > 200
        || !matches!(category, "all" | "results")
        || (category == "results" && !matches!(kind, "task" | "project_task"))
    {
        return Err(invalid());
    }
    let grants = tx.project_resource_grants().await?;
    let allowed = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|s| s == area));
    let mobile_files =
        matches!(tx.session.device, Device::Mobile(_)) && matches!(kind, "file" | "folder");
    if (mobile_files && !allowed("photos") && !allowed("drive"))
        || (!mobile_files && !allowed(required))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    let selection = match kind {
        "note" => "SELECT id,title,updated FROM documents WHERE kind='note' AND NOT deleted",
        "file" => {
            "SELECT id,name AS title,updated FROM files WHERE purpose='user' AND current AND NOT trashed"
        }
        "folder" => {
            "SELECT id,name AS title,created AS updated FROM file_folders WHERE NOT trashed"
        }
        "url" => "SELECT id,title,updated FROM project_web_links",
        "project" => "SELECT id,title,updated FROM project_collections WHERE NOT archived",
        "inbox_task" => {
            "SELECT id,title,updated FROM inbox_tasks WHERE NOT trashed AND state='ready'"
        }
        "event" => {
            "SELECT id,payload->>'title' AS title,updated FROM inbox_calendar_events WHERE payload->>'_trashed' IS DISTINCT FROM 'true'"
        }
        "mail" => {
            "SELECT m.id,coalesce(m.metadata->>'subject','') AS title,m.created AS updated FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked"
        }
        "recording" => "SELECT id,title,updated FROM audio_records WHERE NOT archived",
        "code" => "SELECT id,title,updated FROM code_library WHERE NOT archived",
        "system" => "SELECT id,name AS title,created AS updated FROM infrastructure_systems",
        "incident" => "SELECT id,title,opened AS updated FROM infrastructure_incidents",
        "bookmark" => {
            "SELECT id,name AS title,created AS updated FROM bookmarks WHERE deleted IS NULL"
        }
        "household" => "SELECT id,title,updated FROM household WHERE NOT archived",
        "task" => {
            concat!(
                "SELECT id,title,updated,kind AS task_kind FROM tasks WHERE kind!='assistant' AND NOT dismissed AND ",
                crate::task_read::listed!("tasks")
            )
        }
        "project_task" => {
            "SELECT id,title,updated,kind AS task_kind FROM project_items WHERE kind NOT IN ('project','initiative') AND NOT archived"
        }
        "conversation" => {
            concat!(
                "SELECT DISTINCT ON(conversation_id) conversation_id AS id,title,created AS updated FROM tasks WHERE kind='assistant' AND NOT dismissed AND ",
                crate::task_read::listed!("tasks"),
                " AND conversation_id IS NOT NULL ORDER BY conversation_id,created DESC,id DESC"
            )
        }
        _ => return Err(invalid()),
    };
    let mut sql = sqlx::QueryBuilder::<sqlx::Postgres>::new("SELECT to_jsonb(r) FROM (");
    sql.push(selection);
    if mobile_files {
        sql.push(if kind == "file" {
            " AND CASE WHEN lumen_photo_contains(data_owner,folder_id) THEN "
        } else {
            " AND CASE WHEN lumen_photo_contains(data_owner,id) THEN "
        });
        sql.push_bind(allowed("photos"))
            .push(" ELSE ")
            .push_bind(allowed("drive"))
            .push(" END");
    }
    sql.push(") r WHERE strpos(lower(title),lower(")
        .push_bind(query)
        .push("))>0");
    if category == "results" {
        sql.push(" AND task_kind IN ('analysis','research','photo_analyze')");
    }
    sql.push(" ORDER BY updated DESC,id LIMIT 51 OFFSET ")
        .push_bind(after);
    let rows = sql
        .build_query_scalar::<Json<Value>>()
        .fetch_all(tx.connection())
        .await?;
    let next = (rows.len() > 50).then_some(after + 50);
    let items = rows
        .into_iter()
        .take(50)
        .map(|row| {
            let mut row = crate::drive::public_row(row);
            row["kind"] = json!(kind);
            row
        })
        .collect::<Vec<_>>();
    Ok(json!({"items":items,"next_offset":next}))
}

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
            "SELECT id,jsonb_build_object('id',id,'title',title,'kind',kind,'state',state,'revision',revision) FROM tasks WHERE id=ANY($1) AND (kind!='assistant' OR jsonb_exists(engine_trace,'audio')) AND NOT dismissed",
        ),
        (
            "url",
            "projects",
            "SELECT id,jsonb_build_object('id',id,'title',title,'url',url,'revision',revision) FROM project_web_links WHERE id=ANY($1)",
        ),
        (
            "conversation",
            "tasks",
            "SELECT DISTINCT ON (conversation_id) conversation_id,jsonb_build_object('id',id,'conversation_id',conversation_id,'title',title,'state',state,'revision',revision,'kind',coalesce((SELECT CASE WHEN metadata->>'purpose' IN ('analysis','research') THEN metadata->>'purpose' ELSE 'assistant' END FROM project_chat_contexts WHERE task_id=tasks.id),'assistant')) || coalesce((SELECT jsonb_build_object('format',metadata->'format') FROM project_chat_contexts WHERE task_id=tasks.id AND metadata->>'format' IS NOT NULL),'{}'::jsonb) || coalesce((SELECT jsonb_build_object('output',jsonb_build_object('id',root.id,'title',root.title,'kind',pc.metadata->>'purpose','format',pc.metadata->>'format','state',root.state)) FROM tasks root JOIN project_chat_contexts pc ON pc.task_id=root.id WHERE root.id=tasks.conversation_id AND root.actor_id=lumen_uid() AND pc.metadata->>'format' IS NOT NULL AND NOT root.dismissed),'{}'::jsonb) FROM tasks WHERE conversation_id=ANY($1) AND kind='assistant' AND NOT dismissed ORDER BY conversation_id,created DESC,id DESC",
        ),
        (
            "project_task",
            "projects",
            "SELECT id,jsonb_build_object('id',id,'title',title,'kind',kind,'done',done,'archived',archived,'revision',revision,'project_id',project_id,'state',CASE WHEN done THEN 'completed' ELSE coalesce((SELECT state FROM lumen_project_run_states(project_id) WHERE item_id=project_items.id),'open') END) FROM project_items WHERE id=ANY($1) AND kind!='project'",
        ),
        (
            "project",
            "projects",
            "SELECT id,jsonb_build_object('id',id,'title',title,'archived',archived) FROM project_collections WHERE id=ANY($1)",
        ),
        (
            "inbox_task",
            "inbox",
            "SELECT id,jsonb_build_object('id',id,'title',title,'done',done,'due',due) FROM inbox_tasks WHERE id=ANY($1) AND NOT trashed AND state='ready'",
        ),
        (
            "event",
            "inbox",
            "SELECT e.id,jsonb_build_object('id',e.id,'title',e.payload->>'title','start',e.payload->'start','calendar_id',e.calendar_id,'calendar',c.title) FROM inbox_calendar_events e JOIN inbox_calendars c ON c.id=e.calendar_id WHERE e.id=ANY($1) AND e.payload->>'_trashed' IS DISTINCT FROM 'true'",
        ),
        (
            "mail",
            "inbox",
            "SELECT m.id,jsonb_build_object('id',m.id,'title',coalesce(m.metadata->>'subject',''),'sender',m.metadata->>'sender') FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked WHERE m.id=ANY($1)",
        ),
        (
            "recording",
            "audio",
            "SELECT id,jsonb_build_object('id',id,'title',title) FROM audio_records WHERE id=ANY($1) AND NOT archived",
        ),
        (
            "code",
            "code",
            "SELECT id,jsonb_build_object('id',id,'title',title,'type',kind) FROM code_library WHERE id=ANY($1) AND NOT archived",
        ),
        (
            "system",
            "infrastructure",
            "SELECT id,jsonb_build_object('id',id,'title',name,'location',location) FROM infrastructure_systems WHERE id=ANY($1)",
        ),
        (
            "incident",
            "infrastructure",
            "SELECT id,jsonb_build_object('id',id,'title',title,'done',state='closed') FROM infrastructure_incidents WHERE id=ANY($1)",
        ),
        (
            "bookmark",
            "bookmarks",
            "SELECT id,jsonb_build_object('id',id,'title',name,'url',url) FROM bookmarks WHERE id=ANY($1) AND deleted IS NULL",
        ),
        (
            "household",
            "household",
            "SELECT id,jsonb_build_object('id',id,'title',title,'type',kind,'due',due) FROM household WHERE id=ANY($1) AND NOT archived",
        ),
        (
            "memory",
            "memory",
            "SELECT id,jsonb_build_object('id',id,'title',title) FROM documents WHERE id=ANY($1) AND kind='memory' AND NOT deleted",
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
