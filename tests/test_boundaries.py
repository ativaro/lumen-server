from test_auth import account
from server.db import connection
from uuid import uuid4


def test_search_and_device_target_cannot_cross_user():
    a, u = account()
    b, v = account()
    marker = "private-" + uuid4().hex
    b.post(
        "/api/documents", json={"workspace_id": str(v["workspace_id"]), "title": marker, "body": "private"}
    )
    assert a.get("/api/search", params={"workspace": str(u["workspace_id"]), "q": marker}).json() == []
    assert a.get("/api/search", params={"workspace": str(v["workspace_id"]), "q": marker}).status_code == 403
    device = b.post("/api/devices", json={"name": "Other desktop"}).json()
    assert (
        a.post(
            "/api/tasks",
            json={
                "workspace_id": str(u["workspace_id"]),
                "target": device["id"],
                "prompt": "test",
                "idempotency_key": str(uuid4()),
            },
        ).status_code
        == 403
    )


def test_role_revocation_stops_queued_work():
    from server.worker import execute

    a, u = account()
    b, v = account()
    space = a.post("/api/workspaces", json={"title": "Shared test"}).json()["id"]
    a.post("/api/workspaces/" + space + "/members", json={"email": v["email"], "role": "editor"})
    task = b.post(
        "/api/tasks",
        json={"workspace_id": space, "prompt": "test", "kind": "summary", "idempotency_key": str(uuid4())},
    ).json()
    a.delete("/api/workspaces/" + space + "/members/" + str(v["id"]))
    execute(task["id"])
    with connection() as db:
        row = db.execute("SELECT state,result FROM tasks WHERE id=%s", (task["id"],)).fetchone()
    assert row["state"] == "failed" and not row["result"]
    assert b.get("/api/tasks/" + task["id"]).status_code == 404


def test_private_backup_reports_cannot_be_published_into_shared_workspaces():
    from server.worker import execute

    a, u = account()
    space = a.post("/api/workspaces", json={"title": "Shared test"}).json()["id"]
    assert (
        a.post(
            "/api/tasks",
            json={
                "workspace_id": space,
                "kind": "backup_check",
                "prompt": "Report",
                "idempotency_key": str(uuid4()),
            },
        ).status_code
        == 403
    )
    assert (
        a.post(
            "/api/routines",
            json={
                "workspace_id": space,
                "kind": "backup_check",
                "name": "Backup report",
            },
        ).status_code
        == 403
    )
    assert (
        a.post(
            "/api/tasks",
            json={
                "workspace_id": str(u["workspace_id"]),
                "kind": "backup_check",
                "prompt": "Report",
                "idempotency_key": str(uuid4()),
            },
        ).status_code
        == 200
    )
    # Also reject a job queued before this policy was installed.
    legacy = a.post(
        "/api/tasks",
        json={
            "workspace_id": space,
            "kind": "summary",
            "prompt": "Old report",
            "idempotency_key": str(uuid4()),
        },
    ).json()
    with connection() as db:
        db.execute("UPDATE tasks SET kind='backup_check' WHERE id=%s", (legacy["id"],))
    execute(legacy["id"])
    result = a.get("/api/tasks/" + legacy["id"]).json()
    assert result["state"] == "failed" and not result["result"]
