"""Target picture, decision 46: Lumen reports when a task is done, on the device it was asked from.

Rules of the one run: what the person asked from a device that can receive hints is told with an ordinary notice
(the answer, the question for her yes, the failure). It is for her like a chat message to her: it goes to the phone at
once unless she chose a mode for its kind, in her quiet time after it, and not at all where that phone showed it
itself in the meantime. The model is scripted through the debug engine seam; the sender talks to the local HTTP/2
stand-in of the push tests, never to Apple."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

import native_worker
import tool_dispatch
from accounts import no_quiet, quiet_time
from database import connection
from rust_tool_fixture import drive_tools as drive_tools, invoke, native_routines as native_routines, running
from test_auth import account
from test_infrastructure import target  # noqa: F401  (fixture: a throw-away sshd)
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_mobile_push import PATH, TOKEN, push_api as push_api, push_settings as push_settings, run_native
from test_rust_subtask import ANSWER, ORDER, only_part, proceed, settle
from test_run_continuity import folder, keep
from test_rust_mcp_watch import peer as peer  # noqa: F401  (fixture: a synthetic TLS MCP peer)
from test_service_tasks import service_fixture as service_fixture  # noqa: F401  (fixture)
from test_service_tools import CHANGE, modern, task_with
from test_taskexec import run, submit
from test_taskexec_code import project as project, turn as code_turn
from test_taskexec_routine import due, run as run_routine, tell
from test_taskexec_tools import NO_ANSWER, call, value
from test_vault_remote_unlock import mobile

pytestmark = pytest.mark.usefixtures("isolated_database")

QUESTION = "Wann fährt der letzte Zug?"


def enrolled(api, user):
    """A signed-in phone of this person that can receive hints, and its device."""
    phone = mobile(user)
    assert api.put(PATH, headers=auth(phone), json={"token": TOKEN, "revision": 0}).status_code == 200
    with connection() as db:
        device = db.execute("SELECT device_id FROM mobile_push_tokens WHERE user_id=%s", (user["id"],)).fetchone()["device_id"]
    return phone, device


def choose(client, **modes):
    settings = client.get("/api/notifications/delivery").json()
    settings.update(modes=modes)
    client.put("/api/notifications/delivery", json=settings).raise_for_status()


def notices(user):
    with connection() as db:
        return db.execute("SELECT id,title,body,kind,source_key,origin,task_id,attention,proactive,read,push_pending,push_mode,resolved,"
                          "push_after>now() AS later,extract(epoch FROM push_after-created)::float AS held "
                          "FROM notifications WHERE user_id=%s ORDER BY id", (user["id"],)).fetchall()


def pushed(row):
    """How the push of a notice stands: its mode, whether one still goes out, and whether she has read it."""
    return row["push_mode"], row["push_pending"], row["read"]


def joined(user, name="Umzug"):
    """A group chat of this person."""
    chat = uuid4()
    with connection() as db:
        db.execute("INSERT INTO chats(id,kind,name,icon,created_by) VALUES(%s,'group',%s,'house',%s)", (chat, name, user["id"]))
        db.execute("INSERT INTO chat_members(chat_id,user_id) VALUES(%s,%s)", (chat, user["id"]))
    return str(chat)


def holding(chat):
    """A script whose run asks for her yes: a message of Lumen waits for it."""
    def script(task, context, check, progress):
        value(call(task["_native"], "lumen_chat_write", {"chat": chat, "text": "Um acht geht es los."}, 2))
        return "Ich habe die Nachricht vorbereitet."
    return script


@pytest.fixture
def api(push_api, monkeypatch):
    monkeypatch.setattr(native_worker, "respond", lambda *_: "Um 23:12 Uhr.")
    return push_api[0]


@pytest.mark.parametrize("choice,quiet", [(None, False), (None, True), ("inbox", False), ("immediate", False), ("digest", False)],
                         ids=["without a choice", "without a choice in the quiet time", "only in Lumen", "at once", "daily digest"])
def test_the_answer_to_a_question_from_the_phone_is_told_there_once(api, choice, quiet):
    browser, user = account()
    phone, device = enrolled(api, user)
    no_quiet(browser)
    if choice:
        choose(browser, result=choice)
    mode = choice or "immediate"
    if quiet:
        hour = datetime.now(timezone.utc).hour
        quiet_time(user, hour, (hour + 2) % 24, "UTC")
    identity = submit(phone, QUESTION)
    assert run(identity)["state"] == "completed"
    (notice,) = notices(user)
    assert (notice["title"], notice["body"], notice["kind"]) == (QUESTION, "Die Antwort steht im Gespräch.", "result")
    assert notice["source_key"] == "task-result:" + identity and str(notice["task_id"]) == identity
    assert notice["origin"] == {"kind": "task", "id": identity}
    assert not notice["attention"] and not notice["proactive"]
    # Her choice per kind and her quiet time are what holds. Without a choice it is for her and goes at once.
    assert pushed(notice) == (mode, mode != "inbox", False)
    if mode == "immediate":
        # A moment for the phone that asked to show it itself; in her quiet time it waits for its end.
        assert (3600 < notice["held"] if quiet else 4 < notice["held"] < 15), notice["held"]
    assert [item["id"] for item in phone.get("/api/notifications").json()["items"]] == [notice["id"]]
    # A redelivered job claims nothing and announces nothing again.
    assert run(identity)["state"] == "completed" and len(notices(user)) == 1
    if mode == "immediate" and not quiet:
        # The local stand-in of Apple receives the hint, without a word of the question.
        badge = phone.get("/api/notifications").json()["unread"]
        with connection() as db:
            db.execute("UPDATE notifications SET push_after=now() WHERE id=%s", (notice["id"],))
        run_native("database_delivery_contract", user=user["id"], device=device, notice=notice["id"], case="accepted", badge=badge)


def test_a_run_that_ends_without_words_is_told_as_done_and_not_as_an_answer(api, monkeypatch, tmp_path):
    """The run wrote and has nothing to add: it is done (`taskexec_engine::respond`), and no answer stands in the conversation, so the
    hint does not say so. It says what the conversation says of the run, and what the person asked is still the title."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    _, user = account()
    phone, _ = enrolled(api, user)

    def respond(task, context, check, progress):
        value(call(task["_native"], "lumen_notes_create", {"title": "Zettel", "body": "Gelegt"}, 2))
        raise RuntimeError(NO_ANSWER)

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(phone, QUESTION, tools=True)
    task = run(identity)
    assert task["state"] == "completed" and task["result"] == "", task["error"]
    (notice,) = notices(user)
    assert (notice["title"], notice["body"], notice["kind"]) == (QUESTION, "Erledigt", "result")
    assert notice["source_key"] == "task-result:" + identity


def test_a_device_that_cannot_receive_hints_and_the_browser_are_told_nothing(api):
    browser, user = account()
    enrolled(api, user)
    # Another device of hers receives hints, but she did not ask from it.
    for client in (browser, mobile(user)):
        assert run(submit(client, QUESTION))["state"] == "completed"
    assert notices(user) == []


def test_a_run_that_told_the_person_itself_is_not_told_twice(api, monkeypatch):
    _, user = account()
    phone, _ = enrolled(api, user)

    def script(task, context, check, progress):
        tell(task["_native"])
        return "Gemeldet."

    monkeypatch.setattr(native_worker, "run", script)
    identity = submit(phone, QUESTION, tools=True)
    assert run(identity)["state"] == "completed"
    assert [row["source_key"] for row in notices(user)] == ["task-message:" + identity]
    # What Lumen tells her of what she asked is for her as well: her answer reaches her whichever way it is said.
    assert pushed(notices(user)[0]) == ("immediate", True, False)


def test_a_wake_and_a_routine_stay_quiet(api, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    browser, user = account()
    phone, device = enrolled(api, user)
    no_quiet(browser)
    turn = running(phone, user, device)
    made = invoke(turn, "lumen_wake", {"action": "set", "titel": "Pakete", "auftrag": "Prüfe die Pakete.", "every": {"minutes": 60}})
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Antwort',lease_until=NULL WHERE id=%s", (turn["id"],))
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (made["id"],))
    assert native_worker.routine_tick() == 1
    with connection() as db:
        woken = db.execute("SELECT id FROM tasks WHERE routine_id=%s", (made["id"],)).fetchone()["id"]
        # As if it ran for the phone: it is the start that keeps it quiet.
        db.execute("UPDATE tasks SET tool_device_id=%s WHERE id=%s", (device, woken))
    native_worker.execute(woken)
    assert settle(woken)["state"] == "completed", settle(woken)["error"]
    routine = due(browser, dict(name="Review", kind="assistant", prompt="Prüfe die Fristen."))
    assert run_routine(routine)["state"] == "completed"
    assert notices(user) == []


