"""The services a person hands to a task are tools of the one run (`rust/src/service_tool.rs`).

A task with services is an ordinary run: the model calls tools. A change is a request the person has to
answer: it stands in `service_calls` before anything is sent, the run waits and goes on in its own session
after her answer; nothing leaves without her yes, and where nobody watches a run only reads. The model is
scripted through the debug engine seam (as in test_run_continuity); the dispatcher tests drive stored tasks.
"""
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from database import connection
from test_auth import account
from test_native_tools import offered, rpc
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_mcp_watch import peer as peer  # noqa: F401  (fixture: a synthetic TLS MCP peer)
from test_run_continuity import folder, keep, session, settle, step
from test_service_tasks import service_fixture as service_fixture  # noqa: F401  (fixture)
from test_taskexec_tools import STOPPED, call, receipts, value
from test_tool_rights import names, read_all, refused

modern = pytest.mark.parametrize("peer", ["modern"], indirect=True)
CHANGE = dict(operation="change", body={"title": "Approved"})


def task_with(owner, service):
    """A task of the person with this service handed to it."""
    response = owner.post("/api/tasks", json=dict(prompt="Read and change the selected service",
                                                  service_ids=[service["id"]], idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text
    return response.json()["id"]


def running(identity, **fields):
    """The stored task as the run it would be, for dispatcher tests without an engine."""
    columns = "".join(f",{name}=%s" for name in fields)
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '10 minutes'" + columns
                          + " WHERE id=%s RETURNING *", [*fields.values(), identity]).fetchone()


def requests(operation=None):
    with connection() as db:
        return db.execute("SELECT id,operation,state,body FROM service_calls WHERE %s::text IS NULL OR operation=%s ORDER BY created",
                          (operation, operation)).fetchall()


def pending(owner, rust_server):
    return next(c for c in rust_server.get("/api/services/calls", headers=auth(owner)).json() if c["state"] == "pending")


@modern
def test_a_task_with_services_is_an_ordinary_run_with_their_tools(monkeypatch, isolated_database, service_fixture, peer, rust_server):
    owner, user, service = service_fixture(always=True)
    plain = native_worker.running_task(user)
    seen = {}

    def script(task, context, check, progress):
        seen["task"] = sorted(key for key in task if key.startswith("_service"))
        seen["tools"] = offered(task["_native"])
        seen["remote"] = task["_native"]["remote_mcp"]
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "run", script)
    identity = task_with(owner, service)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "completed"
    # No decision protocol of its own: the usual catalogue plus the two tools of services.
    assert seen["task"] == [] and not seen["remote"]
    assert {"lumen_service_read", "lumen_service_propose", "lumen_notes_search", "lumen_wait"} <= seen["tools"]
    # A task nobody handed services to has neither.
    assert not {"lumen_service_read", "lumen_service_propose"} & names(plain)
    assert refused(plain, "lumen_service_read", {})[0] == 403


