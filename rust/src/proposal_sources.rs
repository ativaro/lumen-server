//! Approval rechecks the producing Code device and the sources recorded by its tools.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
    task_sources::Source,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::{Row, types::Json};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::atomic::{AtomicBool, Ordering},
};
use uuid::Uuid;

fn denied() -> ApiError {
    ApiError(
        StatusCode::FORBIDDEN,
        "Eine verwendete Quelle ist nicht mehr freigegeben.",
    )
}
fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Eine verwendete Quelle wurde geändert. Die aktuelle Fassung erneut lesen.",
    )
}
fn id(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}
pub(crate) enum MemoryCheck {
    Call,
    AfterForget,
    Sources(Uuid),
}

// Without a stored preference the last confirmed memory enabled the tool. Its own forget
// receipt still counts for validating that run's past reads, never for offering another call.
pub(crate) async fn memory_access(
    tx: &mut RequestTransaction,
    check: MemoryCheck,
) -> Result<(), ApiError> {
    let enabled: Option<bool> = sqlx::query_scalar(
        "SELECT enabled FROM memory_preferences WHERE user_id=lumen_uid() FOR SHARE",
    )
    .fetch_optional(tx.connection())
    .await?;
    let enabled = if let Some(enabled) = enabled {
        enabled
    } else if matches!(check, MemoryCheck::AfterForget) {
        // The write just removed the evidence for the implicit default.
        true
    } else {
        let run = match check {
            MemoryCheck::Sources(id) => Some(id),
            _ => None,
        };
        sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM documents WHERE kind='memory' AND confirmed AND NOT deleted)
             OR EXISTS(SELECT 1 FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id
                WHERE t.id=$1 AND t.state='running' AND c.actor_id=lumen_uid()
                  AND c.name='lumen_memory_forget' AND c.state='completed'
                  AND c.result->>'status'='vergessen' AND c.result->'generation'=to_jsonb(t.generation))")
            .bind(run).fetch_one(tx.connection()).await?
    };
    if enabled { Ok(()) } else { Err(denied()) }
}
async fn area(
    tx: &mut RequestTransaction,
    device: Option<Uuid>,
    name: &str,
) -> Result<(), ApiError> {
    let Some(device) = device else { return Ok(()) };
    if matches!(tx.session.device, Device::Paired(_))
        && !tx.session.capabilities.iter().any(|held| held == "code")
    {
        // A paired desktop without the Code workflow holds device capabilities, not app data areas:
        // notes and memories need `memory`, every file `artifacts`. A Code device keeps its exact
        // data areas below, so a withdrawn `drive` or `notes` grant ends its sources. The exact area
        // grant (a desktop's `drive`) also covers its sources.
        let capability = match name {
            "memory" | "memory_sync" | "notes" => "memory",
            "artifacts" | "drive" | "photos" => "artifacts",
            other => other,
        };
        return if tx
            .session
            .capabilities
            .iter()
            .any(|held| held == capability || held == name)
        {
            Ok(())
        } else {
            Err(ApiError(
                StatusCode::FORBIDDEN,
                "Eine verwendete Quelle ist für das ursprüngliche Code-Gerät nicht mehr freigegeben.",
            ))
        };
    }
    sqlx::query("SELECT lumen_lock_code_area($1,$2)").bind(device).bind(name).execute(tx.connection()).await.map_err(|e|crate::task_read::policy(e,"Eine verwendete Quelle ist für das ursprüngliche Code-Gerät nicht mehr freigegeben."))?;
    Ok(())
}

pub(crate) async fn documents(
    tx: &mut RequestTransaction,
    ids: &[Uuid],
    destination: &Owner,
) -> Result<Vec<Value>, ApiError> {
    given_documents(tx, ids, destination, None).await
}

/// A run can finish after forgetting a memory it read. Only revalidate its earlier references
/// against that exact tombstone. Readers, other runs and later generations still need a live row.
pub(crate) async fn given_documents(
    tx: &mut RequestTransaction,
    ids: &[Uuid],
    destination: &Owner,
    run: Option<Uuid>,
) -> Result<Vec<Value>, ApiError> {
    if ids.is_empty() {
        return Ok(vec![]);
    }
    // No row lock: FOR SHARE needs the write policy, and a project reader's notes would vanish.
    let rows: Vec<Json<Value>> = sqlx::query_scalar(
        "SELECT jsonb_build_object('id',d.id,'data_owner',to_jsonb(d.data_owner),'kind',d.kind,'revision',d.revision)
         FROM documents d WHERE d.id=ANY($1) AND (NOT d.deleted OR (d.kind='memory' AND EXISTS(
            SELECT 1 FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id
            WHERE t.id=$2 AND t.state='running' AND c.actor_id=lumen_uid()
              AND c.name='lumen_memory_forget' AND c.state='completed' AND c.result->>'status'='vergessen'
              AND c.result->'generation'=to_jsonb(t.generation) AND c.result->>'id'=d.id::text
              AND c.result->'revision'=to_jsonb(d.revision))))
         AND (kind!='note' OR ai_allowed) AND (kind!='memory' OR (confirmed
            AND (coalesce((SELECT solutions FROM memory_preferences WHERE user_id=lumen_uid()),true)
                 OR memory_meta->>'kind' IS DISTINCT FROM 'solution')))")
        .bind(ids).bind(run).fetch_all(tx.connection()).await?;
    if rows.len() != ids.iter().collect::<BTreeSet<_>>().len() {
        return Err(denied());
    }
    let mut result = Vec::with_capacity(rows.len());
    for Json(row) in rows {
        if row["kind"] == "memory" {
            memory_access(tx, run.map_or(MemoryCheck::Call, MemoryCheck::Sources)).await?;
        }
        let owner = crate::photo_publish::owner(&row)?;
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| {
                crate::task_read::policy(e, "Eine verwendete Quelle ist nicht mehr freigegeben.")
            })?;
        crate::task_read::audience(tx, &owner.sql(), &destination.sql()).await?;
        result.push(row);
    }
    Ok(result)
}

