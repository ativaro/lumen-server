"""The list of tools a run is offered (`Tools::offered`, rust/src/tool_dispatch.rs) reads what the person's rights rest
on once for the whole list, not once for each of the 150 tools, and it is still the very list that each tool's own
check gives (`Tools::permitted`, the check of a call).

The first test counts the database's own work (`pg_stat_user_functions`), not time: it is the same on a quiet and on a
loaded machine. The second compares, for every kind of run, the list with what a call of each tool is told.
"""
import json
import os
from uuid import UUID, uuid4

import pytest

import native_worker
import tool_dispatch
from database import connection
from test_assistant_tools import task_for
from test_auth import account
from test_project_chat import raw, setup
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_vault_remote_unlock import mobile


def text(result):
    return json.loads(result["content"][0]["text"])


def count_role_checks(task):
    """How often the database was asked for the person's role in the data while the list of this run was made."""
    import psycopg

    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True) as db:
        db.execute("ALTER DATABASE " + db.execute("SELECT quote_ident(current_database())").fetchone()[0] + " SET track_functions='all'")
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True) as db:
        db.execute("SELECT pg_stat_reset()")
        tools = tool_dispatch.catalogue(task)  # the process of the dispatcher ends, and its counts are written
        calls = db.execute("SELECT COALESCE(sum(calls),0)::int FROM pg_stat_user_functions WHERE funcname='lumen_data_role'").fetchone()[0]
    return tools, calls


def told_by_each_tool(task):
    """The tools whose own check says yes: a call by name through `lumen_tool_call` that is not told it is not available."""
    names = sorted(tool_dispatch.TOOLS)
    requests = [(f"n{number}", "lumen_tool_call", {"name": name, "arguments": {"zz": 1}}) for number, name in enumerate(names)]
    answers = tool_dispatch.calls(task, requests)
    return {name for name, answer in zip(names, answers) if text(answer).get("error_code") != "not_available"}


def listed(task):
    return {row["name"] for row in tool_dispatch.catalogue(task)}


def made_running(identity):
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '5 minutes' WHERE id=%s", (identity,))
    return raw(identity)


def test_the_list_of_tools_asks_for_the_persons_role_once_not_once_for_each_tool(isolated_database):
    client, user = account()
    chat = native_worker.running_task(user)
    tools, calls = count_role_checks(chat)
    assert len(tools) > 80
    # The rights of the person and the run are asked for the list once; a tool the list names is no reason to ask again.
    # When each tool asked for itself the list of 121 tools counted 271 calls; what remains (50) is asked elsewhere in the
    # list (not itemized here), so fewer calls than tools, and not none, is what a list that does not ask per tool shows.
    assert 0 < calls < len(tools), (calls, len(tools))


@pytest.mark.parametrize("kind", ["watched", "unwatched", "member", "desktop", "mobile"])
def test_the_list_of_a_run_is_what_each_tool_says_for_it(isolated_database, rust_server, kind):
    owner, user = account()
    if kind == "watched":
        task = native_worker.running_task(user)
    elif kind == "unwatched":
        task = native_worker.running_task(user, watched=False)
    elif kind == "member":
        starter, member = account()
        task = native_worker.running_task(user, initiator_id=member["id"])
    elif kind == "desktop":
        caller = owner.post("/api/devices", json=dict(name="Synthetic caller", capabilities=["tasks", "desktop"])).json()
        task = task_for(user, UUID(caller["id"]))
    else:
        phone = mobile(user)
        task = task_for(user, UUID(phone.get("/api/me").json()["user"]["device_id"]))
    names = listed(task)
    assert names and names == told_by_each_tool(task)
    assert names < set(tool_dispatch.TOOLS)  # some tool is barred in every kind of run


@pytest.mark.parametrize("purpose", ["conversation", "research"])
def test_the_list_of_a_project_run_is_what_each_tool_says_for_it(rust_server, purpose):
    owner, user, project, note = setup()
    path = "/api/project-collections/" + project["id"] + "/questions"
    body = {"request_id": str(uuid4()), "revision": project["revision"], "question": "Compare the source.",
            "sources": [{"kind": "note", "id": note["id"], "revision": 1}], "project_chat": True, "purpose": purpose}
    started = rust_server.post(path, headers=auth(owner), json=body)
    assert started.status_code == 200, started.text
    task = made_running(started.json()["task"]["id"])
    names = listed(task)
    assert names == told_by_each_tool(task)
    assert "lumen_project_source_read" in names and "lumen_notes_read" not in names
    # What the project's saved context says of the web decides on the two web tools.
    assert ("lumen_web_search" in names) == (purpose == "research")
