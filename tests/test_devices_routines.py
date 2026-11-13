from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from datetime import datetime, timezone
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from server.routines import next_time
from native_worker import routine_tick as tick
from server.task_execution import execute
from test_auth import account


def test_pair_scopes_revocation_and_memories():
    a, user = account()
    b, other = account()
    paired = a.post("/api/devices", json={"name": "Desktop"})
    assert paired.status_code == 200, paired.text
    d = paired.json()
    device = TestClient(app, headers={"Authorization": "Bearer " + d["token"]})
    identity = device.get("/bridge/me")
    assert identity.status_code == 200, identity.text
    assert identity.json()["id"] == str(user["id"])
    assert (
        TestClient(app, headers={"Authorization": "Bearer " + d["backup_token"]})
        .get("/bridge/me")
        .status_code
        == 401
    )
    created = a.post(
        "/api/documents",
        json={
            "kind": "memory",
            "title": "Approved",
            "body": "test",
            "confirmed": True,
        },
    )
    assert created.status_code == 200, created.text
    note = created.json()
    synced = device.get("/bridge/sync")
    assert synced.status_code == 200, synced.text
    assert synced.json()["memories"][0]["id"] == note["id"]
    changed = a.patch(
        "/api/documents/" + note["id"],
        json={"title": "Private", "body": "", "revision": 1, "confirmed": False},
    )
    assert changed.status_code == 200, changed.text
    synced = device.get("/bridge/sync")
    assert synced.status_code == 200, synced.text
    assert synced.json()["memories"] == []
    assert b.get("/api/devices").json() == []
    assert a.delete("/api/devices/" + d["id"]).status_code == 200
    assert device.get("/bridge/me").status_code == 401


def test_routine_durable_deduplicated_quiet(isolated_database, monkeypatch):
    def respond(task, context, check, progress):
        raise AssertionError("A summary must use the local note reader, not a model.")

    monkeypatch.setattr("server.task_execution.respond", respond)
    a, user = account()
    created = a.post(
        "/api/routines",
        json={
            "name": "Digest",
            "kind": "summary",
            "quiet_start": 0,
            "quiet_end": 0,
        },
    )
    assert created.status_code == 200, created.text
    r = created.json()
    assert not r["enabled"]
    enabled = a.patch("/api/routines/" + r["id"], json={"enabled": True, "revision": r["revision"]})
    assert enabled.status_code == 200, enabled.text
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
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (tasks[0]["id"],)).fetchone()["state"] == "completed"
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
    assert new is not None
    execute(str(new["id"]))
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (new["id"],)).fetchone()["state"] == "completed"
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
    paired_one = a.post("/api/devices", json={"name": "One"})
    paired_two = a.post("/api/devices", json={"name": "Two"})
    assert paired_one.status_code == 200, paired_one.text
    assert paired_two.status_code == 200, paired_two.text
    one, two = paired_one.json(), paired_two.json()
    first = TestClient(app, headers={"Authorization": "Bearer " + one["token"]})
    second = TestClient(app, headers={"Authorization": "Bearer " + two["token"]})
    with connection() as db:
        n = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title) VALUES (%s,%s,%s) RETURNING id",
            (user["id"], user["data_owner"], "Test notice"),
        ).fetchone()["id"]
        foreign = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title) VALUES (%s,%s,%s) RETURNING id",
            (other["id"], other["data_owner"], "Private"),
        ).fetchone()["id"]
    assert first.post("/bridge/ack", json={"notification_id": foreign}).status_code == 404
    assert first.post("/bridge/ack", json={"notification_id": n}).status_code == 200
    assert first.get("/bridge/sync").json()["notifications"] == []
    assert second.get("/bridge/sync").json()["notifications"][0]["id"] == n


def test_memory_pages_do_not_silently_truncate():
    from uuid import uuid4

    a, user = account()
    paired = a.post("/api/devices", json={"name": "Paged"})
    assert paired.status_code == 200, paired.text
    device = paired.json()
    with connection() as db:
        with db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO documents(id,data_owner,author_id,kind,title,body,confirmed) VALUES (%s,%s,%s,'memory','Test','Body',true)",
                [(uuid4(), user["data_owner"], user["id"]) for _ in range(101)],
            )
    client = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    first = client.get("/bridge/sync").json()
    second = client.get("/bridge/sync", params={"after": first["memory_cursor"]}).json()
    assert len(first["memories"]) == 100 and len(second["memories"]) == 1 and second["memory_cursor"] is None
