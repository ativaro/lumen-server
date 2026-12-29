"""Her yes to what a run held wakes its conversation once, with what became of each step (`wake::allowed`).

A run that holds a change ends its answer ("this waits until she allows it", `acts::hold`), so when she allows it the run is
over: nothing tells the conversation that the step was made, and its last answer still says it waits. The yes of a card
(one `decision` per step) starts one turn of the conversation, the way a wake does, once the last step of the card is
answered or her time to answer ran out. What she allowed is made first and only then told, and what she
declined is told as not done; what was made at once without asking (`acts::hold`, a level of „ohne Rückfrage“) wakes nothing.
A woken turn that holds a change waits for her yes like any other, but two unanswered cards cannot start an endless chain."""
import json
import socket
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest

import native_worker
import tool_dispatch
from accounts import no_quiet
from automation_policy_oracle import RUN
from database import connection
from native_worker import execute, running_task
from rust_tool_fixture import invoke
from test_chat import CHATS, group, ok, send, show, texts
from test_chat_lumen import asks_alone, claimed, parked, people, person, waiting  # noqa: F401
from test_chat_lumen import decide as answers
from test_chat_lumen import turns as chat_turns
from test_held_changes import decide, ended, folder_names, notes, others_words_read, steps, stored_file
from test_rust_mail_change import act, flags, revision, silent, writable
from test_rust_mail_change import step as mail_step
from test_rust_mail_folders import imap_server as imap_server  # noqa: F401
from test_rust_routine_news import filled, reference
from test_rust_routine_scheduler import clock as clock  # noqa: F401
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_taskexec_audio import media, recording, wav  # noqa: F401
from test_taskexec_tools import call, value

NAME = "lumen_media_transcribe"


def turns(run):
    """The turns of the conversation of this run, oldest first."""
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE conversation_id=%s ORDER BY created,id", (run["conversation_id"],)).fetchall()


def holds(run, name, arguments):
    assert tool_dispatch.invoke(run, name, arguments)["done"] is False


def card_with_lost_file(anna, run):
    """The file exists when the card is made and disappears before her answer."""
    file = stored_file(anna.account, "Alt.txt")
    holds(run, "lumen_drive_edit", dict(id=str(file["id"]), revision=file["revision"], action="rename", name="neu.txt"))
    holds(run, "lumen_drive_create_folder", dict(name="Ablage"))
    edit, folder = steps(anna, run)
    ended(run)
    with connection() as db:
        db.execute("DELETE FROM files WHERE id=%s", (file["id"],))
    return edit, folder


