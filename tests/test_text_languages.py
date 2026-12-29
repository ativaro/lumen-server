"""Scans and photos are read in a person's languages: what their browser said first, then their choice in Settings.
No language data is needed here: the reader and Tesseract are told, and stand-ins write down what."""
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from database import connection
import native_worker
from file_fixtures import immutable_file
from native_tool import reader_launcher
from test_auth import account
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_document_jobs import native, queue_schema

pytestmark = pytest.mark.usefixtures("isolated_database")
CHOICE = "/api/me/text-languages"


def say(server, client, tag):
    """What the page reports at its start."""
    answer = server.put("/api/me/timezone", headers=auth(client), json={"timezone": "Europe/Berlin", "text_language": tag})
    assert answer.status_code == 200, answer.text


def chosen(server, client):
    return server.get(CHOICE, headers=auth(client)).json()["languages"]


def choose(server, client, *languages):
    answer = server.put(CHOICE, headers=auth(client), json={"languages": list(languages)})
    assert answer.status_code == 200, answer.text
    return answer.json()["languages"]


@pytest.fixture
def told(monkeypatch, tmp_path):
    """The languages each start of the document reader was told."""
    log = tmp_path / "told"
    monkeypatch.setenv("LUMEN_READER_SANDBOX", str(reader_launcher(
        tmp_path / "told.py", before="import json\n"
        f'open({str(log)!r},"a").write(json.loads(sys.argv[-1])["env"].get("LUMEN_OCR_LANGUAGES","-")+"\\n")')))
    return lambda: log.read_text().split() if log.exists() else []


def test_the_browsers_first_word_and_her_own_choice(rust_server):
    owner, user = account()
    other, _ = account()
    assert rust_server.get("/api/me", headers=auth(owner)).json()["text_languages_missing"] is True
    shown = rust_server.get(CHOICE, headers=auth(owner)).json()
    assert shown["languages"] == ["deu"]
    assert {"code": "chi_sim", "tag": "zh-Hans"} in shown["offered"]
    assert "eng" not in [row["code"] for row in shown["offered"]]

    say(rust_server, owner, "fr-FR")
    assert chosen(rust_server, owner) == ["fra", "deu"]
    assert "text_languages_missing" not in rust_server.get("/api/me", headers=auth(owner)).json()
    # The first word holds, and a language nobody carries does not break the report of the zone.
    say(rust_server, owner, "ru-RU")
    assert chosen(rust_server, owner) == ["fra", "deu"]
    say(rust_server, other, "xx-unknown")
    assert chosen(rust_server, other) == ["deu"]

    # Her choice: German can go, English is always read and never kept.
    assert choose(rust_server, owner, "rus", "fra", "rus") == ["rus", "fra"]
    for wrong in (["eng"], ["xxx"], "fra"):
        answer = rust_server.put(CHOICE, headers=auth(owner), json={"languages": wrong})
        assert answer.status_code == 422, wrong
    assert rust_server.put(CHOICE, headers={**auth(owner), "X-Lumen-CSRF": "wrong"}, json={"languages": []}).status_code == 403
    assert rust_server.put(CHOICE, json={"languages": []}).status_code in (401, 403)
    assert rust_server.get(CHOICE).status_code == 401
    assert chosen(rust_server, owner) == ["rus", "fra"] and chosen(rust_server, other) == ["deu"]


def test_a_file_is_read_in_its_owners_and_its_uploaders_languages(told, rust_server):
    owner, user = account()
    colleague, other = account()
    say(rust_server, owner, "de-DE")
    say(rust_server, colleague, "fr-FR")
    own = immutable_file(uuid4(), user["data_owner"], user, "Own.txt", b"mine")
    shared = immutable_file(uuid4(), user["data_owner"], user, "Theirs.txt", b"uploaded by a colleague")
    with connection() as db:
        db.execute("UPDATE files SET author_id=%s WHERE id=%s", (other["id"], shared["id"]))
    assert native("prepare", file_id=str(own["id"])) == {"prepared": True}
    assert native("prepare", file_id=str(shared["id"])) == {"prepared": True}
    assert told() == ["deu+eng", "deu+fra+eng"]


