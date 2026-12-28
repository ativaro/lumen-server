//! Public connection metadata follows the same native grant owner as the transport.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mcp_grants, mcp_oauth_protocol as protocol, service_config,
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
    let mut result = values(&db, &mut tx).await?;
    let user = tx.session.id;
    tx.commit().await?;
    for value in &mut result {
        if let Some(program) = crate::mcp_desktop::Program::saved(user, &value["program"]) {
            // A computer removed from the account is not connected, however lately it asked.
            let hers = !value["program"]["device_name"].is_null();
            value["connected"] = json!(hers && program.connected());
        }
    }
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
    let rows: Vec<Value> = rows.into_iter().map(|row| row.0).collect();
    let computers = crate::mcp_desktop::desktops_of(tx, &rows).await?;
    let mut values = Vec::new();
    for row in rows {
        let cfg = match service_config::config(&row) {
            Ok(cfg) => cfg,
            // What it is stands inside what cannot be read: every such access is listed here, where the person
            // connects it again or removes it, and nothing of it is switched on.
            Err(error) if service_config::broken(&error) => {
                values.push(json!({"id":row["id"],"title":row["title"],"origin":row["origin"],
                    "revision":row["revision"],"broken":error.1,"enabled":false,"allow_tools":false,
                    "has_headers":false,"allow_plaintext":false,"target_approval_required":false,
                    "credential_source":"stored","grant_expires":null,"oauth":false,"oauth_ready":false,
                    "scopes":null,"project_ids":[],"code_ids":[],"routine_ids":[]}));
                continue;
            }
            Err(error) => return Err(error),
        };
        if !service_config::mcp(&cfg) {
            continue;
        }
        let program = crate::mcp_desktop::Program::of(tx.session.id, &cfg);
        let vault = cfg["vault_ref"].is_object();
        let mut value = json!({"id":row["id"],"title":row["title"],"origin":row["origin"],"revision":row["revision"],
            "enabled":cfg["enabled"],"has_headers":cfg["headers"].as_object().is_some_and(|v|!v.is_empty()),
            "allow_tools":cfg["allow_tools"],"allow_plaintext":cfg["allow_plaintext"],
            "target_approval_required":program.is_none()&&!allowed.contains(row["origin"].as_str().ok_or_else(invalid)?),
            "credential_source":if vault{"vault"}else{"stored"},"grant_expires":null,
            "oauth":cfg["oauth"].as_bool().unwrap_or(false),
            "oauth_ready":cfg["oauth_data"]["tokens"].as_object().is_some_and(|v|!v.is_empty()),
            "scopes":cfg["scopes"]});
        for key in ["project_ids", "code_ids", "routine_ids"] {
            value[key] = cfg.get(key).cloned().unwrap_or_else(|| json!([]));
        }
        if cfg["oauth_data"]["client"]["own"] == true {
            // Its owner can enter another one; the identifier and secret stay here.
            value["oauth_own"] = json!(true);
            // What she then chooses among, and what she chose.
            let data = &cfg["oauth_data"];
            let named = protocol::scopes(None, &data["resource"], &data["metadata"])
                .ok()
                .flatten();
            value["oauth_scopes"] = json!(protocol::offered(
                protocol::rights(&cfg["scopes"]).as_deref(),
                named.as_deref(),
            ));
            value["oauth_chosen"] = data["chosen"].clone();
        }
        if let Some(program) = program {
            value["program"] = cfg["program"].clone();
            // `null`: that computer is no longer connected to this account.
            value["program"]["device_name"] = json!(computers.get(&program.device));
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
    let main = Database::main_on(tx.connection(), db.origin()).await?;
    for value in &mut values {
        if value["oauth_own"] == true {
            value["oauth_redirect"] = json!(crate::mcp_oauth::redirect_uri(&main));
        }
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
