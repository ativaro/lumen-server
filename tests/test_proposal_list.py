"""Zielbild, Punkt 4 und 7: Die offenen Merkvorschläge der Person stehen an einer Stelle (`GET /api/memory/review`, der
Dialog „Gedächtnis-Einträge prüfen“), gleich aus welchem Lauf sie kommen, und jeder Vorschlag wartet sieben Tage auf ihr Ja
(Entscheidung 8; `server/migrations/276_proposals_wait_a_week.sql`).

Das Modell ist über die Debug-Naht der Engine geskriptet; Routine-Uhr, Rechte, Belege und Fristen sind die echten."""
from datetime import timedelta

import pytest

import native_worker
from accounts import no_quiet
from database import connection
from test_auth import account
from test_proposals import proposal
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_taskexec import note, submit

# `STALE` in rust/src/proposal_decision.rs: what the person reads where the memory is no longer the proposed one.
STALE = ("Der Gedächtnis-Eintrag wurde seit diesem Vorschlag geändert, gelöscht oder Lumen entzogen. Er lässt sich nicht mehr "
         "erlauben. Lehne ihn ab und bitte Lumen bei Bedarf um einen neuen.")


@pytest.fixture
def model(monkeypatch, tmp_path, isolated_database, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr(native_worker, "run", lambda *_: "Fertig.")


def legacy(client, task, **body):
    """Reproduce a pre-existing card through the general proposal API."""
    response = client.post(f"/api/tasks/{task['id']}/proposals", json=body)
    response.raise_for_status()
    return task


def person():
    client, user = account()
    no_quiet(client)
    current = client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences", json={**current, "enabled": True}).raise_for_status()
    return client, user


def finished(identity):
    native_worker.execute(str(identity))
    with connection() as db:
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()
    assert task["state"] == "completed", task["error"]
    return task


def conversation_run(client, **arguments):
    return legacy(client, finished(submit(client, "Merk dir das.", tools=True)), **arguments)


def routine_run(client, **arguments):
    """A run nobody watches, started by the routine clock."""
    routine = client.post("/api/routines", json=dict(name="Wache", kind="assistant", prompt="Sieh nach.")).json()
    client.patch("/api/routines/" + routine["id"], json=dict(enabled=True, revision=routine["revision"])).raise_for_status()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine["id"],))
    native_worker.routine_tick()
    with connection() as db:
        identity = db.execute("SELECT id FROM tasks WHERE routine_id=%s", (routine["id"],)).fetchone()["id"]
    task = finished(identity)
    assert task["watched"] is False
    return legacy(client, task, **arguments)


def review(server, client, **params):
    response = server.get("/api/memory/review", params=params, headers=auth(client))
    assert response.status_code == 200, response.text
    return response.json()


def decide(server, client, row, allow=True):
    if allow:
        return server.post(f"/api/proposals/{row['id']}/approve", headers=auth(client), json={})
    return server.delete(f"/api/proposals/{row['id']}", headers=auth(client))


def later(row, hours):
    """The test clock: the proposal is `hours` older."""
    with connection() as db:
        db.execute("UPDATE proposals SET created=created-make_interval(hours=>%s),expires=expires-make_interval(hours=>%s) WHERE id=%s",
                   (hours, hours, row["id"]))


def memories(client):
    return [row["title"] for row in client.get("/api/documents", params=dict(kind="memory")).json()]


def at_task(client, task):
    response = client.get(f"/api/tasks/{task['id']}/proposals")
    assert response.status_code == 200, response.text
    return response.json()


def test_every_proposal_waits_seven_days(model, rust_server):
    client, user = person()
    talk = conversation_run(client, title="Zahnarzt", body="Mein Zahnarzt ist Dr. Quellmann.")
    changed = proposal(client, user, note(client, "Plan", "Erste Fassung", ai_allowed=True))
    row, = at_task(client, talk)
    with connection() as db:
        held = db.execute("SELECT expires-created AS wait FROM proposals").fetchall()
    # The one default: for the memory and for a note alike.
    assert [item["wait"] for item in held] == [timedelta(days=7)] * 2
    later(row, 25)
    later(changed, 7 * 24)
    assert decide(rust_server, client, row).status_code == 200 and memories(client) == ["Zahnarzt"]
    lapsed = decide(rust_server, client, changed)
    assert lapsed.status_code == 409 and lapsed.json()["detail"] == "Vorschlag ist abgelaufen oder bereits abgeschlossen."