def test_a_reading_that_is_kept_belongs_to_its_languages(told, request):
    server = request.getfixturevalue("rust_server")
    owner, user = account()
    file = immutable_file(uuid4(), user["data_owner"], user, "Kept.txt", b"read on request")
    path = f"/api/drive/documents/{file['id']}/content?revision=1"

    def read():
        answer = server.get(path, headers=auth(owner))
        assert answer.status_code == 200, answer.text
        return answer.json()["text"]

    assert read() == read() == "read on request"
    assert told() == ["deu+eng"]
    choose(server, owner, "rus")
    assert read() == "read on request"
    assert told() == ["deu+eng", "rus+eng"]


def test_the_photo_button_reads_in_the_languages_of_whoever_presses_it(monkeypatch, request, tmp_path):
    from native_worker import execute
    from photo_fixtures import private_owner
    from test_photos import upload

    # Stands in for Tesseract: the "text" of the photo is what it was told.
    tool = tmp_path / "tesseract"
    tool.write_text('#!/bin/sh\nshift\necho "$*"\n')
    tool.chmod(0o700)
    monkeypatch.setenv("LUMEN_PHOTO_OCR_BIN", str(tool))
    server = request.getfixturevalue("rust_server")
    owner, user = account()
    say(server, owner, "fr-FR")
    photo = upload(owner, private_owner(user), data=Path("tests/fixtures/photo-ocr.png").read_bytes())
    assert server.get("/api/photos/text-recognition", headers=auth(owner)).json()["languages"] == ["fra", "deu", "eng"]
    path, body = f"/api/photos/{photo['id']}/text", {"request_id": str(uuid4())}
    created = server.post(path, json=body, headers=auth(owner))
    assert created.status_code == 200, created.text
    execute(created.json()["id"])
    done = server.post(path, json=body, headers=auth(owner)).json()
    assert done["state"] == "completed", done.get("error")
    assert "-l fra+deu+eng --psm 3" in done["result"], done["result"]


def preparation(file):
    with connection() as db:
        return db.execute("SELECT * FROM document_preparations WHERE file_id=%s", (file["id"],)).fetchone()


def sections(file):
    with connection() as db:
        return [row["payload"]["text"] for row in db.execute(
            "SELECT payload FROM document_sections WHERE file_id=%s ORDER BY offset_start", (file["id"],)).fetchall()]


def recognised(file):
    """As if the first reading had found its words by recognition, and other words than the file has now."""
    with connection() as db:
        db.execute("UPDATE document_sections SET payload=payload||jsonb_build_object("
                   "'text','alt'||substr(payload->>'text',4),'blocks',jsonb_build_array(jsonb_build_object('method','ocr')))"
                   " WHERE file_id=%s", (file["id"],))


def priorities():
    with connection() as db:
        return {(row["args"]["file_id"], row["args"]["offset"]): row["priority"] for row in db.execute(
            "SELECT args,priority FROM procrastinate_jobs WHERE task_name='lumen.document.prepare' AND status='todo'"
        ).fetchall()}


