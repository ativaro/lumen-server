//! Human document reads authorize the stored kind before fetching any content.
use crate::{
    access::{Database, Device, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_read,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

fn area(kind: &str) -> Result<&'static str, ApiError> {
    match kind {
        "note" => Ok("notes"),
        "memory" => Ok("memory_sync"),
        "project" => Ok("projects"),
        _ => Err(invalid()),
    }
}

async fn context(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    identity: &str,
) -> Result<(Uuid, &'static str), ApiError> {
    // Profile authenticates this metadata lookup; the stored kind then decides actual app access.
    let mut tx = db.begin(headers, method, Scope::Profile).await?;
    let notes_only = match &tx.session.device {
        Device::Desktop { app, .. } if app == "notes" => true,
        Device::Desktop { .. } => return Err(crate::access::Error::Scope.into()),
        _ => false,
    };
    let id = Uuid::parse_str(identity).map_err(|_| {
        if matches!(
            tx.session.device,
            Device::Mobile(_) | Device::Desktop { .. }
        ) {
            ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden.")
        } else {
            invalid()
        }
    })?;
    let kind: Option<String> = sqlx::query_scalar(
        "SELECT kind FROM documents WHERE id=$1 AND NOT deleted AND (NOT $2 OR kind='note')",
    )
    .bind(id)
    .bind(notes_only)
    .fetch_optional(tx.connection())
    .await?;
    let kind = kind.ok_or(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."))?;
    let area = area(&kind)?;
    if tx.session.device != Device::Browser && !tx.session.capabilities.iter().any(|v| v == area) {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    Ok((id, area))
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    reject_retired_scope(&uri)?;
    let (id, area) = context(&db, &headers, &Method::GET, &identity).await?;
    let slot = crate::notes::work_slot().await?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM documents d WHERE id=$1 AND NOT deleted AND kind=$2")
        .bind(id).bind(match area {"notes"=>"note","memory_sync"=>"memory",_=>"project"}).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Eintrag nicht gefunden."))?;
    tx.commit().await?;
    let export = uri.path().ends_with("/export");
    let response = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        let mut row = file_read::public(row.0);
        if export {
            let label = if row["kind"] == "memory" {
                "Erinnerung-"
            } else {
                "Notiz-"
            };
            let name = format!("attachment; filename=\"Lumen-{label}{id}.md\"");
            Response::builder()
                .header("content-type", "text/markdown; charset=utf-8")
                .header("content-disposition", name)
                .header("content-security-policy", "default-src 'none'; sandbox")
                .body(axum::body::Body::from(format!(
                    "# {}\n\n{}\n",
                    row["title"].as_str().unwrap_or(""),
                    row["body"].as_str().unwrap_or("")
                )))
                .expect("validated UUID and constant headers")
        } else {
            if row["kind"] == "note" {
                row["tags"] = json!(crate::note_tags::tags(row["body"].as_str().unwrap_or("")));
            }
            Json(row).into_response()
        }
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Eintrag konnte nicht verarbeitet werden.",
        )
    })?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let visible: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND NOT deleted)")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if !visible {
        return Err(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."));
    }
    tx.commit().await?;
    Ok(response)
}
