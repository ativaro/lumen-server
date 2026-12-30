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
    if !server_updates::local_installation()
        && matches!(
            data["action"].as_str(),
            Some("availability" | "list" | "details" | "restore")
        )
    {
        return if status {
            Ok(json!({"available":false}))
        } else {
            Err(invalid())
        };
    }
    if server_updates::backup_service() {
        match server_updates::exchange(json!({"action":"backup","request":data})).await {
            Err(ApiError(StatusCode::SERVICE_UNAVAILABLE, _)) => {}
            result => return result,
        }
    }
    // The Docker package includes the service. A configured cluster service may also be temporarily silent.
    if status && server_updates::local_installation() {
        Ok(json!({"available":false,"waiting":true}))
    } else if status && server_updates::has_service() {
        Ok(json!({"available":false,"waiting":true,"cluster":true}))
    } else if status {
        Ok(json!({"available":false}))
    } else {
        Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Der Dienst für die Serversicherung ist nicht erreichbar.",
        ))
    }
}

pub async fn endpoint(
    State(db): State<Database>,
    headers: HeaderMap,
    method: Method,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let proof = crate::backups_admin::admin(&db, &headers, &method).await?;
    let mut tx = db.storage_admin(proof).await?;
    // The page offers to save storage locations only where there are some. A held one lies on this server.
    let storage_locations: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM storage_targets WHERE kind IN ('s3','filesystem') AND config_cipher NOT LIKE 'held:%')")
        .fetch_one(&mut *tx)
        .await?;
    tx.commit().await?;
    let data = if method == Method::GET {
        json!({"action":"status"})
    } else {
        let data: Value = serde_json::from_slice(&body).map_err(|_| invalid())?;
        if !matches!(
            data["action"].as_str(),
            Some(
                "check"
                    | "host_key"
                    | "add"
                    | "sheet"
                    | "run"
                    | "cancel"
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
    let mut answer = request(data).await?;
    // Only an update service that knows the switch names this; an older one would refuse it.
    if let Some(known) = answer.get_mut("storage_locations") {
        *known = json!(storage_locations);
    }
    Ok(Json(answer))
}