@modern
def test_a_change_waits_for_the_yes_and_the_run_goes_on_in_its_session(monkeypatch, tmp_path, isolated_database, service_fixture, peer, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, service = service_fixture(always=True)
    identity = task_with(owner, service)
    keep(folder(tmp_path, user, identity))
    seen = {}

    def script(task, context, check, progress):
        native = task["_native"]
        if task["generation"] == 1:
            seen["listed"] = value(call(native, "lumen_service_read", {}, 2))
            seen["read"] = value(call(native, "lumen_service_read", dict(service_id=service["id"], operation="status"), 3))
            seen["change_as_read"] = call(native, "lumen_service_read", dict(service_id=service["id"], operation="change"), 4)
            seen["proposed"] = value(call(native, "lumen_service_propose", dict(service_id=service["id"], **CHANGE), 5))
            # Nothing new starts while the request waits.
            seen["refused"] = call(native, "lumen_service_read", dict(service_id=service["id"], operation="status"), 6)
            # A subtask neither: only beside another subtask does one start while the run waits.
            seen["no_part"] = call(native, "lumen_subtask", {"titel": "Prüfen", "auftrag": "Prüfe den Stand."}, 7)
            return "Never published"
        seen["resumed"] = (task["generation"], task["prompt"], context)
        return "Erledigt: die bestätigte Änderung wurde vom Dienst angenommen."

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(identity)
    waiting = settle(identity)
    assert waiting["state"] == "waiting_approval", waiting["error"]
    # What the model read: the services with their operations, an answer, the stored request.
    assert [op["id"] for op in seen["listed"]["services"][0]["operations"]] == ["change", "status"]
    assert seen["read"]["state"] == "completed" and seen["read"]["operation"] == "status"
    assert "synthetic-mcp-secret" not in str(seen)
    assert seen["change_as_read"]["isError"] and "lumen_service_propose" in seen["change_as_read"]["content"][0]["text"]
    assert seen["proposed"]["state"] == "pending" and "nothing was sent" in seen["proposed"]["message"]
    assert seen["refused"]["isError"] and "waits for the person" in seen["refused"]["content"][0]["text"]
    assert seen["no_part"]["isError"] and "waits for the person" in seen["no_part"]["content"][0]["text"]
    # The request stands before anything is sent: only the reading went out.
    assert len(peer["metadata_requests"]) == 1 and not peer.get("service_writes")
    (stored,) = requests("change")
    assert str(stored["id"]) == seen["proposed"]["request"] and stored["state"] == "pending" and stored["body"] == CHANGE["body"]
    assert [(row["name"], row["state"]) for row in receipts(identity)] == [
        ("lumen_service_read", "completed"), ("lumen_service_read", "completed"), ("lumen_service_read", "failed"),
        ("lumen_service_propose", "completed")]
    with connection() as db:
        notice = db.execute("SELECT kind,origin FROM notifications WHERE user_id=%s AND source_key=%s",
                            (user["id"], "task-approval:" + identity)).fetchone()
    assert notice["kind"] == "decision" and notice["origin"]["kind"] == "service_call"

    # The person says yes: one write, the run continues in its session with what she decided.
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    approved = rust_server.post("/api/services/calls/" + seen["proposed"]["request"] + "/approve", headers=auth(owner))
    assert approved.status_code == 200 and approved.json()["state"] == "completed"
    assert settle(identity)["state"] == "queued" and settle(identity)["generation"] == 2
    native_worker.execute(identity, generation=2)
    done = settle(identity)
    assert done["state"] == "completed" and done["result"].startswith("Erledigt"), done["error"]
    generation, prompt, context = seen["resumed"]
    assert generation == 2 and context == "" and seen["proposed"]["request"] in prompt and "completed" in prompt
    assert peer["service_writes"] == [CHANGE["body"]]
    assert rust_server.post("/api/services/calls/" + seen["proposed"]["request"] + "/approve", headers=auth(owner)).status_code == 409
    assert peer["service_writes"] == [CHANGE["body"]]


@modern
def test_without_the_yes_nothing_is_sent_and_a_declined_change_is_not_proposed_again(monkeypatch, tmp_path, isolated_database, service_fixture, peer, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, service = service_fixture(always=True)
    identity = task_with(owner, service)
    keep(folder(tmp_path, user, identity))
    seen = {}

    def script(task, context, check, progress):
        native = task["_native"]
        if task["generation"] == 1:
            seen["proposed"] = value(call(native, "lumen_service_propose", dict(service_id=service["id"], **CHANGE), 2))
            return "Never published"
        seen["prompt"] = task["prompt"]
        seen["again"] = call(native, "lumen_service_propose", dict(service_id=service["id"], **CHANGE), 3)
        seen["other"] = value(call(native, "lumen_service_read", dict(service_id=service["id"], operation="status"), 4))
        return "Die Änderung wurde abgelehnt."

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval"
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    declined = rust_server.post("/api/services/calls/" + seen["proposed"]["request"] + "/decline", headers=auth(owner))
    assert declined.status_code == 200, declined.text
    native_worker.execute(identity, generation=2)
    done = settle(identity)
    assert done["state"] == "completed", done["error"]
    assert "declined" in seen["prompt"] and "nothing was sent" in seen["prompt"]
    # The same change is refused; nothing else stops: a read still goes out.
    assert seen["again"]["isError"] and seen["other"]["state"] == "completed"
    assert not peer.get("service_writes") and len(requests("change")) == 1
    assert rust_server.post("/api/services/calls/" + seen["proposed"]["request"] + "/approve", headers=auth(owner)).status_code == 409
    assert not peer.get("service_writes")


@modern
def test_nobody_watching_only_reads_and_a_change_is_left_to_the_person(isolated_database, service_fixture, peer, rust_server):
    owner, user, service = service_fixture(always=True)
    run = running(task_with(owner, service), watched=False)
    assert "lumen_service_read" in names(run) and "lumen_service_propose" not in names(run)
    listed = tool_dispatch.invoke(run, "lumen_service_read", {})
    # The change is not even listed; its request is refused whoever asks, and nothing is stored or sent.
    assert {op["id"]: op["method"] for item in listed["services"] for op in item["operations"]} == {"status": "GET"}
    assert tool_dispatch.invoke(run, "lumen_service_read", dict(service_id=service["id"], operation="status"))["state"] == "completed"
    status, text = refused(run, "lumen_service_propose", dict(service_id=service["id"], **CHANGE))
    assert status == 403 and "nichts selbst" in text
    assert refused(run, "lumen_service_read", dict(service_id=service["id"], operation="change"))[0] == 403
    assert requests("change") == [] and not peer.get("service_writes") and len(peer["metadata_requests"]) == 1
    # A person who watches gets the same task's change as a request for her yes.
    watched = running(task_with(owner, service), watched=True)
    assert "lumen_service_propose" in names(watched)
    stored = tool_dispatch.invoke(watched, "lumen_service_propose", dict(service_id=service["id"], **CHANGE))
    assert stored["state"] == "pending" and not peer.get("service_writes")


@modern
def test_after_private_and_foreign_content_nobody_watching_calls_no_service(isolated_database, service_fixture, peer, rust_server):
    owner, user, service = service_fixture(always=True)
    unwatched = running(task_with(owner, service), watched=False)
    watching = running(task_with(owner, service), watched=True)
    for run in (unwatched, watching):
        read_all(run, ("lumen_notes_read", "lumen_web_read"))
    status, text = refused(unwatched, "lumen_service_read", dict(service_id=service["id"], operation="status"))
    assert status == 403 and "kein Dienstaufruf" in text and not peer.get("metadata_requests")
    # The listing sends nothing; and the person who watches sees what a mail made the run read.
    assert tool_dispatch.invoke(unwatched, "lumen_service_read", {})["services"]
    assert tool_dispatch.invoke(watching, "lumen_service_read", dict(service_id=service["id"], operation="status"))["state"] == "completed"
    assert len(peer["metadata_requests"]) == 1


def printed(task, arguments):
    """A completed command of the run, as its receipt keeps it."""
    with connection() as db:
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,finished,delivered_foreign)
            SELECT %s,id,data_owner,actor_id,'lumen_computer_run',%s,%s,'completed',now(),false FROM tasks WHERE id=%s""",
                   (uuid4(), Jsonb(arguments), Jsonb({"output": "Inhalt"}), task["id"]))


@modern
def test_what_a_command_prints_on_her_own_computer_is_private_for_the_closing_after_foreign_content(isolated_database, service_fixture, peer, rust_server):
    """The shell of Lumen's own server holds nothing of hers (`reads_private` false); her computer does. Alone it closes nothing."""
    owner, user, service = service_fixture(always=True)
    read = dict(service_id=service["id"], operation="status")
    hers, hers_alone, server, web = (running(task_with(owner, service), watched=False) for _ in range(4))
    printed(hers, dict(command="cat Notizen.txt", computer=str(uuid4())))
    printed(hers_alone, dict(command="cat Notizen.txt", computer=str(uuid4())))
    printed(server, dict(command="ls"))
    for run in (hers, server, web):
        read_all(run, ("lumen_web_read",))
    outcome = refused(hers, "lumen_service_read", read)
    assert outcome and outcome[0] == 403 and "kein Dienstaufruf" in outcome[1] and not peer.get("metadata_requests")
    # Her computer alone, Lumen's own computer with a web page and a web page alone close nothing.
    for run in (hers_alone, server, web):
        assert tool_dispatch.invoke(run, "lumen_service_read", read)["state"] == "completed"


@modern
@pytest.mark.parametrize("name", ["lumen_service_read", "lumen_service_propose"])
def test_an_unclear_service_call_is_never_repeated(monkeypatch, isolated_database, service_fixture, peer, rust_server, name):
    owner, user, service = service_fixture(always=True)
    seen = {}

    def script(task, context, check, progress):
        with connection() as db:
            db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state) "
                       "SELECT %s,id,data_owner,actor_id,%s,%s,'started' FROM tasks WHERE id=%s",
                       (uuid4(), name, Jsonb(dict(service_id=service["id"], **CHANGE)), task["id"]))
        # It began and nobody knows how it ended: it is checked, never done again, and nothing else is called.
        seen["next"] = call(task["_native"], "lumen_service_read", dict(service_id=service["id"], operation="status"), 2)
        check()
        return "Never published"

    monkeypatch.setattr(native_worker, "run", script)
    identity = task_with(owner, service)
    native_worker.execute(identity)
    assert seen["next"]["isError"] and seen["next"]["content"][0]["text"] == STOPPED
    assert settle(identity)["state"] == "failed" and not peer.get("metadata_requests") and not peer.get("service_writes")


