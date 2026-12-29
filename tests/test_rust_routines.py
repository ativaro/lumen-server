"""Native routine metadata keeps read/write authority; the history shows each run's answer, cut."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

from rust_tool_fixture import drive_tools as drive_tools, invoke, running
import tool_dispatch as assistant_tools
import paired_mcp as mcp
import native_tool as rust_tools
from database import connection
from paired_mcp import token_user
from test_auth import account
from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


def routine(owner, **change):
    response = owner.post("/api/routines", json={"name": "Routine metadata", "kind": "assistant", "prompt": "Read selected material", **change})
    assert response.status_code == 200, response.text
    return response.json()


def test_native_routine_list_contains_only_owned_rows(rust_server):
    owner, _ = account()
    other, _ = account()
    saved = routine(owner)
    routine(other, name="Foreign")
    response = rust_server.get("/api/routines", headers=auth(owner))
    assert response.status_code == 200, response.text
    assert response.json()[0]["name"] == saved["name"]
    assert "data_owner" not in response.json()[0]
    assert [row["id"] for row in response.json()] == [saved["id"]]
    assert rust_server.get("/api/routines").status_code == 401


def test_native_routine_history_is_bounded_and_shows_each_answer_cut(rust_server):
    owner, user = account()
    other, _ = account()
    saved = routine(owner)
    with connection(user["id"]) as db:
        db.execute("""INSERT INTO tasks(id,conversation_id,data_owner,actor_id,prompt,title,
            idempotency_key,request_hash,state,routine_id,result,created)
            SELECT id,id,%s,%s,'Synthetic','Run',
            gen_random_uuid()::text,'test','completed',%s,CASE WHEN n=1 THEN repeat('ä',1500) ELSE 'Private result' END,
            now()-n*interval '1 minute'
            FROM (SELECT n,gen_random_uuid() AS id FROM generate_series(1,35) n) rows""",
                   (user["data_owner"], user["id"], saved["id"]))
    path = "/api/routines/" + saved["id"] + "/history"
    actual = rust_server.get(path, headers=auth(owner))
    assert actual.status_code == 200, actual.text
    runs = actual.json()
    assert len(runs) == 30
    assert all(set(row) == {"id", "state", "waits_for_part", "error", "created", "artifact_id", "result", "result_cut"} for row in runs)
    # Newest first; a long answer is cut after 1000 characters and says so, a short one is whole.
    assert runs[0]["result"] == "ä" * 1000 and runs[0]["result_cut"] is True
    assert runs[1]["result"] == "Private result" and runs[1]["result_cut"] is False
    assert rust_server.get(path, headers=auth(other)).status_code == 404
    assert rust_server.get("/api/routines/" + str(uuid4()) + "/history", headers=auth(owner)).status_code == 404
    # No list of findings any more: what a run found is its answer.
    assert rust_server.get("/api/routines/" + saved["id"] + "/findings", headers=auth(owner)).status_code == 404


def test_native_routine_reads_require_current_task_permission(rust_server):
    from test_mobile_scopes import paired_mobile
    owner, _, mobile, device_id = paired_mobile()
    saved = routine(owner)
    access_path = "/api/devices/" + device_id + "/data-access"
    revision = owner.get(access_path).json()["revision"]
    owner.put(access_path, json={"areas": ["tasks"], "revision": revision}).raise_for_status()
    headers = auth(mobile)
    paths = ["/api/routines", "/api/routines/" + saved["id"] + "/history"]
    for path in paths:
        assert rust_server.get(path, headers=headers).status_code == 200
        assert rust_server.head(path, headers=headers).status_code == 405
    revision = owner.get(access_path).json()["revision"]
    owner.put(access_path, json={"areas": ["notes"], "revision": revision}).raise_for_status()
    for path in paths:
        assert rust_server.get(path, headers=headers).status_code == 403


@pytest.mark.usefixtures("drive_tools")
def test_native_routine_tools_are_read_only_and_bounded():
    owner, user = account()
    saved = routine(owner)
    task = running(owner, user)
    for name in ["lumen_routines_list", "lumen_routine_history"]:
        assert assistant_tools.TOOLS[name]["native"]
    listed = invoke(task, "lumen_routines_list", {})
    assert [row["id"] for row in listed] == [saved["id"]]
    assert set(listed[0]) == {"id", "name", "kind", "trigger", "enabled", "next_run", "revision", "origin", "conversation_id",
                              "interval_minutes", "source_ids", "only_new", "senders", "words"}
    assert invoke(task, "lumen_routine_history", {"id": saved["id"]}) == {"prompt": saved["prompt"], "runs": []}
    with connection(user["id"]) as db:
        assert not db.execute("SELECT enabled FROM routines WHERE id=%s", (saved["id"],)).fetchone()["enabled"]
        assert db.execute("SELECT count(*) AS n FROM tasks").fetchone()["n"] == 1


@pytest.mark.usefixtures("drive_tools")
def test_a_recurring_run_reads_what_its_earlier_runs_answered_without_naming_the_routine():
    owner, user = account()
    saved = routine(owner)
    earlier = running(owner, user)
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL,routine_id=%s,routine_revision=%s,manual_run=true,result='Frist am Montag gemeldet' WHERE id=%s", (saved["id"], saved["revision"], earlier["id"]))
        # What that run told the person: the notice of the run, cut like an answer.
        db.execute("INSERT INTO notifications(user_id,data_owner,title,body,task_id) VALUES(%s,%s,'Vertrag kündigen',%s,%s)", (user["id"], user["data_owner"], "ä" * 1500, earlier["id"]))
    now = running(owner, user)
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true,watched=false WHERE id=%s", (saved["id"], saved["revision"], now["id"]))
    # Without an id: the routine this run belongs to, newest first, this run itself still without an answer.
    runs = invoke(now, "lumen_routine_history", {})["runs"]
    assert [(row["id"], row["result"]) for row in runs] == [(str(now["id"]), ""), (str(earlier["id"]), "Frist am Montag gemeldet")]
    # Each run says what it told the person, so that a run which only answered "Erledigt." is still known to have told her.
    assert [row["told"] for row in runs] == [[], [dict(title="Vertrag kündigen", text="ä" * 1000, text_cut=True)]]
    # Without an id the run has the routine's text as its own; naming a routine gives its text too.
    assert invoke(now, "lumen_routine_history", {"id": saved["id"]}) == {"prompt": saved["prompt"], "runs": runs}
    # A conversation belongs to no routine: nothing to read, and no other routine is guessed.
    chat = running(owner, user)
    with pytest.raises(HTTPException) as none:
        invoke(chat, "lumen_routine_history", {})
    assert none.value.status_code == 404


@pytest.mark.usefixtures("drive_tools")
def test_native_routine_tools_cannot_leak_private_routines_into_shared_tasks():
    from test_account_sync import share
    owner, user = account()
    _, member = account()
    saved = routine(owner)
    project = share(user, member)
    task = running(owner, user, destination=project)
    assert invoke(task, "lumen_routines_list", {}) == []
    with pytest.raises(HTTPException) as denied:
        invoke(task, "lumen_routine_history", {"id": saved["id"]})
    assert denied.value.status_code in (403, 404)
    # The run of a private routine, shown in a shared destination, reads nothing of it either.
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true WHERE id=%s", (saved["id"], saved["revision"], task["id"]))
    with pytest.raises(HTTPException) as shared:
        invoke(task, "lumen_routine_history", {})
    assert shared.value.status_code in (403, 404)


@pytest.mark.usefixtures("drive_tools")
def test_open_run_with_a_mismatched_routine_still_checks_the_destination_at_the_tool():
    from test_account_sync import share

    owner, user = account()
    _, member = account()
    saved = routine(owner)
    task = running(owner, user, destination=share(user, member))
    assert task["quellen"] is None
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true WHERE id=%s",
                   (saved["id"], saved["revision"], task["id"]))
    assert invoke(task, "lumen_routines_list", {}) == []
    with pytest.raises(HTTPException) as denied:
        invoke(task, "lumen_routine_history", {})
    assert denied.value.status_code in (403, 404)


@pytest.mark.usefixtures("drive_tools")
def test_native_mcp_routine_reads_match_http_and_recheck_device(rust_server):
    owner, user = account()
    other, _ = account()
    saved = routine(owner)
    foreign = routine(other)
    device = owner.post("/api/devices", json={"name": "Routine MCP", "capabilities": ["tasks"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        assert mcp.lumen_server_routines() == rust_server.get("/api/routines", headers=auth(owner)).json()
        assert mcp.lumen_server_routine_history(saved["id"]) == {"runs": []}
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_server_routine_history(foreign["id"])
        assert denied.value.status_code == 404
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY[]::text[] WHERE id=%s", (device["id"],))
        for name, args in [("lumen_server_routines", {}), ("lumen_server_routine_history", {"id": saved["id"]})]:
            with pytest.raises(HTTPException) as revoked:
                rust_tools._run(name, {"device": device["id"], "name": name, "arguments": args})
            assert revoked.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


@pytest.mark.usefixtures("drive_tools")
def test_a_device_reads_the_answer_of_a_run_in_an_inbox_conversation_only_with_the_inbox_capability(rust_server):
    """A device reads the answers in the history under the capability with which it reads the tasks themselves."""
    from psycopg.types.json import Jsonb
    owner, user = account()
    saved = routine(owner)
    root, inbox, plain = uuid4(), uuid4(), uuid4()
    with connection(user["id"]) as db:
        for identity, conversation, attachments, result, ago in [(root, root, [{"kind": "inbox", "scope": {"area": "mail"}}], "", 3), (inbox, root, [], "Aus der Mail", 2), (plain, plain, [], "Offen", 1)]:
            db.execute("""INSERT INTO tasks(id,conversation_id,data_owner,actor_id,prompt,title,idempotency_key,request_hash,state,routine_id,result,attachments,created)
                          VALUES(%s,%s,%s,%s,'Synthetic','Run',%s,'test','completed',%s,%s,%s,now()-%s*interval '1 minute')""",
                       (identity, conversation, user["data_owner"], user["id"], str(identity), saved["id"] if identity != root else None, result, Jsonb(attachments), ago))
    device = owner.post("/api/devices", json={"name": "Routine MCP", "capabilities": ["tasks"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        def answers():
            return {row["id"]: row["result"] for row in mcp.lumen_server_routine_history(saved["id"])["runs"]}
        assert answers() == {str(inbox): "", str(plain): "Offen"}
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY['tasks','inbox'] WHERE id=%s", (device["id"],))
        assert answers() == {str(inbox): "Aus der Mail", str(plain): "Offen"}
    finally:
        mcp.caller.reset(marker)
    # The person's own browser reads them all, as it reads her tasks.
    assert {row["id"]: row["result"] for row in rust_server.get("/api/routines/" + saved["id"] + "/history", headers=auth(owner)).json()} == {str(inbox): "Aus der Mail", str(plain): "Offen"}


@pytest.mark.usefixtures("drive_tools")
def test_native_routine_tool_list_stops_at_one_hundred():
    owner, user = account()
    saved = routine(owner)
    with connection(user["id"]) as db:
        db.execute("""INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone)
            SELECT gen_random_uuid(),user_id,data_owner,'Extra '||n,kind,prompt,trigger,interval_minutes,cron,timezone
            FROM routines CROSS JOIN generate_series(1,105) n WHERE id=%s""", (saved["id"],))
    task = running(owner, user)
    result = invoke(task, "lumen_routines_list", {})
    assert len(result) == 100 and result[0]["id"] == saved["id"]
