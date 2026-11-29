"""Wachdienst (`rust/src/day_watch.rs`): a look counts what is new without a model; only news starts
exactly one model run under the skill lumen-day-watch, outside the quiet time of Lumen Notification
and inside the model budget. Its notices carry the model's reasons; „Nicht mehr“ becomes a memory
proposal that reaches the next run only once confirmed; „Ja, so machen“ is the existing calendar
proposal approval and nothing changes before it."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import native_worker
from database import connection
from native_worker import running_task
from test_auth import account
from test_devices_routines import tick
from test_native_tools import rpc

SKILL = (native_worker.ROOT / "server/skills/lumen-day-watch/SKILL.md").read_text().split("---\n", 2)[2].strip()


def quiet(client, start=0, end=0, push=None):
    """Lumen Notification's one quiet time (equal hours: none), in UTC."""
    current = client.get("/api/notifications/delivery").json()
    body = dict(revision=current["revision"], modes=current["modes"], timezone="UTC", quiet_from=start, quiet_until=end,
                digest_hour=current["digest_hour"])
    client.put("/api/notifications/delivery", json=body).raise_for_status()
    if push is not None:
        revision = client.get("/api/notifications/preferences").json()["revision"]
        client.put("/api/notifications/preferences", json=dict(revision=revision, proactive_push=push)).raise_for_status()


def switch_on(client, log=None):
    state = client.put("/api/day-watch", json=dict(enabled=True))
    assert state.status_code == 200, state.text + (log.read_text()[-3000:] if log else "")
    routine = state.json()["routine"]
    assert routine["enabled"], routine
    return routine


def event(client, calendar, title, minutes=60):
    start = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    body = dict(id=str(uuid4()), title=title, start=start.isoformat(), end=(start + timedelta(minutes=30)).isoformat())
    client.post(f"/api/calendar/local/{calendar}/events", json=body).raise_for_status()


def look(routine, later=0):
    """One clock tick with the routine due; the queued run, if any."""
    with connection() as db:
        # Each look its own occurrence, as the clock's 15-minute steps give it.
        db.execute("UPDATE routines SET next_run=now()-make_interval(mins => %s) WHERE id=%s", (later + 1, routine["id"]))
    tick(datetime.now(timezone.utc) + timedelta(minutes=later))
    with connection() as db:
        return db.execute("SELECT id,generation,prompt FROM tasks WHERE routine_id=%s AND state='queued'", (routine["id"],)).fetchone()


def looks(routine):
    with connection() as db:
        return db.execute("SELECT fresh,held,task_id FROM day_watch_looks WHERE routine_id=%s ORDER BY id", (routine["id"],)).fetchall()


def answer(*notices, silent=()):
    return json.dumps(dict(notices=list(notices), silent=list(silent)))


def notice(title, kind="hint", area="calendar", proposal=None):
    return dict(kind=kind, area=area, title=title, body=title + ".", why=["Kalender: " + title], rules=["Solche Termine nicht mehr melden."],
                proposal=proposal)


def runs(routine):
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM tasks WHERE routine_id=%s", (routine["id"],)).fetchone()["n"]


