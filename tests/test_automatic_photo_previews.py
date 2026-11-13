"""Durable library previews without a gallery, interactive budgets, or AI work."""
from photo_fixtures import private_owner
from photo_fixtures import shared_library
import hashlib
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest

from server import jobs

import native_worker as task_execution
import native_worker
from server.db import connection
from test_auth import account
from test_photos import png, upload


@pytest.fixture(autouse=True)
def private_database(isolated_database, monkeypatch, tmp_path):
    from test_rust_access import rust_test_database_url
    monkeypatch.setenv("LUMEN_DATABASE_URL", rust_test_database_url())
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    # The native clock reads runtime readiness from the configured files: no analysis runtime here.
    monkeypatch.setenv("LUMEN_PHOTO_AI_PYTHON", str(tmp_path / "no-photo-ai-python"))


def tick():
    from native_worker import photo_tick as tick
    tick()


def attempts(photo=None):
    with connection() as db:
        return db.execute(
            "SELECT * FROM tasks WHERE photo_background" + (" AND media_file=%s" if photo else "") + " ORDER BY created,id",
            (photo["id"],) if photo else (),
        ).fetchall()


def test_library_prepares_existing_and_new_images_without_open_gallery(monkeypatch):
    client, user = account()
    first = upload(client, private_owner(user))
    second = upload(client, private_owner(user), "Next.png")
    learned = []
    monkeypatch.setattr("server.memory_learner.learn", lambda task: learned.append(task["id"]))
    monkeypatch.setattr("server.proposals.finish", lambda task: learned.append(task["id"]))
    tick()
    queued = attempts()
    assert len(queued) == 1 and queued[0]["dismissed"] and queued[0]["kind"] == "photo_process"
    for _ in range(2):
        task_execution.execute(str(queued[-1]["id"]))
        tick()
        queued = attempts()
    assert len(queued) == 2
    assert not learned
    for photo in (first, second):
        response = client.get("/api/photos/" + photo["id"])
        assert response.status_code == 200 and response.json()["ready"] and response.json()["processed_at"]
        assert client.get("/api/photos/" + photo["id"] + "/thumbnail").content.startswith(b"RIFF")
        assert client.get("/api/files/" + photo["id"] + "/content").content == png()
    assert all(t["artifact_id"] is None and t["state"] == "completed" for t in attempts())
    assert client.get("/api/tasks", params={"include_dismissed": True}).json() == []
    later = upload(client, private_owner(user), "Later.png")
    tick()
    assert len(attempts(later)) == 1


def test_disabled_library_backfills_only_after_activation(monkeypatch):
    client, user = account()
    photo = upload(client, private_owner(user))
    with connection() as db:
        db.execute("UPDATE photo_libraries SET enabled=false")
    tick()
    assert not attempts()
    with connection() as db:
        db.execute("UPDATE photo_libraries SET enabled=true")
    decoder = os.environ["LUMEN_PHOTO_BIN"]
    monkeypatch.setenv("LUMEN_PHOTO_BIN", decoder + ".missing")
    tick()
    assert not attempts()
    monkeypatch.setenv("LUMEN_PHOTO_BIN", decoder)
    tick()
    assert len(attempts(photo)) == 1


def test_operator_hold_leaves_existing_library_untouched_until_enabled(monkeypatch):
    client, user = account()
    photo = upload(client, private_owner(user))
    monkeypatch.setenv("LUMEN_PHOTO_PREVIEWS", "false")
    tick()
    assert not attempts()
    monkeypatch.delenv("LUMEN_PHOTO_PREVIEWS")
    tick()
    assert len(attempts(photo)) == 1


def test_failed_image_is_not_retried_and_other_images_continue(monkeypatch):
    client, user = account()
    broken = upload(client, private_owner(user), "Broken.png", data=b"invalid png")
    good = upload(client, private_owner(user), "Good.png")
    tick()
    assert str(attempts()[0]["media_file"]) == broken["id"]
    task_execution.execute(str(attempts()[0]["id"]))
    assert attempts(broken)[0]["state"] == "failed"
    with connection() as db:
        assert not db.execute("SELECT 1 FROM notifications WHERE task_id=%s", (attempts(broken)[0]["id"],)).fetchone()
    tick()
    task_execution.execute(str(attempts(good)[0]["id"]))
    tick()
    assert len(attempts()) == 2 and len(attempts(broken)) == 1
    detail = client.get("/api/photos/" + broken["id"]).json()
    assert detail["task"]["state"] == "failed"
    retry = client.post("/api/photos/" + broken["id"] + "/process", json={"request_id": str(uuid4())})
    assert retry.status_code == 200 and not retry.json().get("photo_background", False)


def test_background_jobs_do_not_spend_interactive_budgets(monkeypatch):
    client, user = account()
    upload(client, private_owner(user))
    monkeypatch.setenv("LUMEN_USER_PENDING_TASKS", "1")
    monkeypatch.setenv("LUMEN_TASK_SCOPE_PENDING_TASKS", "1")
    monkeypatch.setenv("LUMEN_USER_TASKS_PER_HOUR", "1")
    tick()
    assert len(attempts()) == 1
    body = {"kind": "summary", "prompt": "A real user question", "idempotency_key": str(uuid4())}
    assert client.post("/api/tasks", json=body).status_code == 200
    assert client.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())}).status_code == 429
    assert client.post("/api/tasks", json={**body, "photo_background": True}).status_code == 422


