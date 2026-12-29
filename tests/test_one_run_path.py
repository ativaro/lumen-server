"""Lumen has one run path: order text plus the person's rights (target picture).

This check pins the special ways that still existed on 30.11.2026, read from the source.
Every list may only get shorter: when a stage removes a special way, it disappears here.
Whoever would have to make a list longer or loosen the check stops and asks the user
(one general agent, no special ways).
"""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "rust/src"
HINT = "Shorter: shorten the list here. Longer: stop and ask the user (no special ways)."


def production(name):
    """The source of a file without its tests."""
    return (RUST / name).read_text().split("#[cfg(test)]\nmod tests")[0]


def block(text, start, end):
    """The text from `start` to the next `end`."""
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def test_one_limit_rule_and_no_time_per_kind_of_run():
    """Stage 1a: no run has a duration of its own. There is one limit rule (standstill, steps, tokens)."""
    engine = production("taskexec_engine.rs")
    assert re.findall(r"const (\w+): Duration", engine) == [], HINT
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    assert re.findall(r"const (\w+): Limits\b", everything) == ["LIMITS"], HINT
    assert re.findall(r"Progress::new\(([^)]*)\)", everything) == ["LIMITS"], HINT
    # Only the run of a task and `taskexec_engine::ask` drive the engine's answer loop. The image analysis and the
    # test requests to a model (connection, image model) go through `ask`: the same limit rule, no deadline of their own.
    drivers = {str(path.relative_to(RUST)) for path in RUST.rglob("*.rs")
               if re.search(r"engine_response::(exchange|response)\(", production(str(path.relative_to(RUST))))}
    assert drivers == {"taskexec_engine.rs"}, HINT
    assert not re.search(r"deadline|Instant::now\(\)\s*\+", engine + production("provider_models.rs")), HINT
    assert len(re.findall(r"engine_response::(?:exchange|response)\(", engine)) == 2, HINT  # the run and `ask`
    assert len(re.findall(r"taskexec_engine::ask\(", production("provider_models.rs"))) == 2, HINT
    # The Code turn talks to its engine through the runner and not through the answer loop. It keeps to the same limit rule:
    # it reads the messages of its session and feeds `Progress::default()`; it has no deadline or duration of its own kind.
    code = production("taskexec/code.rs")
    assert code.count("Progress::default()") == 1 and "Progress::new" not in code, HINT
    assert not re.search(r"deadline|Instant::now\(\)\s*\+|const \w+: Duration", code), HINT
    clocks = re.findall(r"memory_learning='failed' WHERE memory_learning='running'[^\"]*interval '([^']+)'", production("worker/clock.rs"))
    assert not clocks, HINT
    for path in ("memory_learner.rs", "memory_learning.rs", "learning_session.rs", "taskexec_learning.rs"):
        assert not (RUST / path).exists(), HINT
    assert "lumen.memory.learn" not in production("worker/jobs.rs") + production("worker/clock.rs"), HINT


def test_kinds_of_run_in_the_engine_exchange():
    """What a run today has to know about itself so that the server treats it differently."""
    fields = set(re.findall(r"^    pub (\w+):", block(production("taskexec_engine.rs"), "pub(crate) struct Run<'a> {", "\n}\n"), re.M))
    general = {"task", "actor", "generation", "title", "prompt", "model", "persona_choice", "native"}
    assert fields - general == {"ephemeral"}, HINT


def test_no_loop_of_decisions_returns():
    """Stage 2, decision loop: a run with services is an ordinary turn. The server asks for no decision per round,
    carries out nothing on the model's behalf and chains nothing; the services are tools of the run
    (`service_tool.rs`), a change waits in the general wait for the person's yes."""
    assert not (RUST / "taskexec_service.rs").exists(), HINT
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    for word in ("taskexec_service", "decision_schema", "lumen-tools", "service_protocol", "service_schema",
                 "LUMEN_NATIVE_MEMORY_TOOLS", "opted_out"):
        assert word not in everything, (word, HINT)
    assert not (ROOT / "server/engine_contract.json").exists(), HINT
    assert "lumen-tools" not in (RUST / "engine_process.rs").read_text(), HINT
    # The two tools of the services hang on the task (`needs`), not on a kind of run.
    tools = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    assert {name for name, spec in tools.items() if spec.get("needs") == "services"} == {"lumen_service_read", "lumen_service_propose"}, HINT


