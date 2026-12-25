//! The directory of known services (`server/service_directory.json`): what a person needs to connect one. All
//! that is special about a service is an entry there; the connection and its sign-in are the usual ones.
use crate::{
    access::{Database, Device, Scope},
    api::{ApiError, invalid},
    mcp_oauth_protocol as protocol, service_config,
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;

/// Every entry with its guide's steps, the targets the server may not reach yet and the caller's own
/// connection to it whose sign-in was never finished. Only one that was saved as the guide saves it counts:
/// the entry's address and rights, without the all-tools switch.
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let file: Value = serde_json::from_str(include_str!("../../server/service_directory.json"))
        .expect("service directory");
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("services"))
        .await?;
    let may_allow = tx.session.admin && tx.session.device == Device::Browser;
    let allowed = service_config::allowed(&mut tx).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'user_id',user_id,'data_owner',lumen_data_key(data_owner),'origin',origin,'revision',revision,'config_cipher',config_cipher) FROM service_access WHERE user_id=lumen_uid() AND NOT revoked ORDER BY created")
        .fetch_all(tx.connection())
        .await?;
    tx.commit().await?;
    let mut unfinished = Vec::new();
    for SqlJson(row) in &rows {
        let cfg = service_config::config(row)?;
        if cfg["kind"] == "remote_mcp"
            && cfg["oauth"] == true
            && cfg["enabled"] == true
            && cfg["allow_tools"] != true
            && cfg["oauth_data"]["tokens"]
                .as_object()
                .is_none_or(|tokens| tokens.is_empty())
        {
            unfinished.push((cfg["url"].clone(), cfg["scopes"].clone(), row["id"].clone()));
        }
    }
    let mut entries = Vec::new();
    for entry in file["entries"].as_array().ok_or_else(invalid)? {
        let mut entry = entry.clone();
        let guide = entry
            .as_object_mut()
            .and_then(|fields| fields.remove("guide"))
            .map_or(Value::Null, |name| {
                file["guides"][name.as_str().unwrap_or("")].clone()
            });
        let url = entry["url"].as_str().ok_or_else(invalid)?;
        let mut targets = vec![protocol::origin(url)?];
        for listed in [&entry["targets"], &guide["targets"]] {
            targets.extend(
                listed
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(|target| target.as_str().map(str::to_owned)),
            );
        }
        targets.retain(|target| !allowed.contains(target));
        let found = unfinished
            .iter()
            .find(|(saved, scopes, _)| saved == url && *scopes == entry["scopes"]);
        entry["unfinished"] = found.map_or(Value::Null, |(_, _, id)| id.clone());
        entry["missing"] = json!(targets);
        entry["steps"] = guide["steps"].clone();
        entry["https"] = json!(guide["https"] == true);
        entries.push(entry);
    }
    Ok(Json(json!({
        "redirect": crate::mcp_oauth::redirect_uri(&db),
        "may_allow": may_allow,
        "entries": entries,
    })))
}