def model(monkeypatch, tmp_path, answer="Fertig."):
    """The scripted model: it records what it was asked and never reaches a real one."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    asked = []
    monkeypatch.setattr(native_worker, "respond", lambda task: asked.append(task["prompt"]) or answer)
    return asked


def test_her_yes_wakes_the_conversation_with_what_became_of_the_step(isolated_database, rust_server, media, people, monkeypatch, tmp_path):
    asked = model(monkeypatch, tmp_path, "Die Transkription läuft; du findest sie in Audio Studio.")
    anna, ben, _ = people
    file = recording(anna.client, wav())
    run = others_words_read(anna, ben)
    holds(run, NAME, dict(file_id=file))
    step, = steps(anna, run)
    ended(run)
    assert [turn["id"] for turn in turns(run)] == [run["id"]], "a waiting step wakes nothing"
    assert decide(anna, step)["state"] == "done"
    _, woken = turns(run)
    # The same conversation, after the turn that held the step; the text of it is Lumen's, nobody watches.
    assert (woken["parent_id"], woken["state"], woken["watched"], woken["asked"]) == (run["id"], "queued", False, False)
    assert woken["engine_trace"]["woken"] is True and woken["actor_id"] == run["actor_id"]
    with connection() as db:
        notices = db.execute("SELECT count(*) AS n FROM notifications").fetchone()["n"]
    native_worker.execute(str(woken["id"]))
    # It is told what became of the step, and that its earlier answer (that the step waits) no longer holds.
    [prompt] = asked
    assert NAME in prompt and "done" in prompt and "queued" in prompt and "no longer" in prompt, prompt
    # Nobody was told by a notice, and her conversation ends with the answer that the step was made.
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM notifications").fetchone()["n"] == notices
    answer = anna.client.get(f"/api/conversations/{run['conversation_id']}").json()
    assert (answer["id"], answer["result"]) == (str(woken["id"]), "Die Transkription läuft; du findest sie in Audio Studio.")
    # The page shows such a turn as the automatic continuation it is, and not its text as if she had written it.
    assert (answer["engine_trace"]["woken"], answer["lumens_text"], answer["parent_id"]) == (True, True, str(run["id"]))
    assert "woken" not in (ok(anna.client.get(f"/api/tasks/{run['id']}"))["engine_trace"] or {})
    # Later in the conversation it is told the same way among the earlier turns.
    earlier = ok(anna.client.get(f"/api/tasks/{woken['id']}/history"))
    assert [(row["id"], row["engine_trace"]) for row in earlier] == [(str(run["id"]), None), (str(woken["id"]), {"woken": True})]


def test_one_card_wakes_one_turn_which_knows_every_step_of_it(isolated_database, rust_server, people):
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    services = [dict(id=str(uuid.uuid4()), revision=1)]
    with connection() as db:
        db.execute("UPDATE tasks SET service_refs=%s::jsonb WHERE id=%s", (json.dumps(services), run["id"]))
    edit, folder = card_with_lost_file(anna, run)
    # The web sends one decision per step: the first leaves the card open, the last one answers it.
    assert decide(anna, edit)["state"] == "failed"
    assert len(turns(run)) == 1, "the card is not answered yet"
    assert decide(anna, folder)["state"] == "done"
    _, woken = turns(run)
    prompt = woken["prompt"]
    assert "lumen_drive_edit" in prompt and "not done: Datei nicht gefunden." in prompt and "lumen_drive_create_folder" in prompt and "Ablage" in prompt, prompt
    assert woken["parent_id"] == run["id"]
    # The turn keeps the services of the run whose order it goes on with.
    assert woken["service_refs"] == services
    # Once: a second yes to a step that is decided is refused, and nothing wakes again.
    assert anna.client.post(f"/api/acts/{folder['id']}/decision", json=dict(allow=True)).status_code == 409
    assert len(turns(run)) == 2


def test_her_no_wakes_the_conversation_too_and_is_told_as_not_done(isolated_database, rust_server, people, monkeypatch, tmp_path):
    asked = model(monkeypatch, tmp_path, "Gut, ich lasse es.")
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    holds(run, "lumen_drive_create_folder", dict(name="Nein"))
    step, = steps(anna, run)
    ended(run)
    assert decide(anna, step, allow=False)["state"] == "declined"
    _, woken = turns(run)
    # Her no is an answer like her yes: the earlier answer (that it waits) no longer holds, and nothing was made.
    assert (woken["parent_id"], woken["watched"], woken["asked"]) == (run["id"], False, False) and woken["engine_trace"]["woken"] is True
    prompt = woken["prompt"]
    assert "lumen_drive_create_folder" in prompt and "Nein" in prompt and "no longer" in prompt, prompt
    assert "declined" in prompt and "not done" in prompt and "propose" in prompt, prompt
    assert "made only now" not in prompt and "done, it answered" not in prompt, prompt
    # She can read the answer here even if nobody is watching.
    assert "She decided it herself in this conversation and can read your answer here" in prompt, prompt
    # Once: the decided step is not decided again, and nothing wakes a second time.
    assert anna.client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=False)).status_code == 409
    assert len(turns(run)) == 2
    native_worker.execute(str(woken["id"]))
    assert asked and "declined" in asked[0]
    # A folder was never made.
    assert folder_names(anna) == []


def test_a_card_with_a_yes_and_a_no_is_told_with_both_whichever_comes_last(isolated_database, rust_server, people):
    anna, ben, _ = people
    for names, first_allowed in ((("Abgelehnt", "Erlaubt"), False), (("Zuerst", "Zuletzt"), True)):
        run = others_words_read(anna, ben)
        for name in names:
            holds(run, "lumen_drive_create_folder", dict(name=name))
        first, second = steps(anna, run)
        ended(run)
        decide(anna, first, allow=first_allowed)
        assert len(turns(run)) == 1, "the card is not answered yet"
        decide(anna, second, allow=not first_allowed)
        _, told = turns(run)
        lines = {name: line for name in names for line in told["prompt"].split("\\n") if f"\\\"{name}\\\"" in line}
        allowed, declined = (names[0], names[1]) if first_allowed else (names[1], names[0])
        assert set(lines) == set(names), told["prompt"]
        assert "done" in lines[allowed] and "declined" not in lines[allowed] and "not done" not in lines[allowed], lines
        assert "declined" in lines[declined] and "not done" in lines[declined], lines
def test_what_she_allowed_is_found_from_the_woken_turn_she_lands_on_with_its_way_back(isolated_database, rust_server, people):
    """The page shows the way back at the turn it follows to (`TaskSteps`, `from`): it reads this turn, the step of the turn before and the way back."""
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    holds(run, "lumen_notes_create", dict(title="Zurueck", body="x"))
    step, = steps(anna, run)
    ended(run)
    assert decide(anna, step)["state"] == "done" and notes(anna) == ["Zurueck"]
    _, woken = turns(run)
    # What the page reads of the turn she lands on, also after a reload (`?task=`): it continues the turn that held the step.
    page = ok(anna.client.get(f"/api/tasks/{woken['id']}"))
    assert page["parent_id"] == str(run["id"]) and page["engine_trace"]["woken"] is True
    # The step is the turn before's, with its way back, and she takes it back from there.
    mine = [row for row in ok(anna.client.get("/api/acts")) if row["task_id"] == str(run["id"])]
    assert [(row["id"], row["state"], row["can_undo"]) for row in mine] == [(step["id"], "done", True)]
    assert ok(anna.client.post(f"/api/acts/{step['id']}/undo", json={}))["state"] == "undone"
    assert notes(anna) == [] and len(turns(run)) == 2, "taking it back wakes nothing"


def test_a_change_made_at_once_without_asking_wakes_nothing(isolated_database, rust_server):
    anna = person("Anna")
    ok(anna.client.put("/api/acts/levels", json=dict(revision=0, levels=dict(notes="unasked"))))
    ok(anna.client.put("/api/acts/levels", json=dict(revision=1, autonomous=True)))
    run = running_task(anna.account, watched=False, asked=False, tools_enabled=True)
    assert tool_dispatch.invoke(run, "lumen_notes_create", dict(title="Gleich", body="x"))["done"] is True
    step, = steps(anna, run)
    assert step["asked"] is False and step["state"] == "done"
    assert len(turns(run)) == 1


def test_a_woken_turn_that_holds_a_change_waits_like_any_other_until_she_answers(isolated_database, rust_server, people):
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    holds(run, "lumen_drive_create_folder", dict(name="Eins"))
    first, = steps(anna, run)
    ended(run)
    decide(anna, first)
    _, woken = turns(run)
    # The woken turn holds another change: it waits for her yes, and nothing starts by itself.
    working = claimed(woken["id"])
    holds(working, "lumen_notes_create", dict(title="Zwei", body="x"))
    second, = steps(anna, working)
    assert second["state"] == "proposed"
    ended(working)
    assert native_worker.routine_tick() == 0 and len(turns(run)) == 2
    decide(anna, second)
    assert [turn["parent_id"] for turn in turns(run)[1:]] == [run["id"], woken["id"]]


def test_a_conversation_that_cannot_go_on_makes_her_yes_no_error(isolated_database, rust_server, people):
    anna, ben, _ = people
    no_quiet(anna.client)

    def over(run):
        """This turn is over and the clock looks at what waits to tell her."""
        ended(run)
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE origin='lumen' AND ended IS NULL AND wake_conversation=%s", (run["conversation_id"],))
        native_worker.routine_tick()

    # Dismissed.
    gone = others_words_read(anna, ben)
    holds(gone, "lumen_drive_create_folder", dict(name="Weg"))
    step, = steps(anna, gone)
    ended(gone)
    with connection() as db:
        db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (gone["id"],))
    assert decide(anna, step)["state"] == "done"
    assert len(turns(gone)) == 1
    # Busy: she has asked something else since, and that turn still runs.
    busy = others_words_read(anna, ben)
    holds(busy, "lumen_drive_create_folder", dict(name="Spät"))
    step, = steps(anna, busy)
    ended(busy)
    later = running_task(anna.account, conversation_id=busy["conversation_id"], parent_id=busy["id"], tools_enabled=True)
    assert decide(anna, step)["state"] == "done"
    assert len(turns(busy)) == 2
    # It is told once that turn is over.
    over(later)
    assert len(turns(busy)) == 3 and "done" in turns(busy)[-1]["prompt"]
    # The run waits for her message on the same card (`tool_approval`): her yes goes on with that run, no second turn begins
    # while it is not over.
    card = others_words_read(anna, ben)
    holds(card, "lumen_drive_create_folder", dict(name="Karte"))
    step, = steps(anna, card)
    with connection() as db:
        db.execute("UPDATE tasks SET state='waiting_approval',lease_until=NULL WHERE id=%s", (card["id"],))
    assert decide(anna, step)["state"] == "done"
    assert len(turns(card)) == 1
    over(card)
    assert len(turns(card)) == 2


@pytest.mark.parametrize("change", [None, "pause", "edit"])
def test_a_routine_finishes_quietly_after_permission_unless_paused_or_changed(isolated_database, rust_server, people, change):
    """A routine continues after her answer in its own conversation. Its result stays there."""
    from test_tool_rights import routine_task

    anna, _, _ = people
    run = routine_task(anna.client, anna.account, asked=False)
    holds(run, "lumen_notes_create", dict(title="Still", body="x"))
    step, = steps(anna, run)
    ended(run)
    with connection() as db:
        if change == "pause":
            db.execute("UPDATE routines SET enabled=false WHERE id=%s", (run["routine_id"],))
        if change == "edit":
            db.execute("UPDATE routines SET revision=revision+1 WHERE id=%s", (run["routine_id"],))
        before = db.execute("SELECT count(*) AS n FROM notifications").fetchone()
    assert decide(anna, step)["state"] == ("failed" if change else "done")
    if change:
        assert len(turns(run)) == 1 and not wakes(run)
    else:
        _, continued = turns(run)
        assert "Finish now" in continued["prompt"] and not continued["watched"]
        with connection() as db:
            assert db.execute("SELECT count(*) AS n FROM notifications").fetchone() == before


def test_the_wake_of_her_yes_is_over_at_once_and_never_in_her_list(isolated_database, rust_server, people):
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    holds(run, "lumen_drive_create_folder", dict(name="Liste"))
    step, = steps(anna, run)
    ended(run)
    decide(anna, step)
    with connection() as db:
        rows = db.execute("SELECT id,origin,once,ended,wake_conversation FROM routines WHERE user_id=%s", (anna.id,)).fetchall()
    assert [(row["origin"], row["once"], row["wake_conversation"]) for row in rows] == [("lumen", True, run["conversation_id"])]
    assert rows[0]["ended"] is not None and ok(anna.client.get("/api/routines")) == []
    # What is over is not called active („Diagnose“).
    woken = ok(anna.client.get(f"/api/tasks/{turns(run)[-1]['id']}"))
    assert (woken["routine_enabled"], woken["routine_ended"]) == (False, True)


def stop(who, run):
    return ok(who.client.post(f"/api/tasks/{run['id']}/cancel"))


def wakes(run):
    with connection() as db:
        return db.execute("SELECT ended IS NOT NULL AS over FROM routines WHERE origin='lumen' AND wake_conversation=%s", (run["conversation_id"],)).fetchall()


def test_stopping_the_answer_discards_the_wake_that_waited(isolated_database, rust_server, people):
    anna, ben, _ = people
    no_quiet(anna.client)
    run = others_words_read(anna, ben)
    holds(run, "lumen_notes_create", dict(title="Bleibt", body="x"))
    step, = steps(anna, run)
    ended(run)
    # She has asked something else since, and that answer is still being written when she allows the step.
    later = running_task(anna.account, conversation_id=run["conversation_id"], parent_id=run["id"], tools_enabled=True)
    assert decide(anna, step)["state"] == "done"
    assert wakes(run) == [dict(over=False)]
    # It is due when she stops: discarded, the clock finds nothing to start.
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE origin='lumen' AND wake_conversation=%s", (run["conversation_id"],))
    stop(anna, later)
    assert wakes(run) == [dict(over=True)]
    native_worker.routine_tick()
    # Nothing is written by itself; the step she allowed stays made, and its card says so.
    assert len(turns(run)) == 2 and notes(anna) == ["Bleibt"]
    assert [row["state"] for row in steps(anna, run)] == ["done"]


def test_a_card_allowed_after_stopping_never_writes_the_conversation_on(isolated_database, rust_server, people):
    anna, ben, _ = people
    # The stopped answer is the one that holds the card.
    run = others_words_read(anna, ben)
    holds(run, "lumen_notes_create", dict(title="Selbst", body="x"))
    step, = steps(anna, run)
    stop(anna, run)
    # A stop ends what the run had prepared: it reads as declined, her yes is refused and nothing wakes the conversation.
    assert anna.client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True)).status_code == 409
    assert [row["state"] for row in steps(anna, run)] == ["declined"]
    assert len(turns(run)) == 1 and notes(anna) == [] and wakes(run) == []
    # A later answer of the same conversation is stopped while the card of an earlier one is still open.
    run = others_words_read(anna, ben)
    holds(run, "lumen_notes_create", dict(title="Danach", body="x"))
    step, = steps(anna, run)
    ended(run)
    later = running_task(anna.account, conversation_id=run["conversation_id"], parent_id=run["id"], tools_enabled=True)
    stop(anna, later)
    assert decide(anna, step)["state"] == "done"
    assert len(turns(run)) == 2 and wakes(run) == []


def test_a_spent_budget_holds_the_turn_back_like_every_automatic_run_and_it_starts_when_there_is_room(isolated_database, rust_server, people):
    anna, ben, _ = people
    no_quiet(anna.client)
    ok(anna.client.put("/api/automation-budget", json={"limit": 2 * RUN, "revision": 0}))
    run = others_words_read(anna, ben)
    holds(run, "lumen_drive_create_folder", dict(name="Spaeter"))
    step, = steps(anna, run)
    ended(run)
    for name in ("Counted", "Counted too"):
        own = ok(anna.client.post("/api/routines", json={"name": name, "kind": "assistant"}))
        ok(anna.client.patch("/api/routines/" + own["id"], json={"enabled": True, "revision": own["revision"]}))
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (own["id"],))
    now = datetime.now(timezone.utc)
    assert native_worker.routine_tick(now) == 2 and ok(anna.client.get("/api/automation-budget"))["remaining"] == 0
    # Her yes is made all the same; the turn that tells of it waits for room, as any wake does.
    assert decide(anna, step)["state"] == "done"
    assert len(turns(run)) == 1
    with connection() as db:
        waiting = db.execute("SELECT enabled,ended,next_run FROM routines WHERE origin='lumen' AND wake_conversation=%s", (run["conversation_id"],)).fetchone()
    assert waiting["enabled"] and waiting["ended"] is None and waiting["next_run"] > now + timedelta(hours=20)
    # While it waits it is a wake of Lumen's like any other: she sees it in her routines under the title of the conversation.
    own = [row for row in ok(anna.client.get("/api/routines")) if row["origin"] == "lumen"]
    assert [row["name"] for row in own] == [run["title"]]
    ok(anna.client.put("/api/automation-budget", json={"limit": 8 * RUN, "revision": 1}))
    assert native_worker.routine_tick(datetime.now(timezone.utc) + timedelta(seconds=5)) == 1
    _, woken = turns(run)
    assert woken["parent_id"] == run["id"] and "lumen_drive_create_folder" in woken["prompt"]
    assert [row for row in ok(anna.client.get("/api/routines")) if row["origin"] == "lumen"] == []


def private_run(anna, ben, name="Chatordner"):
    """A question she asked Lumen alone from a chat ("Nur ich"): it read the chat and held a change, and its answer waits for her yes."""
    chat = group(anna, ben)
    ok(send(ben, chat, "Bitte leg alles ab."))
    ok(asks_alone(anna, chat, "Lies den Chat und leg einen Ordner an."))
    ask = chat_turns(anna)[-1]
    run = claimed(ask["id"])
    assert run["conversation_id"] == ask["conversation_id"]
    tool_dispatch.invoke(run, "lumen_chat_read", dict(chat=chat))
    holds(run, "lumen_drive_create_folder", dict(name=name))
    step, = steps(anna, run)
    ended(run)
    return chat, run, step


def test_her_yes_in_her_lumen_window_of_a_chat_is_told_there_and_to_nobody_else(isolated_database, rust_server, people, monkeypatch, tmp_path):
    asked = model(monkeypatch, tmp_path, "Der Ordner ist angelegt.")
    anna, ben, _ = people
    chat, run, step = private_run(anna, ben)
    others = (texts(ben, chat), show(ben, chat)["runs"])
    assert decide(anna, step)["state"] == "done"
    _, woken = turns(run)
    assert woken["parent_id"] == run["id"] and woken["engine_trace"]["woken"] is True
    # The turn is hers in the window of the chat, bound to it as her question was; it is no message of the chat.
    with connection() as db:
        link = db.execute("SELECT chat_id,user_id,message_id FROM chat_runs WHERE task_id=%s", (woken["id"],)).fetchone()
    assert (str(link["chat_id"]), str(link["user_id"]), link["message_id"]) == (chat, anna.id, None)
    native_worker.execute(str(woken["id"]))
    assert asked
    # In the window it follows the answer that said "waits", as the automatic continuation, without the text Lumen wrote itself.
    earlier, later = show(anna, chat)["runs"]
    assert [earlier["task"], later["task"]] == [str(run["id"]), str(woken["id"])]
    assert (earlier["woken"], later["woken"]) == (False, True)
    assert (later["message"], later["question"], later["state"], later["result"]) == (None, None, "completed", "Der Ordner ist angelegt.")
    # Nobody else is told: nothing came into the chat, and the window is hers alone.
    assert (texts(ben, chat), show(ben, chat)["runs"]) == others
    # Her next question there continues from the answer she reads last.
    ok(anna.client.post(f"{CHATS}/{chat}/lumen", json=dict(key=str(uuid.uuid4()), prompt="Danke", after=str(woken["id"]))))
    assert chat_turns(anna)[-1]["parent_id"] == woken["id"]


def test_the_woken_turn_of_her_lumen_window_is_read_by_nobody_else_of_the_chat(isolated_database, rust_server, people, monkeypatch, tmp_path):
    """The turn, its text and the link that binds it to her window are hers: the others of the chat, and whoever is not
    in it, read no row of them (the database as each of them, not only the pages) and no message of the chat holds them."""
    model(monkeypatch, tmp_path, "Der Ordner ist angelegt.")
    anna, ben, cleo = people
    chat, run, step = private_run(anna, ben)
    others = show(ben, chat)["messages"]
    assert decide(anna, step)["state"] == "done"
    _, woken = turns(run)
    native_worker.execute(str(woken["id"]))
    assert ok(anna.client.get(f"/api/tasks/{woken['id']}"))["state"] == "completed"
    # The same reads find the turn for her, so the zeros below are no empty tables.
    with connection(anna.id) as db:
        for table, column in (("chat_runs", "task_id"), ("tasks", "id")):
            assert db.execute(f"SELECT count(*) AS n FROM {table} WHERE {column}=%s", (woken["id"],)).fetchone()["n"] == 1, table
    for other in (ben, cleo):
        assert other.client.get(f"/api/tasks/{woken['id']}").status_code == 404
        with connection(other.id) as db:
            for table, column, value in (("chat_runs", "task_id", woken["id"]), ("tasks", "id", woken["id"]),
                                         ("tasks", "conversation_id", run["conversation_id"]),
                                         ("routines", "wake_conversation", run["conversation_id"])):
                assert db.execute(f"SELECT count(*) AS n FROM {table} WHERE {column}=%s", (value,)).fetchone()["n"] == 0, (other.name, table, column)
            assert db.execute("SELECT count(*) AS n FROM chat_messages WHERE body LIKE '%decided it herself%' OR lumen").fetchone()["n"] == 0
    assert (show(ben, chat)["messages"], show(ben, chat)["runs"]) == (others, [])


def test_a_question_that_stands_in_the_chat_is_not_told_for_the_others_read_along(isolated_database, rust_server, people):
    anna, ben, _ = people
    chat, run, step = private_run(anna, ben)
    with connection() as db:
        message = db.execute("SELECT id FROM chat_messages WHERE chat_id=%s ORDER BY seq LIMIT 1", (chat,)).fetchone()["id"]
        db.execute("UPDATE chat_runs SET message_id=%s WHERE task_id=%s", (message, run["id"]))
    # Her yes is answered (what a run that others read along reaches is narrower: the step may end as it ends), and no turn follows.
    assert decide(anna, step)["state"] in ("done", "failed")
    assert len(turns(run)) == 1


def test_when_she_has_left_the_chat_her_yes_has_no_window_to_tell(isolated_database, rust_server, people):
    anna, ben, _ = people
    chat, run, step = private_run(anna, ben)
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{anna.id}"))
    assert decide(anna, step)["state"] == "done"
    assert len(turns(run)) == 1


def test_a_turn_held_back_by_the_budget_is_a_turn_of_her_window_when_the_clock_starts_it(isolated_database, rust_server, people):
    anna, ben, _ = people
    no_quiet(anna.client)
    ok(anna.client.put("/api/automation-budget", json={"limit": 2 * RUN, "revision": 0}))
    chat, run, step = private_run(anna, ben, "Spaeter")
    for name in ("Counted", "Counted too"):
        own = ok(anna.client.post("/api/routines", json={"name": name, "kind": "assistant"}))
        ok(anna.client.patch("/api/routines/" + own["id"], json={"enabled": True, "revision": own["revision"]}))
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (own["id"],))
    assert native_worker.routine_tick(datetime.now(timezone.utc)) == 2
    assert decide(anna, step)["state"] == "done"
    assert len(turns(run)) == 1 and [row["task"] for row in show(anna, chat)["runs"]] == [str(run["id"])]
    # The clock starts it once there is room, and it stands in the window as it would have at once.
    ok(anna.client.put("/api/automation-budget", json={"limit": 8 * RUN, "revision": 1}))
    assert native_worker.routine_tick(datetime.now(timezone.utc) + timedelta(seconds=5)) == 1
    _, woken = turns(run)
    assert [row["task"] for row in show(anna, chat)["runs"]] == [str(run["id"]), str(woken["id"])]
    assert show(ben, chat)["runs"] == []


def test_a_plan_of_one_step_after_an_inbox_read_wakes_the_conversation(isolated_database, rust_server):
    """The plan of one step that follows a read of the inbox (as a person's conversation does): her yes wakes it like a card of many."""
    anna = person("Anna")
    run = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(run, "lumen_inbox_tasks", {})
    holds(run, "lumen_notes_create", dict(title="Eine Notiz", body="x"))
    step, = steps(anna, run)
    ended(run)
    assert decide(anna, step)["state"] == "done" and notes(anna) == ["Eine Notiz"]
    _, woken = turns(run)
    assert woken["parent_id"] == run["id"] and woken["engine_trace"]["woken"] is True and woken["watched"] is False
    # It was set after content of others was read, and the turn is told so.
    with connection() as db:
        assert db.execute("SELECT after_foreign FROM routines WHERE origin='lumen' AND wake_conversation=%s", (run["conversation_id"],)).fetchone()["after_foreign"] is True
    assert "fremden Inhalt gelesen" in woken["prompt"], woken["prompt"]


def slow_inserts(table, seconds=3):
    """The database takes its time over every new row of a table: the moment of her yes lasts long enough for the page to leave."""
    with connection() as db:
        db.execute(f"CREATE FUNCTION slow_{table}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep({seconds}); RETURN NEW; END $$")
        db.execute(f"CREATE TRIGGER slow BEFORE INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION slow_{table}()")


def until(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while not (found := condition()) and time.monotonic() < deadline:
        time.sleep(0.25)
    return found


def leaves_when(server, client, path, ready, body=b""):
    """Her page sends its request (a POST) and goes away (the connection closes) as soon as `ready` holds in the database."""
    address = urlsplit(str(server.base_url))
    lines = {"Host": address.netloc, "Content-Type": "application/json", "Content-Length": str(len(body)), **auth(client)}
    wire = f"POST {path} HTTP/1.1\r\n" + "".join(f"{key}: {value}\r\n" for key, value in lines.items()) + "\r\n"
    with socket.create_connection((address.hostname, address.port), timeout=5) as page:
        page.sendall(wire.encode() + body)
        assert until(ready), "the request never reached the database"


@pytest.mark.parametrize("slow", ["documents", "routines"])
def test_her_yes_goes_on_and_wakes_the_conversation_when_the_page_leaves_in_the_middle(slow, isolated_database, rust_server, people):
    """Her yes is hers, not the connection's: the page may be closed, reloaded or put to sleep (a locked phone) while the step is
    made (`documents`: the tool is at work, the step `executing`) or after it (`routines`: the step is `done`, the wake is being
    made). The step is made and settled, and the conversation hears of it, as if the page had stayed."""
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    holds(run, "lumen_notes_create", dict(title="Weg", body="x"))
    step, = steps(anna, run)
    ended(run)
    slow_inserts(slow)

    def state():
        return next(row["state"] for row in steps(anna, run))

    leaves_when(rust_server, anna.client, f"/api/acts/{step['id']}/decision", lambda: state() == {"documents": "executing", "routines": "done"}[slow], b'{"allow": true}')
    assert until(lambda: state() != "executing") and state() == "done", f"the step stands {state()!r}"
    assert notes(anna) == ["Weg"]
    assert until(lambda: len(turns(run)) == 2), "the conversation was not woken"
    _, woken = turns(run)
    assert woken["parent_id"] == run["id"] and woken["engine_trace"]["woken"] is True


def refuse(table, event, when="true"):
    """The database refuses what a row of this table is about to do: the one statement that is meant, nothing else of the yes."""
    with connection() as db:
        db.execute(f"CREATE FUNCTION refuse_{table}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'refused for the test'; END $$")
        db.execute(f"CREATE TRIGGER refuse BEFORE {event} ON {table} FOR EACH ROW WHEN ({when}) EXECUTE FUNCTION refuse_{table}()")


@pytest.mark.parametrize("wake_fails", [False, True], ids=["the wake works", "the wake fails too"])
def test_her_yes_wakes_the_conversation_although_her_notice_cannot_be_marked_read(wake_fails, isolated_database, rust_server, people, tmp_path):
    """Marking her notice read (`acts::seen`) is housekeeping after the step is made and settled: when the database refuses it, the
    conversation is told all the same, once. When the wake itself fails, that stays visible in the log (`acts.wake_failed`)."""
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    holds(run, "lumen_notes_create", dict(title="Gelesen", body="x"))
    step, = steps(anna, run)
    ended(run)
    refuse("notifications", "UPDATE", "OLD.read IS NOT TRUE AND NEW.read AND NEW.source_key LIKE 'act:%'")
    if wake_fails:
        refuse("routines", "INSERT")
    answer = anna.client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True))
    # The step is made and settled, and the refusal did reach the answer of the person.
    assert answer.status_code >= 500 and notes(anna) == ["Gelesen"] and [row["state"] for row in steps(anna, run)] == ["done"], answer.text
    lines = (tmp_path / "rust.log").read_text().splitlines()
    assert any('"database.failed"' in line for line in lines), "the refusal of the database is in the log"
    log = [line for line in lines if '"acts.wake_failed"' in line]
    if wake_fails:
        assert len(turns(run)) == 1 and [json.loads(line)["act"] for line in log] == [step["id"]], log
    else:
        assert len(turns(run)) == 2, "the conversation was not woken"
        _, woken = turns(run)
        assert woken["parent_id"] == run["id"] and woken["engine_trace"]["woken"] is True and log == []


