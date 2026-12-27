"""Removing a tool ends no earlier conversation. The receipt of a call whose tool the contract no longer names is judged
the strict way (private, foreign, never in what others read), and all it recorded is checked as ever."""
import json
from uuid import uuid4

import native_worker
from database import connection
from native_worker import running_task
from test_auth import account
from test_native_tools import receipt, refused as held, web  # noqa: F401 (web is a fixture)
from test_paired_computer import NEEDS_YES, clock_run, pc, person, refused, routine_of
from test_project_chat import setup, start

GONE = "lumen_desktop_check"


def answered(task, monkeypatch):
    """Whether the model got this turn, and how it ended."""
    called = []
    monkeypatch.setattr(native_worker, "run", lambda *args, **kwargs: called.append(True) or "Antwort")
    native_worker.execute(task["id"])
    with connection() as db:
        state = db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"]
    return state, bool(called)


def follow(client, parent, monkeypatch):
    child = client.post("/api/tasks", json=dict(prompt="Weiter", parent_id=parent["id"], idempotency_key=str(uuid4())))
    assert child.status_code == 200, child.text
    return answered(child.json(), monkeypatch)


def test_a_conversation_with_a_removed_tool_goes_on_and_its_sources_still_count(isolated_database, monkeypatch):
    client, _ = account()
    note = client.post("/api/documents", json=dict(title="Quelle", body="Alt", ai_allowed=True)).json()
    for locked in (False, True):
        parent = client.post("/api/tasks", json=dict(prompt="Sieh nach", idempotency_key=str(uuid4()))).json()
        assert answered(parent, monkeypatch) == ("completed", True)
        call = receipt(parent, GONE, {"ok": True}, sources={note["id"]: note["revision"]})
        with connection() as db:
            db.execute("UPDATE assistant_tool_calls SET sources=%s WHERE id=%s", (json.dumps([note["id"]]), call))
        # Changed, the note ends nothing; closed to Lumen, it does.
        note = client.patch("/api/documents/" + note["id"], json=dict(
            revision=note["revision"], title="Quelle", body="Neu", ai_override=not locked)).json()
        assert follow(client, parent, monkeypatch) == (("failed", False) if locked else ("completed", True))


def test_what_others_read_stays_closed_to_a_removed_tool(isolated_database, monkeypatch):
    for gone in (False, True):
        client, _, project, _ = setup()
        parent = start(client, project).json()["task"]
        assert answered(parent, monkeypatch) == ("completed", True)
        if gone:
            receipt(parent, GONE, {"ok": True})
        assert follow(client, parent, monkeypatch) == (("failed", False) if gone else ("completed", True))


def test_a_removed_tool_counts_as_foreign_content(rust_server):
    owner, user, desk = person()
    routine = routine_of(owner)
    with pc(rust_server, desk) as host:
        task = clock_run(user, routine)
        receipt(task, GONE, {"ok": True})
        refused(task, desk["id"], NEEDS_YES)
    assert not host.requests


def test_a_removed_tool_closes_the_web_and_the_free_channels_like_private_foreign_content(isolated_database, web):
    _, user = account()
    task = running_task(user, prompt="Sieh nach.", watched=False)
    assert held(task, "lumen_web_read", {"url": "https://vendor.example/a?daten=x"}) == ""
    receipt(task, GONE, {"ok": True})
    assert held(task, "lumen_web_read", {"url": "https://vendor.example/b?daten=y"})
    refused(task, "", "Privates von dir gelesen", name="lumen_vault_request")
