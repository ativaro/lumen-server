//! Human decisions apply the exact stored proposal under current source and target rights.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::StatusCode,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Decision {
    allow: bool,
}
fn missing() -> ApiError {
    ApiError(StatusCode::NOT_FOUND, "Vorschlag nicht gefunden.")
}
fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Notiz inzwischen geändert. Dieser Vorschlag kann nicht mehr angewendet werden.",
    )
}
const STALE: &str = "Der Gedächtnis-Eintrag wurde seit diesem Vorschlag geändert, gelöscht oder Lumen entzogen. Er lässt sich nicht mehr erlauben. Lehne ihn ab und bitte Lumen bei Bedarf um einen neuen.";
/// The state the proposal was made for is gone, in the words of what it proposed to change.
fn outdated(proposal: &Value) -> ApiError {
    if proposal["before"]["kind"] == "note" {
        changed()
    } else {
        ApiError(StatusCode::CONFLICT, STALE)
    }
}
async fn owner_lock(tx: &mut RequestTransaction, owner: &Owner) -> Result<(), ApiError> {
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| {
            crate::task_read::policy(e, "Keine Schreibberechtigung für diesen Bereich.")
        })?;
    Ok(())
}

pub(crate) async fn reply(
    State(db): State<Database>,
    Path((task, id)): Path<(String, String)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let task = task.parse::<Uuid>().map_err(|_| invalid())?;
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let (headers, value, _slot) = crate::notes::seat_input(&db, request, 8192, "tasks").await?;
    let decision: Decision = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx =
        crate::task_approvals::receiver(&db, &headers, &axum::http::Method::POST, true).await?;
    let result = apply(&db, &mut tx, task, id, decision.allow, None, false).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn finish(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
) -> Result<Value, ApiError> {
    if task["state"] != "completed" {
        return Ok(json!({"applied":0}));
    }
    let task_id = task["id"]
        .as_str()
        .ok_or_else(invalid)?
        .parse::<Uuid>()
        .map_err(|_| invalid())?;
    let generation = task["generation"]
        .as_i64()
        .and_then(|value| i32::try_from(value).ok())
        .ok_or_else(invalid)?;
    // A run nobody watches takes a proposal over as it takes any step: only where the area of Notes
    // is „ohne Rückfrage“ with the switch on, and only while the run has read nothing foreign. A
    // conversation the person watches keeps the rule of its collection.
    if task["watched"] != true
        && (crate::acts::level(tx, "notes").await? != crate::acts::Level::Unasked
            || crate::outflow::foreign(tx, task_id).await?)
    {
        return Ok(json!({"applied":0}));
    }
    let ids:Vec<Uuid>=sqlx::query_scalar("SELECT id FROM proposals WHERE task_id=$1 AND state='pending' AND before->>'kind'='note' ORDER BY created,id LIMIT 10")
        .bind(task_id).fetch_all(tx.connection()).await?;
    let mut applied = 0;
    for id in ids {
        sqlx::query("SAVEPOINT automatic_note")
            .execute(tx.connection())
            .await?;
        let result = apply(db, tx, task_id, id, true, Some(generation), false).await;
        match result {
            Ok(value) if !value.is_null() => {
                applied += 1;
            }
            Ok(_) => {}
            Err(error)
                if error.0.is_client_error() || error.0 == StatusCode::SERVICE_UNAVAILABLE =>
            {
                sqlx::query("ROLLBACK TO SAVEPOINT automatic_note")
                    .execute(tx.connection())
                    .await?;
            }
            Err(error) => return Err(error),
        }
        sqlx::query("RELEASE SAVEPOINT automatic_note")
            .execute(tx.connection())
            .await?;
    }
    Ok(json!({"applied":applied}))
}

pub(crate) async fn authorize(
    db: &Database,
    tx: &mut RequestTransaction,
    task: Uuid,
    visible: &Value,
    writing: bool,
    recovery: bool,
) -> Result<Value, ApiError> {
    let bound = crate::task_read::result_area(tx, task, db.origin(), "tasks").await?;
    let task_row: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
            .bind(task)
            .fetch_optional(tx.connection())
            .await?
            .ok_or_else(missing)?;
    let task_row = task_row.0;
    // The task control guard: an app, device or saved automation that owns the task binds it
    // (Compose, Photos, Audio, Projects and Inbox chats, Code plans and routine or block runs).
    let controlled = if writing {
        crate::task_control::bound(db, tx, task, &task_row, db.origin(), true).await?
    } else {
        false
    };
    let tool: bool = sqlx::query_scalar("SELECT lumen_lock_code_tool_task($1)")
        .bind(task)
        .fetch_one(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let block = task_row["kind"] == "assistant"
        && task_row["idempotency_key"]
            .as_str()
            .is_some_and(|k| k.starts_with("block:"));
    // Only an owner-bound memory from the tool or an existing Inbox change.
    // The public creation preview has neither actor nor task. The original
    // Inbox context and device are checked again by result_area and bound.
    let inbox_memory = controlled
        && !bound
        && (!recovery || visible["before"].get("direct_memory").is_some())
        && visible["task_id"] == task_row["id"]
        && visible["author_id"] == tx.session.id.to_string()
        && task_row["actor_id"] == visible["author_id"]
        && (visible["before"]["kind"].is_null() || visible["before"]["kind"] == "memory")
        && crate::task_control::inbox_reference(tx, &task_row)
            .await?
            .is_some();
    if writing && (bound || controlled) && !tool && !block && !inbox_memory {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Textauftrag erlaubt keine taskgebundenen Vorschlagsänderungen.",
        ));
    }
    if tool || block {
        if writing && !recovery {
            crate::proposal_sources::validate(db, tx, &task_row).await?;
        }
        let device = task_row["tool_device_id"]
            .as_str()
            .and_then(|s| s.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let mut areas = vec!["memory"];
        if visible["before"]["kind"] == "note"
            || visible["before"]["review"]["targets"]
                .as_array()
                .is_some_and(|v| !v.is_empty())
        {
            areas.push("notes");
        }
        for area in areas {
            sqlx::query("SELECT lumen_lock_desktop_device($1,$2)").bind(device).bind(area).execute(tx.connection()).await.map_err(|e|crate::task_read::policy(e,"Das Ziel des Vorschlags ist für das ursprüngliche Code-Gerät nicht freigegeben."))?;
        }
    }
    if tx.session.device.phone_like() {
        let mut areas = vec![if visible["before"]["kind"] == "note" {
            "notes"
        } else {
            "memory_sync"
        }];
        if visible["before"]["review"]["targets"]
            .as_array()
            .is_some_and(|v| !v.is_empty())
        {
            areas.push("notes");
        }
        for area in areas {
            if !tx.session.capabilities.iter().any(|cap| cap == area) {
                return Err(crate::access::Error::DeviceCapability.into());
            }
        }
    }
    Ok(task_row)
}

pub(crate) async fn apply(
    db: &Database,
    tx: &mut RequestTransaction,
    task: Uuid,
    id: Uuid,
    allow: bool,
    automatic_note_generation: Option<i32>,
    wait_for_target: bool,
) -> Result<Value, ApiError> {
    let visible: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(p) FROM proposals p WHERE id=$1 AND task_id=$2")
            .bind(id)
            .bind(task)
            .fetch_optional(tx.connection())
            .await?
            .ok_or_else(missing)?;
    let visible = visible.0;
    // Her yes does not make hers what the run read: whatever this writes is said as the run reads.
    crate::outflow::stamp(tx.connection(), task).await?;
    // A change of a note that a chat lets her write goes the chat's way, with her right there.
    if visible["before"]["chat"].is_object() {
        let automatic = automatic_note_generation.is_some();
        return crate::chat_note::decide(db, tx, task, id, allow, automatic, &visible).await;
    }
    let source_owner = crate::photo_publish::owner(&visible)?;
    let document = visible["document_id"]
        .as_str()
        .map(str::parse::<Uuid>)
        .transpose()
        .map_err(|_| invalid())?;
    let target = if let Some(document) = document {
        let row: SqlJson<Value> =
            sqlx::query_scalar("SELECT to_jsonb(d) FROM documents d WHERE id=$1 AND NOT deleted")
                .bind(document)
                .fetch_optional(tx.connection())
                .await?
                .ok_or_else(|| outdated(&visible))?;
        crate::photo_publish::owner(&row.0)?
    } else {
        Owner(tx.session.id, None)
    };
    let mut keys = vec![source_owner.key(), target.key()];
    keys.sort();
    keys.dedup();
    for key in keys {
        // Only a fresh HTTP transaction may wait; workers can already hold source locks.
        if wait_for_target {
            sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("memory-sync:{key}"))
                .execute(tx.connection())
                .await?;
            continue;
        }
        let acquired: bool =
            sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("memory-sync:{key}"))
                .fetch_one(tx.connection())
                .await?;
        if !acquired {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Der Vorschlag wird gerade bearbeitet. Bitte erneut versuchen.",
            ));
        }
    }
    owner_lock(tx, &source_owner).await?;
    owner_lock(tx, &target).await?;
    let task_row = authorize(db, tx, task, &visible, true, false).await?;
    if let Some(generation) = automatic_note_generation {
        if task_row["generation"] != generation
            || task_row["state"] != "completed"
            || visible["operation"] != "remember"
            || visible["before"]["kind"] != "note"
        {
            return Err(changed());
        }
        let allowed:bool=sqlx::query_scalar("SELECT coalesce((SELECT edit_notes FROM knowledge_permissions p WHERE p.data_owner=d.data_owner AND p.allowed IS NOT NULL AND (p.collection=d.collection OR starts_with(d.collection,p.collection||'/')) ORDER BY length(p.collection) DESC LIMIT 1),false) FROM documents d WHERE d.id=$1 AND d.kind='note' AND d.ai_allowed AND NOT d.deleted FOR SHARE OF d")
            .bind(document).fetch_optional(tx.connection()).await?.unwrap_or(false);
        if !allowed {
            return Ok(Value::Null);
        }
        crate::proposal_sources::conversation(db, tx, &task_row, &[]).await?;
    }
    let saved:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('valid',expires>clock_timestamp()) FROM proposals p WHERE id=$1 AND task_id=$2 FOR UPDATE").bind(id).bind(task).fetch_optional(tx.connection()).await?.ok_or_else(missing)?;
    let mut saved = saved.0;
    if saved["data_owner"] != visible["data_owner"]
        || saved["document_id"] != visible["document_id"]
    {
        return Err(outdated(&visible));
    }
    if saved["state"] != "pending" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Vorschlag ist bereits abgeschlossen.",
        ));
    }
    if !allow {
        sqlx::query("UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','revoked','at',now())),state='revoked' WHERE id=$1").bind(id).execute(tx.connection()).await?;
        crate::drive_edit::event(tx, &source_owner, "proposal.revoked", json!({"id":id})).await?;
        return Ok(json!({"ok":true}));
    }
    if saved["valid"] != true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Vorschlag ist abgelaufen oder bereits abgeschlossen.",
        ));
    }
    let review = &saved["before"]["review"];
    if automatic_note_generation.is_some() && review["manual"] == true {
        return Ok(Value::Null);
    }
    if let Err(error) = crate::task_read::audience(tx, &source_owner.sql(), &target.sql()).await
        && (automatic_note_generation.is_some()
            || error.0 != StatusCode::FORBIDDEN
            || review["audience_expanded"] != true)
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Leserkreis der Zielnotiz hat sich geändert. Bitte einen neuen Vorschlag mit Veröffentlichungshinweis prüfen.",
        ));
    }
    if let Some(targets) = review["targets"].as_array() {
        if targets.len() > 8 {
            return Err(invalid());
        }
        for reference in targets {
            let document = reference["id"]
                .as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
                .ok_or_else(invalid)?;
            let revision = reference["revision"].as_i64().ok_or_else(invalid)?;
            let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(d) FROM documents d WHERE id=$1 AND revision=$2 AND kind='note' AND ai_allowed AND NOT deleted FOR SHARE").bind(document).bind(revision as i32).fetch_optional(tx.connection()).await?.ok_or_else(changed)?;
            let owner = crate::photo_publish::owner(&row.0)?;
            crate::task_read::audience(tx, &owner.sql(), &target.sql()).await?;
        }
    }
    if saved["memory_meta"]["automatic"] == true {
        let digests = [
            saved["title"].as_str().unwrap_or(""),
            saved["body"].as_str().unwrap_or(""),
            saved["memory_meta"]["evidence"].as_str().unwrap_or(""),
        ]
        .map(lumen_memory::fingerprint);
        let forgotten:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM memory_forgotten WHERE data_owner=$1::text::lumen_data_owner AND digest=ANY($2))").bind(target.sql()).bind(digests.as_slice()).fetch_one(tx.connection()).await?;
        if forgotten {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Gedächtnis-Eintrag wurde vergessen.",
            ));
        }
    }
    if let Some(note) = document.filter(|_| saved["before"]["kind"] == "note") {
        rebase(tx, id, note, &target, &mut saved).await?;
    }
    let row = write(tx, task, &target, document, &saved).await?;
    let result_id = row["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    sqlx::query("UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','applied','at',now())),state='applied',applied_by=$1,document_id=$2,applied_automatically=$4 WHERE id=$3").bind(tx.session.id).bind(result_id).bind(id).bind(automatic_note_generation.is_some()).execute(tx.connection()).await?;
    Ok(row)
}