@pytest.mark.parametrize("way", ["mailbox", "note"])
def test_taking_a_step_back_goes_on_when_the_page_leaves_in_the_middle(way, imap_server, clock, monkeypatch, tmp_path, rust_server):
    """„Zurücknehmen“ is hers, not the connection's, like her yes: the page may be closed, reloaded or put to sleep while the step is
    taken back. The step does not stay `undoing` for ever (`mailbox`: the receipt of the way back is committed before the mailbox is
    asked) and her click is not lost (`note`: one transaction, rolled back with the connection)."""
    owner, user, cfg, _ = filled(imap_server, monkeypatch, tmp_path)
    writable(imap_server)
    run = silent(owner, clock)
    if way == "mailbox":
        mail = reference(user, cfg, 2)
        held = mail_step(run, "read", mail, revision(user, mail))
    else:
        held = invoke(run, "lumen_notes_create", dict(title="Zurueck", body="x"))
    assert owner.post("/api/acts/" + held["act"] + "/decision", json=dict(allow=True)).json()["state"] == "done"
    assert act(held["act"])["undo"]["op"] == {"mailbox": "mail_change", "note": "note"}[way]

    def asleep():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM pg_stat_activity WHERE wait_event='PgSleep' AND datname=current_database()").fetchone()["n"] > 0

    def made():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM documents WHERE title='Zurueck' AND NOT deleted").fetchone()["n"]

    # The database takes its time over the next row of the way back (the receipt at the mailbox, her notice): she leaves meanwhile.
    slow_inserts({"mailbox": "inbox_mail_operations", "note": "notifications"}[way])
    leaves_when(rust_server, owner, f"/api/acts/{held['act']}/undo", asleep)
    assert act(held["act"])["state"] == {"mailbox": "undoing", "note": "done"}[way]
    assert until(lambda: act(held["act"])["state"] == "undone"), f"the step stands {act(held['act'])['state']!r}"
    if way == "mailbox":
        assert b"\\Seen" not in flags(imap_server, 2) and imap_server["changes"] == 2
    else:
        assert made() == 0


