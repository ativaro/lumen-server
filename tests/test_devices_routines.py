from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from datetime import datetime, timezone
from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
from native_worker import routine_tick as tick
from native_worker import execute
from test_auth import account
from accounts import no_quiet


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


def test_routine_durable_and_deduplicated(isolated_database, monkeypatch):
    def respond(task, context, check, progress):
        check()
        return "Ein offener Punkt."

    monkeypatch.setattr("native_worker.respond", respond)
    a, user = account()
    no_quiet(a)
    created = a.post(
        "/api/routines",
        json={
            "name": "Digest",
            "kind": "assistant",
            "prompt": "Prüfe, was offen ist.",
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
        assert db.execute("SELECT state,result FROM tasks WHERE id=%s", (tasks[0]["id"],)).fetchone() == dict(state="completed", result="Ein offener Punkt.")
        assert (
            db.execute("SELECT count(*) AS n FROM notifications WHERE user_id=%s", (user["id"],)).fetchone()[
                "n"
            ]
            == 0  # the run answers; it tells the person only if the model uses the tool (tests/test_taskexec_routine.py)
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
            == 0  # the run answers; it tells the person only if the model uses the tool (tests/test_taskexec_routine.py)
        )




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
