"""Paired approval previews are tied to the actual readable task and capability."""

from uuid import uuid4

from server.db import connection
from test_auth import account
from test_proposals import proposal
from test_rust_api import rust_server as rust_server


def device(owner, permissions):
    row = owner.post("/api/devices", json={"name": "Approval tests", "capabilities": permissions}).json()
    return row, {"Authorization": "Bearer " + row["token"]}


def test_native_approval_preview_matches_original_and_needs_separate_grant(rust_server):
    owner, user = account()
    change = proposal(owner, user)
    row, headers = device(owner, ["tasks"])
    path = "/bridge/tasks/" + str(change["task_id"]) + "/approvals"
    answer = rust_server.get(path, headers=headers)
    assert answer.status_code == 200, answer.text
    assert answer.json() == []
    owner.put(
        "/api/devices/" + row["id"] + "/permissions", json={"capabilities": ["tasks", "approvals"]}
    ).raise_for_status()
    answer = rust_server.get(path, headers=headers)
    assert answer.status_code == 200, answer.text
    assert answer.json() == owner.get(path, headers=headers).json()
    assert answer.json()[0]["body"] == change["body"]
    with connection() as db:
        assert (
            db.execute("SELECT state FROM proposals WHERE id=%s", (change["id"],)).fetchone()["state"]
            == "pending"
        )


def test_native_approval_preview_hides_other_tasks_and_revoked_device(rust_server):
    owner, user = account()
    change = proposal(owner, user)
    other, _ = account()
    row, headers = device(other, ["tasks", "approvals"])
    path = "/bridge/tasks/" + str(change["task_id"]) + "/approvals"
    assert rust_server.get(path, headers=headers).status_code == 404
    assert rust_server.get("/bridge/tasks/" + str(uuid4()) + "/approvals", headers=headers).status_code == 404
    assert rust_server.get(path).status_code == 401
    owner_device, headers = device(owner, ["tasks", "approvals"])
    owner.delete("/api/devices/" + owner_device["id"]).raise_for_status()
    assert rust_server.get(path, headers=headers).status_code == 401


def test_native_approval_preview_excludes_expired_or_closed_proposals(rust_server):
    owner, user = account()
    change = proposal(owner, user)
    _, headers = device(owner, ["tasks", "approvals"])
    path = "/bridge/tasks/" + str(change["task_id"]) + "/approvals"
    assert len(rust_server.get(path, headers=headers).json()) == 1
    with connection() as db:
        db.execute("UPDATE proposals SET expires=now()-interval '1 second' WHERE id=%s", (change["id"],))
    assert rust_server.get(path, headers=headers).json() == []

    with connection() as db:
        db.execute(
            "UPDATE proposals SET expires=now()+interval '1 hour',state='revoked' WHERE id=%s",
            (change["id"],),
        )
    assert rust_server.get(path, headers=headers).json() == []


def test_native_approval_preview_includes_only_live_service_calls(rust_server, monkeypatch):
    from test_service_access import setup_service
    from server.data_ownership import DataOwner

    owner, user, service = setup_service(monkeypatch, always=True)
    change = proposal(owner, user)
    call = uuid4()
    with connection() as db:
        revision = db.execute("SELECT revision FROM service_access WHERE id=%s", (service["id"],)).fetchone()[
            "revision"
        ]
        db.execute(
            "INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,task_id,task_generation) VALUES(%s,%s,%s,%s,%s,'status','{}',%s,1)",
            (call, service["id"], user["id"], DataOwner(user["id"]), revision, change["task_id"]),
        )
    _, headers = device(owner, ["tasks", "approvals"])
    path = "/bridge/tasks/" + str(change["task_id"]) + "/approvals"
    actual = rust_server.get(path, headers=headers)
    assert actual.status_code == 200, actual.text
    assert actual.json() == owner.get(path, headers=headers).json()
    assert [r["kind"] for r in actual.json()] == ["proposal", "call"]
    with connection() as db:
        db.execute("UPDATE service_access SET revoked=true WHERE id=%s", (service["id"],))
    assert [r["kind"] for r in rust_server.get(path, headers=headers).json()] == ["proposal"]
