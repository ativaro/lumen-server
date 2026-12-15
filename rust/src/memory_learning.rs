//! Learning intake is an authorized statement, never an ordinary executable prompt.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Answer {
    id: String,
    answer: String,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Event {
    event_id: Uuid,
    text: String,
    preferences_revision: i64,
    #[serde(default)]
    previous_answer: Option<Answer>,
}

async fn status(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('task_id',t.id,'state',coalesce(nullif(t.memory_learning,''),CASE WHEN t.state IN ('queued','completed') THEN 'queued' ELSE 'skipped' END),'saved',(SELECT count(*) FROM proposals WHERE task_id=t.id AND state='applied' AND memory_meta->>'automatic'='true'),'pending',(SELECT count(*) FROM proposals WHERE task_id=t.id AND state='pending' AND expires>now() AND memory_meta->>'automatic'='true')) FROM tasks t WHERE id=$1")
        .bind(id).fetch_one(tx.connection()).await?;
    Ok(row.0)
}

pub(crate) async fn submit(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 96 * 1024, None, "memory").await?;
    let body: Event = serde_json::from_value(value).map_err(|_| invalid())?;
    if body
        .text
        .trim_matches(lumen_memory::unicode::whitespace)
        .is_empty()
        || body.text.chars().count() > 6000
        || body.text.contains('\0')
        || body.preferences_revision < 0
        || body.previous_answer.as_ref().is_some_and(|a| {
            a.id.is_empty()
                || a.id.chars().count() > 200
                || a.answer.is_empty()
                || a.answer.chars().count() > 8000
                || a.id.contains('\0')
                || a.answer.contains('\0')
        })
    {
        return Err(invalid());
    }
    let mut tx = db.begin_device(&headers, "memory").await?;
    if !tx.session.capabilities.iter().any(|c| c == "tasks") {
        return Err(crate::access::Error::DeviceCapability.into());
    }
    let Device::Paired(device) = tx.session.device else {
        return Err(invalid());
    };
    let actor = tx.session.id;
    let key = format!("memory-event:{device}:{}", body.event_id);
    let checksum: String = Sha256::digest(serde_json::to_vec(&body).map_err(|_| invalid())?)
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect();
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(&key)
        .execute(tx.connection())
        .await?;
    let row:Option<(Uuid,String)>=sqlx::query_as("SELECT id,request_hash FROM tasks WHERE actor_id=$1 AND idempotency_key=$2 AND tool_device_id=$3 AND kind='memory_learning'")
        .bind(actor).bind(&key).bind(device).fetch_optional(tx.connection()).await?;
    if let Some((id, hash)) = row {
        if hash != checksum {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Lernereignis mit anderem Inhalt wiederverwendet.",
            ));
        }
        let result = status(&mut tx, id).await?;
        tx.commit().await?;
        return Ok(Json(result));
    }
    let device_revision = tx.paired_revision().await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("memory-preferences:{actor}"))
        .execute(tx.connection())
        .await?;
    let settings = crate::memory_preferences::load(&mut tx).await?;
    if settings["enabled"] != true
        || settings["learn"] != true
        || settings["revision"] != body.preferences_revision
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Lernfreigabe geändert oder ausgeschaltet. Nichts übertragen.",
        ));
    }
    let owner = Owner(actor, None);
    for key in [
        format!("task-user:{actor}"),
        format!("task-owner:{}", owner.key()),
    ] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    crate::translate::limits(&mut tx, &owner).await?;
    let id = Uuid::new_v4();
    let checkpoint = json!({"memory_preferences_revision":settings["revision"],"memory_device_revision":device_revision,"previous_answer":body.previous_answer.map(|a|json!({"id":a.id,"answer":a.answer})).unwrap_or_else(||json!({}))});
    let title = crate::english::say(
        crate::english::chosen(&mut tx).await?,
        "Lumen Gedächtnis · Desktop",
    );
    sqlx::query("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,conversation_id,idempotency_key,request_hash,tool_device_id,tools_enabled,checkpoint) VALUES($1,$2::text::lumen_data_owner,$3,$9,$4,'memory_learning','server',$1,$5,$6,$7,false,$8)")
        .bind(id).bind(owner.sql()).bind(actor).bind(body.text).bind(key).bind(checksum).bind(device).bind(checkpoint.to_string()).bind(title).execute(tx.connection()).await?;
    // The learning pass is Lumen's own: nobody asked for it.
    crate::task_create::mark(&mut tx, id, crate::task_create::Start::Clock).await?;
    sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
        .bind(id)
        .execute(tx.connection())
        .await?;
    let result = status(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin_device(&headers, "memory").await?;
    if !tx.session.capabilities.iter().any(|c| c == "tasks") {
        return Err(crate::access::Error::DeviceCapability.into());
    }
    let Device::Paired(device) = tx.session.device else {
        return Err(invalid());
    };
    let actor = tx.session.id;
    let visible:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE id=$1 AND actor_id=$2 AND tool_device_id=$3 AND kind='memory_learning')").bind(id).bind(actor).bind(device).fetch_one(tx.connection()).await?;
    if !visible {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Lernereignis nicht gefunden.",
        ));
    }
    let result = status(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(result))
}