def lapse(run, age="1 minute"):
    with connection() as db:
        db.execute("UPDATE acts SET expires=now()-%s::interval WHERE task_id=%s AND state='proposed'", (age, run["id"]))
    native_worker.step("requests")


@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside_a_withdrawn_step"])
def test_the_clock_continues_once_after_an_unanswered_card_and_never_chains_it(isolated_database, rust_server, people, beside):
    anna, ben, _ = people
    no_quiet(anna.client)
    run = others_words_read(anna, ben)

    def withdrawn_beside(task):
        if beside:
            holds(task, "lumen_notes_create", dict(title="Weg", body="x"))
            tool_dispatch.invoke(task, "lumen_code_control", dict(action="undo", step=steps(anna, task)[-1]["id"]))

    holds(run, "lumen_notes_create", dict(title="Offen", body="x"))
    withdrawn_beside(run)
    ended(run)
    lapse(run)
    assert len(turns(run)) == 1
    native_worker.routine_tick()
    _, woken = turns(run)
    assert "not allowed in time" in woken["prompt"] and "nobody answered" in woken["prompt"]
    native_worker.step("requests")
    native_worker.routine_tick()
    assert len(turns(run)) == 2 and notes(anna) == []
    again = claimed(woken["id"])
    holds(again, "lumen_notes_create", dict(title="Weiter", body="x"))
    withdrawn_beside(again)
    ended(again)
    # A one-time wake is normally purged before a second seven-day window ends.
    with connection() as db:
        db.execute("DELETE FROM routines WHERE id=%s AND ended IS NOT NULL", (again["routine_id"],))
    lapse(again)
    native_worker.routine_tick()
    assert len(turns(run)) == 2 and wakes(run) == []


