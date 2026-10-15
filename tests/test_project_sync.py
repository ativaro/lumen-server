from uuid import uuid4
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account


def paired(owner, caps):
    device = owner.post("/api/devices", json=dict(name="Projects fixture", capabilities=caps)).json()
    return TestClient(app, headers={"Authorization": "Bearer " + device["token"]}), device


def test_bidirectional_projects_replay_and_grants(isolated_database):
    owner, user = account()
    other, _ = account()
    client, device = paired(owner, ["projects"])
    denied, _ = paired(owner, [])
    assert denied.get("/bridge/projects").status_code == 403
    identity = str(uuid4())
    path = "/bridge/projects/" + identity
    assert client.post(path, json={"title": "Desktop project"}).status_code == 200
    assert client.post(path, json={"title": "Desktop project"}).status_code == 200
    listed = client.get("/bridge/projects").json()["items"]
    assert len([p for p in listed if p["id"] == identity]) == 1
    assert other.get("/api/projects/" + identity).status_code == 404
    # A project must not become another private account inbox used by device joins.
    assert "workspace_id" not in client.get("/bridge/me").json()
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM workspaces WHERE owner_id=%s", (user["id"],)).fetchone()["n"] == 1
    root = client.get(path).json()["project"]
    change = dict(revision=root["revision"], title="Renamed", notes="Desktop notes")
    changed = client.post(path + "/items/" + identity, json=change)
    assert changed.status_code == 200, changed.text
    assert (
        client.post(path + "/items/" + identity, json=change).json()["revision"] == changed.json()["revision"]
    )
    assert owner.get("/api/projects/" + identity).json()["project"]["title"] == "Renamed"
    child = str(uuid4())
    created = owner.post(
        "/api/projects/" + identity + "/items",
        json=dict(id=child, parent_id=identity, kind="initiative", title="Web initiative"),
    )
    assert created.status_code == 200, created.text
    assert client.get(path).json()["items"][0]["id"] == child
    stale = client.post(path + "/items/" + identity, json={**change, "notes": "Stale overwrite"})
    assert stale.status_code == 409
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device["id"],))
    assert client.get(path).status_code == 403
    assert client.post(path, json={"title": "No access"}).status_code == 403
