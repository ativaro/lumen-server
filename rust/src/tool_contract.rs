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

// assistant-tools: the complete builtin catalogue for native listings.
pub(crate) fn all() -> &'static serde_json::Map<String, Value> {
    CONTRACTS["tools"]
        .as_object()
        .expect("packaged tool contracts")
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

pub(crate) fn permits_policy(policy: &str, name: &str) -> Result<bool, ApiError> {
    if policy.is_empty() {
        return Ok(true);
    }
    let spec = get(name)?;
    let local = matches!(
        spec["capability"].as_str(),
        Some("inbox" | "projects" | "drive" | "artifacts")
    );
    let read = matches!(
        name,
        "lumen_notes_search" | "lumen_notes_read" | "lumen_tool_read" | "lumen_wait"
    );
    Ok(matches!(policy, "read" | "inbox_tasks")
        && (spec["writes"] == false && (local || read)
            || policy == "inbox_tasks" && name == "lumen_inbox_task_create"))
}

#[cfg(test)]
mod policy_tests {
    #[test]
    fn task_policy_allows_only_its_saved_actions() {
        for mode in ["read", "inbox_tasks"] {
            assert!(matches!(
                super::permits_policy(mode, "lumen_inbox_tasks"),
                Ok(true)
            ));
            assert!(matches!(
                super::permits_policy(mode, "lumen_inbox_draft"),
                Ok(false)
            ));
            assert!(matches!(
                super::permits_policy(mode, "lumen_web_read"),
                Ok(false)
            ));
            assert_eq!(
                super::permits_policy(mode, "lumen_inbox_task_create").ok(),
                Some(mode == "inbox_tasks")
            );
        }
        assert!(matches!(
            super::permits_policy("unknown", "lumen_inbox_tasks"),
            Ok(false)
        ));
    }
}
