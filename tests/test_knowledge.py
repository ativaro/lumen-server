from uuid import uuid4

from fastapi.testclient import TestClient
from test_auth import account
from server.app import app
from server.worker import execute


def test_collections_paths_permissions_and_sync():
    owner, user = account()
    reader, person = account()
    space = owner.post("/api/workspaces", json={"title": "Notebook"}).json()["id"]
    owner.post(
        f"/api/workspaces/{space}/members", json={"email": person["email"], "role": "reader"}
    ).raise_for_status()
    route = "/api/note-collections?workspace=" + space
    for invalid in ("../secret", "/absolute", ".hidden", "a//b", "a/./b", "attachments", " a ", "a\\b"):
        assert owner.post(route, json={"collection": invalid}).status_code == 422, invalid
    assert owner.post(route, json={"collection": "Workshop"}).status_code == 200
    assert owner.get(route).json() == [{"name": "Workshop", "count": 0}]
    assert reader.get(route).json() == [{"name": "Workshop", "count": 0}]
    assert reader.post(route, json={"collection": "Denied"}).status_code == 403
    note = owner.post(
        "/api/documents", json={"workspace_id": space, "title": "Planning", "collection": "Workshop"}
    ).json()
    assert not note["ai_allowed"] and note["collection"] == "Workshop"
    assert note["note_path"].startswith("Workshop/") and note["updated"]
    assert owner.request("DELETE", route, json={"collection": "Workshop"}).status_code == 409
    assert reader.patch("/api/documents/" + note["id"], json={**note, "ai_allowed": True}).status_code == 403
    changed = owner.patch(
        "/api/documents/" + note["id"], json={**note, "collection": "", "ai_allowed": True}
    ).json()
    assert changed["collection"] == "" and "/" not in changed["note_path"] and changed["revision"] == 2
    assert owner.patch("/api/documents/" + note["id"], json=note).status_code == 409
    assert owner.get("/api/documents", params={"workspace": space, "collection": "Workshop"}).json() == []
    assert owner.request("DELETE", route, json={"collection": "Workshop"}).status_code == 200
    device = owner.post("/api/devices", json={"name": "Notebook", "capabilities": ["notes"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    synced = native.post(
        "/bridge/notes/" + note["id"] + "?workspace=" + space,
        json={
            "revision": 2,
            "title": "Planning",
            "body": "Desktop edit",
            "path": "Team/Workshop/Plan.md",
            "ai_allowed": False,
        },
    ).json()["note"]
    assert synced["ai_allowed"] and synced["collection"] == "Team/Workshop"
    assert {"name": "Team/Workshop", "count": 1} in owner.get(route).json()
    assert reader.request("DELETE", route, json={"collection": "Empty"}).status_code == 403
    assert (
        reader.get("/api/note-collections", params={"workspace": str(user["workspace_id"])}).status_code
        == 403
    )
    new_note = native.post(
        "/bridge/notes/" + str(uuid4()),
        json={"revision": 0, "title": "Local", "body": "Private", "ai_allowed": True},
    ).json()["note"]
    assert not new_note["ai_allowed"]  # Sync cannot silently grant model access.


def test_ai_permission_blocks_sources_and_revocation_preserves_explicit_copies(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    workspace = str(user["workspace_id"])
    private = owner.post(
        "/api/documents", json={"workspace_id": workspace, "title": "Private", "body": "PRIVATE_SECRET"}
    ).json()
    note = owner.post(
        "/api/documents", json={"workspace_id": workspace, "title": "Shared", "body": "APPROVED_TEXT"}
    ).json()
    ref = {"id": note["id"], "kind": "note", "revision": 1, "mode": "reference"}
    preview = "/api/context/preview?workspace=" + workspace

    def submit(**values):
        return owner.post(
            "/api/tasks",
            json={"workspace_id": workspace, "prompt": "Review", "idempotency_key": str(uuid4()), **values},
        )

    assert owner.post(preview, json=ref).status_code == 403
    assert submit(context_ids=[note["id"]]).status_code == 403
    assert submit(attachments=[ref]).status_code == 403
    proposal_task = submit(kind="summary").json()
    assert (
        owner.post(
            "/api/tasks/" + proposal_task["id"] + "/proposals",
            json={"document_id": note["id"], "document_revision": 1, "title": "Rewrite", "body": "Suggested"},
        ).status_code
        == 403
    )
    memory = owner.post(
        "/api/documents",
        json={"workspace_id": workspace, "kind": "memory", "title": "Unconfirmed", "body": "PRIVATE_MEMORY"},
    ).json()
    assert submit(context_ids=[memory["id"]]).status_code == 403
    routine = {"workspace_id": workspace, "name": "Review", "kind": "assistant", "source_ids": [note["id"]]}
    assert owner.post("/api/routines", json=routine).status_code == 403
    assert owner.get("/api/documents", params={"workspace": workspace, "ai_only": True}).json() == []
    note = owner.patch("/api/documents/" + note["id"], json={**note, "ai_allowed": True}).json()
    ref["revision"] = note["revision"]
    assert owner.post(preview, json=ref).json()["text"] == "APPROVED_TEXT"
    assert owner.post("/api/routines", json=routine).status_code == 200
    references = submit(attachments=[ref]).json()
    legacy = submit(context_ids=[note["id"]]).json()
    copied = submit(attachments=[{**ref, "mode": "copy"}]).json()
    summary = submit(kind="summary").json()
    execute(summary["id"])
    result = owner.get("/api/tasks/" + summary["id"]).json()
    assert (
        result["state"] == "completed"
        and "APPROVED_TEXT" in result["result"]
        and "PRIVATE_SECRET" not in result["result"]
    )
    device = owner.post("/api/devices", json={"name": "Execute"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    desktop = submit(target=device["id"], context_ids=[note["id"]]).json()
    owner.patch("/api/documents/" + note["id"], json={**note, "ai_allowed": False}).raise_for_status()
    assert owner.post("/api/routines/preview", json=routine).status_code == 403
    assert (
        native.post(
            "/bridge/tasks/" + desktop["id"] + "/claim",
            json={"generation": desktop["generation"], "revision": desktop["revision"]},
        ).status_code
        == 403
    )
    calls = []
    monkeypatch.setattr("server.worker.respond", lambda task, context, *args: calls.append(context) or '{"action":"answer","text":"Done"}')
    execute(references["id"])
    execute(legacy["id"])
    assert not calls
    for task in (references, legacy):
        assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    execute(copied["id"])
    assert owner.get("/api/tasks/" + copied["id"]).json()["state"] == "completed"
    assert "APPROVED_TEXT" in calls[0] and private["body"] not in calls[0]