def test_proposals_of_a_conversation_and_of_a_routine_stand_in_one_list(model, rust_server):
    client, user = person()
    talk = conversation_run(client, title="Zahnarzt", body="Mein Zahnarzt ist Dr. Quellmann.")
    wake = routine_run(client, title="Router", body="Der Router steht im Flur.")
    # A proposal for a note stays at its task: it is no memory proposal.
    proposal(client, user, note(client, "Plan", "Erste Fassung", ai_allowed=True))

    listed = review(rust_server, client)
    rows = listed["proposals"]
    # What lapses first stands first.
    assert [(row["title"], row["task_id"]) for row in rows] == [("Zahnarzt", str(talk["id"])), ("Router", str(wake["id"]))]
    assert listed["waiting"] == 2 and all(row["state"] == "pending" and not row["expired"] for row in rows)
    # The count alone, as the page polls it.
    counted = review(rust_server, client, include_items=False)
    assert counted["waiting"] == 2 and counted["proposals"] == []

    stranger, other = person()
    nothing = review(rust_server, stranger)
    assert nothing["proposals"] == [] and nothing["waiting"] == 0
    assert decide(rust_server, stranger, rows[0]).status_code == 404
    assert decide(rust_server, stranger, rows[0], allow=False).status_code == 404

    for row in rows:
        later(row, 25)
    assert review(rust_server, client)["waiting"] == 2
    allowed = decide(rust_server, client, rows[0])
    assert allowed.status_code == 200 and memories(client) == ["Zahnarzt"], allowed.text

    later(rows[1], 7 * 24 - 25)
    assert review(rust_server, client)["proposals"] == []
    lapsed = decide(rust_server, client, rows[1])
    assert lapsed.status_code == 409 and lapsed.json()["detail"] == "Vorschlag ist abgelaufen oder bereits abgeschlossen."
    assert memories(client) == ["Zahnarzt"]


@pytest.mark.parametrize("operation", ["remember", "forget"])
def test_a_proposal_for_an_older_memory_is_refused_in_words_the_person_understands(model, rust_server, operation):
    client, _ = person()
    held = client.post("/api/documents", json=dict(kind="memory", title="Zahnarzt", body="Dr. Alt", confirmed=True)).json()
    talk = conversation_run(client, operation=operation, document_id=held["id"], document_revision=held["revision"],
                            title="Zahnarzt", body="Dr. Neu" if operation == "remember" else "")
    row, = at_task(client, talk)
    client.patch("/api/documents/" + held["id"], json=dict(revision=held["revision"], title="Zahnarzt", body="Dr. Selbst",
                                                           confirmed=True)).raise_for_status()
    refused = decide(rust_server, client, row)
    assert refused.status_code == 409 and refused.json()["detail"] == STALE, refused.text
    assert client.get("/api/documents/" + held["id"]).json()["body"] == "Dr. Selbst"
    # It still waits, so that she can decline it.
    assert [item["id"] for item in review(rust_server, client)["proposals"]] == [row["id"]]
    assert decide(rust_server, client, row, allow=False).status_code == 200
    assert review(rust_server, client)["proposals"] == []


@pytest.mark.parametrize("allow, removed", [(True, False), (False, False), (True, True)])
def test_inbox_memory_decision_from_review(model, rust_server, monkeypatch, tmp_path, allow, removed):
    """A proposal created by the Inbox run can be decided in the owner's memory review."""
    from uuid import uuid4
    from test_inbox import setup

    owner, _, _ = setup(monkeypatch, tmp_path)
    prefs = owner.get("/api/memory/preferences").json()
    owner.put("/api/memory/preferences", json={**prefs, "enabled": True, "learn": True, "solutions": True}).raise_for_status()
    scope = {"area": "preferences"}
    if removed:
        identity = str(uuid4())
        owner.post("/api/inbox/contacts", json={"id": identity, "name": "Test", "email": "test@example.invalid"}).raise_for_status()
        scope = {"area": "contacts", "resource": identity}
    started = owner.post("/api/inbox/chat", json={
        **scope, "operation_id": str(uuid4()), "prompt": "Merk dir die Anleitung zur Farbauswahl."
    })
    assert started.status_code == 200, started.text
    task = finished(started.json()["id"])
    # Fixture for a pending guide written by an earlier release, before direct saves.
    with connection() as db:
        db.execute("""INSERT INTO proposals(id,task_id,data_owner,author_id,document_revision,title,body,before,memory_meta,operation)
            SELECT %s,id,data_owner,actor_id,0,'Farbe','Bei der Farbauswahl zuerst Blau prüfen.','{}',
            '{"kind":"solution"}','remember' FROM tasks WHERE id=%s""", (uuid4(), task["id"]))
    [row] = review(rust_server, owner)["proposals"]
    assert row["task_id"] == str(task["id"])
    stranger, _ = person()
    assert decide(rust_server, stranger, row, allow).status_code == 404
    assert memories(owner) == []
    if removed:
        with connection() as db:
            db.execute("DELETE FROM inbox_contacts WHERE id=%s", (identity,))
        assert decide(rust_server, owner, row, allow).status_code == 404
        assert memories(owner) == []
        return
    response = decide(rust_server, owner, row, allow)
    assert response.status_code == 200, response.text
    assert memories(owner) == (["Farbe"] if allow else [])
    assert review(rust_server, owner)["waiting"] == 0
    assert decide(rust_server, owner, row, allow).status_code == 409
