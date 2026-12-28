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

/// Every entry with its guide's steps, the targets the server may not reach yet, whether the caller already
/// has a connection to it, and one of theirs that was never finished. An entry that asks for something
/// (`address`, `key`) is found again by the connection's `entry`, any other by its address. Finished is a
/// sign-in with tokens, or a key that answered: the guide switches the tools on only then. The guide saves an
/// app's connection without the all-tools switch and any other with it (it is for tasks); only an unfinished
/// one saved that way, with the entry's address and rights, is taken up again.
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
    let mut saved = Vec::new();
    for SqlJson(row) in &rows {
        let cfg = match service_config::config(row) {
            Ok(cfg) => cfg,
            Err(error) if service_config::broken(&error) => continue,
            Err(error) => return Err(error),
        };
        if cfg["kind"] == "remote_mcp" && cfg["enabled"] == true {
            saved.push((row, cfg));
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
        // `{}` stands for the person's own address: its target is known only once the page has asked for it.
        let mut targets = if url.starts_with("{}") {
            vec![]
        } else {
            vec![protocol::origin(url)?]
        };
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
        let app = !entry["app"].is_null();
        let keyed = !entry["key"].is_null();
        let asks = keyed || !entry["address"].is_null();
        let own = saved.iter().filter(|(_, cfg)| {
            cfg["oauth"] == !keyed
                && if asks {
                    cfg["entry"] == entry["id"]
                } else {
                    cfg["url"] == url
                }
        });
        let finished = |cfg: &Value| {
            let tools = cfg["allow_tools"] == true;
            if keyed {
                return tools;
            }
            let signed = cfg["oauth_data"]["tokens"]
                .as_object()
                .is_some_and(|tokens| !tokens.is_empty());
            signed && (app || tools)
        };
        let connected = own.clone().any(|(_, cfg)| finished(cfg));
        let found = own.clone().find(|(_, cfg)| {
            !finished(cfg)
                && (asks || cfg["scopes"] == entry["scopes"] && (cfg["allow_tools"] == true) != app)
        });
        let unfinished = found.map_or(Value::Null, |(row, _)| row["id"].clone());
        // What the page needs to save over it; of the address it learns the origin, like every list.
        let stored = found.map_or(
            Value::Null,
            |(row, _)| json!({"id":row["id"],"revision":row["revision"],"origin":row["origin"]}),
        );
        if asks {
            entry["saved"] = stored;
        }
        entry["unfinished"] = unfinished;
        entry["connected"] = json!(connected);
        entry["missing"] = json!(targets);
        entry["notice"] = guide["notice"].clone();
        entry["steps"] = guide["steps"].clone();
        entry["token_auth"] = guide["token_auth"].clone();
        entry["https"] = json!(guide["https"] == true || entry["https"] == true);
        entries.push(entry);
    }
    Ok(Json(json!({
        "redirect": crate::mcp_oauth::redirect_uri(&db.main_address().await?),
        "may_allow": may_allow,
        "entries": entries,
    })))
}
