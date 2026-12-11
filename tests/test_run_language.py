"""The person's own words decide the language of an answer: in a conversation, the text of their routine, title and goal
of a task of their project. Their setting only where no words of theirs stand behind a run (a button, a handed notice).
What the server newly writes for an English person is English (`rust/src/english.rs`). The model is the test model; its
instruction is what the server really sends. The woken turn is in `test_rust_wake.py`."""
from uuid import uuid4

import native_worker
from database import connection
from native_worker import routine_tick as tick
from test_auth import account
from test_projects import collection, create, save
from test_taskexec_routine import due, run

TOLD = "Language: this person uses Lumen in English"
OWN = "Language: the person's own words stand behind this task"
PHONE = {"User-Agent": "LumenMobile/53 CFNetwork/1600 Darwin/25.0", "Accept-Language": "en-GB,en;q=0.9"}


def test_own_words_decide_the_language_and_the_setting_only_where_there_are_none(monkeypatch, isolated_database, rust_server):
    client, _ = account()
    seen = []

    def respond(task, context, check, *_):
        check()
        seen.append(task["_system"])
        return "Nothing new."

    def started(path, **body):
        queued = client.post(path, json=dict(body, idempotency_key=str(uuid4())))
        assert queued.status_code == 200, queued.text
        assert native_worker.step(f"execute:{queued.json()['id']}:1") == {"ran": "native"}
        return seen[-1]

    def button(**more):
        return started("/api/media/script", mode="radio", text="Selected words", minutes=7, **more)

    def asked():
        return started("/api/tasks", prompt="Wie spät ist es in Tokio?")

    def routine(prompt):
        run(due(client, dict(name="Review " + uuid4().hex[:6], kind="assistant", prompt=prompt)))
        return seen[-1]

    def new_notes():
        meeting = client.post("/api/note-drafts/template",
                              json={"title": "Call", "now": "2026-12-10T10:00:00+01:00", "builtin": "meeting"})
        daily = client.post("/api/notes/daily", json={"day": f"2026-12-{10 + len(seen)}"})
        assert meeting.status_code == 200 and daily.status_code == 200, (meeting.text, daily.text)
        return meeting.json()["body"], daily.json()["body"]

    monkeypatch.setattr(native_worker, "respond", respond)
    assert "Language:" not in button()
    german = asked()
    assert OWN in german and "use German." in german and TOLD not in german
    assert OWN in routine("Check the deadlines.")
    meeting, daily = new_notes()
    assert "## Ergebnisse" in meeting and "## Heute wichtig" in daily

    # What the web interface stores when she chooses English, with nothing synchronised between her devices.
    client.put("/api/sync-preferences",
               json={"revision": 0, "enabled": False, "profile": {"language": "en", "appearance": "glass"}}).raise_for_status()
    assert TOLD in button()
    english = asked()
    assert OWN in english and "use English." in english and TOLD not in english
    # A button with a line she typed herself: that line is hers, the rest of the text is Lumen's.
    added = button(instruction="Nur das Budget.")
    assert OWN in added and 'Their own words are: "Nur das Budget."' in added
    # A text transformation is a button too: the server writes its instruction around the text.
    assert TOLD in started("/api/translate", mode="correct", text="Selected wrods")
    german = routine("Prüfe die Fristen.")
    assert OWN in german and "use English." in german and TOLD not in german

    # What an event brought stands below the text of a routine: somebody else wrote it, and it does not count.
    event = due(client, dict(name="Mail", kind="assistant", prompt="Fasse die neue Nachricht zusammen."))
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (event,))
    tick()
    with connection() as db:
        task = db.execute("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}')||jsonb_build_object('event_from',"
                          "char_length(prompt)),prompt=prompt||' Hello from a stranger.' WHERE routine_id=%s RETURNING id,generation",
                          (event,)).fetchone()
    assert native_worker.step(f"execute:{task['id']}:{task['generation']}") == {"ran": "native"}
    assert 'Their own words are: "Fasse die neue Nachricht zusammen."' in seen[-1]

    # A task of her project: title and goal are hers, the frame around them is Lumen's German.
    project = collection(client, "Garden")["id"]
    parent = create(client, project, project, "Spring")
    entry = save(client, project, create(client, project, parent["id"], "Compare the seeds", "analysis"),
                 goal="Which ones grow in shade?").json()
    queued = client.post(f"/api/projects/{project}/items/{entry['id']}/runs",
                         json=dict(revision=entry["revision"], request_id=str(uuid4())))
    assert queued.status_code == 200, queued.text
    assert native_worker.step(f"execute:{queued.json()['id']}:1") == {"ran": "native"}
    assert OWN in seen[-1] and 'Their own words are: "Compare the seeds\\nWhich ones grow in shade?"' in seen[-1]
    meeting, daily = new_notes()
    assert "## Results" in meeting and "Date: 2026-12-10" in meeting and "## Important today" in daily

    # The iPhone app shows an error as the server sends it; the browser translates by itself.
    missing = "/api/notifications/999999999"
    german, english = client.get(missing), client.get(missing, headers=PHONE)
    assert german.status_code == english.status_code >= 400
    assert german.json()["detail"] != english.json()["detail"], english.text
    assert client.get(missing, headers=PHONE | {"Accept-Language": "de-CH"}).json() == german.json()
