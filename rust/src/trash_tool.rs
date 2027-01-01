//! The bins of notes, Drive, the Inbox tasks, the recordings and the mail drafts, and the archive of the automations and
//! tools: `lumen_trash` puts things into it and takes them out again, `lumen_trash_list` says what lies there. Each kind
//! goes the way of its app (the same function, rights, state check and events). Nothing is ever deleted for good,
//! emptying a bin stays with the person, and received mail is not among the kinds. Neither are calendar events: Lumen
//! changes a calendar only as a proposal the person reviews.

use crate::{
    access::{RequestTransaction, ToolCall},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json;
use uuid::Uuid;

/// Kind, and the tool whose device right a call on that kind needs. The area each kind stands in is in the contract
/// (`areas`), which `acts` judges like the `area` of any tool.
const KINDS: [(&str, &str); 8] = [
    ("note", "lumen_notes_create"),
    ("file", "lumen_drive_edit"),
    ("folder", "lumen_drive_edit"),
    ("inbox_task", "lumen_inbox_task_create"),
    ("recording", "lumen_media_library"),
    ("mail_draft", "lumen_inbox_draft"),
    // The device right of the collection itself ("code"), as its app asks it; no phone.
    ("automation", "lumen_tool_read"),
    ("tool", "lumen_tool_read"),
];
const THERE: ApiError = ApiError(StatusCode::CONFLICT, "Liegt schon im Papierkorb.");
const NOT_THERE: ApiError = ApiError(StatusCode::CONFLICT, "Liegt nicht im Papierkorb.");
const GONE: ApiError = ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden.");
pub(crate) const RELEASED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Geplante und gesendete Nachrichten bleiben, wie sie sind.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    action: Action,
    items: Vec<Item>,
}
#[derive(Deserialize, Clone, Copy, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Action {
    Trash,
    Restore,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Item {
    kind: String,
    id: Uuid,
    revision: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Find {
    #[serde(default)]
    kind: Option<String>,
    #[serde(default)]
    search: String,
}

/// Refuses what is where it would be put already, with the sentence that says where it lies.
pub(crate) fn state(trashed: bool, bin: bool) -> Result<(), ApiError> {
    match (trashed, bin) {
        (true, true) => Err(THERE),
        (false, false) => Err(NOT_THERE),
        _ => Ok(()),
    }
}

/// One thing into the bin (`bin`) or out of it, at the revision the caller saw. Its name and its new revision.
pub(crate) async fn put(
    tx: &mut RequestTransaction,
    origin: &str,
    kind: &str,
    id: Uuid,
    revision: i64,
    bin: bool,
) -> Result<(String, i64), ApiError> {
    let next = revision.checked_add(1).filter(|_| revision > 0);
    let next = next.ok_or_else(invalid)?;
    match kind {
        "note" => {
            // Only a note: the same table holds the memories, and deleting one of those forgets it for good.
            let (name, trashed): (String, bool) = sqlx::query_as(
                "SELECT title,deleted FROM documents WHERE id=$1 AND kind='note' AND ai_allowed",
            )
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(GONE)?;
            state(trashed, bin)?;
            if bin {
                crate::document_write::delete_in(tx, id, revision).await?;
            } else {
                crate::notes::restore_in(tx, id, revision, None).await?;
            }
            Ok((name, next))
        }
        "file" => {
            let (name, folder, trashed): (String, Option<Uuid>, bool) = sqlx::query_as(
                "SELECT name,folder_id,trashed FROM files WHERE id=$1 AND purpose='user'",
            )
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(GONE)?;
            state(trashed, bin)?;
            crate::drive_edit::edit_file(
                tx,
                id,
                &json!({"revision":revision,"name":name,"folder_id":folder,"trashed":bin}),
                false,
                false,
                origin,
            )
            .await?;
            Ok((name, next))
        }
        "folder" => {
            let (_, old) = crate::drive_edit::row(tx, id, true, false).await?;
            state(old["trashed"] == true, bin)?;
            crate::drive_edit::edit_folder(
                tx,
                Some(id),
                &json!({"name":old["name"],"parent_id":old["parent_id"],"revision":revision,"trashed":bin}),
                false,
            )
            .await?;
            Ok((old["name"].as_str().unwrap_or_default().to_owned(), next))
        }
        "inbox_task" => {
            crate::inbox_metadata::lock(tx).await?;
            let old = crate::inbox_tasks::row(tx, id).await?;
            state(old["trashed"] == true, bin)?;
            let done = old["done"] == true;
            crate::inbox_tasks::set_in(tx, id, revision, done, bin).await?;
            Ok((old["title"].as_str().unwrap_or_default().to_owned(), next))
        }
        "recording" => {
            let old = crate::audio_records::row(tx, id, true).await?;
            state(old["archived"] == true, bin)?;
            crate::audio_records::archive_in(tx, id, revision, bin, origin).await?;
            Ok((old["title"].as_str().unwrap_or_default().to_owned(), next))
        }
        "mail_draft" => {
            crate::inbox_metadata::lock(tx).await?;
            let old = crate::inbox_drafts::record(tx, id, false).await?;
            // Released for sending or sent: that is no draft any more to discard.
            if bin && !matches!(old["state"].as_str(), Some("pending" | "declined")) {
                return Err(RELEASED);
            }
            state(old["state"] == "declined", bin)?;
            crate::inbox_drafts::transition_in(tx, id, revision, !bin, false).await?;
            let name = [&old["subject"], &old["recipients"][0]]
                .into_iter()
                .find_map(|value| value.as_str().filter(|text| !text.is_empty()));
            Ok((name.unwrap_or_default().to_owned(), next))
        }
        // Archived as in Code & Automation: what it had switched on goes off and stays off when it comes back.
        "automation" | "tool" => {
            crate::code_library::authority(tx).await?;
            let old = crate::code_library::entry(tx, id).await?;
            if old["kind"] != kind {
                return Err(GONE);
            }
            state(old["archived"] == true, bin)?;
            let mut change: Map<String, Value> = [
                "kind",
                "title",
                "description",
                "definition",
                "project_id",
                "favorite",
            ]
            .into_iter()
            .map(|key| (key.to_owned(), old[key].clone()))
            .collect();
            change.insert("revision".to_owned(), json!(revision));
            change.insert("archived".to_owned(), json!(bin));
            crate::code_writes::edit_in(tx, origin, id, &change, false).await?;
            Ok((old["title"].as_str().unwrap_or_default().to_owned(), next))
        }
        _ => Err(invalid()),
    }
}

fn automations(arguments: &Value) -> impl Iterator<Item = &Value> {
    arguments["items"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|item| item["kind"] == "automation")
}

/// Whether the call puts an automation away: taken back, it comes back switched off.
pub(crate) fn puts_away_automation(arguments: &Value) -> bool {
    arguments["action"] == "trash" && automations(arguments).next().is_some()
}

/// Whether the call would switch something off that nothing switches on again: an automation of it whose trigger or
/// routine is on. Putting it away switches both off and so does taking it out (`code_writes::edit_in`).
pub(crate) async fn switches_off(
    tx: &mut RequestTransaction,
    arguments: &Value,
) -> Result<bool, ApiError> {
    let ids: Vec<Uuid> = automations(arguments)
        .filter_map(|item| item["id"].as_str()?.parse().ok())
        .collect();
    if ids.is_empty() {
        return Ok(false);
    }
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_block_triggers WHERE entry_id=ANY($1) AND enabled) OR EXISTS(SELECT 1 FROM code_library e JOIN routines r ON r.id::text=e.definition->>'routine_id' WHERE e.id=ANY($1) AND r.user_id=lumen_uid() AND r.enabled)")
        .bind(ids)
        .fetch_one(tx.connection())
        .await?)
}