def test_a_tool_of_services_the_task_does_not_have_is_not_run_and_ends_its_connection(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = {}

    def script(task, context, check, progress):
        seen["names"] = offered(task["_native"])
        seen["called"] = call(task["_native"], "lumen_service_read", dict(service_id=str(uuid4()), operation="status"), 2)
        check()
        return "Never published"

    monkeypatch.setattr(native_worker, "run", script)
    response = client.post("/api/tasks", json=dict(prompt="Prüfe meinen Dienst", idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text
    identity = response.json()["id"]
    native_worker.execute(identity)
    # Not offered, so not run: nothing is stored or sent, and the model's guess ends the run instead of being corrected.
    assert "lumen_service_read" not in seen["names"] and seen["called"]["isError"]
    assert seen["called"]["content"][0]["text"] == STOPPED and settle(identity)["state"] == "failed"
    assert receipts(identity) == [] and requests() == []


@pytest.mark.parametrize("name", ["lumen_service_read", "lumen_service_propose"])
def test_after_a_restart_an_open_call_to_a_service_is_unclear_and_never_repeated(isolated_database, rust_server, name):
    """A reading tool of Lumen's own that only looks is told as interrupted and may be called again; a call to a
    service is never one of them (`tool_contract::read_only`): it began, nobody knows how it ended."""
    _, user = account()
    task = native_worker.running_task(user, generation=2)
    arguments = dict(service_id=str(uuid4()), operation="status" if name == "lumen_service_read" else "change")
    with connection(user["id"]) as db:
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state) VALUES(%s,%s,%s,%s,%s,%s,'started')",
                   (uuid4(), task["id"], task["data_owner"], user["id"], name, Jsonb(arguments)))
    (closed,) = tool_dispatch._dispatch(task, "resume", messages=session(step("lumen_" + name, "running", **arguments)))
    assert closed["state"]["status"] == "error"
    assert "Outcome unclear" in closed["state"]["error"] and "Do not repeat it" in closed["state"]["error"]
    assert "Interrupted" not in closed["state"]["error"] and "Call it again" not in closed["state"]["error"]


@modern
def test_a_request_left_before_the_run_could_wait_is_still_to_decide_after_a_restart(monkeypatch, tmp_path, isolated_database, service_fixture, peer, rust_server):
    """The worker died after the request was stored and before the run waited: the next generation begins by waiting
    again, asks the model nothing, and the person can still say yes (the request moves to it)."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, service = service_fixture(always=True)
    identity = task_with(owner, service)
    keep(folder(tmp_path, user, identity))
    seen = {"asked": 0}

    def script(task, context, check, progress):
        seen["asked"] += 1
        if task["generation"] == 1:
            seen["proposed"] = value(call(task["_native"], "lumen_service_propose", dict(service_id=service["id"], **CHANGE), 2))
        return "Never published"

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval" and seen["asked"] == 1
    # The state the worker left when it died between the request and the wait.
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()-interval '1 second',engine_session='ses_synthetic',"
                   "engine_trace=%s WHERE id=%s", (Jsonb({"resume": {"count": 0}}), identity))
        db.execute("UPDATE outbox SET queued=true WHERE task_id=%s", (identity,))
    native_worker.recover_expired()
    assert settle(identity)["generation"] == 2
    native_worker.execute(identity, generation=2)
    waiting = settle(identity)
    assert seen["asked"] == 1 and waiting["state"] == "waiting_approval" and waiting["generation"] == 2
    approved = rust_server.post("/api/services/calls/" + seen["proposed"]["request"] + "/approve", headers=auth(owner))
    assert approved.status_code == 200 and peer["service_writes"] == [CHANGE["body"]]


@modern
def test_a_task_with_services_is_offered_no_remote_connection(monkeypatch, tmp_path, isolated_database, service_fixture, peer, rust_server):
    from test_run_continuity import connected
    from test_taskexec import submit

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, service = service_fixture(always=True)
    connected(monkeypatch, peer, rust_server, owner)
    seen = {}

    def script(task, context, check, progress):
        seen[task["prompt"]] = dict(task["_native"]["remote_mcp"])
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "run", script)
    plain = submit(owner, "Plain question", tools=True)
    delegated = task_with(owner, service)
    native_worker.execute(plain)
    native_worker.execute(delegated)
    # The person's remote connections reach an ordinary run; the services handed to a task replace them there.
    assert seen["Plain question"] and seen["Read and change the selected service"] == {}
