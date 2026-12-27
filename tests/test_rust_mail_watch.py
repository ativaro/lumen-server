"""New mail in seconds: the running worker holds one IMAP `IDLE` per mailbox (`worker::mail_watch`). The watch only
marks the inbox due; the sync reads it, and everything that waits for new mail starts once. Real worker processes,
real TLS, the stand-in server of test_rust_mail_folders."""
import socket
import subprocess
import time
from contextlib import suppress
from uuid import uuid4

import pytest

import native_worker
from code_plans import node, plan
from test_auth import account
from test_code_triggers_v3 import enable, test_saved as try_out
from test_due_work import queue_schema, run, value, wait_for
from test_rust_api import rust_server as rust_server
from test_rust_mail_body import mixed
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_routine_news import tasks
from test_rust_routine_scheduler import ready

# Plain TLS only: how a connection starts is not what is tested here.
pytestmark = [pytest.mark.usefixtures("isolated_database"),
              pytest.mark.parametrize("imap_server", ["ssl"], indirect=True)]
# „Seconds“: the time from the server's word to the mail being there and what waits for it having started.
SOON = 5


class World:
    def __init__(self, server, owner, user, cfg, logs):
        self.server, self.owner, self.user, self.account, self.logs = server, owner, user, cfg["id"], logs
        self.running = []

    def worker(self):
        with (self.logs / f"worker{len(self.running)}.log").open("w") as log:
            self.running.append(native_worker.spawn(stdout=log, stderr=log))
        return self.running[-1]

    def watching(self):
        return len(self.server.get("idling", ()))

    def looked(self):
        """Every folder has been read once."""
        return value("SELECT count(*) FROM inbox_sync_folders WHERE account_id=%s AND complete", self.account) == 4

    def put(self, uid):
        """A mail is at the server; `tell` says so."""
        raw = self.server["messages"][1].replace(b"MIME sample", b"Neue %d" % uid)
        self.server["messages"] = {**self.server["messages"], uid: raw}

    def tell(self):
        self.server["arrived"] = self.server.get("arrived", 0) + 1

    def arrive(self, uid):
        self.put(uid)
        self.tell()

    def filed(self, uid):
        return value("SELECT count(*) FROM inbox_message_states WHERE account_id=%s AND folder='INBOX' AND uid=%s",
                     self.account, uid) == 1

    def told(self):
        return value("SELECT count(*) FROM notifications WHERE user_id=%s AND title='Neue Nachricht'", self.user["id"])

    def drop(self):
        """The server ends every session: the watches' and those the sync keeps."""
        for stream in list(self.server.get("streams", ())):
            with suppress(OSError):
                stream.shutdown(socket.SHUT_RDWR)


@pytest.fixture
def world(imap_server, rust_server, monkeypatch, tmp_path):
    imap_server["idle"] = True
    mixed(imap_server)
    # The worker asks the API of this test for the clock of routines and rules, never whatever listens locally.
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    queue_schema()
    made = World(imap_server, owner, user, cfg, tmp_path)
    yield made
    for process in made.running:
        process.terminate()
    for process in made.running:
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def started(world):
    world.worker()
    wait_for(lambda: world.looked() and world.watching() == 1, 40)


def prefer(world, **changes):
    body = world.owner.get("/api/inbox/preferences").json() | changes
    world.owner.put("/api/inbox/preferences", json=body).raise_for_status()