pub(crate) async fn revision(
    tx: &mut RequestTransaction,
    task: Uuid,
    row: &Value,
    expected: i64,
) -> Result<(), ApiError> {
    if row["revision"] == expected {
        return Ok(());
    }
    if expected < 1 || expected > i64::from(i32::MAX) {
        return Err(changed());
    }
    let accepted:bool=sqlx::query_scalar("WITH RECURSIVE accepted(revision,title,body) AS (SELECT $1::int,NULL::text,NULL::text UNION SELECT p.document_revision+CASE WHEN p.state='undone' THEN 2 ELSE 1 END,CASE WHEN p.state='undone' THEN p.before->>'title' ELSE p.title END,CASE WHEN p.state='undone' THEN p.before->>'body' ELSE p.body END FROM proposals p JOIN accepted a ON p.document_revision=a.revision WHERE p.task_id=$2 AND p.document_id=$3 AND p.author_id=lumen_uid() AND p.applied_by=lumen_uid() AND p.operation='remember' AND (p.state='applied' OR p.state='undone' AND p.before->>'kind'='note')) SELECT EXISTS(SELECT 1 FROM documents d JOIN accepted a ON a.revision=d.revision AND a.title=d.title AND a.body=d.body WHERE d.id=$3 AND NOT d.deleted)").bind(expected as i32).bind(task).bind(id(&row["id"])?).fetch_one(tx.connection()).await?;
    if accepted || written_since(tx, task, id(&row["id"])?, expected).await? {
        Ok(())
    } else {
        Err(changed())
    }
}

/// A server write into a note on behalf of a task's own approved action: the owner's yes for its plan has the server
/// write the change log into the note of the system. What the conversation read of the note before stays good through
/// it (`revision`, also the read of an earlier turn): it is kept with the task that proposed the plan, one hop from
/// revision to revision. Any other change of the note ends it.
pub(crate) async fn written(
    tx: &mut RequestTransaction,
    task: Uuid,
    document: Uuid,
    from: i64,
    to: i64,
) -> Result<(), ApiError> {
    sqlx::query("UPDATE tasks SET engine_trace=jsonb_set(coalesce(engine_trace,'{}'::jsonb),'{written}',coalesce(engine_trace->'written','{}'::jsonb)||jsonb_build_object($2::text,coalesce(engine_trace->'written'->$2,'[]'::jsonb)||jsonb_build_array(jsonb_build_array($3::int,$4::int)))) WHERE id=$1 AND actor_id=lumen_uid()")
        .bind(task)
        .bind(document.to_string())
        .bind(from as i32)
        .bind(to as i32)
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Whether the note stands at a revision that only the conversation's own approved plans (`written`) led to from the
/// revision that was read.
async fn written_since(
    tx: &mut RequestTransaction,
    task: Uuid,
    document: Uuid,
    expected: i64,
) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("WITH RECURSIVE hop(f,t) AS (SELECT (e->>0)::int,(e->>1)::int FROM tasks t CROSS JOIN LATERAL jsonb_array_elements(coalesce(t.engine_trace->'written'->$3,'[]'::jsonb)) e WHERE t.conversation_id=(SELECT conversation_id FROM tasks WHERE id=$2)), reach(revision) AS (SELECT $1::int UNION SELECT h.t FROM hop h JOIN reach r ON h.f=r.revision) SELECT EXISTS(SELECT 1 FROM documents d JOIN reach r ON r.revision=d.revision WHERE d.id=$4 AND NOT d.deleted)")
        .bind(expected as i32)
        .bind(task)
        .bind(document.to_string())
        .bind(document)
        .fetch_one(tx.connection())
        .await?)
}

/// A source a run was given along (`tasks.context_sources`) or read with a tool (its receipt), once `documents` has
/// proven that it still exists and is released to the run. A memory that only changed since keeps counting: neither the
/// run nor its conversation ends for it, however it got the memory (Lumen's own learning changes memories while the
/// next question runs). A write is still held to the version it was made for. A note must still be the version that
/// was read.
pub(crate) async fn given(
    tx: &mut RequestTransaction,
    task: Uuid,
    row: &Value,
    expected: i64,
) -> Result<(), ApiError> {
    if row["kind"] == "memory" {
        return Ok(());
    }
    revision(tx, task, row, expected).await
}