/// `lumen_trash`: every item for itself. What does not work is said with its reason and the rest is done; where
/// nothing works the call is refused with the first reason.
pub(crate) async fn change(call: &mut ToolCall, origin: &str) -> Result<Value, ApiError> {
    let input: Change = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let bin = input.action == Action::Trash;
    let (mut done, mut moved, mut failed, mut first) = (vec![], vec![], vec![], None);
    for item in &input.items {
        sqlx::query("SAVEPOINT trash_item")
            .execute(call.request.connection())
            .await?;
        match one(call, origin, item, bin).await {
            Ok((id, name, from, revision)) => {
                sqlx::query("RELEASE SAVEPOINT trash_item")
                    .execute(call.request.connection())
                    .await?;
                done.push(json!({"kind":item.kind,"id":id,"name":name,"revision":revision}));
                // For the way back, which follows the other steps of the card (`acts::chain_back`).
                moved.push(json!({"kind":item.kind,"id":id,"revision":revision,"target":id,"from":from,"to":revision}));
            }
            Err(error) if error.0.is_client_error() => {
                sqlx::query("ROLLBACK TO SAVEPOINT trash_item")
                    .execute(call.request.connection())
                    .await?;
                failed.push(json!({"kind":item.kind,"id":item.id,"reason":error.1}));
                first.get_or_insert(error);
            }
            Err(error) => return Err(error),
        }
    }
    if done.is_empty()
        && let Some(error) = first
    {
        return Err(error);
    }
    if let Some(task) = call.task_id() {
        remember(&mut call.request, task, &done).await?;
    }
    let mut answer = json!({"done":done,"failed":failed});
    crate::acts::way_back(
        call.allowed(),
        &mut answer,
        |_| json!({"op":"bin","trashed":bin,"items":moved}),
    );
    Ok(answer)
}

