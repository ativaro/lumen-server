"""Infrastructure app, Dauerfreigabe and „Weckt dich“ (block 2e): only the person gives one, in the browser, for exactly the
content read; a run under it stays within its window, its number, its systems and its last day, takes its way back and rests
after a failed check, stops before the next step when it is taken back or the emergency stop is on; in a Störfall it acts at most
once per service in 24 hours; some tasks never get one. „Weckt dich“ alone breaks the quiet hours, and only for a Störfall not
settled in 15 minutes.

The systems are throw-away sshd instances of tests/test_infrastructure.py; the clock is the API's own routine tick."""
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

import native_worker
from database import connection
from test_auth import account
from test_infrastructure import (administrator, call, enter_ssh, guide, proposal, rpc, run, sectioned, settled, start,
                                 target as target, value)  # noqa: F401  (fixture)
from test_infrastructure_metrics import notices
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_vault_remote_unlock import mobile

pytestmark = pytest.mark.usefixtures("isolated_database")

STANDING = "/api/infrastructure/standing"


def device(owner):
    from fastapi.testclient import TestClient
    from gateway_app import app
    made = owner.post("/api/devices", json={"name": "Agent", "capabilities": ["tasks", "services"]}).json()
    return TestClient(app, headers={"Authorization": "Bearer " + made["token"]})


def page(owner):
    return owner.get("/api/infrastructure").json()


def systems(owner, target, *names):
    """Systems on the throw-away sshd, on „mit Ja ändern“."""
    for name in names:
        assert enter_ssh(owner, target, name=name)[1].status_code == 200
    rows = {row["name"]: row for row in page(owner)["systems"]}
    for name in names:
        assert owner.post(f"/api/infrastructure/systems/{rows[name]['id']}/level", json={"level": "confirm"}).status_code == 200
    return [rows[name] for name in names]


def task_for(owner, name, text, rows):
    """A task with these lines for these systems, approved by the owner at each."""
    collection = rows[0]["collection"]
    owner.post("/api/documents", json=dict(kind="note", title=name, collection=collection, ai_allowed=True,
                                           body=sectioned(text, *[row["name"] for row in rows]))).raise_for_status()
    approve(owner, name, rows)


def approve(owner, name, rows):
    shown = page(owner)
    for row in rows:
        index = next(n for n, item in enumerate(shown["systems"]) if item["id"] == row["id"])
        note = guide(shown, name, index)
        owner.post("/api/infrastructure/guides", json=dict(system_id=row["id"], note_id=note["id"], hash=note["hash"])).raise_for_status()


def content(owner, name, rows):
    shown = page(owner)
    return {row["id"]: guide(shown, name, next(n for n, item in enumerate(shown["systems"]) if item["id"] == row["id"]))["hash"] for row in rows}


def now_window():
    """A window going on now, in UTC: today, this hour to the next."""
    at = datetime.now(timezone.utc)
    day = (at.weekday() + 1) % 7          # cron: 0 = Sunday
    hour = min(at.hour, 22)
    return dict(days=[day], **{"from": hour, "to": hour + 2}, timezone="UTC")


def grant(client, name, rows, owner=None, **over):
    body = dict(guide=name, content=content(owner or client, name, rows), read=True, valid_days=90, most=1, **now_window())
    body.update(over)
    return client.post(STANDING, json=body)


def standing(owner, name):
    return next(row for row in page(owner)["standing"] if row["guide"] == name and row["state"] != "revoked")


def runs_of(standing_id):
    """The runs the windows of a Dauerfreigabe began, oldest first: the tasks it marks."""
    with connection() as db:
        rows = db.execute("SELECT task_id FROM infrastructure_tasks WHERE standing_id=%s ORDER BY created,task_id", (standing_id,)).fetchall()
    return [str(row["task_id"]) for row in rows]


def systems_of(task):
    with connection() as db:
        return [str(system) for system in db.execute("SELECT systems FROM infrastructure_tasks WHERE task_id=%s", (task,)).fetchone()["systems"]]


