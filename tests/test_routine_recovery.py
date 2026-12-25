from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor
from test_auth import account
from database import connection
from native_worker import routine_tick as tick
from native_worker import execute
from accounts import no_quiet
def routine():
    client, user = account()
    no_quiet(user)
    body = dict(
        name="日本語 · Überprüfung",
        trigger="schedule",
        cron="30 2 * * *",
        timezone="Europe/Zurich",
    )
    response = client.post("/api/routines", json=body)
    assert response.status_code == 200
    row = response.json()
    assert (
        client.patch("/api/routines/" + row["id"], json={"enabled": True, "revision": 1}).status_code == 200
    )
    return client, user, row, body


def test_dst_duplicate_slot_two_schedulers_and_pause_before_execution(isolated_database):
    client, user, row, body = routine()
    # 02:30 occurs twice in Zurich on 25 October 2026.
    first = datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc)
    with connection() as db:
        db.execute("UPDATE routines SET next_run=%s WHERE id=%s", (first, row["id"]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: tick(first), range(2)))
    with connection() as db:
        jobs = db.execute("SELECT id FROM tasks WHERE routine_id=%s", (row["id"],)).fetchall()
        assert len(jobs) == 1
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (jobs[0]["id"],))
        db.execute("UPDATE routines SET next_run=%s WHERE id=%s", (first + timedelta(hours=1), row["id"]))
    tick(first + timedelta(hours=1))
    with connection() as db:
        assert (
            db.execute("SELECT count(*) AS n FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()["n"]
            == 1
        )
        db.execute("UPDATE routines SET next_run=%s WHERE id=%s", (first + timedelta(days=1), row["id"]))
    tick(first + timedelta(days=1))
    with connection() as db:
        pending = db.execute(
            "SELECT id FROM tasks WHERE routine_id=%s AND state='queued'", (row["id"],)
        ).fetchone()
    assert (
        client.patch("/api/routines/" + row["id"], json={"enabled": False, "revision": 1}).status_code == 409
    )
    assert (
        client.patch("/api/routines/" + row["id"], json={"enabled": False, "revision": 2}).status_code == 200
    )
    execute(str(pending["id"]))
    with connection() as db:
        job = db.execute(
            "SELECT state,result,artifact_id FROM tasks WHERE id=%s", (pending["id"],)
        ).fetchone()
    assert job["state"] == "failed" and not job["result"] and not job["artifact_id"]


def test_preview_has_no_effect_and_edit_invalidates_old_revision(isolated_database):
    client, user, row, body = routine()
    for _ in range(2):
        result = client.post("/api/routines/preview", json=body)
        assert result.status_code == 200 and result.json()["writes"] is False
        assert len(result.json()["next_runs"]) == 3
    with connection() as db:
        assert not db.execute("SELECT 1 FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()
    changed = client.put("/api/routines/" + row["id"], json={**body, "revision": 2, "name": "Edited"})
    assert changed.status_code == 200 and changed.json()["revision"] == 3 and not changed.json()["enabled"]
    assert client.put("/api/routines/" + row["id"], json={**body, "revision": 2}).status_code == 409
    other, _ = account()
    assert other.post("/api/routines/preview", json=body).status_code == 200
    assert other.put("/api/routines/" + row["id"], json={**body, "revision": 3}).status_code == 404