def test_routines_have_no_templates():
    """A routine is order text plus trigger: no template, no tool list per template, no fixed kind."""
    routines = production("routines.rs")
    assert "template" not in routines and "TEMPLATE" not in routines, HINT
    assert not [name for name in ("day_watch", "initiatives") if (RUST / f"{name}.rs").exists()], HINT
    engine = production("taskexec_engine.rs")
    assert not [word for word in ("overview", "day_watch", "initiative") if word in engine], HINT
    executor = production("taskexec.rs")
    assert not [word for word in ('"summary"', '"backup_check"', '"household_check"') if word in executor], HINT


def test_a_routine_run_has_no_format_of_findings_and_the_server_compares_no_answer():
    """Finding format: a routine run is an ordinary turn. The answer is the result; whether the person gets a notification
    is the model's decision with `lumen_notification_send`; what earlier runs answered it reads with `lumen_routine_history`.
    There is no result schema, no system text of its own, no table of findings and no key comparison in the server."""
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    for word in ("findings_schema", "routine_findings", "proactive check", "proaktive Prüfung", "fn findings", "findings_value"):
        assert word not in everything, (word, HINT)
    assert not (ROOT / "server/engine_contract.json").exists(), HINT
    assert "/findings" not in production("api.rs"), HINT
    routine = production("taskexec_routine.rs")
    assert not [word for word in ("Evaluation", "fn parse", "fn record", "Deserialize") if word in routine], HINT
    # The server does no follow-up work on any answer: no `finish`, no comparison with the last run, no project runs.
    assert "fn finish" not in routine, HINT
    assert not [word for word in ("last_fingerprint", "project_runs", "project_item_id", "code_flow_receipts") if word in everything], HINT
    assert not [name for name in ("project_runs.rs", "project_schedule.rs") if (RUST / name).exists()], HINT
    # The run does not decide by kind but by `watched`: no field and no branch "is a routine" in the exchange with the engine.
    assert "run.routine" not in production("taskexec_engine.rs") and "evaluation" not in production("taskexec.rs"), HINT
    # The table is dropped by a migration that stops where rows exist (nothing is rewritten).
    migration = (ROOT / "server/migrations/267_routine_findings_removed.sql").read_text()
    assert "DROP TABLE routine_findings;" in migration and "RAISE EXCEPTION" in migration and "DELETE" not in migration.upper().replace("ON DELETE", ""), HINT
    # The interface knows no list of findings any more.
    detail = (ROOT / "web/src/routine-detail.tsx").read_text()
    assert "/findings" not in detail and "Finding" not in detail, HINT


def test_no_run_kind_of_observation():
    """Thinking along and watching a project: no snapshot, no comparison run, no queue of its own."""
    gone = ("taskexec_watch.rs", "project_watch.rs", "observation_prepare.rs", "observation_result.rs")
    assert not [name for name in gone if (RUST / name).exists()], HINT


def test_kinds_of_infrastructure_run():
    """The app's request names a button's text and nothing else that could choose a kind of run: exactly these fields."""
    source = (RUST / "infrastructure.rs").read_text()
    request = source.split("struct Start {", 1)[1].split("\n}\n", 1)[0]
    fields = set(re.findall(r"^    (?:pub(?:\([^)]*\))? )?(\w+):", request, re.MULTILINE))
    assert fields == {"order", "prompt", "systems", "finding", "note", "proposal", "idempotency_key"}, HINT
    start = source.split("pub(crate) async fn start(", 1)[1].split("\n}\n", 1)[0]
    # A button starts like the typed question; only a member's button starts without a watcher.
    assert "body.kind" not in start and start.count("Start::Person") == 1 and "let start = if member {" in start, HINT


