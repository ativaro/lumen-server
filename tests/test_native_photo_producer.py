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
    with tempfile.TemporaryDirectory() as models:
        for name in ("shape_predictor_5_face_landmarks.dat", "dlib_face_recognition_resnet_model_v1.dat",
                     "open_clip_model.safetensors"):
            Path(models, name).touch()
        return native_worker.step("photos", {
            "LUMEN_PHOTO_AI_PYTHON": sys.executable if analysis else "/nonexistent/python",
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
    assert len(rows) == len({r["actor_id"] for r in rows}) == 2
    assert all(r["dismissed"] and r["kind"] == "photo_process" for r in rows)
    from task_oracle import NewTask
    from task_oracle import submit
    for row in rows:
        replay = submit(NewTask(data_owner=row["data_owner"], kind=row["kind"], media_file=row["media_file"],
            prompt=row["prompt"], idempotency_key=row["idempotency_key"], photo_background=True), {"id": row["actor_id"]})
        assert replay["id"] == row["id"] and replay["request_hash"] == row["request_hash"]
    assert not produce()
    tick()
    assert len(attempts()) == 2
    for row in rows:
        execute(str(row["id"]))
    assert produce()
    assert len(attempts()) == 4


def test_native_producer_honors_the_scheduler_lock_and_operator_hold(monkeypatch):
    client, user = account()
    upload(client, private_owner(user))
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249053)")
        assert not produce()
    assert not attempts()
    monkeypatch.setenv("LUMEN_PHOTO_PREVIEWS", "false")
    assert not produce() and not attempts()


