"""Local synthetic images; real durable tasks/previews, stubbed offline inference."""
from photo_fixtures import analysis_runtime, private_owner
from photo_fixtures import shared_library
from uuid import uuid4

import pytest


import native_worker as task_execution
from database import connection
from native_worker import photo_tick as tick
from test_auth import account
from test_photos import upload


RESULT = {'faces': [], 'categories': [{'category': 'landscape', 'confidence': 0.8}]}


@pytest.fixture(autouse=True)
def private_database(isolated_database, monkeypatch, tmp_path):
    """Counts and queues are per database; the stubbed analysis program reports RESULT."""
    from test_rust_access import rust_test_database_url
    monkeypatch.setenv("LUMEN_DATABASE_URL", rust_test_database_url())
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    analysis_runtime(monkeypatch, tmp_path, RESULT)


def tasks(photo=None):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE photo_background" + (' AND media_file=%s' if photo else '')
                          + ' ORDER BY created,id', (photo['id'],) if photo else ()).fetchall()


def step():
    tick()
    queued = [task for task in tasks() if task['state']=='queued']
    for task in queued:
        task_execution.execute(str(task['id']))
    return queued


def prepare(client, user, name='Photo.png'):
    photo = upload(client, private_owner(user), name)
    assert step()[0]['kind']=='photo_process'
    return photo


@pytest.mark.parametrize("analysis", [False, True], ids=["preview", "analysis"])
def test_automatic_retries_keep_backing_off_until_a_manual_attempt(analysis):
    client, user = account()
    photo = prepare(client, user) if analysis else upload(client, private_owner(user))
    kind = "photo_analyze" if analysis else "photo_process"

    def fail(identity, seconds):
        with connection() as db:
            db.execute("UPDATE tasks SET state='failed',updated=now()-make_interval(secs=>%s) WHERE id=%s",
                       (seconds, identity))

    def queued():
        tick()
        return [t for t in tasks(photo) if t["kind"] == kind and t["state"] == "queued"]

    task, = queued()
    for count, delay in enumerate([60, 120, 86400, 2*86400, 4*86400, 8*86400], 1):
        fail(task["id"], delay - 30)
        assert not queued()
        if analysis:
            overview = client.get("/api/photos/discover").json()
            assert overview["analysis"]["failed" if count >= 3 else "retry_waiting"] == 1
            assert overview["retry"][0]["id"] == str(task["id"])
        fail(task["id"], delay + 1)
        previous = task
        ready = queued()
        assert len(ready) == 1, (kind, count, delay)
        task, = ready
        assert task["idempotency_key"] != previous["idempotency_key"]
        assert client.get("/api/photos/" + photo["id"]).json()["task"]["id"] == str(task["id"])

    fail(task["id"], 0)
    path = "/api/photos/discover/analyze/" + photo["id"] if analysis else "/api/photos/" + photo["id"] + "/process"
    manual = client.post(path, json={"request_id": str(uuid4())})
    manual.raise_for_status()
    fail(manual.json()["id"], 61)
    task, = queued()
    fail(task["id"], 61)
    recovered, = queued()
    task_execution.execute(str(recovered["id"]))
    assert tasks(photo)[-1]["state"] == "completed"


@pytest.mark.parametrize('state', ['paused', 'cancelled'])
def test_manual_pause_and_cancel_are_not_replaced(state):
    client, user = account()
    photo = prepare(client, user)
    tick()
    analysis = tasks(photo)[-1]
    with connection() as db:
        db.execute('UPDATE tasks SET state=%s WHERE id=%s', (state, analysis['id']))
    tick()
    assert len(tasks(photo))==2 and tasks(photo)[-1]['state']==state
    assert client.get('/api/photos/discover').json()['analysis'][state]==1




def test_manual_replay_keeps_its_task_and_conflicting_photo_is_rejected():
    client, user = account()
    photo = prepare(client, user)
    key = {'request_id': str(uuid4())}
    endpoint = '/api/photos/discover/analyze/'
    first = client.post(endpoint+photo['id'], json=key)
    assert first.status_code==200, first.text
    task_execution.execute(first.json()['id'])
    second = client.post(endpoint+photo['id'], json={'request_id': str(uuid4())})
    assert second.status_code==200 and second.json()['id']!=first.json()['id']
    assert client.post(endpoint+photo['id'], json=key).json()['id']==first.json()['id']
    other = prepare(client, user, 'Other.png')
    active = client.post(endpoint+other['id'], json={'request_id': str(uuid4())})
    assert active.status_code==200
    assert client.post(endpoint+other['id'], json=key).status_code==409


def test_manual_retry_and_scheduler_share_one_analysis_attempt():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, user = account()
    photo = prepare(client, user)
    barrier = Barrier(2)
    def background():
        barrier.wait(timeout=5)
        tick()
    def manual():
        barrier.wait(timeout=5)
        response = client.post('/api/photos/discover/analyze/'+photo['id'], json={'request_id': str(uuid4())})
        assert response.status_code==200, response.text
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(background), pool.submit(manual)]
        for future in futures:
            future.result(timeout=15)
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE media_file=%s AND kind='photo_analyze'", (photo['id'],)).fetchone()['n']==1