async fn one(
    call: &mut ToolCall,
    origin: &str,
    item: &Item,
    bin: bool,
) -> Result<(Uuid, String, i64, i64), ApiError> {
    // On her yes: the thing as the steps before it on the card left it, a file under the id of a new version too.
    let (id, revision, _) = crate::acts::chain_file(call, item.id, item.revision).await?;
    authorize(call, origin, &item.kind, id).await?;
    let (name, next) = put(&mut call.request, origin, &item.kind, id, revision, bin).await?;
    Ok((id, name, revision, next))
}

pub(crate) async fn authorize(
    call: &mut ToolCall,
    origin: &str,
    kind: &str,
    id: Uuid,
) -> Result<(), ApiError> {
    let (_, right) = KINDS
        .into_iter()
        .find(|(candidate, _)| *candidate == kind)
        .ok_or_else(invalid)?;
    if !call.allows(right) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    if kind == "file" {
        // A file of others is changed only where this conversation's readers may see it.
        call.file(id, origin).await?;
    }
    Ok(())
}

/// What a conversation put into a bin or took out itself is no source that went missing
/// (`proposal_sources::relied_on`, `code_revision`).
pub(crate) async fn remember(
    tx: &mut RequestTransaction,
    task: Uuid,
    done: &[Value],
) -> Result<(), ApiError> {
    let turn: Uuid = sqlx::query_scalar("SELECT lumen_root($1)")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    let ids: Vec<Uuid> = done
        .iter()
        .map(|item| item["id"].as_str().and_then(|id| id.parse().ok()))
        .collect::<Option<_>>()
        .ok_or_else(invalid)?;
    // A file is put away with all its versions; a run may have read any of them. Each with the revision it lies there in:
    // taken out and put away again, by the person, it is a source that went missing.
    sqlx::query("UPDATE tasks SET engine_trace=jsonb_set(coalesce(engine_trace,'{}'::jsonb),'{binned}',coalesce(engine_trace->'binned','{}'::jsonb)||(SELECT coalesce(jsonb_object_agg(id,revision),'{}'::jsonb) FROM (SELECT id,revision FROM documents WHERE id=ANY($2) UNION ALL SELECT f.id,f.revision FROM files f WHERE f.family IN (SELECT family FROM files WHERE id=ANY($2)) UNION ALL SELECT id,revision FROM code_library WHERE id=ANY($2)) x)) WHERE id=$1 AND actor_id=lumen_uid()")
        .bind(turn)
        .bind(ids)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// `lumen_trash_list`: what lies in the bins and could be taken out again by this person, newest first.
pub(crate) async fn list(call: &mut ToolCall) -> Result<Value, ApiError> {
    let input: Find = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let kinds: Vec<&str> = KINDS
        .into_iter()
        .filter(|(kind, right)| {
            input.kind.as_deref().is_none_or(|k| k == *kind) && call.allows(right)
        })
        .map(|(kind, _)| kind)
        .collect();
    // A name is her own only where the thing surely is; tasks and recordings may bring words of others.
    let sql = format!(
        "SELECT jsonb_build_object('kind',kind,'id',id,'name',name,'revision',revision,'holds_foreign',others) FROM (
          SELECT 'note' AS kind,d.id,d.title AS name,d.revision,d.updated AS at,NOT ({note}) AS others FROM documents d WHERE d.kind='note' AND d.deleted AND d.purged IS NULL AND d.ai_allowed AND lumen_data_role(d.data_owner) IN ('manager','editor')
          UNION ALL SELECT 'file',f.id,f.name,f.revision,f.updated,NOT ({file}) FROM files f WHERE f.purpose='user' AND f.current AND f.trashed AND lumen_drive_file_write(f.data_owner,f.family)
          UNION ALL SELECT 'folder',d.id,d.name,d.revision,d.created,NOT {folder} FROM file_folders d WHERE d.trashed AND lumen_data_role(d.data_owner) IN ('manager','editor')
          UNION ALL SELECT 'inbox_task',id,title,revision,updated,true FROM inbox_tasks WHERE trashed
          UNION ALL SELECT 'recording',id,title,revision,updated,true FROM audio_records WHERE archived
          UNION ALL SELECT 'mail_draft',d.id,coalesce(nullif(d.subject,''),d.recipients->>0,''),d.revision,d.created,true FROM mail_drafts d WHERE d.state='declined' AND d.purged IS NULL AND EXISTS(SELECT 1 FROM mail_accounts a WHERE a.id=d.account_id AND NOT a.revoked)
          UNION ALL SELECT kind,id,title,revision,updated,false FROM code_library WHERE archived AND purged IS NULL AND kind IN ('automation','tool')
        ) x WHERE kind=ANY($1) AND ($2='' OR position(lower($2) IN lower(coalesce(name,'')))>0) ORDER BY at DESC,id LIMIT 101",
        note = crate::outflow::her_document(),
        file = crate::outflow::her_file(),
        folder = crate::outflow::hers("d.data_owner"),
    );
    let rows: Vec<Json<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(sql))
        .bind(kinds)
        .bind(&input.search)
        .fetch_all(call.request.connection())
        .await?;
    let more = rows.len() > 100;
    let items: Vec<Value> = rows.into_iter().take(100).map(|row| row.0).collect();
    let others = items.iter().any(|row| row["holds_foreign"] != false);
    Ok(json!({"items":items,"more":more,"holds_foreign":others}))
}