def test_a_language_that_joins_reads_again_and_the_old_words_stay_until_the_new_ones(rust_server):
    owner, user = account()
    queue_schema()
    scan = immutable_file(uuid4(), user["data_owner"], user, "Scan.txt", ("neu " * 20000).encode())
    plain = immutable_file(uuid4(), user["data_owner"], user, "Plain.txt", b"never recognised")
    for offset in (0, 60000):
        assert native("prepare", file_id=str(scan["id"]), offset=offset) == {"prepared": True}
    assert native("prepare", file_id=str(plain["id"])) == {"prepared": True}
    recognised(scan)

    # A language that goes leaves what is read alone.
    choose(rust_server, owner)
    native("enqueue")
    assert preparation(scan)["state"] == "complete" and "again" not in preparation(scan)["resume"]
    assert sections(scan)[0].startswith("alt")

    choose(rust_server, owner, "rus", "deu")
    fresh = immutable_file(uuid4(), user["data_owner"], user, "Fresh.txt", b"first reading")
    assert native("enqueue") == {"enqueued": 2}
    again = preparation(scan)
    assert (again["state"], again["next_offset"], again["bytes"]) == ("queued", 0, 0)
    assert again["resume"]["languages"] == "rus+deu+eng" and again["resume"]["again"] is True
    # Nothing in it to recognise: it only takes today's list and is not looked at again.
    kept = preparation(plain)
    assert (kept["state"], kept["resume"]["languages"]) == ("complete", "rus+deu+eng") and "again" not in kept["resume"]
    assert sections(plain) == ["never recognised"]
    # The first reading stands before the second one.
    assert priorities() == {(str(fresh["id"]), 0): 0, (str(scan["id"]), 0): -2}
    assert [text[:3] for text in sections(scan)] == ["alt", "alt"]
    found = rust_server.get("/api/drive/documents/search?query=alt", headers=auth(owner)).json()
    assert str(scan["id"]) in str(found), found

    assert native("prepare", file_id=str(scan["id"])) == {"prepared": True}
    assert [text[:3] for text in sections(scan)] == ["neu", "alt"]
    # A reading in between never joins new and old words.
    path = f"/api/drive/documents/{scan['id']}/content?revision=1&offset=60000"
    assert rust_server.get(path, headers=auth(owner)).json()["text"].startswith("neu")
    assert native("prepare", file_id=str(scan["id"]), offset=60000) == {"prepared": True}
    assert [text[:3] for text in sections(scan)] == ["neu", "neu"]
    done = preparation(scan)
    assert done["state"] == "complete" and "again" not in done["resume"]


def test_a_reading_under_way_starts_over_and_a_picture_without_words_is_tried_again(rust_server):
    owner, user = account()
    long = immutable_file(uuid4(), user["data_owner"], user, "Long.txt", ("neu " * 20000).encode())
    blank = immutable_file(uuid4(), user["data_owner"], user, "Blank.png",
                           Path("tests/fixtures/photo-ocr.png").read_bytes(), "image/png")
    queue_schema()
    assert native("prepare", file_id=str(long["id"])) == {"prepared": True}
    assert native("prepare", file_id=str(blank["id"])) == {"prepared": True}
    with connection() as db:
        # As a picture ends in which nothing was found.
        db.execute("DELETE FROM document_sections WHERE file_id=%s", (blank["id"],))
        db.execute("UPDATE document_preparations SET state='failed',error_code='no_content' WHERE file_id=%s", (blank["id"],))
    choose(rust_server, owner, "rus", "deu")
    native("enqueue")
    assert (preparation(long)["state"], preparation(long)["next_offset"]) == ("queued", 0)
    assert (preparation(blank)["state"], preparation(blank)["error_code"]) == ("queued", None)
    # What the change cut off halfway was never read to its end: it goes with the first readings.
    assert priorities() == {(str(long["id"]), 0): 0, (str(blank["id"]), 0): -2}
    # The job that was under way in the old languages publishes nothing.
    assert native("prepare", file_id=str(long["id"]), offset=60000) == {"prepared": False}
    # What a reading from before there were languages was read in: German and English.
    with connection() as db:
        db.execute("UPDATE document_preparations SET state='complete',resume=resume-'languages' WHERE file_id=%s",
                   (blank["id"],))
    choose(rust_server, owner, "deu")
    native("enqueue")
    assert preparation(blank)["state"] == "complete"


def long_scan(server):
    """A scan of two portions whose words recognition found, read before a language joins."""
    owner, user = account()
    queue_schema()
    scan = immutable_file(uuid4(), user["data_owner"], user, "Scan.txt", ("neu " * 20000).encode())
    for offset in (0, 60000):
        assert native("prepare", file_id=str(scan["id"]), offset=offset) == {"prepared": True}
    recognised(scan)
    return owner, scan


