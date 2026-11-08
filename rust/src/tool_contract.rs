//! One builtin tool contract is shared with the remaining domain handlers.
use crate::api::ApiError;
use axum::http::StatusCode;
use serde_json::Value;
use std::sync::LazyLock;

static CONTRACTS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../server/tool_contract.json"))
        .expect("packaged tool contracts")
});

pub(crate) fn get(name: &str) -> Result<&'static Value, ApiError> {
    CONTRACTS["tools"].get(name).ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Ein verwendetes Werkzeug ist nicht mehr verfügbar.",
    ))
}

pub(crate) fn project(name: &str, research: bool) -> bool {
    CONTRACTS["project_tools"]
        .as_array()
        .is_some_and(|v| v.iter().any(|s| s == name))
        || research
            && CONTRACTS["project_research_tools"]
                .as_array()
                .is_some_and(|v| v.iter().any(|s| s == name))
}
