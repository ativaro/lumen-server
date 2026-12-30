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


import native_worker as task_execution
import native_worker
from database import connection
from test_auth import account
from test_photos import png, upload


@pytest.fixture(autouse=True)
def private_database(isolated_database, monkeypatch, tmp_path):
    from test_rust_access import rust_test_database_url
    monkeypatch.setenv("LUMEN_DATABASE_URL", rust_test_database_url())
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    # The native clock reads analysis readiness from the configured files: no analysis program here.
    monkeypatch.setenv("LUMEN_PHOTO_AI_BIN", str(tmp_path / "no-lumen-photo-ai"))


def tick():
    from native_worker import photo_tick as tick
    tick()


def attempts(photo=None):
    with connection() as db:
        return db.execute(
            "SELECT * FROM tasks WHERE photo_background" + (" AND media_file=%s" if photo else "") + " ORDER BY created,id",
            (photo["id"],) if photo else (),
        ).fetchall()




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


def test_failed_image_waits_while_other_images_continue(monkeypatch):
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
    body = {"kind": "assistant", "prompt": "A real user question", "idempotency_key": str(uuid4())}
    assert client.post("/api/tasks", json=body).status_code == 200
    assert client.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())}).status_code == 429
    assert client.post("/api/tasks", json={**body, "photo_background": True}).status_code == 422




def test_automatic_and_interactive_queues_do_not_block_each_other(monkeypatch):
    client, user = account()
    photo = upload(client, private_owner(user))
    tick()
    automatic = attempts(photo)[0]
    ordinary = client.post("/api/tasks", json={"kind": "assistant", "prompt": "User task", "idempotency_key": str(uuid4())}).json()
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
    limit = min(3, native_worker.step("photos")["places"])
    assert len(attempts()) == limit and len({t["actor_id"] for t in attempts()}) == limit
    tick()
    assert len(attempts()) == limit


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




def test_background_walk_commits_each_preview_and_stops_on_its_first_failure():
    client, user = account()
    owner = private_owner(user)
    first = upload(client, owner, "First.png")
    second = upload(client, owner, "Second.png")
    broken = upload(client, owner, "Broken.png", data=b"not a picture")
    last = upload(client, owner, "Last.png")
    tick()
    task, = attempts()
    task_execution.execute(str(task["id"]))
    failed, = attempts()
    assert failed["state"] == "failed" and str(failed["media_file"]) == broken["id"]
    assert "Broken.png" in failed["prompt"] and failed["id"] == task["id"]
    with connection() as db:
        done = db.execute("SELECT file_id,thumbnail_id,preview_id FROM photos").fetchall()
        assert {str(r["file_id"]) for r in done} == {first["id"], second["id"]}
        assert len({r[k] for r in done for k in ("thumbnail_id", "preview_id")}) == 4
    for photo in [first, second]:
        assert client.get("/api/photos/" + photo["id"] + "/preview").status_code == 200
    tick()
    assert len(attempts(broken)) == 1 and len(attempts(last)) == 1


def test_clock_can_fill_idle_cores_for_one_person_and_narrows_for_manual_work():
    client, user = account()
    owner = private_owner(user)
    for i in range(4):
        upload(client, owner, f"view-{i}.png")
    with connection() as db:
        native_worker.apply_schema(db)
    if native_worker.step("photos")["places"] < 2:
        pytest.skip("Only one photo slot available")
    native_worker.dispatch()
    first, = attempts()
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '1 minute' WHERE id=%s", (first["id"],))
    native_worker.dispatch_ready_photos()
    rows = attempts()
    assert len(rows) > 1
    assert len({r["media_file"] for r in rows}) == len(rows)
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM procrastinate_jobs WHERE queue_name='photo-previews'").fetchone()["n"] == len(rows)
    photo = upload(client, owner, "Manual.png")
    manual = client.post("/api/photos/" + photo["id"] + "/process", json={"request_id": str(uuid4())})
    manual.raise_for_status()
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed' WHERE photo_background")
    # The manual photo waits in the other queue: these lanes take nothing from it, they only narrow to one.
    for _ in range(2):
        other, person = account()
        upload(other, private_owner(person))
    tick()
    assert len(attempts()) == len(rows) + 1