def test_only_the_run_the_person_asked_is_announced_not_its_subtask(api, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    _, user = account()
    phone, device = enrolled(api, user)
    main = submit(phone, QUESTION, tools=True)
    keep(folder(tmp_path, user, main))

    def script(task, context, check, progress):
        if task["delegated_by"]:
            return ANSWER
        if task["generation"] == 1:
            value(call(task["_native"], "lumen_subtask", ORDER, 2))
            return "Never published"
        return "Das Gesamtergebnis"

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(main)
    # Waiting for its subtask is no answer yet.
    assert settle(main)["state"] == "waiting_approval" and notices(user) == []
    part = only_part(main)
    assert settle(part)["tool_device_id"] == device
    native_worker.execute(part)
    assert settle(part)["state"] == "completed" and notices(user) == []
    assert native_worker.step("subtasks")["continued"] == 1
    assert native_worker.dispatch() >= 1
    proceed(main, 2)
    assert settle(main)["state"] == "completed", settle(main)["error"]
    assert [row["source_key"] for row in notices(user)] == ["task-result:" + str(main)]


def test_a_code_turn_is_announced_like_every_answer(api, project):
    phone, _ = enrolled(api, project["user"])
    asked = code_turn(dict(project, client=phone))
    assert asked["state"] == "completed", asked["error"]
    # The turn she asked in the browser adds nothing. (The stand-in reaches the listener of the first „open“ it saw.)
    project["runtime"].calls.clear()
    assert code_turn(project)["state"] == "completed"
    assert [row["source_key"] for row in notices(project["user"])] == ["task-result:" + str(asked["id"])]


def test_a_question_typed_into_the_hint_of_a_chat_message_is_told_when_it_is_answered(api):
    _, user = account()
    phone, _ = enrolled(api, user)
    no_quiet(user)
    chat = joined(user)
    words = "@Lumen " + QUESTION
    asked = api.post(f"/api/chats/{chat}/messages", headers=auth(phone), json={"text": words, "key": str(uuid4()), "ask_alone": True})
    assert asked.status_code == 200, asked.text
    identity = asked.json()["task"]
    assert run(identity)["state"] == "completed"
    (notice,) = notices(user)
    assert (notice["title"], notice["body"], notice["source_key"]) == (words, "Die Antwort steht im Gespräch.", "task-result:" + identity)
    assert notice["origin"] == {"kind": "task", "id": identity}
    # She asked from the lock screen and has nothing open: without a choice of hers the push goes out.
    assert pushed(notice) == ("immediate", True, False)


@pytest.mark.parametrize("seen", ["conversation", "page of the run", "chat"])
def test_the_phone_that_asked_and_shows_the_answer_gets_no_push(api, seen):
    browser, user = account()
    phone, _ = enrolled(api, user)
    other = mobile(user)
    no_quiet(browser)
    chat = joined(user)
    asked = api.post(f"/api/chats/{chat}/lumen", headers=auth(phone), json={"key": str(uuid4()), "prompt": QUESTION})
    assert asked.status_code == 200, asked.text
    identity = asked.json()["task"]

    def path():
        with connection() as db:
            conversation = db.execute("SELECT conversation_id FROM tasks WHERE id=%s", (identity,)).fetchone()["conversation_id"]
        return {"conversation": f"/api/conversations/{conversation}", "page of the run": f"/api/tasks/{identity}", "chat": f"/api/chats/{chat}"}[seen]

    def look(client):
        response = client.get(path()) if client is browser else api.get(path(), headers=auth(client))
        assert response.status_code == 200, response.text

    # While the run is at work there is nothing yet she could have seen.
    look(phone)
    assert run(identity)["state"] == "completed"
    # Neither a tab of her browser nor another phone of hers is the phone that asked.
    look(browser)
    look(other)
    (notice,) = notices(user)
    assert pushed(notice) == ("immediate", True, False)
    look(phone)
    (notice,) = notices(user)
    assert pushed(notice) == ("immediate", False, True)
    assert phone.get("/api/notifications").json()["unread"] == 0


def test_a_run_from_the_phone_that_fails_reaches_her_and_her_choice_holds(api, monkeypatch):
    browser, user = account()
    phone, _ = enrolled(api, user)
    no_quiet(browser)

    def respond(task, context, check, progress):
        raise RuntimeError("Der Anbieter antwortet nicht.")

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(phone, QUESTION)
    assert run(identity)["state"] == "failed"
    (notice,) = notices(user)
    assert (notice["source_key"], notice["kind"]) == ("task-problem:" + identity, "problem")
    assert pushed(notice) == ("immediate", True, False)
    assert api.get(f"/api/tasks/{identity}", headers=auth(phone)).status_code == 200
    assert pushed(notices(user)[0]) == ("immediate", False, True)
    choose(browser, problem="inbox")
    second = submit(phone, QUESTION)
    assert run(second)["state"] == "failed"
    assert pushed(notices(user)[-1]) == ("inbox", False, False)
    # Asked in the browser, a failure stays where it was: only in Lumen.
    choose(browser)
    third = submit(browser, QUESTION)
    assert run(third)["state"] == "failed"
    assert pushed(notices(user)[-1]) == ("inbox", False, False)


def test_a_run_from_the_phone_that_waits_for_her_yes_reaches_her(api, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    browser, user = account()
    phone, _ = enrolled(api, user)
    no_quiet(browser)
    monkeypatch.setattr(native_worker, "respond", holding(joined(user)))
    identity = submit(phone, "Sag allen, dass es um acht losgeht.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    (notice,) = notices(user)
    assert (notice["source_key"], notice["kind"]) == ("task-approval:" + identity, "decision")
    assert pushed(notice) == ("immediate", True, False)
    assert api.get(f"/api/tasks/{identity}", headers=auth(phone)).status_code == 200
    assert pushed(notices(user)[0]) == ("immediate", False, True)


def held_and_allowed(api, browser, phone, turn, note):
    """The turn holds a new note and ends; she allows it on the phone. The turn that reports about it, unstarted."""
    assert invoke(turn, "lumen_notes_create", {"title": note, "body": "x"})["done"] is False
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Das wartet auf deine Erlaubnis.',lease_until=now() WHERE id=%s", (turn["id"],))
    (step,) = [row for row in browser.get("/api/acts").json() if row["task_id"] == str(turn["id"])]
    allowed = api.post(f"/api/acts/{step['id']}/decision", headers=auth(phone), json={"allow": True})
    assert allowed.status_code == 200 and allowed.json()["state"] == "done", allowed.text
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE parent_id=%s", (turn["id"],)).fetchone()


@pytest.mark.parametrize("asked_on", ["phone", "browser"])
def test_what_became_of_what_she_allowed_reaches_the_phone_that_asked(api, monkeypatch, tmp_path, asked_on):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    from test_chat import ok  # here: those modules import from this one
    from test_chat_lumen import person
    from test_held_changes import others_words_read

    anna, ben = person("Anna"), person("Ben")
    browser, user = anna.client, anna.account
    phone, device = enrolled(api, user)
    no_quiet(browser)
    prompts = []
    monkeypatch.setattr(native_worker, "respond", lambda task: prompts.append(task["prompt"]) or "Die Notiz ist angelegt.")
    # A question of hers whose run read words of others: what it would change waits for her yes.
    turn = others_words_read(anna, ben)
    with connection() as db:
        turn = db.execute("UPDATE tasks SET asked=true,tool_device_id=%s WHERE id=%s RETURNING *",
                          (device if asked_on == "phone" else None, turn["id"])).fetchone()
    woken = held_and_allowed(api, browser, phone, turn, "Ablage")
    # The report about her permission may hold a change itself; the report about that one is of the same question.
    with connection() as db:
        again = db.execute("UPDATE tasks SET state='running',tools_enabled=true,lease_until=now()+interval '10 minutes' WHERE id=%s RETURNING *",
                           (woken["id"],)).fetchone()
    invoke(again, "lumen_chat_read", {"chat": ok(browser.get("/api/chats"))["chats"][0]["id"]})
    second = held_and_allowed(api, browser, phone, again, "Ablage 2")
    native_worker.execute(str(second["id"]))
    assert settle(second["id"])["state"] == "completed", settle(second["id"])["error"]
    (prompt,) = prompts
    # Of the runs, that is: the other one's message in the chat is told to her as ever.
    told = lambda: [row for row in notices(user) if row["source_key"].startswith("task-")]
    if asked_on == "browser":
        assert told() == [] and "sonst bleibt dieser Lauf still" in prompt
        return
    # Nothing but the report is left to say: the run is told so, and it goes where she asked.
    assert "sonst bleibt dieser Lauf still" not in prompt and "erreicht sie" in prompt, prompt
    (notice,) = told()
    assert notice["source_key"] == f"task-result:{second['id']}" and notice["origin"] == {"kind": "task", "id": str(second["id"])}
    assert pushed(notice) == ("immediate", True, False)
    # It gave the turn no device and no right: only the hint knows where the question came from.
    assert second["tool_device_id"] is None and not second["asked"]
    assert api.get(f"/api/conversations/{second['conversation_id']}", headers=auth(phone)).status_code == 200
    assert pushed(told()[0]) == ("immediate", False, True)


def test_what_the_report_sends_itself_reaches_apple_with_her_switch_off(api, monkeypatch, tmp_path):
    """Her switch for hints she did not ask for is off, as it comes. What the report about her yes tells her itself
    answers her own question from the phone and goes there all the same."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    from test_chat_lumen import person
    from test_held_changes import others_words_read

    anna, ben = person("Anna"), person("Ben")
    browser, user = anna.client, anna.account
    phone, device = enrolled(api, user)
    no_quiet(browser)

    def report(task, context, check, progress):
        value(call(task["_native"], "lumen_notification_send", {"kind": "result", "title": "Erledigt", "body": "Die Notiz ist angelegt."}, 2))
        return "Die Notiz ist angelegt."

    monkeypatch.setattr(native_worker, "respond", report)
    turn = others_words_read(anna, ben)
    with connection() as db:
        turn = db.execute("UPDATE tasks SET asked=true,tool_device_id=%s WHERE id=%s RETURNING *", (device, turn["id"])).fetchone()
    woken = held_and_allowed(api, browser, phone, turn, "Ablage")
    native_worker.execute(str(woken["id"]))
    assert settle(woken["id"])["state"] == "completed", settle(woken["id"])["error"]
    # The report said it itself, so no notice about its answer stands beside it.
    (notice,) = [row for row in notices(user) if row["source_key"].startswith("task-")]
    assert pushed(notice) == ("immediate", True, False)
    with connection() as db:
        db.execute("UPDATE notifications SET push_after=now() WHERE id=%s", (notice["id"],))
    badge = phone.get("/api/notifications").json()["unread"]
    # The local stand-in of Apple receives it.
    run_native("database_delivery_contract", user=user["id"], device=device, notice=notice["id"], case="accepted", badge=badge)
    assert not notice["proactive"]


def test_a_saved_setting_keeps_an_answer_that_waits_for_her_quiet_time(api):
    browser, user = account()
    phone, _ = enrolled(api, user)
    hour = datetime.now(timezone.utc).hour
    quiet_time(user, hour, (hour + 2) % 24, "UTC")
    identity = submit(phone, QUESTION)
    assert run(identity)["state"] == "completed"
    assert pushed(notices(user)[0]) == ("immediate", True, False)
    # The page saves the time zone once on its own; an answer that waits stays one that goes to the phone.
    settings = browser.get("/api/notifications/delivery").json()
    browser.put("/api/notifications/delivery", json=settings).raise_for_status()
    (notice,) = notices(user)
    assert pushed(notice) == ("immediate", True, False) and notice["later"]


def test_a_saved_setting_keeps_what_the_report_told_her_itself(api):
    browser, user = account()
    phone, _ = enrolled(api, user)
    hour = datetime.now(timezone.utc).hour
    quiet_time(user, hour, (hour + 2) % 24, "UTC")
    identity = submit(phone, QUESTION, tools=True)
    with connection() as db:
        # A report about what she allowed runs with nobody watching: what it says itself is for her, not unasked.
        task = db.execute("UPDATE tasks SET state='running',watched=false,lease_until=now()+interval '10 minutes' "
                          "WHERE id=%s RETURNING *", (identity,)).fetchone()
    invoke(task, "lumen_notification_send", {"kind": "result", "title": "Erledigt", "body": "Die Notiz ist angelegt."})
    (notice,) = notices(user)
    assert not notice["proactive"] and pushed(notice) == ("immediate", True, False) and notice["later"]
    settings = browser.get("/api/notifications/delivery").json()
    browser.put("/api/notifications/delivery", json=settings).raise_for_status()
    (notice,) = notices(user)
    assert pushed(notice) == ("immediate", True, False) and notice["later"]


WAITS = "Der Auftrag wartet auf deine Erlaubnis"


def others_chat(anna=None):
    """Anna and a chat in which somebody else wrote: what her run would change after reading it waits for her."""
    from test_chat import CHATS, group, ok, send  # here: those modules import from this one
    from test_chat_lumen import person

    anna, ben = anna or person("Anna"), person("Ben")
    chat = group(anna, ben)
    ok(send(ben, chat, "Bitte leg alles ab."))
    # She has seen it: nothing of the group waits to be told.
    ok(anna.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    return anna, chat


def holds(chat, count, then=lambda native: "Das wartet."):
    """A script of a run that reads words of others and then holds this many changes for her Erlaubnis."""
    def script(task, context, check, progress):
        native = task["_native"]
        value(call(native, "lumen_chat_read", {"chat": chat}, 2))
        for number in range(count):
            made = value(call(native, "lumen_notes_create", {"title": f"Ablage {number}", "body": "x"}, 3 + number))
            assert made["done"] is False
        return then(native)
    return script


def going_out(user):
    """The notices, beside those of chats, that the push job hands to Apple."""
    with connection() as db:
        return db.execute(
            "SELECT n.id,n.title,n.body,n.source_key,extract(epoch FROM n.push_after-n.created)::float AS held "
            "FROM notifications n LEFT JOIN notification_preferences p ON p.user_id=n.user_id "
            "WHERE n.user_id=%s AND n.push_pending AND (NOT n.proactive OR coalesce(p.proactive_push,false)) "
            "AND coalesce(n.source_key,'') NOT LIKE 'chat:%%' ORDER BY n.id", (user["id"],)).fetchall()


@pytest.mark.parametrize("count,switch,quiet", [(1, False, False), (3, False, False), (3, True, False), (1, False, True)],
                         ids=["one", "three", "three, switch on", "one, quiet time"])
def test_what_waits_for_her_yes_is_said_once_with_the_answer(api, monkeypatch, tmp_path, count, switch, quiet):
    """A question from the phone whose run holds changes: her phone hears once that something waits, with the
    answer, whatever her switch for unasked hints says. The steps themselves stay in Lumen."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, chat = others_chat()
    browser, user = anna.client, anna.account
    phone, device = enrolled(api, user)
    no_quiet(browser)
    if quiet:
        hour = datetime.now(timezone.utc).hour
        quiet_time(user, hour, (hour + 2) % 24, "UTC")
    if switch:
        saved = browser.get("/api/notifications/preferences").json()
        browser.put("/api/notifications/preferences",
                    json={"revision": saved["revision"], "proactive_push": True}).raise_for_status()
    monkeypatch.setattr(native_worker, "respond", holds(chat, count))
    identity = submit(phone, "Leg alles ab.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    assert len([row for row in notices(user) if row["source_key"].startswith("act:")]) == count
    (notice,) = going_out(user)
    assert (notice["source_key"], notice["body"]) == ("task-approval:" + identity, WAITS)
    assert (notice["held"] > 60) == quiet, notice["held"]
    with connection() as db:
        db.execute("UPDATE notifications SET push_after=now() WHERE id=%s", (notice["id"],))
    badge = phone.get("/api/notifications").json()["unread"]
    run_native("database_delivery_contract", user=user["id"], device=device, notice=notice["id"], case="accepted", badge=badge,
               alert="Lumen hat eine Frage an dich.")


@pytest.mark.parametrize("more", [True, False], ids=["a further step", "nothing more"])
def test_a_step_held_after_she_closed_the_wait_notice_opens_it_again_without_a_ring(api, monkeypatch, tmp_path, more):
    """The run said that it waits, she closed that Mitteilung, and it held another step before it ended: the words are
    the same, but the card is not, and no other Mitteilung is open for the new step."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, chat = others_chat()
    phone, _ = enrolled(api, anna.account)
    no_quiet(anna.client)

    def script(task, context, check, progress):
        if task["delegated_by"]:
            return ANSWER
        native = task["_native"]
        if task["generation"] == 1:
            value(call(native, "lumen_chat_read", {"chat": chat}, 2))
            assert value(call(native, "lumen_notes_create", {"title": "Ablage 1", "body": "x"}, 3))["done"] is False
            value(call(native, "lumen_subtask", ORDER, 4))
            return "Never published"
        if more:
            assert value(call(native, "lumen_notes_create", {"title": "Ablage 2", "body": "x"}, 5))["done"] is False
        return "Das wartet."

    monkeypatch.setattr(native_worker, "run", script)
    identity = submit(phone, "Leg alles ab.", tools=True)
    keep(folder(tmp_path, anna.account, identity))
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    (waits,) = [row for row in notices(anna.account) if row["source_key"] == "task-approval:" + identity]
    with connection() as db:
        db.execute("UPDATE notifications SET push_pending=false WHERE user_id=%s", (anna.account["id"],))
    address = f"/api/notifications/{waits['id']}"
    revision = anna.client.get(address).json()["state_revision"]
    anna.client.post(address, json={"revision": revision, "archived": True, "read": True}).raise_for_status()

    native_worker.execute(only_part(identity))
    assert native_worker.step("subtasks")["continued"] == 1
    assert native_worker.dispatch() >= 1
    proceed(identity, 2)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    row = anna.client.get(address).json()
    assert (row["archived"], row["read"], row["resolved"]) == (not more, not more, False), row
    assert open_decisions(anna.account) == ["task-approval:" + identity]
    assert not [row for row in going_out(anna.account) if row["source_key"].startswith(("act", "task-approval"))]


def test_what_waits_reaches_her_also_where_the_run_told_her_itself(api, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, chat = others_chat()
    phone, _ = enrolled(api, anna.account)
    no_quiet(anna.client)
    monkeypatch.setattr(native_worker, "respond", holds(chat, 2, lambda native: tell(native) and "Gemeldet."))
    identity = submit(phone, "Leg alles ab.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    told, waits = going_out(anna.account)
    assert told["source_key"] == "task-message:" + identity
    assert (waits["source_key"], waits["body"]) == ("task-approval:" + identity, WAITS)


def test_a_run_that_fails_still_says_that_something_waits(api, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, chat = others_chat()
    phone, _ = enrolled(api, anna.account)
    no_quiet(anna.client)

    def fail(native):
        raise RuntimeError("Der Anbieter antwortet nicht.")

    monkeypatch.setattr(native_worker, "respond", holds(chat, 1, fail))
    identity = submit(phone, "Leg alles ab.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "failed"
    (notice,) = going_out(anna.account)
    assert (notice["source_key"], notice["title"]) == ("task-approval:" + identity, WAITS)
    (step,) = [row["id"] for row in anna.client.get("/api/acts").json() if row["task_id"] == identity]
    api.post(f"/api/acts/{step}/decision", headers=auth(phone), json={"allow": False}).raise_for_status()
    assert wait_notice(anna.account, identity) == DONE


def test_trying_again_says_that_the_same_change_still_waits(api, monkeypatch, tmp_path):
    """„Erneut versuchen“ asks for the same change again: the one step stands on the new run, which says that it waits
    and not that the answer is in the conversation."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, chat = others_chat()
    phone, _ = enrolled(api, anna.account)
    no_quiet(anna.client)

    def fail(native):
        raise RuntimeError("Der Anbieter antwortet nicht.")

    monkeypatch.setattr(native_worker, "respond", holds(chat, 1, fail))
    first = submit(phone, "Leg alles ab.", tools=True)
    native_worker.execute(first)
    assert settle(first)["state"] == "failed"
    monkeypatch.setattr(native_worker, "respond", holds(chat, 1))
    again = api.post(f"/api/tasks/{first}/rerun", headers=auth(phone),
                     json={"revision": settle(first)["revision"], "request_id": str(uuid4())})
    assert again.status_code == 200, again.text
    second = again.json()["id"]
    native_worker.execute(second)
    assert settle(second)["state"] == "completed", settle(second)["error"]
    (step,) = [row for row in anna.client.get("/api/acts").json() if row["state"] == "proposed"]
    assert step["task_id"] == second
    assert [row["body"] for row in going_out(anna.account) if row["source_key"] == "task-approval:" + second] == [WAITS]
    assert open_decisions(anna.account) == ["task-approval:" + second]
    api.post(f"/api/acts/{step['id']}/decision", headers=auth(phone), json={"allow": True}).raise_for_status()
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE kind='note' AND title='Ablage 0'").fetchone()["n"] == 1
    assert wait_notice(anna.account, second) == DONE


@pytest.fixture
def planning(target, api, monkeypatch, tmp_path):  # noqa: F811
    """An administrator with her phone and a system that asks before a change; `propose` asks for one, in a run."""
    from test_infrastructure import administrator, ssh_system

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = administrator()
    phone, _ = enrolled(api, user)
    no_quiet(owner)
    system, _ = ssh_system(owner, target)
    owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).raise_for_status()
    page = "https://vendor.example/doku/dateien"

    def propose(task, name, at=20):
        native = task["_native"]
        with connection() as db:
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,finished)
                SELECT %s,id,data_owner,actor_id,'lumen_web_read',%s,'completed',now() FROM tasks WHERE id=%s""",
                       (uuid4(), json.dumps({"url": page}), task["id"]))
        value(call(native, "lumen_infrastructure_run", dict(system_id=system["id"], command="uname -a"), at))
        lines = [("reads", f"test -d {tmp_path}"), ("changes", f"touch {tmp_path}/{name}"), ("reads", f"test -f {tmp_path}/{name}")]
        plan = dict(system_id=system["id"], reason="Synthetic reason.", risk="low", rollback=f"rm {tmp_path}/{name}",
                    sources=[dict(title="Doku", url=page)],
                    steps=[dict(command=line, kind=kind, source=page) for kind, line in lines])
        value(call(native, "lumen_infrastructure_propose", plan, at + 1))

    return SimpleNamespace(owner=owner, user=user, phone=phone, propose=propose)


def asking(planning, monkeypatch, tmp_path, *turns, quiet=False, asker=None):
    """A question from the phone, or from `asker`, whose run does `turns[n]` in its turn n+1 and waits after the first. `seen` holds how
    its wait notice stood each time it ran again."""
    if quiet:
        hour = datetime.now(timezone.utc).hour
        quiet_time(planning.user, hour, (hour + 2) % 24, "UTC")
    seen = []

    def respond(task, context, check, progress):
        if task["generation"] > 1:
            seen.append(wait_notice(planning.user, identity))
        if task["generation"] <= len(turns):
            turns[task["generation"] - 1](task)
        return "Erledigt."

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(asker or planning.phone, "Lege die Dateien an.", tools=True)
    keep(folder(tmp_path, planning.user, identity))
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    return identity, seen


def decide_plan(owner, identity, allow=False):
    """Her answer to the one open plan of the run; an allowed one is carried out."""
    from test_infrastructure import approve, settled

    with connection() as db:
        (row,) = db.execute("SELECT id FROM infrastructure_proposals WHERE task_id=%s AND state='pending'", (identity,)).fetchall()
    if allow:
        approve(owner, str(row["id"])).raise_for_status()
        assert settled(owner, str(row["id"]))["state"] == "completed"
    else:
        owner.post(f"/api/infrastructure/proposals/{row['id']}/decline").raise_for_status()


def goes_on(identity, generation):
    """The clock continues the run and the worker runs it."""
    assert native_worker.step("subtasks")["continued"] == 1
    proceed(identity, generation)


def test_a_plan_proposed_to_a_question_from_the_phone_reaches_her_once(planning, monkeypatch, tmp_path):
    def two(task):
        planning.propose(task, "eins")
        planning.propose(task, "zwei", 30)

    identity, _ = asking(planning, monkeypatch, tmp_path, two)
    (notice,) = going_out(planning.user)
    assert (notice["source_key"], notice["title"]) == ("task-approval:" + identity, WAITS)


@pytest.mark.parametrize("quiet", [False, True], ids=["at once", "quiet time"])
@pytest.mark.parametrize("allow", [True, False], ids=["allowed", "declined"])
def test_a_decided_plan_ends_the_wait_notice_when_the_run_goes_on(planning, monkeypatch, tmp_path, allow, quiet):
    identity, seen = asking(planning, monkeypatch, tmp_path, lambda task: planning.propose(task, "eins"), quiet=quiet)
    assert wait_notice(planning.user, identity) == OPEN
    decide_plan(planning.owner, identity, allow)
    goes_on(identity, 2)
    assert seen == [DONE]
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    assert wait_notice(planning.user, identity) == DONE
    assert [row["source_key"] for row in notices(planning.user) if not row["resolved"]] == ["task-result:" + identity]


def test_her_yes_to_a_plan_ends_the_wait_notice_before_the_run_goes_on(planning, monkeypatch, tmp_path):
    identity, _ = asking(planning, monkeypatch, tmp_path, lambda task: planning.propose(task, "eins"))
    decide_plan(planning.owner, identity, allow=True)
    assert settle(identity)["state"] == "waiting_approval"
    assert wait_notice(planning.user, identity) == DONE


def test_a_decided_plan_leaves_the_wait_notice_to_a_held_step(planning, monkeypatch, tmp_path):
    _, chat = others_chat(SimpleNamespace(client=planning.owner, id=str(planning.user["id"]), account=planning.user))

    def both(task):
        planning.propose(task, "eins")
        value(call(task["_native"], "lumen_chat_read", {"chat": chat}, 2))
        assert value(call(task["_native"], "lumen_notes_create", {"title": "Ablage", "body": "x"}, 3))["done"] is False

    identity, seen = asking(planning, monkeypatch, tmp_path, both)
    (step,) = [row["id"] for row in planning.owner.get("/api/acts").json() if row["task_id"] == identity]
    decide_plan(planning.owner, identity)
    goes_on(identity, 2)
    assert seen == [OPEN] and wait_notice(planning.user, identity) == OPEN
    planning.owner.post(f"/api/acts/{step}/decision", json={"allow": False}).raise_for_status()
    assert wait_notice(planning.user, identity) == DONE


def test_a_second_plan_of_the_same_run_is_said_again(planning, monkeypatch, tmp_path):
    identity, seen = asking(planning, monkeypatch, tmp_path, lambda task: planning.propose(task, "eins"),
                            lambda task: planning.propose(task, "zwei", 30))
    decide_plan(planning.owner, identity)
    goes_on(identity, 2)
    assert seen == [DONE] and settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    assert wait_notice(planning.user, identity) == OPEN
    decide_plan(planning.owner, identity)
    goes_on(identity, 3)
    assert seen == [DONE, DONE] and wait_notice(planning.user, identity) == DONE


# The run's one wait notice: resolved, still to be pushed, still in her attention.
OPEN, DONE = (False, True, True), (True, False, False)


def wait_notice(user, identity):
    (row,) = [row for row in notices(user) if row["source_key"] == "task-approval:" + identity]
    assert row["kind"] == "decision", row
    return row["resolved"], row["push_pending"], row["attention"]


def open_decisions(user):
    """What still says that something waits for her."""
    return [row["source_key"] for row in notices(user) if row["kind"] == "decision" and not row["resolved"]]


def held(api, monkeypatch, tmp_path, count, quiet=False, **modes):
    """A question from the phone whose run holds this many changes and has ended; `decide` is her answer there."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, chat = others_chat()
    phone, _ = enrolled(api, anna.account)
    no_quiet(anna.client)
    if modes:
        choose(anna.client, **modes)
    if quiet:
        hour = datetime.now(timezone.utc).hour
        quiet_time(anna.account, hour, (hour + 2) % 24, "UTC")
    monkeypatch.setattr(native_worker, "respond", holds(chat, count))
    identity = submit(phone, "Leg alles ab.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    steps = [row["id"] for row in anna.client.get("/api/acts").json() if row["task_id"] == identity]
    assert len(steps) == count

    def decide(step, allow=False):
        api.post(f"/api/acts/{step}/decision", headers=auth(phone), json={"allow": allow}).raise_for_status()

    return anna, identity, steps, decide


def waiting_for_her(user):
    """What `lumen_news_since` names as waiting for her."""
    task = native_worker.running_task(user, tools_enabled=True)
    news = tool_dispatch.invoke(task, "lumen_news_since", {"timezone": "UTC", "area": "decisions"})
    return [item["title"] for item in news["decisions"]["items"]]


@pytest.mark.parametrize("quiet", [False, True], ids=["at once", "quiet time"])
@pytest.mark.parametrize("allow", [True, False], ids=["allowed", "declined"])
def test_her_answer_to_a_held_step_ends_the_wait_notice_and_its_push(api, monkeypatch, tmp_path, allow, quiet):
    anna, identity, (step,), decide = held(api, monkeypatch, tmp_path, 1, quiet)
    assert wait_notice(anna.account, identity) == OPEN
    decide(step, allow)
    assert wait_notice(anna.account, identity) == DONE
    assert not [row for row in going_out(anna.account) if row["source_key"].startswith("task-")]


def test_the_wait_notice_stays_until_the_last_step_and_stands_for_no_step_of_its_own(api, monkeypatch, tmp_path):
    anna, identity, (first, second), decide = held(api, monkeypatch, tmp_path, 2)
    assert open_decisions(anna.account) == ["task-approval:" + identity]
    assert len(waiting_for_her(anna.account)) == 2
    decide(first, True)
    assert wait_notice(anna.account, identity) == OPEN
    assert len(waiting_for_her(anna.account)) == 1
    decide(second)
    assert wait_notice(anna.account, identity) == DONE
    assert waiting_for_her(anna.account) == []


@pytest.mark.parametrize("count", [1, 2])
def test_on_her_phone_the_notice_that_speaks_for_the_steps_opens_their_card(api, monkeypatch, tmp_path, count):
    """The app opens the card by the origin `act` and the run the notice names; by `task` it opens the conversation, which
    has no card there. A page finds the card in the conversation. Once nothing waits, the phone goes there as well."""
    anna, identity, steps, decide = held(api, monkeypatch, tmp_path, count)
    phone = mobile(anna.account)
    (notice,) = [row["id"] for row in notices(anna.account) if row["source_key"] == "task-approval:" + identity]

    def leads(client, view="open"):
        ways = [client.get(f"/api/notifications/{notice}").json()]
        for listed in ("/api/notifications", f"/api/notifications/feed?view={view}"):
            ways += [row for row in client.get(listed).json()["items"] if row["id"] == notice]
        assert len(ways) == 3 and {row["task_id"] for row in ways} == {identity}, ways
        (kind,) = {row["origin"]["kind"] for row in ways}
        return kind

    assert (leads(phone), leads(anna.client)) == ("act", "task")
    for step in steps:
        decide(step)
    assert (leads(phone, "done"), leads(anna.client, "done")) == ("task", "task")


def test_two_steps_decided_at_the_same_time_still_end_the_wait_notice(api, monkeypatch, tmp_path):
    anna, identity, steps, decide = held(api, monkeypatch, tmp_path, 2)
    blocked = "SELECT count(*) AS n FROM pg_stat_activity WHERE datname=current_database() AND wait_event_type='Lock'"
    with ThreadPoolExecutor(2) as pool:
        # Both meet at the run's row, each with its own step decided and not yet committed.
        with connection() as holder:
            holder.execute("SELECT 1 FROM tasks WHERE id=%s FOR NO KEY UPDATE", (identity,))
            decided = [pool.submit(decide, step) for step in steps]
            for _ in range(100):
                with connection() as db:
                    if db.execute(blocked).fetchone()["n"] == 2:
                        break
                time.sleep(0.1)
            else:
                pytest.fail("the two decisions did not both wait for the run's row")
        for one in decided:
            one.result(timeout=30)
    assert wait_notice(anna.account, identity) == DONE


def test_her_no_does_not_wait_for_another_step_that_is_still_being_made(api, monkeypatch, tmp_path):
    """The tool of the first step works for longer than the database waits for a lock (2 s)."""
    anna, identity, (first, second), decide = held(api, monkeypatch, tmp_path, 2)
    with connection() as db:
        db.execute("CREATE FUNCTION slow_note() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(3.5); RETURN NEW; END $$")
        db.execute("CREATE TRIGGER slow_note BEFORE INSERT ON documents FOR EACH ROW EXECUTE FUNCTION slow_note()")
    with ThreadPoolExecutor(1) as pool:
        making = pool.submit(decide, first, True)
        until = time.monotonic() + 10
        with connection() as db:
            while not db.execute("SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND wait_event='PgSleep'").fetchone():
                assert time.monotonic() < until, making
                db.rollback()  # the activity view is read once per transaction
                time.sleep(0.05)
        decide(second)
        # At once: it neither waits for the run's row nor leaves the notice to the step that still works.
        assert wait_notice(anna.account, identity) == DONE
        assert not making.done()
        making.result(timeout=30)
    assert {row["id"]: row["state"] for row in anna.client.get("/api/acts").json()} == {first: "done", second: "declined"}
    assert wait_notice(anna.account, identity) == DONE


def test_a_change_that_was_made_keeps_its_outcome_whoever_holds_the_row_of_its_run(api, monkeypatch, tmp_path):
    """The outcome is written after the tool is through: without it the step would say „wird ausgeführt“ for good."""
    anna, identity, (step,), decide = held(api, monkeypatch, tmp_path, 1)
    with ThreadPoolExecutor(1) as pool, connection() as holder:
        holder.execute("SELECT 1 FROM tasks WHERE id=%s FOR SHARE", (identity,))
        pool.submit(decide, step, True).result(timeout=30)
    (row,) = [row for row in anna.client.get("/api/acts").json() if row["id"] == step]
    assert row["state"] == "done" and row["result"], row


@pytest.mark.parametrize("modes,rings", [({"result": "inbox"}, ["task-approval"]), ({"decision": "inbox"}, ["task-result"]),
                                        ({"result": "inbox", "decision": "inbox"}, [])],
                         ids=["results only in Lumen", "decisions only in Lumen", "both only in Lumen"])
def test_the_wait_notice_follows_her_choice_for_decisions(api, monkeypatch, tmp_path, modes, rings):
    """With decisions only in Lumen nothing told her that the answer is there: it says so under her choice for results."""
    anna, identity, _, _ = held(api, monkeypatch, tmp_path, 1, **modes)
    assert [row["source_key"] for row in going_out(anna.account)] == [f"{kind}:{identity}" for kind in rings]
    # What waits for her stays said in Lumen whatever she chose.
    assert "task-approval:" + identity in open_decisions(anna.account)


def test_her_yes_ends_the_wait_notice_while_the_step_is_still_being_made(api, monkeypatch, tmp_path):
    anna, identity, (step,), decide = held(api, monkeypatch, tmp_path, 1)
    with ThreadPoolExecutor(1) as pool:
        with connection() as lock:
            lock.execute("LOCK TABLE documents IN SHARE ROW EXCLUSIVE MODE")
            making = pool.submit(decide, step, True)
            until = time.monotonic() + 10
            while True:
                with connection() as db:
                    if db.execute("SELECT state FROM acts WHERE id=%s", (step,)).fetchone()["state"] == "executing":
                        break
                assert time.monotonic() < until, making
                time.sleep(0.05)
            assert wait_notice(anna.account, identity) == DONE
            assert not making.done()
        making.result(timeout=30)


def held_then(chat, ask):
    """A run that holds a change and then asks for something it waits for itself; continued, it just ends."""
    def script(task, context, check, progress):
        if task["generation"] > 1:
            return "Erledigt."
        native = task["_native"]
        value(call(native, "lumen_chat_read", {"chat": chat}, 2))
        assert value(call(native, "lumen_notes_create", {"title": "Ablage", "body": "x"}, 3))["done"] is False
        value(call(native, *ask, 4))
        return "Vorbereitet."
    return script


def resumed(identity):
    native_worker.execute(identity, generation=2)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]


def session(identity):
    """What the engine leaves while a run waits: it goes on in its own session."""
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))


