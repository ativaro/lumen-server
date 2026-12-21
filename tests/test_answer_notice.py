"""Zielbild, Entscheidung 46: Lumen meldet sich, wenn ein Auftrag fertig ist, auf dem Gerät, von dem gefragt wurde.

A rule at the end of the one run (`taskexec::answered`): what the person asked from a device that can receive hints
is told with the ordinary result notice, by her delivery choice and quiet time. The model is scripted through the
debug engine seam; the sender talks to the local HTTP/2 stand-in of the push tests, never to Apple."""
from datetime import datetime, timezone

import pytest

import native_worker
from accounts import no_quiet, quiet_time
from database import connection
from rust_tool_fixture import drive_tools as drive_tools, invoke, native_routines as native_routines, running
from test_auth import account
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_mobile_push import PATH, TOKEN, push_api as push_api, push_settings as push_settings, run_native
from test_rust_subtask import ANSWER, ORDER, only_part, proceed, settle
from test_run_continuity import folder, keep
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
        return db.execute("SELECT id,title,body,kind,source_key,origin,task_id,attention,proactive,push_pending,push_mode,"
                          "push_after>now() AS later FROM notifications WHERE user_id=%s ORDER BY id", (user["id"],)).fetchall()


@pytest.fixture
def api(push_api, monkeypatch):
    monkeypatch.setattr(native_worker, "respond", lambda *_: "Um 23:12 Uhr.")
    return push_api[0]


@pytest.mark.parametrize("choice,quiet", [("inbox", False), ("immediate", False), ("immediate", True)],
                         ids=["only in Lumen", "at once", "at once in the quiet time"])
def test_the_answer_to_a_question_from_the_phone_is_told_there_once(api, choice, quiet):
    browser, user = account()
    phone, device = enrolled(api, user)
    no_quiet(browser)
    if choice == "immediate":
        choose(browser, result="immediate")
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
    # Her choice per kind and her quiet time are what holds; the rule adds none of its own.
    assert (notice["push_mode"], notice["push_pending"]) == (choice, choice == "immediate")
    if choice == "immediate":
        assert notice["later"] is quiet
    assert [item["id"] for item in phone.get("/api/notifications").json()["items"]] == [notice["id"]]
    # A redelivered job claims nothing and announces nothing again.
    assert run(identity)["state"] == "completed" and len(notices(user)) == 1
    if choice == "immediate" and not quiet:
        # The local stand-in of Apple receives the hint, without a word of the question.
        badge = phone.get("/api/notifications").json()["unread"]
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
