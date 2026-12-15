"""Paired native clients retain web project and device authority boundaries."""

from uuid import uuid4
from test_auth import account
from test_project_sync import paired
from test_projects import collection
from database import connection


def test_native_projects_keep_activity_scopes(isolated_database):
    owner, user = account()
    reader, person = account()
    client, device = paired(owner, ["projects", "tasks"])
    denied, _ = paired(owner, ["projects"])
    space = collection(owner, "Connected project")['id']
    path = f"/bridge/projects/{space}"
    assert denied.get(path + "/activity").status_code == 403
    activity = client.get(path + "/activity")
    assert activity.status_code == 200, activity.text
    state = activity.json()
    assert state["members"][0]["role"] == "manager"
    assert state['members'] == owner.get('/api/project-collections/' + space + '/members').json()['items']
    assert state["notes"] == [] and state["files"] == []
    note = owner.post(
        "/api/documents",
        json={"title": "Shared material", "body": "Private full note"},
    ).json()
    project = owner.get('/api/project-collections/' + space).json()['project']
    linked = owner.post('/api/project-collections/' + space + '/links', json={
        'revision': project['revision'], 'kind': 'note', 'resource_id': note['id']})
    assert linked.status_code == 200, linked.text
    assert client.get(path + "/activity").json()["notes"] == []
    with_notes, _ = paired(owner, ["projects", "tasks", "notes"])
    material = with_notes.get(path + "/activity").json()["notes"][0]
    assert material["title"] == "Shared material" and "body" not in material
    project = owner.get('/api/project-collections/' + space).json()['project']
    member = owner.put('/api/project-collections/' + space + '/members', json={
        'revision': project['revision'], 'email': person['email'], 'role': 'reader'})
    assert member.status_code == 200, member.text
    r, _ = paired(reader, ["projects", "tasks"])
    activity = r.get(path + "/activity")
    assert activity.status_code == 200, activity.text
    assert activity.json()['members'] == reader.get('/api/project-collections/' + space + '/members').json()['items']
    assert {row['id'] for row in activity.json()['members']} == {str(user['id']),str(person['id'])}
    outsider, _ = account(); outside, _ = paired(outsider, ['projects', 'tasks'])
    assert outside.get(path + '/activity').status_code == 404
    assert outsider.get('/api/project-collections/' + space + '/members').status_code == 404
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=ARRAY['tasks'] WHERE id=%s", (device["id"],))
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