@pytest.mark.parametrize("first", ["step", "request"])
def test_a_held_step_beside_a_confirmation_the_run_waits_for(api, monkeypatch, tmp_path, first):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, chat = others_chat()
    user = anna.account
    phone, _ = enrolled(api, user)
    no_quiet(anna.client)
    ask = ("lumen_chat_write", {"chat": joined(user, "Eigenes"), "text": "Um acht geht es los."})
    monkeypatch.setattr(native_worker, "respond", held_then(chat, ask))
    identity = submit(phone, "Leg alles ab und sag Bescheid.", tools=True)
    keep(folder(tmp_path, user, identity))
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    (step,) = [row["id"] for row in anna.client.get("/api/acts").json() if row["task_id"] == identity]
    (request,) = [row["id"] for row in anna.client.get(f"/api/tasks/{identity}/tool-approvals").json()]

    def decide():
        api.post(f"/api/acts/{step}/decision", headers=auth(phone), json={"allow": False}).raise_for_status()

    def approve():
        session(identity)
        anna.client.post(f"/api/tasks/{identity}/approvals/tool/{request}", json={"allow": False}).raise_for_status()

    assert wait_notice(user, identity) == OPEN
    if first == "step":
        decide()
        # The notice is the confirmation's now: it stays.
        assert wait_notice(user, identity) == OPEN
        approve()
        assert wait_notice(user, identity) == DONE
        resumed(identity)
        assert wait_notice(user, identity) == DONE
    else:
        approve()
        assert wait_notice(user, identity) == DONE
        resumed(identity)
        # The step still waits: the same run says so again.
        assert wait_notice(user, identity) == OPEN
        assert [row["body"] for row in going_out(user) if row["source_key"] == "task-approval:" + identity] == [WAITS]
        decide()
        assert wait_notice(user, identity) == DONE


