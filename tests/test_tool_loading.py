"""Tools a run loads when it needs them (`rust/src/tool_lazy.rs`, `Tools::catalogue` and `Tools::call` in
`rust/src/tool_dispatch.rs`, `key` in `rust/src/taskexec_resume.rs`).

One mechanism for every run: a tool whose contract says `direct: false` is listed by name in the one list of
`lumen_tool_call`; `lumen_tool_describe` answers its definition, `lumen_tool_call` carries the call to the tool, which
is then checked, recorded and answered exactly like a direct call. The tests drive the real dispatcher of a running
task (tests/tool_dispatch.py) and a scripted model that reaches the run's own listener as the engine would.
"""
import json
import os
from pathlib import Path
from uuid import uuid4

import native_worker
import tool_dispatch
from database import connection
from test_auth import account
from test_native_tools import offered, rpc
from test_paired_computer import person
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_taskexec import run, submit
from test_taskexec_tools import call, receipts, value

STOPPED = "Lumen stopped this tool connection. Check the task before retrying."
FIELDS = "name,arguments,state,error,result"


def text(result):
    """What a call answered to the model, as data."""
    return json.loads(result["content"][0]["text"])


def size(value):
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode())


def stored(task):
    with connection() as db:
        return db.execute(f"SELECT {FIELDS} FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id", (task["id"],)).fetchall()


def shape(row):
    """A receipt with the keys of its result: a conversation result is kept under a cipher that differs every time."""
    return {**row, "result": sorted(row["result"] or {})}


def test_each_tool_a_run_may_use_is_listed_once_or_named_in_the_list_of_lumen_tool_call(isolated_database, rust_server):
    client, user = account()
    chat = native_worker.running_task(user)
    wire = {row["name"]: row for row in tool_dispatch.listed(chat)}
    everything = {row["name"]: row for row in tool_dispatch.catalogue(chat)}
    named = wire.pop("lumen_tool_call")["inputSchema"]["properties"]["name"]["enum"]
    assert wire.pop("lumen_tool_describe")
    direct = {name for name in everything if tool_dispatch.TOOLS[name]["direct"]}
    # Every tool stands exactly once: listed with its definition, or by name in one sorted list.
    assert set(wire) == direct and set(named) == set(everything) - direct and not direct & set(named)
    assert named == sorted(set(named)) and 40 < len(named) < len(everything)
    # A listed tool has the very definition it always had.
    assert all(wire[name] == everything[name] for name in wire)
    assert {"lumen_notes_search", "lumen_wait", "lumen_computer_run", "lumen_files_read"} <= direct
    assert {"lumen_notes_create", "lumen_inbox_draft", "lumen_vault_request", "lumen_drive_pdf_export"} <= set(named)


def test_first_listing_does_not_read_the_account_or_reload_the_task_for_each_tool(isolated_database):
    _, user = account()
    chat = native_worker.running_task(user)
    with connection() as db:
        db.execute("""
            INSERT INTO tasks(id,actor_id,data_owner,title,prompt,idempotency_key,request_hash,conversation_id,state)
            SELECT id,%s,%s,'Synthetic','Synthetic',id::text,'synthetic',id,'completed'
            FROM (SELECT gen_random_uuid() AS id FROM generate_series(1,50000)) AS history
        """, (user["id"], user["data_owner"]))
        db.execute("ANALYZE tasks")

    def task_reads():
        # The dispatcher runs in its own process. Its connections flush their counters on exit.
        with connection() as db:
            return db.execute("SELECT seq_tup_read + idx_tup_fetch AS n FROM pg_stat_user_tables "
                              "WHERE relname='tasks'").fetchone()["n"]

    before = task_reads()
    assert tool_dispatch.listed(chat)
    # Includes validation on both sides of the listing (40 reads in total).
    # One scan or even a single task fetch per tool would exceed this budget. The history is long enough that
    # reading it whole is never the cheaper plan; for a few thousand rows PostgreSQL may well prefer that.
    assert 0 < task_reads() - before < 128