async fn direct(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    device: Option<Uuid>,
    destination: &Owner,
    origins: &BTreeMap<Uuid, Uuid>,
) -> Result<(), ApiError> {
    let ids: Vec<Uuid> =
        serde_json::from_value(task["context_ids"].clone()).map_err(|_| invalid())?;
    for row in documents(tx, &ids, destination).await? {
        area(
            tx,
            device,
            match row["kind"].as_str() {
                Some("note") => "memory",
                Some("memory") => "memory_sync",
                Some("project") => "projects",
                _ => return Err(invalid()),
            },
        )
        .await?;
    }
    let refs: Vec<Source> =
        serde_json::from_value(task["attachments"].clone()).map_err(|_| invalid())?;
    for mut source in refs {
        if source.kind == "inbox" && source.mode == "copy" {
            // The opened Inbox view an Inbox chat started with: a stored copy, no source row.
            area(tx, device, "inbox").await?;
            continue;
        }
        source.normalize()?;
        area(
            tx,
            device,
            match source.kind.as_str() {
                "note" => "memory",
                "file" => "artifacts",
                _ => "tasks",
            },
        )
        .await?;
        if source.kind == "file" {
            let purpose: Option<(String, bool)> = sqlx::query_as(
                "SELECT purpose,lumen_photo_contains(data_owner,folder_id) FROM files WHERE id=$1",
            )
            .bind(source.id)
            .fetch_optional(tx.connection())
            .await?;
            if let Some((purpose, photo)) = purpose {
                area(
                    tx,
                    device,
                    if photo || purpose == "photo_locked" {
                        "photos"
                    } else {
                        match purpose.as_str() {
                            "note_asset" => "notes",
                            "task_result" => "artifacts",
                            "context" => "tasks",
                            _ => "drive",
                        }
                    },
                )
                .await?;
            }
        }
        if source.mode == "copy" {
            continue;
        }
        if source.kind == "note" {
            let row = documents(tx, &[source.id], destination)
                .await?
                .pop()
                .ok_or_else(denied)?;
            if row["kind"] != "note" {
                return Err(denied());
            }
            revision(
                tx,
                origins.get(&source.id).copied().unwrap_or(id(&task["id"])?),
                &row,
                source.revision.as_i64().ok_or_else(invalid)?,
            )
            .await?;
        } else if source.kind == "file" {
            crate::task_sources::source_file(tx, &source, destination, db.origin()).await?;
        } else {
            crate::task_sources::validate(tx, &[source], &[], destination, db.origin()).await?;
        }
    }
    Ok(())
}

pub(crate) async fn resources(
    db: &Database,
    tx: &mut RequestTransaction,
    kind: &str,
    ids: &[Uuid],
    device: Option<Uuid>,
    destination: &Owner,
) -> Result<(), ApiError> {
    if ids.is_empty() {
        return Ok(());
    }
    // No row locks: under row security FOR SHARE needs the write policy, so a reader's shared rows
    // would vanish and every answer naming them would be refused. Visibility and audience are the check.
    let query = match kind {
        "file" => {
            "SELECT id,data_owner::text AS owner,purpose FROM files WHERE id=ANY($1) AND NOT trashed"
        }
        "drive_file" => {
            "SELECT id,data_owner::text AS owner,purpose FROM files WHERE id=ANY($1) AND purpose='user' AND current AND NOT trashed"
        }
        "task" | "media_result" => {
            "SELECT id,data_owner::text AS owner,'' AS purpose FROM tasks WHERE id=ANY($1) AND NOT dismissed"
        }
        "routine" => {
            "SELECT id,data_owner::text AS owner,'' AS purpose FROM routines WHERE id=ANY($1)"
        }
        "household" => {
            "SELECT id,data_owner::text AS owner,'' AS purpose FROM household WHERE id=ANY($1)"
        }
        "folder" => {
            "SELECT id,data_owner::text AS owner,'' AS purpose FROM file_folders WHERE id=ANY($1)"
        }
        _ => return Err(invalid()),
    };
    if kind == "drive_file" {
        area(tx, device, "drive").await?;
    }
    let rows = sqlx::query(query)
        .bind(ids)
        .fetch_all(tx.connection())
        .await?;
    // Several results may name one source (two household entries linking the same file).
    if rows.len() != ids.iter().collect::<BTreeSet<_>>().len() {
        return Err(denied());
    }
    for row in rows {
        let owner: String = row.try_get("owner")?;
        let personal = destination.1.is_none() && destination.0 == tx.session.id;
        if !(personal
            && (kind == "folder"
                || matches!(kind, "file" | "drive_file")
                    && row.try_get::<String, _>("purpose")? == "user"))
        {
            crate::task_read::audience(tx, &owner, &destination.sql()).await?;
        }
        if kind == "media_result" {
            let id: Uuid = row.try_get("id")?;
            let phone = match tx.session.device {
                Device::Mobile(phone) => Some(phone),
                _ => None,
            };
            if phone.is_none() {
                crate::task_read::result_area(tx, id, db.origin(), "tasks").await?;
            }
            // As the tool read it: the original Audio grant and the recording still in place.
            sqlx::query("SELECT lumen_audio_task($1,false)")
                .bind(id)
                .execute(tx.connection())
                .await
                .map_err(|e| {
                    crate::task_read::policy(
                        e,
                        "Eine verwendete Quelle ist nicht mehr freigegeben.",
                    )
                })?;
            crate::task_read::audio_sources(tx, id).await?;
            let media: Option<Uuid> =
                sqlx::query_scalar("SELECT media_file FROM tasks WHERE id=$1")
                    .bind(id)
                    .fetch_one(tx.connection())
                    .await?;
            if let Some(media) = media {
                let area: Option<String> = sqlx::query_scalar(crate::task_create::AUDIO_MEDIA_AREA)
                    .bind(media)
                    .fetch_optional(tx.connection())
                    .await?;
                let area = area.ok_or_else(denied)?;
                // A phone keeps the transcript only while it may still read the recording's area.
                if let Some(phone) = phone {
                    sqlx::query("SELECT lumen_lock_mobile($1,$2)")
                        .bind(phone)
                        .bind(&area)
                        .execute(tx.connection())
                        .await
                        .map_err(|e| {
                            crate::task_read::policy(
                                e,
                                "Eine verwendete Quelle ist nicht mehr freigegeben.",
                            )
                        })?;
                }
            }
        }
    }
    Ok(())
}