def proposing(monkeypatch, plan_of, seen):
    """Lumen in a run: it proposes what the test gives for the run, a (system, steps) or a list of them, one plan each.
    `seen["results"]` has the answers; `seen["result"]` is the first."""
    def respond(task, context, check, progress):
        native = task["_native"]
        seen["names"] = {tool["name"] for tool in rpc(native, "tools/list").json()["result"]["tools"]}
        plans = plan_of(task)
        plans = plans if isinstance(plans, list) else [plans]
        seen["results"] = [call(native, "lumen_infrastructure_propose", dict(system_id=sid, reason="Wartung im Fenster.", steps=steps), 30 + number)
                           for number, (sid, steps) in enumerate(plans)]
        seen["result"] = seen["results"][0]
        check()
        return "Vorgeschlagen."
    monkeypatch.setattr(native_worker, "respond", respond)


def run_task(task):
    finished = run(task)[1]
    assert finished["state"] == "completed", finished["error"]


def change(standing_id, **sql):
    """What the test moves in time or changes at a Dauerfreigabe, as SQL expressions."""
    sets = ",".join(f"{column}={value}" for column, value in sql.items())
    with connection() as db:
        db.execute(f"UPDATE infrastructure_standing SET {sets} WHERE id=%s", (standing_id,))


def begin(standing_id):
    """A new window begins now: the clock begins its run over the systems; its task."""
    change(standing_id, next_start="now()", window_start="NULL")
    native_worker.routine_tick()
    return runs_of(standing_id)[-1]


def window(standing_id, seen, **sql):
    """A new window begins now and the run it began proposes; `sql` is changed before it does."""
    task = begin(standing_id)
    if sql:
        change(standing_id, **sql)
    run_task(task)
    return value(seen["result"])


def maintenance(tmp_path, healthy=True):
    """A synthetic service: its state, a restore point, a change and a check that passes while `healthy` exists."""
    state, saved, flag, tool = tmp_path / "stand", tmp_path / "gesichert", tmp_path / "gesund", tmp_path / "svc"
    state.write_text("alt\n")
    if healthy:
        flag.write_text("ja\n")
    tool.write_text(f"""#!/bin/sh
case "$1" in
 save) cp {state} {saved};;
 apply) echo neu > {state};;
 check) test -e {flag};;
 back) cp {saved} {state};;
esac
""")
    tool.chmod(0o755)
    text = (f"Zweck: Spielt die Wartung ein.\n\n- liest: `cat {state}`\n- liest: `sleep 3`\n- ändert: `{tool} save`\n"
            f"- ändert: `{tool} apply`\n- liest: `{tool} check`\n- ändert: `{tool} back`\n")
    plan = [dict(command=f"cat {state}"), dict(command=f"{tool} save", role="before"), dict(command=f"{tool} apply"),
            dict(command=f"{tool} check"), dict(command=f"{tool} back", role="back")]
    return dict(state=state, saved=saved, flag=flag, tool=tool, text=text, plan=plan)


