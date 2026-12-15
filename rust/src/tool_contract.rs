//! One builtin tool contract is shared with the remaining domain handlers.
use crate::api::ApiError;
use axum::http::StatusCode;
use serde_json::{Map, Value};
use std::sync::LazyLock;

struct Contracts {
    runs: Map<String, Value>,
    devices: Map<String, Value>,
}

static CONTRACTS: LazyLock<Contracts> = LazyLock::new(|| {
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
    let entries = contracts["tools"].take();
    let Value::Object(entries) = entries else {
        panic!("packaged tool contracts")
    };
    let (devices, runs) = entries
        .into_iter()
        .partition(|(_, spec)| spec["device_only"] == true);
    Contracts { runs, devices }
});

pub(crate) fn get(name: &str) -> Result<&'static Value, ApiError> {
    CONTRACTS.runs.get(name).ok_or(ApiError(
        StatusCode::FORBIDDEN,
        "Ein verwendetes Werkzeug ist nicht mehr verfügbar.",
    ))
}

/// Whether a call of the tool is foreign by what it delivered, not by its name (`reads_foreign: "content"`): the tool says
/// on its answer, or on every row of it, whether that holds content that is not the person's (`holds_foreign`), and the
/// receipt keeps it (`delivered_foreign`). A tool with `true` is foreign whatever it answers, one with `false` never.
pub(crate) fn content(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["reads_foreign"] == "content")
}

/// A tool whose call changes nothing and reaches no other service: it neither writes nor is
/// external. Calling it again is harmless, so an interrupted call of it ends nothing
/// (`tool_dispatch`, `taskexec_resume`). `external` is part of it: `lumen_infrastructure_run` and
/// `lumen_house_read` write nothing in Lumen, but they act on a system outside, and stay locked.
/// A name the contract does not know is not read-only.
pub(crate) fn read_only(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["writes"] == false && spec["external"] == false)
}

/// The device endpoint shares run contracts and has additional operations of its own.
/// Unknown names and incomplete policies never acquire a read grant.
pub(crate) fn for_call(name: &str, in_run: bool) -> Result<&'static Value, ApiError> {
    let spec = if in_run {
        get(name)?
    } else {
        CONTRACTS
            .devices
            .get(name)
            .map(Ok)
            .unwrap_or_else(|| get(name))?
    };
    if !classified(spec) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Das Werkzeug hat keine gültige Rechtebeschreibung.",
        ));
    }
    Ok(spec)
}

/// Receipt reads inherit the actual sources, including a receipt of a receipt.
/// A local target has no paired computer. A malformed reference never downgrades one.
pub(crate) fn computers(
    name: &str,
    arguments: &Value,
    result: &Value,
) -> Result<Vec<uuid::Uuid>, ApiError> {
    let invalid = || {
        ApiError(
            StatusCode::FORBIDDEN,
            "Die Herkunft des Ergebnisses ist unklar.",
        )
    };
    let mut devices: Vec<uuid::Uuid> = match result.get("_confirm_computers") {
        Some(ids) => serde_json::from_value(ids.clone()).map_err(|_| invalid())?,
        None => Vec::new(),
    };
    if let Some(paths) = CONTRACTS
        .runs
        .get(name)
        .and_then(|s| s.get("confirm_computers"))
    {
        for path in paths.as_array().ok_or_else(invalid)? {
            let Some(target) = arguments.pointer(path.as_str().ok_or_else(invalid)?) else {
                continue;
            };
            let id = target.as_str().ok_or_else(invalid)?;
            if !id.is_empty() {
                devices.push(id.parse().map_err(|_| invalid())?);
            }
        }
    }
    devices.sort_unstable();
    devices.dedup();
    Ok(devices)
}

fn classified(spec: &Value) -> bool {
    match spec["writes"].as_bool() {
        Some(false) => spec.get("effect").is_none(),
        Some(true) => {
            matches!(
                spec["effect"].as_str(),
                Some("changes" | "proposes" | "records" | "steps" | "sets_up")
            ) && spec.get("area").is_some_and(|area| {
                area.is_null()
                    || area
                        .as_str()
                        .is_some_and(|area| crate::acts::AREAS.contains(&area))
            })
        }
        None => false,
    }
}