def test_a_button_with_a_text_is_no_kind_of_run():
    """The button sends the name of a text and identifiers or content. The file holds only the text per name; the server
    fills it in, asks nowhere which one it is, and gives no text rights, tools or deadlines of its own."""
    orders = json.loads((ROOT / "server/infrastructure_orders.json").read_text())
    studio = json.loads((ROOT / "server/audio_orders.json").read_text())
    assert orders and studio and all(set(entry) == {"text"} for entry in [*orders.values(), *studio.values()]), HINT
    for entry in studio.values():
        assert set(re.findall(r"{(\w*)}", entry["text"])) <= {"minutes"}, HINT
    for entry in orders.values():
        assert "{systems}" in entry["text"] and set(re.findall(r"{(\w*)}", entry["text"])) <= {"systems", "finding"}, HINT
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    assert not [name for name in orders if name in everything], HINT
    # The names of the audio texts are also those of the two views of the studio („meeting“, „radio“) and therefore occur in
    # the server. Whoever fills in names neither of them, and nobody reads the name recorded on the task: only whether it exists.
    assert not [name for name in studio if f'"{name}"' in production("audio.rs")], HINT
    assert not re.search(r"""->>?\s*'audio'|trace"?\]\["audio"\]""", everything), HINT


def test_a_plan_has_no_time_of_its_own():
    """Stage 2: a plan waits for the yes as long as every run that waits for the person, seven days. No creation
    sets a time of its own; it is the default of the column."""
    days = re.search(r"const RUN_WAITS_DAYS: i32 = (\d+);", production("service_calls.rs")).group(1)
    defaults = [default for path in sorted((ROOT / "server/migrations").glob("*.sql")) for default in re.findall(
        r"ALTER TABLE infrastructure_proposals ALTER COLUMN expires SET DEFAULT now\(\)\+interval '([^']+)'", path.read_text())]
    assert defaults == [f"{days} days"], HINT
    changes = production("infrastructure_changes.rs")
    assert not [columns for columns in re.findall(r"INSERT INTO infrastructure_proposals\(([^)]*)\)", changes)
                if "expires" in columns], HINT
    assert "expires_in_minutes" not in changes and '"expires_in_days":RUN_WAITS_DAYS' in changes, HINT


def test_a_schedule_has_no_least_distance_of_its_own():
    """A routine, a wake, a beat of the Code app and a schedule of the devices start as often as every minute. What limits them
    are the guardrails of the kind in question (daily budget; for a wake also quiet time, empty runs and one turn per
    conversation); a minimum distance per kind of schedule would be a special way."""
    for name in ("routines.rs", "wake.rs", "routine_clock.rs", "code_source.rs", "code_library.rs", "device_management.rs"):
        text = production(name)
        assert not re.search(r"\b15\s*\.\.=?\s*525_?600", text), HINT
        assert not [word for word in ("from_secs(900)", "Abstand wählen", "unter 15 Minuten") if word in text], HINT


