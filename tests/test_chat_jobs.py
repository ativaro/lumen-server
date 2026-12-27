"""A run that works for a chat belongs into that chat. A job (a routine or a wake on the chat) stands in her „Nur ich“
there with its card and its result, its Mitteilung leads there, nobody else sees anything of it, and it gains nothing
by standing there (`chat::asked_here`). A follow-up of a question that stands in the chat comes back to that question,
with the question's limits (`wake::publish`, `project_chat::Readers`)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import native_worker
import tool_dispatch
from accounts import no_quiet
from automation_policy_oracle import RUN
from database import connection
from native_worker import running_task, execute
from test_chat import CHATS, group, last, ok, show, withdraw
from test_chat_guests import invite
from test_chat_lumen import asks, asks_after, asks_alone, claimed, decide, lent, lock_for_lumen, parked, person, refused, turns, waiting
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_chat_watch import write
from test_rust_routine_news import tick
from test_rust_routine_scheduler import clock as clock, ready
from test_rust_wake import conversation, finish, receipt_of, tasks_of, wake
from test_taskexec_tools import call, value


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def job(who, chat):
    return ready(who.client, name="Protokoll", prompt="Schreib das Protokoll.", trigger="chat.message", chat_id=chat)


def fired(clock, routine, writer, chat):
    write(writer, chat, "Noch etwas")
    return tick(clock, routine)


def bound(task):
    with connection() as db:
        row = db.execute("SELECT chat_id,user_id,message_id FROM chat_runs WHERE task_id=%s", (task["id"],)).fetchone()
    return row and (str(row["chat_id"]), str(row["user_id"]), row["message_id"] and str(row["message_id"]))


def panel(who, chat):
    return {run["task"]: run for run in show(who, chat)["runs"]}


def goes_on_from(who, chat):
    """What her page sends as `after` with the next question: her newest turn in the window that did not come on its own."""
    mine = [run for run in show(who, chat)["runs"] if not run["message"] and not run["aside"]]
    return mine[-1]["task"] if mine and mine[-1]["state"] in ("completed", "failed", "cancelled", "interrupted") else None


def parent_of(who, task):
    parent = next(row["parent_id"] for row in turns(who) if str(row["id"]) == task)
    return parent and str(parent)


def asked(response):
    return ok(response)["task"]


def says_alone(who, chat, words):
    """Words to Lumen from the chat's input that no page built a question from: the server picks what they go on from."""
    ok(who.client.post(f"{CHATS}/{chat}/messages", json=dict(text=words, reply_to=None, key=str(uuid.uuid4()), ask_alone=True)))
    return str(turns(who)[-1]["id"])


def watching_from_elsewhere(who, chat):
    """A watch on this chat that was not set here."""
    turn = conversation(who.client, who.account)
    made = wake(turn, on="chat.message", chat_id=chat)
    finish(turn["id"])
    return made


def woken_by_writing(clock, made, writer, chat, hours, state="completed"):
    write(writer, chat, "Hallo")
    assert clock(datetime.now(timezone.utc) + timedelta(hours=hours)) == 1
    task = tasks_of(made["id"])[-1]
    if state:
        finish(task["id"], state)
    return str(task["id"])


def notice(who, task):
    return next(row for row in ok(who.client.get("/api/notifications"))["items"] if row["task_id"] == str(task["id"]))


