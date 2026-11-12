"""Native Code block runs, previews and drafts: permissions, grants, conflicts and replays."""
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from code_fixtures import credential
from server.app import app
from server.db import connection
from test_auth import account
from test_code_block_v3 import node, plan
from test_code_runtime_v3 import entry, start, advance
from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


def flow():
    return plan({"kind": "text", "text": "Native input"}, node("approval"), node("save_note", "Native block result"))


def test_native_runs_are_private_idempotent_and_revision_fenced(rust_server):
    owner, user = account()
    stranger, _ = account()
    item = entry(owner, flow())
    url = "/api/code-library/" + item["id"] + "/block-runs"
    key = uuid4().hex
    body = dict(revision=item["revision"], testing=False, idempotency_key=key)
    first = rust_server.post(url, headers=auth(owner), json=body)
    assert first.status_code == 200, first.text
    run = first.json()
    assert rust_server.post(url, headers=auth(owner), json=body).json()["id"] == run["id"]
    for changed in (dict(testing=True), dict(input="Other"), dict(revision=2)):
        response = rust_server.post(url, headers=auth(owner), json={**body, **changed})
        assert response.status_code in (409, 422), (changed, response.text)
    assert rust_server.post(url, headers=auth(owner), json={**body, "testing": True}).json()["detail"] == "Durchlauf-ID wurde bereits anders verwendet."
    assert rust_server.post(url, headers=auth(owner), json={**body, "extra": 1}).status_code == 422
    assert rust_server.get(url, headers=auth(stranger)).status_code == 404
    assert rust_server.post(url + "/" + run["id"], headers=auth(stranger), json=dict(revision=1, action="next")).status_code == 404
    advanced = rust_server.post(url + "/" + run["id"], headers=auth(owner), json=dict(revision=run["revision"], action="next")).json()
    stale = rust_server.post(url + "/" + run["id"], headers=auth(owner), json=dict(revision=run["revision"], action="next"))
    assert stale.status_code == 409 and stale.json()["detail"] == "Durchlauf inzwischen geändert. Bitte neu laden."
    wrong = rust_server.post(url + "/" + run["id"], headers=auth(owner), json=dict(revision=advanced["revision"], action="resume"))
    assert wrong.status_code == 409 and wrong.json()["detail"] == "Dieser Durchlauf wartet nicht auf Fortsetzen."
    assert rust_server.post(url + "/" + run["id"], headers=auth(owner), json=dict(revision=advanced["revision"], action="skip")).status_code == 422
    with connection(user["id"]) as db:
        db.execute("UPDATE code_library SET revision=revision+1 WHERE id=%s", (item["id"],))
    edited = rust_server.post(url + "/" + run["id"], headers=auth(owner), json=dict(revision=advanced["revision"], action="next"))
    assert edited.status_code == 409 and edited.json()["detail"] == "Gespeicherter Ablauf geändert. Diesen Durchlauf abbrechen und neu starten."
    cancelled = rust_server.post(url + "/" + run["id"], headers=auth(owner), json=dict(revision=advanced["revision"], action="cancel"))
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"
    assert rust_server.post(url, headers=auth(owner), json={**body, "idempotency_key": uuid4().hex}).json()["detail"] == "Ablauf inzwischen geändert oder nicht verfügbar."
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Native block result'").fetchone()


def test_parallel_duplicate_starts_create_one_run(rust_server):
    owner, user = account()
    item = entry(owner, flow())
    url = "/api/code-library/" + item["id"] + "/block-runs"
    body = dict(revision=item["revision"], testing=True, idempotency_key=uuid4().hex)
    with ThreadPoolExecutor(6) as pool:
        responses = list(pool.map(lambda _: rust_server.post(url, headers=auth(owner), json=body), range(6)))
    assert {r.status_code for r in responses} == {200}, [r.text for r in responses]
    assert len({r.json()["id"] for r in responses}) == 1
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM code_block_runs").fetchone()["n"] == 1


