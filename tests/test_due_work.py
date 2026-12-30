"""Background mail and calendar sync: one run reads everything that is due, several accounts at once, and a server
that fails or says nothing holds up no other account."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
import socket
import time
from uuid import uuid4

import httpx
import psycopg
import pytest

from code_plans import node, plan
from database import connection
import native_worker
import paired_mcp as mcp
from paired_mcp import token_user
from test_calendar import dav_server as dav_server
from rust_tool_fixture import drive_tools as drive_tools
from test_auth import account
from test_inbox import allowed_target, point_target
from test_project_sync import paired
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_remote import calendar_account as calendar_account
from test_rust_mail_body import mixed
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_mail_messages import messages

pytestmark = pytest.mark.usefixtures("isolated_database")
# Plain TLS only: the scheduling under test does not depend on how the connection starts.
tls = pytest.mark.parametrize("imap_server", ["ssl"], indirect=True)
# A round that is due now, its folder list included.
FORCE = "UPDATE inbox_sync_state SET next_due=now(),discovered=discovered-interval '10 minutes' WHERE account_id=%s"
FAILED = "SELECT last_error FROM inbox_sync_state WHERE account_id=%s"


def wait_for(check, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("The background sync did not get there in time")


def value(sql, *args):
    with connection() as db:
        row = db.execute(sql, args).fetchone()
        return next(iter(row.values())) if row else None


def run(sql, *args):
    with connection() as db:
        db.execute(sql, args)


def read(account):
    return value("SELECT count(*) FROM inbox_sync_folders WHERE account_id=%s AND complete", account)


def one_run(queue="inbox-sync"):
    """What the clock queues for the background sync, and one job of it."""
    native_worker.housekeeping()
    return native_worker.drain(queue)


def queue_schema():
    """The queue is there, and what connecting has read by itself no longer holds a place."""
    native_worker.first_reads()
    with connection() as db:
        native_worker.apply_schema(db)


def second(owner, first, host, port):
    """Another mail account of the same person, on its own server."""
    target = allowed_target(dict(host=uuid4().hex + ".mail.test", port=993, protocol="imap")).json()["id"]
    point_target(target, host, port, "ssl")
    body = {**first, "id": str(uuid4()), "title": "Second", "address": "second@example.test", "imap_target": target}
    owner.post("/api/inbox/accounts", json=body).raise_for_status()
    return body["id"], target


@contextmanager
def held(source, account):
    """What the background sync holds while it reads this account."""
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True) as db:
        db.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))", (f"{source}-read:{account}",))
        yield


def silent(host):
    """A server that accepts a connection and never says anything."""
    listener = socket.socket()
    listener.bind((host, 0))
    listener.listen(32)
    return listener


@tls
def test_one_run_reads_every_due_folder_with_two_sign_ins(imap_server, monkeypatch, tmp_path):
    messages(imap_server, 250)  # two portions for every folder
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    before = imap_server["logins"], imap_server["lists"]
    assert one_run() == 1
    assert read(cfg["id"]) == 4
    # One for the folder list, which also proves the password; one session for all the folder reads.
    assert (imap_server["logins"] - before[0], imap_server["lists"] - before[1]) == (2, 1)
    assert value("SELECT count(*) FROM inbox_message_states WHERE account_id=%s", cfg["id"]) == 1000
    assert value("SELECT next_due>now()+interval '4 minutes' FROM inbox_sync_state WHERE account_id=%s", cfg["id"])


@tls
def test_a_silent_server_holds_up_no_other_account_not_even_of_the_same_person(imap_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    with silent(imap_server["host"]) as listener:
        stuck, _ = second(owner, cfg, imap_server["host"], listener.getsockname()[1])
        native_worker.housekeeping()
        run("UPDATE inbox_sync_state SET next_due=now()-interval '1 hour' WHERE account_id=%s", stuck)
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(native_worker.drain, "inbox-sync")
            wait_for(lambda: read(cfg["id"]) == 4, 8)
            assert not job.done(), "the silent server is still being waited for"
            job.result(timeout=45)
    assert value("SELECT last_error FROM inbox_sync_state WHERE account_id=%s", stuck)
    assert value("SELECT last_error FROM inbox_sync_state WHERE account_id=%s", cfg["id"]) == ""


@tls
def test_a_revoked_server_at_the_head_of_the_line_holds_nobody_up(imap_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    gone, target = second(owner, cfg, imap_server["host"], 9)
    run("UPDATE mail_targets SET revoked=true WHERE id=%s", target)
    native_worker.housekeeping()
    run("UPDATE inbox_sync_state SET next_due=now()-interval '1 hour' WHERE account_id=%s", gone)
    native_worker.drain("inbox-sync")
    assert read(cfg["id"]) == 4
    assert value("SELECT next_due>now() FROM inbox_sync_state WHERE account_id=%s", gone), "not picked again at once"


@tls
def test_a_failing_folder_stops_neither_the_others_nor_the_next_round(imap_server, monkeypatch, tmp_path):
    def folder(name):
        if name == "A&-B":
            raise ValueError("this folder cannot be read")
        return {uid: {"header": b"Subject: Synthetic\r\n\r\n"} for uid in (1, 2, 3)}

    imap_server["read_mail"] = folder
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    for _ in range(2):
        run("UPDATE inbox_sync_state SET next_due=now() WHERE account_id=%s", cfg["id"])
        one_run()
    assert read(cfg["id"]) == 3
    assert value("SELECT last_error FROM inbox_sync_state WHERE account_id=%s", cfg["id"])
    looked = value("SELECT checked_at FROM inbox_sync_folders WHERE account_id=%s AND folder='INBOX'", cfg["id"])
    run("UPDATE inbox_sync_state SET discovered=discovered-interval '10 minutes',next_due=now() WHERE account_id=%s", cfg["id"])
    one_run()
    assert value("SELECT checked_at>%s FROM inbox_sync_folders WHERE account_id=%s AND folder='INBOX'", looked, cfg["id"])


@tls
def test_a_started_round_is_finished_before_the_next_begins(imap_server, monkeypatch, tmp_path):
    messages(imap_server, 250)
    owner, user, cfg, path = mailbox(imap_server, monkeypatch, tmp_path)
    owner.post("/api/inbox/accounts/" + cfg["id"] + "/sync").raise_for_status()
    age = "UPDATE inbox_sync_state SET discovered=discovered-interval '10 minutes' WHERE account_id=%s"
    assert native_worker.mail_sync(cfg["id"]) and native_worker.mail_sync(cfg["id"])  # the list, then the inbox
    run(age, cfg["id"])
    assert native_worker.mail_sync(cfg["id"]) and imap_server["lists"] == 1, "every folder gets its turn first"
    assert native_worker.mail_sync(cfg["id"]) and native_worker.mail_sync(cfg["id"])
    # Every folder has been looked at; older mail is still being filled in. That does not delay the next round.
    run(age, cfg["id"])
    assert native_worker.mail_sync(cfg["id"]) and imap_server["lists"] == 2
    while native_worker.mail_sync(cfg["id"]):
        pass
    assert read(cfg["id"]) == 4
    assert value("SELECT count(*) FROM inbox_message_states WHERE account_id=%s", cfg["id"]) == 1000


@tls
def test_what_a_person_asks_for_gets_in_during_a_long_visit(imap_server, rust_server, monkeypatch, tmp_path):
    messages(imap_server, 250)
    imap_server["rtt"] = 0.15
    owner, user, cfg, path = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    native_worker.housekeeping()
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(native_worker.drain, "inbox-sync")
        wait_for(lambda: imap_server.get("fetches", 0) >= 1, 10)
        waited = []
        for _ in range(3):
            began = time.monotonic()
            assert rust_server.get(path, headers=auth(owner)).status_code == 200
            waited.append(time.monotonic() - began)
        assert not job.done(), "the answers came while the sync was still running"
        job.result(timeout=60)
    assert max(waited) < 4, waited
    assert read(cfg["id"]) == 4


@tls
def test_a_read_without_the_app_waits_its_turn_too(imap_server, rust_server, drive_tools, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    _, device = paired(owner, ["inbox"])
    queue_schema()
    native_worker.housekeeping()

    def from_a_paired_device():
        context = mcp.caller.set(token_user(device["token"]))
        try:
            return mcp.lumen_inbox_folders(cfg["id"])
        finally:
            mcp.caller.reset(context)

    imap_server["blocked"] = True
    with ThreadPoolExecutor(max_workers=2) as pool:
        job = pool.submit(native_worker.drain, "inbox-sync")
        assert imap_server["ready"].wait(10)
        imap_server["blocked"] = False  # only the sync's read is held back
        asked = pool.submit(from_a_paired_device)
        time.sleep(1)
        imap_server["release"].set()
        assert asked.result(timeout=20)["folders"]
        job.result(timeout=30)


@tls
def test_the_running_worker_signs_in_once_a_round_and_stops_while_a_server_is_silent(imap_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    process = native_worker.spawn()
    try:
        wait_for(lambda: read(cfg["id"]) == 4, 40)
        signed_in = imap_server["logins"]
        looked = value("SELECT max(checked_at) FROM inbox_sync_folders WHERE account_id=%s", cfg["id"])
        run(FORCE, cfg["id"])
        wait_for(lambda: value("SELECT count(*) FROM inbox_sync_folders WHERE account_id=%s AND checked_at>%s", cfg["id"], looked) == 4, 40)
        assert imap_server["logins"] == signed_in + 1, "only the folder list signs in again"
        with silent(imap_server["host"]) as listener:
            listener.settimeout(30)
            second(owner, cfg, imap_server["host"], listener.getsockname()[1])
            waiting, _ = listener.accept()
            with waiting:
                began = time.monotonic()
                process.terminate()
                assert process.wait(timeout=30) == 0
                assert time.monotonic() - began < 5
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_one_run_checks_every_due_calendar_and_a_silent_one_holds_nobody_up(calendar_account):
    owner, user, account, peer = calendar_account
    queue_schema()
    with silent(peer["target"]["host"]) as listener:
        target = allowed_target(dict(host=peer["target"]["host"], port=listener.getsockname()[1], protocol="caldav")).json()["id"]
        stuck = str(uuid4())
        owner.post("/api/calendar/accounts", json={"id": stuck, "title": "Silent", "target_id": target, **peer["cfg"],
                                                   "store_credentials": True}).raise_for_status()
        run("UPDATE calendar_accounts SET checked_at=now()-interval '1 day' WHERE id=%s", account["id"])
        native_worker.housekeeping()
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(native_worker.drain, "calendar-sync")
            wait_for(lambda: value("SELECT checked_at>now()-interval '1 hour' FROM calendar_accounts WHERE id=%s", account["id"]), 8)
            job.result(timeout=60)
    assert value("SELECT connection_error FROM calendar_accounts WHERE id=%s", account["id"]) == ""
    assert value("SELECT connection_error FROM calendar_accounts WHERE id=%s", stuck)


def test_a_calendar_request_waits_its_turn_behind_the_background_read(calendar_account, rust_server):
    owner, user, account, peer = calendar_account
    queue_schema()
    run("UPDATE calendar_accounts SET checked_at=now()-interval '1 day' WHERE id=%s", account["id"])
    peer["data"]["blocked_discovery"] = True
    native_worker.housekeeping()
    with ThreadPoolExecutor(max_workers=2) as pool:
        job = pool.submit(native_worker.drain, "calendar-sync")
        assert peer["data"]["ready"].wait(10)
        asked = pool.submit(rust_server.get, "/api/calendar/accounts/" + account["id"] + "/calendars", headers=auth(owner))
        time.sleep(1)
        peer["data"]["release"].set()
        response = asked.result(timeout=20)
        job.result(timeout=20)
    assert response.status_code == 200, response.text


@tls
def test_one_persons_mailboxes_at_a_silent_server_lock_nobody_else_out(imap_server, rust_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, path = mailbox(imap_server, monkeypatch, tmp_path)
    other, _ = account()
    listener = silent(imap_server["host"])
    target = allowed_target(dict(host=uuid4().hex + ".mail.test", port=993, protocol="imap")).json()["id"]
    point_target(target, imap_server["host"], listener.getsockname()[1], "ssl")
    stuck = [str(uuid4()) for _ in range(4)]
    for identity in stuck:
        other.post("/api/inbox/accounts", json={**cfg, "id": identity, "imap_target": target}).raise_for_status()
    with ThreadPoolExecutor(max_workers=4) as pool:
        with listener:  # closing it ends what still waits for it
            waiting = [pool.submit(rust_server.get, "/api/inbox/accounts/" + identity + "/folders", headers=auth(other))
                       for identity in stuck]
            time.sleep(1.5)
            began = time.monotonic()
            answer = rust_server.get(path, headers=auth(owner))
        assert answer.status_code == 200 and time.monotonic() - began < 4, answer.text
        for request in waiting:
            request.result(timeout=60)


@tls
def test_a_silent_mailbox_holds_up_no_other_mailbox_of_the_same_person(imap_server, rust_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, path = mailbox(imap_server, monkeypatch, tmp_path)
    listener = silent(imap_server["host"])
    listener.settimeout(20)
    stuck, _ = second(owner, cfg, imap_server["host"], listener.getsockname()[1])
    with ThreadPoolExecutor(max_workers=1) as pool:
        with listener:
            waiting = pool.submit(rust_server.get, "/api/inbox/accounts/" + stuck + "/folders", headers=auth(owner),
                                  timeout=60)
            connection_held = listener.accept()[0]
            began = time.monotonic()
            answer = rust_server.get(path, headers=auth(owner), timeout=60)
            assert answer.status_code == 200 and time.monotonic() - began < 4, answer.text
            connection_held.close()
        waiting.result(timeout=60)


@tls
def test_a_password_changed_at_the_provider_shows_at_the_next_round(imap_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    process = native_worker.spawn()  # the process that keeps sessions signed in
    try:
        wait_for(lambda: read(cfg["id"]) == 4, 40)
        imap_server["reject"] = True  # new sign-ins only: the kept session still answers
        run(FORCE, cfg["id"])
        wait_for(lambda: value(FAILED, cfg["id"]), 20)
    finally:
        process.terminate()
        process.wait(timeout=30)


@tls
def test_an_account_that_failed_keeps_its_turn_by_due_time(imap_server, monkeypatch, tmp_path):
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    failed, _ = second(owner, cfg, imap_server["host"], imap_server["port"])
    queue_schema()
    native_worker.housekeeping()
    run("UPDATE inbox_sync_state SET next_due=now()-interval '1 hour',last_error='one failed read' WHERE account_id=%s", failed)
    assert native_worker.mail_sync()  # one portion, of whoever has been due longest
    assert value("SELECT discovered FROM inbox_sync_state WHERE account_id=%s", failed)


def test_a_calendar_account_that_failed_keeps_its_turn_by_due_time(calendar_account):
    owner, user, account, peer = calendar_account
    failed = str(uuid4())
    owner.post("/api/calendar/accounts", json={"id": failed, "title": "Second", "target_id": account["target_id"], **peer["cfg"],
                                               "store_credentials": True}).raise_for_status()
    queue_schema()
    run("UPDATE calendar_accounts SET checked_at=now()-interval '1 hour' WHERE id=%s", account["id"])
    run("UPDATE calendar_accounts SET checked_at=now()-interval '2 hours',connection_error='one failed read' WHERE id=%s", failed)
    assert native_worker.calendar_sync()
    assert value("SELECT checked_at>now()-interval '1 minute' FROM calendar_accounts WHERE id=%s", failed)


@tls
@pytest.mark.parametrize("command", [b"LIST", b"SEARCH", b"FETCH"], ids=["list", "search", "fetch"])
def test_a_refused_command_is_not_an_empty_mailbox(imap_server, monkeypatch, tmp_path, command):
    messages(imap_server, 3)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    one_run()
    known = "SELECT jsonb_object_agg(folder,uids) FROM inbox_sync_folders WHERE account_id=%s"
    before = value(known, cfg["id"])
    imap_server["messages"][4] = b"Subject: New\r\nMessage-ID: <new@example.test>\r\n\r\n"
    imap_server["refuse"] = [command]
    run(FORCE, cfg["id"])
    one_run()
    assert value(FAILED, cfg["id"]) and value(known, cfg["id"]) == before
    del imap_server["refuse"]
    run(FORCE, cfg["id"])
    one_run()
    assert value("SELECT count(*) FROM events WHERE kind='mail.received'") == 1, "the new mail, once"


@tls
def test_an_unchanged_round_rewrites_no_message_and_still_sees_what_changed(imap_server, rust_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    one_run()
    written = value("SELECT max(updated) FROM inbox_message_states")
    run(FORCE, cfg["id"])
    one_run()
    assert value("SELECT count(*) FROM inbox_message_states WHERE updated>%s", written) == 0
    inbox = "SELECT id::text FROM inbox_message_states WHERE account_id=%s AND folder='INBOX' AND uid=%s"
    gone, changed = value(inbox, cfg["id"], 2), value(inbox, cfg["id"], 1)
    del imap_server["messages"][2]
    imap_server["flags"] = {("INBOX", 1): b""}  # marked unread by another program
    run(FORCE, cfg["id"])
    one_run()
    status = rust_server.get("/api/inbox/accounts/" + cfg["id"] + "/sync", headers=auth(owner),
                             params={"folder": "INBOX", "visible": gone + "," + changed}).json()
    assert status["gone"] == [gone]
    assert [(row["uid"], row["unread"], row["reference_revision"]) for row in status["messages"]] == [(3, False, 1), (1, True, 2)]


def test_a_shown_period_is_read_every_minute_only_while_somebody_looks(calendar_account, rust_server):
    owner, user, account, peer = calendar_account
    owner.post("/api/calendar/accounts/" + account["id"] + "/sync").raise_for_status()
    selected = next(row for row in owner.get("/api/calendar/overview").json() if row.get("account_id") == account["id"])
    period = {"start": "2026-10-01", "end": "2026-11-01", "timezone": "UTC"}
    rust_server.get("/api/calendar/view/" + selected["id"] + "/events", headers=auth(owner), params=period).raise_for_status()
    queue_schema()
    run("UPDATE calendar_accounts SET checked_at=now()")  # only the shown period is left to read

    def read_again(looked, read):
        run("UPDATE calendar_external_ranges SET requested_at=now()-%s::interval,refreshed_at=now()-%s::interval,refresh_after=now()",
            looked, read)
        before = len(peer["data"]["requests"])
        native_worker.calendar_sync()
        return len(peer["data"]["requests"]) > before

    assert read_again("0 minutes", "1 minute")          # somebody looks: every minute
    assert not read_again("10 minutes", "1 minute")     # nobody does: not before the account's turn
    assert read_again("10 minutes", "6 minutes")        # which has come now

    def catalogue_after(looked):
        """An open calendar asks for its catalogue every 30 seconds and reads no events while nothing changes."""
        run("UPDATE calendar_external_ranges SET requested_at=now()-%s::interval", looked)
        rust_server.get("/api/calendar/overview", headers=auth(owner), params={"include_archived": "true"}).raise_for_status()
        return value("SELECT requested_at>now()-interval '1 minute' FROM calendar_external_ranges")

    assert catalogue_after("2 minutes")        # still looked at
    assert not catalogue_after("10 minutes")   # nobody revives what was left


# Longer than a transaction may stay open without a statement (15 s).
LONG = 17


@tls
def test_a_mail_action_waits_for_its_turn_with_nothing_held(imap_server, rust_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    one_run()
    imap_server.update(allow_write=True)
    mail = value("SELECT id::text FROM inbox_message_states WHERE account_id=%s AND folder='INBOX' AND uid=2", cfg["id"])
    body = {"operation_id": str(uuid4()), "action": "read", "messages": [{"id": mail, "revision": 1}]}
    with ThreadPoolExecutor(max_workers=1) as pool:
        with held("mail", cfg["id"]):
            asked = pool.submit(rust_server.post, "/api/inbox/messages/actions", headers=auth(owner), json=body, timeout=40)
            time.sleep(1)
            with connection() as db:  # the sync stores what it read, this mail included
                db.execute("SET LOCAL lock_timeout='1s'")
                db.execute("UPDATE inbox_message_states SET updated=updated WHERE id=%s", (mail,))
            time.sleep(LONG - 1)
        done = asked.result(timeout=20)
    assert done.status_code == 200 and done.json()["state"] == "accepted", done.text


def test_an_event_of_a_connected_calendar_opens_after_a_long_read(calendar_account, rust_server):
    owner, user, account, peer = calendar_account
    owner.post("/api/calendar/accounts/" + account["id"] + "/sync").raise_for_status()
    selected = next(row for row in owner.get("/api/calendar/overview").json() if row.get("account_id") == account["id"])
    events = "/api/calendar/view/" + selected["id"] + "/events"
    period = {"start": "2026-10-01", "end": "2026-11-01", "timezone": "UTC"}
    event = rust_server.get(events, headers=auth(owner), params=period).json()["items"][0]["id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        with held("calendar", account["id"]):
            asked = pool.submit(rust_server.get, events + "/" + event, headers=auth(owner), timeout=40)
            time.sleep(LONG)
        response = asked.result(timeout=20)
    assert response.status_code == 200, response.text


@tls
def test_a_read_inside_an_open_transaction_waits_only_briefly_for_the_mailbox(imap_server, rust_server, monkeypatch, tmp_path):
    mixed(imap_server)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    source = dict(kind="message", text="", trigger=dict(kind="message", account_id=cfg["id"], mailbox="INBOX", sender="",
                                                        sample=dict(uid=1, validity="7")))
    rule = owner.post("/api/inbox/rules", json=dict(id=str(uuid4()), name="Busy source", plan=plan(source, node("notify")))).json()

    def start():
        body = dict(revision=rule["revision"], testing=True, idempotency_key=uuid4().hex)
        return rust_server.post("/api/code-library/" + rule["id"] + "/block-runs", headers=auth(owner), json=body, timeout=45)

    with held("mail", cfg["id"]):
        began = time.monotonic()
        response = start()
    assert response.status_code == 429 and time.monotonic() - began < 12, (response.status_code, response.text)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with held("mail", cfg["id"]):  # as long as a sync round may have it
            asked = pool.submit(start)
            time.sleep(2)
        response = asked.result(timeout=30)
    assert response.status_code < 300, response.text


@tls
def test_four_persons_at_a_silent_server_lock_nobody_else_out(imap_server, rust_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, path = mailbox(imap_server, monkeypatch, tmp_path)
    listener = silent(imap_server["host"])
    target = allowed_target(dict(host=uuid4().hex + ".mail.test", port=993, protocol="imap")).json()["id"]
    point_target(target, imap_server["host"], listener.getsockname()[1], "ssl")
    stuck = [(account()[0], str(uuid4())) for _ in range(4)]
    for person, identity in stuck:
        person.post("/api/inbox/accounts", json={**cfg, "id": identity, "imap_target": target}).raise_for_status()
    with ThreadPoolExecutor(max_workers=4) as pool:
        with listener:  # closing it ends what still waits for it
            waiting = [pool.submit(rust_server.get, "/api/inbox/accounts/" + identity + "/folders", headers=auth(person))
                       for person, identity in stuck]
            time.sleep(1.5)
            began = time.monotonic()
            answer = rust_server.get(path, headers=auth(owner))
        assert answer.status_code == 200 and time.monotonic() - began < 4, answer.text
        for request in waiting:
            request.result(timeout=60)


@tls
def test_a_given_up_read_and_a_lost_lock_connection_leave_the_mailbox_readable(imap_server, rust_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    listener = silent(imap_server["host"])
    target = allowed_target(dict(host=uuid4().hex + ".mail.test", port=993, protocol="imap")).json()["id"]
    point_target(target, imap_server["host"], listener.getsockname()[1], "ssl")
    identity = str(uuid4())
    owner.post("/api/inbox/accounts", json={**cfg, "id": identity, "imap_target": target}).raise_for_status()
    path = "/api/inbox/accounts/" + identity + "/folders"
    with listener:
        native_worker.first_reads()
        with pytest.raises(httpx.ReadTimeout):  # the app stops waiting; the server still says nothing
            rust_server.get(path, headers=auth(owner), timeout=2)
        point_target(target, imap_server["host"], imap_server["port"], imap_server["tls"])
        began = time.monotonic()
        answer = rust_server.get(path, headers=auth(owner))
        assert answer.status_code == 200 and time.monotonic() - began < 4, answer.text
    assert value("SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname=current_database() "
                 "AND query LIKE 'SELECT pg_%%advisory_%%lock(hashtextextended%%'")
    answer = rust_server.get(path, headers=auth(owner))
    assert answer.status_code == 200, answer.text
