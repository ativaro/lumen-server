from uuid import uuid4
import pytest
from test_auth import account
from fastapi.testclient import TestClient
from gateway_app import app


def test_collection_consent_inheritance_revocation_and_sync():
    owner, user = account()
    route = "/api/knowledge-permissions"

    def note(folder="Work", **extra):
        response = owner.post(
            "/api/documents", json=dict(title="Context", collection=folder, **extra)
        )
        assert response.status_code == 200, response.text
        return response.json()

    existing = note()
    assert not existing["ai_allowed"]
    assert owner.put(route, json=dict(collection="Work", allowed=True, revision=0)).status_code == 200
    assert owner.get("/api/documents/" + existing["id"]).json()["ai_allowed"]
    assert note("Work/Ideas")["ai_allowed"]
    assert not note("Workshop")["ai_allowed"]
    denied = note(ai_override=False)
    assert not denied["ai_allowed"]
    explicit = note(ai_override=True)
    device = owner.post("/api/devices", json=dict(name="Notes", capabilities=["notes"])).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    uploaded = native.post(
        "/bridge/notes/" + str(uuid4()),
        json=dict(revision=0, title="Desktop", body="Text", path="Work/Desktop.md", ai_allowed=False),
    ).json()["note"]
    assert uploaded["ai_allowed"] and uploaded["ai_override"] is None
    assert native.put(route, json=dict(collection="Work", allowed=False, revision=1)).status_code in (
        401,
        403,
    )
    assert owner.put(route, json=dict(collection="Work", allowed=False, revision=0)).status_code == 409
    assert owner.put(route, json=dict(collection="Work", allowed=False, revision=1)).status_code == 200
    assert not owner.get("/api/documents/" + existing["id"]).json()["ai_allowed"]
    assert owner.get("/api/documents/" + explicit["id"]).json()["ai_allowed"]
    assert not owner.get("/api/documents/" + denied["id"]).json()["ai_allowed"]
    assert not note()["ai_allowed"]
    assert owner.put(route, json=dict(collection="Work", allowed=None, revision=2)).status_code == 200


def test_permission_is_account_scoped_and_prepared_proposal_is_rechecked():
    from test_proposals import proposal

    owner, user = account()
    stranger, _ = account()
    route = "/api/knowledge-permissions"
    body = dict(collection="Work", allowed=True, revision=0)
    assert stranger.get(route).json() == []
    assert owner.put(route, json=body).status_code == 200
    doc = owner.post(
        "/api/documents", json=dict(title="Original", collection="Work")
    ).json()
    assert stranger.put(route + "?document_id=" + doc["id"], json=body).status_code == 404
    change = proposal(owner, user, doc)
    assert owner.put(route, json=dict(body, allowed=False, revision=1)).status_code == 200
    assert owner.post("/api/proposals/" + change["id"] + "/approve", json={}).status_code == 409
    assert owner.get("/api/documents/" + doc["id"]).json()["title"] == "Original"


def test_undo_preserves_later_edits_and_is_not_repeatable():
    from test_proposals import proposal

    owner, user = account()
    doc = owner.post(
        "/api/documents",
        json=dict(title="Original", body="Keep", ai_allowed=True),
    ).json()
    change = proposal(owner, user, doc)
    url = "/api/proposals/" + change["id"]
    assert owner.post(url + "/approve", json={}).status_code == 200
    restored = owner.post(url + "/undo", json={})
    assert restored.status_code == 200 and restored.json()["body"] == "Keep"
    assert owner.post(url + "/undo", json={}).status_code == 409
    change = proposal(owner, user, restored.json())
    url = "/api/proposals/" + change["id"]
    applied = owner.post(url + "/approve", json={}).json()
    owner.patch(
        "/api/documents/" + doc["id"],
        json=dict(revision=applied["revision"], title="Later", body="Do not overwrite"),
    ).raise_for_status()
    assert owner.post(url + "/undo", json={}).status_code == 409


def test_paired_context_needs_both_capabilities_and_fresh_grant():
    owner, user = account()
    doc = owner.post(
        "/api/documents",
        json=dict(title="Galaxy", body="Galaxy context", ai_allowed=True),
    ).json()
    clients = []
    for caps in (["notes"], ["notes", "memory"]):
        device = owner.post("/api/devices", json=dict(name="Context", capabilities=caps)).json()
        clients.append(TestClient(app, headers={"Authorization": "Bearer " + device["token"]}))
    route = "/bridge/knowledge-context?q=Galaxy"
    assert clients[0].get(route).status_code == 403
    rows = clients[1].get(route).json()
    assert [r["id"] for r in rows] == [doc["id"]]
    refs = dict(notes=[dict(id=doc["id"], revision=doc["revision"])])
    assert clients[1].post("/bridge/knowledge-context/validate", json=refs).json()["valid"]
    owner.patch(
        "/api/documents/" + doc["id"],
        json=dict(revision=doc["revision"], title=doc["title"], body=doc["body"], ai_override=False),
    ).raise_for_status()
    assert not clients[1].post("/bridge/knowledge-context/validate", json=refs).json()["valid"]
    assert clients[1].get(route).json() == []




@pytest.mark.parametrize("meanwhile", [False, True])
def test_worker_keeps_read_sources_valid_until_answer_then_applies(monkeypatch, tmp_path, meanwhile):
    import json
    import native_worker as task_execution
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    owner.put(
        "/api/knowledge-permissions",
        json=dict(collection="Work", allowed=True, edit_notes=True, revision=0),
    ).raise_for_status()
    doc = owner.post(
        "/api/documents",
        json=dict(title="Travel", body="Take the train", collection="Work"),
    ).json()
    job = owner.post(
        "/api/tasks",
        json=dict(prompt="Update my travel note", idempotency_key=str(uuid4())),
    ).json()
    def respond(t, *args):
        from test_taskexec_tools import call, value
        value(call(t["_native"], "lumen_notes_read", dict(id=doc["id"]), 2))
        value(call(t["_native"], "lumen_notes_propose_edit",
                   dict(id=doc["id"], revision=doc["revision"], title="Travel", body="Take the bus"), 3))
        # The change waits for the end of the run: what the run read stays as it was until it answered.
        assert owner.get("/api/documents/" + doc["id"]).json()["body"] == "Take the train"
        if meanwhile:
            owner.patch("/api/documents/" + doc["id"],
                        json=dict(revision=1, title="Travel", body="Book a seat\n\nTake the train")).raise_for_status()
        return "The note change is prepared."

    monkeypatch.setattr(task_execution, "respond", respond)
    task_execution.execute(job["id"])
    result = owner.get("/api/tasks/" + job["id"]).json()
    changes = owner.get("/api/tasks/" + job["id"] + "/proposals").json()
    assert result["state"] == "completed", result
    assert changes[0]["state"] == "applied" and changes[0]["applied_automatically"]
    # What she wrote into the note meanwhile ends nothing and stays beside the change.
    assert owner.get("/api/documents/" + doc["id"]).json()["body"] == ("Book a seat\n\n" if meanwhile else "") + "Take the bus"


pytestmark = pytest.mark.usefixtures("isolated_database")
