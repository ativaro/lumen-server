//! taskexec: a task started on a phone keeps running only while that phone is signed in,
//! holds the grants it had when the run began, and may still read every source of the task.
//! Paired desktops are fenced by their own task guards (`task_control::bound`).
use crate::{
    access::{Database, RequestTransaction},
    taskexec_engine::Failure,
};
use serde_json::Value;
use sqlx::Row;
use std::{collections::BTreeSet, sync::Mutex};
use uuid::Uuid;

/// The phone of a task with its current grants; `None` for any other origin.
pub(crate) async fn phone(
    db: &Database,
    task: &Value,
    pinned: &Mutex<Option<i32>>,
) -> Result<Option<(Uuid, BTreeSet<String>)>, Failure> {
    let Some(device) = task["tool_device_id"]
        .as_str()
        .and_then(|id| id.parse::<Uuid>().ok())
    else {
        return Ok(None);
    };
    let actor: Uuid = task["actor_id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or(Failure::Other)?;
    let mut tx = db.worker_transaction().await?;
    let row = sqlx::query("SELECT kind,revoked,permissions_revision,capabilities,EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=devices.id AND s.expires>now()) AS signed_in FROM devices WHERE id=$1 AND user_id=$2")
        .bind(device).bind(actor).fetch_optional(&mut *tx).await?;
    let Some(row) = row.filter(|row| row.get::<String, _>("kind") == "mobile") else {
        return Ok(None);
    };
    let capabilities: Vec<String> = row.try_get("capabilities")?;
    if row.try_get::<bool, _>("revoked")?
        || !row.try_get::<bool, _>("signed_in")?
        || !capabilities.iter().any(|area| area == "tasks")
    {
        return Err(Failure::Shown("Mobile Gerätefreigabe entzogen.".into()));
    }
    let revision: i32 = row.try_get("permissions_revision")?;
    let mut pinned = pinned.lock().map_err(|_| Failure::Other)?;
    if *pinned.get_or_insert(revision) != revision {
        return Err(Failure::Shown(
            "Mobile Gerätefreigaben geändert. Auftrag erneut starten.".into(),
        ));
    }
    Ok(Some((device, capabilities.into_iter().collect())))
}

/// Every area the task's kind and sources need is still granted to its phone.
pub(crate) async fn sources(
    tx: &mut RequestTransaction,
    task: &Value,
    granted: &BTreeSet<String>,
) -> Result<(), Failure> {
    let ids = |value: &Value| -> Vec<Uuid> {
        value
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|id| id.as_str()?.parse().ok())
            .collect()
    };
    let mut required = BTreeSet::new();
    match task["kind"].as_str() {
        Some("text_transform") => {
            // Only an immutable server-created Code proof replaces the Translate grant.
            let bound: bool = sqlx::query_scalar("SELECT lumen_lock_code_plan_task($1)")
                .bind(task["id"].as_str().and_then(|id| id.parse::<Uuid>().ok()))
                .fetch_one(tx.connection())
                .await
                .map_err(|_| Failure::Other)?;
            if bound {
                required.extend(["code".to_owned(), "tasks".to_owned()]);
            } else {
                required.insert("translate".to_owned());
            }
        }
        Some("transcription" | "speech" | "radio_script" | "meeting_summary") => {
            required.insert("media".to_owned());
        }
        _ => {}
    }
    // A project conversation keeps needing the phone's project area while it waits.
    let project: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_chat_contexts WHERE task_id=$1)")
            .bind(task["id"].as_str().and_then(|id| id.parse::<Uuid>().ok()))
            .fetch_one(tx.connection())
            .await?;
    if project {
        required.insert("projects".to_owned());
    }
    let kinds: Vec<String> =
        sqlx::query_scalar("SELECT DISTINCT kind FROM documents WHERE id=ANY($1)")
            .bind(ids(&task["context_ids"]))
            .fetch_all(tx.connection())
            .await?;
    for kind in kinds {
        required.insert(
            match kind.as_str() {
                "note" => "notes",
                "memory" => "memory",
                "project" => "projects",
                _ => return Err(Failure::Other),
            }
            .to_owned(),
        );
    }
    let attachments: Vec<&Value> = task["attachments"]
        .as_array()
        .into_iter()
        .flatten()
        .collect();
    let mut files = Vec::new();
    for reference in &attachments {
        match reference["kind"].as_str() {
            Some("note") => required.insert("notes".to_owned()),
            Some("conversation") => required.insert("tasks".to_owned()),
            Some("inbox") => required.insert("inbox".to_owned()),
            Some("file") => {
                files.push(
                    reference["id"]
                        .as_str()
                        .and_then(|id| id.parse::<Uuid>().ok())
                        .ok_or(Failure::Other)?,
                );
                false
            }
            _ => return Err(Failure::Other),
        };
    }
    if let Some(media) = task["media_file"]
        .as_str()
        .and_then(|id| id.parse::<Uuid>().ok())
    {
        files.push(media);
    }
    if !files.is_empty() {
        let rows = sqlx::query(FILE_AREAS)
            .bind(&files)
            .fetch_all(tx.connection())
            .await?;
        let distinct: BTreeSet<Uuid> = files.iter().copied().collect();
        if rows.len() != distinct.len() {
            return Err(Failure::Other);
        }
        for row in rows {
            let id: Uuid = row.try_get("id")?;
            let version: i32 = row.try_get("version")?;
            if attachments.iter().any(|reference| {
                reference["kind"] == "file"
                    && reference["id"] == id.to_string()
                    && reference["revision"] != version
            }) {
                return Err(Failure::Other);
            }
            required.insert(row.try_get("area")?);
        }
    }
    if required.is_subset(granted) {
        Ok(())
    } else {
        Err(Failure::Other)
    }
}

/// The same file area classification as the device grant model (`mobile_devices.file_area`).
const FILE_AREAS: &str = "SELECT id,version,CASE WHEN lumen_photo_contains(data_owner,folder_id) OR purpose='photo_locked' THEN 'photos' WHEN purpose='note_asset' THEN 'notes' WHEN purpose='context' THEN 'tasks' WHEN purpose='task_result' THEN 'artifacts' ELSE 'drive' END AS area FROM files WHERE id=ANY($1) AND NOT trashed";
