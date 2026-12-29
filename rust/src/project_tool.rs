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

async fn read_project(call: &mut ToolCall, project: Uuid, offset: i64) -> Result<Value, ApiError> {
    use sqlx::types::Json as SqlJson;
    let context: Option<SqlJson<Value>> = if let Some(task) = call.task_id() {
        sqlx::query_scalar("SELECT to_jsonb(p) FROM project_chat_contexts p WHERE task_id=$1")
            .bind(task)
            .fetch_optional(call.request.connection())
            .await?
    } else {
        None
    };
    let Some(context) = context else {
        return project_collections::details(&mut call.request, project, offset).await;
    };
    project_collections::current(&mut call.request, project).await?;
    let all = context.0["sources"].as_array().ok_or_else(invalid)?;
    let mut sources = all
        .iter()
        .skip(offset as usize)
        .take(50)
        .cloned()
        .collect::<Vec<_>>();
    let next = (all.len() > offset as usize + 50).then_some(offset + 50);
    let visible = source_versions(&mut call.request, project, &sources).await?;
    for source in &mut sources {
        let id = source["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let kind = source["kind"].as_str().ok_or_else(invalid)?.to_owned();
        match visible
            .get(&(kind.clone(), id))
            .filter(|_| source["eligible"] == true)
        {
            Some(_) if standing(&visible, &kind, id, &source["revision"]).is_none() => {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Die ausgewählte Quellfassung stimmt nicht überein.",
                ));
            }
            Some(_) => {}
            None => {
                source["title"] = Value::Null;
                source["eligible"] = json!(false);
                source["reason"] = json!("Inhalt nicht mehr verfügbar");
            }
        }
    }
    let mut metadata = context.0["metadata"].clone();
    metadata["id"] = json!(project);
    metadata["revision"] = context.0["project_revision"].clone();
    Ok(json!({"project":metadata,"sources":sources,"next_offset":next}))
}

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
    // What a call does not name stays.
    title: Option<String>,
    notes: Option<String>,
    archived: Option<bool>,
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

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReadProject {
    project_id: Uuid,
    #[serde(default)]
    offset: i64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ChangeTask {
    project_id: Uuid,
    item_id: Uuid,
    revision: i64,
    changes: serde_json::Map<String, Value>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reminder {
    project_id: Uuid,
    item_id: Uuid,
    revision: i64,
    // What a call does not name stays; an empty `due` cancels.
    due: Option<String>,
    phone: Option<bool>,
    #[serde(default)]
    reminder_revision: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ArchiveTask {
    project_id: Uuid,
    item_id: Uuid,
    revision: i64,
    archived: bool,
}

pub(crate) async fn scope(
    call: &mut ToolCall,
    project: Option<Uuid>,
    read: bool,
    origin: &str,
) -> Result<(), ApiError> {
    let Some(task) = call.task_id() else {
        return Ok(());
    };
    // The one project a conversation belongs to; a run held to a shared Bestand (`bestand_only`)
    // has none and reads none of the owner's.
    let bound: Option<Uuid> =
        sqlx::query_scalar("SELECT project_id FROM project_chat_contexts WHERE task_id=$1")
            .bind(task)
            .fetch_optional(call.request.connection())
            .await?;
    if crate::tool_dispatch::bestand_only(&mut call.request, task).await? && bound.is_none() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Lauf arbeitet im gemeinsam betreuten Bestand. Die Projekte des Besitzers liest er nicht.",
        ));
    }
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

/// Publishing a linked Code action and reading its result may ask a mailbox or calendar: the call is taken by value,
/// so that it can end before that wait and be proven again after it (`tool::unlocked`).
pub(crate) async fn linked(
    db: &crate::access::Database,
    mut call: ToolCall,
    operation: Option<Uuid>,
    proof: &[u8],
) -> Result<Value, ApiError> {
    if call.name == "lumen_project_task_action" {
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Action {
            project_id: Uuid,
            item_id: Uuid,
            revision: i64,
        }
        return crate::acts::staged(
            db,
            call,
            operation,
            |db, call| {
                Box::pin(async move {
                    let args: Action =
                        serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
                    scope(call, Some(args.project_id), true, db.origin()).await?;
                    let operation = operation.ok_or_else(invalid)?;
                    crate::project_code::linked(
                        &mut call.request,
                        args.project_id,
                        args.item_id,
                        args.revision,
                        operation,
                    )
                    .await
                })
            },
            |call, linked| async move {
                let (call, result) =
                    crate::project_code::start_value(db, call, proof, linked).await?;
                call.finish().await?;
                Ok(result)
            },
        )
        .await;
    }
    let args: ReadTask = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    scope(&mut call, Some(args.project_id), true, db.origin()).await?;
    let (project, item) = (args.project_id, args.item_id);
    let mut result =
        crate::project_code::result_value(db, &mut call.request, project, item).await?;
    if result["kind"] == "flow" {
        let run = result["run"].take();
        let (next, run) =
            crate::project_code::shown_to_tool(db, call, proof, project, item, run).await?;
        call = next;
        result["run"] = run;
    }

    call.finish().await?;
    Ok(result)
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
            let mut answer = project_collections::list_values(
                &mut call.request,
                &args.query,
                args.offset,
                false,
            )
            .await?;
            // It counts by content (`reads_foreign: "content"`): each row says it, the answer what one of them does.
            crate::outflow::mark_projects(&mut call.request, &mut answer["items"]).await?;
            answer["holds_foreign"] = json!(crate::outflow::delivered(&answer["items"]));
            Ok(answer)
        }
        "lumen_project_read" => {
            let args: ReadProject =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if !(0..=5000).contains(&args.offset) {
                return Err(invalid());
            }
            scope(call, Some(args.project_id), true, origin).await?;
            let mut answer = read_project(call, args.project_id, args.offset).await?;
            // It counts by content (`reads_foreign: "content"`): foreign unless all it shows is surely hers.
            let own = crate::outflow::own_read(
                &mut call.request,
                &call.name,
                &call.arguments,
                &answer,
                &[],
                &Default::default(),
                None,
            )
            .await?;
            answer["holds_foreign"] = json!(!own);
            Ok(answer)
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
            let mut set: serde_json::Map<String, Value> = [
                ("title", json!(args.title)),
                ("notes", json!(args.notes)),
                ("archived", json!(args.archived)),
            ]
            .into_iter()
            .filter(|(_, value)| !value.is_null())
            .map(|(key, value)| (key.to_owned(), value))
            .collect();
            if set.is_empty() {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Nenne, was sich ändern soll: title, notes oder archived.",
                ));
            }
            if args.revision < 1 {
                return Err(invalid());
            }
            scope(call, Some(args.project_id), false, origin).await?;
            // On her yes: the project as the steps before it on the card left it, and what it did not name or set out to
            // change is what stands now.
            let (revision, base) = crate::acts::chain(call, args.project_id, args.revision).await?;
            if let Some(base) = &base {
                crate::acts::meant(&mut set, |key, value| base.get(key) == Some(value));
            }
            let was =
                crate::project_collections::current(&mut call.request, args.project_id).await?;
            let field = |key: &str| set.get(key).unwrap_or(&was[key]);
            let mut saved = crate::project_edit::apply(
                &mut call.request,
                args.project_id,
                revision,
                field("title").as_str().ok_or_else(invalid)?,
                field("notes").as_str().ok_or_else(invalid)?,
                field("archived") == true,
            )
            .await?;
            crate::acts::way_back(call.allowed(), &mut saved, |saved| {
                json!({"op":"project_update","project":args.project_id,"revision":saved["revision"],
                    "before":{"title":was["title"],"notes":was["notes"],"archived":was["archived"]},
                    "target":args.project_id,"from":revision,"to":saved["revision"]})
            });
            Ok(saved)
        }
        "lumen_project_link" | "lumen_project_unlink" => {
            let args: Link =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            scope(call, Some(args.project_id), false, origin).await?;
            let unlink = call.name == "lumen_project_unlink";
            // What a mail stands as in a project is a web link under a name of its own (`project_links::link`).
            let (kind, resource) = match args.kind.as_str() {
                "mail" => (
                    "url",
                    Uuid::new_v5(&args.resource_id, args.project_id.as_bytes()),
                ),
                kind => (kind, args.resource_id),
            };
            // A link that was there is what the way back of its removal puts back.
            let existed: bool = unlink
                && call.allowed()
                && sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind=$2 AND resource_id=$3)")
                    .bind(args.project_id)
                    .bind(kind)
                    .bind(resource)
                    .fetch_one(call.request.connection())
                    .await?;
            // On her yes: the project as the steps before it on the card left it.
            let (revision, _) = crate::acts::chain(call, args.project_id, args.revision).await?;
            let mut done = crate::project_links::link(
                &mut call.request,
                args.project_id,
                &args.kind,
                args.resource_id,
                revision,
                unlink,
                origin,
            )
            .await?;
            if existed {
                crate::acts::way_back(call.allowed(), &mut done, |project| {
                    json!({"op":"project_link","restore":true,"project":args.project_id,"resource_kind":kind,"resource_id":resource,"revision":project["revision"],
                        "target":args.project_id,"from":revision,"to":project["revision"]})
                });
            } else if !unlink {
                // What a link put into the project, the way back takes out again (a mail by the same name as it was put in).
                crate::acts::way_back(call.allowed(), &mut done, |project| {
                    json!({"op":"project_link","project":args.project_id,"resource_kind":args.kind,"resource_id":args.resource_id,"revision":project["revision"],
                        "target":args.project_id,"from":revision,"to":project["revision"],"before":{}})
                });
            }
            Ok(done)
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
        "lumen_project_task_update" => {
            let args: ChangeTask =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if args.revision < 1
                || args.changes.keys().any(|s| {
                    !matches!(
                        s.as_str(),
                        "title" | "notes" | "done" | "due" | "code_entry_id" | "code_revision"
                    )
                })
            {
                return Err(invalid());
            }
            scope(call, Some(args.project_id), false, origin).await?;
            let (_, item) =
                crate::project_tasks::locking(&mut call.request, args.project_id, args.item_id)
                    .await?;
            let mut body = serde_json::Map::new();
            for field in [
                "title",
                "notes",
                "done",
                "due",
                "code_entry_id",
                "code_revision",
            ] {
                body.insert(field.into(), item[field].clone());
            }
            body.extend(args.changes);
            body.insert("revision".into(), json!(args.revision));
            crate::project_tasks::apply(
                &mut call.request,
                args.project_id,
                args.item_id,
                Value::Object(body),
            )
            .await
        }
        "lumen_project_task_remind" => {
            let args: Reminder =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if args.revision < 1 || args.reminder_revision < 0 {
                return Err(invalid());
            }
            scope(call, Some(args.project_id), false, origin).await?;
            // What stands is what the task shows (`project_tasks::values`): a snoozed time, and none once the notice is done.
            let stands: Option<sqlx::types::Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('due',coalesce(n.snoozed_until,r.due),'phone',r.phone) FROM project_task_reminders r JOIN notifications n ON n.id=r.notification_id WHERE r.item_id=$1 AND r.user_id=lumen_uid() AND NOT n.resolved AND NOT n.archived")
                .bind(args.item_id)
                .fetch_optional(call.request.connection())
                .await?;
            let due = match args.due {
                Some(due) if due.is_empty() => Value::Null,
                Some(due) => json!(due),
                None => stands.as_ref().map(|r| r.0["due"].clone()).ok_or(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Noch keine Erinnerung: Nenne due.",
                ))?,
            };
            let phone = args
                .phone
                .unwrap_or_else(|| stands.is_some_and(|r| r.0["phone"] == true));
            crate::project_reminders::apply(&mut call.request,args.project_id,args.item_id,json!({"revision":args.revision,"reminder_revision":args.reminder_revision,"phone":phone,"due":due})).await
        }
        "lumen_project_task_archive" => {
            let args: ArchiveTask =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if args.revision < 1 {
                return Err(invalid());
            }
            scope(call, Some(args.project_id), false, origin).await?;
            // What stood before is what the way back puts back.
            let before: bool = sqlx::query_scalar(
                "SELECT archived FROM project_items WHERE project_id=$1 AND id=$2",
            )
            .bind(args.project_id)
            .bind(args.item_id)
            .fetch_optional(call.request.connection())
            .await?
            .unwrap_or(false);
            let mut done = crate::project_items::archive_item(
                &mut call.request,
                args.project_id,
                args.item_id,
                args.revision,
                args.archived,
                true,
            )
            .await?;
            crate::acts::way_back(
                call.allowed(),
                &mut done,
                |task| json!({"op":"project_task","project":args.project_id,"item":args.item_id,"revision":task["revision"],"archived":before}),
            );
            Ok(done)
        }
        "lumen_project_task_actions" => {
            let args: ReadProject =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            scope(call, Some(args.project_id), false, origin).await?;
            project_collections::current(&mut call.request, args.project_id).await?;
            crate::project_tasks::action_values(&mut call.request, args.offset).await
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
            let mut made =
                crate::project_tasks::values(&mut call.request, args.project_id, Some(id), None)
                    .await?
                    .pop()
                    .ok_or_else(invalid)?;
            // Making it moved the project on by one: the steps after it on the card count from there (`acts::chain`).
            let to: i64 = if call.allowed() {
                sqlx::query_scalar("SELECT revision::bigint FROM project_collections WHERE id=$1")
                    .bind(args.project_id)
                    .fetch_one(call.request.connection())
                    .await?
            } else {
                0
            };
            crate::acts::way_back(call.allowed(), &mut made, |task| {
                json!({"op":"project_task","project":args.project_id,"item":id,"revision":task["revision"],
                    "target":args.project_id,"from":to - 1,"to":to,"before":{},"made":{"kind":"project_task","id":id}})
            });
            Ok(made)
        }
        _ => Err(invalid()),
    }
}