async fn code_revision(
    tx: &mut RequestTransaction,
    task: Uuid,
    entry: Uuid,
    expected: i64,
) -> Result<(), ApiError> {
    if expected < 1 || expected > i64::from(i32::MAX) {
        return Err(changed());
    }
    let valid:bool=sqlx::query_scalar("WITH RECURSIVE accepted(revision) AS (SELECT $1::int UNION SELECT (c.result->>'revision')::int FROM assistant_tool_calls c JOIN accepted a ON (c.result->>'previous_revision')::int=a.revision WHERE c.task_id=$2 AND c.actor_id=lumen_uid() AND c.name='lumen_code_prepare' AND c.state='completed' AND c.result->>'id'=$3 AND (c.result->>'revision')::int=a.revision+1) SELECT EXISTS(SELECT 1 FROM code_library e JOIN accepted a ON a.revision=e.revision WHERE e.id=$4 AND NOT e.archived)").bind(expected as i32).bind(task).bind(entry.to_string()).bind(entry).fetch_one(tx.connection()).await?;
    if valid { Ok(()) } else { Err(changed()) }
}

struct ReadScope {
    policy: String,
    project: Option<Uuid>,
    /// Who else reads the result of this conversation.
    readers: crate::project_chat::Readers,
}

/// What the conversation relies on of the notes a receipt names: not a note that a step of this conversation made and she took
/// back herself (`acts`, „Zurücknehmen“) and that still lies in the bin. The way back removed it as she asked; it is no source that
/// went missing. A note she deleted or changed by hand, or took back and then put back, stays one.
async fn relied_on(
    tx: &mut RequestTransaction,
    task: Uuid,
    ids: Vec<Uuid>,
) -> Result<Vec<Uuid>, ApiError> {
    if ids.is_empty() {
        return Ok(ids);
    }
    let taken: Vec<Uuid> = sqlx::query_scalar("SELECT d.id FROM documents d WHERE d.id=ANY($2) AND d.deleted AND EXISTS(SELECT 1 FROM acts a JOIN tasks t ON t.id=a.task_id WHERE a.user_id=lumen_uid() AND a.state='undone' AND a.undo->>'note'=d.id::text AND t.conversation_id=(SELECT conversation_id FROM tasks WHERE id=$1))")
        .bind(task)
        .bind(&ids)
        .fetch_all(tx.connection())
        .await?;
    Ok(ids.into_iter().filter(|id| !taken.contains(id)).collect())
}

/// A place a run read in a chat, asked anew for the running task: ended, it is a source gone.
async fn still_lent(
    tx: &mut RequestTransaction,
    current: &Value,
    place: &str,
) -> Result<(), ApiError> {
    crate::chat_tool::still_lent(tx, id(&current["id"])?, place)
        .await
        .map_err(|error| {
            if error.0.is_client_error() {
                denied()
            } else {
                error
            }
        })
}

/// The finished subtasks a turn handed work to, as its own receipts name them (`$turn` is its id in SQL). Their
/// answers came back to it in their words, so what they read is a source of the turn too.
macro_rules! handed_to {
    ($turn:literal) => {
        concat!(
            "SELECT s.id FROM assistant_tool_calls o JOIN tasks s ON s.id=(o.result->>'id')::uuid WHERE o.task_id=",
            $turn,
            " AND o.name='lumen_subtask' AND o.state='completed' AND s.state='completed'"
        )
    };
}
pub(crate) use handed_to;

/// What the subtasks of `turn` read has to stand there, released, and what was let be read still so. No version is
/// held: the run above may have changed a note since, as it was allowed to.
async fn handed(
    tx: &mut RequestTransaction,
    turn: Uuid,
    destination: &Owner,
    current: &Value,
) -> Result<(), ApiError> {
    let calls: Vec<(Json<Vec<Uuid>>, Json<Value>)> = sqlx::query_as(concat!(
        "SELECT c.sources,c.source_revisions FROM assistant_tool_calls c WHERE c.task_id IN (",
        handed_to!("$1"),
        ") ORDER BY c.created,c.id"
    ))
    .bind(turn)
    .fetch_all(tx.connection())
    .await?;
    for (Json(sources), Json(revisions)) in calls {
        let ids = relied_on(tx, turn, sources).await?;
        given_documents(tx, &ids, destination, Some(id(&current["id"])?)).await?;
        let keys = revisions.as_object().ok_or_else(invalid)?.keys();
        for place in keys.filter_map(|key| key.strip_prefix(crate::chat_tool::LENT_SOURCE)) {
            still_lent(tx, current, place).await?;
        }
    }
    Ok(())
}

