//! Delete a whole personal conversation using the existing dismissal filters. The extra
//! marker closes direct reads and diagnostics without changing ordinary task dismissal.
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Gespräch nicht gefunden.");

pub(crate) async fn delete(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::DELETE, Scope::Profile).await?;
    crate::task_control::reader(&mut tx, db.origin(), "dismiss").await?;
    let id: Uuid = id.parse().map_err(|_| invalid())?;
    let owner = Owner(tx.session.id, None);
    // The same writer lock as a new turn: either the new turn exists and blocks deletion,
    // or deletion wins and the parent reader refuses continuation. No unlocked gap.
    crate::task_create::lock_submission(&mut tx, &owner).await?;
    let root: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND conversation_id=id AND kind='assistant' AND NOT lumen_awaited(t) AND actor_id=lumen_uid() AND data_owner=$2::text::lumen_data_owner FOR UPDATE",
    ).bind(id).bind(owner.sql()).fetch_optional(tx.connection()).await?;
    let root = root.ok_or(MISSING)?.0;
    if root["conversation_deleted"] == true {
        tx.commit().await?;
        return Ok(Json(json!({"ok":true})));
    }
    // An automation that stands at a step of this conversation goes on in it, also after a pause.
    let held: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_block_runs WHERE owner_id=lumen_uid() AND state IN ('running','paused') AND value->'steps'->cursor->>'task_id'=$1::text)")
        .bind(id)
        .fetch_one(tx.connection())
        .await?;
    if held {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Eine Automation arbeitet noch mit diesem Gespräch. Bitte zuerst den Durchlauf abbrechen oder warten, bis er fertig ist.",
        ));
    }
    // Subtasks are steps of the conversation, even though each has its own context.
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM tasks t WHERE t.id IN (SELECT lumen_family($1)) ORDER BY t.id FOR UPDATE",
    ).bind(id).fetch_all(tx.connection()).await?;
    let mut ids = Vec::with_capacity(rows.len());
    for SqlJson(task) in &rows {
        if task["data_owner"] != root["data_owner"] || task["actor_id"] != root["actor_id"] {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieses Gespräch enthält Beiträge einer anderen Person und kann nicht gelöscht werden.",
            ));
        }
        if !task["state"]
            .as_str()
            .is_some_and(|state| crate::wake::TERMINAL.contains(&state))
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "In diesem Gespräch läuft noch etwas. Bitte zuerst die Antwort stoppen oder warten, bis sie fertig ist.",
            ));
        }
        let task_id = task["id"]
            .as_str()
            .and_then(|value| value.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        crate::task_read::result_area(&mut tx, task_id, db.origin(), "tasks").await?;
        ids.push(task_id);
    }
    sqlx::query("UPDATE tasks SET dismissed=true,conversation_deleted=true,revision=revision+1,updated=now() WHERE id=ANY($1)")
        .bind(&ids).execute(tx.connection()).await?;
    crate::drive_edit::event(
        &mut tx,
        &owner,
        "task.changed",
        json!({"id":id,"conversation_id":id,"deleted":true}),
    )
    .await?;
    crate::task_control::reader(&mut tx, db.origin(), "dismiss").await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
