"""The private native producer uses real RLS, durable receipts and the existing worker."""
import json
import os
from pathlib import Path
import subprocess

import pytest
from photo_fixtures import private_owner
from server.db import connection
from test_auth import account
from test_photos import upload


@pytest.fixture(autouse=True)
def private_database(isolated_database,monkeypatch):
    from test_rust_access import rust_test_database_url
    monkeypatch.setenv("LUMEN_DATABASE_URL",rust_test_database_url())


def produce(*, analysis=False):
    from server.desktop_app_session import origin
    from test_rust_access import rust_test_database_url
    binary = Path(os.environ["LUMEN_RUST_TOOL_BINARY"])
    result = subprocess.run([str(binary), "photo-produce"], input=json.dumps({"previews_ready": True, "analysis_ready": analysis}),
        text=True, capture_output=True, timeout=15, env={**os.environ, "LUMEN_ORIGIN": origin(), "LUMEN_DATABASE_URL": rust_test_database_url()})
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["created"]


def attempts():
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE photo_background ORDER BY created,id").fetchall()


def test_native_producer_is_globally_bounded_and_shares_python_receipts():
    from server.worker import execute
    from server.photo_previews import tick
    for _ in range(3):
        client, user = account()
        upload(client, private_owner(user))
        upload(client, private_owner(user), "Next.png")
    assert produce()
    rows = attempts()
    assert len(rows) == len({r["actor_id"] for r in rows}) == 2
    assert all(r["dismissed"] and r["kind"] == "photo_process" for r in rows)
    from server.jobs import NewTask, submit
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


def test_native_producer_analysis_rechecks_opt_out_and_uses_the_same_worker(monkeypatch):
    from server import photo_analysis, worker
    client, user = account()
    photo = upload(client, private_owner(user))
    assert produce()
    worker.execute(str(attempts()[0]["id"]))
    with connection() as db:
        db.execute("UPDATE photo_libraries SET auto_analysis=false")
    assert not produce(analysis=True)
    with connection() as db:
        db.execute("UPDATE photo_libraries SET auto_analysis=true")
    assert produce(analysis=True)
    task = attempts()[-1]
    assert task["kind"] == "photo_analyze" and str(task["media_file"]) == photo["id"]
    from server.jobs import NewTask, submit
    monkeypatch.setattr(photo_analysis, "ready", lambda: True)
    replay=submit(NewTask(data_owner=task["data_owner"],kind=task["kind"],media_file=task["media_file"],prompt=task["prompt"],
        idempotency_key=task["idempotency_key"],photo_background=True), {"id":task["actor_id"]})
    assert replay["id"] == task["id"] and replay["request_hash"] == task["request_hash"]
    monkeypatch.setattr(photo_analysis, "process", lambda *_: {"faces": [], "categories": []})
    worker.execute(str(task["id"]))
    assert attempts()[-1]["state"] == "completed"


@pytest.mark.parametrize("payload", [b"{}", b'{"previews_ready":true,"analysis_ready":true,"actor_id":"forged"}', b" "*1025])
def test_private_producer_rejects_unknown_actor_input_and_oversize(payload):
    binary = Path(os.environ["LUMEN_RUST_TOOL_BINARY"])
    result = subprocess.run([str(binary),"photo-produce"], input=payload, capture_output=True, timeout=5, env={})
    assert result.returncode != 0 and result.stdout == b""
    assert b"Invalid photo scheduler input" in result.stderr
