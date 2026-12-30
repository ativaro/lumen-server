"""The private native producer uses real RLS, durable receipts and the existing worker."""
from pathlib import Path

import pytest
from photo_fixtures import private_owner
from database import connection
from test_auth import account
from test_photos import upload


@pytest.fixture(autouse=True)
def private_database(isolated_database,monkeypatch):
    from test_rust_access import rust_test_database_url
    monkeypatch.setenv("LUMEN_DATABASE_URL",rust_test_database_url())


def produce(*, analysis=False):
    """One native photo clock step; analysis readiness comes from the configured runtimes."""
    import sys
    import tempfile
    import native_worker
    from photo_fixtures import ANALYSIS_MODELS
    with tempfile.TemporaryDirectory() as models:
        for name in ANALYSIS_MODELS:
            Path(models, name).touch()
        return native_worker.step("photos", {
            "LUMEN_PHOTO_AI_BIN": sys.executable if analysis else "/nonexistent/lumen-photo-ai",
            "LUMEN_ONNX_RUNTIME": sys.executable,
            "LUMEN_PHOTO_MODELS": models})["created"]


def attempts():
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE photo_background ORDER BY created,id").fetchall()


def test_native_producer_is_globally_bounded_and_shares_python_receipts():
    from native_worker import execute
    from native_worker import photo_tick as tick
    for _ in range(3):
        client, user = account()
        upload(client, private_owner(user))
        upload(client, private_owner(user), "Next.png")
    assert produce()
    rows = attempts()
    from native_worker import step
    limit = min(3, step("photos")["places"])
    assert len(rows) == len({r["actor_id"] for r in rows}) == limit
    assert all(r["dismissed"] and r["kind"] == "photo_process" for r in rows)
    from task_oracle import NewTask
    from task_oracle import submit
    for row in rows:
        replay = submit(NewTask(data_owner=row["data_owner"], kind=row["kind"], media_file=row["media_file"],
            prompt=row["prompt"], idempotency_key=row["idempotency_key"], photo_background=True), {"id": row["actor_id"]})
        assert replay["id"] == row["id"] and replay["request_hash"] == row["request_hash"]
    assert not produce()
    tick()
    assert len(attempts()) == limit
    for row in rows:
        execute(str(row["id"]))
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM photos").fetchone()["n"] == 2 * limit
    assert produce() == (limit < 3)
    assert len(attempts()) == limit + min(limit, 3-limit)


def test_native_producer_honors_the_scheduler_lock_and_operator_hold(monkeypatch):
    client, user = account()
    upload(client, private_owner(user))
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249053)")
        assert not produce()
    assert not attempts()
    monkeypatch.setenv("LUMEN_PHOTO_PREVIEWS", "false")
    assert not produce() and not attempts()


