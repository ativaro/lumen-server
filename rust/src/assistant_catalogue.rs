//! The account's builtin tool catalogue outside any task; schemas come from the shared contract.
use crate::{
    access::{Database, Device, Scope},
    api::ApiError,
};
use axum::{
    Json,
    extract::State,
    http::{HeaderMap, Method, StatusCode},
};
use serde_json::{Value, json};

use crate::tool_contract::{TASK_BOUND, outside};

pub(crate) async fn catalogue(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    match tx.session.device {
        Device::Browser => {}
        Device::Mobile(_) => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
            ));
        }
        _ => {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
            ));
        }
    }
    let writable: bool = sqlx::query_scalar(
        "SELECT coalesce(lumen_data_role(ROW($1,NULL)::lumen_data_owner)<>'reader',false)",
    )
    .bind(tx.session.id)
    .fetch_one(tx.connection())
    .await?;
    if !writable {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist nicht freigegeben.",
        ));
    }
    let memory = crate::memory_preferences::load(&mut tx).await?["enabled"] == true;
    tx.commit().await?;
    Ok(Json(json!(rows(memory))))
}

/// The tools a paired device may discover: the account catalogue, narrowed to the device's
/// own capabilities.
pub(crate) fn device_rows(memory: bool, capabilities: &[String]) -> Vec<Value> {
    let contracts = crate::tool_contract::all();
    rows(memory)
        .into_iter()
        .filter(|row| {
            row["name"].as_str().is_some_and(|name| {
                contracts[name]["capability"]
                    .as_str()
                    .is_some_and(|needed| {
                        let grants = crate::tool_contract::grants(name, needed);
                        capabilities
                            .iter()
                            .any(|held| grants.contains(&held.as_str()))
                    })
            })
        })
        .collect()
}

fn rows(memory: bool) -> Vec<Value> {
    crate::tool_contract::all()
        .iter()
        .filter(|(name, spec)| {
            !outside(spec)
                && !TASK_BOUND.contains(&name.as_str())
                && (memory || !name.starts_with("lumen_memory_"))
        })
        .map(|(name, spec)| {
            json!({"name":name,"description":spec["description"],"inputSchema":spec["inputSchema"],"writes":spec["writes"]})
        })
        .collect()
}

#[cfg(test)]
mod tests {
    #[test]
    fn account_catalogue_omits_task_bound_and_disabled_memory_tools() {
        let all = super::rows(true);
        let names = all
            .iter()
            .map(|r| r["name"].as_str().unwrap())
            .collect::<Vec<_>>();
        assert_eq!(
            all.len(),
            crate::tool_contract::all()
                .values()
                .filter(|spec| !super::outside(spec))
                .count()
                - super::TASK_BOUND.len()
        );
        assert!(!names.contains(&"lumen_output_submit"));
        assert!(names.contains(&"lumen_memory_list") && names.contains(&"lumen_wait"));
        assert!(!names.contains(&"lumen_conversation_read") && !names.contains(&"lumen_code_git"));
        assert!(
            super::TASK_BOUND
                .iter()
                .all(|n| crate::tool_contract::all().contains_key(*n))
        );
        let without = super::rows(false);
        assert!(
            without
                .iter()
                .all(|r| !r["name"].as_str().unwrap().starts_with("lumen_memory_"))
        );
        assert_eq!(all[0].as_object().unwrap().len(), 4);
    }
}
