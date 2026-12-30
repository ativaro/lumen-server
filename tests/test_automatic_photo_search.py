"""An analysis builds search features without revisiting a person's corrections."""
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from database import connection
from native_worker import execute, photo_tick as tick, step as worker_step
from photo_fixtures import analysis_runtime, private_owner
from test_auth import account
from test_automatic_photo_analysis import prepare, private_database as private_database, step, tasks
from test_photo_discover import result, run
from test_photo_locked import config, envelope
from test_photos import upload

MODEL = "siglip2-b16-224-v1-mu1"


def features():
    with connection() as db:
        rows = db.execute("SELECT file_id,octet_length(vector) AS size,vector_model,words FROM photo_analysis")
        return {str(r["file_id"]): (r["size"], r["vector_model"], r["words"]) for r in rows}


def old(client, user, n=1):
    photos = []
    for i in range(n):
        photo = upload(client, private_owner(user), f"Past-{i}.png")
        # Each one has its own completed attempt. A successful backfill may still walk on.
        run(client, photo)
        photos.append(photo)
    with connection() as db:
        db.execute("UPDATE photo_analysis SET vector=NULL,vector_model=NULL,words=NULL")
    return photos


def test_new_analysis_publishes_a_unit_vector_then_text_from_the_preview(monkeypatch):
    client, user = account()
    printed = upload(client, private_owner(user), "Print.png", Path("tests/fixtures/photo-ocr.png").read_bytes())
    blank = upload(client, private_owner(user), "Blank.png")
    step()
    step()
    assert features() == {p["id"]: (772, MODEL, None) for p in (printed, blank)}
    with connection() as db:
        db.execute("UPDATE files SET sha256=repeat('0',64) WHERE purpose='user'")
    monkeypatch.setenv("LUMEN_PHOTO_AI_BIN", "/nonexistent")
    assert step()[0]["kind"] == "photo_analyze"
    assert "Lumen Workshop" in features()[printed["id"]][2]
    assert features()[blank["id"]][2] == ""
    assert not step()
    assert client.get("/api/photos", params={"q": "Workshop", "sense": True}).json()["items"][0]["id"] == printed["id"]


@pytest.mark.parametrize("vector", [None, [0]*768, [1]*768, [1]*767])
def test_bad_vector_is_a_failed_attempt_not_a_perpetually_pending_success(monkeypatch, tmp_path, vector):
    client, user = account()
    analysis_runtime(monkeypatch, tmp_path, dict(result(), vector=vector))
    photo = prepare(client, user)
    step()
    assert tasks(photo)[-1]["state"] == "failed"
    assert not features() and not step()


def test_only_missing_features_are_filled_with_one_stream_and_no_new_faces(monkeypatch, tmp_path):
    client, user = account()
    analysis_runtime(monkeypatch, tmp_path, result())
    photos = old(client, user, 3)
    with connection() as db:
        db.execute("UPDATE photo_people SET name='Marie',revision=revision+1")
        db.execute("UPDATE photo_analysis SET categories='[]',revision=revision+1")
        db.execute("UPDATE files SET sha256=repeat('0',64) WHERE purpose='user'")
        db.execute("UPDATE photo_analysis SET words='Bestand' WHERE file_id=%s", (photos[0]["id"],))

    def preserved():
        with connection() as db:
            return [db.execute(q).fetchall() for q in (
                "SELECT * FROM photo_people ORDER BY id", "SELECT * FROM photo_faces ORDER BY id",
                "SELECT file_id,model,categories,revision,analyzed_at FROM photo_analysis ORDER BY file_id",
                "SELECT count(*) FROM events WHERE kind='photos.changed'")]
    before = preserved()
    tool = Path(os.environ["LUMEN_PHOTO_AI_BIN"])
    replies = [json.dumps({"vector": [0]*i+[1]+[0]*(767-i)}) for i in range(3)]
    tool.write_text("""#!/bin/sh
set -eu
test "$1" = stream
i=0
while read -r receipt mode; do
  test "$mode" = vector
  test -s "$2/analysis-source.png"
  i=$((i+1))
  case $i in
    1) echo "$receipt" '""" + replies[0] + """';;
    2) echo "$receipt" '""" + replies[1] + """';;
    3) echo "$receipt" '""" + replies[2] + """';;
    *) exit 1;;
  esac
done
""")
    tick()
    task, = tasks()
    assert "Suche" in task["title"]
    execute(str(task["id"]))
    assert [t["state"] for t in tasks()] == ["completed"]
    assert all(f[:2] == (772, MODEL) for f in features().values())
    with connection() as db:
        assert db.execute("SELECT count(DISTINCT vector) AS n FROM photo_analysis").fetchone()["n"] == 3
    assert features()[photos[0]["id"]][2] == "Bestand"
    assert preserved() == before
    assert "Text" in step()[0]["title"]
    assert all(f[2] is not None for f in features().values())
    assert features()[photos[0]["id"]][2] == "Bestand"
    assert not step() and preserved() == before


def test_preview_analysis_vector_and_words_have_distinct_turns():
    client, user = account()
    past, = old(client, user)
    new = upload(client, private_owner(user), "Now.png")
    assert step()[0]["kind"] == "photo_process"
    assert step()[0]["kind"] == "photo_analyze"
    assert features()[new["id"]] == (772, MODEL, None)
    assert features()[past["id"]] == (None, None, None)
    assert "Suche" in step()[0]["title"]
    assert all(f == (772, MODEL, None) for f in features().values())
    assert "Text" in step()[0]["title"]
    assert all(f[2] == "" for f in features().values())
    assert not step()


