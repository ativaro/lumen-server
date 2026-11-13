//! Public connection metadata follows the same native grant owner as the transport.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mcp_grants, service_config,
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("services"))
        .await?;
    let result = values(&db, &mut tx).await?;
    tx.commit().await?;
    Ok(Json(json!(result)))
}

/// Public metadata of the caller's remote MCP connections, without any live grant.
pub(crate) async fn metadata(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'user_id',user_id,'data_owner',lumen_data_key(data_owner),'title',title,'origin',origin,'revision',revision,'config_cipher',config_cipher) FROM service_access WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created LIMIT 51").fetch_all(tx.connection()).await?;
    if rows.len() > 50 {
        return Err(ApiError(
            axum::http::StatusCode::CONFLICT,
            "Zu viele Dienstzugänge. Bitte die gespeicherten Verbindungen prüfen.",
        ));
    }
    let allowed = service_config::allowed(tx).await?;
    let mut values = Vec::new();
    for SqlJson(row) in rows {
        let cfg = service_config::config(&row)?;
        if cfg["kind"] != "remote_mcp" {
            continue;
        }
        let vault = cfg["vault_ref"].is_object();
        let mut value = json!({"id":row["id"],"title":row["title"],"origin":row["origin"],"revision":row["revision"],
            "enabled":cfg["enabled"],"has_headers":cfg["headers"].as_object().is_some_and(|v|!v.is_empty()),
            "allow_tools":cfg["allow_tools"],"allow_plaintext":cfg["allow_plaintext"],
            "target_approval_required":!allowed.contains(row["origin"].as_str().ok_or_else(invalid)?),
            "credential_source":if vault{"vault"}else{"stored"},"grant_expires":null,
            "oauth":cfg["oauth"].as_bool().unwrap_or(false),
            "oauth_ready":cfg["oauth_data"]["tokens"].as_object().is_some_and(|v|!v.is_empty())});
        for key in ["project_ids", "code_ids", "routine_ids"] {
            value[key] = cfg.get(key).cloned().unwrap_or_else(|| json!([]));
        }
        values.push(value);
    }
    Ok(values)
}

pub(crate) async fn values(
    db: &Database,
    tx: &mut RequestTransaction,
) -> Result<Vec<Value>, ApiError> {
    let mut values = metadata(tx).await?;
    for value in &mut values {
        if value["credential_source"] != "vault" {
            continue;
        }
        let id = value["id"]
            .as_str()
            .ok_or_else(invalid)?
            .parse::<Uuid>()
            .map_err(|_| invalid())?;
        let revision = value["revision"].as_i64().ok_or_else(invalid)?;
        match mcp_grants::live(db, id, revision).await {
            Ok(grant) => value["grant_expires"] = json!(grant.expires),
            Err(error) if [401, 403, 404, 409].contains(&error.0.as_u16()) => {}
            Err(error) => return Err(error),
        }
    }
    Ok(values)
}