def test_expiry_respects_quiet_time_and_leaves_old_cards_alone(isolated_database, rust_server, people):
    from accounts import quiet_time

    anna, ben, _ = people
    hour = datetime.now(timezone.utc).hour
    quiet_time(anna.client, hour, (hour + 2) % 24, "UTC")
    for age in ("2 days", "1 minute"):
        run = others_words_read(anna, ben)
        holds(run, "lumen_notes_create", dict(title=age, body="x"))
        ended(run)
        lapse(run, age)
        native_worker.routine_tick()
        assert len(turns(run)) == 1
        assert wakes(run) == ([] if age == "2 days" else [dict(over=False)])


def test_the_last_expired_step_reports_her_earlier_answer_too(isolated_database, rust_server, people):
    anna, ben, _ = people
    no_quiet(anna.client)
    run = others_words_read(anna, ben)
    for title in ("Erste", "Zweite"):
        holds(run, "lumen_notes_create", dict(title=title, body="x"))
    ended(run)
    decide(anna, steps(anna, run)[0])
    assert len(turns(run)) == 1
    lapse(run)
    native_worker.routine_tick()
    _, woken = turns(run)
    assert "not allowed in time" in woken["prompt"] and "1 done" in woken["prompt"]
    assert "nobody answered" not in woken["prompt"] and notes(anna) == ["Erste"]