def test_bad_preview_backs_off_and_other_images_continue():
    client, user = account()
    bad, good = sorted(old(client, user, 2), key=lambda p: p["id"])
    with connection() as db:
        db.execute("UPDATE files SET sha256=repeat('0',64) WHERE id=(SELECT preview_id FROM photos WHERE file_id=%s)",
                   (bad["id"],))
    for _ in range(4):
        step()
    assert [t["state"] for t in tasks(bad)] == ["failed"]
    assert features()[bad["id"]] == (None, None, None)
    assert features()[good["id"]] == (772, MODEL, "")
    with connection() as db:
        db.execute("UPDATE tasks SET updated=now()-interval '61 seconds' WHERE state='failed'")
    assert str(step()[0]["media_file"]) == bad["id"]


def test_disabled_and_locked_photos_are_left_alone():
    client, user = account()
    photo, = old(client, user)
    with connection() as db:
        db.execute("UPDATE photo_libraries SET auto_analysis=false")
    assert not step()
    with connection() as db:
        db.execute("UPDATE photo_libraries SET auto_analysis=true")
    tick()
    job, = tasks()
    client.post('/api/photos/locked', json=config()).raise_for_status()
    route = '/api/photos/locked/assets/' + str(uuid4())
    client.put(route, content=envelope(), headers={'Content-Type':'application/octet-stream'}).raise_for_status()
    body = {key: photo[key] for key in ('revision','sha256')}
    body['source_id'] = photo['id']
    assert client.post(route+'/move-in', json=body).status_code == 409
    execute(str(job["id"]))
    client.post(route+'/move-in', json=body).raise_for_status()
    assert not features() and not step()


@pytest.fixture
def two_lanes():
    allowed = os.sched_getaffinity(0)
    try:
        os.sched_setaffinity(0, sorted(allowed)[:2])
        yield
    finally:
        os.sched_setaffinity(0, allowed)


def test_capture_uses_a_free_lane_during_a_backfill(two_lanes):
    client, user = account()
    old(client, user, 3)
    places = worker_step("photos")["places"]
    if places < 2:
        pytest.skip("Two photo lanes required")
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '1 minute' WHERE photo_background")
    tick()
    assert len(tasks()) == 2
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '1 minute' WHERE photo_background")
    video = upload(client, private_owner(user), "20230430.mp4", b"damaged")
    with connection() as db:
        db.execute("UPDATE files SET mime='video/mp4' WHERE id=%s", (video["id"],))
        db.execute("UPDATE tasks SET state='completed' WHERE state='running' AND id=%s", (tasks()[0]['id'],))
    tick()
    with connection() as db:
        row = db.execute("SELECT taken::date::text AS day FROM files WHERE id=%s", (video["id"],)).fetchone()
        assert row["day"] == "2023-04-30"


def test_text_is_bounded_and_has_its_own_language_and_single_thread(monkeypatch, tmp_path):
    client, user = account()
    photo = prepare(client, user)
    step()
    ocr = tmp_path / "test-ocr"
    ocr.write_text("""#!/bin/sh
set -eu
test "$OMP_THREAD_LIMIT" = 1
test -s "$1"
test "$3" = -l
test -n "$4"
printf '%s' '""" + "Ä"*20001 + """'
""")
    ocr.chmod(0o700)
    monkeypatch.setenv("LUMEN_PHOTO_OCR_BIN", str(ocr))
    assert step()
    assert features()[photo["id"]][2] == "Ä"*20000
    assert not step()


def test_photo_titles_preserve_file_names_in_english():
    client, user = account()
    old(client, user)
    with connection() as db:
        db.execute("""INSERT INTO sync_preferences(user_id,profile) VALUES(%s,'{"language":"en"}')""", (user["id"],))
    assert step()[0]["title"] == "Prepare photo for search: Past-0.png"
    assert step()[0]["title"] == "Read text in photo: Past-0.png"
    upload(client, private_owner(user), "Straße.png")
    assert step()[0]["title"] == "Create photo preview: Straße.png"
    assert step()[0]["title"] == "Recognize people and subjects: Straße.png"


@pytest.mark.parametrize("part", ["analysis", "vector", "words"])
def test_each_chain_yields_after_one_image_for_another_persons_due_preview(part):
    client, user = account()
    if part == "analysis":
        for n in range(3):
            upload(client, private_owner(user), f"New-{n}.png")
        step()
    else:
        old(client, user, 3)
        if part == "words":
            step()
    tick()
    job, = [t for t in tasks() if t["state"] == "queued"]
    other, person = account()
    due = upload(other, private_owner(person), "Waiting.png")
    # A preview may become due even on an older file (e.g. retry, library re-enabled).
    with connection() as db:
        db.execute("UPDATE files SET created=created-interval '1 day' WHERE id=%s", (due["id"],))
    execute(str(job["id"]))
    done = features()
    assert sum(f[2 if part == "words" else 0] is not None for f in done.values()) == 1
    assert tasks()[-1]["state"] == "completed"
    tick()
    assert tasks(due)[0]["kind"] == "photo_process"
