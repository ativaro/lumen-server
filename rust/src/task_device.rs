//! Paired desktop execution leases; stale generations cannot publish results.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    task_read,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Generation {
    generation: i64,
    revision: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Completion {
    #[serde(default = "first")]
    generation: i64,
    revision: i64,
    result: String,
}
fn first() -> i64 {
    1
}
fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Ausführungszuständigkeit ist nicht mehr gültig.",
    )
}

pub(crate) async fn owned(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let Device::Paired(device) = tx.session.device else {
        return Err(ApiError(StatusCode::FORBIDDEN, task_read::DENIED));
    };
    if !tx.session.capabilities.iter().any(|c| c == "desktop") {
        return Err(ApiError(StatusCode::FORBIDDEN, task_read::DENIED));
    }
    let task:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND actor_id=lumen_uid() AND target=$3 FOR UPDATE")
        .bind(id).bind(crate::file_upload::Owner(tx.session.id,None).sql()).bind(device.to_string()).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Übergabe nicht gefunden."))?;
    if task.0["attachments"]
        .as_array()
        .is_some_and(|r| r.iter().any(|v| v["kind"] == "file"))
        && !tx.session.capabilities.iter().any(|c| c == "artifacts")
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dateikontext erfordert die Freigabe für Artefakte.",
        ));
    }
    Ok(task.0)
}

pub(crate) async fn preview(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let mut tx = db.begin_device(&headers, "tasks").await?;
    let task = owned(&mut tx, id).await?;
    let value = [
        "id",
        "title",
        "prompt",
        "checkpoint",
        "generation",
        "revision",
        "state",
        "expires",
    ]
    .into_iter()
    .map(|k| (k.to_owned(), task[k].clone()))
    .collect::<serde_json::Map<_, _>>();
    tx.commit().await?;
    Ok(Json(crate::drive::public_row(SqlJson(Value::Object(
        value,
    )))))
}

pub(crate) async fn change(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let action = request
        .uri()
        .path()
        .rsplit('/')
        .next()
        .ok_or_else(invalid)?
        .to_owned();
    if !matches!(action.as_str(), "lease" | "paused" | "complete") {
        return Err(invalid());
    }
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 1024 * 1024, None, "tasks").await?;
    let tx = db.begin_device(&headers, "tasks").await?;
    change_in(&db, tx, id, &action, value).await
}

pub(crate) async fn change_in(
    db: &Database,
    mut tx: RequestTransaction,
    id: Uuid,
    action: &str,
    value: Value,
) -> Result<Json<Value>, ApiError> {
    let (generation, revision, result) = if action == "complete" {
        let input: Completion = serde_json::from_value(value).map_err(|_| invalid())?;
        if input.result.chars().count() > 200000 {
            return Err(invalid());
        }
        (input.generation, input.revision, Some(input.result))
    } else {
        let input: Generation = serde_json::from_value(value).map_err(|_| invalid())?;
        (input.generation, input.revision, None)
    };
    if generation < 1 || revision < 1 {
        return Err(invalid());
    }
    crate::task_library::check(&mut tx, id).await?;
    let task = match owned(&mut tx, id).await {
        Err(error) if action == "complete" && error.0 == StatusCode::NOT_FOUND => {
            return Err(conflict());
        }
        other => other?,
    };
    if task["generation"] != generation {
        return Err(conflict());
    }
    if action == "complete"
        && task["state"] == "completed"
        && revision
            .checked_add(1)
            .is_some_and(|next| task["revision"] == next)
        && task["result"].as_str() == result.as_deref()
    {
        tx.commit().await?;
        return Ok(Json(json!({"ok":true,"replayed":true})));
    }
    let owner = crate::file_upload::Owner(tx.session.id, None);
    let valid_revision = task["revision"] == revision;
    match action {
        "paused" => {
            if !((valid_revision
                && matches!(
                    task["state"].as_str(),
                    Some("waiting_device" | "device_running")
                ))
                || revision
                    .checked_add(1)
                    .is_some_and(|next| task["revision"] == next)
                    && task["state"] == "pause_requested")
            {
                return Err(conflict());
            }
            sqlx::query(
                "UPDATE tasks SET state='paused',revision=revision+1,lease_until=NULL WHERE id=$1",
            )
            .bind(id)
            .execute(tx.connection())
            .await?;
        }
        "lease" => {
            if !valid_revision || task["state"] != "device_running" {
                return Err(conflict());
            }
            task_read::audio_sources(&mut tx, id).await?;
            let live=sqlx::query("UPDATE tasks SET lease_until=now()+interval '60 seconds' WHERE id=$1 AND lease_until>now()")
                .bind(id).execute(tx.connection()).await?.rows_affected()>0;
            if !live {
                return Err(ApiError(
                    StatusCode::GONE,
                    "Ausführungsfreigabe abgelaufen.",
                ));
            }
            tx.commit().await?;
            return Ok(Json(json!({"ok":true})));
        }
        "complete" => {
            if !valid_revision {
                return Err(conflict());
            }
            task_read::audio_sources(&mut tx, id).await?;
            let result = result.as_deref().ok_or_else(invalid)?;
            let updated=sqlx::query("UPDATE tasks SET result=$2,state='completed',revision=revision+1,updated=now() WHERE id=$1 AND (state='device_running' AND lease_until>now() OR state='waiting_device' AND generation=1) AND expires>now()")
                .bind(id).bind(result).execute(tx.connection()).await?.rows_affected()>0;
            if !updated {
                return Err(conflict());
            }
            let artifact = crate::photo_publish::text_result(db, &mut tx, &task, result).await?;
            sqlx::query("UPDATE tasks SET artifact_id=$2 WHERE id=$1")
                .bind(id)
                .bind(artifact)
                .execute(tx.connection())
                .await?;
        }
        _ => return Err(invalid()),
    }
    crate::drive_edit::event(
        &mut tx,
        &owner,
        if action == "complete" {
            "task.completed"
        } else {
            "task.changed"
        },
        json!({"id":id}),
    )
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