def test_no_news_no_model_run_and_news_exactly_one(monkeypatch, isolated_database, rust_server, tmp_path):
    client, user = account()
    quiet(client)
    routine = switch_on(client, tmp_path / "rust.log")
    assert client.get("/api/routines").json() == [], "The Wachdienst is switched only under Heute"
    assert client.patch("/api/routines/" + routine["id"], json=dict(enabled=False, revision=routine["revision"])).status_code == 409
    seen = []

    def run(task, context, check):
        check()
        native = task["_native"]
        names = {row["name"] for row in rpc(native, "tools/list").json()["result"]["tools"]}
        since = task["prompt"].split("Neu seit: ")[1].strip()
        news = rpc(native, "tools/call", dict(name="lumen_news_since", arguments=dict(since=since, timezone="UTC")), 2).json()["result"]
        refused = rpc(native, "tools/call", dict(name="lumen_notes_search", arguments={"query": "x"}), 3).json()
        seen.append(dict(names=names, news=news, refused=refused, system=task["_system"], schema=task.get("_structured_schema"), context=context))
        return answer(notice("Zahnarzt überschneidet sich mit der Abstimmung"), silent=[dict(what="Einkauf", why="nichts zu tun")])

    monkeypatch.setattr(native_worker, "run", run)
    before = client.get("/api/automation-budget").json()["remaining"]
    assert look(routine) is None, "Nothing new must not start a model run"
    # A note matching the run's prompt is no silent context of the run.
    client.post("/api/documents", json=dict(kind="note", title="Wachdienst Neu seit Notiz", body="STILLER-KONTEXT-WACH", ai_allowed=True)).raise_for_status()
    assert [row["fresh"] for row in looks(routine)] == [0]
    calendar = client.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Privat")).json()["id"]
    event(client, calendar, "Zahnarzt")
    queued = look(routine, 20)
    assert queued and "Neu seit: " in queued["prompt"], queued
    assert look(routine, 25)["id"] == queued["id"] and runs(routine) == 1, "A running look starts no second run"
    assert native_worker.step(f"execute:{queued['id']}:{queued['generation']}") == {"ran": "native"}
    assert runs(routine) == 1 and len(seen) == 1
    first = seen[0]
    assert all("STILLER-KONTEXT-WACH" not in row["context"] for row in seen)
    assert {"lumen_news_since", "lumen_inbox_read", "lumen_inbox_calendar_propose"} <= first["names"], first["names"]
    assert not first["names"] & {"lumen_notes_search", "lumen_inbox_draft", "lumen_notification_send"}, first["names"]
    assert not first["news"].get("isError") and "areas" in json.dumps(first["news"]), first["news"]
    assert first["refused"].get("error") or first["refused"]["result"].get("isError"), first["refused"]
    assert SKILL in first["system"] and "scheduled proactive check" not in first["system"]
    assert first["schema"]["title"] == "DayWatch"
    with connection() as db:
        row = db.execute("SELECT kind,title,proactive,origin,push_pending,task_id FROM notifications WHERE user_id=%s AND source_key LIKE 'day-watch:%%'", (user["id"],)).fetchone()
        done = db.execute("SELECT state,dismissed FROM tasks WHERE id=%s", (queued["id"],)).fetchone()
    assert done == dict(state="completed", dismissed=True), done
    assert row["kind"] == "message" and row["proactive"] and not row["push_pending"] and row["task_id"] == queued["id"], row
    assert row["origin"]["why"] == ["Kalender: Zahnarzt überschneidet sich mit der Abstimmung"] and row["origin"]["type"] == "hint"
    assert client.get("/api/automation-budget").json()["remaining"] == before - 1
    state = client.get("/api/day-watch").json()
    assert state["today"]["looks"] == 2 and state["today"]["quiet"] == 1 and state["today"]["runs"] == 1, state["today"]
    assert [n["title"] for n in state["notices"]] == ["Zahnarzt überschneidet sich mit der Abstimmung"]
    assert state["silent"] == [dict(what="Einkauf", why="nichts zu tun")]
    assert {level["area"]: level["level"] for level in state["acts"]["levels"]}["calendar"] == "confirm"
    # A finished look counts from its end: nothing new after it, no run.
    assert look(routine, 40) is None and runs(routine) == 1