def test_mobile_and_app_grants_follow_existing_routes(rust_server):
    owner, user = account()
    item = entry(owner, flow())
    url = "/api/code-library/" + item["id"] + "/block-runs"
    body = dict(revision=item["revision"], testing=True, idempotency_key=uuid4().hex)
    limited, _, _ = credential((owner, user), "mobile", ["code"])
    assert limited.post(url, json=body).status_code == 403
    assert limited.get(url).status_code == 403
    assert limited.post("/api/code-library/" + item["id"] + "/block-proposal", json=dict(request="Prepare", idempotency_key="k")).status_code == 403
    phone, profile, _ = credential((owner, user), "mobile", ["code", "tasks", "notes"])
    response = phone.post(url, json=body)
    assert response.status_code == 200, response.text
    run = response.json()
    assert run["value"]["device_id"] == str(profile["device_id"]) and run["value"]["desktop_code_revision"] >= 1
    inbox, _, _ = credential((owner, user), "desktop", ["inbox"], application="inbox")
    assert inbox.get(url).status_code == 403


def test_signed_agent_tool_route_is_exact_and_keeps_the_calling_device():
    from server import code_automation_tools as tools
    from server.rust_tools import code_request
    from fastapi import HTTPException
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Agent", "capabilities": ["tasks", "notes"]}).json()
    item = entry(owner, flow())
    paired = {**user, "device_id": device["id"]}
    preview = tools.preview(paired, item["id"], item["revision"])
    assert preview["writes"] is False and len(preview["labels"]) == 3
    run = tools.start(paired, item["id"], item["revision"], uuid4(), True)
    assert run["value"]["device_id"] == device["id"] and "desktop_code_revision" not in run["value"]
    assert tools.control(paired, item["id"], run["id"], run["revision"], "pause")["state"] == "paused"
    with pytest.raises(HTTPException) as denied:
        code_request(paired, "POST", "/api/code-library/clock-preview", {})
    assert denied.value.status_code == 403
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    with pytest.raises(HTTPException) as revoked:
        tools.start(paired, item["id"], item["revision"], uuid4(), True)
    assert revoked.value.status_code == 403
    forged = TestClient(app).post("/api/code-library/" + item["id"] + "/block-runs", headers={"X-Lumen-Code-Tool": "forged"},
                                  json=dict(revision=1, idempotency_key="x"))
    assert forged.status_code == 403


def test_proposals_are_owned_replay_safe_and_revision_bound(monkeypatch):
    from server.task_execution import execute
    from code_proposal_oracle import prompt
    owner, user = account()
    stranger, _ = account()
    body = dict(request="Neue Dateien prüfen", idempotency_key=uuid4().hex)
    task = owner.post("/api/code-library/block-proposal", json=body).json()
    assert task["prompt"] == prompt(body["request"]) and task["title"] == body["request"]
    assert owner.post("/api/code-library/block-proposal", json=body).json()["id"] == task["id"]
    assert owner.post("/api/code-library/block-proposal", json={**body, "request": "Anders"}).status_code == 409
    assert owner.get("/api/code-library/block-proposal/" + task["id"]).status_code == 409
    monkeypatch.setattr("server.task_execution.respond", lambda *args, **kwargs: json.dumps(flow()))
    execute(task["id"])
    draft = owner.get("/api/code-library/block-proposal/" + task["id"])
    assert draft.status_code == 200 and draft.json()["version"] == 3, draft.text
    assert stranger.get("/api/code-library/block-proposal/" + task["id"]).status_code == 404
    item = entry(owner, flow())
    assert owner.get("/api/code-library/" + item["id"] + "/block-proposal/" + task["id"], params=dict(revision=1)).status_code == 409
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM tasks").fetchone()["n"] == 1


def test_testing_run_simulates_agent_and_actions_without_writes():
    owner, user = account()
    saved = node("save_note", "Never saved")
    item = entry(owner, plan({"kind": "text", "text": "Simulate"}, node("agent", "Prepare the day"), saved))
    url, run, _ = start(owner, item, True)
    run = advance(owner, url, run)
    run = advance(owner, url, run)
    child = run["value"]["steps"][1]["task_id"]
    with connection(user["id"]) as db:
        task = db.execute("SELECT kind,tools_enabled,prompt FROM tasks WHERE id=%s", (child,)).fetchone()
        assert task["kind"] == "text_transform" and not task["tools_enabled"]
        assert task["prompt"].startswith("Simuliere diesen Ablauf-Schritt.")
        db.execute("UPDATE tasks SET state='completed',result='Simulated' WHERE id=%s", (child,))
    run = advance(owner, url, run)
    run = advance(owner, url, run)
    assert run["state"] == "completed" and run["value"]["context"]["effect"] == {"test": True, "kind": "save_note", "title": saved["title"]}
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Never saved'").fetchone()