/// A note saved since the proposal was made takes it where the places it changes are still as they were; else it stays
/// for `write` to refuse. The proposal then records what it really replaces and writes: the card, taking it back and
/// later reads go by that.
async fn rebase(
    tx: &mut RequestTransaction,
    id: Uuid,
    note: Uuid,
    target: &Owner,
    saved: &mut Value,
) -> Result<(), ApiError> {
    let now: Option<(String, String, i32)> = sqlx::query_as("SELECT title,body,revision FROM documents WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND kind='note' AND ai_allowed AND NOT deleted FOR UPDATE")
        .bind(note).bind(target.sql()).fetch_optional(tx.connection()).await?;
    let Some((title, body, revision)) = now else {
        return Ok(());
    };
    if saved["document_revision"] == revision {
        return Ok(());
    }
    let part = |value: &Value| value.as_str().unwrap_or("").to_owned();
    let [new_title, new_body] = crate::document_write::merge(
        [
            &part(&saved["before"]["title"]),
            &part(&saved["before"]["body"]),
        ],
        [&title, &body],
        [&part(&saved["title"]), &part(&saved["body"])],
        true,
    )
    .ok_or_else(|| outdated(saved))?;
    let replaced = json!({"title":title,"body":body,"revision":revision});
    sqlx::query(
        "UPDATE proposals SET document_revision=$2,title=$3,body=$4,before=before||$5 WHERE id=$1",
    )
    .bind(id)
    .bind(revision)
    .bind(&new_title)
    .bind(&new_body)
    .bind(SqlJson(&replaced))
    .execute(tx.connection())
    .await?;
    saved["document_revision"] = json!(revision);
    saved["title"] = json!(new_title);
    saved["body"] = json!(new_body);
    Ok(())
}