def test_quiet_time_and_model_budget_hold_the_watch(monkeypatch, isolated_database, rust_server):
    client, user = account()
    hour = datetime.now(timezone.utc).hour
    quiet(client, hour, (hour + 1) % 24)
    routine = switch_on(client)
    calendar = client.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Privat")).json()["id"]
    event(client, calendar, "Neu")
    monkeypatch.setattr(native_worker, "run", lambda *a: (_ for _ in ()).throw(AssertionError("no model in quiet time")))
    assert look(routine) is None and looks(routine) == []
    with connection() as db:
        wake = db.execute("SELECT next_run FROM routines WHERE id=%s", (routine["id"],)).fetchone()["next_run"]
    assert wake > datetime.now(timezone.utc), wake
    quiet(client)
    budget = client.get("/api/automation-budget").json()
    client.put("/api/automation-budget", json=dict(daily_limit=1, revision=budget["revision"])).raise_for_status()
    with connection() as db:
        spent = running_task(user, routine_id=routine["id"], routine_revision=routine["revision"], kind="assistant")
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (spent["id"],))
    assert look(routine) is None
    assert [(row["fresh"] > 0, row["held"], row["task_id"]) for row in looks(routine)] == [(True, "budget", None)]


def test_foreign_accounts_stay_invisible(monkeypatch, isolated_database, rust_server):
    client, _ = account()
    stranger, _ = account()
    quiet(client)
    routine = switch_on(client)
    look(routine)
    theirs = stranger.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Fremd")).json()["id"]
    event(stranger, theirs, "Fremder Termin")
    monkeypatch.setattr(native_worker, "run", lambda *a: (_ for _ in ()).throw(AssertionError("foreign news started a run")))
    assert look(routine, 20) is None
    assert [row["fresh"] for row in looks(routine)] == [0, 0]
    assert stranger.get("/api/day-watch").json()["routine"] is None


def watched(monkeypatch, client, user, routine, script, later):
    """One look with news and its run; the notices it published."""
    calendar = client.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Kalender " + str(later))).json()["id"]
    event(client, calendar, "Termin " + str(later))
    monkeypatch.setattr(native_worker, "run", lambda task, context, check: script(task, calendar))
    queued = look(routine, later)
    assert queued, "News must start a run"
    assert native_worker.step(f"execute:{queued['id']}:{queued['generation']}") == {"ran": "native"}
    with connection() as db:
        return db.execute("SELECT id,state_revision,origin,kind,push_pending FROM notifications WHERE user_id=%s AND task_id=%s ORDER BY id", (user["id"], queued["id"])).fetchall()


def test_nicht_mehr_is_a_rule_proposal_and_only_a_confirmed_rule_reaches_the_watch(monkeypatch, isolated_database, rust_server):
    client, user = account()
    quiet(client)
    routine = switch_on(client)
    look(routine)
    systems = []

    def script(task, calendar):
        systems.append(task["_system"])
        if any("Termine aus Kalendern nicht mehr melden." in s for s in systems[-1:]):
            return answer()
        return answer(notice("Ein neuer Termin"))

    [told] = watched(monkeypatch, client, user, routine, script, 20)
    assert client.post(f"/api/day-watch/notices/{told['id']}/rule", json=dict(text=" ")).status_code == 422
    made = client.post(f"/api/day-watch/notices/{told['id']}/rule", json=dict(text="Termine aus Kalendern nicht mehr melden."))
    assert made.status_code == 200, made.text
    proposal = made.json()["proposal"]
    assert made.json()["notice"]["resolved"] and client.post(f"/api/day-watch/notices/{told['id']}/rule", json=dict(text="x")).status_code == 409
    assert client.get("/api/day-watch").json()["learned"] == []
    again = watched(monkeypatch, client, user, routine, script, 40)
    assert len(again) == 1 and "Termine aus Kalendern" not in systems[-1], "An unconfirmed proposal is no rule"
    client.post(f"/api/proposals/{proposal['id']}/approve", json={}).raise_for_status()
    [rule] = client.get("/api/day-watch").json()["learned"]
    assert rule["body"] == "Termine aus Kalendern nicht mehr melden." and "Nicht mehr" in rule["source"], rule
    assert watched(monkeypatch, client, user, routine, script, 60) == [], "After the confirmed rule no such notice"
    assert "Termine aus Kalendern nicht mehr melden." in systems[-1]
    client.delete(f"/api/documents/{rule['id']}?revision={rule['revision']}").raise_for_status()
    assert client.get("/api/day-watch").json()["learned"] == []
    assert len(watched(monkeypatch, client, user, routine, script, 80)) == 1
    assert "Termine aus Kalendern" not in systems[-1]


