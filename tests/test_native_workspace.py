"""Paired native clients retain web project and device authority boundaries."""

from uuid import uuid4
from test_auth import account
from test_project_sync import paired
from test_projects import create, save
from server.db import connection


def test_native_projects_reuse_runs_schedules_and_scopes(isolated_database):
    owner, user = account()
    reader, person = account()
    client, device = paired(owner, ["projects", "tasks"])
    denied, _ = paired(owner, ["projects"])
    space = owner.post("/api/workspaces", json={"title": "Connected room"}).json()["id"]
    parent = create(owner, space, space, "Work")
    item = create(owner, space, parent["id"], "Review", "automation")
    item = save(owner, space, item, goal="Summarize the project", interval_minutes=60).json()
    path = f"/bridge/projects/{space}"
    assert denied.get(path + "/activity").status_code == 403
    state = client.get(path + "/activity").json()
    assert state["members"][0]["role"] == "manager"
    assert state["notes"] == [] and state["files"] == []
    run = path + f"/items/{item['id']}/runs"
    payload = {"revision": item["revision"], "request_id": str(uuid4())}
    first = client.post(run, json=payload)
    assert first.status_code == 200, first.text
    task = first.json()
    assert client.post(run, json=payload).json()["id"] == task["id"]
    assert len(client.get(run).json()) == 1
    wrong = f"/bridge/projects/{user['workspace_id']}/tasks/{task['id']}/cancel"
    assert client.post(wrong, json={}).status_code == 404
    cancelled = client.post(path + f"/tasks/{task['id']}/cancel", json={}).json()
    assert cancelled["state"] == "cancelled"
    schedule = path + f"/items/{item['id']}/automation"
    body = {"revision": item["revision"], "routine_revision": 0, "enabled": True}
    result = client.post(schedule, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["enabled"]
    assert client.post(schedule, json=body).status_code == 409
    assert (
        client.post(
            schedule, json={**body, "enabled": False, "routine_revision": result.json()["revision"]}
        ).json()["enabled"]
        is False
    )
    rerun = path + f"/tasks/{task['id']}/rerun"
    replay = {"revision": cancelled["revision"], "request_id": str(uuid4())}
    next_run = client.post(rerun, json=replay)
    assert next_run.status_code == 200, next_run.text
    assert client.post(rerun, json=replay).json()["id"] == next_run.json()["id"]
    owner.post(
        "/api/documents",
        json={"workspace_id": space, "title": "Shared material", "body": "Private full note"},
    )
    assert client.get(path + "/activity").json()["notes"] == []
    with_notes, _ = paired(owner, ["projects", "tasks", "notes"])
    material = with_notes.get(path + "/activity").json()["notes"][0]
    assert material["title"] == "Shared material" and "body" not in material
    owner.post(f"/api/workspaces/{space}/members", json={"email": person["email"], "role": "reader"})
    r, _ = paired(reader, ["projects", "tasks"])
    assert r.get(path + "/activity").status_code == 200
    assert r.post(run, json=payload).status_code == 403
    assert r.post(schedule, json=body).status_code == 403
    assert r.post(path + f"/tasks/{task['id']}/cancel", json={}).status_code == 403
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device["id"],))
    assert client.get(path + "/activity").status_code == 403


def test_native_device_receipts_and_revocation(isolated_database):
    owner, _ = account()
    stranger, _ = account()
    native, source = paired(owner, ["device_control"])
    denied, _ = paired(owner, ["system_read", "manage"])
    target = owner.post(
        "/api/devices", json={"name": "Read target", "capabilities": ["desktop", "system_read"]}
    ).json()
    assert denied.get("/bridge/management").status_code == 403
    rows = native.get("/bridge/management").json()
    row = next(d for d in rows if d["id"] == target["id"])
    assert row["operations"] == ["services", "update-check"]
    payload = {"request_id": str(uuid4()), "devices": [target["id"]], "operation": "services"}
    result = native.post("/bridge/management", json=payload)
    assert result.status_code == 200, result.text
    assert (
        native.post("/bridge/management", json=payload).json()["actions"][0]["id"]
        == result.json()["actions"][0]["id"]
    )
    assert native.get("/bridge/management/" + payload["request_id"]).status_code == 200
    s, _ = paired(stranger, ["device_control"])
    assert s.get("/bridge/management/" + payload["request_id"]).status_code == 404
    assert s.post("/bridge/management", json={**payload, "request_id": str(uuid4())}).status_code == 403
    assert (
        native.post(
            "/bridge/management", json={**payload, "request_id": str(uuid4()), "operation": "restart-watch"}
        ).status_code
        == 403
    )
    assert (
        native.post(f"/bridge/management/{target['id']}/wake", json={"request_id": str(uuid4())}).status_code
        == 403
    )
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (source["id"],))
    assert native.get("/bridge/management/" + payload["request_id"]).status_code == 403