def test_a_job_of_a_chat_stands_in_her_window_there_and_in_nobody_elses(clock, people, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    lock_for_lumen(anna, "Gesperrt", chat)
    task = fired(clock, job(anna, chat), ben, chat)
    assert bound(task) == (chat, anna.id, None)
    run = panel(anna, chat)[str(task["id"])]
    assert (run["job"], run["question"], run["message"], run["aside"]) == ("Protokoll", None, None, True)
    assert show(ben, chat)["runs"] == []
    with connection(ben.id) as db:
        assert db.execute("SELECT count(*) AS n FROM chat_runs WHERE task_id=%s", (task["id"],)).fetchone()["n"] == 0
    closed = []

    def model(turn, *_):
        # What its sender closed to Lumen opens to a question from this chat, not to a job that only runs for it.
        closed.extend(lent(turn, chat))
        written = value(call(turn["_native"], "lumen_chat_write", dict(chat=chat, text="Protokoll: nichts Neues."), 2))
        assert written["sent"] is False, written
        return "Das Protokoll wartet auf deine Erlaubnis."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(str(task["id"]))
    assert closed == []
    assert panel(anna, chat)[str(task["id"])]["state"] == "waiting_approval"
    # Its card stands there, and the Mitteilung leads there; to everything else it stays a Mitteilung of the task.
    assert [row["chat"] for row in ok(anna.client.get(f"/api/tasks/{task['id']}/tool-approvals"))] == [chat]
    assert notice(anna, task)["origin"]["chat"] == chat
    # Out of the chat, the Mitteilung leads to the task again.
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{anna.id}"))
    assert "chat" not in notice(anna, task)["origin"]


def test_a_wake_on_a_chat_set_elsewhere_stands_there_as_a_job_too(clock, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    turn = conversation(anna.client, anna.account)
    made = wake(turn, on="chat.message", chat_id=chat)
    finish(turn["id"])
    write(ben, chat, "Hallo")
    assert clock(datetime.now(timezone.utc) + timedelta(minutes=16)) == 1
    task = tasks_of(made["id"])[-1]
    assert bound(task) == (chat, anna.id, None)
    run = panel(anna, chat)[str(task["id"])]
    assert (run["job"], run["aside"], run["woken"]) == ("Pakete prüfen", True, True)


def test_her_next_question_leaves_a_job_alone_unless_she_answers_it(clock, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    lock_for_lumen(anna, "Gesperrt", chat)
    ok(asks_alone(anna, chat, "Was ist los?"))
    own = turns(anna)[-1]
    finish(own["id"])
    task = fired(clock, job(anna, chat), ben, chat)
    finish(task["id"])
    # Words no page built a question from go on with her own conversation, not with the job after it.
    words = dict(text="@Lumen und sonst?", reply_to=None, key=str(uuid.uuid4()), ask_alone=True)
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=words))
    later = turns(anna)[-1]
    assert later["parent_id"] == own["id"]
    finish(later["id"])
    assert [run["aside"] for run in show(anna, chat)["runs"]] == [False, True, False]
    # Her answer to the job goes on from it and is a turn of her own; the job stays one.
    ok(anna.client.post(f"{CHATS}/{chat}/lumen", json=dict(key=str(uuid.uuid4()), prompt="Ergänz Cleo.", after=str(task["id"]))))
    answer = turns(anna)[-1]
    assert answer["parent_id"] == task["id"]
    assert panel(anna, chat)[str(task["id"])]["aside"] is True and panel(anna, chat)[str(answer["id"])]["aside"] is False
    assert lent(claimed(answer["id"]), chat) != []


def test_a_busy_job_does_not_push_her_own_conversation_out_of_the_window(clock, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(anna.client.put("/api/automation-budget", json={"limit": 40 * RUN, "revision": 0}))
    ok(asks_alone(anna, chat, "Was ist los?"))
    own = str(turns(anna)[-1]["id"])
    finish(own)
    routine = job(anna, chat)
    jobs = []
    for number in range(21):
        # Not six starts within five minutes, which a routine on arrivals waits out.
        with connection() as db:
            db.execute("UPDATE tasks SET created=created-interval '10 minutes' WHERE routine_id=%s", (routine["id"],))
        task = fired(clock, routine, ben, chat)
        assert task, number
        jobs.append(str(task["id"]))
        finish(jobs[-1])
    assert [run["task"] for run in show(anna, chat)["runs"]] == [own, *jobs[1:]]


def aged(routine):
    """Not six starts within five minutes, which a routine on arrivals and a wake wait out."""
    with connection() as db:
        db.execute("UPDATE tasks SET created=created-interval '10 minutes' WHERE routine_id=%s", (routine["id"],))


def test_what_waits_for_her_stays_in_the_window_however_old(clock, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(anna.client.put("/api/automation-budget", json={"limit": 40 * RUN, "revision": 0}))
    routine = job(anna, chat)

    def started():
        aged(routine)
        task = fired(clock, routine, ben, chat)
        assert task
        return task

    def card(state):
        """A message it prepared, waiting for her yes."""
        task = started()
        assert tool_dispatch.invoke(claimed(task["id"]), "lumen_chat_write", dict(chat=chat, text="Protokoll"))["sent"] is False
        finish(task["id"], state)
        return str(task["id"])

    def step():
        """A change it holds: the run is over, her step is open."""
        task = started()
        assert tool_dispatch.invoke(claimed(task["id"]), "lumen_notes_create", dict(title="Zähler", body="x"))["done"] is False
        finish(task["id"])
        return str(task["id"])

    def proposal():
        task = started()
        finish(task["id"])
        with connection() as db:
            db.execute("INSERT INTO proposals(id,task_id,data_owner,author_id,document_revision,title,body,before,memory_meta,operation) "
                       "SELECT gen_random_uuid(),id,data_owner,actor_id,0,'Abfahrt','um acht','{}','{}','remember' FROM tasks WHERE id=%s",
                       (task["id"],))
        return str(task["id"])

    # Asking, and its card after it ended badly; a held change and a proposal of a run that is done. The routine whose
    # run asks does not start again before her answer: the others are of another one.
    asking = card("waiting_approval")
    routine = job(anna, chat)
    open_ = [asking, card("failed"), step(), proposal()]
    lapsed = step()
    with connection() as db:
        db.execute("UPDATE acts SET expires=now()-interval '1 second' WHERE task_id=%s", (lapsed,))
    later = []
    for _ in range(20):
        later.append(str(started()["id"]))
        finish(later[-1])
    assert [run["task"] for run in show(anna, chat)["runs"]] == [*open_, *later]


def test_the_answers_of_a_watch_on_her_public_question_do_not_push_her_own_conversation_out(clock, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    no_quiet(anna.client)
    ok(anna.client.put("/api/automation-budget", json={"limit": 40 * RUN, "revision": 0}))
    own = asked(asks_alone(anna, chat, "Was ist los?"))
    finish(own)
    question, first = question_in(anna, chat)
    made = wake(first, on="chat.message", chat_id=chat)
    finish(first["id"])
    answers = []
    for hours in range(1, 21):
        aged(made)
        answers.append(woken_by_writing(clock, made, ben, chat, hours))
        receipt_of(tasks_of(made["id"])[-1], "lumen_chat_write")  # something told: twelve idle runs would stop it
    assert [panel(anna, chat)[task]["message"] for task in answers[-2:]] == [question["id"]] * 2
    assert own in panel(anna, chat)
    assert goes_on_from(anna, chat) == own


def in_hours(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def question_in(who, chat):
    """Her question to @Lumen that stands in the chat: the message and her run for it."""
    no_quiet(who.client)
    ok(asks(who, chat, "@Lumen frag in zwei Stunden nach, wer kommt."))
    return last(who, chat), claimed(turns(who)[-1]["id"])


def woken_by(clock, made):
    assert clock(datetime.now(timezone.utc) + timedelta(hours=3)) == 1
    return tasks_of(made["id"])[-1]


def sends(who, task, chat, text, **more):
    """A message of this run, sent with her yes."""
    assert tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text=text, **more))["sent"] is False
    parked(task)
    ok(decide(who, task, waiting(who, task)[0]["id"], True))


def test_a_follow_up_of_her_question_comes_back_under_it_with_its_limits(clock, people, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat, other = group(anna, ben), group(anna, ben, name="Küche")
    # Her own note fits the order by its words and stays hers.
    ok(anna.client.post("/api/documents", json=dict(kind="note", title="Pakete", body="Pakete: Geheimfach im Keller",
                                                    ai_allowed=True, operation_id=str(uuid.uuid4()))))
    question, first = question_in(anna, chat)
    # Where the others read along, its follow-up starts on a time or on something in that chat, and on nothing of her own.
    for start in (dict(on="mail.received"), dict(on="document.changed"), dict(on="chat.message", chat_id=other),
                  dict(at=in_hours(2), bis=in_hours(20), ruhe_durch=[chat])):
        assert "andere mitlesen" in refused(first, "lumen_wake", dict(action="set", titel="Nein", auftrag="Nein", **start))
    made = wake(first, at=in_hours(2))
    assert "andere mitlesen" in refused(first, "lumen_wake", dict(action="change", id=made["id"], on="mail.received"))
    own = running_task(anna.account, tools_enabled=True)
    private = wake(own, at=in_hours(5))
    for task, identity in ((first, private["id"]), (own, made["id"])):
        for change in (dict(action="change", id=identity, auftrag="Geheimfach"), dict(action="end", id=identity)):
            assert "anderen Gespräch" in refused(task, "lumen_wake", change)
    finish(own["id"])
    ok(anna.client.delete(f"/api/routines/{private['id']}"))
    sends(anna, first, chat, "Ich frage nach.", answers_number=question["seq"])
    finish(first["id"])

    task = woken_by(clock, made)
    assert bound(task) == (chat, anna.id, question["id"])
    assert "lumen_chat_write" in task["prompt"] and "lumen_notification_send" not in task["prompt"]
    # An answer it only writes here reaches her with no Mitteilung: the order says so.
    assert "Ohne lumen_chat_write erfährt sie nichts davon" in task["prompt"]
    assert show(ben, chat)["runs"] == []

    def model(turn, context, *_):
        # The limits of the question: nothing of her own, nothing told beside the chat, no other chat.
        assert "Geheimfach" not in str(context)
        offered = {row["name"] for row in tool_dispatch.catalogue(turn)}
        assert {"lumen_chat_write", "lumen_wake"} <= offered, offered
        assert not offered & {"lumen_inbox_read", "lumen_files_search", "lumen_memory_propose", "lumen_notification_send"}
        refused(turn, "lumen_chat_read", dict(chat=other))
        written = value(call(turn["_native"], "lumen_chat_write", dict(chat=chat, text="Ben kommt."), 2))
        assert written["sent"] is False, written
        return "Die Antwort wartet auf deine Erlaubnis."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(str(task["id"]))
    origin = notice(anna, task)["origin"]
    assert (origin["chat"], origin["chat_message"]) == (chat, question["seq"])
    ok(decide(anna, task, waiting(anna, task)[0]["id"], True))
    # A second answer under the same question, in its thread without the run naming either.
    assert [row["text"] for row in show(ben, chat, thread=question["seq"])["messages"]] == [question["text"], "Ben kommt."]


@pytest.mark.parametrize("why,said", [
    ("private", ""), ("withdrawn", "Die Frage wurde im Chat zurückgenommen"), ("left", "Chat, in dem sie nicht mehr ist")])
def test_a_follow_up_stays_with_the_task_where_the_chat_cannot_take_it(clock, people, why, said):
    anna, ben, _ = people
    chat = group(anna, ben)
    question, first = question_in(anna, chat)
    made = wake(first, at=in_hours(2))
    finish(first["id"])
    if why == "private":
        # She goes on alone and writes the order anew: what follows may stand on what only she said, and never returns
        # into the chat. A wake on the chat set there stands in her "Nur ich" of it, as every job of a chat does.
        later = ok(anna.client.post("/api/tasks", json=dict(prompt="Nur für mich: was noch?", parent_id=str(first["id"]),
                                                            idempotency_key=str(uuid.uuid4()))))
        own = claimed(later["id"])
        value_ = tool_dispatch.invoke(own, "lumen_wake", dict(action="change", id=made["id"], auftrag="Geheimfach"))
        assert value_["id"] == made["id"], value_
        watch = wake(own, on="chat.message", chat_id=chat)
        finish(later["id"])
        write(ben, chat, "Hallo")
        assert clock(datetime.now(timezone.utc) + timedelta(minutes=16)) >= 1
        watched = tasks_of(watch["id"])[-1]
        assert bound(watched) == (chat, anna.id, None)
        finish(watched["id"])
        # She never asked that from here alone: it came on its own, and nothing of hers goes on from it.
        assert panel(anna, chat)[str(watched["id"])]["aside"] is True
        assert parent_of(anna, says_alone(anna, chat, "@Lumen und sonst?")) is None
    elif why == "withdrawn":
        ok(withdraw(anna, chat, question["id"]))
    else:
        ok(anna.client.delete(f"{CHATS}/{chat}/members/{anna.id}"))
    task = woken_by(clock, made)
    # After a turn only hers, what follows is only hers too: never a message of the chat.
    assert bound(task) == ((chat, anna.id, None) if why == "private" else None)
    assert said in task["prompt"] and ("lumen_chat_write" not in task["prompt"])


def test_a_follow_up_of_a_question_to_herself_stays_with_her(clock, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    no_quiet(anna.client)
    ok(asks_alone(anna, chat, "Frag in zwei Stunden nach."))
    first = claimed(turns(anna)[-1]["id"])
    made = wake(first, at=in_hours(2))
    finish(first["id"])
    task = woken_by(clock, made)
    assert bound(task) == (chat, anna.id, None)
    assert "lumen_chat_write" not in task["prompt"]
    assert show(ben, chat)["runs"] == []
    # It is no job: her page goes on from it by itself, and once it went on elsewhere a new conversation begins.
    finish(task["id"])
    later = ok(anna.client.post("/api/tasks", json=dict(prompt="Und?", parent_id=str(task["id"]),
                                                        idempotency_key=str(uuid.uuid4()))))
    finish(later["id"])
    assert parent_of(anna, asked(asks_after(anna, chat, "Und sonst?", str(task["id"])))) is None


def test_a_follow_up_never_starts_without_its_tools(clock, people):
    """Without them a run is given her notes in its order: a wake halted between its start by the clock and the model
    ends the run instead."""
    anna, ben, _ = people
    chat = group(anna, ben)
    _, first = question_in(anna, chat)
    made = wake(first, every={"minutes": 120})
    finish(first["id"])
    task = woken_by(clock, made)
    with connection() as db:
        db.execute("UPDATE routines SET revision=revision+1 WHERE id=%s", (made["id"],))
    execute(str(task["id"]))  # no model is set up: a run that reached one would raise
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "failed"


def test_her_next_question_stays_with_her_conversation_after_she_withdrew_the_one_in_the_chat(clock, people):
    """The watch Lumen set for the question the others read is not something she asked from here alone."""
    anna, ben, _ = people
    chat = group(anna, ben)
    no_quiet(anna.client)
    own = asked(asks_alone(anna, chat, "Was ist los?"))
    finish(own)
    question, first = question_in(anna, chat)
    made = wake(first, on="chat.message", chat_id=chat)
    finish(first["id"])
    ok(withdraw(anna, chat, question["id"]))
    watched = woken_by_writing(clock, made, ben, chat, 3)
    assert panel(anna, chat)[watched]["aside"] is True
    assert goes_on_from(anna, chat) == own
    assert parent_of(anna, says_alone(anna, chat, "@Lumen und was steht heute an?")) == own


def test_answering_a_job_never_begins_a_conversation_without_it(clock, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    made = watching_from_elsewhere(anna, chat)
    one, two = [woken_by_writing(clock, made, ben, chat, hours) for hours in (1, 2)]
    followed = [panel(anna, chat)[task].get("followed") for task in (one, two)]
    # A page that still offered „Antworten“ on the older one goes on at the end of that conversation, which holds it.
    assert parent_of(anna, asked(asks_after(anna, chat, "Antworte Ben darauf.", one))) == two
    answer = str(turns(anna)[-1]["id"])
    finish(answer)
    # Her page offers it only where nothing follows.
    assert followed == [True, False]
    # Also where that conversation ends in a turn of her own by now (she had picked „Antworten“, then tapped a sentence).
    assert parent_of(anna, asked(asks_after(anna, chat, "Und Cleo?", two))) == answer
    finish(str(turns(anna)[-1]["id"]))
    three = woken_by_writing(clock, made, ben, chat, 3, state=None)
    # While a later one still works, her answer to a job is refused: she keeps her words, nothing begins without it.
    before = len(turns(anna))
    response = asks_after(anna, chat, "Antworte Ben darauf.", two)
    assert response.status_code == 409 and len(turns(anna)) == before, response.text
    finish(three)


@pytest.mark.parametrize("why", ["elsewhere", "deleted", "source"])
def test_her_answer_to_a_job_never_begins_a_conversation_that_knows_nothing_of_it(clock, people, why):
    """„Antworten“ stays with her words. By the time she sends them the job may be out of reach: gone on with on the
    conversation page, deleted, or resting on something she has deleted since. Then she keeps her words."""
    anna, ben, _ = people
    chat = group(anna, ben)
    memory = ok(anna.client.post("/api/documents", json=dict(
        kind="memory", title="Büro", body="Dachgeschoss", confirmed=True, operation_id=str(uuid.uuid4()))))
    one = woken_by_writing(clock, watching_from_elsewhere(anna, chat), ben, chat, 1, state=None)
    if why == "source":
        tool_dispatch.invoke(claimed(one), "lumen_memory_read", dict(id=memory["id"]))
    finish(one)
    assert panel(anna, chat)[one]["aside"] is True
    if why == "elsewhere":
        later = ok(anna.client.post("/api/tasks", json=dict(prompt="Und Cleo?", parent_id=one,
                                                            idempotency_key=str(uuid.uuid4()))))
        finish(later["id"])
    elif why == "deleted":
        root = next(row["conversation_id"] for row in turns(anna) if str(row["id"]) == one)
        ok(anna.client.delete(f"/api/conversations/{root}"))
    else:
        ok(anna.client.delete(f"/api/documents/{memory['id']}", params=dict(revision=1)))
    before = len(turns(anna))
    response = asks_after(anna, chat, "Antworte Ben darauf.", one)
    assert response.status_code == 409 and len(turns(anna)) == before, response.text
    assert "Nimm den Bezug mit dem X weg" in response.json()["detail"]


def test_the_same_answer_to_a_job_sent_again_answers_its_run(clock, people):
    """Her page asks again with the same key where no answer of the Server reached it (a reload on the way). While her
    first try still works, that is no second answer to the job and none that comes too late."""
    anna, ben, _ = people
    chat = group(anna, ben)
    one = woken_by_writing(clock, watching_from_elsewhere(anna, chat), ben, chat, 1)
    body = dict(key=str(uuid.uuid4()), prompt="Antworte Ben darauf.", after=one)
    first = ok(anna.client.post(f"{CHATS}/{chat}/lumen", json=body))
    before = len(turns(anna))
    assert ok(anna.client.post(f"{CHATS}/{chat}/lumen", json=body)) == first and len(turns(anna)) == before


def test_a_watch_she_answered_once_never_holds_her_input(clock, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    made = watching_from_elsewhere(anna, chat)
    one = woken_by_writing(clock, made, ben, chat, 1)
    answer = asked(asks_after(anna, chat, "Antworte Ben darauf.", one))
    finish(answer)
    two = woken_by_writing(clock, made, ben, chat, 2, state="waiting_approval")
    run = panel(anna, chat)[two]
    assert (run["aside"], run["job"]) == (True, "Pakete prüfen")
    # While it waits her next question is taken, as a new conversation: the watch is not branched.
    assert goes_on_from(anna, chat) == answer
    assert parent_of(anna, asked(asks_after(anna, chat, "Und heute?", answer))) is None
    finish(str(turns(anna)[-1]["id"]))
    # Once it is done, her own turns before it go on at the end of that conversation, the job with it.
    finish(two)
    assert parent_of(anna, asked(asks_after(anna, chat, "Und sonst?", answer))) == two


def test_words_to_lumen_go_on_after_a_job_in_her_own_conversation(clock, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    made = watching_from_elsewhere(anna, chat)
    one = woken_by_writing(clock, made, ben, chat, 1)
    answer = asked(asks_after(anna, chat, "Antworte Ben darauf.", one))
    finish(answer)
    two = woken_by_writing(clock, made, ben, chat, 2)
    assert parent_of(anna, says_alone(anna, chat, "@Lumen und sonst?")) == two


@pytest.mark.parametrize("start", ["time", "chat.message"])
def test_a_follow_up_runs_beside_the_chat_once_a_guest_reads_along(clock, people, monkeypatch, tmp_path, start):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    _, first = question_in(anna, chat)
    made = wake(first, every={"minutes": 120}) if start == "time" else wake(first, on="chat.message", chat_id=chat)
    finish(first["id"])
    invite(anna, chat)
    monkeypatch.setattr(native_worker, "respond", lambda *_: "Ben kommt.")
    for hours in (3, 6):  # also every repetition after the first
        if start == "chat.message":
            write(ben, chat, "Ich komme.")
        assert clock(datetime.now(timezone.utc) + timedelta(hours=hours)) == 1
        task = tasks_of(made["id"])[-1]
        execute(str(task["id"]))
        with connection() as db:
            state = db.execute("SELECT state,error,result FROM tasks WHERE id=%s", (task["id"],)).fetchone()
        assert (state["state"], state["result"]) == ("completed", "Ben kommt."), state
        # Beside the chat: with the task, in her own window where the watch is one on that chat. Never under the question.
        assert bound(task) == (None if start == "time" else (chat, anna.id, None))
        assert "Gast" in task["prompt"] and "lumen_chat_write" not in task["prompt"]
        assert "lumen_notification_send" in task["prompt"]
        if start == "chat.message":
            assert panel(anna, chat)[str(task["id"])]["aside"] is True
