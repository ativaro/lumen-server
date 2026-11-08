//! Durable task admission. The user intent and its retry key are stored in one transaction.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_upload::{Owner, python_digest, python_json},
    task_api, task_read,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
    response::{IntoResponse, Response},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::Row;
use uuid::Uuid;

const CONFLICT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Auftrags-ID wurde bereits anders verwendet.",
);
const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Gespräch nicht gefunden.");
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Intent {
    prompt: String,
    #[serde(default = "assistant")]
    kind: String,
    idempotency_key: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    parent_id: Option<Uuid>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    persona_choice: Option<String>,
    #[serde(default)]
    context_ids: Vec<Uuid>,
    #[serde(default)]
    attachments: Vec<crate::task_sources::Source>,
}
fn assistant() -> String {
    "assistant".into()
}

impl Intent {
    fn validate(&mut self) -> Result<(), ApiError> {
        if !(1..=20000).contains(&self.prompt.chars().count())
            || !(1..=128).contains(&self.idempotency_key.chars().count())
            || !matches!(
                self.kind.as_str(),
                "assistant" | "summary" | "backup_check" | "text_transform"
            )
            || self.persona_choice.as_deref().is_some_and(|s| {
                !matches!(
                    s,
                    "" | "guide" | "professional" | "companion" | "challenger" | "maker" | "kate"
                )
            })
            || self.context_ids.len() > 20
            || self.attachments.len() > 20
        {
            return Err(invalid());
        }
        for reference in &mut self.attachments {
            reference.normalize()?;
        }
        Ok(())
    }
    fn fingerprint(&self, owner: &Owner, legacy: Option<Uuid>) -> Result<String, ApiError> {
        let mut value = serde_json::to_value(self).map_err(|_| invalid())?;
        value["target"] = json!("server");
        if self.attachments.is_empty() {
            value
                .as_object_mut()
                .ok_or_else(invalid)?
                .remove("attachments");
        }
        if let Some(legacy) = legacy {
            // Previously approved immutable receipt preimages retain their original field name.
            value["workspace_id"] = json!(legacy);
        } else {
            value["data_owner"] = json!([owner.0, owner.1]);
        }
        Ok(python_digest(&python_json(&value)))
    }
}

async fn owner(tx: &mut RequestTransaction, intent: &Intent) -> Result<Owner, ApiError> {
    let Some(id) = intent.parent_id else {
        return Ok(Owner(tx.session.id, None));
    };
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM tasks WHERE id=$1")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(MISSING)?;
    Owner::row(&row)
}

async fn replay(
    tx: &mut RequestTransaction,
    intent: &Intent,
    owner: &Owner,
) -> Result<Option<Uuid>, ApiError> {
    let row=sqlx::query("SELECT id,request_hash,legacy_receipt_owner,(data_owner).user_id AS owner,(data_owner).project_id AS project FROM tasks WHERE actor_id=$1 AND idempotency_key=$2")
        .bind(tx.session.id).bind(&intent.idempotency_key).fetch_optional(tx.connection()).await?;
    let Some(row) = row else {
        return Ok(None);
    };
    let hash: String = row.try_get("request_hash")?;
    if hash != intent.fingerprint(owner, None)? {
        let legacy: Option<Uuid> = row.try_get("legacy_receipt_owner")?;
        if legacy.is_none()
            || Owner::row(&row)? != *owner
            || hash != intent.fingerprint(owner, legacy)?
        {
            return Err(CONFLICT);
        }
    }
    Ok(Some(row.try_get("id")?))
}