def test_user_tasks_keep_the_existing_request_hash():
    client, user = account()
    body = jobs.NewTask(data_owner=private_owner(user), prompt="Question", idempotency_key=str(uuid4()))
    request = body.model_dump(mode="json", exclude_none=True, exclude={"photo_background"})
    for field in ("speech_language", "service_ids", "attachments"):
        request.pop(field)
    expected = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    assert jobs._request(body, user)[1] == expected
    created = client.post("/api/tasks", json={"prompt": body.prompt, "idempotency_key": body.idempotency_key})
    assert created.status_code == 200 and "photo_background" not in created.json()
    assert client.post("/api/tasks", json={"prompt": body.prompt, "idempotency_key": body.idempotency_key}).json()["id"] == created.json()["id"]


def test_automatic_and_interactive_queues_do_not_block_each_other(monkeypatch):
    client, user = account()
    photo = upload(client, private_owner(user))
    tick()
    automatic = attempts(photo)[0]
    ordinary = client.post("/api/tasks", json={"kind": "summary", "prompt": "User task", "idempotency_key": str(uuid4())}).json()
    with connection() as db:
        native_worker.apply_schema(db)
    native_worker.dispatch()
    with connection() as db:
        queued = db.execute("SELECT queue_name,args FROM procrastinate_jobs ORDER BY id").fetchall()
        ack = db.execute("SELECT count(*) AS n FROM outbox WHERE queued").fetchone()["n"]
    assert ack == 2
    assert {(r["queue_name"], r["args"]["task_id"]) for r in queued} == {
        ("photo-previews", str(automatic["id"])), ("default", ordinary["id"]),
    }


def test_background_previews_reach_queue_without_another_periodic_dispatch():
    client, user = account()
    first = upload(client, private_owner(user))
    upload(client, private_owner(user), "Next.png")
    with connection() as db:
        native_worker.apply_schema(db)
    native_worker.dispatch_ready_photos()
    native_worker.dispatch_ready_photos()
    initial = attempts()
    assert len(initial) == 1 and str(initial[0]["media_file"]) == first["id"]
    with connection() as db:
        rows = db.execute("SELECT queue_name,args FROM procrastinate_jobs").fetchall()
        assert rows == [{"queue_name": "photo-previews", "args": {"task_id": str(initial[0]["id"]), "generation": 1}}]
        assert db.execute("SELECT queued FROM outbox WHERE task_id=%s", (initial[0]["id"],)).fetchone()["queued"]


def test_tick_has_global_and_per_user_bounds():
    photos = []
    for _ in range(3):
        client, user = account()
        photos.append(upload(client, private_owner(user)))
        upload(client, private_owner(user), "Second.png")
    tick()
    assert len(attempts()) == 2 and len({t["actor_id"] for t in attempts()}) == 2
    tick()
    assert len(attempts()) == 2


@pytest.mark.parametrize("change", ["trashed", "replaced", "locked", "video", "outside", "inactive", "reader"])
def test_tick_excludes_ineligible_originals(change):
    client, user = account()
    target=private_owner(user)
    if change=='reader':
        reader,person=account();target=shared_library(client,person)
    photo=upload(client,target)
    with connection() as db:
        if change == "trashed":
            db.execute("UPDATE files SET trashed=true WHERE id=%s", (photo["id"],))
        elif change == "replaced":
            db.execute("UPDATE files SET current=false WHERE id=%s", (photo["id"],))
        elif change == "locked":
            db.execute("UPDATE files SET purpose='photo_locked' WHERE id=%s", (photo["id"],))
        elif change == "video":
            db.execute("UPDATE files SET mime='video/mp4' WHERE id=%s", (photo["id"],))
        elif change == "outside":
            db.execute("UPDATE files SET folder_id=NULL WHERE id=%s", (photo["id"],))
        elif change == "inactive":
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        else:
            # Only a real project reader remains active; private owners cannot be demoted.
            db.execute('UPDATE users SET active=false WHERE id=%s',(user['id'],))
    if change=='reader':
        assert reader.get('/api/photos/'+photo['id']).status_code==200
        assert reader.post('/api/photos/'+photo['id']+'/process',json={'request_id':str(uuid4())}).status_code==403
    tick()
    assert not attempts()


def test_tick_deduplicates_manual_jobs_and_honors_the_scheduler_lock():
    client, user = account()
    photo = upload(client, private_owner(user))
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249053)")
        tick()
        assert not attempts()
    manual = client.post("/api/photos/" + photo["id"] + "/process", json={"request_id": str(uuid4())})
    assert manual.status_code == 200
    tick()
    assert not attempts()
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE media_file=%s", (photo["id"],)).fetchone()["n"] == 1


