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

/// What only a device's access has: tools the contract above does not know, because no run of a model
/// is offered them, with what `acts::offered` reads of a tool (`writes`, `effect`, `area`) in the contract's
/// own words. A tool of that access that is in neither writes nothing. A routine it prepares waits for
/// the person to release it; one it edits or releases changes what runs by itself; a household entry
/// is a change; a transcript, a script or a spoken text is a new file of hers; a proposal for a note or
/// a memory waits for her yes.
static DEVICE: LazyLock<Value> = LazyLock::new(|| {
    serde_json::json!({
        "lumen_server_routine_create": {"writes": true, "effect": "proposes", "area": "tasks"},
        "lumen_server_routine_edit": {"writes": true, "effect": "changes", "area": "tasks"},
        "lumen_server_routine_enable": {"writes": true, "effect": "changes", "area": "tasks"},
        "lumen_household_save": {"writes": true, "effect": "changes", "area": null},
        "lumen_paired_media_transcribe": {"writes": true, "effect": "changes", "area": "files"},
        "lumen_paired_media_script": {"writes": true, "effect": "changes", "area": "files"},
        "lumen_speak": {"writes": true, "effect": "changes", "area": "files"},
        "lumen_server_propose_change": {"writes": true, "effect": "proposes", "area": "notes"},
    })
});

/// What a device's access says of a tool of its own (`DEVICE`); `null` for one that writes nothing.
pub(crate) fn device(name: &str) -> &'static Value {
    &DEVICE[name]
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

/// Whether only the run that has the person's request may use the tool, never a subtask it handed work to
/// (`subtask`). A subtask reads and thinks; its run acts. A subtask is never watched, so a tool that changes the
/// person's data directly is not offered to it anyway (`acts::offered`: `effect` is `changes`). What this property
/// keeps from it is what still has an effect in a run nobody watches: a step (`lumen_act`), a proposal, a draft or a
/// plan for the person, a record or a set-up, a reminder or a notice, memory, a wake, and everything that starts
/// another run, an order or a job (`lumen_code_start`, `lumen_media_*`, `lumen_desktop_*`, `lumen_subtask`). A
/// property of the tool, every tool states it, and this is the one place that reads it.
pub(crate) fn parent_only(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["parent_only"] == true)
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
    fn every_tool_says_whether_a_subtask_may_use_it() {
        for (name, spec) in super::all() {
            assert!(spec["parent_only"].is_boolean(), "{name}");
        }
        // A subtask is never watched: a tool that changes the person's data directly (`effect` is `changes`) is not
        // offered to it by the one rule of every unwatched run (`acts::offered`), and nothing else that writes
        // stays free to it. The one exception of that rule, a note of the Infrastructure app, is parent-only too.
        for (name, spec) in super::all() {
            if spec["writes"] == true && !super::parent_only(name) {
                assert!(
                    spec["effect"] == "changes" && spec["records_in"].is_null(),
                    "{name}"
                );
            }
            if spec["writes"] != true {
                assert!(!super::parent_only(name), "{name}: a reading tool stays");
            }
        }
        let mut only: Vec<&str> = super::all()
            .keys()
            .map(String::as_str)
            .filter(|name| super::parent_only(name))
            .collect();
        only.sort_unstable();
        // What has an effect in an unwatched run, reaches the person or starts work of its own stays with the run
        // that has her request.
        assert_eq!(
            only,
            [
                "lumen_act",
                "lumen_calendar_propose",
                "lumen_code_activation",
                "lumen_code_control",
                "lumen_code_prepare",
                "lumen_code_start",
                "lumen_desktop_check",
                "lumen_desktop_diagnose",
                "lumen_desktop_wake",
                "lumen_inbox_calendar_edit",
                "lumen_inbox_calendar_propose",
                "lumen_inbox_draft",
                "lumen_inbox_rule_prepare",
                "lumen_infrastructure_desired",
                "lumen_infrastructure_incident",
                "lumen_infrastructure_inventory",
                "lumen_infrastructure_measure",
                "lumen_infrastructure_plan",
                "lumen_infrastructure_propose",
                "lumen_infrastructure_record",
                "lumen_infrastructure_wish",
                "lumen_media_script",
                "lumen_media_speak",
                "lumen_media_transcribe",
                "lumen_memory_forget",
                "lumen_memory_propose",
                "lumen_notes_create",
                "lumen_notes_propose_connections",
                "lumen_notes_propose_edit",
                "lumen_notification_remind",
                "lumen_notification_send",
                "lumen_notification_state",
                "lumen_project_task_action",
                "lumen_project_task_remind",
                "lumen_routine_prepare",
                "lumen_service_propose",
                "lumen_subtask",
                "lumen_vault_http_request",
                "lumen_vault_mcp_propose",
                "lumen_vault_request",
                "lumen_wake"
            ]
        );
        assert!(!super::parent_only("lumen_nothing") && !super::parent_only("lumen_notes_search"));
    }

    #[test]
    fn what_only_a_devices_access_has_is_no_tool_of_the_contract() {
        let device = super::DEVICE.as_object().unwrap();
        for (name, spec) in device {
            assert!(
                super::get(name).is_err(),
                "{name} is a tool of the contract"
            );
            assert_eq!(spec["writes"], true, "{name}");
            assert!(
                matches!(spec["effect"].as_str(), Some("changes" | "proposes")),
                "{name}"
            );
        }
        assert!(super::device("lumen_calendar_events").is_null());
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