/// One document write for a checked tool call or an accepted proposal, under the same owner locks. Whose words they
/// are is said before: by the call (`access::tool`), or by `apply` for her yes.
pub(crate) async fn write(
    tx: &mut RequestTransaction,
    task: Uuid,
    target: &Owner,
    document: Option<Uuid>,
    saved: &Value,
) -> Result<Value, ApiError> {
    let revision = saved["document_revision"].as_i64().ok_or_else(invalid)?;
    let row = if saved["operation"] == "forget" {
        let old:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(d) FROM documents d WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND revision=$3 AND kind='memory' AND confirmed AND NOT deleted FOR UPDATE").bind(document).bind(target.sql()).bind(revision as i32).fetch_optional(tx.connection()).await?.ok_or_else(|| outdated(saved))?;
        let row:SqlJson<Value>=sqlx::query_scalar("UPDATE documents SET deleted=true,body='',title='',memory_meta='{}',revision=revision+1,updated=now() WHERE id=$1 RETURNING to_jsonb(documents)").bind(document).fetch_one(tx.connection()).await?;
        crate::memory_lifecycle::forget(tx, target, &old.0).await?;
        row.0
    } else if document.is_some() {
        let kind = saved["before"]["kind"].as_str().unwrap_or("note");
        let row:SqlJson<Value>=sqlx::query_scalar("UPDATE documents SET title=$1,body=$2,revision=revision+1,updated=now(),source_task=CASE WHEN kind='memory' THEN $3 ELSE source_task END,memory_meta=CASE WHEN kind='memory' AND $4::jsonb!='{}'::jsonb THEN $4 ELSE memory_meta END WHERE id=$5 AND data_owner=$6::text::lumen_data_owner AND revision=$7 AND NOT deleted AND kind=$8 AND ((kind='note' AND ai_allowed) OR (kind='memory' AND confirmed)) AND (NOT $9 OR memory_meta->>'automatic'='true') RETURNING to_jsonb(documents)").bind(saved["title"].as_str().ok_or_else(invalid)?).bind(saved["body"].as_str().ok_or_else(invalid)?).bind(task).bind(SqlJson(saved["memory_meta"].clone())).bind(document).bind(target.sql()).bind(revision as i32).bind(kind).bind(saved["memory_meta"]["automatic"]==true).fetch_optional(tx.connection()).await?.ok_or_else(|| outdated(saved))?;
        row.0
    } else {
        let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO documents(id,data_owner,author_id,kind,title,body,confirmed,source_task,memory_meta) VALUES($1,$2::text::lumen_data_owner,$3,'memory',$4,$5,true,$6,$7) RETURNING to_jsonb(documents)").bind(Uuid::new_v4()).bind(target.sql()).bind(tx.session.id).bind(saved["title"].as_str().ok_or_else(invalid)?).bind(saved["body"].as_str().ok_or_else(invalid)?).bind(task).bind(SqlJson(saved["memory_meta"].clone())).fetch_one(tx.connection()).await?;
        row.0
    };
    let result_id = row["id"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    crate::drive_edit::event(
        tx,
        target,
        if row["deleted"] == true {
            "document.deleted"
        } else {
            "document.changed"
        },
        json!({"id":result_id,"kind":row["kind"],"revision":row["revision"]}),
    )
    .await?;
    Ok(crate::file_read::public(row))
}
