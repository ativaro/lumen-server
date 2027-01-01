"""Notes and the Infrastructure app: a task's note is listed in the app, not in Notes, and the change log of a
system's note says what was done there."""
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

import native_worker
from accounts import no_quiet
from database import connection
from gateway_app import app
from test_auth import account
from test_infrastructure import (administrator, call, enter_ssh, guide, judged, order, run, value,
                                 target as target)  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_database")


def titles(client, query=""):
    rows = client.get("/api/documents?kind=note" + query)
    assert rows.status_code == 200, rows.text
    return sorted(row["title"] for row in rows.json())


def collection(client, query=""):
    row, = [row for row in client.get("/api/note-collections" + query).json() if row["name"] == "Infrastruktur"]
    return row["count"], row.get("app_tasks", 0)


def log(client, system):
    note = system["notes"][0]
    return client.get("/api/documents/" + note["id"]).json()["body"].split("## Änderungsprotokoll", 1)[1]


def checked(monkeypatch, client, system, grade="ok"):
    """A run that assesses the system completely, ended by the worker."""
    def respond(task, context, check, progress):
        items = judged(system["id"])
        items[2]["grade"] = grade
        value(call(task["_native"], "lumen_infrastructure_record", {"items": items}, 100))
        check()
        return "Geprüft."

    monkeypatch.setattr(native_worker, "respond", respond)
    started = order(client, "system-pruefen", [system["id"]])
    assert started.status_code == 200, started.text
    _, task = run(started.json()["id"])
    assert task["state"] == "completed", task["error"]


def entered(target):
    owner, user = administrator()
    assert enter_ssh(owner, target, "alpha")[1].status_code == 200
    return owner, user, owner.get("/api/infrastructure").json()["systems"][0]


def test_a_task_is_listed_in_the_app_and_not_in_notes_while_every_other_reader_keeps_it(target):
    owner, _, system = entered(target)
    task = guide({"systems": [system]}, "Kennenlernen")
    owner.post("/api/documents", json=dict(kind="note", title="Merkzettel", body="Ohne System.", collection="Infrastruktur",
                                           ai_allowed=True)).raise_for_status()
    everything = ["Kennenlernen", "Merkzettel", "alpha"]
    assert titles(owner) == titles(owner, "&collection=Infrastruktur") == everything
    assert titles(owner, "&tasks=app") == titles(owner, "&tasks=app&collection=Infrastruktur") == ["Merkzettel", "alpha"]
    # A search finds it, and it opens.
    assert titles(owner, "&tasks=app&q=uname") == ["Kennenlernen"]
    assert owner.get("/api/documents/" + task["id"]).status_code == 200
    assert collection(owner) == (3, 0) and collection(owner, "?tasks=app") == (2, 1)
    # A device that synchronizes sees nothing vanish.
    device = owner.post("/api/devices", json=dict(name="Notes", capabilities=["notes"])).json()
    paired = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    assert sorted(row["title"] for row in paired.get("/bridge/notes").json()["items"] if not row["deleted"]) == everything
    # The app is not open to a session without its area; nothing leaves the list there.
    stranger, _ = account()
    assert titles(stranger, "&tasks=app") == []
    # Without the system it is no task of the app any more, so Notes lists it again.
    assert owner.delete("/api/infrastructure/systems/" + system["id"]).status_code == 200
    assert titles(owner, "&tasks=app") == everything


def test_the_note_of_a_system_names_its_tasks_to_the_owner_only(target):
    owner, _, system = entered(target)
    profile, task = system["notes"]
    shown = owner.get(f"/api/documents/{profile['id']}/system").json()
    assert shown == {"id": system["id"], "name": "alpha",
                     "tasks": [{"id": task["id"], "name": "Kennenlernen", "state": "approved"}]}
    assert owner.get(f"/api/documents/{task['id']}/system").json() is None
    stranger, _ = account()
    assert stranger.get(f"/api/documents/{profile['id']}/system").json() is None


def test_every_finished_check_leaves_one_line_and_an_unchanged_one_only_once_a_day(monkeypatch, target):
    owner, user, system = entered(target)
    no_quiet(user)
    checked(monkeypatch, owner, system)
    line = "- Stabilität: in Ordnung · Performance: in Ordnung · Sicherheit: in Ordnung"
    assert log(owner, system).count("· Geprüft\n") == 1 and line in log(owner, system)
    assert "Gelesen." not in log(owner, system)
    checked(monkeypatch, owner, system)
    assert log(owner, system).count("· Geprüft\n") == 1
    checked(monkeypatch, owner, system, "notice")
    assert log(owner, system).count("· Geprüft\n") == 2 and "Sicherheit: Hinweis" in log(owner, system)
    checked(monkeypatch, owner, system)
    assert log(owner, system).count("· Geprüft\n") == 3
    # The next day the same result stands again.
    note = system["notes"][0]["id"]
    with connection() as db:
        db.execute("UPDATE documents SET body=regexp_replace(body,'### \\d{4}-\\d\\d-\\d\\d','### 2000-01-01','g'),revision=revision+1 WHERE id=%s", (note,))
    checked(monkeypatch, owner, system)
    assert log(owner, system).count("· Geprüft\n") == 4


