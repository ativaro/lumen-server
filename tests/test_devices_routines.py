from datetime import datetime, timezone
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from server.routines import tick, next_time
from server.worker import execute
from test_auth import account


def test_pair_scopes_revocation_and_memories():
    a, user = account()
    b, other = account()
    d = a.post("/api/devices", json={"name": "Desktop"}).json()
    device = TestClient(app, headers={"Authorization": "Bearer " + d["token"]})
    assert device.get("/bridge/me").json()["id"] == str(user["id"])
    assert (
        TestClient(app, headers={"Authorization": "Bearer " + d["backup_token"]})
        .get("/bridge/me")
        .status_code
        == 401
    )
    note = a.post(
        "/api/documents",
        json={
            "workspace_id": str(user["workspace_id"]),
            "kind": "memory",
            "title": "Approved",
            "body": "test",
            "confirmed": True,
        },
    ).json()
    assert device.get("/bridge/sync").json()["memories"][0]["id"] == note["id"]
    a.patch(
        "/api/documents/" + note["id"],
        json={"title": "Private", "body": "", "revision": 1, "confirmed": False},
    )
    assert device.get("/bridge/sync").json()["memories"] == []
    assert b.get("/api/devices").json() == []
    a.delete("/api/devices/" + d["id"])
    assert device.get("/bridge/me").status_code == 401


def test_routine_durable_deduplicated_quiet():
    a, user = account()
    r = a.post(
        "/api/routines",
        json={
            "workspace_id": str(user["workspace_id"]),
            "name": "Digest",
            "kind": "summary",
            "quiet_start": 0,
            "quiet_end": 0,
        },
    ).json()
    assert not r["enabled"]
    a.patch("/api/routines/" + r["id"], json={"enabled": True, "revision": r["revision"]})
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (r["id"],))
    tick()
    tick()
    with connection() as db:
        tasks = db.execute("SELECT id FROM tasks WHERE routine_id=%s", (r["id"],)).fetchall()
    assert len(tasks) == 1
    execute(str(tasks[0]["id"]))
    execute(str(tasks[0]["id"]))
    with connection() as db:
        assert (
            db.execute("SELECT count(*) AS n FROM notifications WHERE user_id=%s", (user["id"],)).fetchone()[
                "n"
            ]
            == 1
        )
        db.execute("UPDATE routines SET next_run=now()+interval '16 minutes' WHERE id=%s", (r["id"],))
    from datetime import timedelta

    tick(datetime.now(timezone.utc) + timedelta(minutes=17))
    with connection() as db:
        new = db.execute("SELECT id FROM tasks WHERE routine_id=%s AND state='queued'", (r["id"],)).fetchone()
    execute(str(new["id"]))
    with connection() as db:
        assert (
            db.execute("SELECT count(*) AS n FROM notifications WHERE user_id=%s", (user["id"],)).fetchone()[
                "n"
            ]
            == 1
        )


def test_schedule_timezone():
    r = {"trigger": "schedule", "cron": "0 9 * * *", "timezone": "Europe/Zurich"}
    result = next_time(r, datetime(2026, 3, 28, 12, tzinfo=timezone.utc))
    assert result.hour == 9 and result.utcoffset().total_seconds() == 7200


def test_notification_ack_is_per_device_and_cannot_ack_foreign_data():
    a, user = account()
    b, other = account()
    one = a.post("/api/devices", json={"name": "One"}).json()
    two = a.post("/api/devices", json={"name": "Two"}).json()
    first = TestClient(app, headers={"Authorization": "Bearer " + one["token"]})
    second = TestClient(app, headers={"Authorization": "Bearer " + two["token"]})
    with connection() as db:
        n = db.execute(
            "INSERT INTO notifications(user_id,workspace_id,title) VALUES (%s,%s,%s) RETURNING id",
            (user["id"], user["workspace_id"], "Test notice"),
        ).fetchone()["id"]
        foreign = db.execute(
            "INSERT INTO notifications(user_id,workspace_id,title) VALUES (%s,%s,%s) RETURNING id",
            (other["id"], other["workspace_id"], "Private"),
        ).fetchone()["id"]
    assert first.post("/bridge/ack", json={"notification_id": foreign}).status_code == 404
    assert first.post("/bridge/ack", json={"notification_id": n}).status_code == 200
    assert first.get("/bridge/sync").json()["notifications"] == []
    assert second.get("/bridge/sync").json()["notifications"][0]["id"] == n


def test_memory_pages_do_not_silently_truncate():
    from uuid import uuid4

    a, user = account()
    device = a.post("/api/devices", json={"name": "Paged"}).json()
    with connection() as db:
        with db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO documents(id,workspace_id,author_id,kind,title,body,confirmed) VALUES (%s,%s,%s,'memory','Test','Body',true)",
                [(uuid4(), user["workspace_id"], user["id"]) for _ in range(101)],
            )
    client = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    first = client.get("/bridge/sync").json()
    second = client.get("/bridge/sync", params={"after": first["memory_cursor"]}).json()
    assert len(first["memories"]) == 100 and len(second["memories"]) == 1 and second["memory_cursor"] is None