// assistant-tools: the complete builtin catalogue for native listings.
pub(crate) fn all() -> &'static serde_json::Map<String, Value> {
    &CONTRACTS.runs
}

/// The names a run's receipts can have today. A stored call under another name (and not of a remote service,
/// `_remote_mcp`) is of a tool removed since; whoever judges receipts by their tool takes it the strict way.
pub(crate) fn names() -> Vec<&'static str> {
    all().keys().map(String::as_str).collect()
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

/// Whether the tool works on a chat and, where a question stands in one, on that chat alone
/// (`project_chat::Readers`).
pub(crate) fn chat(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["chat"] == true)
}

/// Whether only the run that has the person's request may use the tool, never a subtask it handed work to
/// (`subtask`). A subtask reads and thinks; its run acts. A subtask is never watched, so a tool that changes the
/// person's data directly is not offered to it anyway (`acts::offered`: `effect` is `changes`). What this property
/// keeps from it is what still has an effect in a run nobody watches: a step (`lumen_act`), a proposal, a draft or a
/// plan for the person, a record or a set-up, a reminder or a notice, memory, a wake, and everything that starts
/// another run, an order or a job (`lumen_code_start`, `lumen_media_*`, `lumen_desktop_*`, `lumen_subtask`). A
/// property of the tool, every tool states it, and this is the one place that reads it.
pub(crate) fn parent_only(name: &str) -> bool {
    get(name).is_ok_and(restricted_to_parent)
}

fn restricted_to_parent(spec: &Value) -> bool {
    spec["parent_only"] == true
}