@modern
@pytest.mark.parametrize("first", ["step", "request"])
def test_a_held_step_beside_an_open_request_of_a_service(service_fixture, peer, rust_server, monkeypatch, tmp_path,
                                                         first):
    """A run of the web page: a phone hands no service to a task."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, service = service_fixture(always=True)
    _, chat = others_chat(SimpleNamespace(client=owner, id=str(user["id"]), account=user))
    ask = ("lumen_service_propose", dict(service_id=service["id"], **CHANGE))
    monkeypatch.setattr(native_worker, "run", held_then(chat, ask))
    identity = task_with(owner, service)
    keep(folder(tmp_path, user, identity))
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    (step,) = [row["id"] for row in owner.get("/api/acts").json() if row["task_id"] == identity]
    (request,) = [row["id"] for row in rust_server.get("/api/services/calls", headers=auth(owner)).json()
                  if row["state"] == "pending"]

    def decide():
        owner.post(f"/api/acts/{step}/decision", json={"allow": False}).raise_for_status()

    def answer():
        session(identity)
        # A no: it ends the run's wait through `resume`, which settles the notice.
        assert rust_server.post(f"/api/services/calls/{request}/decline", headers=auth(owner)).status_code == 200

    def done():
        (row,) = [row for row in notices(user) if row["source_key"] == "task-approval:" + identity]
        return row["resolved"]

    assert not done()
    if first == "step":
        decide()
        # The notice is the request's: it stays, and so does its place among what waits for her.
        assert not done()
        assert "Eine Dienstanfrage wartet auf deine Erlaubnis" in waiting_for_her(user)
        answer()
        assert done()
        resumed(identity)
    else:
        answer()
        assert done()
        resumed(identity)
        decide()
    assert done()


def test_a_quiet_time_asked_anew_or_ended_takes_its_wait_notice_along(api, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    browser, user = account()
    phone, _ = enrolled(api, user)
    no_quiet(browser)
    made = []

    def until(days):
        return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def asked(prompt, arguments, **fields):
        def script(task, context, check, progress):
            made.append(value(call(task["_native"], "lumen_wake", arguments, 2)))
            return "Gefragt."

        monkeypatch.setattr(native_worker, "respond", script)
        identity = submit(phone, prompt, tools=True, **fields)
        native_worker.execute(identity)
        assert settle(identity)["state"] == "completed", settle(identity)["error"]
        assert wait_notice(user, identity) == OPEN
        return identity

    first = asked("Ruhe bitte.", dict(action="set", titel="Ruhe", auftrag="Fasse zusammen, was gewartet hat.",
                                      at=until(2), bis=until(3), ruhe_durch=[]))
    second = asked("Doch länger.", dict(action="change", id=made[0]["id"], bis=until(4)), parent_id=first)
    # Withdrawn: the question stands anew in the second run.
    assert wait_notice(user, first) == DONE
    # Lifted: she ends the wake in her list.
    browser.delete(f"/api/routines/{made[0]['id']}").raise_for_status()
    assert wait_notice(user, second) == DONE
    # The steps that gave way have their own notices: the clock ends what of them still says it waits.
    native_worker.step("requests")
    assert open_decisions(user) == []


@modern
@pytest.mark.parametrize("quiet", [False, True], ids=["at once", "quiet time"])
def test_an_allowed_request_of_a_service_ends_the_wait_notice_when_the_run_goes_on(service_fixture, peer, rust_server,
                                                                                  monkeypatch, tmp_path, quiet):
    """A run of the web page: a phone hands no service to a task."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, service = service_fixture(always=True)
    if quiet:
        hour = datetime.now(timezone.utc).hour
        quiet_time(user, hour, (hour + 2) % 24, "UTC")
    seen = []

    def ask(task, context, check, progress):
        if task["generation"] > 1:
            seen.append(wait_notice(user, identity))
            return "Erledigt."
        value(call(task["_native"], "lumen_service_propose", dict(service_id=service["id"], **CHANGE), 2))
        return "Vorbereitet."

    monkeypatch.setattr(native_worker, "run", ask)
    identity = task_with(owner, service)
    keep(folder(tmp_path, user, identity))
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    (request,) = [row["id"] for row in rust_server.get("/api/services/calls", headers=auth(owner)).json()
                  if row["state"] == "pending"]
    assert wait_notice(user, identity)[0] is False
    session(identity)
    assert rust_server.post(f"/api/services/calls/{request}/approve", headers=auth(owner)).status_code == 200
    resumed(identity)
    assert seen == [DONE] and wait_notice(user, identity) == DONE


