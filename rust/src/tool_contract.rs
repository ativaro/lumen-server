//! One builtin tool contract is shared with the remaining domain handlers.
use crate::api::ApiError;
use axum::http::StatusCode;
use serde_json::{Map, Value};
use std::sync::LazyLock;

/// Tools that need a stored task, conversation or project chat are never offered here, nor those that need the turn of a
/// Code project or the submission of an output (`needs: code` and `needs: output` in the contract: `outside`).
pub const TASK_BOUND: [&str; 26] = [
    "lumen_chat_write",
    "lumen_conversation_read",
    "lumen_wake",
    "lumen_subtask",
    "lumen_computer_run",
    "lumen_files_transfer",
    "lumen_drive_update",
    "lumen_computer_status",
    "lumen_computer_stop",
    "lumen_computer_hand_over",
    "lumen_house_read",
    "lumen_house_call",
    "lumen_service_read",
    "lumen_service_propose",
    "lumen_infrastructure_record",
    "lumen_infrastructure_run",
    "lumen_infrastructure_propose",
    "lumen_infrastructure_inventory",
    "lumen_infrastructure_measure",
    "lumen_infrastructure_incident",
    "lumen_infrastructure_desired",
    "lumen_infrastructure_wish",
    "lumen_project_source_read",
    "lumen_project_source_describe",
    "lumen_vault_mcp_propose",
    "lumen_vault_mcp_status",
];

/// Whether the contract names a need that only a task can have.
pub fn outside(spec: &Value) -> bool {
    matches!(spec["needs"].as_str(), Some("output" | "code"))
}

/// Reads outside a run have no task-bound grants. No connection, command, model or paired device.
pub(crate) fn local_read(name: &str, arguments: &Value) -> bool {
    let Ok(spec) = crate::tool_contract::for_call(name, true) else {
        return false;
    };
    !outside(spec)
        && !TASK_BOUND.contains(&name)
        && crate::tool_contract::read_only(name)
        && spec["carries_out"] == false
        && spec["from_web"] == false
        && spec["network"].is_null()
        && match &spec["uses_model"] {
            Value::Null => true,
            Value::String(field) if field == "photo_search" => {
                crate::drive::photo_query(arguments).is_none()
            }
            Value::String(field) if field == "query" => {
                arguments[field].is_null() || arguments[field].as_str() == Some("")
            }
            _ => false,
        }
        && crate::document_tool::computer_path(name, arguments).is_none()
}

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

/// The device grants of which any one gives a paired computer the tool: `capability`, and `or_capability` where the
/// contract names a second (one file search for Drive and for the result files). `capability` twice otherwise.
pub fn grants(name: &str, capability: &'static str) -> [&'static str; 2] {
    let other = get(name)
        .ok()
        .and_then(|spec| spec["or_capability"].as_str());
    [capability, other.unwrap_or(capability)]
}

/// Whether a call of the tool is foreign by what it delivered, not by its name (`reads_foreign: "content"`): the tool says
/// on its answer, or on every row of it, whether that holds content that is not the person's (`holds_foreign`), and the
/// receipt keeps it (`delivered_foreign`). A tool with `true` is foreign whatever it answers, one with `false` never.
pub(crate) fn content(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["reads_foreign"] == "content")
}

/// A tool whose call changes nothing and reaches no other service: it neither writes nor is
/// external. Calling it again is harmless, so it is never unclear (`tool_dispatch`, `taskexec_resume`).
/// `external` is part of it: `lumen_infrastructure_run` and `lumen_house_read` write nothing in
/// Lumen, but they act on a system outside. A name the contract does not know is not read-only.
pub(crate) fn read_only(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["writes"] == false && spec["external"] == false)
}

/// A tool that writes nothing, also one that asks a system outside.
pub(crate) fn reads(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["writes"] == false)
}