/// Whether a run that may use the tool lists it with its whole definition (`direct`), or only by name behind
/// `lumen_tool_call` (`tool_lazy`). A property of the tool, every tool states it, the same for every run; this is the
/// one place that reads it. A tool stays direct where fixed texts or skills tell the model to call it by name, and
/// where a run has no other tool.
pub(crate) fn direct(spec: &Value) -> bool {
    spec["direct"] == true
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
    // `lumen_conversation_read` reads on a result the one limit cut (`answer`): without it that hint leads nowhere. What
    // a Code turn that only plans reads of its project (`needs: code`: no other run has them) is named here as well.
    let read = matches!(
        name,
        "lumen_notes_search"
            | "lumen_notes_read"
            | "lumen_tool_read"
            | "lumen_wait"
            | "lumen_conversation_read"
            | "lumen_code_material_read"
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
            "lumen_infrastructure_run",
            "lumen_house_read",
            "lumen_service_read",
            "lumen_service_propose",
            "lumen_nothing",
        ] {
            assert!(!super::read_only(name), "{name}");
        }
        // Every run contract explicitly classifies writes and external access.
        for (name, spec) in super::all() {
            assert!(
                spec["writes"].is_boolean() && spec["external"].is_boolean(),
                "{name}"
            );
        }
    }

    #[test]
    fn every_tool_states_whether_it_is_listed_with_its_definition() {
        // One property of the tool, read in one place; a tool a skill or a fixed text names stays direct.
        let mut direct = 0;
        for (name, spec) in super::all() {
            assert!(spec["direct"].is_boolean(), "{name}");
            direct += usize::from(super::direct(spec));
        }
        assert!((20..=40).contains(&direct), "{direct}");
        for name in [
            "lumen_wait",
            "lumen_wake",
            "lumen_subtask",
            "lumen_notes_search",
            "lumen_computer_run",
            "lumen_output_submit",
            "lumen_code_git",
            "lumen_vault_mcp_propose",
        ] {
            assert!(super::direct(&super::all()[name]), "{name}");
        }
        for name in ["lumen_notes_create", "lumen_inbox_draft", "lumen_act"] {
            assert!(!super::direct(&super::all()[name]), "{name}");
        }
    }

    #[test]
    fn incomplete_or_unknown_effects_are_denied() {
        use serde_json::json;
        for spec in [
            json!({}),
            json!({"writes":true}),
            json!({"writes":false,"effect":"changes"}),
            json!({"writes":true,"effect":"new","area":"files"}),
            json!({"writes":true,"effect":"proposes","area":"unknown"}),
        ] {
            assert!(!super::classified(&spec));
        }
        for spec in super::all()
            .values()
            .chain(super::CONTRACTS.devices.values())
        {
            assert!(super::classified(spec));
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
                super::permits_policy(mode, "lumen_computer_run"),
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
    fn a_turn_that_only_plans_reads_its_project_and_nothing_else_of_it() {
        // The tools of a Code project exist in its turn (`needs: code`); planning is the policy „nur lesen“.
        let mut project: Vec<&str> = super::all()
            .iter()
            .filter(|(_, spec)| spec["needs"] == "code")
            .map(|(name, _)| name.as_str())
            .collect();
        project.sort_unstable();
        assert_eq!(
            project,
            [
                "lumen_code_git",
                "lumen_code_material_read",
                "lumen_code_ports",
                "lumen_code_result",
            ]
        );
        // A cut result can be read on under the policy too.
        assert_eq!(
            super::permits_policy("read", "lumen_conversation_read").ok(),
            Some(true)
        );
        for name in project {
            assert_eq!(
                super::permits_policy("read", name).ok(),
                Some(name == "lumen_code_material_read"),
                "{name}"
            );
        }
    }

    #[test]
    fn a_project_tool_that_works_on_the_execution_target_is_external_and_repeats_freely() {
        // A command or a Git call on the target is no write inside Lumen: the same call may be made again
        // (`git inspect` after a change) and is not carried over a continuation as written.
        for name in ["lumen_code_git", "lumen_computer_run"] {
            let spec = &super::all()[name];
            assert!(spec["writes"] == true && spec["external"] == true, "{name}");
        }
        // A port granted to the project is a change of the project in Lumen: written once for the same arguments.
        assert_eq!(super::all()["lumen_code_ports"]["external"], false);
    }

    #[test]
    fn two_tools_wait_for_the_code_turn_to_continue_in_its_own_session() {
        // Interim until B3 of the Code turn: only B3 may empty this list (`tests/test_one_run_path.py`).
        let mut resumable: Vec<&str> = super::all()
            .iter()
            .filter(|(_, spec)| spec["needs"] == "resumable")
            .map(|(name, _)| name.as_str())
            .collect();
        resumable.sort_unstable();
        assert_eq!(resumable, ["lumen_subtask", "lumen_wake"]);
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
                assert_eq!(
                    super::parent_only(name),
                    spec["needs"] == "output",
                    "{name}"
                );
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
                "lumen_bookmarks_save",
                "lumen_calendar_propose",
                "lumen_chat_write",
                "lumen_code_activation",
                "lumen_code_control",
                "lumen_code_prepare",
                "lumen_code_start",
                "lumen_computer_run",
                "lumen_computer_stop",
                "lumen_desktop_wake",
                "lumen_files_transfer",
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
                "lumen_output_submit",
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
    fn device_contracts_are_never_available_to_runs_and_unknowns_are_denied() {
        for name in super::CONTRACTS.devices.keys() {
            assert!(super::for_call(name, false).is_ok(), "{name}");
            assert!(super::for_call(name, true).is_err(), "{name}");
            assert!(!super::all().contains_key(name), "{name}");
        }
        for in_run in [true, false] {
            assert!(super::for_call("lumen_unclassified_example", in_run).is_err());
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

#[test]
fn confirmation_follows_the_target_and_survives_paging() {
    use serde_json::json;
    let device = uuid::Uuid::new_v4();
    for name in [
        "lumen_computer_run",
        "lumen_computer_status",
        "lumen_computer_stop",
    ] {
        assert!(
            computers(name, &json!({"computer":""}), &Value::Null)
                .map_err(|e| e.1)
                .unwrap()
                .is_empty()
        );
        assert_eq!(
            computers(name, &json!({"computer":device}), &Value::Null)
                .map_err(|e| e.1)
                .unwrap(),
            vec![device]
        );
        assert!(computers(name, &json!({"computer":"unknown"}), &Value::Null).is_err());
    }
    let end = json!({"computer":device,"place":"computer"});
    assert_eq!(
        computers(
            "lumen_files_transfer",
            &json!({"from":end,"to":end}),
            &Value::Null
        )
        .map_err(|e| e.1)
        .unwrap(),
        vec![device]
    );
    assert_eq!(
        computers(
            "lumen_conversation_read",
            &Value::Null,
            &json!({"_confirm_computers":[device]})
        )
        .map_err(|e| e.1)
        .unwrap(),
        vec![device]
    );
}