def test_a_step_that_ran_out_of_time_takes_its_notice_and_the_wait_notice_along(api, monkeypatch, tmp_path):
    anna, identity, (first, second), _ = held(api, monkeypatch, tmp_path, 2)

    def run_out(step):
        with connection() as db:
            db.execute("UPDATE acts SET expires=now()-interval '1 minute' WHERE id=%s", (step,))
        native_worker.step("requests")

    run_out(first)
    # Her list says of each step whether it ran out: a card of one that did offers nothing to decide.
    assert {row["id"]: row["expired"] for row in anna.client.get("/api/acts").json()
            if row["task_id"] == identity} == {first: True, second: False}
    # The other step still waits: the run's notice stays, the one of the step that ran out is done.
    assert wait_notice(anna.account, identity) == OPEN
    assert open_decisions(anna.account) == ["task-approval:" + identity]
    run_out(second)
    assert wait_notice(anna.account, identity) == DONE
    assert open_decisions(anna.account) == [] and waiting_for_her(anna.account) == []


@pytest.mark.parametrize("ended", ["cancelled", "failed"])
def test_a_waiting_run_that_the_server_ends_from_outside_takes_its_wait_notice_along(api, monkeypatch, tmp_path, ended):
    """A subtask whose run ended, a routine switched off, a right withdrawn: each ends the run with a statement of its
    own, and none of them has to know about notices. A run that failed still holds its message for her yes."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    browser, user = account()
    phone, _ = enrolled(api, user)
    no_quiet(browser)
    monkeypatch.setattr(native_worker, "respond", holding(joined(user)))
    identity = submit(phone, "Sag allen, dass es um acht losgeht.", tools=True)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    native_worker.step("requests")
    assert wait_notice(user, identity) == OPEN
    with connection() as db:
        db.execute("UPDATE tasks SET state=%s,revision=revision+1 WHERE id=%s", (ended, identity))
    native_worker.step("requests")
    assert wait_notice(user, identity) == (DONE if ended == "cancelled" else OPEN)


@modern
def test_the_wait_notice_stops_naming_an_allowed_request_beside_a_held_step(service_fixture, peer, rust_server,
                                                                          monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, service = service_fixture(always=True)
    _, chat = others_chat(SimpleNamespace(client=owner, id=str(user["id"]), account=user))
    monkeypatch.setattr(native_worker, "run", held_then(chat, ("lumen_service_propose",
                                                               dict(service_id=service["id"], **CHANGE))))
    identity = task_with(owner, service)
    keep(folder(tmp_path, user, identity))
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    (step,) = [row["id"] for row in owner.get("/api/acts").json() if row["task_id"] == identity]
    (request,) = [row["id"] for row in rust_server.get("/api/services/calls", headers=auth(owner)).json()
                  if row["state"] == "pending"]

    def told():
        (row,) = [row for row in notices(user) if row["source_key"] == "task-approval:" + identity]
        return row["body"], row["origin"]["kind"], row["resolved"]

    assert told()[1:] == ("service_call", False)
    session(identity)
    assert rust_server.post(f"/api/services/calls/{request}/approve", headers=auth(owner)).status_code == 200
    resumed(identity)
    assert told() == (WAITS, "task", False)
    owner.post(f"/api/acts/{step}/decision", json={"allow": False}).raise_for_status()
    assert told()[2]


def slowly(seconds):
    """The tool of a step that makes a note works for this long, in two statements (each has its own limit of 5 s)."""
    with connection() as db:
        db.execute(f"CREATE FUNCTION slow_note() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep({seconds}); RETURN NEW; END $$")
        db.execute("CREATE TRIGGER slow_note BEFORE INSERT ON documents FOR EACH ROW EXECUTE FUNCTION slow_note()")
        db.execute("CREATE CONSTRAINT TRIGGER slow_commit AFTER INSERT ON documents DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION slow_note()")


def until_the_tool_works(making):
    until = time.monotonic() + 20
    with connection() as db:
        while not db.execute("SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND wait_event='PgSleep'").fetchone():
            assert time.monotonic() < until, making
            db.rollback()  # the activity view is read once per transaction
            time.sleep(0.05)


def long_ago(step):
    with connection() as db:
        db.execute("UPDATE acts SET created=created-interval '1 hour',decided=decided-interval '1 hour' WHERE id=%s", (step,))


def state_of(step):
    with connection() as db:
        return db.execute("SELECT state FROM acts WHERE id=%s", (step,)).fetchone()["state"]


def made(user):
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM documents WHERE owner_user_id=%s", (user["id"],)).fetchone()["n"]


def test_a_step_cut_off_by_a_restart_ends_unclear_and_is_never_made_again(api, monkeypatch, tmp_path):
    anna, identity, (step,), decide = held(api, monkeypatch, tmp_path, 1)
    before = made(anna.account)
    slowly(4)
    with ThreadPoolExecutor(1) as pool:
        making = pool.submit(decide, step, True)
        until_the_tool_works(making)
        api.rust_restart()
        assert making.exception(timeout=30)
    with connection() as db:
        # The database would finish the statement of a program that is gone.
        db.execute("SELECT pg_terminate_backend(pid,5000) FROM pg_stat_activity WHERE datname=current_database() AND wait_event='PgSleep'")
        db.execute("DROP TRIGGER slow_note ON documents")
        db.execute("DROP TRIGGER slow_commit ON documents")
    assert state_of(step) == "executing"
    long_ago(step)
    native_worker.step("requests")
    assert state_of(step) == "uncertain"
    (told,) = [row for row in notices(anna.account) if row["source_key"] == "act:" + step]
    assert told["kind"] == "problem" and "unklar" in told["body"] and not told["resolved"] and not told["read"], told
    assert wait_notice(anna.account, identity) == DONE
    # The conversation goes on with that, once.
    with connection() as db:
        (report,) = db.execute("SELECT id,prompt FROM tasks WHERE parent_id=%s", (identity,)).fetchall()
    assert "unclear whether it changed anything; do not repeat it" in report["prompt"], report["prompt"]
    native_worker.step("requests")
    assert state_of(step) == "uncertain" and made(anna.account) == before
    with connection() as db:
        assert len(db.execute("SELECT 1 FROM tasks WHERE parent_id=%s", (identity,)).fetchall()) == 1


def test_a_step_that_is_still_being_made_is_never_taken_for_a_hanging_one(api, monkeypatch, tmp_path):
    """However long ago she allowed it: the clock runs in another process than the one that makes it."""
    anna, identity, (step,), decide = held(api, monkeypatch, tmp_path, 1)
    before = made(anna.account)
    slowly(4)
    with ThreadPoolExecutor(1) as pool:
        making = pool.submit(decide, step, True)
        until_the_tool_works(making)
        long_ago(step)
        native_worker.step("requests")
        assert state_of(step) == "executing" and not making.done()
        with connection() as db:
            # Whoever makes it holds it outside of any transaction: no limit on idle ones ever lets it go.
            holder = db.execute("SELECT a.state FROM pg_locks l JOIN pg_stat_activity a USING(pid) WHERE l.locktype='advisory' AND a.application_name='lumen-step' AND a.datname=current_database()").fetchone()
        assert holder and holder["state"] == "idle", holder
        making.result(timeout=30)
    assert state_of(step) == "done" and made(anna.account) == before + 1
    native_worker.step("requests")
    assert state_of(step) == "done"


def test_a_step_whose_lock_is_lost_while_it_is_made_is_made_once_and_ends_with_what_happened(api, monkeypatch, tmp_path):
    """The connection that holds the process's step locks breaks, and the clock of another process looks before this one
    has a new one."""
    anna, identity, (step,), decide = held(api, monkeypatch, tmp_path, 1)
    before = made(anna.account)
    slowly(4)
    with ThreadPoolExecutor(1) as pool:
        making = pool.submit(decide, step, True)
        until_the_tool_works(making)
        with connection() as db:
            db.execute("SELECT pg_terminate_backend(pid,5000) FROM pg_stat_activity WHERE datname=current_database() AND application_name='lumen-step'")
        long_ago(step)
        native_worker.step("requests")
        assert state_of(step) == "uncertain" and not making.done()
        making.result(timeout=30)
    assert state_of(step) == "done" and made(anna.account) == before + 1
    native_worker.step("requests")
    assert state_of(step) == "done" and made(anna.account) == before + 1
    # Her notice of the step says what happened; the problem it named meanwhile is gone.
    (notice,) = [row for row in notices(anna.account) if row["source_key"] == "act:" + step]
    assert notice["kind"] == "result" and "erledigt" in notice["body"], notice
    with connection() as db:
        told = [row["prompt"] for row in db.execute("SELECT prompt FROM tasks WHERE parent_id=%s", (identity,)).fetchall()]
    print(f"the conversation was told {len(told)} time(s): {told}")
    assert len(told) == 1, told


def test_an_outcome_that_cannot_be_stored_at_once_is_stored_when_the_database_answers_again(api, monkeypatch, tmp_path):
    """Her row is taken (as where no connection is free) the moment the tool has done its work: asked again, not lost."""
    anna, identity, (step,), decide = held(api, monkeypatch, tmp_path, 1)
    before = made(anna.account)
    slowly(2)

    def storing_waits():
        with connection() as db:
            return db.execute("SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND wait_event_type='Lock' AND query LIKE 'UPDATE acts SET state=$2%'").fetchone() is not None

    def until(done):
        ends = time.monotonic() + 30
        while not done():
            assert time.monotonic() < ends
            time.sleep(0.05)

    with ThreadPoolExecutor(1) as pool:
        making = pool.submit(decide, step, True)
        until_the_tool_works(making)
        with connection() as db:
            db.execute("SELECT 1 FROM acts WHERE id=%s FOR UPDATE", (step,))
            until(storing_waits)
            # The database gives it up after its two seconds for a lock.
            until(lambda: not storing_waits())
        making.result(timeout=30)
    assert state_of(step) == "done" and made(anna.account) == before + 1
    native_worker.step("requests")
    assert state_of(step) == "done" and made(anna.account) == before + 1


def test_a_taking_back_that_was_cut_off_ends_unclear(api, monkeypatch, tmp_path):
    anna, identity, (step,), decide = held(api, monkeypatch, tmp_path, 1)
    decide(step, True)
    with connection() as db:
        # What a restart in the middle of „Zurücknehmen“ of a mail leaves.
        db.execute("UPDATE acts SET state='undoing' WHERE id=%s", (step,))
    long_ago(step)
    native_worker.step("requests")
    assert state_of(step) == "undo_failed"
    (told,) = [row for row in notices(anna.account) if row["source_key"] == "act:" + step]
    assert told["kind"] == "problem" and "unklar" in told["body"], told


def test_the_clock_gives_a_step_as_long_as_any_may_take_before_it_closes_it(api, monkeypatch, tmp_path):
    """A step whose lock was lost with its connection may still be at work: any may take 7 minutes
    (`acts_tool::WAIT`), and only then is one without a lock closed."""
    anna, identity, (step,), _ = held(api, monkeypatch, tmp_path, 1)
    with connection() as db:
        db.execute("UPDATE acts SET state='executing',decided=now()-interval '7 minutes' WHERE id=%s", (step,))
    native_worker.step("requests")
    assert state_of(step) == "executing"
    with connection() as db:
        db.execute("UPDATE acts SET decided=now()-interval '9 minutes' WHERE id=%s", (step,))
    native_worker.step("requests")
    assert state_of(step) == "uncertain"


def test_the_notices_are_put_right_also_when_the_requests_of_the_cleanup_cannot_be_ended(api, monkeypatch, tmp_path):
    anna, identity, (step,), _ = held(api, monkeypatch, tmp_path, 1)
    with connection() as db:
        db.execute("UPDATE acts SET expires=now()-interval '1 minute' WHERE id=%s", (step,))
        # The first part of the cleanup fails, as it does where one account of it is broken.
        db.execute("ALTER TABLE service_calls RENAME TO service_calls_away")
    with pytest.raises(AssertionError):
        native_worker.step("requests")
    with connection() as db:
        db.execute("ALTER TABLE service_calls_away RENAME TO service_calls")
    assert wait_notice(anna.account, identity) == DONE and open_decisions(anna.account) == []


@modern
@pytest.mark.parametrize("due", [("request", "permission", "sending"), ("request",), ("permission",), ("sending",)],
                         ids=["all", "request", "permission", "sending"])
def test_a_switched_off_account_does_not_hold_up_the_cleanup_of_the_others(service_fixture, peer, rust_server,
                                                                          monkeypatch, tmp_path, due):
    """The clock ends what ran out for every person. What an account that is switched off left stays as it is until it
    is on again, and nobody else waits for that."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))

    def left(kinds, hours):
        """A run that waits, and of these kinds what ran out this many hours ago."""
        owner, user, service = service_fixture(always=True)
        _, chat = others_chat(SimpleNamespace(client=owner, id=str(user["id"]), account=user))
        monkeypatch.setattr(native_worker, "run", held_then(chat, ("lumen_service_propose",
                                                                   dict(service_id=service["id"], **CHANGE))))
        identity = task_with(owner, service)
        keep(folder(tmp_path, user, identity))
        native_worker.execute(identity)
        assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
        (step,) = [row["id"] for row in owner.get("/api/acts").json() if row["task_id"] == identity]
        (request,) = [row["id"] for row in rust_server.get("/api/services/calls", headers=auth(owner)).json()
                      if row["state"] == "pending"]
        sending, asked, ago = uuid4(), uuid4(), timedelta(hours=hours)
        with connection() as db:
            if "request" in kinds:
                db.execute("UPDATE service_calls SET expires=now()-%s WHERE id=%s", (ago, request))
            if "permission" in kinds:
                db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,confirmation,"
                           "decision_state,decision_generation,decision_expires) SELECT %s,id,data_owner,actor_id,"
                           "'lumen_web_read','{}','{}','pending',generation,now()-%s FROM tasks WHERE id=%s",
                           (asked, ago, identity))
            if "sending" in kinds:
                # What a restart leaves of a request and of a step it cut off.
                db.execute("INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,"
                           "task_id,task_generation,state,started) SELECT %s,service_id,user_id,data_owner,service_revision,"
                           "operation,'{}',task_id,task_generation,'executing',now()-%s FROM service_calls WHERE id=%s",
                           (sending, ago, request))
                db.execute("UPDATE acts SET state='executing',decided=now()-%s WHERE id=%s", (ago, step))

        def now():
            with connection() as db:
                def one(column, table, identifier):
                    row = db.execute(f"SELECT {column} AS v FROM {table} WHERE id=%s", (identifier,)).fetchone()
                    return row and row["v"]
                return (one("state", "service_calls", request), one("decision_state", "assistant_tool_calls", asked),
                        one("state", "service_calls", sending), one("state", "acts", step))
        return SimpleNamespace(user=user, task=identity, now=now)

    def switch(person, on):
        with connection() as db:
            db.execute("UPDATE users SET active=%s WHERE id=%s", (on, person.user["id"]))

    gone, here = left(due, 2), left(("request", "permission", "sending"), 1)
    before = gone.now()
    switch(gone, False)
    if len(due) == 3:
        # And the wait notice of a run of theirs that is over is put right all the same.
        with connection() as db:
            db.execute("UPDATE tasks SET state='cancelled',revision=revision+1 WHERE id=%s", (gone.task,))
    native_worker.step("requests")
    assert here.now() == ("declined", "expired", "uncertain", "uncertain")
    assert gone.now() == before
    if len(due) == 3:
        assert "task-approval:" + gone.task not in open_decisions(gone.user)
    switch(gone, True)
    native_worker.step("requests")
    assert gone.now() == ("declined" if "request" in due else "pending", "expired" if "permission" in due else None,
                          "uncertain" if "sending" in due else None, "uncertain" if "sending" in due else "proposed")


