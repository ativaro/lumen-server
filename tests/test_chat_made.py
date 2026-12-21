"""What Lumen does at a message she asks it about („Mach das“): the run keeps the number of that message, and the steps of
the run (`acts`) are what the chat shows under it, with their way back (`rust/src/chat.rs`, migration 410)."""
import uuid

from database import connection
from test_chat import CHATS, group, ok, send, show
from test_chat_lumen import asks_after, asks_alone, claimed, finished, people, turns  # noqa: F401
from test_held_changes import decide, steps
from test_inbox_tasks import inbox_target  # noqa: F401
import tool_dispatch


def asks_about(who, chat, words, about):
    return who.client.post(f"{CHATS}/{chat}/lumen", json=dict(key=str(uuid.uuid4()), prompt=words, about=about))


def test_a_run_is_about_the_message_she_asked_and_its_steps_wait_taken_and_come_back_there(inbox_target, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Das Angebot brauche ich bis Freitag."))
    number = show(anna, chat)["messages"][-1]["seq"]
    ok(asks_about(anna, chat, "Mach das.", number))
    # A number that is no message of this chat, and a question about none: the run is about nothing.
    ok(asks_about(anna, chat, "Mach das.", number + 50))
    ok(asks_alone(anna, chat, "Was braucht mich?"))
    assert [run["about"] for run in show(anna, chat)["runs"]] == [number, None, None]
    # What she asked is hers alone.
    assert show(ben, chat)["runs"] == []
    # Zero and below are no message numbers: nothing is stored.
    ok(asks_about(anna, chat, "Mach das.", 0))
    assert [run["about"] for run in show(anna, chat)["runs"]] == [number, None, None, None]

    # The run reads what Ben wrote and makes a note: it waits for her yes, as a step of the run, which the chat reads.
    task = claimed(turns(anna)[0]["id"])
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    held = tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Angebot", body="bis Freitag"))
    assert held["done"] is False
    assert tool_dispatch.invoke(task, "lumen_inbox_task_create", dict(title="Angebot teilen"))["done"] is False
    run = next(run for run in show(anna, chat)["runs"] if run["task"] == str(task["id"]))
    assert (run["about"], run["steps"], run["waiting"]) == (number, 2, 2)
    waiting = steps(anna, task)
    assert [(row["state"], row["can_decide"]) for row in waiting] == [("proposed", True)] * 2
    assert [decide(anna, row)["state"] for row in waiting] == ["done", "done"]
    done = steps(anna, task)
    assert [row["can_undo"] for row in done] == [True, True]
    assert next(run for run in show(anna, chat)["runs"] if run["task"] == str(task["id"]))["waiting"] == 0

    # The note leads back to the message, and the message to the note: in the chat and next to the note ("In Chat").
    def made():
        view = show(anna, chat)
        message = next(row["id"] for row in view["messages"] if row["seq"] == number)
        return [(row["kind"], row["id"]) for row in view["links"] if row["message"] == message and row["how"] == "made" and not row.get("locked")]

    with connection() as db:
        note = str(db.execute("SELECT id FROM documents WHERE kind='note' AND title='Angebot'").fetchone()["id"])
        todo = str(db.execute("SELECT id FROM inbox_tasks WHERE title='Angebot teilen'").fetchone()["id"])
    assert sorted(made()) == sorted([("note", note), ("inbox_task", todo)])
    assert [(row["chat"], row["how"]) for row in ok(anna.client.get(f"{CHATS}/linked", params=dict(kind="note", id=note)))["places"]] == [(chat, "made")]
    # Ben reads the message too: he sees that something was made from it, nothing of what.
    seen = [row for row in show(ben, chat)["links"] if row["how"] == "made"]
    assert seen and all(row.get("locked") and "id" not in row and "kind" not in row for row in seen)
    # Only what a step of hers made can be taken back by the app: a record she made by hand stays.
    with connection() as db:
        message = db.execute("SELECT id FROM chat_messages WHERE chat_id=%s AND seq=%s", (chat, number)).fetchone()["id"]
        db.execute("INSERT INTO chat_links(chat_id,message_id,how,kind,resource_id,added_by) VALUES(%s,%s,'made','note',gen_random_uuid(),%s)", (chat, message, anna.id))
    with connection(anna.id) as db:
        assert db.execute("DELETE FROM chat_links WHERE how='made' AND kind='note' AND resource_id<>%s", (note,)).rowcount == 0
        assert db.execute("DELETE FROM chat_links WHERE how='made' AND kind='note' AND resource_id=%s", (note,)).rowcount == 1
        db.rollback()
    # Taking it back takes the record along, on both sides.
    assert [ok(anna.client.post(f"/api/acts/{row['id']}/undo", json={}))["state"] for row in reversed(done)] == ["undone", "undone"]
    assert [row["state"] for row in steps(anna, task)] == ["undone", "undone"]
    assert made() == []
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM chat_links WHERE how='made' AND resource_id IN (%s,%s)", (note, todo)).fetchone()["n"] == 0
        assert db.execute("SELECT count(*) n FROM chat_links WHERE how='made' AND added_by=%s", (anna.id,)).fetchone()["n"] == 1


def test_a_follow_up_question_of_the_conversation_is_about_the_same_message(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Wer bestellt die Kartons?"))
    number = show(anna, chat)["messages"][-1]["seq"]
    started = ok(asks_about(anna, chat, "Mach das.", number))["task"]
    finished(started)
    follow = ok(asks_after(anna, chat, "Und noch eins.", started))["task"]
    other = ok(asks_alone(anna, chat, "Was gibt es Neues?"))["task"]
    runs = {run["task"]: run["about"] for run in show(anna, chat)["runs"]}
    assert (runs[started], runs[follow], runs[other]) == (number, number, None)