def test_background_queue_receipt_cannot_acknowledge_a_default_queue_job():
    client, user = account()
    photo = upload(client, private_owner(user))
    tick()
    task = attempts(photo)[0]
    with connection() as db:
        native_worker.apply_schema(db)
        native_worker.defer(db, "lumen.execute", {"task_id": str(task["id"]), "generation": 1},
                            queue="default", queueing_lock=str(task["id"]) + ":1")
    native_worker.dispatch()
    with connection() as db:
        assert not db.execute("SELECT queued FROM outbox WHERE task_id=%s", (task["id"],)).fetchone()["queued"]


def test_ui_race_and_tick_share_one_preview_attempt():
    client, user = account()
    photo = upload(client, private_owner(user))
    barrier = Barrier(2)
    def background():
        barrier.wait(timeout=5)
        tick()
    def ui():
        barrier.wait(timeout=5)
        result = client.post("/api/photos/" + photo["id"] + "/prepare", json={"revision": photo["revision"]})
        assert result.status_code == 200, result.text
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(background), pool.submit(ui)]
        for future in futures:
            future.result(timeout=15)
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE media_file=%s", (photo["id"],)).fetchone()["n"] == 1


def test_background_preview_fails_closed_when_library_is_revoked():
    client, user = account()
    photo = upload(client, private_owner(user))
    tick()
    task = attempts(photo)[0]
    with connection() as db:
        db.execute("UPDATE photo_libraries SET enabled=false")
    task_execution.execute(str(task["id"]))
    assert attempts(photo)[0]["state"] == "failed"
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photos WHERE file_id=%s", (photo["id"],)).fetchone()


def test_real_background_queue_keeps_chat_free_and_stops_gracefully(tmp_path, monkeypatch, request):
    import os
    import shlex
    from pathlib import Path
    from test_queue_process import wait_for

    client, user = account()
    photo = upload(client, private_owner(user))
    # The real decoder, held in its own job folder until the test removes its marker. The decoder's
    # sandbox allows no child process, so the wait uses shell builtins only.
    jobs = Path(os.environ["LUMEN_DATA"]) / "photo-jobs"
    held = tmp_path / "held-decoder"
    held.write_text('#!/bin/sh\necho $$ > "$2/held.pid"\nwhile [ -e "$2/held.pid" ]; do :; done\nexec '
                    + shlex.quote(os.environ["LUMEN_PHOTO_BIN"]) + ' "$@"\n')
    held.chmod(0o700)

    def began():
        return any(path.read_text().strip() for path in jobs.glob("*/held.pid"))

    def release():
        for path in jobs.glob("*/held.pid"):
            path.unlink(missing_ok=True)

    monkeypatch.setattr(native_worker, "respond",
                        lambda task, context, check, progress: '{"action":"answer","text":"Synthetic user answer"}')
    request.getfixturevalue("rust_server")
    scripted = native_worker.scripted()
    engine = scripted.__enter__()
    request.addfinalizer(lambda: scripted.__exit__(None, None, None))
    env = {"LUMEN_NATIVE_MEMORY_TOOLS": "false", "LUMEN_PHOTO_PREVIEWS": "true", "LUMEN_JOB_CONCURRENCY": "1",
           "LUMEN_PHOTO_BIN": str(held), **engine}
    with (tmp_path / "worker.log").open("wb") as output:
        process = native_worker.spawn(env, stdout=output, stderr=subprocess.STDOUT)
        try:
            # No Photos request, /prepare, /process, or browser stays open after upload.
            wait_for(began)
            background = attempts(photo)[0]
            assert background["state"] == "running"
            ordinary = client.post("/api/tasks", json={"prompt": "Synthetic user question", "idempotency_key": str(uuid4())})
            assert ordinary.status_code == 200, ordinary.text
            ordinary_id = ordinary.json()["id"]

            def user_finished():
                with connection() as db:
                    task = db.execute("SELECT state,error FROM tasks WHERE id=%s", (ordinary_id,)).fetchone()
                assert task["state"] not in ("failed", "interrupted", "cancelled"), task
                return task["state"] == "completed"

            wait_for(user_finished)
            assert attempts(photo)[0]["state"] == "running"
            with connection() as db:
                routed = db.execute("SELECT queue_name,args FROM procrastinate_jobs ORDER BY id").fetchall()
                assert {(r["queue_name"], r["args"]["task_id"]) for r in routed} == {
                    ("default", ordinary_id), ("photo-previews", str(background["id"])),
                }
            process.terminate()
            release()
            assert process.wait(timeout=20) == 0
            with connection() as db:
                ready = db.execute("SELECT * FROM photos WHERE file_id=%s", (photo["id"],)).fetchone()
                assert ready and ready["thumbnail_id"] and ready["preview_id"] and ready["processed_at"]
                assert db.execute("SELECT state FROM tasks WHERE id=%s", (background["id"],)).fetchone()["state"] == "completed"
                assert {r["status"] for r in db.execute("SELECT status FROM procrastinate_jobs").fetchall()} == {"succeeded"}
            assert client.get("/api/photos/" + photo["id"] + "/thumbnail").content.startswith(b"RIFF")
        finally:
            release()
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
