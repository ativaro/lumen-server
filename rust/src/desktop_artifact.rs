//! One-file requests only; opening still requires the target desktop's local confirmation.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::http::{HeaderMap, Method, StatusCode};
use axum::{
    Json,
    extract::{Path, Request, State},
};
use serde::Deserialize;
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct File {
    pub file_id: Uuid,
}
fn denied() -> ApiError {
    ApiError(
        StatusCode::FORBIDDEN,
        "Gerät oder Dateibereich ist nicht freigegeben.",
    )
}
fn authority(error: crate::access::Error) -> ApiError {
    match error {
        crate::access::Error::Login | crate::access::Error::RevokedDeviceToken => denied(),
        other => other.into(),
    }
}
pub(crate) fn preview(file: &Value) -> Result<(), ApiError> {
    if !matches!(
        file["mime"].as_str(),
        Some(
            "text/plain"
                | "text/markdown"
                | "application/pdf"
                | "image/png"
                | "image/jpeg"
                | "image/webp"
                | "image/gif"
        )
    ) || file["size"]
        .as_i64()
        .is_none_or(|v| !(0..=64 * 1024 * 1024).contains(&v))
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Dieser Dateityp ist für die Desktop-Vorschau nicht freigegeben.",
        ));
    }
    Ok(())
}
async fn create(
    db: &Database,
    mut tx: RequestTransaction,
    target: Uuid,
    file: Uuid,
    browser_headers: Option<&HeaderMap>,
) -> Result<Value, ApiError> {
    let initial: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(f) FROM files f WHERE id=$1 AND NOT trashed")
            .bind(file)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Datei nicht gefunden."))?;
    preview(&initial.0)?;
    let owner = crate::photo_publish::owner(&initial.0)?;
    if owner.0 != tx.session.id || owner.1.is_some() {
        return Err(denied());
    }
    let actor = tx.session.id;
    if browser_headers.is_some() {
        // Do not hold a browser session while waiting for the target device.
        tx.commit().await?;
        tx = db.mcp_actor(actor).await?;
    }
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let current:Option<Uuid>=sqlx::query_scalar("SELECT id FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked AND ARRAY['desktop','artifacts']::text[] <@ capabilities FOR UPDATE")
        .bind(target).bind(actor).fetch_optional(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if current.is_none() {
        return Err(denied());
    }
    if let Some(headers) = browser_headers {
        tx = db.refresh_browser(tx, headers).await.map_err(authority)?;
        crate::file_read::authorize(&mut tx, file, false).await?;
    }

    let binding = crate::file_read::binding(&mut tx, file).await?;
    let (actual, _) = crate::file_read::file(&mut tx, file, binding, db.origin()).await?;
    preview(&actual)?;
    if actual["trashed"] != false || crate::photo_publish::owner(&actual)? != owner {
        return Err(denied());
    }
    sqlx::query("SELECT id FROM files WHERE id=$1 FOR SHARE")
        .bind(file)
        .execute(tx.connection())
        .await?;
    // The target device lock serializes this existing queue limit and the insert.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let count:i64=sqlx::query_scalar("SELECT count(*) FROM desktop_actions WHERE device_id=$1 AND user_id=$2 AND state='pending' AND expires>now()")
        .bind(target).bind(actor).fetch_one(tx.connection()).await?;
    if count >= 5 {
        return Err(ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Dieses Gerät hat bereits fünf offene Anfragen.",
        ));
    }
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO desktop_actions(id,user_id,device_id,file_id) VALUES($1,$2,$3,$4) RETURNING to_jsonb(desktop_actions)")
        .bind(Uuid::new_v4()).bind(actor).bind(target).bind(file).fetch_one(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    crate::file_read::file(&mut tx, file, binding, db.origin()).await?;
    if let Some(headers) = browser_headers {
        tx = db.refresh_browser(tx, headers).await.map_err(authority)?;
    }
    tx.commit().await?;
    Ok(row.0)
}
pub(crate) async fn paired(
    db: &Database,
    caller: crate::access::McpIdentity,
    value: Value,
) -> Result<Value, ApiError> {
    let args: File = serde_json::from_value(value).map_err(|_| invalid())?;
    let tx = caller
        .begin(db, Some("artifacts"))
        .await
        .map_err(authority)?;
    if !tx.session.capabilities.iter().any(|v| v == "desktop") {
        return Err(denied());
    }
    let Device::Paired(target) = tx.session.device else {
        return Err(denied());
    };
    create(db, tx, target, args.file_id, None).await
}
pub(crate) async fn send(
    State(db): State<Database>,
    Path(target): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 8192, Some(Scope::Profile), "artifacts").await?;
    let args: File = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = db.begin(&headers, &Method::POST, Scope::Profile).await?;
    crate::file_read::authorize(&mut tx, args.file_id, false).await?;
    Ok(Json(
        create(&db, tx, target, args.file_id, Some(&headers)).await?,
    ))
}