def test_the_first_listing_of_a_run_is_much_smaller_and_says_so_in_bytes(isolated_database, rust_server):
    client, user = account()
    chat = native_worker.running_task(user)
    before, after = size(tool_dispatch.catalogue(chat)), size(tool_dispatch.listed(chat))
    # The number only goes down: a tool made direct, a longer description or a longer name is asked for here.
    assert after < before / 3 and after <= 28_500, (before, after)
    out = os.environ.get("LUMEN_LISTING_OUT")
    if out:
        Path(out).write_text(json.dumps({"before": tool_dispatch.catalogue(chat), "after": tool_dispatch.listed(chat)}))


def test_lumen_tool_describe_answers_the_definition_a_direct_list_would_show(isolated_database, rust_server):
    client, user = account()
    chat = native_worker.running_task(user)
    everything = {row["name"]: row for row in tool_dispatch.catalogue(chat)}
    asked = ["lumen_notes_create", "lumen_inbox_draft", "lumen_infrastructure_run", "lumen_code_git", "lumen_nothing", "lumen_notes_create"]
    answer = text(tool_dispatch.call(chat, "lumen_tool_describe", {"names": asked}, 1))
    # The same definitions, in the order asked, each once; what the run may not use, or what is none, is named.
    assert answer["tools"] == [everything[name] for name in asked[:3]]
    assert answer["unavailable"] == ["lumen_code_git", "lumen_nothing"] and "more" not in answer
    # Many large definitions do not fit one answer: what fits comes, the rest is named to be asked again.
    large = sorted((name for name in everything if not tool_dispatch.TOOLS[name]["direct"]), key=lambda name: -size(everything[name]))[:8]
    answer = text(tool_dispatch.call(chat, "lumen_tool_describe", {"names": large}, 2))
    assert answer["tools"] and answer["more"] and size(answer["tools"]) <= 12_000 + len(large)
    assert sorted([row["name"] for row in answer["tools"]] + answer["more"]) == sorted(large)
    again = text(tool_dispatch.call(chat, "lumen_tool_describe", {"names": answer["more"][:8]}, 4))
    assert again["tools"] and again["tools"][0] == everything[answer["more"][0]]
    for arguments in ({}, {"names": []}, {"names": [3]}, {"names": [f"lumen_{n}" for n in range(9)]}):
        wrong = tool_dispatch.call(chat, "lumen_tool_describe", arguments, 3)
        assert wrong["isError"] and "lumen_tool_describe needs names" in text(wrong)["error"]
    assert stored(chat) == []


def test_a_tool_called_through_lumen_tool_call_is_checked_and_recorded_like_a_direct_call(isolated_database, rust_server):
    client, user = account()
    chat = native_worker.running_task(user)
    names = sorted(row["name"] for row in tool_dispatch.catalogue(chat))
    wrong = {"zz": 1}
    # Every tool of the run twice with arguments no schema takes: directly, and inside lumen_tool_call.
    requests = []
    for number, name in enumerate(names):
        requests += [(f"d{number}", name, wrong), (f"w{number}", "lumen_tool_call", {"name": name, "arguments": wrong})]
    answers = tool_dispatch.calls(chat, requests)
    rows = stored(chat)
    assert len(rows) == 2 * len(names)
    schema = 0
    for number, name in enumerate(names):
        direct, loaded = answers[2 * number], answers[2 * number + 1]
        # The same answer, and the same receipt under the tool's own name and arguments.
        assert loaded == direct and direct["isError"] and text(direct)["error"], name
        first, second = rows[2 * number], rows[2 * number + 1]
        assert shape(first) == shape(second) and first["name"] == name and first["arguments"] == wrong and first["state"] == "failed", name
        schema += "inputSchema" in text(direct)
    # Most of them refuse the arguments by their schema, and a refusal carries the schema the model corrects itself by.
    assert schema > len(names) * 0.8, (schema, len(names))


