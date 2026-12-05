"""Zielbild, Punkt 4 und 7: Die offenen Merkvorschläge der Person stehen an einer Stelle (`GET /api/memory/review`, der
Dialog „Erinnerungen prüfen“), gleich aus welchem Lauf sie kommen, und jeder Vorschlag wartet sieben Tage auf ihr Ja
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
from test_taskexec_tools import call, value

# `STALE` in rust/src/proposal_decision.rs: what the person reads where the memory is no longer the proposed one.
STALE = ("Die Erinnerung wurde seit diesem Vorschlag geändert, gelöscht oder Lumen entzogen. Er lässt sich nicht mehr "
         "erlauben. Lehne ihn ab und bitte Lumen bei Bedarf um einen neuen.")


@pytest.fixture
def model(monkeypatch, tmp_path, isolated_database, rust_server):
    """The next run of the worker calls the one tool its test puts here."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    calls = []

    def script(task, context, check, *args):
        value(call(task["_native"], *calls.pop(), 2))
        return "Zur Prüfung vorgelegt."

    monkeypatch.setattr(native_worker, "run", script)
    return calls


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


def conversation_run(client, model, tool, **arguments):
    model.append((tool, arguments))
    return finished(submit(client, "Merk dir das.", tools=True))


def routine_run(client, model, tool, **arguments):
    """A run nobody watches, started by the routine clock."""
    model.append((tool, arguments))
    routine = client.post("/api/routines", json=dict(name="Wache", kind="assistant", prompt="Sieh nach.")).json()
    client.patch("/api/routines/" + routine["id"], json=dict(enabled=True, revision=routine["revision"])).raise_for_status()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine["id"],))
    native_worker.routine_tick()
    with connection() as db:
        identity = db.execute("SELECT id FROM tasks WHERE routine_id=%s", (routine["id"],)).fetchone()["id"]
    task = finished(identity)
    assert task["watched"] is False
    return task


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
    talk = conversation_run(client, model, "lumen_memory_propose", title="Zahnarzt", body="Mein Zahnarzt ist Dr. Quellmann.")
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
    talk = conversation_run(client, model, "lumen_memory_propose", title="Zahnarzt", body="Mein Zahnarzt ist Dr. Quellmann.")
    wake = routine_run(client, model, "lumen_memory_propose", title="Router", body="Der Router steht im Flur.")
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


@pytest.mark.parametrize("tool", ["lumen_memory_propose", "lumen_memory_forget"])
def test_a_proposal_for_an_older_memory_is_refused_in_words_the_person_understands(model, rust_server, tool):
    client, _ = person()
    held = client.post("/api/documents", json=dict(kind="memory", title="Zahnarzt", body="Dr. Alt", confirmed=True)).json()
    arguments = dict(id=held["id"], revision=held["revision"])
    if tool == "lumen_memory_propose":
        arguments.update(title="Zahnarzt", body="Dr. Neu")
    talk = conversation_run(client, model, tool, **arguments)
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