async fn reads(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    device: Option<Uuid>,
    destination: &Owner,
    current: &Value,
    scope: &ReadScope,
) -> Result<Vec<Value>, ApiError> {
    let task_id = id(&task["id"])?;
    let rows:Vec<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('name',name,'sources',sources,'source_revisions',source_revisions,'state',state,'arguments',arguments,'actor_id',actor_id,'data_owner',to_jsonb(data_owner)) FROM assistant_tool_calls c WHERE task_id=$1 ORDER BY created,id FOR SHARE").bind(task_id).fetch_all(tx.connection()).await?;
    let mut quoted = Vec::new();
    for Json(row) in rows {
        let revisions = row["source_revisions"].as_object().ok_or_else(invalid)?;
        if revisions.contains_key("_remote_mcp") {
            // A connected service answers only to a running task (`carries_on` asks before there is one).
            if current["not_begun"] != true
                && let Some(refused) = crate::mcp_tasks::receipt(db, tx, current, &row).await?
            {
                return Err(refused);
            }
            continue;
        }
        let name = row["name"].as_str().ok_or_else(invalid)?;
        // A tool removed since this call has no entry in the contract. Its receipt is judged the strict way: private,
        // never in what others read, and all it recorded is checked below as ever. Only what hangs on the entry (the
        // policy and the device right of that tool) is gone, so that no removal ends an earlier conversation.
        let spec = crate::tool_contract::get(name).ok();
        // Only a completed call gave the run anything; a refused one is no reading that others could come to see.
        if row["state"] == "completed" && !scope.readers.allows(name) {
            return Err(denied());
        }
        if spec.is_some() && !crate::tool_contract::permits_policy(&scope.policy, name)? {
            return Err(denied());
        }
        if name.starts_with("lumen_memory_") {
            memory_access(tx, MemoryCheck::Sources(id(&current["id"])?)).await?;
        }
        if let Some(spec) = spec {
            if let (true, Some(phone)) = (matches!(tx.session.device, Device::Mobile(_)), device) {
                // A phone holds data areas, not device capabilities: the areas the dispatcher let it use.
                let areas: &[&str] = if matches!(
                    name,
                    "lumen_wait" | "lumen_tasks_list" | "lumen_conversation_read"
                ) {
                    &["tasks"]
                } else {
                    crate::access::ToolCall::specification(name)?.2
                };
                crate::code_content::device(tx, phone, areas).await?;
            } else {
                area(tx, device, spec["capability"].as_str().ok_or_else(invalid)?).await?;
            }
        }
        if spec.is_none_or(|spec| spec["private"] == true) {
            crate::task_read::audience(tx, &Owner(tx.session.id, None).sql(), &destination.sql())
                .await?;
        }
        let ids: Vec<Uuid> =
            serde_json::from_value(row["sources"].clone()).map_err(|_| invalid())?;
        let ids = relied_on(tx, task_id, ids).await?;
        for document in given_documents(tx, &ids, destination, Some(id(&current["id"])?)).await? {
            let key = document["id"].as_str().ok_or_else(invalid)?;
            given(
                tx,
                task_id,
                &document,
                revisions
                    .get(key)
                    .and_then(Value::as_i64)
                    .ok_or_else(changed)?,
            )
            .await?;
        }
        for kind in [
            "file",
            "drive_file",
            "task",
            "media_result",
            "routine",
            "household",
            "folder",
        ] {
            let prefix = format!("{kind}:");
            let ids = revisions
                .keys()
                .filter_map(|s| s.strip_prefix(&prefix))
                .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
                .collect::<Result<Vec<_>, _>>()?;
            resources(db, tx, kind, &ids, device, destination).await?;
        }
        for (key, value) in revisions {
            if let Some(entry) = key.strip_prefix("code_entry:") {
                code_revision(
                    tx,
                    task_id,
                    entry.parse().map_err(|_| invalid())?,
                    value.as_i64().ok_or_else(changed)?,
                )
                .await?;
            } else if let Some(mark) =
                key.strip_prefix(crate::infrastructure_shares::BESTAND_SOURCE)
            {
                // What was read in a Bestand another shares is judged as the reading itself, for the running task:
                // still shared with its person, and what „verwalten“ showed stays with „verwalten“. Into another
                // conversation it comes only while somebody watches; its own conversation holds it already, also
                // in the turn nobody watches that follows an „erlauben“.
                let (owner, role) = mark.split_once(':').ok_or_else(invalid)?;
                let owner: Uuid = owner.parse().map_err(|_| invalid())?;
                let now =
                    crate::infrastructure_shares::may_visit(tx, owner, id(&current["id"])?).await?;
                if now.is_none_or(|now| now != "manage" && now != role)
                    || task["conversation_id"] != current["conversation_id"]
                        && current["watched"] != true
                {
                    return Err(denied());
                }
            } else if key == "_conversation" {
                for reference in value.as_array().ok_or_else(invalid)? {
                    // A turn of the same conversation up to this one, or one of another conversation that the run
                    // found (`conversation_read`): never in a conversation others read, and only of an owner whom
                    // all readers of the destination belong to. The other conversation's turn was judged whole
                    // when it was read (`elsewhere`); from then on it has to stand: there, unchanged, and nothing
                    // it was given or read deleted or locked (`gone`). Judging it whole at every later check
                    // would follow what it had read itself, and so on through the history, until runs failed
                    // waiting for their own checks.
                    let source:Option<Json<Value>>=sqlx::query_scalar(concat!("SELECT jsonb_build_object('id',t.id,'data_owner',to_jsonb(t.data_owner),'actor_id',t.actor_id,'kind',t.kind,'conversation_id',t.conversation_id,'generation',t.generation,'context_revision',t.context_revision,'elsewhere',t.conversation_id<>origin.conversation_id,'gone',t.conversation_id<>origin.conversation_id AND EXISTS(SELECT 1 FROM (SELECT v->>'id' AS id FROM jsonb_array_elements(t.context_sources) v UNION SELECT v FROM jsonb_array_elements_text(t.context_ids) v UNION SELECT v->>'id' FROM jsonb_array_elements(t.attachments) v WHERE v->>'kind'='note' UNION SELECT v FROM assistant_tool_calls c CROSS JOIN LATERAL jsonb_array_elements_text(c.sources) v WHERE c.task_id=t.id UNION SELECT v FROM assistant_tool_calls c CROSS JOIN LATERAL jsonb_array_elements_text(c.sources) v WHERE c.task_id IN (", handed_to!("t.id"), ")) used WHERE NOT EXISTS(SELECT 1 FROM documents d WHERE d.id=used.id::uuid AND NOT d.deleted AND (d.kind<>'note' OR d.ai_allowed)))) FROM tasks t JOIN tasks origin ON origin.id=$2 WHERE t.id=$1 AND t.kind='assistant' AND NOT t.dismissed AND (t.conversation_id<>origin.conversation_id OR t.data_owner=origin.data_owner AND (t.created,t.id)<=(origin.created,origin.id))")).bind(id(&reference["id"])?).bind(task_id).fetch_optional(tx.connection()).await?;
                    let source = source.ok_or_else(denied)?.0;
                    if source["elsewhere"] == true {
                        if scope.readers.others() || source["gone"] == true {
                            return Err(denied());
                        }
                        let owner = crate::photo_publish::owner(&source)?;
                        crate::task_read::audience(tx, &owner.sql(), &destination.sql()).await?;
                    }
                    if source["context_revision"] != reference["revision"]
                        || source["generation"] != reference["generation"]
                    {
                        return Err(changed());
                    }
                    // A run has no request cookie: a phone's turn is read under its current grant.
                    if let Device::Mobile(phone) = tx.session.device {
                        sqlx::query("SELECT lumen_lock_mobile($1,'tasks')")
                            .bind(phone)
                            .execute(tx.connection())
                            .await
                            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
                        tx.session.device = Device::Worker;
                        let read = crate::task_read::result_area(
                            tx,
                            id(&source["id"])?,
                            db.origin(),
                            "tasks",
                        )
                        .await;
                        tx.session.device = Device::Mobile(phone);
                        read?;
                    } else {
                        crate::task_read::result_area(tx, id(&source["id"])?, db.origin(), "tasks")
                            .await?;
                    }
                    if source["elsewhere"] != true {
                        quoted.push(source);
                    }
                }
            } else if let Some(reference) = key.strip_prefix("project-source:") {
                project_source(db, tx, current, task_id, reference, value).await?;
            } else if let Some(place) = key.strip_prefix(crate::chat_tool::LENT_SOURCE) {
                // Judged for the running task, not for the one that read it: its own run was asked where it read.
                still_lent(tx, current, place).await?;
            } else if key.starts_with('_') {
                return Err(denied());
            }
        }
    }
    Ok(quoted)
}