def test_a_tool_the_run_may_not_use_or_that_does_not_exist_is_told_to_the_model_and_nothing_is_recorded(isolated_database, rust_server):
    client, user = account()
    chat = native_worker.running_task(user)
    reachable = {row["name"] for row in tool_dispatch.catalogue(chat)}
    barred = sorted(set(tool_dispatch.TOOLS) - reachable)
    assert "lumen_infrastructure_run" in reachable
    assert {"lumen_output_submit", "lumen_code_git"} <= set(barred)
    for number, name in enumerate(barred + ["lumen_nothing", "lumen_tool_call"]):
        answer = tool_dispatch.call(chat, "lumen_tool_call", {"name": name, "arguments": {}}, number)
        assert answer["isError"] and text(answer)["error"] and text(answer)["error_code"] in {"not_available", "unknown_tool"}, name
    for arguments in ({}, {"name": ""}, {"name": "lumen_wait", "arguments": [1]}, {"name": "lumen_wait", "arguments": "seconds"}):
        answer = tool_dispatch.call(chat, "lumen_tool_call", arguments, 99)
        assert answer["isError"] and text(answer)["error"].startswith("lumen_tool_call"), arguments
    assert stored(chat) == []
    # The connection of the run stays open after all of that: a tool it may use is called.
    assert not tool_dispatch.call(chat, "lumen_tool_call", {"name": "lumen_notes_search", "arguments": {"query": "x"}}, 100)["isError"]
    # A call of a tool the run was never offered, made directly, still ends the connection as it always did.
    stopped = tool_dispatch.call(chat, "lumen_code_git", {}, 101)
    assert stopped == {"content": [{"type": "text", "text": STOPPED}], "isError": True}


def test_a_model_finds_a_tool_that_is_not_loaded_and_uses_it(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = {}
    made = {"title": "Synthetic note", "body": "Written once"}

    def respond(task, context, check, progress):
        native = task["_native"]
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        seen["listed"] = {tool["name"] for tool in listing}
        seen["named"] = offered(native) - seen["listed"]
        seen["described"] = value(call(native, "lumen_tool_describe", {"names": ["lumen_notes_create"]}, 2))
        # The first try is wrong; the refusal carries the schema, and the second try is right.
        seen["wrong"] = call(native, "lumen_tool_call", {"name": "lumen_notes_create", "arguments": {"titel": "x"}}, 3)
        seen["made"] = value(call(native, "lumen_tool_call", {"name": "lumen_notes_create", "arguments": made}, 4))
        # A retried request returns its recorded answer without a second receipt, loaded or not.
        assert value(call(native, "lumen_tool_call", {"name": "lumen_notes_create", "arguments": made}, 4)) == seen["made"]
        # A listed tool is called as always, and may also be called inside lumen_tool_call.
        assert not call(native, "lumen_tool_call", {"name": "lumen_notes_search", "arguments": {"query": "Synthetic"}}, 5)["isError"]
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    task = run(identity)
    assert task["state"] == "completed", task["error"]
    assert "lumen_notes_create" not in seen["listed"] and "lumen_notes_create" in seen["named"]
    assert {"lumen_tool_call", "lumen_tool_describe", "lumen_notes_search"} <= seen["listed"]
    (described,) = seen["described"]["tools"]
    assert described["name"] == "lumen_notes_create" and "title" in described["inputSchema"]["properties"]
    assert seen["wrong"]["isError"] and "inputSchema" in json.loads(seen["wrong"]["content"][0]["text"])
    assert seen["made"]["title"] == "Synthetic note"
    # The receipts name the tool itself, with its own arguments: what the person sees and what a restart reads.
    assert [(row["name"], row["state"]) for row in receipts(identity)] == [
        ("lumen_notes_create", "failed"), ("lumen_notes_create", "completed"), ("lumen_notes_search", "completed")]
    assert receipts(identity)[1]["arguments"] == made
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE author_id=%s AND title=%s AND NOT deleted",
                          (user["id"], "Synthetic note")).fetchone()["n"] == 1