/// A tool of which one more call does nothing twice: it writes nothing, or its contract says so (`repeatable`). No call
/// of it is refused for an earlier one, and none is unclear after a restart.
pub(crate) fn repeatable(name: &str) -> bool {
    reads(name) || get(name).is_ok_and(|spec| spec["repeatable"] == true)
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
    // A result that names its computers names all of them: a read-back page those of what it shows, Lumen's own
    // words about a call none.
    let named = result.get("_confirm_computers");
    let mut devices: Vec<uuid::Uuid> = match named {
        Some(ids) => serde_json::from_value(ids.clone()).map_err(|_| invalid())?,
        None => Vec::new(),
    };
    if named.is_none()
        && let Some(paths) = CONTRACTS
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

/// Only an attended task can upgrade a proposal to an immediate edit.
/// A paired client outside a run never receives that upgrade from this field.
pub(crate) fn effect(spec: &Value, watched: bool) -> Option<&str> {
    if watched && let Some(kind) = spec.get("watched_effect") {
        return kind.as_str();
    }
    spec["effect"].as_str()
}

fn classified(spec: &Value) -> bool {
    if let Some(kind) = spec.get("watched_effect")
        && !(spec["effect"] == "proposes" && kind == "changes" && restricted_to_parent(spec))
    {
        return false;
    }
    match spec["writes"].as_bool() {
        Some(false) => spec.get("effect").is_none(),
        Some(true) => {
            matches!(
                spec["effect"].as_str(),
                Some("changes" | "proposes" | "records" | "sets_up")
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
pub fn all() -> &'static serde_json::Map<String, Value> {
    &CONTRACTS.runs
}

/// The names a run's receipts can have today. A stored call under another name (and not of a remote service,
/// `_remote_mcp`) is of a tool removed since; whoever judges receipts by their tool takes it the strict way.
pub(crate) fn names() -> Vec<&'static str> {
    all().keys().map(String::as_str).collect()
}

/// How the person calls a tool, as the program writes it (German; the web's `tr` and `english::for_the_app` say it in
/// English): the `label` of the contract, the engine's own tools, `Dienstwerkzeug: …` for a connected service, and
/// `Serverwerkzeug` for a tool this program no longer has. Never the name itself: nothing that a person reads says
/// `lumen_…`. The one place that knows it; the web, the iPhone and the desktop show what the server says.
pub(crate) fn label(name: &str) -> String {
    named(name).unwrap_or_else(|| "Serverwerkzeug".to_owned())
}

/// `label`, or `None` for a name this program does not know (a step stored for a tool it no longer has).
pub(crate) fn named(name: &str) -> Option<String> {
    // In a Code conversation the engine puts the key of its connection (`lumen_`) before the name of each tool of the
    // connection, and these are `lumen_…` already: the contract knows the name without that one key, for every tool alike.
    let contract = |name: &str| {
        CONTRACTS
            .runs
            .get(name)
            .or_else(|| CONTRACTS.devices.get(name))
            .and_then(|spec| spec["label"].as_str())
    };
    if let Some(label) = contract(name).or_else(|| contract(name.strip_prefix("lumen_")?)) {
        return Some(label.to_owned());
    }
    if let Some((_, label)) = ENGINE.iter().find(|(tool, _)| *tool == name) {
        return Some((*label).to_owned());
    }
    remote(name).map(|tool| format!("Dienstwerkzeug: {}", tool.replace('_', " ")))
}

/// The tools of the engine in a run of a Code project (`taskexec/code.rs::permission`) and in the conversations before
/// it (`webfetch`, `websearch`). They are the engine's, not part of the contract.
const ENGINE: [(&str, &str); 15] = [
    ("read", "Datei lesen"),
    ("write", "Datei schreiben"),
    ("edit", "Datei bearbeiten"),
    ("apply_patch", "Änderungen anwenden"),
    ("glob", "Dateien finden"),
    ("grep", "Im Code suchen"),
    ("list", "Ordner ansehen"),
    ("lsp", "Code nachschlagen"),
    ("bash", "Befehl ausführen"),
    ("task", "Teilauftrag ausführen"),
    ("todowrite", "Arbeitsschritte planen"),
    ("question", "Frage stellen"),
    ("skill", "Anleitung verwenden"),
    ("webfetch", "Webseite lesen"),
    ("websearch", "Im Web suchen"),
];

/// The tool of a connected service from the name of its call: `m_`, twelve digits of the connection, `_` and the
/// service's own name for the tool.
pub(crate) fn remote(name: &str) -> Option<&str> {
    let rest = name.strip_prefix("m_")?;
    let (connection, tool) = rest.split_at_checked(12)?;
    let tool = tool.strip_prefix('_')?;
    (connection
        .bytes()
        .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        && (1..=160).contains(&tool.len())
        && tool
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-')))
    .then_some(tool)
}

/// Every tool part of the messages of a Code conversation (one message or a list) says what the person calls it. The
/// engine's own parts are not rewritten: `label` is added next to `tool`.
pub(crate) fn label_parts(messages: &mut Value) {
    let rows = match messages {
        Value::Array(rows) => rows.as_mut_slice(),
        one => std::slice::from_mut(one),
    };
    for part in rows
        .iter_mut()
        .filter_map(|row| row.get_mut("parts")?.as_array_mut())
        .flatten()
    {
        if part["type"] == "tool" {
            part["label"] = Value::String(label(part["tool"].as_str().unwrap_or_default()));
        }
    }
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

/// Whether her yes to a plan this tool asked with is the call itself, made once more as the tool with the plan she was
/// shown (`tool::carry`), and not only the go-ahead for the run to make it again. A property of the tool, and this is the
/// one place that reads it (`tool_approval::reply`).
pub(crate) fn runs_on_yes(name: &str) -> bool {
    get(name).is_ok_and(|spec| spec["runs_on_yes"] == true)
}

/// The tools whose yes is the call itself (`runs_on_yes`), for queries over the receipts that asked her.
pub(crate) fn on_yes() -> Vec<&'static str> {
    names()
        .into_iter()
        .filter(|name| runs_on_yes(name))
        .collect()
}

/// Whether only the run that has the person's request may use the tool, never a subtask it handed work to
/// (`subtask`). A subtask reads, calculates and thinks; its run acts. A subtask is never watched, so a tool that changes the
/// person's data directly is not offered to it anyway (`acts::offered`: `effect` is `changes`). What this property
/// keeps from it is what still has an effect in a run nobody watches: a proposal, a draft or a
/// plan for the person, a record or a set-up, a reminder or a notice, memory, a wake, and everything that starts
/// another run, an order or a job (`lumen_code_start`, `lumen_media_*`, `lumen_desktop_*`, `lumen_subtask`). Not a
/// command on Lumen's own computer: it works there, and the run itself needs no permission for it. A
/// property of the tool, every tool states it, and this is the one place that reads it.
pub(crate) fn parent_only(name: &str) -> bool {
    get(name).is_ok_and(restricted_to_parent)
}

/// Whether the tool changes something of the person's in a run nobody watches (`effect`, without `watched_effect`): a
/// subtask is never watched and never changes anything (`subtask::allowed`).
pub(crate) fn changes(name: &str) -> bool {
    get(name).is_ok_and(|spec| effect(spec, false) == Some("changes"))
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

/// How a held change of the tool is taken back: the operation of its way back (`acts::WAYS`), or nothing when no
/// operation takes it back. A property of every tool that `changes` something, and this is the one place that reads it.
/// The step says it before she allows it (`acts::tool_step`), and the tool hands over what the way back needs when it
/// runs on her yes (`acts::way_back`).
pub(crate) fn undo(name: &str, arguments: &Value) -> Option<&'static str> {
    let spec = get(name).ok()?;
    // A call that names one of these arguments does what nothing takes back, whatever the tool's other calls do.
    let one_way = spec["one_way"].as_array().is_some_and(|keys| {
        keys.iter()
            .any(|key| key.as_str().is_some_and(|key| !arguments[key].is_null()))
    });
    spec["undo"].as_str().filter(|_| !one_way)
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
        // One more call does nothing twice: what writes nothing, and ending a command that may have ended.
        for name in [
            "lumen_infrastructure_run",
            "lumen_house_read",
            "lumen_service_read",
            "lumen_computer_stop",
        ] {
            assert!(super::repeatable(name), "{name}");
        }
        for name in [
            "lumen_computer_run",
            "lumen_code_git",
            "lumen_files_transfer",
            "lumen_house_call",
            "lumen_nothing",
        ] {
            assert!(!super::repeatable(name), "{name}");
        }
        // Writes, or acts on another system, or is not a tool of the contract.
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
    fn her_yes_runs_the_call_itself_only_where_the_tool_says_so() {
        // The contract says it per tool, and nothing else decides it (`tool_approval::reply`).
        assert!(super::runs_on_yes("lumen_chat_write"));
        for name in [
            "lumen_chat_read",
            "lumen_computer_run",
            "lumen_files_transfer",
            "lumen_notes_create",
            "lumen_nothing",
        ] {
            assert!(!super::runs_on_yes(name), "{name}");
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
        for name in [
            "lumen_notes_create",
            "lumen_inbox_draft",
            "lumen_inbox_draft_edit",
        ] {
            assert!(!super::direct(&super::all()[name]), "{name}");
        }
    }

    #[test]
    fn memory_changes_require_a_watched_run() {
        for name in ["lumen_memory_propose", "lumen_memory_forget"] {
            let spec = super::for_call(name, true).unwrap_or_else(|_| panic!("{name}"));
            assert_eq!(super::effect(spec, false), Some("proposes"));
            assert_eq!(super::effect(spec, true), Some("changes"));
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
            json!({"writes":true,"effect":"changes","area":"notes","watched_effect":"proposes","parent_only":true}),
            json!({"writes":true,"effect":"proposes","area":"notes","watched_effect":"changes"}),
            json!({"writes":false,"watched_effect":"changes"}),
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
            for name in ["lumen_inbox_draft", "lumen_inbox_draft_edit"] {
                assert!(
                    matches!(super::permits_policy(mode, name), Ok(false)),
                    "{name}"
                );
            }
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
        for name in [
            "lumen_code_git",
            "lumen_computer_run",
            "lumen_computer_stop",
        ] {
            let spec = &super::all()[name];
            assert!(spec["writes"] == true && spec["external"] == true, "{name}");
        }
        // A port granted to the project is a change of the project in Lumen: written once for the same arguments.
        assert_eq!(super::all()["lumen_code_ports"]["external"], false);
    }

    #[test]
    fn no_turn_needs_a_separate_resumption_catalogue() {
        assert!(
            super::all()
                .values()
                .all(|spec| spec["needs"] != "resumable")
        );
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
    fn every_change_says_whether_something_takes_it_back_and_how() {
        // Every tool that changes the person's data says it, one that does names an operation `acts::reverse` knows,
        // and no other tool carries the property.
        let mut named = 0;
        for (name, spec) in super::all().iter().chain(super::CONTRACTS.devices.iter()) {
            if spec["effect"] == "changes" {
                match &spec["undo"] {
                    serde_json::Value::Bool(false) => {}
                    serde_json::Value::String(way) => {
                        assert!(crate::acts::WAYS.contains(&way.as_str()), "{name}: {way}");
                        named += 1;
                    }
                    other => panic!("{name} says {other} of its way back"),
                }
            } else {
                assert!(spec.get("undo").is_none(), "{name}");
            }
        }
        assert_eq!(named, 18);
        let nothing = serde_json::json!({});
        assert_eq!(super::undo("lumen_drive_copy", &nothing), Some("file"));
        assert_eq!(super::undo("lumen_drive_edit", &nothing), None);
        assert_eq!(super::undo("lumen_nothing", &nothing), None);
        // A draft that is changed comes back; a mail whose sending is stopped does not go on by itself again.
        let draft = "lumen_inbox_draft_edit";
        assert_eq!(super::undo(draft, &nothing), Some("draft_change"));
        let stop = serde_json::json!({"action":"unschedule"});
        assert_eq!(super::undo(draft, &stop), None);
    }

    #[test]
    fn every_tool_says_whether_a_subtask_may_use_it() {
        for (name, spec) in super::all() {
            assert!(spec["parent_only"].is_boolean(), "{name}");
        }
        // A subtask is never watched: a tool that changes the person's data directly (`effect` is `changes`) is not
        // offered to it by the one rule of every unwatched run (`acts::offered`), and nothing else that writes
        // stays free to it. The one exception of that rule, a note of the Infrastructure app, is parent-only too.
        // Lumen's own computer is no data of hers: a subtask runs and ends commands there like its run.
        for (name, spec) in super::all() {
            let computer = matches!(name.as_str(), "lumen_computer_run" | "lumen_computer_stop");
            if spec["writes"] == true && !super::parent_only(name) && !computer {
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
                "lumen_bookmarks_save",
                "lumen_chat_write",
                "lumen_code_activation",
                "lumen_code_control",
                "lumen_code_prepare",
                "lumen_code_start",
                "lumen_computer_hand_over",
                "lumen_desktop_wake",
                "lumen_files_transfer",
                "lumen_inbox_draft",
                "lumen_inbox_draft_edit",
                "lumen_inbox_rule_prepare",
                "lumen_infrastructure_desired",
                "lumen_infrastructure_incident",
                "lumen_infrastructure_inventory",
                "lumen_infrastructure_measure",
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
                "lumen_routine_edit",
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
        let own_words = json!({"error":"absent","_confirm_computers":[]});
        assert!(
            computers(name, &json!({"computer":device}), &own_words)
                .map_err(|e| e.1)
                .unwrap()
                .is_empty()
        );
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

#[cfg(test)]
mod label_tests {
    use serde_json::json;
    use std::collections::HashMap;

    fn every() -> impl Iterator<Item = (&'static String, &'static serde_json::Value)> {
        super::CONTRACTS
            .runs
            .iter()
            .chain(super::CONTRACTS.devices.iter())
    }

    #[test]
    fn every_tool_of_the_contract_has_a_label_in_both_languages_and_no_two_share_one() {
        let mut seen: HashMap<String, &str> = HashMap::new();
        assert!(every().count() > 100);
        for (name, spec) in every() {
            let german = super::label(name);
            assert_eq!(
                spec["label"],
                german.as_str(),
                "{name}: the contract is the source"
            );
            assert!(
                !german.trim().is_empty()
                    && !german.contains("lumen_")
                    && german != "Serverwerkzeug",
                "{name}: {german}"
            );
            assert_ne!(
                crate::english::tr(&german),
                german,
                "{name}: no English text for {german}"
            );
            if let Some(other) = seen.insert(german.clone(), name) {
                panic!("{other} and {name} are both called {german}");
            }
        }
    }

    #[test]
    fn a_name_without_a_label_is_never_said_as_it_is() {
        for name in [
            "lumen_gone_since",
            "",
            "remote_mcp_tool",
            "m_0123456789AB_x",
            "m_0123456789ab_",
        ] {
            assert_eq!(super::label(name), "Serverwerkzeug", "{name}");
            assert_eq!(super::named(name), None, "{name}");
        }
        assert_eq!(
            super::named("lumen_notes_create").as_deref(),
            Some("Notiz anlegen")
        );
        // The tools of a connected service carry the service's own words for the tool.
        assert_eq!(
            super::label("m_0123456789ab_read_counter"),
            "Dienstwerkzeug: read counter"
        );
        assert_eq!(
            crate::english::tr(&super::label("m_0123456789ab_read_counter")),
            "Service tool: read counter"
        );
        // The tools of the engine in a Code run.
        for (name, german) in [
            ("skill", "Anleitung verwenden"),
            ("read", "Datei lesen"),
            ("bash", "Befehl ausführen"),
            ("todowrite", "Arbeitsschritte planen"),
        ] {
            assert_eq!(super::label(name), german, "{name}");
            assert_ne!(crate::english::tr(german), german, "{german}");
        }
    }

    #[test]
    fn the_key_of_the_engines_connection_before_a_name_changes_nothing_for_the_person() {
        // In a Code conversation the engine names Lumen's own tools with the key of its connection before the name
        // (`lumen_` + `lumen_notes_create`): one rule at one place, for every tool of the contract alike.
        assert!(every().count() > 100);
        for (name, spec) in every() {
            let engine = format!("lumen_{name}");
            assert_eq!(super::named(&engine), super::named(name), "{engine}");
            assert_eq!(
                super::label(&engine),
                spec["label"].as_str().unwrap(),
                "{engine}"
            );
        }
        // One key and no more, only for what the contract knows, and none for the engine's own tools: the rest stays
        // `Serverwerkzeug`.
        for name in [
            "lumen_lumen_lumen_notes_create",
            "lumen_lumen_gone_since",
            "lumen_",
            "lumen_lumen_",
            "lumen_read",
            "lumen_lumen_read",
        ] {
            assert_eq!(super::label(name), "Serverwerkzeug", "{name}");
            assert_eq!(super::named(name), None, "{name}");
        }
        let mut message = json!({"info":{},"parts":[{"type":"tool","tool":"lumen_lumen_notes_search"},{"type":"tool","tool":"lumen_lumen_gone_since"}]});
        super::label_parts(&mut message);
        assert_eq!(message["parts"][0]["label"], "Notizen und Projekte suchen");
        assert_eq!(message["parts"][1]["label"], "Serverwerkzeug");
    }

    #[test]
    fn the_tool_parts_of_a_message_say_what_the_person_calls_them() {
        let part = |tool: &str| json!({"type":"tool","tool":tool,"state":{"status":"completed"}});
        let mut one = json!({"info":{"id":"m"},"parts":[{"type":"text","text":"x"},part("lumen_inbox_read"),part("edit")]});
        super::label_parts(&mut one);
        assert_eq!(one["parts"][0].get("label"), None);
        assert_eq!(one["parts"][1]["label"], "Mail lesen");
        assert_eq!(one["parts"][2]["label"], "Datei bearbeiten");
        let mut list = json!([one.clone(), {"info":{}}, 3, null]);
        super::label_parts(&mut list);
        assert_eq!(list[0]["parts"][1]["label"], "Mail lesen");
        assert_eq!(list[1].get("parts"), None);
    }
}
