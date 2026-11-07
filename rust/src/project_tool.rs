//! Existing tool receipts call the same project operations as the authenticated HTTP app.
use crate::{
    access::ToolCall,
    api::{ApiError, invalid},
    project_collections,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct List {
    #[serde(default)]
    query: String,
    #[serde(default)]
    offset: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Create {
    title: String,
    #[serde(default)]
    notes: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    project_id: Uuid,
    revision: i64,
    title: String,
    #[serde(default)]
    notes: String,
    #[serde(default)]
    archived: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Tasks {
    project_id: Uuid,
    #[serde(default)]
    offset: i64,
    #[serde(default)]
    trashed: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReadTask {
    project_id: Uuid,
    item_id: Uuid,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CreateTask {
    project_id: Uuid,
    title: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Link {
    project_id: Uuid,
    revision: i64,
    kind: String,
    resource_id: Uuid,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Resources {
    kind: String,
    #[serde(default)]
    query: String,
    #[serde(default)]
    offset: i64,
}

async fn scope(
    call: &mut ToolCall,
    project: Option<Uuid>,
    read: bool,
    origin: &str,
) -> Result<(), ApiError> {
    let Some(task) = call.task_id() else {
        return Ok(());
    };
    let bound: Option<Uuid> =
        sqlx::query_scalar("SELECT project_id FROM project_chat_contexts WHERE task_id=$1")
            .bind(task)
            .fetch_optional(call.request.connection())
            .await?;
    if let Some(bound) = bound {
        if !read || project != Some(bound) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Ein anderes Projekt oder diese Änderung gehört nicht zu diesem Gespräch.",
            ));
        }
        sqlx::query("SELECT lumen_lock_project_chat_task($1,$2)")
            .bind(task)
            .bind(origin)
            .execute(call.request.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    Ok(())
}

pub(crate) async fn execute(
    call: &mut ToolCall,
    operation: Option<Uuid>,
    origin: &str,
) -> Result<Value, ApiError> {
    match call.name.as_str() {
        "lumen_projects_list" => {
            let args: List =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            scope(call, None, false, origin).await?;
            project_collections::list_values(&mut call.request, &args.query, args.offset, false)
                .await
        }
        "lumen_project_create" => {
            let args: Create =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            scope(call, None, false, origin).await?;
            project_collections::insert(
                &mut call.request,
                operation.ok_or_else(invalid)?,
                &args.title,
                &args.notes,
            )
            .await
        }
        "lumen_project_update" => {
            let args: Edit =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if args.revision < 1 {
                return Err(invalid());
            }
            scope(call, Some(args.project_id), false, origin).await?;
            crate::project_edit::apply(
                &mut call.request,
                args.project_id,
                args.revision,
                &args.title,
                &args.notes,
                args.archived,
            )
            .await
        }
        "lumen_project_link" | "lumen_project_unlink" => {
            let args: Link =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            scope(call, Some(args.project_id), false, origin).await?;
            crate::project_links::apply(
                &mut call.request,
                args.project_id,
                &args.kind,
                args.resource_id,
                args.revision,
                call.name == "lumen_project_unlink",
            )
            .await
        }
        "lumen_project_resources" => {
            let args: Resources =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            scope(call, None, false, origin).await?;
            crate::project_sources::search_values(
                &mut call.request,
                &args.kind,
                &args.query,
                args.offset,
                "all",
            )
            .await
        }
        "lumen_project_tasks" => {
            let args: Tasks =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if !(0..=5000).contains(&args.offset) {
                return Err(invalid());
            }
            scope(call, Some(args.project_id), true, origin).await?;
            project_collections::current(&mut call.request, args.project_id).await?;
            let rows = crate::project_tasks::values(
                &mut call.request,
                args.project_id,
                None,
                Some(args.trashed),
            )
            .await?;
            let next = (rows.len() > args.offset as usize + 50).then_some(args.offset + 50);
            let keys = [
                "id", "title", "done", "due", "archived", "revision", "action", "reminder",
            ];
            let items = rows
                .into_iter()
                .skip(args.offset as usize)
                .take(50)
                .map(|row| {
                    keys.iter()
                        .map(|key| ((*key).to_owned(), row[*key].clone()))
                        .collect::<serde_json::Map<_, _>>()
                })
                .collect::<Vec<_>>();
            Ok(json!({"items":items,"next_offset":next}))
        }
        "lumen_project_task_read" => {
            let args: ReadTask =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            scope(call, Some(args.project_id), true, origin).await?;
            project_collections::current(&mut call.request, args.project_id).await?;
            crate::project_tasks::values(
                &mut call.request,
                args.project_id,
                Some(args.item_id),
                None,
            )
            .await?
            .pop()
            .ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Projektaufgabe nicht gefunden.",
            ))
        }
        "lumen_project_task_create" => {
            let args: CreateTask =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            scope(call, Some(args.project_id), false, origin).await?;
            let id = operation.ok_or_else(invalid)?;
            crate::project_items::insert(
                &mut call.request,
                args.project_id,
                &crate::project_items::Create {
                    id,
                    parent_id: args.project_id,
                    kind: "manual".into(),
                    title: args.title,
                },
            )
            .await?;
            crate::project_tasks::values(&mut call.request, args.project_id, Some(id), None)
                .await?
                .pop()
                .ok_or_else(invalid)
        }
        _ => Err(invalid()),
    }
}
