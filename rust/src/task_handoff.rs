//! Checkpoint transfers retain immutable receipts and fence obsolete executor generations.
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
    file_upload::{Owner, python_digest, python_json},
    task_read,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Transfer {
    revision: i64,
    target: String,
    checkpoint: String,
    idempotency_key: String,
}
fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Vor der Übergabe muss der Auftrag an einem bestätigten Checkpoint angehalten sein.",
    )
}

pub(crate) async fn transfer(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        128 * 1024,
        Some(Scope::Area("tasks")),
        "tasks",
    )
    .await?;
    let body: Transfer = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1
        || body.target.chars().count() > 80
        || !(1..=20000).contains(&body.checkpoint.chars().count())
        || !(1..=128).contains(&body.idempotency_key.chars().count())
    {
        return Err(invalid());
    }
    let hash = python_digest(&python_json(
        &serde_json::to_value(&body).map_err(|_| invalid())?,
    ));
    let mut tx = crate::task_create::begin(&db, &headers).await?;
    crate::task_library::check(&mut tx, id).await?;
    let destination: Option<(Uuid, Option<Uuid>)> = sqlx::query_as(
        "SELECT (data_owner).user_id,(data_owner).project_id FROM tasks WHERE id=$1",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let (actor, project) =
        destination.ok_or(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden."))?;
    let owner = Owner(actor, project);
    for key in [
        format!("task-user:{}", tx.session.id),
        format!("task-owner:{}", owner.key()),
    ] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| task_read::policy(e, task_read::DENIED))?;
    let task: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 FOR UPDATE")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden."))?;
    let task = task.0;
    if task["data_owner"] != json!({"user_id":owner.0,"project_id":owner.1}) {
        return Err(conflict());
    }
    crate::task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    if let Some(old) = sqlx::query_scalar::<_, SqlJson<Value>>(
        "SELECT to_jsonb(h) FROM handoffs h WHERE task_id=$1 AND idempotency_key=$2",
    )
    .bind(id)
    .bind(&body.idempotency_key)
    .fetch_optional(tx.connection())
    .await?
    {
        if old.0["request_hash"] != hash {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Übergabe-ID wurde anders verwendet.",
            ));
        }
        let result = crate::file_read::public(old.0);
        tx.commit().await?;
        return Ok(Json(result));
    }
    crate::translate::limits(&mut tx, &owner).await?;
    if task["revision"] != body.revision
        || !matches!(
            task["state"].as_str(),
            Some("completed" | "paused" | "interrupted")
        )
    {
        return Err(conflict());
    }
    if task["service_refs"]
        .as_array()
        .is_none_or(|v| !v.is_empty())
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dienstaufträge bleiben auf dem Server; das Ergebnis kann geteilt werden.",
        ));
    }
    if !task["routine_id"].is_null() || task["kind"] != "assistant" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Nur eigenständige Gesprächsaufträge können übergeben werden.",
        ));
    }
    // The text of a woken turn or of a subtask is Lumen's, not the person's: on a device it would run as hers,
    // outside the family that read what it rests on (`lumen_wrote_text`).
    if task_read::lumens_text(&mut tx, id).await? {
        return Err(task_read::LUMENS_TEXT);
    }
    if task["handoff_hops"].as_i64().is_none_or(|v| v >= 4) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Maximal vier Übergaben pro Auftrag. Für weitere Arbeit einen neuen Auftrag anlegen.",
        ));
    }
    if task["actor_id"] != json!(tx.session.id) || task["target"] == body.target {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur eigene Aufträge an ein anderes Ziel übergeben.",
        ));
    }
    if owner != Owner(tx.session.id, None) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Geräteübergaben sind nur für eigene persönliche Aufträge möglich.",
        ));
    }
    if body.target != "server" {
        let target = body
            .target
            .parse::<Uuid>()
            .map_err(|_| ApiError(StatusCode::BAD_REQUEST, "Ungültiges Zielgerät."))?;
        sqlx::query("RESET ROLE").execute(tx.connection()).await?;
        let caps:Option<Vec<String>>=sqlx::query_scalar("SELECT capabilities FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked AND ARRAY['tasks','desktop']::text[] <@ capabilities FOR SHARE NOWAIT")
            .bind(target).bind(actor).fetch_optional(tx.connection()).await.map_err(|e|task_read::policy(e,task_read::DENIED))?;
        sqlx::query("SET LOCAL ROLE lumen_app")
            .execute(tx.connection())
            .await?;
        let caps = caps.ok_or(ApiError(
            StatusCode::FORBIDDEN,
            "Zielgerät ist nicht freigegeben.",
        ))?;
        if task["attachments"]
            .as_array()
            .is_some_and(|a| a.iter().any(|v| v["kind"] == "file"))
            && !caps.iter().any(|v| v == "artifacts")
        {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dateikontext erfordert die Freigabe für Artefakte.",
            ));
        }
    }
    crate::task_control::original(&db, &mut tx, id, &task, db.origin(), true).await?;
    task_read::audio_sources(&mut tx, id).await?;
    let generation = task["generation"]
        .as_i64()
        .and_then(|v| v.checked_add(1))
        .ok_or_else(invalid)?;
    let record:SqlJson<Value>=sqlx::query_scalar("INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash) VALUES($1,$2,$3::text::lumen_data_owner,$4,$5,$6,$7,$8,$9,$10) RETURNING to_jsonb(handoffs)")
        .bind(Uuid::new_v4()).bind(id).bind(owner.sql()).bind(i32::try_from(generation).map_err(|_|invalid())?).bind(task["target"].as_str().ok_or_else(invalid)?).bind(&body.target).bind(&body.checkpoint)
        .bind(task["artifact_id"].as_str().map(str::parse::<Uuid>).transpose().map_err(|_|invalid())?).bind(&body.idempotency_key).bind(hash).fetch_one(tx.connection()).await?;
    sqlx::query("UPDATE tasks SET target=$1,generation=$2,handoff_hops=handoff_hops+1,checkpoint=$3,state=$4,result='',error='',artifact_id=NULL,lease_until=NULL,expires=now()+interval '1 hour',revision=revision+1,updated=now() WHERE id=$5")
        .bind(&body.target).bind(i32::try_from(generation).map_err(|_|invalid())?).bind(&body.checkpoint).bind(if body.target=="server" {"queued"} else {"waiting_device"}).bind(id).execute(tx.connection()).await?;
    if body.target == "server" {
        sqlx::query("INSERT INTO outbox(task_id) VALUES($1) ON CONFLICT(task_id) DO UPDATE SET queued=false").bind(id).execute(tx.connection()).await?;
    }
    crate::drive_edit::event(
        &mut tx,
        &owner,
        "task.handoff",
        json!({"id":id,"generation":generation}),
    )
    .await?;
    let result = crate::file_read::public(record.0);
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn history(
    State(db): State<Database>,
    Path(id): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    crate::task_access::reader(&db, &mut tx, &uri).await?;
    crate::task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'generation',generation,'source',source,'target',target,'checkpoint',checkpoint,'artifact_id',artifact_id,'created',created) FROM handoffs WHERE task_id=$1 ORDER BY generation").bind(id).fetch_all(tx.connection()).await?;
    let result = rows
        .into_iter()
        .map(crate::drive::public_row)
        .collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(result)))
}
