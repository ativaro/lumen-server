"""Abendüberblick: the same prepared routine and tool as the Morgenüberblick (`rust/src/news.rs`,
`routines.rs`, skill lumen-overview). `lumen_news_since` tells what got done, what waits for a
decision and what comes tomorrow, for the caller only; the routine runs at its time before the
quiet time, never in it, only with that tool, can be switched off and counts in the budget."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb

import native_worker
from accounts import no_quiet, quiet_time
from database import connection
from native_worker import running_task, tool
from test_auth import account
from test_devices_routines import tick
from test_native_tools import rpc
from test_project_checklist import edit, task as project_task
from test_projects import collection

TODAY = datetime.now(timezone.utc).date()
EVENING = dict(name="Abendüberblick", kind="assistant", prompt="", trigger="schedule", cron="0 19 * * *", timezone="UTC", template="evening_overview")


def news(task, **arguments):
    return tool(task, "lumen_news_since", {"timezone": "UTC", **arguments})


def act(db, user, title, state, asked):
    db.execute("INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state,decided) VALUES(%s,%s,'note','notes',%s,%s,%s,%s,%s,now())",
               (uuid4(), user["id"], title, Jsonb(["Mail von 11:31"]), Jsonb({"title": title}), asked, state))


def notice(db, user, title, kind, resolved=False):
    db.execute("INSERT INTO notifications(user_id,data_owner,title,kind,resolved) VALUES(%s,%s,%s,%s,%s)",
               (user["id"], user["data_owner"], title, kind, resolved))


def test_done_decisions_and_tomorrow_hold_what_the_caller_has_only(isolated_database):
    client, user = account()
    stranger_client, stranger = account()
    tomorrow = (TODAY + timedelta(days=1)).isoformat()
    for owner, prefix in ((client, ""), (stranger_client, "Fremd ")):
        project = collection(owner, prefix + "Umzug")["id"]
        done = project_task(owner, project, prefix + "Kartons bestellt")
        edit(owner, project, done, done=True).raise_for_status()
        due = project_task(owner, project, prefix + "Schlüssel abholen")
        edit(owner, project, due, due=tomorrow).raise_for_status()
        late = project_task(owner, project, prefix + "Nachsendeauftrag")
        edit(owner, project, late, due=TODAY.isoformat()).raise_for_status()
        calendar = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title=prefix + "Privat")).json()["id"]
        for title, day in ((prefix + "Zahnarzt", tomorrow), (prefix + "Heute", TODAY.isoformat())):
            event = dict(id=str(uuid4()), title=title, start=f"{day}T09:30:00Z", end=f"{day}T10:30:00Z")
            assert owner.post(f"/api/calendar/local/{calendar}/events", json=event).status_code == 200
    with connection() as db:
        for person, prefix in ((user, ""), (stranger, "Fremd ")):
            act(db, person, prefix + "Notiz Zählertausch angelegt", "done", False)
            act(db, person, prefix + "Erinnerung Steuer angelegt", "done", True)
            act(db, person, prefix + "Label Rechnung gesetzt", "undone", False)
            act(db, person, prefix + "Vorschlag offen", "proposed", True)
            notice(db, person, prefix + "Termin eintragen?", "decision")
            notice(db, person, prefix + "Welche Adresse?", "question")
            notice(db, person, prefix + "Schon entschieden", "decision", resolved=True)
            notice(db, person, prefix + "Nur ein Ergebnis", "result")
    task = running_task(user)
    overview = news(task)
    assert overview["areas"]["done"] == {"count": 4} and overview["areas"]["decisions"] == {"count": 2}
    done = news(task, area="done")["done"]["items"]
    lumen = {row["title"]: (row["asked"], row["taken_back"]) for row in done if row["kind"] == "lumen"}
    assert lumen == {"Notiz Zählertausch angelegt": (False, False), "Erinnerung Steuer angelegt": (True, False), "Label Rechnung gesetzt": (False, True)}
    assert [row["title"] for row in done if row["kind"] == "task"] == ["Kartons bestellt"]
    waiting = news(task, area="decisions")["decisions"]["items"]
    assert [(row["kind"], row["title"]) for row in waiting] == [("decision", "Termin eintragen?"), ("question", "Welche Adresse?")]
    later = news(task, area="calendar", day="tomorrow")
    assert later["day"] == tomorrow and [row["title"] for row in later["calendar"]["items"]] == ["Zahnarzt"]
    assert [row["title"] for row in news(task, area="calendar")["calendar"]["items"]] == ["Heute"]
    open_ = {row["title"]: (row["due"], row["overdue"]) for row in news(task, area="tasks", day="tomorrow")["tasks"]["items"]}
    assert open_ == {"Nachsendeauftrag": (TODAY.isoformat(), False), "Schlüssel abholen": (tomorrow, False)}
    assert [row["title"] for row in news(task, area="tasks")["tasks"]["items"]] == ["Nachsendeauftrag"]
    text = json.dumps([news(task, area=name, day="tomorrow") for name in overview["areas"]])
    assert "Fremd" not in text
    with pytest.raises(HTTPException):
        news(task, area="calendar", day="yesterday")


def test_the_moment_is_the_last_morning_or_evening_overview(isolated_database):
    client, user = account()
    no_quiet(client)
    rows = {}
    for template, cron in (("morning_overview", "30 7 * * *"), ("evening_overview", "0 19 * * *")):
        rows[template] = client.post("/api/routines", json={**EVENING, "name": template, "cron": cron, "template": template}).json()
    with connection() as db:
        for template, hours in (("morning_overview", 12), ("evening_overview", 3)):
            row = rows[template]
            last = running_task(user, routine_id=row["id"], routine_revision=row["revision"], kind="assistant")
            db.execute("UPDATE tasks SET state='completed',created=now()-make_interval(hours => %s) WHERE id=%s", (hours, last["id"]))
    since = datetime.fromisoformat(news(running_task(user))["since"].replace("Z", "+00:00"))
    assert timedelta(hours=2, minutes=59) < datetime.now(timezone.utc) - since < timedelta(hours=3, minutes=1)


def test_one_evening_overview_runs_at_its_time_before_the_quiet_time_and_counts_in_the_budget(monkeypatch, isolated_database, rust_server):
    client, user = account()
    quiet_time(user, 22, 7, "UTC")
    # A time inside the quiet time is refused, at saving and at switching on.
    refused = client.post("/api/routines", json={**EVENING, "cron": "30 23 * * *"})
    assert refused.status_code == 422 and "Ruhezeit" in refused.json()["detail"], refused.text
    created = client.post("/api/routines", json=EVENING)
    assert created.status_code == 200, created.text
    routine = created.json()
    assert routine["template"] == "evening_overview" and not routine["enabled"]
    assert client.post("/api/routines", json=EVENING).status_code == 409
    assert client.post("/api/routines", json={**EVENING, "trigger": "interval"}).status_code == 422
    # The Morgenüberblick is a routine of its own beside it.
    assert client.post("/api/routines", json={**EVENING, "name": "Morgenüberblick", "cron": "30 7 * * *", "template": "morning_overview"}).status_code == 200
    quiet_time(user, 18, 7, "UTC")
    assert client.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": routine["revision"]}).status_code == 422
    no_quiet(user)
    client.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": routine["revision"]}).raise_for_status()
    before = client.get("/api/automation-budget").json()["remaining"]
    seen = []

    def run(task, context, check):
        check()
        native = task["_native"]
        names = {row["name"] for row in rpc(native, "tools/list").json()["result"]["tools"]}
        answer = rpc(native, "tools/call", dict(name="lumen_news_since", arguments={"area": "done"}), 2).json()["result"]
        seen.append(dict(names=names, answer=answer, system=task["_system"]))
        return "Heute ist nichts erledigt worden, und morgen steht nichts an."

    monkeypatch.setattr(native_worker, "run", run)

    def due(now):
        with connection() as db:
            db.execute("UPDATE routines SET next_run=%s WHERE id=%s", (now - timedelta(minutes=1), routine["id"]))
        tick(now)
        with connection() as db:
            return db.execute("SELECT id,generation FROM tasks WHERE routine_id=%s AND state='queued'", (routine["id"],)).fetchone()

    now = datetime.now(timezone.utc)
    queued = due(now)
    assert queued, "The clock did not queue the Abendüberblick"
    assert native_worker.step(f"execute:{queued['id']}:{queued['generation']}") == {"ran": "native"}
    with connection() as db:
        told = db.execute("SELECT title,body FROM notifications WHERE user_id=%s AND source_key=%s", (user["id"], "routine:" + routine["id"])).fetchone()
    assert told == dict(title="Abendüberblick", body="Heute ist nichts erledigt worden, und morgen steht nichts an.")
    (first,) = seen
    assert "lumen_news_since" in first["names"] and "lumen_notes_search" not in first["names"]
    assert not first["answer"].get("isError") and "done" in json.dumps(first["answer"]), first["answer"]
    skill = (native_worker.ROOT / "server/skills/lumen-overview/SKILL.md").read_text().split("---\n", 2)[2].strip()
    assert "This run writes the Abendüberblick." in first["system"] and skill in first["system"]
    assert client.get("/api/automation-budget").json()["remaining"] == before - 1
    listed = next(row for row in client.get("/api/routines").json() if row["id"] == routine["id"])
    assert listed["notice"]["body"].startswith("Heute ist nichts erledigt")

    # A quiet time that now covers its time leaves that evening out instead of telling it later.
    hour = datetime.now(timezone.utc).hour
    quiet_time(user, hour, (hour + 2) % 24, "UTC")
    later = now + timedelta(minutes=30)
    assert due(later) is None
    with connection() as db:
        upcoming = db.execute("SELECT next_run FROM routines WHERE id=%s", (routine["id"],)).fetchone()["next_run"]
    assert upcoming > later
    no_quiet(user)

    # Switched off, it does not run.
    current = next(row for row in client.get("/api/routines").json() if row["id"] == routine["id"])
    client.patch("/api/routines/" + routine["id"], json={"enabled": False, "revision": current["revision"]}).raise_for_status()
    assert due(now + timedelta(minutes=40)) is None
    current = next(row for row in client.get("/api/routines").json() if row["id"] == routine["id"])
    client.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": current["revision"]}).raise_for_status()

    # Over the KI-Budget it waits like every automatic run.
    budget = client.get("/api/automation-budget").json()
    client.put("/api/automation-budget", json={"daily_limit": 1, "revision": budget["revision"]}).raise_for_status()
    assert due(now + timedelta(minutes=50)) is None


def test_a_stranger_sees_no_overview_of_another(isolated_database):
    client, user = account()
    stranger_client, _ = account()
    no_quiet(client)
    routine = client.post("/api/routines", json=EVENING).json()
    with connection() as db:
        db.execute("INSERT INTO notifications(user_id,data_owner,title,body,source_key) VALUES(%s,%s,'Abendüberblick','Privater Abend',%s)",
                   (user["id"], user["data_owner"], "routine:" + routine["id"]))
    assert all(row.get("template") != "evening_overview" for row in stranger_client.get("/api/routines").json())
    assert stranger_client.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": routine["revision"]}).status_code in (403, 404)
    # Each person has their own: the stranger's first Abendüberblick is no conflict.
    assert stranger_client.post("/api/routines", json=EVENING).status_code == 200
    assert "Privater Abend" not in json.dumps(stranger_client.get("/api/routines").json())