def test_a_routine_finishes_quietly_only_if_still_current_after_quiet_time(isolated_database, rust_server, people):
    from accounts import quiet_time
    from test_tool_rights import routine_task

    anna, _, _ = people
    run = routine_task(anna.client, anna.account, asked=False)
    holds(run, "lumen_notes_create", dict(title="Abend", body="x"))
    ended(run)
    now = datetime.now(timezone.utc)
    quiet_time(anna.client, now.hour, (now.hour + 2) % 24, "UTC")
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()+interval '1 day' WHERE id=%s", (run["routine_id"],))
    lapse(run)
    native_worker.routine_tick()
    assert wakes(run) == [dict(over=False)] and len(turns(run)) == 1
    with connection() as db:
        db.execute("UPDATE routines SET enabled=false WHERE id=%s", (run["routine_id"],))
    native_worker.routine_tick(now + timedelta(hours=3))
    assert len(turns(run)) == 1 and wakes(run) == [dict(over=True)]


def test_last_expired_step_does_not_delay_a_person_who_just_answered(isolated_database, rust_server, people):
    from accounts import quiet_time

    anna, ben, _ = people
    hour = datetime.now(timezone.utc).hour
    quiet_time(anna.client, hour, (hour + 2) % 24, "UTC")
    run = others_words_read(anna, ben)
    for title in ("Geplant", "Noch offen"):
        holds(run, "lumen_notes_create", dict(title=title, body="x"))
    ended(run)
    expired, current = steps(anna, run)
    with connection() as db:
        db.execute("UPDATE acts SET expires=now()-interval '1 minute' WHERE id=%s", (expired["id"],))
    assert decide(anna, current)["state"] == "done"
    _, woken = turns(run)
    assert "not allowed in time" in woken["prompt"] and "1 done" in woken["prompt"]
    native_worker.step("requests")
    native_worker.routine_tick()
    assert len(turns(run)) == 2


@pytest.mark.parametrize("first", ["expired", "allowed", "undone"])
def test_the_end_of_a_card_never_invites_repeating_an_expired_or_undone_step(isolated_database, rust_server, people, first):
    anna, ben, _ = people
    no_quiet(anna.client)
    run = others_words_read(anna, ben)
    for title in ("Angebot", "Kopie"):
        holds(run, "lumen_notes_create", dict(title=title, body="x"))
    ended(run)
    note, rest = steps(anna, run)
    if first != "expired":
        assert decide(anna, note)["state"] == "done"
    if first == "undone":
        ok(anna.client.post(f"/api/acts/{note['id']}/undo", json={}))
        decide(anna, rest, False)
    else:
        lapse(run)
        native_worker.routine_tick()
    _, answer = turns(run)
    text = answer["prompt"]
    if first == "expired":
        assert "Change nothing now" in text and "Finish now" not in text
    elif first == "allowed":
        assert "Leave what she declined or did not allow in time" in text
    else:
        assert "took it back" in text and "do not make it again" in text


@pytest.mark.parametrize("change", ["pause", "edit", "manual"])
def test_only_an_executable_routine_card_is_reused_and_continued(isolated_database, rust_server, people, change):
    from test_tool_rights import routine_task

    anna, ben, _ = people
    first = routine_task(anna.client, anna.account, asked=False, manual_run=change == "manual")
    args = dict(title="Kisten", body="x")
    holds(first, "lumen_notes_create", args)
    card, = steps(anna, first)
    ended(first)
    with connection() as db:
        db.execute("UPDATE routines SET enabled=%s,revision=revision+%s WHERE id=%s",
                   (change == "edit", int(change == "edit"), first["routine_id"]))
    other = others_words_read(anna, ben)
    again = tool_dispatch.invoke(other, "lumen_notes_create", args)
    if change == "manual":
        assert again["act"] == card["id"]
        assert decide(anna, card)["state"] == "done"
        assert len(turns(first)) == 2
    else:
        assert again["act"] != card["id"]
        assert decide(anna, steps(anna, other)[0])["state"] == "done"
    assert notes(anna) == ["Kisten"]


