"""Native event cursors retain account boundaries and committed ordering."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from file_fixtures import event
from database import DataOwner
from database import connection
from test_auth import account
from test_rust_api import rust_server as rust_server, auth


def publish(user, count=1):
    with connection(user["id"]) as db:
        for n in range(count):
            event(
                db, DataOwner(user["id"]), "test.native", {"id": str(uuid4()), "text": "Grüße 漢字", "n": n}
            )


def test_native_event_page_matches_original_and_paginates(rust_server):
    owner, user = account()
    foreign, other = account()
    publish(user, 203)
    publish(other, 2)
    with connection() as db:
        db.execute(
            "UPDATE events SET created=date_trunc('second',created)+interval '0.1234 second' WHERE (data_owner).user_id=%s",
            (user["id"],),
        )
    first = rust_server.get("/api/events", headers=auth(owner))
    assert first.status_code == 200, first.text
    assert first.json() == owner.get("/api/events").json()
    assert len(first.json()) == 200
    # Internal lookup columns (owner and the indexed subject/family copies) stay out of the API.
    assert not {"data_owner", "owner_user_id", "owner_project_id", "subject", "family"} & set().union(*first.json())
    for after in [str(first.json()[-1]["id"]), "0", " 0 ", "+0", "0.0", "0_0", str(2**63 - 1)]:
        expected = owner.get("/api/events", params={"after": after})
        result = rust_server.get("/api/events", params={"after": after}, headers=auth(owner))
        assert result.status_code == expected.status_code == 200, result.text
        assert result.json() == expected.json()
    result = rust_server.get("/api/events", headers=auth(foreign))
    assert result.json() == foreign.get("/api/events").json()
    assert len(result.json()) == 2
    assert "data_owner" not in first.text and "owner_user_id" not in first.text


@pytest.mark.parametrize("after", ["-1", "1__0", "1.5", "9223372036854775808", "word"])
def test_native_event_cursor_rejects_invalid_values(rust_server, after):
    owner, _ = account()
    result = rust_server.get("/api/events", headers=auth(owner), params={"after": after})
    assert result.status_code == 422, result.text


def test_event_read_waits_for_committed_writer(rust_server):
    import threading
    import time

    owner, user = account()
    entered = threading.Event()
    release = threading.Event()

    def write():
        with connection(user["id"]) as db:
            event(db, DataOwner(user["id"]), "test.pending", {})
            entered.set()
            assert release.wait(3)

    with ThreadPoolExecutor(max_workers=2) as pool:
        writing = pool.submit(write)
        assert entered.wait(2)
        reading = pool.submit(rust_server.get, "/api/events", headers=auth(owner))
        time.sleep(0.05)
        assert not reading.done()
        release.set()
        writing.result(timeout=2)
        result = reading.result(timeout=2)
    assert result.status_code == 200, result.text
    assert result.json() == owner.get("/api/events").json()
    assert result.json()[-1]["kind"] == "test.pending"


def test_account_events_are_not_a_mobile_or_desktop_grant(rust_server):
    from test_mobile_scopes import paired_mobile
    from test_desktop_app_scopes import grant_all, app_client

    _, _, mobile, _ = paired_mobile()
    assert mobile.get("/api/events").status_code == 403
    assert rust_server.get("/api/events", headers=auth(mobile)).status_code == 403
    _, user, device, native = grant_all()
    desktop = app_client(native, user, device, "projects")
    assert desktop.get("/api/events").status_code == 403
    assert rust_server.get("/api/events", headers=auth(desktop)).status_code == 403
    assert rust_server.get("/api/events").status_code == 401


def read_frame(lines):
    frame = []
    for line in lines:
        if not line:
            if frame:
                return "\n".join(frame)
        else:
            frame.append(line)
    raise AssertionError("stream ended before next frame")


def test_native_stream_replays_and_resumes_with_last_event_id(rust_server):
    import json

    owner, user = account()
    foreign, other = account()
    publish(user, 3)
    publish(other, 2)
    expected = owner.get("/api/events").json()
    with rust_server.stream(
        "GET",
        "/api/events/stream",
        headers={**auth(owner), "Last-Event-ID": str(expected[0]["id"])},
        params={"after": 0},
    ) as response:
        assert response.status_code == 200, response.read()
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["x-accel-buffering"] == "no"
        assert response.headers["cache-control"] == "no-store"
        lines = response.iter_lines()
        for row in expected[1:]:
            frame = read_frame(lines)
            assert f"id: {row['id']}" in frame
            assert json.loads(frame.split("data: ", 1)[1]) == row


def test_native_stream_tail_and_live_revocation(rust_server):
    import json

    owner, user = account()
    publish(user, 2)
    saved = auth(owner)
    with rust_server.stream("GET", "/api/events/stream", headers=saved, params={"tail": "true"}) as response:
        assert response.status_code == 200, response.read()
        lines = response.iter_lines()
        assert "keepalive" in read_frame(lines)
        publish(user)
        frame = read_frame(lines)
        assert json.loads(frame.split("data: ", 1)[1]) == owner.get("/api/events").json()[-1]
        assert owner.post("/api/auth/logout").status_code == 200
        assert "event: revoked" in read_frame(lines)
        assert list(lines) == []


def test_native_stream_is_told_at_once_and_loses_nothing(rust_server):
    """PostgreSQL wakes the stream (migration 287). A transaction that commits late carries a lower id than one
    already sent, and a notification can go unheard while the listener is away: neither event may be lost."""
    import json
    import time

    owner, user = account()

    def insert(db):
        # Like chat's announcement: no advisory lock of the owner, so nothing orders the two commits.
        return db.execute(
            "INSERT INTO events(data_owner,kind,payload) VALUES(%s,'test.late',%s) RETURNING id",
            (DataOwner(user["id"]), Jsonb({"id": str(uuid4())})),
        ).fetchone()["id"]

    def arrives(lines):
        frame = read_frame(lines)
        while "keepalive" in frame:
            frame = read_frame(lines)
        return json.loads(frame.split("data: ", 1)[1])["id"], frame

    with rust_server.stream("GET", "/api/events/stream", headers=auth(owner), params={"tail": "true"}) as response:
        lines = response.iter_lines()
        assert "keepalive" in read_frame(lines)
        with connection(user["id"]) as slow:
            early = insert(slow)
            with connection(user["id"]) as quick:
                late = insert(quick)
            assert arrives(lines)[0] == late
        found, frame = arrives(lines)
        assert found == early and f"id: {late}" in frame, "the client's place never moves back"
        time.sleep(0.2)
        with connection(user["id"]) as db:
            prompt = insert(db)
        began = time.monotonic()
        assert arrives(lines)[0] == prompt, "and nothing came twice"
        assert time.monotonic() - began < 0.7
        with connection() as db:
            gone = db.execute(
                "SELECT count(pg_terminate_backend(pid)) AS n FROM pg_stat_activity "
                "WHERE datname=current_database() AND query LIKE 'LISTEN %lumen_events%' AND pid<>pg_backend_pid()"
            ).fetchone()["n"]
        assert gone >= 1
        with connection(user["id"]) as db:
            unheard = insert(db)
        began = time.monotonic()
        assert arrives(lines)[0] == unheard
        assert time.monotonic() - began < 5


def test_native_stream_keeps_an_event_below_others_it_has_already_examined(rust_server):
    """Somebody else's events are examined once. An own event that commits late, with a lower id than theirs, still
    arrives, and so does the next one. Theirs are file events, which wake every stream (migration 306)."""
    import json
    import time

    owner, user = account()
    _, other = account()

    def insert(db, who):
        return db.execute(
            "INSERT INTO events(data_owner,kind,payload) VALUES(%s,%s,%s) RETURNING id",
            (DataOwner(who["id"]), "test.late" if who is user else "file.late", Jsonb({"id": str(uuid4())})),
        ).fetchone()["id"]

    def arrives(lines):
        frame = read_frame(lines)
        while "keepalive" in frame:
            frame = read_frame(lines)
        return json.loads(frame.split("data: ", 1)[1])["id"]

    with rust_server.stream("GET", "/api/events/stream", headers=auth(owner), params={"tail": "true"}) as response:
        lines = response.iter_lines()
        assert "keepalive" in read_frame(lines)
        with connection(user["id"]) as slow:
            early = insert(slow, user)
            with connection(other["id"]) as db:
                foreign = insert(db, other)
            time.sleep(0.5)  # the stream has looked at it by now
        assert early < foreign
        assert arrives(lines) == early
        with connection(other["id"]) as db:
            insert(db, other)
        with connection(user["id"]) as db:
            own = insert(db, user)
        assert arrives(lines) == own


def test_a_commit_names_whom_it_can_concern(rust_server):
    """Migration 306: personal events name their accounts, so that only their streams look at once. Anything another
    account may read as well names nobody, which wakes every stream. Migration 307: the notification comes from the
    sender, not from the writer's own commit."""
    import os

    import psycopg

    (_, ann), (_, ben) = account(), account()

    def told(*rows):
        with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True) as ear:
            ear.execute("LISTEN lumen_events")
            with connection() as db:
                writer = db.info.backend_pid
                ids = [db.execute(
                    "INSERT INTO events(data_owner,kind,payload) VALUES(%s,%s,'{}') RETURNING id",
                    (DataOwner(who["id"]), kind),
                ).fetchone()["id"] for who, kind in rows[:1]]
                if rows[1:]:
                    db.execute(
                        "INSERT INTO events(data_owner,kind,payload) SELECT ROW(who,NULL)::lumen_data_owner,kind,'{}' "
                        "FROM unnest(%s::uuid[],%s::text[]) AS t(who,kind)",
                        ([who["id"] for who, _ in rows[1:]], [kind for _, kind in rows[1:]]),
                    )
            notes = list(ear.notifies(timeout=2, stop_after=2 if rows[1:] else 1))
        assert writer not in {note.pid for note in notes}, "a commit that notifies holds the notification lock"
        # The sender notifies what it took in one pass in no set order.
        heard = sorted((note.payload for note in notes), key=lambda payload: int(payload.split(" ")[0]))
        assert heard[0].split(" ")[0] == str(ids[0])
        return [sorted(payload.split(" ")[1:]) for payload in heard]

    assert told((ann, "chat.changed")) == [[str(ann["id"])]]
    assert told((ann, "chat.changed"), (ann, "chat.changed"), (ben, "task.changed"))[1] == sorted(
        [str(ann["id"]), str(ben["id"])])
    for shared in ("file.updated", "folder.changed"):
        assert told((ann, shared)) == [[]]
        assert told((ann, "chat.changed"), (ann, "chat.changed"), (ann, shared))[1] == []


