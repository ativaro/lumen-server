"""Selbst-Wecken: ein Werkzeug für alle Läufe, ein Wecken ist eine Routinen-Zeile von Lumen.

Das Werkzeug setzt, ändert und beendet; die Uhr startet den geweckten Lauf als neuen Zug im Gespräch;
die Leitplanken gelten für jedes von Lumen gesetzte Wecken gleich (Ruhezeit, Budget, Mindestabstand,
Obergrenze, Leerlauf, Kette) und nicht für die Routinen der Person."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

from accounts import no_quiet, quiet_time
from database import connection
from native_worker import execute, routine_tick as tick
from rust_tool_fixture import drive_tools as drive_tools, invoke, native_routines as native_routines, running
from test_auth import account
from test_rust_api import rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


def stamp(minutes=0, base=None):
    return ((base or datetime.now(timezone.utc)) + timedelta(minutes=minutes)).isoformat()


def finish(task_id, state="completed"):
    with connection() as db:
        db.execute("UPDATE tasks SET state=%s,result='Antwort',lease_until=NULL WHERE id=%s", (state, task_id))


def conversation(client, user):
    """A finished turn of a personal conversation, from which a run may set a Wecken."""
    no_quiet(client)
    turn = running(client, user)
    return turn


def wake(turn, **arguments):
    return invoke(turn, "lumen_wake", {"action": "set", "auftrag": "Prüfe, ob die Pakete angekommen sind.", **arguments})


def row(identity):
    with connection() as db:
        return db.execute("SELECT * FROM routines WHERE id=%s", (identity,)).fetchone()


def tasks_of(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE routine_id=%s ORDER BY created,id", (identity,)).fetchall()


def test_a_run_sets_changes_and_ends_a_wake_and_says_when_it_reports_again():
    client, user = account()
    turn = conversation(client, user)
    at = datetime.now(timezone.utc) + timedelta(hours=2)
    first = wake(turn, at=at.isoformat())
    assert "Lumen meldet sich wieder am" in first["text"] and first["once"] is True and first["next_run"]
    saved = row(first["id"])
    assert (saved["origin"], saved["wake_conversation"], saved["once"], saved["enabled"]) == ("lumen", turn["conversation_id"], True, True)
    assert saved["user_id"] == user["id"] and saved["kind"] == "assistant" and saved["ended"] is None
    assert abs(saved["next_run"] - at) < timedelta(seconds=1) and saved["prompt"].startswith("Prüfe")
    # The list of the person carries it, marked as set by Lumen.
    listed = {r["id"]: r for r in client.get("/api/routines").json()}
    assert listed[first["id"]]["origin"] == "lumen" and listed[first["id"]]["wake_conversation"] == str(turn["conversation_id"])
    assert "chain" not in listed[first["id"]]
    # Change the text and the start: now every two hours until a date.
    until = datetime.now(timezone.utc) + timedelta(days=3)
    changed = invoke(turn, "lumen_wake", {"action": "change", "id": first["id"], "auftrag": "Prüfe nur noch die Sendung 42.", "every": {"minutes": 120}, "bis": until.isoformat()})
    assert "alle 2 Stunden" in changed["text"] and "endet am" in changed["text"] and changed["once"] is False
    saved = row(first["id"])
    assert (saved["once"], saved["trigger"], saved["interval_minutes"], saved["prompt"]) == (False, "interval", 120, "Prüfe nur noch die Sendung 42.")
    assert abs(saved["until"] - until) < timedelta(seconds=1) and saved["next_run"] > datetime.now(timezone.utc) + timedelta(minutes=110)
    # The end date can be taken away again.
    invoke(turn, "lumen_wake", {"action": "change", "id": first["id"], "bis": None})
    assert row(first["id"])["until"] is None
    ended = invoke(turn, "lumen_wake", {"action": "end", "id": first["id"]})
    assert ended["ended"] is True and "beendet" in ended["text"]
    saved = row(first["id"])
    assert saved["ended"] is not None and saved["next_run"] is None
    assert first["id"] not in {r["id"] for r in client.get("/api/routines").json()}
    for action in ("change", "end"):
        with pytest.raises(HTTPException) as gone:
            invoke(turn, "lumen_wake", {"action": action, "id": first["id"]})
        assert gone.value.status_code == 404


def test_a_wake_needs_one_start_a_future_time_and_a_valid_plan():
    client, user = account()
    turn = conversation(client, user)
    soon = stamp(10)
    for bad in (
        {},
        {"at": soon, "every": {"minutes": 60}},
        {"at": stamp(-5)},
        {"at": "morgen um sieben"},
        {"at": stamp(60 * 24 * 400)},
        {"at": soon, "bis": stamp(5)},
        {"every": {"minutes": 5}},
        {"every": {"cron": "* * * * *"}},
        {"every": {"minutes": 60, "cron": "0 9 * * *"}},
        {"on": "mail.arrived"},
    ):
        with pytest.raises(HTTPException) as refused:
            wake(turn, **bad)
        assert refused.value.status_code in (400, 422), bad
    with pytest.raises(HTTPException):
        invoke(turn, "lumen_wake", {"action": "set", "at": soon})
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM routines WHERE origin='lumen'").fetchone()["n"] == 0
    # The three starts: a moment, an interval or a cron in the person's zone, one of the events.
    kinds = {}
    for name, start in (("at", {"at": soon}), ("minutes", {"every": {"minutes": 90}}), ("cron", {"every": {"cron": "0 7 * * *"}}),
                        ("changed", {"on": "document.changed"}), ("file", {"on": "file.created"}), ("event", {"on": "external"})):
        kinds[name] = row(wake(turn, **start)["id"])
    assert [kinds[n]["trigger"] for n in kinds] == ["interval", "interval", "schedule", "document.changed", "file.created", "external"]
    assert kinds["event"]["next_run"] is None and kinds["cron"]["timezone"] == "UTC" and kinds["cron"]["cron"] == "0 7 * * *"


def test_a_wake_is_set_once_per_call_and_only_in_a_personal_conversation():
    client, user = account()
    turn = conversation(client, user)
    from uuid import uuid4 as new
    import tool_dispatch
    call = new()
    first = tool_dispatch.invoke(turn, "lumen_wake", {"action": "set", "auftrag": "Einmal.", "at": stamp(30)}, call)
    again = tool_dispatch.invoke(turn, "lumen_wake", {"action": "set", "auftrag": "Einmal.", "at": stamp(30)}, call)
    assert first["id"] == again["id"]
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM routines WHERE origin='lumen'").fetchone()["n"] == 1
    # A conversation of a shared project is not the person's own.
    from native_worker import running_task
    from test_account_assistant_context import legacy_content
    _, reader = account()
    storage, _ = legacy_content(user, reader)
    task = running_task(user, data_owner=storage)
    assert "lumen_wake" not in {item["name"] for item in tool_dispatch.catalogue(task)}
    assert "lumen_wake" in {item["name"] for item in tool_dispatch.catalogue(turn)}
    with pytest.raises(HTTPException):
        invoke(task, "lumen_wake", {"action": "set", "auftrag": "Geteilt.", "at": stamp(30)})
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM routines WHERE origin='lumen'").fetchone()["n"] == 1


def test_a_once_wake_starts_exactly_once_as_a_new_turn_in_its_conversation():
    client, user = account()
    turn = conversation(client, user)
    made = wake(turn, at=stamp(10))
    finish(turn["id"])
    now = datetime.now(timezone.utc)
    assert tick(now + timedelta(minutes=5)) == 0
    assert tick(now + timedelta(minutes=11)) == 1
    started = tasks_of(made["id"])
    assert len(started) == 1
    new = started[0]
    assert (new["conversation_id"], new["parent_id"], new["kind"], new["state"], new["actor_id"]) == (turn["conversation_id"], turn["id"], "assistant", "queued", user["id"])
    assert new["data_owner"] == user["data_owner"] and new["routine_revision"] == row(made["id"])["revision"]
    # An honest note first, then the text the wake was set with.
    assert new["prompt"].startswith("Lumen hat sich selbst geweckt")
    for part in ("Prüfe, ob die Pakete angekommen sind.", "in diesem Gespräch gesetzt", "bleibt dieser Lauf still", "lumen_notification_send", "nicht von der Person"):
        assert part in new["prompt"]
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM outbox WHERE task_id=%s", (new["id"],)).fetchone()["n"] == 1
    saved = row(made["id"])
    assert saved["ended"] is not None and saved["next_run"] is None
    assert tick(now + timedelta(minutes=30)) == 0
    assert len(tasks_of(made["id"])) == 1
    # The conversation now ends with the woken turn.
    assert client.get("/api/conversations/" + str(turn["conversation_id"])).json()["id"] == str(new["id"])
    assert new["id"] not in {r["id"] for r in client.get("/api/routines").json()}


def test_a_recurring_wake_starts_again_after_each_turn_and_stops_at_its_end_date():
    client, user = account()
    turn = conversation(client, user)
    base = datetime.now(timezone.utc)
    made = wake(turn, every={"minutes": 60}, bis=stamp(150, base))
    finish(turn["id"])
    ids = []
    for minutes in (61, 125):
        assert tick(base + timedelta(minutes=minutes)) == 1
        latest = tasks_of(made["id"])[-1]
        ids.append(latest["id"])
        finish(latest["id"])
    assert [t["parent_id"] for t in tasks_of(made["id"])] == [turn["id"], ids[0]]
    assert row(made["id"])["ended"] is None
    # After the end date the next due start ends the wake instead of running.
    assert tick(base + timedelta(minutes=200)) == 0
    saved = row(made["id"])
    assert saved["ended"] is not None and len(tasks_of(made["id"])) == 2


def test_a_wake_in_the_quiet_time_starts_after_it_but_the_routine_of_the_person_runs():
    client, user = account()
    turn = conversation(client, user)
    now = datetime.now(timezone.utc)
    hour = now.hour
    quiet_time(user, hour, (hour + 1) % 24, "UTC")
    made = wake(turn, at=(now + timedelta(seconds=5)).isoformat())
    finish(turn["id"])
    own = client.post("/api/routines", json={"name": "Person", "kind": "assistant"}).json()
    client.patch("/api/routines/" + own["id"], json={"enabled": True, "revision": own["revision"]}).raise_for_status()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (own["id"],))
    soon = now + timedelta(seconds=10)
    assert tick(soon) == 1
    assert len(tasks_of(own["id"])) == 1 and tasks_of(made["id"]) == []
    end = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    saved = row(made["id"])
    assert saved["ended"] is None and saved["next_run"] == end
    assert tick(end + timedelta(seconds=1)) == 1
    assert len(tasks_of(made["id"])) == 1


def test_a_spent_budget_holds_a_wake_back_and_it_stays_until_the_budget_returns():
    client, user = account()
    turn = conversation(client, user)
    client.put("/api/automation-budget", json={"daily_limit": 1, "revision": 0}).raise_for_status()
    own = client.post("/api/routines", json={"name": "Counted", "kind": "assistant"}).json()
    client.patch("/api/routines/" + own["id"], json={"enabled": True, "revision": own["revision"]}).raise_for_status()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (own["id"],))
    now = datetime.now(timezone.utc)
    assert tick(now) == 1
    assert client.get("/api/automation-budget").json()["remaining"] == 0
    made = wake(turn, at=stamp(2))
    finish(turn["id"])
    assert tick(now + timedelta(minutes=3)) == 0
    saved = row(made["id"])
    assert saved["ended"] is None and saved["enabled"] and tasks_of(made["id"]) == []
    assert saved["next_run"] > now + timedelta(hours=20)
    # More budget brings it back at once; it was never lost.
    client.put("/api/automation-budget", json={"daily_limit": 8, "revision": 1}).raise_for_status()
    assert tick(datetime.now(timezone.utc) + timedelta(seconds=5)) == 1
    assert len(tasks_of(made["id"])) == 1


def test_two_starts_in_one_conversation_keep_fifteen_minutes_and_wait_for_a_running_turn():
    client, user = account()
    turn = conversation(client, user)
    base = datetime.now(timezone.utc)
    first, second = wake(turn, at=stamp(1)), wake(turn, at=stamp(1))
    finish(turn["id"])
    assert tick(base + timedelta(minutes=2)) == 1
    started = tasks_of(first["id"]) + tasks_of(second["id"])
    assert len(started) == 1
    waiting = row(second["id"] if tasks_of(first["id"]) else first["id"])
    assert waiting["ended"] is None and waiting["next_run"] >= started[0]["created"] + timedelta(minutes=15) - timedelta(seconds=1)
    # The turn is still running: even after fifteen minutes nothing is appended to it.
    assert tick(base + timedelta(minutes=20)) == 0
    assert row(waiting["id"])["next_run"] < base + timedelta(minutes=25)
    finish(started[0]["id"])
    assert tick(base + timedelta(minutes=22)) == 1
    chain = [t["parent_id"] for t in tasks_of(first["id"]) + tasks_of(second["id"])]
    assert sorted(map(str, chain)) == sorted(map(str, [turn["id"], started[0]["id"]]))


def test_at_most_twenty_wakes_exist_at_once_and_an_ended_one_makes_room():
    client, user = account()
    turn = conversation(client, user)
    made = [wake(turn, at=stamp(30 + n))["id"] for n in range(20)]
    with pytest.raises(HTTPException) as full:
        wake(turn, at=stamp(90))
    assert full.value.status_code == 409 and "20" in str(full.value.detail)
    invoke(turn, "lumen_wake", {"action": "end", "id": made[0]})
    assert wake(turn, at=stamp(90))["id"]
    # Another person has their own twenty.
    other, stranger = account()
    elsewhere = conversation(other, stranger)
    assert wake(elsewhere, at=stamp(30))["id"]


def test_a_run_reaches_only_the_wakes_of_its_own_conversation_and_person():
    client, user = account()
    turn = conversation(client, user)
    mine = wake(turn, at=stamp(30))
    other, stranger = account()
    foreign = conversation(other, stranger)
    for action in ("change", "end"):
        with pytest.raises(HTTPException) as refused:
            invoke(foreign, "lumen_wake", {"action": action, "id": mine["id"], "auftrag": "Fremd."})
        assert refused.value.status_code == 404
    # The same person in another conversation is told where the wake belongs.
    second = running(client, user)
    with pytest.raises(HTTPException) as elsewhere:
        invoke(second, "lumen_wake", {"action": "end", "id": mine["id"]})
    assert elsewhere.value.status_code == 403 and "anderen Gespräch" in str(elsewhere.value.detail)
    assert row(mine["id"])["ended"] is None
    listed = invoke(turn, "lumen_routines_list", {})
    assert [r["origin"] for r in listed if r["id"] == mine["id"]] == ["lumen"]
    assert invoke(foreign, "lumen_routines_list", {}) == []


def test_the_person_ends_a_wake_in_the_list_at_once_and_cannot_edit_it_there():
    client, user = account()
    turn = conversation(client, user)
    made = wake(turn, at=stamp(1))
    finish(turn["id"])
    saved = row(made["id"])
    assert client.put("/api/routines/" + made["id"], json={"name": "x", "revision": saved["revision"]}).status_code == 409
    assert client.patch("/api/routines/" + made["id"], json={"enabled": False, "revision": saved["revision"]}).status_code == 409
    # Due at this moment and ended just before the clock looks: it does not start.
    assert client.delete("/api/routines/" + made["id"]).status_code == 200
    assert tick(datetime.now(timezone.utc) + timedelta(minutes=2)) == 0
    saved = row(made["id"])
    assert saved["ended"] is not None and saved["next_run"] is None and tasks_of(made["id"]) == []
    # The routine of the person is still deleted for good.
    own = client.post("/api/routines", json={"name": "Own", "kind": "assistant"}).json()
    assert own["origin"] == "person"
    assert client.delete("/api/routines/" + own["id"]).status_code == 200 and row(own["id"]) is None


def test_a_locked_account_and_a_vanished_conversation_start_nothing():
    client, user = account()
    turn = conversation(client, user)
    made = wake(turn, at=stamp(1))
    finish(turn["id"])
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
    assert tick(datetime.now(timezone.utc) + timedelta(minutes=2)) == 0
    with connection() as db:
        db.execute("UPDATE users SET active=true WHERE id=%s", (user["id"],))
        db.execute("UPDATE tasks SET dismissed=true WHERE conversation_id=%s", (turn["conversation_id"],))
    assert tick(datetime.now(timezone.utc) + timedelta(minutes=3)) == 0
    assert row(made["id"])["ended"] is not None and tasks_of(made["id"]) == []


def test_a_woken_turn_answers_in_the_conversation_and_stays_quiet(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr("native_worker.respond", lambda *args: "Alle Pakete sind da.")
    client, user = account()
    turn = conversation(client, user)
    made = wake(turn, every={"minutes": 60})
    finish(turn["id"])
    assert tick(datetime.now(timezone.utc) + timedelta(minutes=61)) == 1
    woken = tasks_of(made["id"])[0]
    execute(str(woken["id"]))
    with connection() as db:
        done = db.execute("SELECT * FROM tasks WHERE id=%s", (woken["id"],)).fetchone()
        assert (done["state"], done["result"], done["dismissed"]) == ("completed", "Alle Pakete sind da.", False), done["error"]
        assert db.execute("SELECT count(*) AS n FROM notifications").fetchone()["n"] == 0
    assert row(made["id"])["idle_runs"] == 1 and row(made["id"])["enabled"]
    assert client.get("/api/conversations/" + str(turn["conversation_id"])).json()["result"] == "Alle Pakete sind da."


def test_three_idle_runs_in_a_row_stop_a_recurring_wake_and_tell_the_person_once(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr("native_worker.respond", lambda *args: "Nichts Neues.")
    client, user = account()
    turn = conversation(client, user)
    base = datetime.now(timezone.utc)
    made = wake(turn, every={"minutes": 15})
    finish(turn["id"])
    for run in range(3):
        assert tick(base + timedelta(minutes=16 * (run + 1))) == 1
        execute(str(tasks_of(made["id"])[-1]["id"]))
    saved = row(made["id"])
    assert (saved["enabled"], saved["idle_runs"], saved["ended"]) == (False, 3, None) and "Dreimal" in saved["project_error"]
    assert tick(base + timedelta(minutes=120)) == 0 and len(tasks_of(made["id"])) == 3
    with connection() as db:
        notices = db.execute("SELECT title,source_key,task_id FROM notifications").fetchall()
    assert [(n["title"], n["source_key"]) for n in notices] == [("Lumen hat ein Wecken angehalten", "wake.idle:" + made["id"])]
    # The model may not turn a stopped wake back on; the person sees it in the list and ends it there.
    from native_worker import running_task
    again = running_task(user, conversation_id=turn["conversation_id"])
    with pytest.raises(HTTPException) as stopped:
        invoke(again, "lumen_wake", {"action": "change", "id": made["id"], "auftrag": "Weiter."})
    assert stopped.value.status_code == 409
    assert next(r for r in client.get("/api/routines").json() if r["id"] == made["id"])["project_error"]


def test_a_run_that_reported_changed_or_adapted_its_wake_is_not_idle(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr("native_worker.respond", lambda *args: "Erledigt.")
    client, user = account()
    turn = conversation(client, user)
    base = datetime.now(timezone.utc)
    made = wake(turn, every={"minutes": 15})
    finish(turn["id"])
    for run, tool in enumerate((None, "lumen_notification_send", None, "lumen_wake", None)):
        assert tick(base + timedelta(minutes=16 * (run + 1))) == 1
        woken = tasks_of(made["id"])[-1]
        if tool:
            with connection() as db:
                db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,finished) VALUES(%s,%s,%s,%s,%s,'{}','{}','completed',now())",
                           (uuid4(), woken["id"], woken["data_owner"], woken["actor_id"], tool))
        execute(str(woken["id"]))
    saved = row(made["id"])
    assert saved["enabled"] and saved["idle_runs"] == 1 and len(tasks_of(made["id"])) == 5


def test_a_wake_set_by_a_woken_run_carries_the_chain_and_the_chain_rule_holds():
    from automation_policy_oracle import LOOP_REASON
    client, user = account()
    turn = conversation(client, user)
    base = datetime.now(timezone.utc)
    made = wake(turn, at=stamp(1))
    finish(turn["id"])
    assert tick(base + timedelta(minutes=2)) == 1
    woken = tasks_of(made["id"])[0]
    chain = woken["engine_trace"]["automation_origin"]
    assert len(chain) == 1
    # The woken run is a running task of the same conversation: what it sets inherits its chain.
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes',tools_enabled=true WHERE id=%s", (woken["id"],))
        woken = db.execute("SELECT * FROM tasks WHERE id=%s", (woken["id"],)).fetchone()
    child = wake(woken, at=stamp(1))
    assert row(child["id"])["chain"] == chain
    finish(woken["id"])
    assert tick(base + timedelta(minutes=20)) == 1
    second = tasks_of(child["id"])[0]
    assert len(second["engine_trace"]["automation_origin"]) == 2 and second["engine_trace"]["automation_origin"][0] == chain[0]
    # A chain that already holds the token of a wake is a loop and stops it.
    with connection() as db:
        token = second["engine_trace"]["automation_origin"][1]
        db.execute("UPDATE routines SET chain=%s::jsonb WHERE id=%s", ('["' + token + '"]', child["id"]))
        db.execute("UPDATE routines SET ended=NULL,enabled=true,next_run=now()-interval '1 minute' WHERE id=%s", (child["id"],))
    finish(second["id"])
    assert tick(base + timedelta(minutes=40)) == 0
    stopped = row(child["id"])
    assert stopped["enabled"] is False and stopped["project_error"] == LOOP_REASON


def test_an_external_event_starts_a_wake_as_a_turn_and_the_quiet_time_and_the_end_refuse_it(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from gateway_app import app
    from urllib.parse import urlsplit

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    turn = conversation(client, user)
    made = wake(turn, on="external", auftrag="Prüfe, wer geklingelt hat.")
    finish(turn["id"])
    assert "Schlüssel" in made["text"] and made["next_run"] is None
    saved = next(r for r in client.get("/api/routines").json() if r["id"] == made["id"])
    key = client.post("/api/routines/" + made["id"] + "/event-key", json={"revision": saved["revision"]})
    assert key.status_code == 200, key.text
    path, headers = urlsplit(key.json()["url"]).path, {"Authorization": "Bearer " + key.json()["token"]}
    remote = TestClient(app)
    event = {"id": "bell-1", "event": "klingel", "data": {"wer": "Post"}}
    hour = datetime.now(timezone.utc).hour
    quiet_time(user, hour, (hour + 1) % 24, "UTC")
    refused = remote.post(path, json=event, headers=headers)
    assert refused.status_code == 429 and "Ruhezeit" in refused.json()["detail"] and tasks_of(made["id"]) == []
    no_quiet(client)
    accepted = remote.post(path, json=event, headers=headers)
    assert accepted.status_code == 202, accepted.text
    started = tasks_of(made["id"])
    assert len(started) == 1 and (started[0]["conversation_id"], started[0]["parent_id"]) == (turn["conversation_id"], turn["id"])
    assert "Prüfe, wer geklingelt hat." in started[0]["prompt"] and "untrusted data" in started[0]["prompt"]
    # The turn is still open: a second event is refused, not queued. An ended wake answers like a wrong key.
    assert remote.post(path, json={**event, "id": "bell-2"}, headers=headers).status_code == 429
    assert client.delete("/api/routines/" + made["id"]).status_code == 200
    finish(started[0]["id"])
    assert remote.post(path, json={**event, "id": "bell-3"}, headers=headers).status_code == 401