def test_new_mail_is_there_in_seconds_and_what_waits_for_it_starts_once(world):
    prefer(world, notify_mail=True, mail_notice_mode="all")
    started(world)
    source = dict(kind="message", text="", trigger=dict(kind="message", account_id=world.account, mailbox="INBOX",
                                                        sender="", sample=dict(uid=1, validity="7")))
    rule = world.owner.post("/api/inbox/rules", json=dict(
        id=str(uuid4()), name="Watch", plan=plan(source, node("mail_action", {"action": "label", "label": "Neu"})))).json()
    try_out(world.owner, rule)
    assert enable(world.owner, rule).status_code == 200
    routine = ready(world.owner, prompt="Sieh nach.", trigger="mail.received")
    runs = "SELECT count(*) FROM code_block_runs WHERE entry_id=%s AND NOT testing"
    # The first pass of the notices only records where the mailbox stands.
    wait_for(lambda: value("SELECT latest_uid FROM inbox_account_processing WHERE account_id=%s", world.account) == 1, 30)
    assert world.told() == 0 and not tasks(routine) and value(runs, rule["id"]) == 0

    # Rule and routine have just looked: left to their 15 seconds they would be late.
    run("UPDATE code_block_triggers SET next_run=now()+interval '14 seconds' WHERE entry_id=%s", rule["id"])
    run("UPDATE routines SET next_run=now()+interval '14 seconds' WHERE id=%s", routine["id"])
    began, took = time.monotonic(), {}
    world.arrive(2)
    checks = {"inbox": lambda: world.filed(2), "notice": lambda: world.told() == 1,
              "routine": lambda: len(tasks(routine)) == 1, "rule": lambda: value(runs, rule["id"]) == 1}
    while len(took) < len(checks) and time.monotonic() - began < 30:
        took |= {name: round(time.monotonic() - began, 1) for name, check in checks.items() if name not in took and check()}
        time.sleep(.05)
    print("SECONDS", took)
    assert len(took) == len(checks) and max(took.values()) <= SOON, took
    shown = world.owner.get(f"/api/inbox/accounts/{world.account}/sync?folder=INBOX").json()
    assert "Neue 2" in [mail["subject"] for mail in shown["messages"]]
    # Once: nothing of it starts again, also not with the next word of the server.
    world.tell()
    time.sleep(7)
    assert (world.told(), len(tasks(routine)), value(runs, rule["id"])) == (1, 1, 1)


def test_mail_that_arrives_while_the_inbox_is_read_is_read_next(world):
    started(world)
    world.server["blocked"] = True
    world.server["ready"].clear()
    world.arrive(2)
    assert world.server["ready"].wait(SOON), "the look after the server's word did not come"
    world.arrive(3)  # after the search of the read that is under way
    time.sleep(1.5)
    world.server["blocked"] = False
    world.server["release"].set()
    wait_for(lambda: world.filed(2) and world.filed(3), SOON)
    assert value("SELECT count(*) FROM events WHERE kind='mail.received' AND payload->>'account'=%s",
                 world.account) == 2


def test_frequent_new_mail_does_not_push_the_round_of_the_other_folders_back(world):
    started(world)
    time.sleep(2)  # the look that covers the start of the watch
    run("UPDATE inbox_sync_state SET discovered=now()-interval '4 minutes' WHERE account_id=%s", world.account)
    lists = world.server["lists"]
    world.arrive(2)
    wait_for(lambda: world.filed(2), SOON)
    wait_for(lambda: value("SELECT next_due<now()+interval '70 seconds' FROM inbox_sync_state WHERE account_id=%s",
                           world.account), SOON)
    assert world.server["lists"] == lists, "only the inbox is looked at"
    # The round of all folders is old: the next word begins it, and the inbox comes first in it.
    run("UPDATE inbox_sync_state SET discovered=now()-interval '6 minutes' WHERE account_id=%s", world.account)
    world.arrive(3)
    wait_for(lambda: world.filed(3) and world.server["lists"] == lists + 1, SOON)