/// The version of a source of a project conversation as it stands, while the source still counts for it: a note
/// whichever it is by now, a file or a turn only in the one the conversation was given (`proposal_sources::given`).
/// The entry of the conversation, by which it is read and quoted, stays the one it began with.
pub(crate) fn standing(
    visible: &std::collections::HashMap<(String, Uuid), i32>,
    kind: &str,
    id: Uuid,
    given: &Value,
) -> Option<i32> {
    visible
        .get(&(kind.to_owned(), id))
        .copied()
        .filter(|now| kind == "note" || given == now)
}

pub(crate) async fn source_versions(
    request: &mut crate::access::RequestTransaction,
    project: Uuid,
    sources: &[Value],
) -> Result<std::collections::HashMap<(String, Uuid), i32>, ApiError> {
    use std::collections::HashMap;
    let ids = |kind: &str| {
        sources
            .iter()
            .filter(|s| s["kind"] == kind)
            .filter_map(|s| s["id"].as_str()?.parse::<Uuid>().ok())
            .collect::<Vec<_>>()
    };
    let grants = request.project_resource_grants().await?;
    let allowed = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|s| s == area));
    let mobile = matches!(request.session.device, crate::access::Device::Mobile(_));
    let mut visible: HashMap<(String, Uuid), i32> = HashMap::new();
    for (kind, area, query) in [
        (
            "note",
            "notes",
            "SELECT d.id,d.revision FROM documents d WHERE d.id=ANY($1) AND d.kind='note' AND NOT d.deleted AND d.ai_allowed AND EXISTS(SELECT 1 FROM project_collection_links l WHERE l.project_id=$2 AND l.kind='note' AND l.resource_id=d.id)",
        ),
        (
            "conversation",
            "tasks",
            "SELECT t.id,t.context_revision FROM tasks t WHERE t.id=ANY($1) AND t.kind='assistant' AND t.state='completed' AND NOT t.dismissed AND EXISTS(SELECT 1 FROM project_collection_links l WHERE l.project_id=$2 AND l.kind='conversation' AND l.resource_id=t.conversation_id)",
        ),
    ] {
        let selected = ids(kind);
        if !selected.is_empty() && allowed(area) {
            let rows: Vec<(Uuid, i32)> = sqlx::query_as(query)
                .bind(selected)
                .bind(project)
                .fetch_all(request.connection())
                .await?;
            visible.extend(
                rows.into_iter()
                    .map(|(id, revision)| ((kind.to_owned(), id), revision)),
            );
        }
    }
    let selected = ids("file");
    if !selected.is_empty() && (allowed("drive") || mobile && allowed("photos")) {
        let rows:Vec<(Uuid,i32)>=sqlx::query_as("WITH RECURSIVE source_folders AS(SELECT f.id,f.data_owner,f.id AS root,1 AS depth FROM file_folders f JOIN project_collection_links l ON l.resource_id=f.id AND l.kind='folder' WHERE l.project_id=$2 AND NOT f.trashed UNION SELECT c.id,c.data_owner,d.root,d.depth+1 FROM file_folders c JOIN source_folders d ON c.parent_id=d.id AND c.data_owner=d.data_owner WHERE NOT c.trashed AND d.depth<32) SELECT f.id,f.version FROM files f WHERE f.id=ANY($1) AND f.purpose='user' AND NOT f.trashed AND (NOT $3 OR CASE WHEN f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) THEN $4 ELSE $5 END) AND (EXISTS(SELECT 1 FROM project_collection_links l JOIN files a ON a.id=l.resource_id WHERE l.project_id=$2 AND l.kind='file' AND a.family=f.family AND a.data_owner=f.data_owner AND a.purpose='user' AND NOT a.trashed) OR EXISTS(SELECT 1 FROM source_folders d WHERE f.folder_id=d.id AND f.data_owner=d.data_owner AND NOT EXISTS(SELECT 1 FROM project_folder_exclusions x WHERE x.project_id=$2 AND x.folder_id=d.root AND x.family=f.family)))")
            .bind(selected).bind(project).bind(mobile).bind(allowed("photos")).bind(allowed("drive")).fetch_all(request.connection()).await?;
        visible.extend(
            rows.into_iter()
                .map(|(id, revision)| (("file".to_owned(), id), revision)),
        );
    }
    Ok(visible)
}