@pytest.mark.parametrize("when", ["open", "waiting", "expired"])
def test_deleting_the_routine_ends_the_card_and_any_pending_continuation(isolated_database, rust_server, people, when):
    from test_tool_rights import routine_task

    anna, _, _ = people
    no_quiet(anna.client)
    run = routine_task(anna.client, anna.account, asked=False)
    holds(run, "lumen_notes_create", dict(title="Still", body="x"))
    card, = steps(anna, run)
    if when == "waiting":
        assert decide(anna, card)["state"] == "done"
        assert wakes(run) == [dict(over=False)]
    ended(run)
    ok(anna.client.delete(f"/api/routines/{run['routine_id']}"))
    if when == "expired":
        lapse(run)
    if when == "open":
        assert anna.client.post(f"/api/acts/{card['id']}/decision", json=dict(allow=True)).status_code == 409
    native_worker.routine_tick()
    assert len(turns(run)) == 1
    if when == "waiting":
        assert wakes(run) == [dict(over=True)]
    else:
        assert steps(anna, run)[0]["state"] == "declined" and not wakes(run)


def test_deleting_a_routine_also_closes_the_card_of_its_next_turn(isolated_database, rust_server, people):
    from test_tool_rights import routine_task

    anna, _, _ = people
    no_quiet(anna.client)
    first = routine_task(anna.client, anna.account, asked=False)
    holds(first, "lumen_notes_create", dict(title="Erste", body="x"))
    ended(first)
    assert decide(anna, steps(anna, first)[0])["state"] == "done"
    _, reply = turns(first)
    follow = claimed(reply["id"])
    assert follow["routine_id"] != first["routine_id"]
    holds(follow, "lumen_notes_create", dict(title="Zweite", body="x"))
    ended(follow)
    card, = steps(anna, follow)
    ok(anna.client.delete(f"/api/routines/{first['routine_id']}"))
    assert steps(anna, follow)[0]["state"] == "declined"
    assert anna.client.post(f"/api/acts/{card['id']}/decision", json=dict(allow=True)).status_code == 409
    lapse(follow)
    native_worker.routine_tick()
    assert len(turns(first)) == 2 and notes(anna) == ["Erste"]


@pytest.mark.parametrize("when", ["open", "waiting"])
def test_deleting_the_routine_leaves_her_own_card_in_its_conversation(isolated_database, rust_server, people, when):
    """What she asked herself there is not the routine's: her card and the wake of her Erlaubnis stay."""
    from test_tool_rights import routine_task

    anna, _, _ = people
    no_quiet(anna.client)
    run = routine_task(anna.client, anna.account, asked=False)
    holds(run, "lumen_notes_create", dict(title="Still", body="x"))
    ended(run)
    hers = running_task(anna.account, tools_enabled=True, watched=False, conversation_id=run["id"], parent_id=run["id"])
    holds(hers, "lumen_notes_create", dict(title="Meins", body="x"))
    card, = steps(anna, hers)
    if when == "waiting":
        assert decide(anna, card)["state"] == "done"
    else:
        ended(hers)
    ok(anna.client.delete(f"/api/routines/{run['routine_id']}"))
    assert steps(anna, run)[0]["state"] == "declined"
    if when == "open":
        assert steps(anna, hers)[0]["state"] == "proposed"
        assert decide(anna, card)["state"] == "done"
    else:
        assert wakes(run) == [dict(over=False)]
    assert notes(anna) == ["Meins"]


def state(run):
    with connection() as db:
        return db.execute("SELECT state FROM tasks WHERE id=%s", (run["id"],)).fetchone()["state"]


def cards(run):
    with connection() as db:
        return [row["decision_state"] for row in db.execute(
            "SELECT decision_state FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_chat_write'", (run["id"],))]


def needs_her(run):
    """Whether a Mitteilung still says that this run needs her."""
    with connection() as db:
        return db.execute("SELECT 1 FROM notifications WHERE source_key=%s AND NOT resolved",
                          (f"task-approval:{run['id']}",)).fetchone() is not None


def another_run(who, first):
    """A further run of the same routine."""
    return running_task(who.account, tools_enabled=True, watched=False, routine_id=first["routine_id"],
                        routine_revision=first["routine_revision"])


def waits_to_send(monkeypatch, run, chat, text):
    """The run as the worker runs it: it asks before it sends the message, and then waits for her."""
    with connection() as db:
        db.execute("UPDATE tasks SET state='queued',tools_enabled=true,lease_until=NULL WHERE id=%s", (run["id"],))

    def respond(turn, *_):
        assert value(call(turn["_native"], "lumen_chat_write", dict(chat=chat, text=text), 2))["sent"] is False
        return "Vorbereitet."

    monkeypatch.setattr(native_worker, "respond", respond)
    execute(run["id"])
    assert (state(run), cards(run), needs_her(run)) == ("waiting_approval", ["pending"], True)


@pytest.mark.parametrize("how", ["waiting", "failed"])
def test_deleting_the_routine_declines_the_message_its_run_waits_to_send(isolated_database, rust_server, people, monkeypatch, tmp_path, how):
    from test_tool_rights import routine_task

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    no_quiet(anna.client)
    chat = group(anna, ben)
    run = routine_task(anna.client, anna.account, asked=False)
    waits_to_send(monkeypatch, run, chat, "Ich bringe Brot mit.")
    request, = [row["id"] for row in waiting(anna, run)]
    if how == "failed":
        with connection() as db:
            db.execute("UPDATE tasks SET state='failed' WHERE id=%s", (run["id"],))
        assert [row["id"] for row in waiting(anna, run)] == [request], "a message outlives its failed run"
    ok(anna.client.delete(f"/api/routines/{run['routine_id']}"))
    assert waiting(anna, run) == [] and answers(anna, run, request, True).status_code == 409 and texts(ben, chat) == []
    assert not needs_her(run)
    if how == "waiting":
        assert state(run) == "cancelled", "as with „Durchlauf stoppen“"
    else:
        assert (state(run), cards(run)) == ("failed", ["declined"])


def test_deleting_the_routine_leaves_the_message_she_asked_for_in_its_conversation(isolated_database, rust_server, people):
    from test_tool_rights import routine_task

    anna, ben, _ = people
    no_quiet(anna.client)
    chat = group(anna, ben)
    run = routine_task(anna.client, anna.account, asked=False)
    tool_dispatch.invoke(run, "lumen_chat_write", dict(chat=chat, text="Von der Routine."))
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed',lease_until=NULL WHERE id=%s", (run["id"],))
    hers = running_task(anna.account, tools_enabled=True, conversation_id=run["id"], parent_id=run["id"])
    tool_dispatch.invoke(hers, "lumen_chat_write", dict(chat=chat, text="Von ihr."))
    parked(hers)
    request, = [row["id"] for row in waiting(anna, hers)]
    ok(anna.client.delete(f"/api/routines/{run['routine_id']}"))
    assert (cards(run), cards(hers), state(hers)) == (["declined"], ["pending"], "waiting_approval")
    ok(answers(anna, hers, request, True))
    assert texts(ben, chat) == ["Von ihr."]