def test_the_version_before_this_one_reads_a_file_again_to_its_end(rust_server):
    """Put back during a second reading, the old server inserts without removing what was read before, and forgets in
    `resume` that it reads again: whatever a new portion covers has to make way by itself."""
    owner, scan = long_scan(rust_server)
    choose(rust_server, owner, "rus", "deu")
    native("enqueue")

    def old_insert(offset, following):
        with connection() as db:
            return db.execute(
                "INSERT INTO document_sections(file_id,offset_start,payload) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                (scan["id"], offset, Jsonb({"text": "neu", "blocks": [], "next_offset": following}))).rowcount

    assert (old_insert(0, 60000), old_insert(60000, None)) == (1, 1)
    assert sections(scan) == ["neu", "neu"]
    # A portion that now reaches further takes the later one's place too.
    assert old_insert(0, None) == 1
    assert sections(scan) == ["neu"]


def opened(server, client, file, offset):
    """The first word of what opening the file at `offset` shows."""
    answer = server.get(f"/api/drive/documents/{file['id']}/content?revision=1&offset={offset}", headers=auth(client))
    assert answer.status_code == 200, answer.text
    return answer.json()["text"][:3]


def ends(file, state):
    with connection() as db:
        db.execute("UPDATE document_preparations SET state=%s WHERE file_id=%s", (state, file["id"]))


def test_opening_shows_what_was_read_before_until_the_second_reading_starts(rust_server):
    owner, scan = long_scan(rust_server)

    def words(offset):
        return opened(rust_server, owner, scan, offset)

    def state(value):
        ends(scan, value)

    choose(rust_server, owner, "rus", "deu")
    native("enqueue")
    assert [words(0), words(60000)] == ["alt", "alt"]
    # Also where the second reading fails before it has anything.
    state("failed")
    assert words(0) == "alt"
    state("queued")
    assert native("prepare", file_id=str(scan["id"])) == {"prepared": True}
    assert (words(0), words(60000)) == ("neu", "neu")
    # Changed once more halfway: what lies there is new in front and old behind, and is not shown as one text.
    choose(rust_server, owner, "fra", "rus", "deu")
    native("enqueue")
    assert [text[:3] for text in sections(scan)] == ["neu", "alt"]
    assert (words(0), words(60000)) == ("neu", "neu")
    # Nor after its first new portion.
    assert native("prepare", file_id=str(scan["id"])) == {"prepared": True}
    assert words(60000) == "neu"


def test_whose_languages_changed_is_looked_for_once_a_minute_not_at_every_tick(rust_server):
    owner, user = account()
    queue_schema()
    scan = immutable_file(uuid4(), user["data_owner"], user, "Scan.txt", b"read before")
    assert native("prepare", file_id=str(scan["id"])) == {"prepared": True}
    recognised(scan)
    choose(rust_server, owner, "rus", "deu")
    # What the clock does at every tick goes over no files.
    native_worker.step("housekeeping")
    assert preparation(scan)["resume"]["languages"] == "deu+eng"
    # The worker looks when it starts.
    worker = native_worker.spawn(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while preparation(scan)["resume"]["languages"] != "rus+deu+eng":
            assert worker.poll() is None and time.monotonic() < deadline, preparation(scan)
            time.sleep(.2)
    finally:
        worker.terminate()
        worker.wait(30)


def test_a_file_in_which_nothing_was_found_is_tried_again_in_a_language_that_joins(rust_server):
    owner, user = account()
    queue_schema()
    # A scanned PDF or an office file of pictures only: not of the image format, and without a single section.
    empty = immutable_file(uuid4(), user["data_owner"], user, "Empty.txt", b"nothing found")
    assert native("prepare", file_id=str(empty["id"])) == {"prepared": True}
    with connection() as db:
        db.execute("DELETE FROM document_sections WHERE file_id=%s", (empty["id"],))
        db.execute("UPDATE document_preparations SET state='failed',error_code='no_content' WHERE file_id=%s",
                   (empty["id"],))
    choose(rust_server, owner, "rus", "deu")
    native("enqueue")
    assert (preparation(empty)["state"], preparation(empty)["error_code"]) == ("queued", None)


def test_what_one_look_does_not_reach_follows_at_the_next_tick(rust_server):
    owner, user = account()
    queue_schema()
    for number in range(250):
        immutable_file(uuid4(), user["data_owner"], user, f"Plain {number}.txt", b"never recognised")
    with connection() as db:
        db.execute("INSERT INTO document_preparations(file_id,version,sha256,reader,state,resume) "
                   "SELECT id,version,sha256,3,'complete',jsonb_build_object('format','text','revision',revision,"
                   "'bookmark',null) FROM files")
    choose(rust_server, owner, "rus", "deu")

    def left():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM document_preparations "
                              "WHERE resume->>'languages' IS DISTINCT FROM 'rus+deu+eng'").fetchone()["n"]

    worker = native_worker.spawn(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # Well within the minute after which the clock looks anyway.
        deadline = time.monotonic() + 40
        while left():
            assert worker.poll() is None and time.monotonic() < deadline, left()
            time.sleep(.2)
    finally:
        worker.terminate()
        worker.wait(30)


@pytest.mark.parametrize("ended", ["failed", "budget"])
def test_a_reading_that_ended_early_is_shown_until_the_next_one_has_something(rust_server, ended):
    owner, scan = long_scan(rust_server)
    words = lambda: (opened(rust_server, owner, scan, 0), opened(rust_server, owner, scan, 60000))
    # The first reading ended this way: what it has is one reading, as before the reset.
    ends(scan, ended)
    choose(rust_server, owner, "rus", "deu")
    native("enqueue")
    assert preparation(scan)["state"] == "queued" and words() == ("alt", "alt")
    # So it is where the second reading ended before it had anything, and the languages change once more.
    ends(scan, ended)
    choose(rust_server, owner, "fra", "rus", "deu")
    native("enqueue")
    assert preparation(scan)["state"] == "queued" and words() == ("alt", "alt")
    # A second reading that ended halfway left new in front and old behind.
    assert native("prepare", file_id=str(scan["id"])) == {"prepared": True}
    ends(scan, ended)
    choose(rust_server, owner, "spa", "rus", "deu")
    native("enqueue")
    assert [text[:3] for text in sections(scan)] == ["neu", "alt"]
    assert words() == ("neu", "neu")


def test_a_second_reading_that_has_begun_goes_before_one_that_has_not(rust_server):
    owner, user = account()
    queue_schema()
    for number in range(25):
        immutable_file(uuid4(), user["data_owner"], user, f"Waiting {number}.txt", b"read before")
    scan = immutable_file(uuid4(), user["data_owner"], user, "Scan.txt", ("neu " * 20000).encode())
    choose(rust_server, owner, "rus", "deu")
    with connection() as db:
        # Second readings, the others waiting longer than the scan: more than one look of the queue takes.
        db.execute("INSERT INTO document_preparations(file_id,version,sha256,reader,state,resume,updated) "
                   "SELECT id,version,sha256,3,'queued',jsonb_build_object('format','text','revision',revision,"
                   "'bookmark',null,'languages','rus+deu+eng','again',true),"
                   "now()-CASE WHEN id=%s THEN interval '0' ELSE interval '1 day' END FROM files", (scan["id"],))
    native("enqueue")
    assert native("prepare", file_id=str(scan["id"])) == {"prepared": True}
    native("enqueue")
    queued = priorities()
    # Its next portion stands before every second reading that has not begun.
    assert queued.get((str(scan["id"]), 60000)) == -1, queued
    assert {priority for (_, offset), priority in queued.items() if offset == 0} == {-2}
