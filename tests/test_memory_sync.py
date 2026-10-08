from uuid import uuid4
from fastapi.testclient import TestClient
from server.app import app
from test_auth import account


def paired(owner, capabilities):
    device = owner.post(
        "/api/devices", json=dict(name="Synthetic memory client", capabilities=capabilities)
    ).json()
    return TestClient(app, headers={"Authorization": "Bearer " + device["token"]}), device


def test_replication_has_own_permission_and_never_inherits_ai_consent(isolated_database):
    owner, user = account()
    other, _ = account()
    first, device = paired(owner, ["memory_sync"])
    second, _ = paired(owner, ["memory_sync"])
    legacy, _ = paired(owner, ["memory"])
    foreign, _ = paired(other, ["memory_sync"])
    identity = str(uuid4())
    path = "/bridge/memories/" + identity
    change = dict(
        operation_id=str(uuid4()),
        revision=0,
        title="Language",
        body="日本語で答えてください。",
        metadata=dict(kind="preference", evidence="日本語で答えてください。"),
    )
    assert legacy.get("/bridge/memories").status_code == 403
    assert legacy.post(path, json=change).status_code == 403
    assert "memory_sync_v1" in first.get("/bridge/me").json()["sync_features"]
    saved = first.post(path, json=change)
    assert saved.status_code == 200, saved.text
    assert saved.json()["applied"] and not saved.json()["memory"]["confirmed"]
    assert legacy.get("/bridge/sync").json()["memories"] == []
    page = second.get("/bridge/memories").json()
    assert page["user_id"] == str(user["id"]) and page["workspace_id"] == str(user["workspace_id"])
    assert [r["id"] for r in page["items"]] == [identity]
    assert second.get("/bridge/memories", params={"after": page["cursor"]}).json()["items"] == []
    assert first.get("/bridge/memories", params={"after": page["cursor"] + 10000}).status_code == 409
    assert foreign.get(path).status_code == 404
    assert foreign.post(path, json=change).status_code == 409
    assert first.post(path, json={**change, "confirmed": True}).status_code == 422
    approved = owner.patch(
        "/api/documents/" + identity,
        json=dict(revision=1, title=change["title"], body=change["body"], confirmed=True),
    )
    assert approved.status_code == 200
    edited = first.post(
        path, json={**change, "operation_id": str(uuid4()), "revision": 2, "body": "短く答えてください。"}
    )
    assert edited.status_code == 200 and not edited.json()["memory"]["confirmed"]
    assert second.get(path).json()["revision"] == 3
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []}).raise_for_status()
    assert first.get(path).status_code == 403


def test_retry_conflicts_and_tombstones_preserve_current_revision(isolated_database):
    owner, _ = account()
    first, _ = paired(owner, ["memory_sync"])
    second, _ = paired(owner, ["memory_sync"])
    identity = str(uuid4())
    path = "/bridge/memories/" + identity
    original = dict(operation_id=str(uuid4()), revision=0, title="Database", body="PostgreSQL")
    first.post(path, json=original).raise_for_status()
    retry = first.post(path, json=original).json()
    assert retry["applied"] and retry["replayed"] and retry["revision"] == 1
    assert first.post(path, json={**original, "body": "different intent"}).status_code == 409
    edit = {**original, "operation_id": str(uuid4()), "revision": 1, "body": "SQLite"}
    first.post(path, json=edit).raise_for_status()
    stale = {**original, "operation_id": str(uuid4()), "revision": 1, "body": "MariaDB"}
    conflict = second.post(path, json=stale).json()
    assert not conflict["applied"] and conflict["memory"]["body"] == "SQLite"
    deletion = {**original, "operation_id": str(uuid4()), "revision": 2, "deleted": True}
    deleted = first.post(path, json=deletion).json()
    assert deleted["applied"] and deleted["memory"]["deleted"] and not deleted["memory"]["body"]
    restored = second.post(path, json={**original, "operation_id": str(uuid4()), "revision": 3}).json()
    assert not restored["applied"] and restored["memory"]["deleted"]
    old_retry = first.post(path, json=original).json()
    assert old_retry["revision"] == 1 and old_retry["memory"]["deleted"]
    assert second.get("/bridge/memories").json()["items"][0]["deleted"]


def test_cursor_pagination_does_not_skip_changed_entries(isolated_database):
    from server.content import event
    from server.db import connection

    owner, user = account()
    native, _ = paired(owner, ["memory_sync"])
    with connection(user["id"]) as db:
        for index in range(102):
            identity = uuid4()
            db.execute(
                "INSERT INTO documents(id,workspace_id,author_id,kind,title,body) VALUES(%s,%s,%s,'memory',%s,'synthetic')",
                (identity, user["workspace_id"], user["id"], str(index)),
            )
            event(
                db,
                user["workspace_id"],
                "document.changed",
                dict(id=str(identity), kind="memory", revision=1),
            )
    first = native.get("/bridge/memories").json()
    assert len(first["items"]) == 100 and first["more"]
    second = native.get("/bridge/memories", params={"after": first["cursor"]}).json()
    assert len(second["items"]) == 2 and not second["more"]
    assert len({r["id"] for r in first["items"] + second["items"]}) == 102