def test_ja_so_machen_is_only_the_existing_calendar_proposal_and_never_without_yes(monkeypatch, isolated_database, rust_server):
    client, user = account()
    quiet(client)
    routine = switch_on(client)
    look(routine)
    forged = []

    def script(task, calendar):
        native = task["_native"]
        start = datetime.now(timezone.utc) + timedelta(days=3)
        prepared = rpc(native, "tools/call", dict(name="lumen_inbox_calendar_propose", arguments=dict(
            calendar_id=calendar, title="Zählertausch", start=start.isoformat(), end=(start + timedelta(hours=1)).isoformat())), 2).json()["result"]
        drafted = rpc(native, "tools/call", dict(name="lumen_inbox_draft", arguments=dict(
            account_id=str(uuid4()), recipients=["a@example.test"], subject="x", body="y")), 3).json()
        identity = json.loads(prepared["content"][0]["text"])["id"]
        forged.append(dict(prepared=identity, drafted=drafted))
        other = client.post(f"/api/calendar/local/{calendar}/proposals", json=dict(id=str(uuid4()), title="Fremd vorbereitet",
                            start=start.isoformat(), end=(start + timedelta(hours=1)).isoformat()))
        return answer(notice("Zählertausch eintragen?", kind="suggestion", proposal=identity),
                      notice("Untergeschoben", kind="suggestion", proposal=other.json().get("id") if other.status_code == 200 else str(uuid4())))

    told = watched(monkeypatch, client, user, routine, script, 20)
    assert forged[0]["drafted"].get("error") or forged[0]["drafted"]["result"].get("isError"), forged[0]["drafted"]
    assert [n["kind"] for n in told] == ["suggestion", "suggestion"]
    assert told[0]["origin"]["proposal"] == forged[0]["prepared"] and told[1]["origin"]["proposal"] is None, told
    with connection() as db:
        def booked():
            return db.execute("SELECT count(*) AS n FROM inbox_calendar_events WHERE payload->>'title'='Zählertausch'").fetchone()["n"]
        assert booked() == 0, "Nothing changes before the person's yes"
        client.post(f"/api/calendar/proposals/{forged[0]['prepared']}/approve", json={}).raise_for_status()
        assert booked() == 1
    state = client.get("/api/day-watch").json()
    assert state["notices"][0]["proposal_state"] == "accepted", state["notices"][0]


def test_the_push_budget_lets_the_rest_wait_for_the_morning(monkeypatch, isolated_database, rust_server):
    client, user = account()
    quiet(client, push=True)
    routine = switch_on(client)
    assert client.put("/api/day-watch", json=dict(push_budget=51)).status_code == 422
    client.put("/api/day-watch", json=dict(push_budget=1)).raise_for_status()
    look(routine)
    told = watched(monkeypatch, client, user, routine, lambda task, calendar: answer(notice("Erstens"), notice("Zweitens")), 20)
    assert [(n["origin"]["push"], n["origin"]["held"], n["push_pending"]) for n in told] == [(True, False, True), (False, True, False)], told
    task = running_task(user)
    held = native_worker.tool(task, "lumen_news_since", dict(area="watch", timezone="UTC"))
    assert [item["title"] for item in held["watch"]["items"]] == ["Zweitens"], held
    helpful = client.put(f"/api/day-watch/notices/{told[0]['id']}/helpful", json=dict(helpful=True))
    assert helpful.status_code == 200 and helpful.json()["origin"]["helpful"] is True, helpful.text


def test_without_a_morgenueberblick_the_news_read_in_the_zone_of_lumen_notification(isolated_database, rust_server):
    client, user = account()
    current = client.get("/api/notifications/delivery").json()
    client.put("/api/notifications/delivery", json=dict(current, timezone="Europe/Zurich")).raise_for_status()
    assert native_worker.tool(running_task(user), "lumen_news_since", {})["timezone"] == "Europe/Zurich"