def test_a_hint_is_sent_with_its_commit_and_not_before(rust_server):
    """Migration 307: what a transaction leaves for the sender is seen by nobody until it commits, and a rolled back
    transaction leaves nothing; a committed one is notified within a moment, by the sender."""
    import os
    import time

    import psycopg

    _, ann = account()

    def write(db):
        db.execute("INSERT INTO events(data_owner,kind,payload) VALUES(%s,'chat.changed','{}')", (DataOwner(ann["id"]),))

    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True) as ear:
        ear.execute("LISTEN lumen_events")

        def heard(seconds):  # other writers of the test database name other accounts
            return [note.payload for note in ear.notifies(timeout=seconds) if str(ann["id"]) in note.payload]

        with connection() as db:
            write(db)
            time.sleep(0.3)  # fifteen passes of the sender
            assert heard(0.01) == [], "a hint is heard before its commit"
            db.rollback()
        time.sleep(0.3)
        assert heard(0.01) == [], "a rolled back transaction leaves a hint"
        with connection() as db:
            write(db)
            time.sleep(0.3)
            assert heard(0.01) == []
        began = time.monotonic()
        assert [payload.split(" ")[1:] for payload in heard(0.5)] == [[str(ann["id"])]]
        assert time.monotonic() - began < 1


@pytest.mark.parametrize("how", ["shared", "moved", "folder-moved", "restored"])
def test_native_stream_brings_what_a_drive_change_makes_visible(rust_server, how):
    """The upload is older than the right to see it, and the stream has examined it by then: sharing, a move into a
    shared folder and a restore wake the stream to read from its place again (migration 287)."""
    import json
    import time

    owner, _ = account()
    reader, person = account()

    def share(kind, item):
        owner.post(f"/api/drive/shares/{kind}/{item['id']}",
                   json={"email": person["email"], "revision": item["revision"]}).raise_for_status()

    def change(path, item, **fields):
        result = owner.patch(f"/api/{path}/{item['id']}", json={
            "revision": item["revision"], "name": item["name"], **fields})
        assert result.status_code == 200, result.text
        return result.json()

    def folder(name):
        return owner.post("/api/file-folders", json={"name": name}).json()

    def upload():
        return owner.post("/api/files", data={"folder": own["id"]}, files={"file": ("Beleg.txt", b"content")}).json()

    shared, own = folder("Geteilt"), folder("Eigen")
    if how in ("moved", "folder-moved"):
        share("folder", shared)
    if how == "restored":  # in a shared folder, but in the bin: not to be seen
        file = change("files", upload(), folder_id=own["id"], trashed=True)
        share("folder", own)
    with rust_server.stream("GET", "/api/events/stream", headers=auth(reader), params={"tail": "true"}) as response:
        lines = response.iter_lines()
        assert "keepalive" in read_frame(lines)
        time.sleep(0.5)  # a new server's listener is up, and its first wake behind the stream
        if how == "restored":
            folder("Später")  # somebody else's event after the upload: the stream examines up to here
        else:
            file = upload()
        time.sleep(0.5)  # the stream has looked and found nothing of this person's
        if how == "shared":
            share("file", file)
        elif how == "moved":
            change("files", file, folder_id=shared["id"])
        elif how == "folder-moved":
            change("file-folders", own, parent_id=shared["id"])
        else:
            change("files", file, folder_id=own["id"], trashed=False)
        # Sharing the folder told the reader's Photos after the upload, so the stream began behind it (migration 560):
        # the restore itself is what reaches them.
        expected = "file.restored" if how == "restored" else "file.created"
        # Without the wake the next frame is a later event or, after a quiet while, only a sign of life.
        for _ in range(5):
            frame = read_frame(lines)
            assert "data: " in frame, "the earlier upload never came"
            row = json.loads(frame.split("data: ", 1)[1])
            if row["kind"] == expected:
                break
        assert row["kind"] == expected and row["payload"]["id"] == file["id"]


@pytest.mark.parametrize("last", ["-1", "1.0", "bogus", str(2**63)])
def test_native_stream_rejects_bad_headers(rust_server, last):
    owner, _ = account()
    response = rust_server.get("/api/events/stream", headers={**auth(owner), "Last-Event-ID": last})
    assert response.status_code == 400, response.text


