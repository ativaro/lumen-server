from uuid import uuid4

from test_auth import account
from test_memory_sync import paired
from server.db import connection
from server.memory_retrieval import memories


def imported(owner, title="Synthetic preference"):
    device, _ = paired(owner, ["memory_sync"])
    identity = str(uuid4())
    result = device.post("/bridge/memories/" + identity, json=dict(
        operation_id=str(uuid4()), revision=0, title=title, body="Prefer concise answers",
        metadata=dict(kind="preference", automatic=True, evidence="concise"),
    ))
    result.raise_for_status()
    return result.json()["memory"], device


def consent(client, rows, confirmed=True):
    return client.post("/api/memory/permissions", json=dict(
        confirmed=confirmed, items=[dict(id=r["id"], revision=r["revision"]) for r in rows],
    ))


def test_review_is_explicit_atomic_private_and_preserves_learning():
    owner, user = account()
    other, _ = account()
    first, device = imported(owner)
    second, _ = imported(owner, "Second preference")
    review = owner.get("/api/memory/review").json()
    assert review["pending"] == 2 and review["available"] == 0
    assert owner.get("/api/memory/review?include_items=false").json()["items"] == []
    assert {r["id"] for r in review["items"]} == {first["id"], second["id"]}
    assert other.get("/api/memory/review").json()["items"] == []
    assert consent(other, [first]).status_code == 409
    assert consent(device, [first]).status_code in (401, 403)
    assert consent(owner, [first, dict(second, revision=99)]).status_code == 409
    assert not owner.get("/api/documents/" + first["id"]).json()["confirmed"]
    assert consent(owner, [first, first]).status_code == 422
    assert consent(owner, [first, second]).status_code == 200
    approved = owner.get("/api/documents/" + first["id"]).json()
    assert approved["confirmed"] and approved["memory_meta"] == first["memory_meta"]
    assert owner.get("/api/memory/review").json()["pending"] == 0
    with connection(user["id"]) as db:
        assert len(memories(db, "", browse=True)) == 2
    assert consent(owner, [approved], False).status_code == 200
    with connection(user["id"]) as db:
        assert len(memories(db, "", browse=True)) == 1


def test_permission_only_edit_preserves_automatic_but_text_edit_protects_manual():
    owner, _ = account()
    entry, _ = imported(owner)
    def edit(row, **changes):
        response = owner.patch("/api/documents/" + row["id"], json=dict(
            title=row["title"], body=row["body"], revision=row["revision"], confirmed=True, **changes,
        ))
        response.raise_for_status()
        return response.json()
    approved = edit(entry)
    assert approved["memory_meta"]["automatic"]
    changed = owner.patch("/api/documents/" + entry["id"], json=dict(
        title=entry["title"], body="Manual text", revision=approved["revision"], confirmed=True,
    )).json()
    assert not changed["memory_meta"]["automatic"]


def test_sync_content_change_requires_new_review_and_forgetting_cannot_be_approved():
    owner, _ = account()
    row, device = imported(owner)
    consent(owner, [row]).raise_for_status()
    updated = device.post("/bridge/memories/" + row["id"], json=dict(
        operation_id=str(uuid4()), revision=2, title=row["title"], body="Now detailed answers",
    )).json()["memory"]
    assert not updated["confirmed"]
    assert owner.get("/api/memory/review").json()["pending"] == 1
    assert consent(owner, [row]).status_code == 409
    consent(owner, [updated]).raise_for_status()
    owner.delete("/api/documents/" + row["id"], params=dict(revision=4)).raise_for_status()
    assert owner.get("/api/memory/review").json()["pending"] == 0
    assert consent(owner, [dict(updated, revision=5)]).status_code == 409


def test_desktop_learning_sync_review_recall_correction_and_forget(tmp_path, monkeypatch):
    import json
    import os
    import pytest
    from pathlib import Path
    from fastapi.testclient import TestClient
    from gateway_app import app
    from server.memory_learner import learn
    from test_memory_learner import completed, submit

    source = Path(os.getenv("LUMEN_DESKTOP_FILES", str(Path(__file__).resolve().parents[2] / "lumen-search-qml/files")))
    if not (source / "memory_sync.py").is_file():
        pytest.skip("Desktop sources required; set LUMEN_DESKTOP_FILES to their files directory")
    monkeypatch.syspath_prepend(str(source))
    monkeypatch.syspath_prepend("/usr/lib/python3.14/site-packages")
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(tmp_path / "no-model"))
    from lumen_store import Store
    from lumen_memory import Memory
    import memory_sync as sync
    import lumen_connect as connector

    owner, user = account()
    native, device = paired(owner, ["memory_sync"])
    config = dict(server="https://memory.example.test", device_id=device["id"], token=device["token"])
    monkeypatch.setattr(connector, "read_config", lambda: config)
    # This case qualifies deliberate offline learning plus optional replication.
    monkeypatch.setattr('knowledge_context.active',lambda store:None)
    def request(config, path, body=None, *, timeout=None):
        client = TestClient(app, headers={"Authorization": "Bearer " + config["token"]})
        try:
            response = client.get(path) if body is None else client.post(path, json=body)
            response.raise_for_status()
            return response.json()
        finally:
            client.close()
    monkeypatch.setattr(connector, "request", request)
    store = Store(tmp_path / "desktop")
    memory = Memory(store)
    memory.configure(True, True)
    sync.configure(store, True, connector.connection_scope(config))
    item = dict(title="回答", text="短く答える。", evidence="短く", kind="preference", scope="global")
    prepared = memory.prepare("短く", str(tmp_path))
    assert memory.apply([item], "短く", str(tmp_path), "Synthetic conversation", prepared["candidates"], prepared["revision"]) == 1
    assert sync.synchronize(store)["conflicts"] == 0
    entry = owner.get("/api/memory/review").json()["items"][0]
    settings = owner.get("/api/memory/preferences").json()
    owner.put("/api/memory/preferences", json=dict(settings, enabled=True, learn=True, automatic=True)).raise_for_status()
    with connection(user["id"]) as db:
        assert memories(db, "", browse=True) == []
    consent(owner, [entry]).raise_for_status()
    with connection(user["id"]) as db:
        assert str(memories(db, "", browse=True)[0]["id"]) == entry["id"]
    corrected = dict(item, path=entry["id"], text="詳しく答える。", evidence="詳しく", correction=True)
    monkeypatch.setattr("server.engine.respond", lambda task, *args: submit(task, [corrected]))
    learn(completed(owner, user, "詳しく"))
    current = owner.get("/api/documents/" + entry["id"]).json()
    assert current["body"] == corrected["text"] and current["memory_meta"]["correction"]
    from server.assistant_tools import lumen_memory_read
    task = dict(data_owner=user["data_owner"])
    assert lumen_memory_read(task, user, None, current["id"])["body"] == corrected["text"]
    assert sync.synchronize(store)["conflicts"] == 0
    copied = memory.scan()["notes"][0]
    assert copied["id"] == entry["id"] and corrected["text"] in copied["text"]
    assert memory.eligible(str(tmp_path)) == []
    memory.allow(copied["path"], copied["hash"], True)
    assert corrected["text"] in memory.prepare("回答", str(tmp_path))["context"]
    memory.forget(copied["path"], copied["hash"])
    sync.synchronize(store)
    with connection(user["id"]) as db:
        assert memories(db, "", browse=True) == []
    assert owner.get("/api/memory/review").json()["items"] == []