/// The names of what a card of `lumen_trash` points at, also of what lies in a bin (`acts::named`).
pub(crate) async fn names(
    tx: &mut RequestTransaction,
    ids: &[Uuid],
) -> Result<std::collections::HashMap<Uuid, String>, ApiError> {
    if ids.is_empty() {
        return Ok(Default::default());
    }
    Ok(sqlx::query_as::<_, (Uuid, String)>(
        "SELECT id,title FROM documents WHERE id=ANY($1) AND kind='note' AND ai_allowed
         UNION ALL SELECT id,name FROM files WHERE id=ANY($1) AND purpose='user'
         UNION ALL SELECT id,name FROM file_folders WHERE id=ANY($1)
         UNION ALL SELECT id,title FROM inbox_tasks WHERE id=ANY($1)
         UNION ALL SELECT id,title FROM audio_records WHERE id=ANY($1)
         UNION ALL SELECT id,coalesce(nullif(subject,''),recipients->>0,'') FROM mail_drafts WHERE id=ANY($1)
         UNION ALL SELECT id,title FROM code_library WHERE id=ANY($1)
         UNION ALL SELECT id,title FROM household WHERE id=ANY($1)",
    )
    .bind(ids)
    .fetch_all(tx.connection())
    .await?
    .into_iter()
    .collect())
}