def test_infrastructure_knows_no_rounds():
    """Work across several systems is one task whose text names the systems; the server splits and chains nothing."""
    text = production("infrastructure.rs")
    assert not [word for word in ("fn advance", "fn round", "fn summary_text", "Zusammenschau") if word in text], HINT
    everything = "".join(production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs")))
    assert "infrastructure_rounds" not in everything and "advisory_rounds" not in everything, HINT
    assert "writes >= 12" not in production("tool_dispatch.rs"), HINT


def test_tool_rules_by_kind_of_run():
    """What a tool call decides by the kind of run instead of by the person's rights.

    Stage 2, tool catalogue: a run has three properties (the person's rights in `permitted`, `watched`,
    whether someone is watching, and whether it has read foreign content, `outflow.rs`). What remains is one saved
    permission: `policy` is what the person saved for an automation step (and "read only" for planning in the
    Code turn). The Code turn limit (`code`, a fixed list of seven tools) fell with B1 of the Code turn: the Code
    turn has the one catalogue by the person's rights.
    """
    permitted = block(production("tool_dispatch.rs"), "async fn permitted(", "\n    }\n")
    general = {"task", "db", "owner", "generation", "device", "mobile", "watched", "member"}  # who calls, whether someone watches, who asks
    assert set(re.findall(r"self\.(\w+)", permitted)) - general == {"policy"}, HINT
    # No list of tools per kind of run; `DENIED` is only an error text.
    assert set(re.findall(r"crate::(\w+::[A-Z_]+)\b", permitted)) - {"task_read::DENIED"} == set(), HINT
    fields = set(re.findall(r"^    pub (\w+):", block(production("tool_dispatch.rs"), "pub(crate) struct Tools {", "\n}\n"), re.M))
    # `limit` is the message of the one limit rule that ended the run (`taskexec_engine::LIMITS`). The field already stood in
    # `Tools` before this check was written and belongs to no kind of run: no new special way. Since 28.12.2026 it is what
    # that rule says of the run (`taskexec_engine::Limit`), also the limit the run nears, so this check sees no field for that.
    # `waiting` remembers that a request of this run waits for the person's answer (guardrail "one yes per plan", the same
    # for every run; came with "continue and wait"). No special way; entered as a general field.
    caller = {"db", "task", "actor", "generation", "owner", "identity", "check", "failed", "limit", "waiting", "remote", "device", "mobile"}
    assert fields - caller == {"policy", "watched", "member"}, HINT
    # The contract knows no tool lists per kind of run; properties are on the tool itself.
    assert set(json.loads((ROOT / "server/tool_contract.json").read_text())) == {"version", "tools"}, HINT
    assert "TOOLS" not in production("infrastructure.rs") and "RECORDING" not in production("infrastructure.rs"), HINT


def test_the_code_turn_has_the_one_catalogue_without_interim_exceptions():
    """Code turn B1: the Code turn has no fixed tool list, no field in `Tools`, no special case in the outflow guard and no
    "everything allowed" line for the engine. The four project tools hang on the run of a Code project with `needs: code`,
    like the service tools on the task; planning is the existing rule "read only"; the engine gets only what a run needs,
    and no web of its own."""
    dispatch = production("tool_dispatch.rs")
    assert not re.search(r"CODE_TOOLS|\bstruct Code\b|Option<Code>|self\.code\b|STDIO_RESULTS|fn keepalive", dispatch), HINT
    assert "code: bool" not in production("outflow.rs") and "code: Option" not in production("taskexec.rs"), HINT
    # The commands of the execution target belong to the turn itself (`Commands`), not to the general tool dispatcher.
    assert "stdio" not in dispatch, HINT
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    assert {name for name, spec in contract.items() if spec.get("needs") == "code"} == {
        "lumen_code_git", "lumen_code_material_read", "lumen_code_ports", "lumen_code_result"}, HINT
    assert not any(spec.get("needs") == "resumable" for spec in contract.values()), HINT
    assert '"resumable"' not in dispatch, HINT
    # The engine of the turn: nothing is allowed but what is listed, and OpenCode's own web (`webfetch`, `websearch`, `codesearch`) is not in it.
    code = production("taskexec/code.rs")
    permission = block(code, "fn permission(", "\n}\n")
    assert '"*":"deny"' in permission and '"*":"allow"' not in code, HINT
    assert not re.search(r"web|codesearch", permission), HINT


def test_no_decision_is_made_at_the_key_of_a_task():
    """Whether someone is watching stands once on the task (`tasks.watched`, written at creation); no key prefix decides it."""
    for name in ("acts.rs", "tool_dispatch.rs"):
        text = production(name)
        assert "AUTOMATIC" not in text and not re.search(r'starts_with\("[a-z-]+:"\)|\bkey\.starts_with', text), HINT


def test_one_limit_for_what_a_tool_answers_and_no_list_of_tools_for_it():
    """Stage 2: a result is not cut per tool; the receipt keeps it whole, the model reads on in parts."""
    dispatch = production("tool_dispatch.rs")
    # The limit of the answer and that of the receipt: one each, the same for every tool and every run.
    assert re.findall(r"const (\w+LIMIT): usize", dispatch) == ["RESULT_LIMIT", "KEPT_LIMIT"], HINT
    assert re.findall(r"\b160?_?000\b", dispatch) == ["16_000"], HINT  # only the value of the one limit, no second number
    for rule in ("fn answer(", "fn kept("):
        assert not re.search(r"\bname\b|starts_with|matches!", block(dispatch, rule, "\n}\n")), HINT


def test_a_subtask_is_no_kind_of_run():
    """Stage 4, subtasks: a part is an ordinary task on the one run path (a row in `tasks`, its own conversation, its own
    session, the same limit rule). No field for it in `Run` or `Tools`, no deadline of its own, no system text of its own, no
    tool list; what a part may not do stands as a property in the contract (`parent_only`) and is read in one place; the
    server creates parts only on the model's call, chains nothing and merges no results."""
    engine, dispatch = production("taskexec_engine.rs"), production("tool_dispatch.rs")
    run = block(engine, "pub(crate) struct Run<'a> {", "\n}\n")
    tools = block(dispatch, "pub(crate) struct Tools {", "\n}\n")
    # Neither `Run` nor `Tools` know the part (the two lists of the checks above stay as they are).
    assert not re.findall(r"^    pub (\w*(?:part|delegat|sub)\w*):", run + tools, re.M | re.I), HINT
    # Where the row `tasks.delegated_by` is read at all stays a short, named list: the assignment (create, list, family of the
    # outflow guard, the parts of a run in the notice). Everything else asks the properties that the SQL functions of
    # migration 269 name (`lumen_wrote_text`: Lumen's text, `lumen_awaited`, `lumen_root`, `lumen_family`). Never in the
    # answer loop, the system text, the tool catalogue or the limit rule.
    readers = sorted(path.name for path in RUST.rglob("*.rs") if "delegated_by" in production(str(path.relative_to(RUST))))
    assert readers == ["subtask.rs", "task_create.rs", "task_read.rs", "taskexec_resume.rs"], HINT
    for name in ("taskexec_engine.rs", "taskexec.rs", "tool_dispatch.rs", "engine_process.rs", "engine_response.rs", "taskexec_routine.rs", "tool_contract.rs"):
        assert not re.search(r"delegated_(?:by|generation)", production(name)), (name, HINT)
    # No system text of its own, no deadline of its own: no sentence that advises the part (the tool is there, the model decides), the one limit rule.
    assert engine.count("lumen_subtask") == 0 and "subtask" not in block(engine, "pub(crate) struct Limits {", "\n}\n"), HINT
    part = production("subtask.rs")
    assert not re.findall(r"const \w+: \w*(?:Duration|Limits)|Duration::|Instant::|interval '", part), HINT
    # No tool list for parts: the contract carries `parent_only` on every tool, and only one place reads it.
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    assert all(isinstance(spec["parent_only"], bool) for spec in contract.values()), HINT
    assert not re.findall(r'"lumen_\w+"', part), HINT
    code = lambda path: path.read_text().split("#[cfg(test)]")[0]  # noqa: E731  (the contract's own tests live in `policy_tests`)
    reading = {path.name: len(re.findall(r'\["parent_only"\]', code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in reading.items() if count} == {"tool_contract.rs": 1}, HINT
    calls = {path.name: len(re.findall(r"\bparent_only\(", code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in calls.items() if count} == {"tool_contract.rs": 1, "subtask.rs": 1}, HINT
    assert len(re.findall(r"subtask::allowed\(", permitted_source())) == 1, HINT
    # Title, order text and optional sources, no plans or lists of parts.
    assert set(contract["lumen_subtask"]["inputSchema"]["properties"]) == {"titel", "auftrag", "quellen"}, HINT
    # The server creates a part only on the call of the tool, in one place; the clock only changes states of existing rows and
    # neither determines the next part nor sums up results.
    made = {path.name: len(re.findall(r"task_create::part\(", production(str(path.relative_to(RUST))))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in made.items() if count} == {"subtask.rs": 1}, HINT
    assert "INSERT INTO tasks" not in part and not [word for word in ("Zusammenschau", "fn merge", "fn combine", "fn summary", "fn round", "fn advance", "next_part") if word in part], HINT
    assert sum(1 for path in RUST.rglob("*.rs") if "subtask::tick(" in production(str(path.relative_to(RUST)))) == 1, HINT


# The tools every run gets listed with their definition (`direct` in the contract). A skill or a fixed text names them by
# name, or a run has no other tool. The list may only get shorter.
DIRECT = {
    "lumen_about", "lumen_app_diagnose", "lumen_code_git", "lumen_code_material_read", "lumen_code_ports",
    "lumen_code_result", "lumen_computer_run", "lumen_computer_status",
    "lumen_computer_stop", "lumen_conversation_read", "lumen_devices_list", "lumen_files_read", "lumen_files_search", "lumen_memory_propose",
    "lumen_notes_read", "lumen_notes_search", "lumen_notification_send", "lumen_output_submit", "lumen_subtask", "lumen_tasks_list",
    "lumen_tool_read", "lumen_vault_mcp_propose", "lumen_vault_mcp_status", "lumen_wait", "lumen_wake", "lumen_web_read", "lumen_web_search",
}


def test_tools_are_loaded_on_demand_by_one_property_of_the_tool_for_every_run():
    """Tools on demand (`tool_lazy.rs`): which tool is listed with its definition and which only by name is the property
    `direct` on the tool in the contract, is read in one place and holds the same for every run. No tool list in the source,
    nothing of it in the rights, and the call through `lumen_tool_call` goes the same way as a direct one (unpacked at the start of `call`)."""
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    runs = {name: spec for name, spec in contract.items() if not spec.get("device_only")}
    assert all(isinstance(spec["direct"], bool) for spec in runs.values()), HINT
    assert {name for name, spec in runs.items() if spec["direct"]} <= DIRECT, HINT
    assert not {"lumen_tool_call", "lumen_tool_describe"} & set(contract), HINT  # the two tools of the method have no effect, so no contract
    code = lambda path: path.read_text().split("#[cfg(test)]")[0]  # noqa: E731
    reading = {path.name: len(re.findall(r'\["direct"\]', code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in reading.items() if count} == {"tool_contract.rs": 1}, HINT
    calls = {path.name: len(re.findall(r"tool_contract::direct\(", code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in calls.items() if count} == {"tool_dispatch.rs": 1}, HINT
    # The method knows no tool names but its two, and the rights do not know it.
    assert re.findall(r'"lumen_\w+"', code(RUST / "tool_lazy.rs")) == ['"lumen_tool_describe"', '"lumen_tool_call"'], HINT
    assert not re.search(r'"lumen_tool_(?:call|describe)"', production("tool_dispatch.rs")), HINT
    assert not re.search(r'direct\(|"direct"|tool_lazy', permitted_source()), HINT
    # Unpacking happens once, before everything else: the receipt names the real tool.
    dispatch = production("tool_dispatch.rs")
    assert len(re.findall(r"tool_lazy::unpack\(", dispatch)) == 1 and len(re.findall(r"tool_lazy::inner\(", dispatch)) == 0, HINT
    assert len(re.findall(r"tool_lazy::inner\(", production("taskexec_resume.rs"))) == 1, HINT


def permitted_source():
    return block(production("tool_dispatch.rs"), "async fn permitted(", "\n    }\n")


def test_a_summary_or_a_listening_script_is_no_kind_of_run():
    """Audio Studio: „Zusammenfassen“ and „Hörskript erstellen“ are ordinary tasks. Only whoever reads existing tasks still
    names the former kinds (task_read.rs: cannot be run again); whether a task comes from the studio is asked only by
    whoever shows the studio its tasks, never by the run. Both lists may only get shorter."""
    sources = {str(path.relative_to(RUST)): production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs"))}
    old = [name for name, text in sources.items() if "radio_script" in text or "meeting_summary" in text]
    assert old == ["audio_media.rs", "audio_note.rs", "media_tools.rs", "mobile_events.rs", "task_access.rs", "task_api.rs", "task_read.rs"], HINT
    label = [name for name, text in sources.items() if re.search(r"engine_trace(?:,|->>?)'audio'", text)]
    assert label == ["audio_media.rs", "audio_note.rs", "project_links.rs", "project_sources.rs", "task_access.rs"], HINT
    assert [name for name, text in sources.items() if "audio_orders" in text] == ["audio.rs"], HINT
    # No tool creates a script: in the run the model writes the text itself.
    assert "media_script" not in "".join(sources.values()) + (ROOT / "server/tool_contract.json").read_text(), HINT


def test_what_a_run_holds_has_no_list_of_tools_that_are_taken_back():
    """Taking back comes from the tool (stage „schritte“): every held change is the call itself on the yes, and the tool
    brings its way back with it (`_undo`). There is no name list of the tools the server turns into step kinds of their own."""
    acts = production("acts.rs")
    assert "fn step_of" not in acts, HINT
    for name in ("lumen_notes_create", "lumen_notification_remind", "lumen_inbox_task_create", "lumen_inbox_organize",
                 "lumen_inbox_change", "lumen_project_link", "lumen_project_task_create", "lumen_project_update"):
        assert f'"{name}"' not in acts, HINT


def test_what_asks_for_her_yes_is_one_card_and_no_kind_of_chat_write():
    """One card instead of one per chat write kind (stage „karte“): every plan says question, wording, lines and hint alike
    (`title`, `body`, `lines`, `note`); `tool_approval.rs` knows neither message nor mark nor guest nor reader, and the
    page shows only the one `ApprovalCard`. What happens on the yes the tool does itself (next check)."""
    approval = production("tool_approval.rs")
    assert not re.search(r"mark_chat|guest_chat|READERS_CHANGED|chat_marks|chat_guests|name_guests|'quote'|'readers'|'guest'|'mark'", approval), HINT
    for name in ("tool-approval.tsx", "task-steps.tsx"):
        page = (ROOT / "web/src" / name).read_text()
        assert not re.search(r"\b(?:row|ask|message)\.(?:chat|mark|quote|file|guest|readers|device_name)\b", page), HINT
    assert len(re.findall(r'className="panel approval-card"', (ROOT / "web/src/tool-approval.tsx").read_text())) == 1, HINT


def test_waiting_answering_and_the_page_of_a_run_ask_no_kind_of_plan():
    """Stage „planfelder“: what is to show or report after the yes or no is in the plan itself: `notice` (the notification
    while the run waits), `outcome` (what the run hears of the answer) and, written by the executor, `effect` (what the yes
    brought about). Waiting (`taskexec.rs`), resuming (`taskexec_resume.rs`) and the run list of the chat (`chat.rs`)
    read only these general fields and branch neither on a plan key nor on a tool."""
    general = {"title", "notice", "outcome", "effect"}
    for name, read in (("taskexec.rs", "notice"), ("taskexec_resume.rs", "outcome"), ("chat.rs", "effect")):
        text = re.sub(r"(?m)^\s*//.*$", "", production(name))  # comments do not count
        keys = set(re.findall(r"confirmation\s*(?:->>?|,|-)\s*'(\w+)'", text))
        assert keys <= general, (name, keys - general, HINT)
        assert read in keys, (name, HINT)
        # Under `effect` too, the run list reads only the marks the yes set; the message it knows from the chat itself.
        assert set(re.findall(r"confirmation->'effect'->>?'(\w+)'", text)) <= {"marked", "label"}, (name, HINT)
        assert not re.search(r"jsonb_exists\(\s*(?:\w+\.)?confirmation|guest_chat|mark_chat|['\"]chat_message['\"]|guest_invite|['\"]chat_mark['\"]|"
                             r"tool_approval|lumen_chat_write|lumen_computer|tool_contract::chat|kind == \"", text), (name, HINT)
    # Whoever states a plan says all of it: `request` takes no plan without notification and answers.
    approval = production("tool_approval.rs")
    assert "if !complete(plan)" in approval and '"allowed", "declined", "expired"' in approval, HINT


def test_her_yes_runs_the_call_itself_as_its_tool_and_the_approval_names_no_kind_of_chat_step():
    """Stage „planfeld8“: as with `acts_tool`, the yes to a plan is the call itself, once more, carried out by the tool
    (`tool::carry`, in the transaction of her answer, with her session and the plan she saw). Whether her yes runs the call is
    the property `runs_on_yes` on the tool in the contract and is read in one place; which window may answer a card the plan
    says itself (`window`). `tool_approval.rs` knows no chat tools, no function per kind of yes and no name list."""
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    code = lambda path: path.read_text().split("#[cfg(test)]")[0]  # noqa: E731
    assert all(isinstance(spec.get("runs_on_yes", False), bool) for spec in contract.values()), HINT
    reading = {path.name: len(re.findall(r'\["runs_on_yes"\]', code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in reading.items() if count} == {"tool_contract.rs": 1}, HINT
    calls = {path.name: len(re.findall(r"tool_contract::runs_on_yes\(", code(path))) for path in RUST.rglob("*.rs")}
    assert {name: count for name, count in calls.items() if count} == {"tool_approval.rs": 1}, HINT
    text = re.sub(r"(?m)^\s*//.*$", "", production("tool_approval.rs"))  # comments do not count
    assert len(re.findall(r"tool::carry\(", text)) == 1, HINT
    assert not re.search(r"chat_tool|chat_marks|chat_guests|tool_contract::chat\(|window\(|settle\(|fn \w*(?:chat|guest|mark)\w*\(", text), HINT
    # The keys of the plan the answer reads: general fields and the two keys that the computer yes and the repetition
    # saved already before this stage (`device`, `repeat`: set by more than one tool, not per kind). `chat` stays only
    # in `pending()` because the installed desktop application reads it (`desktop_backend.tool_card`). The set may only get smaller.
    keys = {key for found in re.findall(
        r"confirmation\s*(?:->>?|,|-)\s*'(\w+)'|plan(?:\.0)?\[\"(\w+)\"\]|plan\.0\.get\(\"(\w+)\"\)", text) for key in found if key}
    assert keys <= {"title", "body", "lines", "note", "together", "code", "notice", "outcome", "effect", "window", "renewed",
                    "device", "name", "chat", "repeat", "used"}, (keys, HINT)
    assert text.count("'chat'") == block(text, "pub(crate) async fn pending(", "\n}\n").count("'chat'"), HINT
    # The tool carries its yes itself; the window question and the execution are no longer functions in the chat tool.
    chat_tool = production("chat_tool.rs")
    assert not re.search(r"fn (?:window|settle)\b", chat_tool), HINT
    assert len(re.findall(r"fn carry\(", production("tool.rs"))) == 1, HINT


def test_the_collective_tool_for_steps_does_not_return():
    """Stage C („act“): every change is its own tool and follows the level of its area (`acts::hold`); there is no collective tool
    with step kinds of its own any more. Neither the server nor the source carries its name."""
    assert not [str(path) for path in [*(ROOT / "server").rglob("*"), *RUST.rglob("*.rs")] if path.is_file() and b"lumen_act" in path.read_bytes()], HINT


def test_whether_a_run_came_from_the_infrastructure_app_is_asked_in_these_places_only():
    """Whether a task comes from the Infrastructure app decides something about the run outside `infrastructure.rs` only in
    these places: a call of `infrastructure::run`, `connections` or `instruction`, or a query of its own on
    `infrastructure_tasks` outside the `infrastructure*.rs` files. Counted this way there were 7 places as shipped (6 calls in
    5 files and `news.rs`), now there are 3. `tool_dispatch.rs` is the guardrail "rights per person"
    (`bestand_only`). The list may only get shorter."""
    asks = {}
    for path in RUST.rglob("*.rs"):
        name = str(path.relative_to(RUST))
        if path.name == "infrastructure.rs":
            continue
        source = production(name)
        found = len(re.findall(r"\binfrastructure::(?:run|connections|instruction)\(", source))
        if not path.name.startswith("infrastructure"):
            found += source.count("infrastructure_tasks")
        if found:
            asks[name] = found
    assert asks == {"news.rs": 1, "taskexec.rs": 1, "tool_dispatch.rs": 1}, HINT