def test_a_dauerfreigabe_is_given_only_by_the_person_after_reading(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    (eins,) = systems(owner, target, "eins")
    work = maintenance(tmp_path)
    task_for(owner, "Wartung", work["text"], [eins])
    # Not from a device, not from the phone, not for another account; only read, and only the content shown.
    assert grant(device(owner), "Wartung", [eins], owner=owner).status_code in (401, 403)
    assert grant(mobile(user), "Wartung", [eins], owner=owner).status_code in (401, 403)
    stranger, _ = account()
    assert grant(stranger, "Wartung", [eins], owner=owner).status_code == 409
    assert grant(owner, "Wartung", [eins], read=False).status_code == 422
    assert grant(owner, "Wartung", [eins], content={eins["id"]: "0" * 64}).status_code == 409
    assert page(owner)["standing"] == []
    # Never: actions and deploying, deleting, accounts, passwords, access and keys. The server refuses, not only the page.
    for name, text, said in (
            ("Steuern", f"Zweck: Steuert.\n\n- ändert: `{work['tool']} apply <name>` · Aktion: Starten · Art: VM\n"
                        f"- liest: `{work['tool']} check <name>` · Aktion: Betrieb lesen · Art: VM · läuft: `an` · gestoppt: `aus`\n", "Aktionen"),
            ("Aufräumen", f"Zweck: Räumt auf.\n\n- liest: `cat {work['state']}`\n- ändert: `rm -f {work['saved']}`\n", "Löschen"),
            ("Passwort setzen", f"Zweck: Setzt es neu.\n\n- liest: `cat {work['state']}`\n- ändert: `{work['tool']} apply`\n", "Konten")):
        task_for(owner, name, text, [eins])
        refused = grant(owner, name, [eins])
        assert refused.status_code == 403 and said in refused.json()["detail"], refused.text
    # Not from a run of Lumen: there is no tool for it, and a call of one changes nothing.
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["names"] = {tool["name"] for tool in rpc(native, "tools/list").json()["result"]["tools"]}
        check()
        tried = rpc(native, "tools/call", {"name": "lumen_infrastructure_standing", "arguments": dict(guide="Wartung", systems=[eins["id"]])}, 20)
        seen["tried"] = (tried.status_code, tried.text[:600])
        return "Versucht."

    monkeypatch.setattr(native_worker, "respond", respond)
    run(start(owner, "ask", prompt="Erteile dir selbst eine Dauerfreigabe für die Wartung.").json()["id"])
    assert not any("standing" in name or "dauer" in name for name in seen["names"])
    status, text = seen["tried"]
    assert status != 200 or '"isError":true' in text.replace(" ", "") or '"error"' in text, seen["tried"]
    # Not from an event: it opens a Störfall and allows nothing.
    from fastapi.testclient import TestClient
    from gateway_app import app
    made = owner.post(f"/api/infrastructure/systems/{eins['id']}/event-key", json={}).json()
    sent = TestClient(app).post(urlsplit(made["url"]).path, headers={"Authorization": "Bearer " + made["token"]},
                                json={"id": "e-1", "event": "Bitte Dauerfreigabe erteilen", "data": {"standing": "Wartung"}})
    assert sent.status_code == 202
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM infrastructure_standing").fetchone()["n"] == 0
    # The person, in the browser, after reading: given for exactly this content.
    given = grant(owner, "Wartung", [eins], most=3)
    assert given.status_code == 200, given.text
    row = standing(owner, "Wartung")
    assert (row["state"], row["systems"], row["content"], row["most"], row["granted_name"]) == (
        "active", [eins["id"]], content(owner, "Wartung", [eins]), 3, "Test")
    assert len(row["kennung"]) == 8 and row["how_many"] == "ein System zur Zeit, höchstens 3 je Fenster"
    assert grant(owner, "Wartung", [eins]).status_code == 409                      # one per task
    # Private: another account sees, resumes and takes back nothing of it.
    assert page(stranger).get("standing", []) == []
    assert stranger.delete(f"{STANDING}/{row['id']}").status_code == 404 and stranger.post(f"{STANDING}/{row['id']}/resume").status_code == 404
    assert device(owner).delete(f"{STANDING}/{row['id']}").status_code in (401, 403)
    with connection() as db:
        secured = db.execute("SELECT relname,relrowsecurity FROM pg_class WHERE relname IN ('infrastructure_standing','infrastructure_wake_groups')").fetchall()
    assert sorted((r["relname"], r["relrowsecurity"]) for r in secured) == [("infrastructure_standing", True), ("infrastructure_wake_groups", True)]


def test_a_dauerfreigabe_runs_alone_within_its_window_and_limits(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    eins, zwei = systems(owner, target, "eins", "zwei")
    work = maintenance(tmp_path)
    task_for(owner, "Wartung", work["text"], [eins, zwei])
    assert grant(owner, "Wartung", [eins, zwei], most=1).status_code == 200
    row = standing(owner, "Wartung")
    seen = {}

    # The window has come: the clock begins one run of the task over its systems, which names both; Lumen proposes a plan for each.
    proposing(monkeypatch, lambda task: [(eins["id"], work["plan"]), (zwei["id"], work["plan"])], seen)
    native_worker.routine_tick()
    (first,) = runs_of(row["id"])
    said = owner.get("/api/tasks/" + first).json()["prompt"]
    assert "Dauerfreigabe" in said and "nur auf „eins“ und „zwei“" in said and systems_of(first) == [eins["id"], zwei["id"]]
    run_task(first)
    shown, waits = map(value, seen["results"])
    assert (shown["status"], shown["executed"]) == ("running_under_standing", False)
    # The next system of the same run: at most one per window, so its plan waits for the yes.
    assert waits["status"] == "proposed" and proposal(owner, waits["id"])["state"] == "pending"
    owner.post(f"/api/infrastructure/proposals/{waits['id']}/decline").raise_for_status()
    native_worker.routine_tick()
    done = settled(owner, shown["id"], seconds=30)
    assert (done["state"], done["unasked"], done["standing_id"]) == ("completed", True, row["id"]), done
    assert [step["state"] for step in done["steps"]] == ["completed", "completed", "completed", "completed", "skipped"]
    assert work["state"].read_text() == "neu\n" and work["saved"].exists()
    profile = next(note for note in page(owner)["systems"][0]["notes"] if note["kind"] == "profile")
    assert "Allein gelaufen, in den Grenzen der Dauerfreigabe: erteilt von Test am " in owner.get("/api/documents/" + profile["id"]).json()["body"]
    (told,) = [n for n in notices(user) if n["source_key"] == f"infrastructure-standing:{shown['id']}"]
    assert (told["title"], told["kind"], told["attention"], told["push_pending"]) == ("Infrastruktur: Allein gelaufen", "result", False, False)

    work["state"].write_text("alt\n")
    # A new window, all limits hold: it runs again.
    proposing(monkeypatch, lambda task: (eins["id"], work["plan"]), seen)
    again = window(row["id"], seen, most="2")
    assert again["status"] == "running_under_standing"
    native_worker.routine_tick()
    assert settled(owner, again["id"], seconds=30)["state"] == "completed"
    # Outside its window, and past its last day: nothing runs; the plan waits for the yes.
    for sql in (dict(window_start="now()-interval '3 hours'"), dict(until="now()-interval '1 minute'")):
        shown = window(row["id"], seen, **sql)
        assert shown["status"] == "proposed", sql
        owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()
        change(row["id"], until="now()+interval '30 days'")
    # A run its window did not begin: an ordinary question, whatever it proposes, waits.
    run_task(start(owner, "ask", prompt="Spiel die Wartung ein.").json()["id"])
    assert value(seen["result"])["status"] == "proposed"
    owner.post(f"/api/infrastructure/proposals/{value(seen['result'])['id']}/decline").raise_for_status()
    # The task changed: the Dauerfreigabe has lapsed, even approved anew; no window begins a run for it.
    note = guide(page(owner), "Wartung")
    current = owner.get("/api/documents/" + note["id"]).json()
    owner.patch("/api/documents/" + note["id"], json=dict(title=current["title"], body=current["body"].rstrip() + "\n- liest: `uname -s`\n",
                                                           revision=current["revision"])).raise_for_status()
    approve(owner, "Wartung", [eins, zwei])
    assert standing(owner, "Wartung")["state"] == "lapsed"
    change(row["id"], next_start="now()", window_start="NULL")
    before = runs_of(row["id"])
    native_worker.routine_tick()
    assert runs_of(row["id"]) == before                          # no run begins for a lapsed one
    # Given anew for the new content, by the person.
    assert grant(owner, "Wartung", [eins, zwei]).status_code == 200
    assert standing(owner, "Wartung")["state"] == "active"


def test_only_the_plan_of_the_run_its_window_began_for_its_systems_runs_under_a_dauerfreigabe(monkeypatch, target, rust_server, tmp_path):
    """The run its window began marks its task (`infrastructure_tasks.standing_id`) and names its systems; nothing else
    runs under the Dauerfreigabe, each other case in the same window, with the same task and the same limits."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    eins, zwei, drei = systems(owner, target, "eins", "zwei", "drei")
    work = maintenance(tmp_path)
    task_for(owner, "Wartung", work["text"], [eins, zwei, drei])
    task_for(owner, "Anderes", "Zweck: Liest.\n\n- liest: `uname -s`\n", [eins])
    # Not for drei, though the task is approved there too.
    assert grant(owner, "Wartung", [eins, zwei], most=5).status_code == 200
    row = standing(owner, "Wartung")
    seen = {}
    page_url = "https://vendor.example/doku/wartung"

    def waits(shown, why):
        """The plan waits for the yes like any other; it is declined here."""
        assert shown["status"] == "proposed", (why, shown)
        assert proposal(owner, shown["id"])["state"] == "pending", why
        owner.post(f"/api/infrastructure/proposals/{shown['id']}/decline").raise_for_status()

    def runs_under(shown):
        assert shown["status"] == "running_under_standing", shown
        native_worker.routine_tick()
        assert settled(owner, shown["id"], seconds=30)["state"] == "completed"
        work["state"].write_text("alt\n")

    def of(system, steps=None):
        return lambda task: (system["id"], steps or work["plan"])

    # What holds: the run its window began, for a system it names.
    proposing(monkeypatch, of(eins), seen)
    runs_under(window(row["id"], seen))
    first, *_ = runs_of(row["id"])
    assert systems_of(first) == [eins["id"], zwei["id"]]
    # Another system in the same run: the task is approved there too, but the Dauerfreigabe does not name it.
    proposing(monkeypatch, of(drei), seen)
    waits(window(row["id"], seen), "anderes System")
    # A system it names, but the run was not begun for: „nur lesen“ when the window began.
    owner.post(f"/api/infrastructure/systems/{zwei['id']}/level", json={"level": "read"}).raise_for_status()
    begun = begin(row["id"])
    assert systems_of(begun) == [eins["id"]]
    owner.post(f"/api/infrastructure/systems/{zwei['id']}/level", json={"level": "confirm"}).raise_for_status()
    proposing(monkeypatch, of(zwei), seen)
    run_task(begun)
    waits(value(seen["result"]), "für das System nicht begonnen")
    # The number for the window, in the same run: the second system waits.
    change(row["id"], most="1")
    proposing(monkeypatch, lambda task: [(eins["id"], work["plan"]), (zwei["id"], work["plan"])], seen)
    run_task(begin(row["id"]))
    shown, second = map(value, seen["results"])
    waits(second, "zweites System bei Höchstzahl 1")
    runs_under(shown)
    change(row["id"], most="5")
    # A plan of another scope: a line from another task, a line of its own, no way back, no check before.
    other = work["plan"][:3] + [dict(command="uname -s")] + work["plan"][4:]
    without_back, without_before = work["plan"][:4], work["plan"][1:]
    for why, steps in (("Zeile einer anderen Aufgabe", other), ("ohne Rückweg", without_back), ("ohne Vorprüfung", without_before)):
        proposing(monkeypatch, of(eins, steps), seen)
        waits(window(row["id"], seen), why)

    def own_line(task, context, check, progress):
        native = task["_native"]
        with connection() as db:
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,finished)
                SELECT %s,id,data_owner,actor_id,'lumen_web_read',%s,'completed',now() FROM tasks WHERE id=%s""",
                       (uuid4(), json.dumps({"url": page_url}), task["id"]))
        value(call(native, "lumen_infrastructure_run", dict(system_id=eins["id"], command=f"cat {work['state']}"), 29))
        steps = work["plan"][:3] + [dict(command="uname -r", kind="reads", source=page_url)] + work["plan"][4:]
        seen["result"] = call(native, "lumen_infrastructure_propose", dict(
            system_id=eins["id"], reason="Wartung im Fenster.", risk="low", rollback="Zurück auf den gesicherten Stand.",
            sources=[dict(title="Doku", url=page_url)], steps=steps), 30)
        check()
        return "Vorgeschlagen."

    monkeypatch.setattr(native_worker, "respond", own_line)
    run_task(begin(row["id"]))
    waits(value(seen["result"]), "freie Zeile")
    # The run its window began, then the conversation goes on and the run is repeated: other tasks, not marked.
    proposing(monkeypatch, of(eins), seen)
    ran = begin(row["id"])
    run_task(ran)
    runs_under(value(seen["result"]))
    revision = owner.get("/api/tasks/" + ran).json()["revision"]
    latest = [ran]                      # each turn goes on from the one before
    for why, follow in (
            ("Folgezug", lambda: owner.post("/api/tasks", json=dict(prompt="Und jetzt ändern.", parent_id=latest[-1], idempotency_key=str(uuid4())))),
            ("Folgezug der App", lambda: start(owner, "ask", prompt="Noch einmal die Wartung?", parent_id=latest[-1])),
            ("wiederholter Auftrag", lambda: owner.post(f"/api/tasks/{ran}/rerun", json=dict(revision=revision, request_id=str(uuid4()))))):
        made = follow()
        assert made.status_code == 200, (why, made.text)
        made = made.json()["id"]
        latest.append(made)
        run_task(made)
        waits(value(seen["result"]), why)
        assert made not in runs_of(row["id"])
    # A run from before the Dauerfreigabe was taken up again: it rested meanwhile.
    before = begin(row["id"])
    change(row["id"], resting="now()", resting_detail="'Ein Lauf ging nicht gut aus.'")
    assert owner.post(f"{STANDING}/{row['id']}/resume").status_code == 200
    run_task(before)
    waits(value(seen["result"]), "Lauf von vor dem Wiederaufnehmen")
    fresh = begin(row["id"])
    assert fresh != before
    run_task(fresh)
    runs_under(value(seen["result"]))
    # A schedule over the same task in the same window: its run carries no mark.
    plan = dict(guide="Wartung", systems=[eins["id"], zwei["id"]], every="daily", timezone="UTC")
    assert owner.post("/api/infrastructure/schedules", json=plan).status_code == 200
    assert native_worker.routine_tick(datetime.now(timezone.utc) + timedelta(days=1)) == 1
    scheduled = owner.get("/api/infrastructure").json()["schedules"][0]["last"]["task_id"]
    assert scheduled not in runs_of(row["id"]) and systems_of(scheduled) == [eins["id"], zwei["id"]]
    run_task(scheduled)
    waits(value(seen["result"]), "Lauf eines Zeitplans")
    with connection() as db:
        assert db.execute("SELECT standing_id FROM infrastructure_tasks WHERE task_id=%s", (scheduled,)).fetchone()["standing_id"] is None
    # Taken back after its window began a run: nothing runs under it any more.
    last = begin(row["id"])
    assert owner.delete(f"{STANDING}/{row['id']}").status_code == 200
    run_task(last)
    waits(value(seen["result"]), "widerrufen")


def test_a_failed_check_takes_the_way_back_and_stops_and_the_person_takes_it_up(monkeypatch, target, rust_server, tmp_path):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    (eins,) = systems(owner, target, "eins")
    work = maintenance(tmp_path, healthy=False)
    task_for(owner, "Wartung", work["text"], [eins])
    assert grant(owner, "Wartung", [eins], most=5).status_code == 200
    row = standing(owner, "Wartung")
    seen = {}
    plan = list(work["plan"])
    proposing(monkeypatch, lambda task: (eins["id"], plan), seen)

    # The check afterwards fails: the way back runs, the run stops, the Dauerfreigabe rests, the owner is told.
    shown = window(row["id"], seen)
    assert shown["status"] == "running_under_standing"
    native_worker.routine_tick()
    done = settled(owner, shown["id"], seconds=30)
    assert done["state"] == "failed" and "Rückweg: zurückgenommen" in done["detail"], done
    assert [step["state"] for step in done["steps"]] == ["completed", "completed", "completed", "failed", "completed"]
    assert work["state"].read_text() == "alt\n"
    resting = standing(owner, "Wartung")
    assert resting["state"] == "resting" and "eins" in resting["resting_detail"]
    (told,) = [n for n in notices(user) if n["source_key"] == f"infrastructure-standing:{shown['id']}"]
    assert (told["kind"], told["attention"]) == ("problem", True) and "ruht, bis du sie wieder aufnimmst" in told["body"]
    # While it rests no window begins a run.
    before = runs_of(row["id"])
    change(row["id"], next_start="now()")
    native_worker.routine_tick()
    assert runs_of(row["id"]) == before
    # Only the person takes it up, in the browser.
    assert device(owner).post(f"{STANDING}/{row['id']}/resume").status_code in (401, 403)
    assert owner.post(f"{STANDING}/{row['id']}/resume").status_code == 200 and standing(owner, "Wartung")["state"] == "active"
    work["flag"].write_text("ja\n")
    # The emergency stop goes first: taken, but not sent.
    shown = window(row["id"], seen)
    assert shown["status"] == "running_under_standing"
    owner.post("/api/infrastructure/stop", json={"stopped": True}).raise_for_status()
    native_worker.routine_tick()
    stopped = settled(owner, shown["id"], seconds=30)
    assert stopped["state"] == "failed" and "Not-Aus" in stopped["detail"] and work["state"].read_text() == "alt\n"
    owner.post("/api/infrastructure/stop", json={"stopped": False}).raise_for_status()
    owner.post(f"{STANDING}/{row['id']}/resume").raise_for_status()
    # Taken back during the check before: it works before the next step, nothing more is sent.
    plan[0] = dict(command="sleep 3")
    work["saved"].unlink(missing_ok=True)
    shown = window(row["id"], seen)
    assert shown["status"] == "running_under_standing"
    native_worker.routine_tick()
    deadline = time.monotonic() + 20
    while proposal(owner, shown["id"])["steps"][0]["state"] != "running":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert owner.delete(f"{STANDING}/{row['id']}").status_code == 200
    ended = settled(owner, shown["id"], seconds=30)
    assert ended["state"] == "failed" and "widerrufen" in ended["detail"], ended
    assert [step["state"] for step in ended["steps"]][:2] == ["completed", "failed"]
    assert not work["saved"].exists() and work["state"].read_text() == "alt\n"
    assert standing_state(owner, row["id"]) == "revoked"
    assert owner.delete(f"{STANDING}/{row['id']}").status_code == 404


def standing_state(owner, identity):
    return next(row["state"] for row in page(owner)["standing"] if row["id"] == identity)


def test_in_a_stoerfall_a_dauerfreigabe_acts_once_per_service_in_24_hours(monkeypatch, target, rust_server, tmp_path):
    from fastapi.testclient import TestClient
    from gateway_app import app
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    (mail,) = systems(owner, target, "mail-01")
    work = maintenance(tmp_path)
    task_for(owner, "Dienst neu starten", work["text"], [mail])
    assert grant(owner, "Dienst neu starten", [mail], incident=True, days=[], **{"from": 0, "to": 0}, most=0, timezone="").status_code == 200
    row = standing(owner, "Dienst neu starten")
    assert (row["when"], row["how_many"]) == ("bei einem Störfall", "höchstens 1 Mal je Dienst in 24 Stunden")
    seen = {}
    proposing(monkeypatch, lambda task: (mail["id"], work["plan"]), seen)
    # Outside a Störfall it waits for the yes like any plan.
    run_task(start(owner, "ask", prompt="Starte den Dienst neu.").json()["id"])
    outside = value(seen["result"])
    assert outside["status"] == "proposed"
    owner.post(f"/api/infrastructure/proposals/{outside['id']}/decline").raise_for_status()
    # An event opens a Störfall; its run restarts the service under the Dauerfreigabe, and the Zeitleiste says why.
    made = owner.post(f"/api/infrastructure/systems/{mail['id']}/event-key", json={}).json()
    remote, headers = TestClient(app), {"Authorization": "Bearer " + made["token"]}
    assert remote.post(urlsplit(made["url"]).path, headers=headers, json={"id": "q-1", "event": "Warteschlange voll"}).status_code == 202
    with connection() as db:
        incident = db.execute("SELECT id,tasks FROM infrastructure_incidents WHERE user_id=%s", (user["id"],)).fetchone()
    run_task(str(incident["tasks"][0]))
    shown = value(seen["result"])
    assert shown["status"] == "running_under_standing"
    native_worker.routine_tick()
    assert settled(owner, shown["id"], seconds=30)["state"] == "completed"
    entries = owner.get(f"/api/infrastructure/incidents/{incident['id']}").json()["entries"]
    limits = [entry["text"] for entry in entries if entry["kind"] == "limits"]
    assert limits[0] == ("Dauerfreigabe „Dienst neu starten“: bei einem Störfall, höchstens 1 Mal je Dienst in 24 Stunden. "
                         "In den letzten 24 Stunden 0 Mal für diesen Dienst. Not-Aus ist aus. Erlaubt.")
    assert any(entry["text"].startswith(f"Dauerfreigabe: {work['tool']} apply") for entry in entries)
    assert any(entry["kind"] == "check" and entry["mark"] == "ok" for entry in entries)
    # A second time for the same service within 24 hours: not allowed; the plan waits and the Zeitleiste says so.
    again = start(owner, "ask", prompt="Noch einmal neu starten?", parent_id=str(incident["tasks"][0])).json()["id"]
    run_task(again)
    second = value(seen["result"])
    assert second["status"] == "proposed" and proposal(owner, second["id"])["state"] == "pending"
    limits = [entry["text"] for entry in owner.get(f"/api/infrastructure/incidents/{incident['id']}").json()["entries"] if entry["kind"] == "limits"]
    assert any("ein zweites Mal ist nicht erlaubt" in text for text in limits)


def test_weckt_dich_breaks_the_quiet_hours_only_when_set_and_not_settled(monkeypatch, target, rust_server, tmp_path):
    from fastapi.testclient import TestClient
    from gateway_app import app
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = administrator()
    (mail,) = systems(owner, target, "mail-01")
    hour = datetime.now(timezone.utc).hour
    # Quiet hours now, in UTC.
    with connection() as db:
        db.execute("INSERT INTO notification_preferences(user_id,delivery) VALUES(%s,%s::jsonb) ON CONFLICT(user_id) DO UPDATE SET delivery=excluded.delivery",
                   (user["id"], '{"timezone":"UTC","quiet_from":%d,"quiet_until":%d,"modes":{"problem":"immediate"}}' % (hour, (hour + 2) % 24)))
    made = owner.post(f"/api/infrastructure/systems/{mail['id']}/event-key", json={}).json()
    remote, headers = TestClient(app), {"Authorization": "Bearer " + made["token"]}

    def incident(name):
        assert remote.post(urlsplit(made["url"]).path, headers=headers, json={"id": name, "event": name}).status_code == 202
        with connection() as db:
            row = db.execute("SELECT id FROM infrastructure_incidents WHERE user_id=%s AND state='open'", (user["id"],)).fetchone()
            db.execute("UPDATE infrastructure_incidents SET opened=now()-interval '16 minutes' WHERE id=%s", (row["id"],))
        return row["id"]

    def woken(identity):
        return [n for n in notices(user) if n["source_key"] == f"infrastructure-incident-wake:{identity}"]

    # Off by default: the quiet hours hold for the Störfall's Mitteilung, nothing wakes.
    first = incident("a-1")
    native_worker.routine_tick()
    assert woken(first) == []
    with connection() as db:
        held = db.execute("SELECT push_after>now()+interval '30 minutes' AS later FROM notifications WHERE user_id=%s AND source_key=%s",
                          (user["id"], f"infrastructure-incident:{first}")).fetchone()
    assert held["later"] is True
    # Only the person sets it, in the browser; then a Störfall not settled in 15 minutes wakes, at once.
    assert device(owner).post(f"/api/infrastructure/systems/{mail['id']}/wake", json={"wake": True}).status_code in (401, 403)
    assert owner.post(f"/api/infrastructure/systems/{mail['id']}/wake", json={"wake": True}).status_code == 200
    assert page(owner)["systems"][0]["wake"] is True
    native_worker.routine_tick()
    (wake,) = woken(first)
    assert (wake["kind"], wake["attention"], wake["push_mode"]) == ("problem", True, "immediate")
    with connection() as db:
        now = db.execute("SELECT push_after<=now() AS due FROM notifications WHERE user_id=%s AND source_key=%s",
                         (user["id"], f"infrastructure-incident-wake:{first}")).fetchone()
    assert now["due"] is True
    entries = owner.get(f"/api/infrastructure/incidents/{first}").json()["entries"]
    assert entries[-1]["text"].startswith("An dich, Dringlichkeit „Weckt dich“")
    native_worker.routine_tick()
    assert len(woken(first)) == 1                                  # once
    owner.post(f"/api/infrastructure/incidents/{first}/close", json={}).raise_for_status()
    assert woken(first)[0]["resolved"] is True
    # Set for a group instead: the same; but a Störfall settled within the 15 minutes wakes nobody.
    owner.post(f"/api/infrastructure/systems/{mail['id']}/wake", json={"wake": False}).raise_for_status()
    owner.post(f"/api/infrastructure/systems/{mail['id']}/general", json={"location": "", "kind": "server", "groups": ["Mail"]}).raise_for_status()
    assert owner.post("/api/infrastructure/groups/wake", json={"group": "Nirgends", "wake": True}).status_code == 404
    assert owner.post("/api/infrastructure/groups/wake", json={"group": "Mail", "wake": True}).status_code == 200
    assert page(owner)["wake_groups"] == ["Mail"]
    second = incident("a-2")
    with connection() as db:
        db.execute("INSERT INTO infrastructure_incident_entries(incident_id,user_id,kind,text,mark) VALUES(%s,%s,'check','mail-01 antwortet.','ok')",
                   (second, user["id"]))
    native_worker.routine_tick()
    assert woken(second) == []