def step(tool, state, **input):
    """A tool step of the engine session as the engine stores it."""
    return {"id": "prt_" + uuid4().hex, "messageID": "msg_22edc57a1001YUmlqLo3kVTbq1", "sessionID": "ses_synthetic",
            "type": "tool", "callID": "call_" + uuid4().hex[:8], "tool": tool,
            "state": {"status": state, "input": input, "time": {"start": 1796082561009}}}


def test_an_open_step_of_a_loaded_tool_is_closed_with_what_the_receipt_of_the_tool_says(isolated_database, rust_server):
    from psycopg.types.json import Jsonb

    client, user = account()
    task = native_worker.running_task(user, generation=2)

    def receipt(name, state, arguments, result=None):
        written_id = uuid4()
        with connection(user["id"]) as db:
            db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,finished) "
                       "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,now())",
                       (written_id, task["id"], task["data_owner"], user["id"], name, Jsonb(arguments), Jsonb(result), state))
        return written_id

    written = receipt("lumen_notes_create", "completed", {"title": "A"}, {"id": "note-1"})
    receipt("lumen_notes_search", "started", {"query": "b"})
    wrapped = lambda name, state, arguments: step("lumen_lumen_tool_call", state, name=name, arguments=arguments)  # noqa: E731
    parts = [
        wrapped("lumen_notes_create", "running", {"title": "A"}),
        wrapped("lumen_notes_search", "running", {"query": "b"}),
        wrapped("lumen_tasks_list", "running", {}),
        step("lumen_lumen_tool_describe", "running", names=["lumen_notes_create"]),
    ]
    messages = [{"info": {"id": "msg_22edc57a1001YUmlqLo3kVTbq1", "role": "assistant"}, "parts": parts}]
    closed = tool_dispatch._dispatch(task, "resume", messages=messages)
    by = {part["id"]: part["state"] for part in closed}
    # The write that went out is told as carried out, with its recorded result, though the engine only saw the wrapper.
    done = by[parts[0]["id"]]
    assert done["status"] == "completed" and "WAS carried out" in done["output"] and str(written) in done["output"]
    assert "note-1" not in done["output"]
    # A reading call under way may be made again; one that never began is told so; looking up a definition began nothing.
    assert "Interrupted" in by[parts[1]["id"]]["error"] and "before this call began" in by[parts[2]["id"]]["error"]
    assert "before this call began" in by[parts[3]["id"]]["error"]
    with connection() as db:
        carried = db.execute("SELECT engine_trace->'resume'->'carried' AS carried FROM tasks WHERE id=%s", (task["id"],)).fetchone()["carried"]
    assert len(carried) == 1


def test_the_computers_of_the_person_come_with_the_tool_that_takes_them(isolated_database, rust_server):
    owner, user, paired = person("Mein Laptop")
    chat = native_worker.running_task(user)
    description = {row["name"]: row["description"] for row in tool_dispatch.catalogue(chat)}["lumen_computer_run"]
    contract = tool_dispatch.TOOLS["lumen_computer_run"]["description"]
    # The id is the computer argument of the tool: no step is spent on asking for it first.
    assert description.startswith(contract) and paired["id"] in description and "Mein Laptop" in description
    assert "lumen_devices_list" in description[len(contract):]
    # The list is the same text every time, and a run that comes from a paired device gets none (it asks the list).
    assert {row["name"]: row["description"] for row in tool_dispatch.catalogue(chat)}["lumen_computer_run"] == description
    from_device = native_worker.running_task(user, paired["id"])
    assert {row["name"]: row["description"] for row in tool_dispatch.catalogue(from_device)}["lumen_computer_run"] == contract


def test_without_a_computer_the_tool_is_listed_as_the_contract_says_it(isolated_database, rust_server):
    client, user = account()
    chat = native_worker.running_task(user)
    listed = {row["name"]: row["description"] for row in tool_dispatch.catalogue(chat)}
    assert listed["lumen_computer_run"] == tool_dispatch.TOOLS["lumen_computer_run"]["description"]