@pytest.mark.parametrize("over", [True, False], ids=["finished", "working"])
def test_deleting_the_routine_declines_the_plan_of_a_run_that_holds_no_step(isolated_database, rust_server, people, over):
    """A run that works does not wait for its plan before its turn ends: it works on."""
    from test_tool_rights import routine_task

    anna, _, _ = people
    run = routine_task(anna.client, anna.account, asked=False)
    system = uuid.uuid4()
    with connection() as db:
        db.execute("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind) VALUES(%s,%s,'{}','Speicher','server')",
                   (system, anna.id))
        db.execute("INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,line,reason) "
                   "VALUES(%s,%s,%s,%s,%s,'','Wartung','x','x','x')", (uuid.uuid4(), anna.id, system, run["id"], uuid.uuid4()))
    if over:
        ended(run)
    was = state(run)
    ok(anna.client.delete(f"/api/routines/{run['routine_id']}"))
    assert state(run) == was
    with connection() as db:
        assert db.execute("SELECT state FROM infrastructure_proposals WHERE task_id=%s", (run["id"],)).fetchone()["state"] == "declined"


@pytest.mark.parametrize("over", [True, False], ids=["finished", "working"])
def test_deleting_the_routine_declines_the_vault_request_and_the_memory_of_its_run(
        isolated_database, rust_server, people, monkeypatch, tmp_path, over):
    """Neither is something a run that works waits for: it works on."""
    from test_memory_guides import switched_on
    from test_tool_rights import routine_task

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, _, _ = people
    switched_on(anna.client)
    run = routine_task(anna.client, anna.account, asked=False)
    memory = dict(title="Kaffee", body="Sie trinkt ihn schwarz.")
    if over:
        with connection() as db:
            db.execute("UPDATE tasks SET state='queued',tools_enabled=true,lease_until=NULL WHERE id=%s", (run["id"],))

        def respond(turn, *_):
            assert value(call(turn["_native"], "lumen_memory_propose", memory, 2))["state"] == "pending"
            return "Vorgeschlagen."

        monkeypatch.setattr(native_worker, "respond", respond)
        execute(run["id"])
    else:
        assert tool_dispatch.invoke(run, "lumen_memory_propose", memory)["state"] == "pending"
    version = uuid.uuid4()
    with connection() as db:
        db.execute("INSERT INTO vault_catalogues(user_id,scope,version_id,entries) VALUES(%s,'personal',%s,'[]')", (anna.id, version))
        db.execute("INSERT INTO vault_use_requests(id,user_id,scope,version_id,entry_id,title,origin,action,reason,task_id,task_generation) "
                   "VALUES(%s,%s,'personal',%s,'x','Dienst','https://dienst.test.invalid','{}','x',%s,%s)",
                   (uuid.uuid4(), anna.id, version, run["id"], run["generation"]))

    def open_questions():
        with connection() as db:
            return db.execute("SELECT (SELECT state FROM vault_use_requests WHERE task_id=%(run)s) AS vault,"
                              "(SELECT state FROM proposals WHERE task_id=%(run)s) AS memory", dict(run=run["id"])).fetchone()

    was = "completed" if over else "running"
    assert (state(run), open_questions()) == (was, dict(vault="pending", memory="pending"))
    ok(anna.client.delete(f"/api/routines/{run['routine_id']}"))
    assert (state(run), open_questions()) == (was, dict(vault="declined", memory="revoked"))

@pytest.mark.parametrize("part", ["working", "asking"])
def test_deleting_the_routine_stops_a_run_that_waits_for_work_only_where_that_work_asks_her(
        isolated_database, rust_server, people, part):
    """A run that only waits for its subtask works, and a run that works is left as it is."""
    from test_tool_rights import routine_task

    anna, ben, _ = people
    chat = group(anna, ben)
    works = routine_task(anna.client, anna.account, asked=False)
    helper = running_task(anna.account, watched=False, delegated_by=works["id"], delegated_generation=works["generation"],
                          state="running" if part == "working" else "waiting_approval")
    parked(works)
    asks = another_run(anna, works)
    tool_dispatch.invoke(asks, "lumen_chat_write", dict(chat=chat, text="Von der Routine."))
    parked(asks)
    ok(anna.client.delete(f"/api/routines/{works['routine_id']}"))
    assert state(asks) == "cancelled"
    assert state(works) == ("waiting_approval" if part == "working" else "cancelled"), helper["id"]


def test_deleting_the_routine_ends_what_a_waiting_later_turn_took_over(people):
    """Not handed back to the earlier turn as with the stop of one run (`acts::hand_back`): it ends with the routine."""
    import hashlib
    from psycopg.types.json import Jsonb
    from test_tool_rights import routine_task

    anna, _, _ = people
    first = routine_task(anna.client, anna.account)
    token = hashlib.sha256(f"{anna.id}:{first['routine_id']}".encode()).hexdigest()[:24]
    trace = Jsonb(dict(automation_origin=[token]))
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace=%s WHERE id=%s", (trace, first["id"]))
    project = tool_dispatch.invoke(first, "lumen_project_create", dict(title="Umzug"))
    ended(first)
    second = running_task(anna.account, tools_enabled=True, watched=False, routine_id=first["routine_id"],
                          routine_revision=first["routine_revision"], conversation_id=first["conversation_id"],
                          parent_id=first["id"], engine_trace=trace)
    tool_dispatch.invoke(second, "lumen_project_task_create", dict(project_id=project["id"], title="Packen"))
    parked(second)
    ids = {row["id"] for row in steps(anna, second)}
    assert steps(anna, first) == [] and len(ids) == 2
    ok(anna.client.delete(f"/api/routines/{first['routine_id']}"))
    assert state(second) == "cancelled"
    assert [row["state"] for row in ok(anna.client.get("/api/acts")) if row["id"] in ids] == ["declined"] * 2


def test_the_model_hears_that_the_conversation_goes_on_by_itself_only_where_it_does(isolated_database, people):
    """Else it asks her to write to it, or promises what will not come."""
    anna, ben, _ = people
    said = "goes on by itself"
    run = others_words_read(anna, ben)
    held = tool_dispatch.invoke(run, "lumen_drive_create_folder", dict(name="Ablage"))
    assert said in held["status"] and "do not ask her to write" in held["status"], held
    # The same change from another conversation waits on that card: her answer says nothing here.
    elsewhere = tool_dispatch.invoke(others_words_read(anna, ben), "lumen_drive_create_folder", dict(name="Ablage"))
    assert "another card" in elsewhere["status"] and said not in elsewhere["status"], elsewhere
    # Her window of a chat goes on too.
    chat = group(anna, ben)
    ok(send(ben, chat, "Bitte leg alles ab."))
    ok(asks_alone(anna, chat, "Lies den Chat und leg einen Ordner an."))
    window = claimed(chat_turns(anna)[-1]["id"])
    tool_dispatch.invoke(window, "lumen_chat_read", dict(chat=chat))
    assert said in tool_dispatch.invoke(window, "lumen_drive_create_folder", dict(name="Fenster"))["status"]
    # She stopped a later turn of this conversation: her answer wakes nothing (`wake::allowed`), so none is promised.
    stopped = others_words_read(anna, ben)
    running_task(anna.account, conversation_id=stopped["conversation_id"], parent_id=stopped["id"], state="cancelled")
    after = tool_dispatch.invoke(stopped, "lumen_drive_create_folder", dict(name="Nach dem Stopp"))
    assert after["done"] is False and said not in after["status"], after