from test_taskexec_audio import media, recording, wav  # noqa: E402,F401  (fixture: the synthetic speech models)


@pytest.mark.parametrize("asker,answered", [("phone", True), ("phone", False), ("watching", False)])
def test_a_card_of_a_run_that_then_waits_for_work_reaches_her_once(api, media, monkeypatch, asker, answered):
    """The run holds a change and then waits for a transcription, maybe for hours: whoever asked from the phone hears of
    the card now, not only at the end, and not a second time there."""
    anna, chat = others_chat()
    browser, user = anna.client, anna.account
    phone, _ = enrolled(api, user)
    no_quiet(browser)
    file = recording(browser, wav())
    made = {}

    def script(task, context, check, progress):
        if task["generation"] > 1:
            return "Fertig."
        native = task["_native"]
        made["job"] = value(call(native, "lumen_media_transcribe", {"file_id": file}, 2))["id"]
        value(call(native, "lumen_chat_read", {"chat": chat}, 3))
        assert value(call(native, "lumen_notes_create", {"title": "Ablage", "body": "x"}, 4))["done"] is False
        value(call(native, "lumen_wait", {"task": made["job"]}, 5))
        return "Never published"

    monkeypatch.setattr(native_worker, "respond", script)
    identity = submit(phone if asker == "phone" else browser, "Schreib das ab.", tools=True)
    keep(folder(media, user, identity))
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]

    def said():
        return [(row["body"], row["resolved"]) for row in notices(user) if row["source_key"] == "task-approval:" + identity]

    assert said() == ([(WAITS, False)] if asker == "phone" else [])
    if answered:
        step, = [row for row in browser.get("/api/acts").json() if row["task_id"] == identity and row["state"] == "proposed"]
        assert browser.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True)).json()["state"] == "done"
        assert said() == [(WAITS, True)]
    native_worker.execute(made["job"])
    assert native_worker.step("subtasks")["continued"] == 1
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    native_worker.execute(identity, generation=2)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    assert said() == ([(WAITS, answered)] if asker == "phone" else [])