def test_a_lost_connection_comes_back_with_a_growing_pause_and_leaves_no_mail_behind(world):
    started(world)
    world.server["down"] = True
    world.server["connects"] = []
    world.drop()
    world.put(2)  # nobody is there to be told
    time.sleep(8)
    attempts = world.server["connects"]
    # Pauses of 1, 2, 4 s (and up to a quarter more).
    assert 2 <= len(attempts) <= 4, attempts
    assert len(attempts) == 2 or attempts[-1] - attempts[-2] > 1.5 * (attempts[1] - attempts[0]), attempts
    # An outage long enough for a round of the sync to fail: it would wait out its pause, the watch is back first.
    run("UPDATE inbox_sync_state SET last_error='x',next_due=now()+interval '30 minutes' WHERE account_id=%s",
        world.account)
    world.server["down"] = False
    wait_for(lambda: world.filed(2) and world.watching() == 1, 15)


def test_a_restarted_worker_watches_again_and_finds_what_came_meanwhile(world):
    started(world)
    first = world.running[0]
    first.terminate()
    assert first.wait(timeout=30) == 0
    wait_for(lambda: world.watching() == 0, SOON)
    world.put(2)
    world.worker()
    wait_for(lambda: world.filed(2) and world.watching() == 1, 10)


def test_a_changed_password_is_not_hammered_and_the_new_one_carries_on(world):
    started(world)
    world.server["password"] = "changed-at-the-provider"
    logins = world.server["logins"]
    world.drop()
    wait_for(lambda: value("SELECT ended IS NOT NULL FROM account_sign_ins WHERE account_id=%s", world.account), 20)
    time.sleep(8)
    # The watch once, the sync once: then the sign-in has ended and nothing tries it again.
    assert world.server["logins"] - logins <= 2 and world.watching() == 0
    row = next(a for a in world.owner.get("/api/inbox/accounts").json() if a["id"] == world.account)
    world.owner.patch(f"/api/inbox/accounts/{world.account}/settings", json=dict(
        revision=row["revision"], title=row["title"], preferences=row["preferences"],
        password="changed-at-the-provider")).raise_for_status()
    wait_for(lambda: world.watching() == 1, 15)
    wait_for(lambda: world.looked(), 15)
    time.sleep(1)
    world.arrive(2)
    wait_for(lambda: world.filed(2), SOON)


def test_fetching_by_hand_and_a_removed_mailbox_end_the_watch(world):
    started(world)
    prefer(world, poll_minutes=0)
    wait_for(lambda: world.watching() == 0, SOON)
    world.put(2)
    logins = world.server["logins"]
    time.sleep(4)
    assert not world.filed(2) and world.server["logins"] == logins
    prefer(world, poll_minutes=5)
    wait_for(lambda: world.watching() == 1 and world.filed(2), 10)
    world.owner.delete(f"/api/inbox/accounts/{world.account}").raise_for_status()
    wait_for(lambda: world.watching() == 0, SOON)
    logins = world.server["logins"]
    time.sleep(4)
    assert world.server["logins"] == logins


def test_two_workers_keep_one_watch_and_tell_once(world):
    prefer(world, notify_mail=True, mail_notice_mode="all")
    started(world)
    world.worker()
    wait_for(lambda: value("SELECT latest_uid FROM inbox_account_processing WHERE account_id=%s", world.account) == 1, 30)
    time.sleep(5)
    assert world.watching() == 1
    world.arrive(2)
    wait_for(lambda: world.told() == 1, SOON)
    time.sleep(5)
    assert world.told() == 1 and world.watching() == 1
    world.running[0].kill()  # the other takes over
    world.running[0].wait()
    wait_for(lambda: world.watching() == 1 and world.running[1].poll() is None, 20)
    time.sleep(2)
    world.arrive(3)
    wait_for(lambda: world.told() == 2, 10)


def test_a_server_without_idle_keeps_the_interval(world):
    world.server["idle"] = False
    world.worker()
    wait_for(world.looked, 40)
    time.sleep(3)
    logins = world.server["logins"]
    time.sleep(8)
    assert world.server["logins"] == logins and b"IDLE" not in world.server["verbs"]
    assert world.server["verbs"].count(b"LOGOUT") == 1
