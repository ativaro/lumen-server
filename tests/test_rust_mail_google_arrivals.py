"""New mail in a Gmail mailbox over its connection: noticed once, told once, and rules, triggers and routines run once
for it (`inbox_sync_job`, `mail_google::Recent`). The stand-in for Google is the one of test_rust_mail_google."""
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

import native_worker
from accounts import no_quiet
from code_clock import tick as code_tick
from code_plans import node, plan
from database import connection
from test_auth import account
from test_code_triggers_v3 import due, enable, test_saved as try_out
from test_rust_api import rust_server as rust_server
from test_rust_mail_google import (Box, box as box, folder, gmail as gmail, isolated_case as isolated_case, modern,
                                   peer as peer, read_check, service, signed_in)
from test_rust_routine_news import clock as clock, end, news, ready, tick
from test_due_work import held
from test_rust_wake import conversation, finish, tasks_of, wake

SEARCH = "in:inbox newer_than:2d"


def stamp(days=0, minutes=0):
    return (datetime.now(timezone.utc) - timedelta(days=days, minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def mail(gmail, identity, thread=None, labels=("INBOX",), days=0, minutes=0, **extra):
    """A mail as Google holds it, sent this long ago."""
    gmail.add(identity, thread or "t-" + identity, 1, labels, date=stamp(days, minutes), **extra)


def look(box):
    """One look of the mail sync into this mailbox, due or not."""
    native_worker.mail_due()
    return native_worker.mail_sync(box.id)


def arrived(box):
    """What the sync told as arrived, oldest first."""
    with connection() as db:
        return [r["subject"] for r in db.execute(
            "SELECT m.metadata->>'subject' AS subject FROM events e JOIN inbox_message_states m "
            "ON m.id=(e.payload->>'id')::uuid WHERE e.kind='mail.received' AND e.payload->>'account'=%s ORDER BY e.id",
            (box.id,))]


def queries(gmail):
    return [arguments["query"] for name, arguments in gmail.calls if name == "search_threads"]


def state(box):
    with connection() as db:
        return db.execute("SELECT extract(epoch FROM next_due-now())/60 AS minutes,last_error FROM inbox_sync_state "
                          "WHERE account_id=%s", (box.id,)).fetchone()


def told(user):
    with connection() as db:
        return [r["title"] for r in db.execute("SELECT title FROM notifications WHERE user_id=%s ORDER BY created",
                                               (user["id"],))]


def prefer(box, **changes):
    path = "/api/inbox/preferences"
    body = box.owner.get(path).json() | changes
    box.owner.put(path, json=body).raise_for_status()


def notices(box):
    """One `lumen.inbox.process` body run."""
    with connection() as db:
        db.execute("UPDATE inbox_preferences SET processed_at=NULL")
    native_worker.step("inbox")


@modern
def test_the_first_look_only_notes_and_a_new_mail_arrives_once(box, gmail):
    mail(gmail, "old", days=1)
    look(box)
    assert arrived(box) == [] and queries(gmail) == [SEARCH]
    mail(gmail, "new", labels=("INBOX", "UNREAD"))
    look(box)
    look(box)
    assert arrived(box) == ["Subject new"]
    # Her choice of five minutes; one mailbox alone takes no more of Google's quota than that.
    assert 4 < state(box)["minutes"] <= 5


@modern
def test_the_replies_of_a_long_conversation_each_arrive_and_its_old_mails_do_not(box, gmail):
    for n in range(6):
        mail(gmail, f"c{n}", "talk", minutes=60 - n)
    mail(gmail, "ancient", "long", days=10)
    mail(gmail, "just", "edge", days=2, minutes=720)
    look(box)
    assert arrived(box) == []
    mail(gmail, "r1", "talk", minutes=1)
    mail(gmail, "r2", "talk")
    mail(gmail, "now", "long")
    mail(gmail, "back", "edge")
    look(box)
    assert sorted(arrived(box)) == ["Subject back", "Subject now", "Subject r1", "Subject r2"]
    # The search names five mails of a conversation: it is read whole only when its length is new.
    gmail.calls.clear()
    look(box)
    assert gmail.names() == ["search_threads"] and len(arrived(box)) == 4


@modern
def test_a_mail_she_saw_in_the_app_first_still_arrives_once_and_paging_back_tells_nothing(box, gmail):
    mail(gmail, "old", days=20)
    look(box)
    mail(gmail, "seen")
    rows = box.list()["messages"]
    assert [r["subject"] for r in rows] == ["Subject seen", "Subject old"]
    look(box)
    look(box)
    assert arrived(box) == ["Subject seen"]
    # What the looks noted is no list of the folder: a mail she saw before them still opens.
    assert [box.read(row)["subject"] for row in rows] == ["Subject seen", "Subject old"]


@modern
def test_two_workers_at_once_and_a_worker_killed_in_the_middle_tell_each_mail_once(box, gmail):
    look(box)
    mail(gmail, "new")
    gmail.fail = {"search_threads": "hold"}
    command = [str(native_worker.binary()), "worker", "--once", "mail:" + box.id]
    killed = subprocess.Popen(command, env=native_worker.environment(), stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
    assert gmail.reached.wait(30)
    killed.kill()
    killed.wait()
    gmail.go.set()
    assert arrived(box) == []
    gmail.reached.clear()
    gmail.go.clear()
    workers = [threading.Thread(target=native_worker.mail_sync, args=(box.id,)) for _ in range(2)]
    workers[0].start()
    assert gmail.reached.wait(30)
    workers[1].start()
    workers[1].join(5)
    gmail.go.set()
    for worker in workers:
        worker.join(30)
    gmail.fail = {}
    look(box)
    assert arrived(box) == ["Subject new"]


@modern
def test_a_pause_of_days_looks_further_back_and_what_is_too_far_is_named(box, gmail):
    mail(gmail, "old", days=1)
    look(box)

    def pause(days):
        with connection() as db:
            db.execute("UPDATE inbox_sync_folders SET checked_at=now()-make_interval(days=>%s) WHERE account_id=%s",
                       (days, box.id))
        gmail.calls.clear()

    pause(3)
    mail(gmail, "during", days=2, minutes=60)
    look(box)
    assert queries(gmail) == ["in:inbox newer_than:4d"] and arrived(box) == ["Subject during"]
    assert told(box.user) == []
    pause(40)
    mail(gmail, "late", days=29)
    look(box)
    assert queries(gmail) == ["in:inbox newer_than:30d"] and arrived(box) == ["Subject during", "Subject late"]
    assert told(box.user) == ["Nicht alle neuen Mails geprüft"]
    with connection() as db:
        assert db.execute("SELECT body FROM notifications WHERE user_id=%s",
                          (box.user["id"],)).fetchone()["body"].startswith("In „Gmail“ kam")


@modern
def test_a_mailbox_google_refused_from_the_first_look_on_comes_back_by_itself(box, gmail):
    """2026.12.13 and older sent the tool's name in a form Google refuses with 400: such a mailbox needs no new connection."""
    gmail.limited = 400
    look(box)
    look(box)
    assert state(box)["last_error"] and state(box)["minutes"] <= 60 and arrived(box) == []
    gmail.limited = False
    look(box)
    assert state(box)["last_error"] == "" and state(box)["minutes"] <= 5
    mail(gmail, "new")
    look(box)
    assert arrived(box) == ["Subject new"]


@modern
def test_too_much_for_google_waits_an_hour_and_says_nothing(box, gmail):
    look(box)
    mail(gmail, "new")
    gmail.limited = True
    look(box)
    assert read_check(box, "failed")["since"]
    assert 55 < state(box)["minutes"] <= 60 and told(box.user) == [] and arrived(box) == []
    gmail.limited = False
    look(box)
    assert "since" not in read_check(box, "ok")
    assert arrived(box) == ["Subject new"] and state(box)["minutes"] <= 5 and state(box)["last_error"] == ""


@modern
def test_two_mailboxes_of_one_client_share_the_quota(box, peer, gmail):
    second = service(box.owner, peer, title="Google two")
    box.post("/api/inbox/accounts/service", id=str(uuid4()), service_id=second["id"], title="Zwei",
             address="two@example.test").raise_for_status()
    look(box)
    assert 9 < state(box)["minutes"] <= 10


@modern
def test_an_ended_sign_in_is_told_once_and_new_mail_arrives_after_the_next(peer, gmail, rust_server):
    owner, user = account()
    connected, store = signed_in(owner, peer, user)
    box = Box(rust_server, owner, user, connected)
    assert box.created.status_code == 200, box.created.text
    read_check(box, "ok")
    value = store.read()
    value["expires_at"] = 4_000_000_000
    store.write(value)
    look(box)
    value["expires_at"] = 0
    store.write(value)
    peer["reject_refresh"] = True
    look(box)
    assert look(box) is False
    assert told(user) == ["Dein Postfach braucht eine neue Anmeldung"]
    mail(gmail, "meanwhile")
    peer["reject_refresh"] = False
    box.list()
    look(box)
    assert arrived(box) == ["Subject meanwhile"]


@modern
def test_the_notice_and_a_reply_that_is_waited_for(box, gmail):
    mail(gmail, "asked", "talk", days=1)
    prefer(box, notify_mail=True, mail_notice_mode="all")
    look(box)
    notices(box)
    row = box.list()["messages"][0]
    path = "/api/inbox/messages/" + row["reference_id"]
    box.owner.patch(path, json=dict(revision=row["reference_revision"], wait_for_reply=True)).raise_for_status()
    mail(gmail, "answer", "talk")
    look(box)
    notices(box)
    notices(box)
    assert told(box.user) == ["Neue Nachricht"]
    # Google names no Auto-Submitted: an absence note could not be told apart, so she takes the waiting away herself.
    assert box.read(row)["wait_for_reply"] is True
    with connection() as db:
        assert db.execute("SELECT body FROM notifications WHERE user_id=%s", (box.user["id"],)).fetchone()[
            "body"] == "Subject answer"


@modern
def test_a_reply_is_told_without_any_switch_and_the_date_that_stays_says_so(box, gmail):
    no_quiet(box.user)
    mail(gmail, "asked", "talk", days=1)
    look(box)
    row = box.list()["messages"][0]
    native_worker.step("dates")  # the first pass over the dates: what is set from now on is not old
    due = datetime.now(timezone.utc).isoformat()
    box.owner.patch("/api/inbox/messages/" + row["reference_id"], json=dict(
        revision=row["reference_revision"], wait_for_reply=True, followup_at=due)).raise_for_status()
    mail(gmail, "answer", "talk")
    look(box)
    assert told(box.user) == ["Eine Antwort ist eingetroffen"]
    now = box.read(row)
    assert now["wait_for_reply"] is True and now["followup_at"]
    native_worker.step("dates")
    with connection() as db:
        assert [r["body"] for r in db.execute("SELECT body FROM notifications WHERE user_id=%s ORDER BY created",
                                              (box.user["id"],))] == [
            "Subject answer", "Subject asked · Im Verlauf ist inzwischen neue Post."]


@modern
def test_her_own_mail_in_the_conversation_is_no_reply_and_no_new_post(box, gmail):
    no_quiet(box.user)
    mail(gmail, "asked", "talk", days=1)
    look(box)
    row = box.list()["messages"][0]
    native_worker.step("dates")
    due = datetime.now(timezone.utc).isoformat()
    box.owner.patch("/api/inbox/messages/" + row["reference_id"], json=dict(
        revision=row["reference_revision"], wait_for_reply=True, followup_at=due)).raise_for_status()
    mail(gmail, "mine", "talk", sender="me@example.test")
    look(box)
    assert arrived(box) == ["Subject mine"] and told(box.user) == []
    native_worker.step("dates")
    with connection() as db:
        assert [r["body"] for r in db.execute("SELECT body FROM notifications WHERE user_id=%s", (box.user["id"],))] == [
            "Subject asked"]


@modern
def test_a_routine_for_new_mail_starts_once(box, gmail, clock):
    mail(gmail, "old", days=1)
    row = ready(box.owner, prompt="Sieh nach.", trigger="mail.received")
    look(box)
    assert tick(clock, row) is None
    mail(gmail, "new")
    look(box)
    started = tick(clock, row)
    assert [item["konto"] for item in news(started)] == [box.id]
    end(started)
    look(box)
    assert tick(clock, row) is None


def tried_rule(box, *actions, sender=""):
    """A rule of this mailbox, tried on a mail that was there."""
    row = box.list()["messages"][0]
    source = dict(kind="message", text="", trigger=dict(kind="message", account_id=box.id, mailbox="INBOX",
                                                        sender=sender,
                                                        sample=dict(uid=row["uid"], validity=row["validity"])))
    item = box.owner.post("/api/inbox/rules",
                          json=dict(id=str(uuid4()), name="Watch", plan=plan(source, *actions))).json()
    try_out(box.owner, item)
    return item


def rule(box, gmail, *actions, sender=""):
    item = tried_rule(box, *actions, sender=sender)
    reply = enable(box.owner, item)
    assert reply.status_code == 200, reply.text
    return item


@modern
@pytest.mark.parametrize("status", [400, 403])
def test_only_the_person_sees_why_the_mailbox_refused_activation(box, gmail, status):
    from rust_tool_fixture import invoke, running
    from test_rust_mcp_watch import LIMIT, UNAVAILABLE
    mail(gmail, "old", days=1)
    look(box)
    item = tried_rule(box, node("notify"))
    gmail.limited, gmail.words = status, dict(error=dict(message=LIMIT))
    page = enable(box.owner, item)
    assert page.json()["detail"] == "Der Dienst hat abgelehnt: " + LIMIT, page.text
    args = dict(entry_id=item["id"], revision=item["revision"], trigger_revision=trigger(box, item)["revision"],
                enabled=True)
    with pytest.raises(HTTPException) as told:
        invoke(running(box.owner, box.user), "lumen_code_activation", args)
    assert told.value.detail == UNAVAILABLE
    assert not trigger(box, item)["enabled"]


def runs(box, item, times=6):
    now = datetime.now(timezone.utc)
    for i in range(times):
        due(item, now + timedelta(seconds=i))
        code_tick(now + timedelta(seconds=i))
    with connection(box.user["id"]) as db:
        return db.execute("SELECT * FROM code_block_runs WHERE entry_id=%s AND NOT testing ORDER BY created",
                          (item["id"],)).fetchall()


@modern
def test_a_rule_runs_once_for_each_new_mail_and_moves_it_at_google(box, gmail):
    mail(gmail, "old", days=1)
    look(box)
    target = folder(box.list(include_folders=True), "Work/Projects")
    item = rule(box, gmail, node("mail_action", {"action": "label", "label": "Finanzen"}),
                node("mail_action", {"action": "move", "folder": target}))
    gmail.calls.clear()
    assert runs(box, item, 2) == []
    mail(gmail, "new")
    look(box)
    done = runs(box, item)
    assert [r["state"] for r in done] == ["completed"], [v["error"] for r in done for v in r["value"]["steps"]]
    assert gmail.messages["new"]["labelIds"] == ["Label_7"] and gmail.messages["old"]["labelIds"] == ["INBOX"]
    assert gmail.names().count("update_message_labels") == 1
    with connection(box.user["id"]) as db:
        assert db.execute("SELECT metadata->'labels' AS labels FROM inbox_message_states WHERE account_id=%s AND "
                          "metadata->>'subject'='Subject new'", (box.id,)).fetchone()["labels"] == ["Finanzen"]


@modern
def test_a_rule_that_would_trash_says_that_only_she_can(box, gmail):
    mail(gmail, "old", days=1)
    look(box)
    trash = folder(box.list(include_folders=True), "Papierkorb")
    item = rule(box, gmail, node("mail_action", {"action": "move", "folder": trash}))
    mail(gmail, "new")
    look(box)
    done = runs(box, item)
    assert [r["state"] for r in done] == ["failed"]
    assert [v["error"] for v in done[0]["value"]["steps"] if v.get("error")] == [
        "Das geht nur in der Inbox: Google fragt dabei nach."]
    assert "trash_message" not in gmail.names() and gmail.messages["new"]["labelIds"] == ["INBOX"]


def trigger(box, item):
    return box.owner.get("/api/code-library/" + item["id"] + "/block-trigger").json()


def waits_an_hour(item):
    with connection() as db:
        return db.execute("SELECT next_run>now()+interval '50 minutes' AS later FROM code_block_triggers "
                          "WHERE entry_id=%s", (item["id"],)).fetchone()["later"]


@modern
def test_a_rule_outlives_google_saying_too_much_and_a_mail_deleted_meanwhile(box, gmail):
    mail(gmail, "old", days=1)
    look(box)
    item = rule(box, gmail, node("notify"))
    mail(gmail, "gone", minutes=2)
    look(box)
    # "Too much", and a Google that fails: neither is asked again at the next tick.
    for status in (429, 503):
        gmail.limited = status
        assert runs(box, item, 1) == [] and trigger(box, item)["enabled"] and waits_an_hour(item), status
        with connection() as db:
            db.execute("UPDATE code_block_triggers SET next_run=now() WHERE entry_id=%s", (item["id"],))
    gmail.limited = False
    # Google does not give the mail: nothing is skipped as long as no later one proves that Google answers.
    held = gmail.messages.pop("gone")
    gmail.calls.clear()
    assert runs(box, item, 1) == [] and trigger(box, item)["enabled"] and waits_an_hour(item)
    assert gmail.names() == ["get_message"], held["id"]
    mail(gmail, "kept")
    look(box)
    done = runs(box, item)
    assert [r["state"] for r in done] == ["completed"] and trigger(box, item)["enabled"]
    # The deleted one is behind it now.
    gmail.calls.clear()
    assert len(runs(box, item, 2)) == 1 and gmail.calls == []


@modern
def test_a_mailbox_being_read_delays_a_rule_only_until_the_next_tick(box, gmail):
    mail(gmail, "old", days=1)
    look(box)
    item = rule(box, gmail, node("notify"))
    mail(gmail, "new")
    look(box)
    gmail.calls.clear()
    with held("mail", box.id):
        assert runs(box, item, 1) == [] and gmail.calls == []
    # Lumen's own limit is not Google's "too much": no hour of waiting, and the rule stays on.
    assert trigger(box, item)["enabled"] and not waits_an_hour(item)
    assert [r["state"] for r in runs(box, item)] == ["completed"]


@modern
def test_a_mail_that_left_the_inbox_meanwhile_stops_no_rule(box, gmail):
    mail(gmail, "old", days=1)
    look(box)
    target = folder(box.list(include_folders=True), "Work/Projects")
    first = rule(box, gmail, node("mail_action", {"action": "move", "folder": target}))
    second = rule(box, gmail, node("notify"))
    # The second one asks only after the first has moved the mail.
    with connection() as db:
        db.execute("UPDATE code_block_triggers SET next_run=now()+interval '1 day' WHERE entry_id=%s", (second["id"],))
    mail(gmail, "moved")
    look(box)
    assert [r["state"] for r in runs(box, first)] == ["completed"]
    assert runs(box, second) == [] and trigger(box, second)["enabled"], trigger(box, second)
    # Archived at Google itself, which Lumen only learns by reading it.
    mail(gmail, "archived")
    look(box)
    gmail.relabel("archived", remove=["INBOX"])
    assert runs(box, second) == [] and trigger(box, second)["enabled"], trigger(box, second)


@modern
def test_a_wake_that_waits_for_an_answer_is_woken_once(box, gmail, clock):
    mail(gmail, "asked", "talk", days=1)
    look(box)
    turn = conversation(box.owner, box.user)
    made = wake(turn, on="mail.received", senders=["anna@example.test"], auftrag="Wenn Anna antwortet, sag Bescheid.")
    finish(turn["id"])
    base = datetime.now(timezone.utc)
    assert clock(base + timedelta(minutes=16)) == 0
    mail(gmail, "answer", "talk")
    look(box)
    assert clock(base + timedelta(minutes=32)) == 1
    finish(tasks_of(made["id"])[-1]["id"])
    look(box)
    assert clock(base + timedelta(minutes=48)) == 0


@modern
def test_a_rule_needs_the_inbox_and_the_automatic_look(box, gmail):
    mail(gmail, "old", days=1)
    mail(gmail, "mine", labels=("SENT",), days=1)
    listing = box.list(include_folders=True)

    def switched_on(mailbox):
        row = box.list(folder=mailbox)["messages"][0]
        source = dict(kind="message", text="", trigger=dict(kind="message", account_id=box.id, mailbox=mailbox,
                                                            sender="", sample=dict(uid=row["uid"],
                                                                                   validity=row["validity"])))
        item = box.owner.post("/api/inbox/rules", json=dict(id=str(uuid4()), name=mailbox,
                                                            plan=plan(source, node("notify")))).json()
        try_out(box.owner, item)
        return enable(box.owner, item)

    refused = switched_on(folder(listing, "Gesendet"))
    assert refused.status_code == 422 and "nur für den Posteingang" in refused.json()["detail"], refused.text
    prefer(box, poll_minutes=0)
    refused = switched_on("INBOX")
    assert refused.status_code == 422 and "Abruf ist aus" in refused.json()["detail"], refused.text