async fn context(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    device: Option<Uuid>,
    destination: &Owner,
    current: &Value,
    receipts_stage: &AtomicBool,
) -> Result<(), ApiError> {
    let policy = if let Some(key) = current["idempotency_key"]
        .as_str()
        .filter(|s| s.starts_with("block:"))
    {
        let run = key
            .split(':')
            .nth(1)
            .and_then(|s| s.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        sqlx::query_scalar::<_,Option<String>>("SELECT e.definition->>'assistant_policy' FROM code_block_runs r JOIN code_library e ON e.id=r.entry_id WHERE r.id=$1 AND r.owner_id=lumen_uid() FOR SHARE OF r,e").bind(run).fetch_optional(tx.connection()).await?.flatten().unwrap_or_default()
    } else {
        String::new()
    };
    let project: Option<Uuid> =
        sqlx::query_scalar("SELECT project_id FROM project_chat_contexts WHERE task_id=$1")
            .bind(id(&current["id"])?)
            .fetch_optional(tx.connection())
            .await?;
    let readers = crate::project_chat::readers(tx, id(&current["id"])?).await?;
    let scope = ReadScope {
        policy,
        project,
        readers,
    };
    // An unfinished attempt that the running task, or a turn it follows, tries again hands it no words: what was done
    // reaches it as receipts only (`taskexec_resume::earlier`), and reading those calls gives it no more
    // (`conversation_read`). So a connected service that is asked otherwise since has nothing to close there, unless
    // the turn itself is to be shown (`services` = "asked").
    let tried: Vec<Uuid> = sqlx::query_scalar("WITH RECURSIVE line AS (SELECT id,parent_id,rerun_of FROM tasks WHERE id=$1 UNION SELECT t.id,t.parent_id,t.rerun_of FROM line l JOIN tasks t ON t.id=l.parent_id), tried AS (SELECT t.id,t.rerun_of,t.state FROM line l JOIN tasks t ON t.id=l.rerun_of UNION SELECT t.id,t.rerun_of,t.state FROM tried x JOIN tasks t ON t.id=x.rerun_of) SELECT id FROM tried WHERE state<>'completed' AND id NOT IN (SELECT id FROM line)")
        .bind(id(&current["id"])?)
        .fetch_all(tx.connection())
        .await?;
    let mut unasked = current.clone();
    unasked["services"] = json!("unasked");
    let mut pending = vec![task.clone()];
    let mut receipts = BTreeSet::new();
    let mut seen = BTreeSet::new();
    while let Some(task) = pending.pop() {
        if !seen.insert(id(&task["id"])?) {
            continue;
        }
        if seen.len() > 1000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Der Gesprächskontext ist zu groß. Bitte ein neues Gespräch beginnen.",
            ));
        }
        let selection = crate::conversation_context::load(tx, &task).await?;
        if let Some(project) = scope.project {
            let count: i64 = sqlx::query_scalar("SELECT count(*) FROM project_chat_contexts WHERE task_id=ANY($1) AND project_id=$2")
                .bind(selection.rows.iter().map(|r|id(&r["id"])).collect::<Result<Vec<_>,_>>()?).bind(project).fetch_one(tx.connection()).await?;
            if count != selection.rows.len() as i64 {
                return Err(denied());
            }
        }
        let mut inherited = task.clone();
        inherited["context_ids"] = json!(selection.ids);
        inherited["attachments"] = json!(selection.refs.iter().map(|(s, _)| s).collect::<Vec<_>>());
        let origins = selection
            .refs
            .iter()
            .filter(|(s, _)| s.kind == "note")
            .map(|(s, o)| (s.id, *o))
            .collect();
        direct(db, tx, &inherited, device, destination, &origins).await?;
        for row in selection.rows {
            let records = row["context_sources"].as_array().ok_or_else(invalid)?;
            let ids = records
                .iter()
                .map(|r| id(&r["id"]))
                .collect::<Result<Vec<_>, _>>()?;
            for document in
                given_documents(tx, &ids, destination, Some(id(&current["id"])?)).await?
            {
                let record = records
                    .iter()
                    .find(|r| r["id"] == document["id"])
                    .ok_or_else(invalid)?;
                given(
                    tx,
                    id(&row["id"])?,
                    &document,
                    record["revision"].as_i64().ok_or_else(invalid)?,
                )
                .await?;
            }
            if receipts.insert(id(&row["id"])?) {
                receipts_stage.store(true, Ordering::Relaxed);
                let judging = if current["services"].is_null() && tried.contains(&id(&row["id"])?) {
                    &unasked
                } else {
                    current
                };
                pending.extend(reads(db, tx, &row, device, destination, judging, &scope).await?);
                handed(tx, id(&row["id"])?, destination, current).await?;
                receipts_stage.store(false, Ordering::Relaxed);
            }
        }
    }
    Ok(())
}

