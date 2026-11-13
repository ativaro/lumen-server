from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from datetime import datetime, timezone
from test_auth import account
from server.db import connection
from native_worker import routine_tick as tick
from server.task_execution import execute
def test_event_burst_coalesces_and_own_results_do_not_loop(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr("server.task_execution.respond", lambda *args: '{"summary":"Keine Änderung","findings":[]}')
    a, user = account()
    b, other = account()
    routine = a.post(
        "/api/routines",
        json=dict(
            name="Burst",
            trigger="document.changed",
            quiet_start=0,
            quiet_end=0,
        ),
    ).json()
    a.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": 1})
    for i in range(6):
        a.post(
            "/api/documents",
            json=dict(title="Note " + str(i), body="content"),
        )

    def due():
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine["id"],))
        tick(datetime.now(timezone.utc))

    due()
    due()
    with connection() as db:
        jobs = db.execute("SELECT id FROM tasks WHERE routine_id=%s", (routine["id"],)).fetchall()
    assert len(jobs) == 1
    execute(str(jobs[0]["id"]))
    b.post(
        "/api/documents",
        json=dict(title="Foreign", body="unrelated"),
    )
    due()
    with connection() as db:
        assert (
            db.execute("SELECT count(*) AS n FROM tasks WHERE routine_id=%s", (routine["id"],)).fetchone()[
                "n"
            ]
            == 1
        )
