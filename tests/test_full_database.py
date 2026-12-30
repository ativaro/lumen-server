"""SQLSTATE 53100 from the database, without filling a real volume."""
from uuid import uuid4

import pytest
from psycopg import sql

import native_worker
from database import connection
from test_auth import account
from test_calendar_sharing import event_body
from test_chat import group, listed, ok, person, send
from test_desktop_seat import pair
from test_rust_api import rust_server as rust_server
from test_rust_backups_admin import volume as volume

pytestmark = pytest.mark.usefixtures("isolated_database")


def full(table, code="53100", message="private database path"):
    with connection() as db:
        db.execute(sql.SQL("""CREATE FUNCTION no_space() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION USING ERRCODE={}, MESSAGE={}; END $$""").format(sql.Literal(code), sql.Literal(message)))
        db.execute(sql.SQL("CREATE TRIGGER full_disk BEFORE INSERT OR UPDATE ON {} "
                           "FOR EACH STATEMENT EXECUTE FUNCTION no_space()").format(sql.Identifier(table)))


@pytest.mark.parametrize("table", ["documents", "inbox_calendar_events", "tasks"])
def test_no_space_has_one_actionable_answer(table):
    owner, _ = account()
    calendar = ok(owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Local"}))
    path, body = {
        "documents": ("/api/documents", dict(kind="note", title="Note", body="Text")),
        "inbox_calendar_events": (f"/api/calendar/local/{calendar['id']}/events", event_body()),
        "tasks": ("/api/tasks", dict(prompt="Test", idempotency_key=str(uuid4()))),
    }[table]
    full(table)
    answer = owner.post(path, json=body)
    # 503 as before: installed apps ask again only after it. Only the sentence says what is wrong.
    assert answer.status_code == 503, answer.text
    assert "Speicherplatz" in answer.json()["detail"] and "Serververwaltung" in answer.text
    assert "private" not in answer.text and answer.headers["retry-after"] == "1"


def test_a_small_shared_memory_is_not_a_full_disk():
    # PostgreSQL says 53100 as well when /dev/shm is too small for a parallel query.
    owner, _ = account()
    full("documents", message='could not resize shared memory segment "/PostgreSQL.1" to 8 bytes: No space left on device')
    answer = owner.post("/api/documents", json=dict(kind="note", title="Note", body="Text"))
    assert answer.status_code == 503, answer.text
    assert answer.json()["detail"] == "Der Dienst ist vorübergehend nicht verfügbar."


def test_chat_is_readable_and_delivery_catches_up():
    sender, reader, other = map(person, ("Ava", "Ben", "Chris"))
    chat = group(sender, reader)
    seq = ok(send(sender, chat, "Hello"))["seq"]
    full("chat_members")
    assert listed(reader)[chat]["last"]["text"] == "Hello"
    assert chat not in listed(other)
    with connection() as db:
        assert db.execute("SELECT delivered FROM chat_members WHERE chat_id=%s AND user_id=%s",
                          (chat, reader.id)).fetchone()["delivered"] < seq
        db.execute("DROP TRIGGER full_disk ON chat_members")
    members = listed(reader)[chat]["members"]
    assert next(m for m in members if m["id"] == reader.id)["delivered"] == seq


@pytest.mark.parametrize("table,path", [
    ("calendar_external_ranges", "/api/calendar/overview"),
    ("calendar_proposals", "/api/calendar/proposals"),
    ("mail_drafts", "/api/inbox/drafts"),
])
def test_lists_without_housekeeping(table, path):
    owner, _ = account()
    expected = ok(owner.get(path))
    full(table)
    assert ok(owner.get(path)) == expected


def test_paired_read_without_last_seen(rust_server):
    owner, _ = account()
    device = pair(owner)
    headers = {"Authorization": "Bearer " + device["token"]}
    full("devices")
    reply = rust_server.get("/bridge/me", headers=headers)
    assert reply.status_code == 200, reply.text
    assert rust_server.get("/bridge/me").status_code == 401


def test_acknowledgement_retries_without_reclaiming_the_job():
    with connection() as db:
        native_worker.apply_schema(db)
        # A malformed claim always ends as failed. Fail only its first final write.
        job = native_worker.defer(db, "lumen.execute", {}, lock="person:" + str(uuid4()) + ":job:1")
        db.execute("CREATE SEQUENCE finishes")
        db.execute("""CREATE FUNCTION fail_once() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF nextval('finishes')=1 THEN RAISE EXCEPTION USING ERRCODE='53100'; END IF;
            RETURN NEW; END $$""")
        db.execute("""CREATE TRIGGER full_disk BEFORE UPDATE ON procrastinate_jobs FOR EACH ROW
                   WHEN (OLD.status='doing' AND NEW.status='failed') EXECUTE FUNCTION fail_once()""")
    assert native_worker.drain("default") == 1
    with connection() as db:
        assert db.execute("SELECT status,attempts FROM procrastinate_jobs WHERE id=%s",
                          (job,)).fetchone() == {"status": "failed", "attempts": 1}
        assert db.execute("SELECT last_value FROM finishes").fetchone()["last_value"] == 2


def test_old_mail_receipt_still_reports_uncertainty():
    owner, user = account()
    operation = uuid4()
    with connection() as db:
        db.execute("INSERT INTO inbox_mail_operations(id,owner_id,request_hash,state,updated) "
                   "VALUES(%s,%s,'test','sending',now()-interval '3 minutes')", (operation, user["id"]))
    full("inbox_mail_operations")
    assert ok(owner.get(f"/api/inbox/message-actions/{operation}"))["state"] == "uncertain"


@pytest.mark.parametrize("path", ["targets", "repository"])
def test_backup_reads_without_last_seen(path, volume, rust_server):
    from test_backup_recovery import paired
    from test_rust_backups_admin import repository

    owner, _ = account()
    volume(False)
    device, bridge = paired(owner, "Test")
    client, root = repository(device)
    assert client.post(root + "?create=true").status_code == 200
    assert client.post(root + "config", content=b"synthetic").status_code == 200
    full("devices")
    if path == "targets":
        assert ok(bridge.get("/bridge/backup-targets")) == []
    else:
        reply = client.get(root + "config")
        assert reply.status_code == 200, reply.text
        assert reply.content == b"synthetic"
