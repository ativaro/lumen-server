"""Persisted native tool receipts and paired MCP share notification publication."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from paired_mcp import token_user

from rust_tool_fixture import drive_tools as drive_tools, running, receipt
import tool_dispatch as assistant_tools
import paired_mcp as mcp
from database import connection
from test_auth import account
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_rust_task_approvals import device

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")


def invoke(task, arguments, name="lumen_notification_send", call_id=None):
    return assistant_tools.invoke(task, name, arguments, call_id or receipt(task, name, arguments))


def test_native_publication_updates_one_task_card_and_retains_read_state_on_retry():
    assert assistant_tools.TOOLS["lumen_notification_send"]["native"]
    owner, user = account()
    task = running(owner, user)
    args = {"kind": "result", "title": "Requested summary", "body": "Native publication"}
    first = invoke(task, args)
    assert first["origin"] == {"kind": "task", "id": str(task["id"])}
    assert first["task_id"] == str(task["id"]) and first["eligible_mobile_devices"] == 0
    owner.post("/api/notifications/" + str(first["id"]), json={"revision": first["state_revision"], "read": True}).raise_for_status()
    repeated = invoke(task, args)
    assert repeated["id"] == first["id"] and repeated["read"]
    updated = invoke(task, {**args, "body": "Updated summary"})
    assert updated["id"] == first["id"] and not updated["read"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM notifications").fetchone()["n"] == 1


def test_a_run_nobody_watches_speaks_proactively_and_keeps_the_quiet_time():
    """`tasks.watched` decides, never the kind of run: she watches, the notice is hers at once; nobody does, it
    speaks on its own, so her choice for proactive notices holds and the quiet time is kept."""
    from datetime import datetime, timezone
    from accounts import no_quiet, quiet_time

    owner, user = account()
    args = {"kind": "result", "title": "Requested summary", "body": "Native publication"}

    def notice(watched):
        task = running(owner, user)
        with connection(user["id"]) as db:
            db.execute("UPDATE tasks SET watched=%s WHERE id=%s", (watched, task["id"]))
        sent = invoke(task, args)
        with connection(user["id"]) as db:
            return db.execute("SELECT proactive,visible_after>now() AS later FROM notifications WHERE id=%s", (sent["id"],)).fetchone()

    no_quiet(owner)
    assert notice(True) == dict(proactive=False, later=False) and notice(False) == dict(proactive=True, later=False)
    hour = datetime.now(timezone.utc).hour
    quiet_time(user, hour, (hour + 2) % 24, "UTC")
    assert notice(True) == dict(proactive=False, later=False) and notice(False) == dict(proactive=True, later=True)


def test_the_proactive_switch_sends_a_notice_without_a_choice_of_its_own_to_the_phone():
    owner, user = account()
    owner.put("/api/notifications/preferences", json={"revision": 0, "proactive_push": True}).raise_for_status()
    assert "suggestion" not in owner.get("/api/notifications/delivery").json()["modes"]
    task = running(owner, user)
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET watched=false WHERE id=%s", (task["id"],))
    sent = invoke(task, {"kind": "suggestion", "title": "Hinweis", "body": "Von allein"})
    with connection(user["id"]) as db:
        assert db.execute("SELECT push_pending FROM notifications WHERE id=%s", (sent["id"],)).fetchone()["push_pending"]


def test_native_mcp_send_is_owned_idempotent_and_needs_no_task_permission():
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Notification receiver", "capabilities": ["notifications"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        key = str(uuid4())
        first = mcp.lumen_notification_send("result", "Selected result", "One message", key)
        assert first["user_id"] == str(user["id"]) and first["task_id"] is None
        repeated = mcp.lumen_notification_send("result", "Selected result", "One message", key)
        assert repeated["id"] == first["id"]
        with pytest.raises(HTTPException) as invalid:
            mcp.lumen_notification_send("decision", "Not an approval", "No action", str(uuid4()))
        assert invalid.value.status_code == 422
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY[]::text[] WHERE id=%s", (device["id"],))
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_notification_send("result", "Denied", "Revoked", str(uuid4()))
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


def test_native_mcp_cannot_reference_another_accounts_task():
    owner, user = account()
    other, stranger = account()
    foreign = running(other, stranger)
    device = owner.post("/api/devices", json={"name": "Own messages", "capabilities": ["notifications", "tasks"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_notification_send("result", "No foreign task", "Denied", str(uuid4()), str(foreign["id"]))
        assert denied.value.status_code in (403, 404)
        with connection(user["id"]) as db:
            assert not db.execute("SELECT 1 FROM notifications").fetchone()
    finally:
        mcp.caller.reset(marker)


def test_native_send_rejects_shared_conversation_disclosure():
    from test_account_sync import share
    owner, user = account()
    _, other = account()
    project = share(user, other)
    task = running(owner, user, destination=project)
    with pytest.raises(HTTPException) as denied:
        invoke(task, {"kind": "result", "title": "Private inbox", "body": "Must not send"})
    # The run's own source check ends it before anything is sent to the shared conversation.
    assert denied.value.status_code in (403, 503)
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM notifications").fetchone()


def test_native_list_state_and_reminder_reuse_the_http_domain():
    from datetime import datetime, timedelta, timezone
    names = ("lumen_notifications_list", "lumen_notification_state", "lumen_notification_remind")
    assert all(assistant_tools.TOOLS[name]["native"] for name in names)
    owner, user = account()
    task = running(owner, user)
    message = invoke(task, {"kind": "result", "title": "Read me", "body": "One result"})
    listed = invoke(task, {}, names[0])
    assert listed["unread"] == 1 and listed["items"][0]["id"] == message["id"]
    args = {"identity": message["id"], "revision": message["state_revision"], "read": True}
    # The run has listed notices, which may hold what others wrote: the change of one waits for her permission too.
    assert invoke(task, args, names[1])["done"] is False
    other = running(owner, user)
    changed = invoke(other, args, names[1])
    assert changed["read"] and invoke(other, args, names[1])["state_revision"] == changed["state_revision"]
    due = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    args = {"title": "Future reminder", "due": due}
    # The run has listed notices, which may hold what others wrote: the reminder waits for her permission.
    assert invoke(task, args, names[2])["done"] is False
    task = running(owner, user)
    call_id = receipt(task, names[2], args)
    reminder = invoke(task, args, names[2], call_id)
    assert invoke(task, args, names[2], call_id)["id"] == reminder["id"]
    assert reminder["kind"] == "reminder" and reminder["snoozed_until"] is not None


def test_native_mcp_reads_notices_with_the_permission_and_changes_none():
    from datetime import datetime, timedelta, timezone
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Notifications only", "capabilities": ["notifications"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        key = str(uuid4())
        due = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        # Nobody watches this access: a reminder and a change of a notice are refused with the way out.
        mcp.unwatched(mcp.lumen_notification_remind, "Remember this", due, key)
        assert mcp.lumen_notifications_list()["items"] == []
        first = owner.post("/api/notifications/reminders", json={"title": "Remember this", "due": due, "idempotency_key": key}).json()
        listed = mcp.lumen_notifications_list()
        assert listed["items"][0]["id"] == first["id"] and listed["unread"] == 0
        mcp.unwatched(mcp.lumen_notification_state, first["id"], first["state_revision"], snoozed_until="now")
        again = mcp.lumen_notifications_list()
        assert again["items"][0]["snoozed_until"] == listed["items"][0]["snoozed_until"] and again["unread"] == 0
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY[]::text[] WHERE id=%s", (device["id"],))
        for action in [lambda: mcp.lumen_notifications_list(),
                       lambda: mcp.lumen_notification_state(first["id"], first["state_revision"], read=True),
                       lambda: mcp.lumen_notification_remind("Denied", due, str(uuid4()))]:
            with pytest.raises(HTTPException) as denied:
                action()
            assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


def test_native_tool_page_is_ascending_bounded_and_private():
    import notification_fixtures as notifications
    owner, user = account()
    _, other = account()
    with connection(user["id"]) as db:
        ids = [notifications.publish(db, user["id"], user["data_owner"], f"Message {i}") for i in range(105)]
    with connection(other["id"]) as db:
        notifications.publish(db, other["id"], other["data_owner"], "Foreign")
    task = running(owner, user)
    first = invoke(task, {}, "lumen_notifications_list")
    # Newest first: a fresh notice is on the first page; next continues with older ones.
    assert [v["id"] for v in first["items"]] == ids[::-1][:100]
    assert first["next"] == ids[5] and first["unread"] == 105
    second = invoke(task, {"after": first["next"]}, "lumen_notifications_list")
    assert [v["id"] for v in second["items"]] == ids[4::-1] and second["next"] is None
    import native_tool as rust_tools
    bad_call = receipt(task, "lumen_notifications_list", {"after": -1})
    with pytest.raises(HTTPException) as invalid:
        rust_tools._run("lumen_notifications_list", dict(task=str(task["id"]), call=str(bad_call), generation=task["generation"]))
    assert invalid.value.status_code == 422


def test_native_state_does_not_accept_an_empty_change_or_approve_a_decision():
    import notification_fixtures as notifications
    owner, user = account()
    task = running(owner, user)
    with connection(user["id"]) as db:
        notification = notifications.publish(db, user["id"], user["data_owner"], "Requires actual approval",
                                             kind="decision", task_id=task["id"], origin={"kind": "task", "id": str(task["id"])})
    for args in [{"identity": notification, "revision": 1},
                 {"identity": notification, "revision": 1, "read": None},
                 {"identity": notification, "revision": 1, "snoozed_until": "2035-01-01T12:00:00Z"}]:
        with pytest.raises(HTTPException) as invalid:
            invoke(task, args, "lumen_notification_state")
        assert invalid.value.status_code == 422
    with connection() as db:
        db.execute("UPDATE tasks SET state='waiting_approval' WHERE id=%s", (task["id"],))
    device = owner.post("/api/devices", json={"name": "Reader", "capabilities": ["notifications"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        # A decision is not settled through this access: nobody watches it, and the refusal comes before the tool looks at it.
        mcp.unwatched(mcp.lumen_notification_state, notification, 1, resolved=True)
        with connection(user["id"]) as db:
            assert db.execute("SELECT resolved FROM notifications WHERE id=%s", (notification,)).fetchone()["resolved"] is False
    finally:
        mcp.caller.reset(marker)


def saved_note(owner, task, title):
    args = dict(title=title, body="Kontrollwert " + title, collection="Privat")
    identity = receipt(task, "lumen_notes_create", args)
    result = invoke(task, args, "lumen_notes_create", identity)
    assert result["created"]
    assert owner.get("/api/documents/" + result["id"]).json()["body"] == args["body"]
    return str(identity)


def restart(task):
    import os
    from pathlib import Path
    from psycopg.types.json import Jsonb
    import native_worker

    folder = Path(os.environ["LUMEN_DATA"]) / "engines" / str(task["actor_id"]) / "account/runtime" / f"run-{task['id']}"
    folder.mkdir(parents=True)
    info = folder.stat()
    checkpoint = dict(generation=1, write=str(uuid4()), folder=f"{info.st_dev}:{info.st_ino}")
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='test',engine_trace=%s WHERE id=%s",
                   (Jsonb(dict(checkpoint=checkpoint, resume=dict(count=0))), task["id"]))
        db.execute("UPDATE outbox SET queued=true WHERE task_id=%s", (task["id"],))
    native_worker.recover_expired()
    with connection() as db:
        resumed = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' "
                             "WHERE id=%s AND state='queued' AND generation=2 RETURNING *", (task["id"],)).fetchone()
        assert resumed and resumed["engine_trace"]["resume"]["before_restart"]
    return resumed


def test_recovered_sender_does_not_bypass_repeat_decision():
    owner, user = account()
    task = running(owner, user)
    args = dict(kind="result", title="Zwischenstand", body="Erste Nachricht")
    first = invoke(task, args)
    resumed = restart(task)
    blocked = invoke(resumed, {**args, "body": "Andere Nachricht"})
    assert "Entscheidung" in blocked["error"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT id,body FROM notifications WHERE task_id=%s", (task["id"],)).fetchall() == [
            dict(id=first["id"], body=args["body"])]
        assert db.execute("SELECT count(*) AS n FROM assistant_tool_calls WHERE task_id=%s AND decision_state='pending'",
                          (task["id"],)).fetchone()["n"] == 1


def test_two_verified_results_survive_rewording_recovery_and_archive():
    owner, user = account()
    task = running(owner, user)
    first = saved_note(owner, task, "Ablage")
    args = dict(kind="result", title="Ablage", body="Erste Notiz erstellt.", evidence=[first], next_step="Bericht erstellen.")
    calls = invoke(task, {"view": "calls"}, "lumen_conversation_read")["items"]
    assert any(row["id"] == first and row["state"] == "completed" and row["task_id"] == str(task["id"]) for row in calls)
    one = invoke(task, args)
    assert "Bericht erstellen." in one["body"]
    owner.post("/api/notifications/" + str(one["id"]), json={"revision": one["state_revision"], "read": True, "archived": True}).raise_for_status()
    same = invoke(task, {**args, "body": "Ablage ist fertig."})
    assert same["id"] == one["id"] and same["read"] and same["archived"]
    assert same["body"] == one["body"]
    second = saved_note(owner, task, "Bericht")
    two = invoke(task, {**args, "evidence": [second], "title": "Bericht", "body": "Zweite Notiz erstellt.", "next_step": ""})
    assert two["id"] != one["id"]
    resumed = restart(task)
    assert first in resumed["engine_trace"]["resume"]["before_restart"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE task_id=%s", (task["id"],)).fetchone()["n"] == 2


def test_result_requires_the_current_tasks_completed_evidence():
    owner, user = account()
    other, stranger = account()
    task = running(owner, user)
    pending = str(receipt(task, "lumen_notes_create", {}))
    for evidence in (str(uuid4()), saved_note(other, running(other, stranger), "Fremd"),
                     saved_note(owner, running(owner, user), "Anderer Auftrag"), pending):
        with pytest.raises(HTTPException) as refused:
            invoke(task, dict(kind="result", title="Bericht", body="Fertig.", evidence=[evidence], next_step=""))
        assert "unbekanntes Feld" not in refused.value.detail
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE task_id=%s", (task["id"],)).fetchone()["n"] == 0


def test_a_refused_notice_names_the_field_and_says_what_holds():
    """Every refusal the schema lets through said only "Bitte prüfe deine Eingaben." (N12-2, N14-1d, N15-1): a model that
    sent a plausible call could not tell which field was wrong. Now each says the field and the rule, and the plain
    notice (kind, title, body) is what always goes through."""
    owner, user = account()
    task = running(owner, user)
    done, second = saved_note(owner, task, "Ablage"), saved_note(owner, task, "Bericht")
    invoke(task, {}, "lumen_notifications_list")
    calls = invoke(task, {"view": "calls"}, "lumen_conversation_read")["items"]
    read = next(row["id"] for row in calls if row["name"] == "lumen_notifications_list")
    plain = dict(kind="result", title="Ablage", body="Die Notiz ist angelegt.")
    both = dict(evidence=[done], next_step="")
    refusals = [
        ("next_step without evidence", dict(next_step="Weiter."), ("Feld „evidence“ fehlt", "kind, title und body")),
        ("evidence without next_step", dict(evidence=[done]), ("Feld „next_step“ fehlt", "kind, title und body")),
        ("blank next_step", dict(evidence=[done], next_step="  "), ("Feld „next_step“",)),
        ("another kind", dict(kind="question", **both), ("Feld „kind“", "result")),
        ("empty body", dict(body="", **both), ("Feld „body“",)),
        ("too long together", dict(body="a" * 2000, evidence=[done], next_step="Weiter."), ("Felder „body“ und „next_step“", "2000")),
        ("unknown receipt", dict(evidence=[str(uuid4())], next_step=""), ("Feld „evidence“", "dieses Laufs", "kind, title und body")),
        ("receipt of a read", dict(evidence=[read], next_step=""), ("Feld „evidence“", "keine bestätigte Änderung")),
        ("no receipt id at all", dict(evidence=["call_1"], next_step=""), ("Feld „evidence“", "UUID")),
    ]
    wrong = []
    for name, extra, said in refusals:
        with pytest.raises(HTTPException) as refused:
            invoke(task, {**plain, **extra})
        detail = refused.value.detail
        if refused.value.status_code != 422 or not all(part in detail for part in said):
            wrong.append((name, detail))
    assert not wrong, "".join(f"\n{name}: {detail}" for name, detail in wrong)
    # A receipt that another card of this run already reports under other receipts.
    assert invoke(task, {**plain, **both})["origin"]["id"] == str(task["id"])
    with pytest.raises(HTTPException) as twice:
        invoke(task, {**plain, "evidence": [done, second], "next_step": ""})
    assert "Feld „evidence“" in twice.value.detail and "schon eine Mitteilung" in twice.value.detail
    assert invoke(task, plain)["task_id"] == str(task["id"])
    # The rows of view=calls say which receipts this run made itself: the ones a notice may cite.
    calls = invoke(task, {"view": "calls"}, "lumen_conversation_read")["items"]
    assert {row["id"]: row["this_run"] for row in calls if row["id"] in (done, read, second)} == {done: True, read: True, second: True}


def test_outcome_series_is_atomic_and_needs_task_authority_after_archive(rust_server):
    owner, user = account()
    task = running(owner, user)
    from accounts import no_quiet
    no_quiet(owner)
    a, b, c = [saved_note(owner, task, name) for name in ("A", "B", "C")]
    args = dict(kind="result", title="Ergebniskarte", body="Prüfserie", next_step="Nachsehen.")
    one = invoke(task, {**args, "evidence": [a, b]})
    assert invoke(task, {**args, "evidence": [b, a]})["id"] == one["id"]
    for evidence in ([a, c], [c, c], []):
        with pytest.raises(HTTPException):
            invoke(task, {**args, "evidence": evidence})
    assert "evidence" not in one["origin"]
    url = "/api/notifications/" + str(one["id"])
    owner.post(url, json={"revision": one["state_revision"], "read": True, "archived": True}).raise_for_status()
    task_url = "/api/tasks/" + str(task["id"])
    outcomes = owner.get(task_url).raise_for_status().json()["outcomes"]
    assert outcomes == [dict(id=one["id"], title=args["title"], body=one["body"], final=False)]
    stranger, _ = account()
    assert stranger.get(task_url).status_code in (403, 404)
    assert stranger.get(url).status_code in (403, 404)
    _, restricted = device(owner, ["desktop", "notifications"])
    _, permitted = device(owner, ["desktop", "notifications", "tasks"])

    def notice(headers):
        rows = rust_server.get("/bridge/notifications", headers=headers).raise_for_status().json()["items"]
        return next(x for x in rows if x["id"] == one["id"])

    assert notice(permitted)["title"] == args["title"]
    assert not notice(restricted)["body"] and not notice(restricted)["title"]
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',conversation_deleted=true WHERE id=%s", (task["id"],))
    rows = rust_server.get("/bridge/notifications", headers=permitted).raise_for_status().json()["items"]
    assert all(x["id"] != one["id"] for x in rows)
    assert owner.get(url).status_code == 404


def test_a_started_part_is_not_a_result_but_a_confirmed_answer_is():
    owner, user = account()
    task = running(owner, user)
    order = dict(titel="Kontrollprüfung", auftrag="Prüfe die Summe anhand der zwei Kontrollwerte.")
    identity = receipt(task, "lumen_subtask", order)
    part = invoke(task, order, "lumen_subtask", identity)
    args = dict(kind="result", title="Prüfung", body="Summe bestätigt.", next_step="Bericht schreiben.", evidence=[str(identity)])
    with pytest.raises(HTTPException):
        invoke(task, args)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Summe 17' WHERE id=%s", (part["id"],))
    outcome = invoke(task, {**args, "body": "Summe von 17 bestätigt."})
    assert outcome["title"] == args["title"]


def test_publication_before_receipt_survives_process_loss_once(isolated_database):
    """Stop only this fixture's dispatcher between the two real commits. No receipt is rewritten."""
    import json
    import os
    import subprocess
    import time
    from accounts import no_quiet
    from database import database_url, origin
    from native_worker import binary

    owner, user = account()
    no_quiet(owner)
    task = running(owner, user)
    evidence = saved_note(owner, task, "Prüfung")
    args = dict(kind="result", title="Ablage", body="Gesichert.", evidence=[evidence], next_step="Auswerten.")
    call = uuid4()
    request = dict(task=str(task["id"]), generation=task["generation"], operation="execute",
                   name="lumen_notification_send", arguments=args, call=str(call))
    env = {**os.environ, "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"]), "LUMEN_ORIGIN": origin()}

    def wait_for(query, identity):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            row = barrier.execute(query, (identity,)).fetchone()
            if row:
                return row
            assert proc.poll() is None
            time.sleep(.02)
        pytest.fail("dispatcher failed to reach the transaction boundary")

    with connection() as db:
        # Holds only the closing of the receipt back: the change and its mark on the receipt are one commit.
        db.execute("CREATE FUNCTION hold_close() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                   "PERFORM pg_advisory_xact_lock(hashtextextended('hold-close',0)); RETURN NEW; END $$")
        db.execute("CREATE TRIGGER hold_close BEFORE UPDATE ON assistant_tool_calls FOR EACH ROW "
                   "WHEN (NEW.state<>'started') EXECUTE FUNCTION hold_close()")
    with connection() as barrier, connection() as receipt_lock:
        barrier.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-outcome:" + str(task["id"]),))
        proc = subprocess.Popen([str(binary()), "tool-dispatch"], stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        try:
            proc.stdin.write(json.dumps(request).encode())
            proc.stdin.close()
            wait_for("SELECT id FROM assistant_tool_calls WHERE id=%s AND state='started'", call)
            receipt_lock.execute("SELECT pg_advisory_xact_lock(hashtextextended('hold-close',0))")
            barrier.commit()
            stored = wait_for("SELECT id,state_revision FROM notifications WHERE task_id=%s", task["id"])
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
    resumed = restart(task)
    items = invoke(resumed, {}, "lumen_notifications_list")["items"]
    assert [x["id"] for x in items if x["task_id"] == str(task["id"])] == [stored["id"]]
    found = invoke(resumed, {**args, "body": "Abgelegt."})
    assert (found["id"], found["body"], found["state_revision"]) == (stored["id"], args["body"] + "\n" + args["next_step"], stored["state_revision"])
    with connection() as db:
        assert db.execute("SELECT state FROM assistant_tool_calls WHERE id=%s", (call,)).fetchone()["state"] == "started"
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE task_id=%s", (task["id"],)).fetchone()["n"] == 1


@pytest.mark.parametrize("mode,quiet", [("immediate", False), ("immediate", True), ("digest", False), ("inbox", False)])
def test_outcome_follows_delivery_settings_without_rescheduling(mode, quiet):
    from datetime import datetime, timezone
    owner, user = account()
    hour = datetime.now(timezone.utc).hour
    prefs = owner.get("/api/notifications/delivery").raise_for_status().json()
    prefs.update(modes={"result": mode}, timezone="UTC", quiet_from=hour, quiet_until=(hour + 2) % 24 if quiet else hour)
    owner.put("/api/notifications/delivery", json=prefs).raise_for_status()
    task = running(owner, user)
    evidence = saved_note(owner, task, "Beleg")
    args = dict(kind="result", title="Ergebnis", body="Erster Schritt erledigt.", next_step="Prüfen.", evidence=[evidence])
    record = invoke(task, args)
    assert record["delivery_mode"] == mode
    assert record["push_pending"] == (mode != "inbox")
    with connection(user["id"]) as db:
        later = db.execute("SELECT visible_after > now() AS later FROM notifications WHERE id=%s", (record["id"],)).fetchone()
        assert later["later"] == quiet
    replay = invoke(task, {**args, "title": "Anderer Titel"})
    for key in ("id", "title", "state_revision", "push_after", "visible_after", "push_pending"):
        assert record[key] == replay[key]


def test_outcomes_remain_with_their_turn_when_the_person_continues(rust_server):
    owner, user = account()
    task = running(owner, user)
    evidence = saved_note(owner, task, "Erste Ablage")
    one = invoke(task, dict(kind="result", title="Ablage", body="Notiz erstellt.", evidence=[evidence], next_step=""))
    owner.post("/api/notifications/" + str(one["id"]), json={"revision": one["state_revision"], "archived": True}).raise_for_status()
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET state='completed',result='Erledigt.' WHERE id=%s", (task["id"],))
    reply = owner.post("/api/tasks", json=dict(parent_id=str(task["id"]), prompt="Und jetzt?", idempotency_key=str(uuid4())))
    child = reply.raise_for_status().json()["id"]
    path = "/tasks/" + child + "/history"
    expected = [dict(id=one["id"], title="Ablage", body=one["body"], final=True)]
    turns = owner.get("/api" + path).raise_for_status().json()
    assert [row["id"] for row in turns] == [str(task["id"]), child]
    assert turns[0].get("outcomes") == expected and not turns[1].get("outcomes")
    other, _ = account()
    assert other.get("/api" + path).status_code in (403, 404)
    _, allowed = device(owner, ["desktop", "tasks"])
    _, denied = device(owner, ["desktop", "notifications"])
    assert rust_server.get("/bridge" + path, headers=allowed).raise_for_status().json()[0]["outcomes"] == expected
    assert rust_server.get("/bridge" + path, headers=denied).status_code in (403, 404)


def test_only_the_recorded_new_object_can_confirm_a_stored_result():
    """Fixture receipts, including an unrelated object's id, must never certify a file."""
    from psycopg.types.json import Jsonb
    owner, user = account()
    task = running(owner, user)
    other, stranger = account()

    def recorded(job, name, fields):
        key = receipt(job, name, {})
        with connection() as db:
            db.execute("UPDATE assistant_tool_calls SET state='completed',finished=now(),result=%s WHERE id=%s",
                       (Jsonb(fields(str(key))), key))
        return str(key)

    stored = "lumen_files_transfer"
    def created(key):
        return {"file_id": key, "place": "drive"}

    first = recorded(task, stored, created)
    for invalid in [
        recorded(task, stored, lambda key: {"place":"computer", "path":"buch.csv"}),
        recorded(task, stored, lambda key: {"file_id":"bad", "id":key}),
        recorded(task, stored, lambda key: {"file_id":first}),
        recorded(task, stored, lambda key: {"id":key}),
        recorded(task, stored, lambda key: {"file_id":key, "uncertain":True}),
        recorded(task, "lumen_computer_run", lambda key: {"exit_code":0, "file_id":key}),
        recorded(running(owner, user), stored, created),
        recorded(running(other, stranger), stored, created),
    ]:
        with pytest.raises(HTTPException):
            invoke(task, dict(kind="result", title="Ablage", body="Fertig.", evidence=[invalid], next_step=""))
    with connection() as db:
        assert not db.execute("SELECT 1 FROM notifications WHERE task_id=%s", (task["id"],)).fetchone()
    notice = invoke(task, dict(kind="result", title="Ablage", body="Fertig.", evidence=[first], next_step=""))
    assert notice["task_id"] == str(task["id"])
