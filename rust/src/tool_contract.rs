//! One builtin tool contract is shared with the remaining domain handlers.
use crate::api::ApiError;
use axum::http::StatusCode;
use serde_json::Value;
use std::sync::LazyLock;

static CONTRACTS: LazyLock<Value> = LazyLock::new(|| {
    let mut contracts: Value =
        serde_json::from_str(include_str!("../../server/tool_contract.json"))
            .expect("packaged tool contracts");
    // The apps `lumen_app_diagnose` knows are those of the shared description of Lumen.
    let apps: Vec<&Value> = crate::about::ABOUT["apps"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|app| app["diagnose"].is_object())
        .map(|app| &app["id"])
        .collect();
    contracts["tools"]["lumen_app_diagnose"]["inputSchema"]["properties"]["app"]["enum"] =
        serde_json::json!(apps);
    contracts
});

pub(crate) fn get(name: &str) -> Result<&'static Value, ApiError> {
    CONTRACTS["tools"].get(name).ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Ein verwendetes Werkzeug ist nicht mehr verfügbar.",
    ))
}

/// A tool whose call changes nothing and reaches no other service: it neither writes nor is
/// external. Calling it again is harmless, so an interrupted call of it ends nothing
/// (`tool_dispatch`, `taskexec_resume`). `external` is part of it: `lumen_infrastructure_run` and
/// `lumen_house_read` write nothing in Lumen, but they act on a system outside, and stay locked.
/// A name the contract does not know is not read-only.
pub(crate) fn read_only(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["writes"] != true && spec["external"] != true)
}

// assistant-tools: the complete builtin catalogue for native listings.
pub(crate) fn all() -> &'static serde_json::Map<String, Value> {
    CONTRACTS["tools"]
        .as_object()
        .expect("packaged tool contracts")
}

/// What a project conversation may reach on the public web, from its stored context: `research`,
/// `links` (only its own web links) or nothing.
pub(crate) fn project_web(metadata: &Value) -> &'static str {
    if metadata["purpose"] == "research" {
        "research"
    } else if metadata["web_links"]
        .as_array()
        .is_some_and(|v| !v.is_empty())
    {
        "links"
    } else {
        ""
    }
}

/// Whether a project conversation with this reach on the public web (`project_web`) is offered the
/// tool: a search only in a research task, reading also for its own web links. Any other tool is
/// no question of the web. The person saved the project's context; it is a right, not a kind of run.
pub(crate) fn project_allows_web(name: &str, web: &str) -> bool {
    match name {
        "lumen_web_search" => web == "research",
        "lumen_web_read" => matches!(web, "research" | "links"),
        _ => true,
    }
}

/// Whether the tool answers only from what its own conversation grants and carries nothing of the
/// person's own: the only kind of tool a conversation that others read (a project conversation)
/// is offered or answered by. What it may reach on the public web is decided by the tool itself.
pub(crate) fn shared(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["shared"] == true)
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
    fn a_tool_is_read_only_when_it_neither_writes_nor_reaches_outside() {
        for name in [
            "lumen_wait",
            "lumen_notes_search",
            "lumen_conversation_read",
            "lumen_web_search",
        ] {
            assert!(super::read_only(name), "{name}");
        }
        // Writes, or acts on another system, or is not a tool of the contract: locked.
        for name in [
            "lumen_notes_create",
            "lumen_notification_send",
            "lumen_browser_call",
            "lumen_infrastructure_run",
            "lumen_house_read",
            "lumen_service_read",
            "lumen_service_propose",
            "lumen_nothing",
        ] {
            assert!(!super::read_only(name), "{name}");
        }
        // A tool that does not say whether it writes or is external would count as read-only.
        for (name, spec) in super::all() {
            assert!(
                spec["writes"].is_boolean() && spec["external"].is_boolean(),
                "{name}"
            );
        }
    }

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

    #[test]
    fn a_project_conversation_reaches_the_web_only_as_far_as_its_context_says() {
        use serde_json::json;
        let links = super::project_web(&json!({"web_links":[{"url":"https://example.org/"}]}));
        let none = super::project_web(&json!({"web_links":[]}));
        let research = super::project_web(&json!({"purpose":"research"}));
        assert_eq!((none, links, research), ("", "links", "research"));
        for (web, read, search) in [
            (none, false, false),
            (links, true, false),
            (research, true, true),
        ] {
            assert_eq!(super::project_allows_web("lumen_web_read", web), read);
            assert_eq!(super::project_allows_web("lumen_web_search", web), search);
            assert!(super::project_allows_web("lumen_project_read", web));
        }
    }

    #[test]
    fn only_tools_that_carry_nothing_private_are_shared() {
        for name in [
            "lumen_conversation_read",
            "lumen_project_read",
            "lumen_project_source_read",
            "lumen_wait",
            "lumen_web_read",
            "lumen_web_search",
        ] {
            assert!(super::shared(name), "{name}");
        }
        for name in [
            "lumen_notes_search",
            "lumen_inbox_search",
            "lumen_routines_list",
            "lumen_memory_list",
            "lumen_tasks_list",
            "lumen_weather_places",
            "lumen_nothing",
        ] {
            assert!(!super::shared(name), "{name}");
        }
    }
}