def test_a_full_note_fails_nothing_and_the_owner_is_told_once(monkeypatch, target):
    owner, user, system = entered(target)
    no_quiet(user)
    note = owner.get("/api/documents/" + system["notes"][0]["id"]).json()
    body = note["body"] + "x" * (199_990 - len(note["body"]))
    owner.patch("/api/documents/" + note["id"], json=dict(title=note["title"], body=body, revision=note["revision"])).raise_for_status()
    checked(monkeypatch, owner, system)
    checked(monkeypatch, owner, system, "notice")
    assert "Geprüft" not in log(owner, system)
    with connection() as db:
        told = db.execute("SELECT title,body,resolved FROM notifications WHERE user_id=%s AND source_key=%s",
                          (user["id"], "infrastructure-log:" + system["id"])).fetchall()
    assert len(told) == 1 and "alpha" in told[0]["title"] and "200 000" in told[0]["body"]
    assert owner.get("/api/infrastructure").status_code == 200


def test_a_plan_that_never_reported_back_is_entered_also_when_a_member_looks(target):
    owner, user, system = entered(target)
    member, other = account()
    owner.post("/api/infrastructure/shares", json=dict(email=other["email"], role="read")).raise_for_status()
    with connection() as db:
        db.execute("INSERT INTO infrastructure_proposals(id,user_id,system_id,note_id,hash,guide,command,line,reason,state,decided,started,steps) "
                   "VALUES(%s,%s,%s,%s,%s,'Wartung','x','x','x','executing',now(),now()-interval '13 minutes',%s)",
                   (uuid4(), user["id"], system["id"], uuid4(), "0" * 64, Jsonb([{"kind": "changes", "state": "running"}])))
    assert member.get(f"/api/infrastructure?owner={user['id']}").status_code == 200
    entry = log(owner, system)
    assert "· Wartung\n" in entry and "Ausgang: unklar. Die Ausführung hat sich nicht zurückgemeldet." in entry and "Prüfe das System" in entry
    member.get(f"/api/infrastructure?owner={user['id']}")
    assert log(owner, system).count("Ausgang:") == 1


def test_a_proposal_for_the_profile_of_the_same_run_still_applies_after_the_check_entry(monkeypatch, target):
    owner, user, system = entered(target)
    no_quiet(user)
    profile = system["notes"][0]["id"]

    def respond(task, context, check, progress):
        native = task["_native"]
        note = value(call(native, "lumen_notes_read", {"id": profile}, 90))
        body = note["body"].replace("## Änderungsprotokoll", "- Produkt: Probe 1\n\n## Änderungsprotokoll")
        value(call(native, "lumen_notes_propose_edit", dict(id=profile, revision=note["revision"], title=note["title"], body=body, reason="r"), 91))
        value(call(native, "lumen_infrastructure_record", {"items": judged(system["id"])}, 92))
        check()
        return "Geprüft."

    monkeypatch.setattr(native_worker, "respond", respond)
    _, task = run(order(owner, "system-pruefen", [system["id"]]).json()["id"])
    assert task["state"] == "completed", task["error"]
    with connection() as db:
        proposal = db.execute("SELECT id FROM proposals WHERE document_id=%s", (profile,)).fetchone()["id"]
    approved = owner.post(f"/api/proposals/{proposal}/approve", json={})
    assert approved.status_code == 200, approved.text
    body = owner.get("/api/documents/" + profile).json()["body"]
    assert "- Produkt: Probe 1" in body and "· Geprüft\n" in body


def test_a_report_that_names_a_system_in_a_heading_stays_in_notes(target):
    owner, user, system = entered(target)
    report = owner.post("/api/documents", json=dict(kind="note", title="Abschlussbericht 01.01.2027: Platte", body="## alpha\nVoll.\n",
                                                    collection="Infrastruktur", ai_allowed=True)).json()
    with connection() as db:
        db.execute("INSERT INTO infrastructure_incidents(id,user_id,title,systems,urgency,note_id) VALUES(%s,%s,'Platte',%s,'notice',%s)",
                   (uuid4(), user["id"], [UUID(system["id"])], report["id"]))
    assert report["title"] in titles(owner, "&tasks=app")


def test_the_notice_about_a_full_log_is_the_owners_alone(monkeypatch, target):
    owner, user, system = entered(target)
    member, other = account()
    no_quiet(user)
    owner.post("/api/infrastructure/shares", json=dict(email=other["email"], role="manage", notify=True)).raise_for_status()
    note = owner.get("/api/documents/" + system["notes"][0]["id"]).json()
    owner.patch("/api/documents/" + note["id"], json=dict(title=note["title"], body=note["body"] + "x" * (199_990 - len(note["body"])),
                                                          revision=note["revision"])).raise_for_status()
    checked(monkeypatch, owner, system)
    with connection() as db:
        told = db.execute("SELECT user_id FROM notifications WHERE source_key=%s", ("infrastructure-log:" + system["id"],)).fetchall()
    assert [row["user_id"] for row in told] == [user["id"]]


def test_an_unchanged_check_does_not_settle_the_notice_that_nothing_fits(monkeypatch, target):
    owner, user, system = entered(target)
    no_quiet(user)
    checked(monkeypatch, owner, system)
    note = owner.get("/api/documents/" + system["notes"][0]["id"]).json()
    body = note["body"].replace("## Steckbrief", "## Steckbrief\n" + "x" * (199_990 - len(note["body"]) - 1))
    owner.patch("/api/documents/" + note["id"], json=dict(title=note["title"], body=body, revision=note["revision"])).raise_for_status()

    def open_notices():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM notifications WHERE source_key=%s AND NOT resolved",
                              ("infrastructure-log:" + system["id"],)).fetchone()["n"]

    checked(monkeypatch, owner, system, "notice")
    assert open_notices() == 1
    checked(monkeypatch, owner, system)
    assert open_notices() == 1
