//! Only an administrator's browser can ask for a sheet. Recovery has a
//! separate, mutually exclusive authority: the unused first-owner link.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    server_updates,
};
use axum::{
    Json,
    body::Bytes,
    extract::State,
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};

pub(crate) async fn request(data: Value) -> Result<Value, ApiError> {
    let status = matches!(
        data["action"].as_str().ok_or_else(invalid)?,
        "availability" | "status"
    );
    if server_updates::backup_service() {
        match server_updates::exchange(json!({"action":"backup","request":data})).await {
            Err(ApiError(StatusCode::SERVICE_UNAVAILABLE, _)) => {}
            result => return result,
        }
    }
    // A Docker installation has the update service: without an answer, the pages say that and not "not yet".
    if status && server_updates::local_installation() {
        Ok(json!({"available":false,"waiting":true}))
    } else if status {
        Ok(json!({"available":false}))
    } else {
        Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Der Dienst für die Serversicherung ist nicht erreichbar.",
        ))
    }
}

pub(crate) async fn endpoint(
    State(db): State<Database>,
    headers: HeaderMap,
    method: Method,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    crate::backups_admin::admin(&db, &headers, &method)
        .await?
        .commit()
        .await?;
    let data = if method == Method::GET {
        json!({"action":"status"})
    } else {
        let data: Value = serde_json::from_slice(&body).map_err(|_| invalid())?;
        if !matches!(
            data["action"].as_str(),
            Some(
                "check"
                    | "add"
                    | "sheet"
                    | "run"
                    | "policy"
                    | "remove"
                    | "confirm"
                    | "credentials"
                    | "inspect"
                    | "reconnect"
            )
        ) {
            return Err(invalid());
        }
        data
    };
    Ok(Json(request(data).await?))
}