async fn submit(
    tx: &mut RequestTransaction,
    intent: &Intent,
    origin: &str,
    attachments: &Value,
) -> Result<Uuid, ApiError> {
    let actor = tx.session.id;
    let owner = owner(tx, intent).await?;
    for key in [
        format!("task-user:{actor}"),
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
        .map_err(|e| task_read::policy(e, "Dieser Inhalt ist nicht zum Bearbeiten freigegeben."))?;
    if let Some(parent) = intent.parent_id {
        // Serialize writers before acquiring a parent read lock that will be upgraded below.
        task_read::result_area(tx, parent, origin, "tasks").await?;
    }
    if intent.kind == "backup_check" && (owner.0 != actor || owner.1.is_some()) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Sicherungsberichte sind nur für das eigene Konto verfügbar.",
        ));
    }
    if let Some(id) = replay(tx, intent, &owner).await? {
        task_read::result_area(tx, id, origin, "tasks").await?;
        return Ok(id);
    }
    crate::translate::limits(tx, &owner).await?;
    crate::task_sources::validate(tx, &intent.attachments, &intent.context_ids, &owner, origin)
        .await?;
    let id = Uuid::new_v4();
    let mut conversation = id;
    let mut persona = intent.persona_choice.clone().unwrap_or_default();
    if let Some(parent) = intent.parent_id {
        let previous=sqlx::query("SELECT actor_id,conversation_id,persona_choice,kind,state FROM tasks WHERE id=$1 AND data_owner=$2::text::lumen_data_owner FOR UPDATE")
            .bind(parent).bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(MISSING)?;
        if intent.kind != "assistant"
            || previous.try_get::<&str, _>("kind")? != "assistant"
            || !matches!(
                previous.try_get::<&str, _>("state")?,
                "completed" | "failed" | "cancelled" | "interrupted"
            )
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieses Gespräch kann noch nicht fortgesetzt werden.",
            ));
        }
        let continued: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE parent_id=$1)")
                .bind(parent)
                .fetch_one(tx.connection())
                .await?;
        if continued {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Das Gespräch wurde bereits fortgesetzt. Bitte den letzten Beitrag öffnen.",
            ));
        }
        conversation = previous.try_get("conversation_id")?;
        if intent.persona_choice.is_none() && previous.try_get::<Uuid, _>("actor_id")? == actor {
            persona = previous.try_get("persona_choice")?;
        }
    }
    let hash = intent.fingerprint(&owner, None)?;
    sqlx::query("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,context_ids,idempotency_key,request_hash,parent_id,conversation_id,attachments,service_refs,speech_language,persona_choice,tools_enabled,tool_device_id,photo_background,dismissed) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,'server',$14,$7,$8,$9,$10,$15,'[]','auto',$11,$12,$13,false,false)")
        .bind(id).bind(owner.sql()).bind(actor).bind(intent.prompt.chars().take(100).collect::<String>()).bind(&intent.prompt).bind(&intent.kind)
        .bind(&intent.idempotency_key).bind(hash).bind(intent.parent_id).bind(conversation).bind(persona).bind(intent.kind=="assistant").bind(task_read::device(tx))
        .bind(sqlx::types::Json(&intent.context_ids)).bind(sqlx::types::Json(attachments))
        .execute(tx.connection()).await?;
    task_read::audio_sources(tx, id).await?;
    sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
        .bind(id)
        .execute(tx.connection())
        .await?;
    crate::drive_edit::event(tx, &owner, "task.created", json!({"id":id})).await?;
    Ok(id)
}

pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Response, ApiError> {
    reject_retired_scope(request.uri())?;
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        256 * 1024,
        Some(Scope::Area("tasks")),
        "tasks",
    )
    .await?;
    let mut intent: Intent = serde_json::from_value(value).map_err(|_| invalid())?;
    intent.validate()?;
    drop(slot);
    let mut tx = begin(&db, &headers).await?;
    if matches!(tx.session.device, Device::Mobile(_))
        && intent.kind != "assistant"
        && intent.kind != "text_transform"
    {
        return Err(crate::access::Error::Scope.into());
    }
    let attachments = if intent.attachments.is_empty() {
        json!([])
    } else {
        let destination = owner(&mut tx, &intent).await?;
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(destination.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| {
                task_read::policy(e, "Dieser Inhalt ist nicht zum Bearbeiten freigegeben.")
            })?;
        if let Some(id) = replay(&mut tx, &intent, &destination).await? {
            let value =
                task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
            tx.commit().await?;
            return Ok(Json(value).into_response());
        }
        crate::translate::limits(&mut tx, &destination).await?;
        let (prepared_tx, attachments) = match tokio::time::timeout(
            std::time::Duration::from_secs(14),
            crate::task_sources::prepare(&db, tx, &headers, &intent.attachments, &destination),
        )
        .await
        {
            Ok(Ok(value)) => value,
            Ok(Err(error)) => return crate::project_source::decoder(error),
            Err(_) => {
                return Err(ApiError(
                    StatusCode::GATEWAY_TIMEOUT,
                    "Das Lesen dieser Auswahl dauert zu lange. Bitte weniger Quellen auswählen.",
                ));
            }
        };
        // Snapshotting is read-only; release its locks before entering the common writer order.
        prepared_tx.commit().await?;
        tx = begin(&db, &headers).await?;
        attachments
    };
    let id = submit(&mut tx, &intent, db.origin(), &attachments).await?;
    let result = task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    tx.commit().await?;
    Ok(Json(result).into_response())
}

pub(crate) async fn begin(
    db: &Database,
    headers: &axum::http::HeaderMap,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db
        .begin(headers, &Method::POST, Scope::Area("tasks"))
        .await?;
    if matches!(tx.session.device, Device::Desktop { .. }) {
        return Err(crate::access::Error::Scope.into());
    }
    task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
    Ok(tx)
}