pub(crate) async fn validate(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
) -> Result<(), ApiError> {
    let device = id(&task["tool_device_id"])?;
    if id(&task["actor_id"])? != tx.session.id {
        return Err(denied());
    }
    area(tx, Some(device), "tasks").await?;
    let actor = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let caps = sqlx::query_scalar::<_, Vec<String>>(
        "SELECT capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR SHARE",
    )
    .bind(device)
    .bind(actor)
    .fetch_optional(tx.connection())
    .await;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let caps = caps?.ok_or_else(denied)?;
    let previous = std::mem::replace(&mut tx.session.device, Device::Paired(device));
    let previous_caps = std::mem::replace(&mut tx.session.capabilities, caps);
    let destination = crate::photo_publish::owner(task)?;
    let result = context(
        db,
        tx,
        task,
        Some(device),
        &destination,
        task,
        &AtomicBool::new(false),
    )
    .await;
    tx.session.device = previous;
    tx.session.capabilities = previous_caps;
    result
}

async fn project_source(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    task: Uuid,
    reference: &str,
    revision: &Value,
) -> Result<(), ApiError> {
    let (kind, source) = reference.split_once(':').ok_or_else(invalid)?;
    let source: Uuid = source.parse().map_err(|_| invalid())?;
    let contexts: Vec<Json<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(p) FROM project_chat_contexts p WHERE task_id=ANY($1)")
            .bind(vec![task, id(&current["id"])?])
            .fetch_all(tx.connection())
            .await?;
    let prior = contexts
        .iter()
        .find(|c| c.0["task_id"] == json!(task))
        .ok_or_else(denied)?;
    let now = contexts
        .iter()
        .find(|c| c.0["task_id"] == current["id"])
        .ok_or_else(denied)?;
    if prior.0["project_id"] != now.0["project_id"] {
        return Err(denied());
    }
    let project = id(&prior.0["project_id"])?;
    crate::project_collections::current(tx, project).await?;
    let selected = prior.0["sources"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .find(|s| s["id"] == json!(source) && s["kind"] == kind && s["eligible"] == true)
        .ok_or_else(denied)?;
    if &selected["revision"] != revision {
        return Err(changed());
    }
    let visible =
        crate::project_tool::source_versions(tx, project, std::slice::from_ref(selected)).await?;
    if visible
        .get(&(kind.to_owned(), source))
        .map(|v| i64::from(*v))
        != revision.as_i64()
    {
        return Err(denied());
    }
    let reference: Source = serde_json::from_value(
        json!({"id":source,"kind":kind,"revision":revision,"mode":"reference"}),
    )
    .map_err(|_| invalid())?;
    crate::task_sources::validate(
        tx,
        &[reference],
        &[],
        &crate::photo_publish::owner(current)?,
        db.origin(),
    )
    .await?;
    Ok(())
}

/// The turns among `turns` whose words may hold what a connected service answered that is no longer asked the way it
/// was: the turn that called it, or quoted or was handed the words of one that did, and every later one that was given
/// the words of these (`engine_trace.withheld` names the turns whose words a run never got). Their words stay closed
/// like the answer; the person's and Lumen's calls do not.
pub(crate) async fn closed(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    turns: &[Uuid],
) -> Result<BTreeSet<Uuid>, ApiError> {
    // Each turn with the calls its words can come from: its own, and those of the turns beside `turns` that it quoted
    // (`_conversation`) or handed work to, and so on from these.
    let calls: Vec<(Uuid, Json<Value>)> = sqlx::query_as("WITH RECURSIVE held(turn,source) AS (SELECT t,t FROM unnest($1::uuid[]) t UNION SELECT h.turn,n.id FROM held h JOIN assistant_tool_calls c ON c.task_id=h.source CROSS JOIN LATERAL (SELECT (r->>'id')::uuid FROM jsonb_array_elements(c.source_revisions->'_conversation') r UNION ALL SELECT (c.result->>'id')::uuid WHERE c.name='lumen_subtask' AND c.state='completed') n(id) WHERE n.id<>ALL($1)) SELECT DISTINCT ON(h.turn,c.source_revisions#>>'{_remote_mcp,id}',c.source_revisions#>>'{_remote_mcp,revision}') h.turn,jsonb_build_object('source_revisions',c.source_revisions,'actor_id',c.actor_id,'data_owner',to_jsonb(c.data_owner)) FROM held h JOIN assistant_tool_calls c ON c.task_id=h.source WHERE jsonb_exists(c.source_revisions,'_remote_mcp') AND c.actor_id=lumen_uid()")
        .bind(turns)
        .fetch_all(tx.connection())
        .await?;
    let mut called = BTreeSet::new();
    for (turn, Json(call)) in calls {
        if called.contains(&turn) {
            continue;
        }
        // A run that may not ask about services at all gets these words no more than one refused by the service.
        let refused = match crate::mcp_tasks::receipt(db, tx, current, &call).await {
            Ok(refused) => refused.is_some(),
            Err(error) if error.0.is_client_error() => true,
            Err(error) => return Err(error),
        };
        if refused {
            called.insert(turn);
        }
    }
    let mut shut = BTreeSet::new();
    if called.is_empty() {
        return Ok(shut);
    }
    let order: Vec<(Uuid, Option<Json<Vec<Uuid>>>)> = sqlx::query_as(
        "SELECT id,engine_trace->'withheld' FROM tasks WHERE id=ANY($1) ORDER BY created,id",
    )
    .bind(turns)
    .fetch_all(tx.connection())
    .await?;
    let mut before = Vec::new();
    for (turn, withheld) in order {
        let withheld = withheld.map(|w| w.0).unwrap_or_default();
        if called.contains(&turn) || before.iter().any(|source| !withheld.contains(source)) {
            shut.insert(turn);
        }
        if called.contains(&turn) {
            before.push(turn);
        }
    }
    Ok(shut)
}

/// Whether her next question can go on from `turn`: what its run would be refused for (`staged`), asked before that
/// run exists and on the device she asks from now. Its connected services are asked by the run itself.
pub(crate) async fn carries_on(
    db: &Database,
    tx: &mut RequestTransaction,
    turn: Uuid,
) -> Result<bool, ApiError> {
    let Json(mut turn): Json<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
            .bind(turn)
            .fetch_one(tx.connection())
            .await?;
    turn["tool_device_id"] = json!(crate::task_read::device(tx));
    turn["not_begun"] = json!(true);
    // A refusal can leave the transaction aborted and the session as the judged device.
    sqlx::query("SAVEPOINT carries_on")
        .execute(tx.connection())
        .await?;
    let capabilities = tx.session.capabilities.clone();
    let device = std::mem::replace(&mut tx.session.device, Device::Worker);
    let judged = judged(db, tx, &turn, &[&turn], &AtomicBool::new(false)).await;
    tx.session.device = device;
    tx.session.capabilities = capabilities;
    let (end, carries) = match judged {
        Ok(()) => ("RELEASE SAVEPOINT carries_on", true),
        Err(error) if error.0.is_client_error() => ("ROLLBACK TO SAVEPOINT carries_on", false),
        Err(error) => return Err(error),
    };
    sqlx::query(end).execute(tx.connection()).await?;
    Ok(carries)
}

/// Recheck original source context for selected turns, retaining the current task's authority.
pub(crate) async fn conversation(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    other: &[Value],
) -> Result<(), ApiError> {
    staged(db, tx, current, other, &AtomicBool::new(false)).await
}

/// A turn of another conversation, judged whole for the running task without judging that task again.
pub(crate) async fn elsewhere(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    turn: &Value,
) -> Result<(), ApiError> {
    judged(db, tx, current, &[turn], &AtomicBool::new(false)).await
}

/// taskexec: `receipts` is set while a failure concerns a recorded tool receipt, not a source
/// inherited from the conversation; the task body reports the two differently.
pub(crate) async fn staged(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    other: &[Value],
    receipts: &AtomicBool,
) -> Result<(), ApiError> {
    let tasks: Vec<&Value> = std::iter::once(current).chain(other).collect();
    judged(db, tx, current, &tasks, receipts).await
}

/// The sources of `tasks` under the authority of the running task.
async fn judged(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    tasks: &[&Value],
    receipts: &AtomicBool,
) -> Result<(), ApiError> {
    let device = current["tool_device_id"]
        .as_str()
        .map(str::parse::<Uuid>)
        .transpose()
        .map_err(|_| invalid())?;
    let previous = std::mem::replace(&mut tx.session.device, Device::Worker);
    let previous_caps = tx.session.capabilities.clone();
    if let Some(device) = device {
        sqlx::query("RESET ROLE").execute(tx.connection()).await?;
        let row: Option<(String, Vec<String>)> = sqlx::query_as("SELECT kind,capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked FOR SHARE")
            .bind(device).bind(tx.session.id).fetch_optional(tx.connection()).await?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(tx.connection())
            .await?;
        let (kind, caps) = row.ok_or_else(denied)?;
        tx.session.device = if kind == "mobile" {
            Device::Mobile(device)
        } else {
            Device::Paired(device)
        };
        tx.session.capabilities = caps;
    }
    let destination = crate::photo_publish::owner(current)?;
    let result = async {
        for task in tasks {
            context(db, tx, task, device, &destination, current, receipts).await?;
        }
        Ok(())
    }
    .await;
    tx.session.device = previous;
    tx.session.capabilities = previous_caps;
    result
}