def test_status_uses_worker_hold_not_api_environment_and_expires(monkeypatch):
    client, user = account()
    prepare(client, user)
    assert client.get('/api/photos/discover').json()['automatic']['paused'] is None
    with connection() as db:
        db.execute("INSERT INTO service_health(name) VALUES ('photos-producer-paused')")
    assert client.get('/api/photos/discover').json()['automatic']['paused'] is True
    monkeypatch.setenv('LUMEN_PHOTO_PREVIEWS', 'false')
    with connection() as db:
        db.execute("INSERT INTO service_health(name) VALUES ('photos-producer-enabled')")
    assert client.get('/api/photos/discover').json()['automatic']['paused'] is False
    with connection() as db:
        db.execute("UPDATE service_health SET seen=now()-interval '1 minute'")
    assert client.get('/api/photos/discover').json()['automatic']['paused'] is None




def test_walk_analyzes_published_webp_in_one_isolated_model_process(monkeypatch, tmp_path):
    client, user = account()
    photos = [upload(client, private_owner(user), f"View-{i}.png") for i in range(3)]
    # Always prepare independently of the number of available worker slots.
    for photo in photos:
        preview = client.post("/api/photos/" + photo["id"] + "/process", json={"request_id": str(uuid4())})
        task_execution.execute(preview.json()["id"])
    import os
    from pathlib import Path
    tool = Path(os.environ["LUMEN_PHOTO_AI_BIN"])
    tool.write_text("""#!/bin/sh
set -eu
test "$1" = stream
i=0
while read -r photo; do
    test -s "$2/analysis-source.png"
    test ! -e "$2/original"
    if cat /etc/passwd >/dev/null 2>&1; then exit 1; fi
    i=$((i+1))
    echo "$photo" '{"vector":""" + str([1] + [0]*767) + ""","faces":[],"categories":[{"category":"pet","confidence":0.'"$i"'}]}'
done
""")
    # The worker must not fetch the original bytes for the analysis.
    with connection() as db:
        db.execute("UPDATE files SET sha256=repeat('0',64) WHERE purpose='user'")
    step()
    assert [t["state"] for t in tasks()] == ["completed"], [(t["state"], t["error"]) for t in tasks()]
    with connection() as db:
        rows = db.execute("SELECT file_id,categories FROM photo_analysis").fetchall()
        assert {str(r["file_id"]) for r in rows} == {p["id"] for p in photos}
        assert sorted(r["categories"][0]["confidence"] for r in rows) == [0.1, 0.2, 0.3]


def test_a_preview_stored_as_jpeg_is_analyzed_too():
    """Previews were JPEG until November 2026 and are not made again; the analysis reads the preview."""
    import hashlib
    import io
    from PIL import Image
    from object_store import Objects, target
    client, user = account()
    photo = prepare(client, user)
    picture, identity, place = io.BytesIO(), uuid4(), target(category="photos")
    Image.new("RGB", (64, 48), "navy").save(picture, "JPEG")
    Objects(place).put(str(identity), io.BytesIO(picture.getvalue()))
    with connection() as db:
        db.execute("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from) "
                   "SELECT %s,data_owner,author_id,'preview.jpg','image/jpeg',%s,%s,%s,%s,'photo_preview',id FROM files WHERE id=%s",
                   (identity, len(picture.getvalue()), hashlib.sha256(picture.getvalue()).hexdigest(), identity, place["id"], photo["id"]))
        db.execute("UPDATE photos SET preview_id=%s WHERE file_id=%s", (identity, photo["id"]))
    assert [task["kind"] for task in step()] == ["photo_analyze"]
    with connection() as db:
        assert db.execute("SELECT 1 FROM photo_analysis WHERE file_id=%s AND octet_length(vector)=772", (photo["id"],)).fetchone(), tasks()[-1]["error"]
        db.execute("UPDATE photo_analysis SET vector=NULL,vector_model=NULL")
    assert step() and step()
    with connection() as db:
        assert db.execute("SELECT 1 FROM photo_analysis WHERE file_id=%s AND vector IS NOT NULL AND words=''", (photo["id"],)).fetchone()


def test_one_photo_lane_keeps_walking_while_another_person_is_working():
    other, _ = account()
    job = other.post("/api/tasks", json={"kind": "assistant", "prompt": "Working", "idempotency_key": str(uuid4())})
    job.raise_for_status()
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '1 hour' WHERE id=%s", (job.json()["id"],))
    client, user = account()
    photos = [upload(client, private_owner(user), f"Photo-{i}.png") for i in range(3)]
    tick()
    assert len(tasks()) == 1
    first, = tasks()
    # Another tick while it runs must not add any more lanes.
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '1 minute' WHERE id=%s", (first["id"],))
    tick()
    assert len(tasks()) == 1
    with connection() as db:
        db.execute("UPDATE tasks SET state='queued',lease_until=NULL WHERE id=%s", (first["id"],))
    assert [t["kind"] for t in step()] == ["photo_process"]
    assert [t["kind"] for t in step()] == ["photo_analyze"]
    assert [t["state"] for t in tasks()] == ["completed", "completed"]
    with connection() as db:
        for table in ("photos", "photo_analysis"):
            rows = db.execute(f"SELECT file_id FROM {table}").fetchall()
            assert {str(r["file_id"]) for r in rows} == {p["id"] for p in photos}
