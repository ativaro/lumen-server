//! Revision-bound presentation settings; style grants no data or tool permissions.
//! Catalogue, profile resolution, conversation preset and style text: the crate shared with the
//! desktop (`rust/shared/persona`). Storage, access and routes stay here.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode},
};
pub(crate) use lumen_persona::{chosen, instruction};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

pub(crate) async fn value(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let actor = tx.session.id;
    let row: Option<(SqlJson<Value>, i32)> =
        sqlx::query_as("SELECT profile,revision FROM persona_preferences WHERE user_id=$1")
            .bind(actor)
            .fetch_optional(tx.connection())
            .await?;
    let (raw, revision) = row
        .map(|(raw, revision)| (raw.0, revision))
        .unwrap_or((json!({}), 0));
    Ok(json!({"profile":lumen_persona::profile(&raw),"revision":revision}))
}
async fn account_access(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    if matches!(tx.session.device, Device::Desktop { .. }) {
        return Err(crate::access::Error::Scope.into());
    }
    if let Device::Mobile(id) = tx.session.device {
        sqlx::query("SELECT lumen_lock_mobile($1,'tasks')")
            .bind(id)
            .execute(tx.connection())
            .await
            .map_err(|error| {
                crate::task_read::policy(error, "Diese Gerätefähigkeit ist nicht freigegeben.")
            })?;
    }
    Ok(())
}
pub(crate) async fn read(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    account_access(&mut tx).await?;
    let mut result = value(&mut tx).await?;
    result["presets"] = lumen_persona::catalog()["presets"].clone();
    result["fields"] = lumen_persona::catalog()["fields"].clone();
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn bridge(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin_device(&headers, "tasks").await?;
    let result = value(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(result))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Save {
    revision: i64,
    profile: Value,
}
pub(crate) async fn save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) =
        crate::notes::input(&db, request, 8192, Some(Scope::Profile), "tasks").await?;
    let body: Save = serde_json::from_value(body).map_err(|_| invalid())?;
    if body.revision < 0 {
        return Err(invalid());
    }
    let revision=i32::try_from(body.revision).map_err(|_|ApiError(StatusCode::CONFLICT,
        "Die Persona wurde inzwischen geändert. Lade den aktuellen Stand und vergleiche deine Änderungen."))?;
    let profile = lumen_persona::checked(&body.profile).map_err(|_| invalid())?;
    let mut tx = db.begin(&headers, &Method::PUT, Scope::Profile).await?;
    account_access(&mut tx).await?;
    let actor = tx.session.id;
    let sql = if body.revision == 0 {
        "INSERT INTO persona_preferences(profile,user_id) SELECT $1,$2 WHERE $3=0 ON CONFLICT(user_id) DO NOTHING RETURNING profile,revision"
    } else {
        "UPDATE persona_preferences SET profile=$1,revision=revision+1 WHERE user_id=$2 AND revision=$3 RETURNING profile,revision"
    };
    let row: Option<(SqlJson<Value>, i32)> = sqlx::query_as(sql)
        .bind(SqlJson(profile))
        .bind(actor)
        .bind(revision)
        .fetch_optional(tx.connection())
        .await?;
    let (profile,revision)=row.ok_or(ApiError(StatusCode::CONFLICT,"Die Persona wurde inzwischen geändert. Lade den aktuellen Stand und vergleiche deine Änderungen."))?;
    tx.commit().await?;
    Ok(Json(json!({"profile":profile.0,"revision":revision})))
}

// taskexec: the conversation style appended to a model run's system text.
/// The stored profile with an optional per-task preset; never an error for stale stored data. It carries the person's
/// language, `"en"` when they set Lumen to English.
pub(crate) async fn load(
    tx: &mut RequestTransaction,
    user: uuid::Uuid,
    choice: &str,
) -> Result<Value, ApiError> {
    let raw: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT profile FROM persona_preferences WHERE user_id=$1")
            .bind(user)
            .fetch_optional(tx.connection())
            .await?;
    let mut persona = chosen(&raw.map_or(json!({}), |raw| raw.0), choice);
    if crate::english::chosen(tx).await? {
        persona["language"] = json!("en");
    }
    Ok(persona)
}