pub(crate) async fn source_ref(
    call: &mut ToolCall,
    id: Uuid,
    kind: &str,
    revision: i64,
    user_request: Option<&str>,
    origin: &str,
) -> Result<(Uuid, Value), ApiError> {
    if revision < 1
        || revision > i64::from(i32::MAX)
        || !matches!(kind, "note" | "file" | "conversation")
    {
        return Err(invalid());
    }
    let task = call.task_id().ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Dieses Werkzeug benötigt ein Projektgespräch.",
    ))?;
    let context: Option<sqlx::types::Json<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(p) FROM project_chat_contexts p WHERE task_id=$1")
            .bind(task)
            .fetch_optional(call.request.connection())
            .await?;
    let context = context
        .ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Werkzeug benötigt ein Projektgespräch.",
        ))?
        .0;
    let project = context["project_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    scope(call, Some(project), true, origin).await?;
    project_collections::current(&mut call.request, project).await?;
    let source = context["sources"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .find(|s| s["id"] == json!(id) && s["kind"] == kind)
        .filter(|s| s["eligible"] == true)
        .ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Quelle gehört nicht zum freigegebenen Projektkontext.",
        ))?;
    if kind != "note" && source["revision"] != revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die ausgewählte Quellfassung stimmt nicht überein.",
        ));
    }
    if source["request_only"] == true {
        let request = user_request
            .filter(|s| !s.trim().is_empty())
            .ok_or(ApiError(
                StatusCode::CONFLICT,
                "Neue Projektdatei. Bitte zuerst fragen, ob sie gelesen werden soll.",
            ))?;
        let explicit: bool =
            sqlx::query_scalar("SELECT strpos(prompt,$2)>0 FROM tasks WHERE id=$1")
                .bind(task)
                .bind(request)
                .fetch_one(call.request.connection())
                .await?;
        if !explicit {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Neue Projektdatei. Bitte zuerst fragen, ob sie gelesen werden soll.",
            ));
        }
    }
    let reference = json!({"id":id,"kind":kind,"revision":source["revision"],"mode":"reference"});
    let visible = source_versions(&mut call.request, project, std::slice::from_ref(source)).await?;
    if standing(&visible, kind, id, &source["revision"]).is_none() {
        return Err(if visible.is_empty() {
            ApiError(
                StatusCode::FORBIDDEN,
                "Die Projektquelle ist nicht mehr freigegeben.",
            )
        } else {
            ApiError(
                StatusCode::CONFLICT,
                "Die ausgewählte Quellfassung stimmt nicht überein.",
            )
        });
    }
    call.request.lock_project_material(kind, id).await?;
    let visible = source_versions(&mut call.request, project, std::slice::from_ref(source)).await?;
    standing(&visible, kind, id, &source["revision"]).ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Die Projektquelle ist nicht mehr freigegeben.",
    ))?;
    Ok((project, reference))
}

pub(crate) fn source_result(
    mut value: Value,
    project: Uuid,
    reference: Value,
) -> Result<Value, ApiError> {
    value["source"] = reference;
    value["provenance"] = value.get("evidence").cloned().ok_or_else(invalid)?;
    value["project_id"] = json!(project);
    Ok(value)
}
