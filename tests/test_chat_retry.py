"""„Erneut versuchen“ in the Lumen column of a chat and in the Inbox conversation: the same run once more
(`rust/src/task_rerun.rs`), bound to the chat as the first one was."""
import uuid
from types import SimpleNamespace

import tool_dispatch
from database import connection
from test_auth import account
from test_chat import CHATS, group, ok, show
from test_chat_lumen import (PERSONAL, asks, asks_after, asks_alone, claimed, finished, people, turns)  # noqa: F401
from test_vault_remote_unlock import mobile


def stopped(who, identity):
    return ok(who.client.post(f"/api/tasks/{identity}/cancel", json={}))


def again(who, identity, revision, request):
    return who.client.post(f"/api/tasks/{identity}/rerun", json=dict(revision=revision, request_id=request))


def test_a_stopped_question_to_herself_is_repeated_in_the_same_window(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    first = ok(asks_alone(anna, chat, "Was braucht mich?"))["task"]
    assert show(anna, chat)["runs"][0]["revision"] is None  # at work: nothing to repeat
    stopped(anna, first)
    run, = show(anna, chat)["runs"]
    assert (run["state"], run["retried"]) == ("cancelled", False) and run["revision"] >= 1

    request = str(uuid.uuid4())
    fresh = ok(again(anna, first, run["revision"], request))["id"]
    # A double click, or the same press after a lost answer: one task.
    assert ok(again(anna, first, run["revision"], request))["id"] == fresh and len(turns(anna)) == 2
    assert again(anna, first, run["revision"], str(uuid.uuid4())).status_code == 409

    old, new = show(anna, chat)["runs"]
    assert (old["task"], old["retried"], new["task"], new["message"], new["retried"]) == (first, True, fresh, None, False)
    assert new["question"] == "Was braucht mich?" and new["about"] == old["about"]
    assert show(ben, chat)["runs"] == []

    # Her next question goes on from the repeated one.
    finished(fresh)
    then = ok(asks_after(anna, chat, "Und sonst?", fresh))["task"]
    assert {str(row["id"]): row for row in turns(anna)}[then]["parent_id"] == uuid.UUID(fresh)
    # A run that went well has nothing to repeat.
    assert [run["revision"] for run in show(anna, chat)["runs"]][1:] == [None, None]


def test_a_repeated_question_that_stands_in_the_chat_is_still_read_along(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(asks(anna, chat, "@Lumen fass zusammen"))
    first = turns(anna)[-1]
    stopped(anna, first["id"])
    run, = show(anna, chat)["runs"]
    fresh = ok(again(anna, first["id"], run["revision"], str(uuid.uuid4())))["id"]
    rows = {str(row["id"]): row for row in turns(anna)}
    assert (str(rows[fresh]["chat_id"]), rows[fresh]["message_id"]) == (chat, first["message_id"])
    offered = {row["name"] for row in tool_dispatch.catalogue(claimed(fresh))}
    assert "lumen_chat_read" in offered and not offered & set(PERSONAL)
    old, new = show(anna, chat)["runs"]
    assert old["retried"] and new["message"] == old["message"] == str(first["message_id"])
    assert show(ben, chat)["runs"] == []


def test_a_window_without_the_right_is_offered_no_repeat_and_leaving_the_chat_keeps_it_working(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    first = ok(asks_alone(ben, chat, "Was braucht mich?"))["task"]
    stopped(ben, first)
    phone = SimpleNamespace(client=mobile(ben.account))
    assert show(phone, chat)["runs"][0]["revision"] >= 1
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'tasks') WHERE user_id=%s AND kind='mobile'",
                   (ben.id,))
    assert show(phone, chat)["runs"][0]["revision"] is None
    revision = show(ben, chat)["runs"][0]["revision"]
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    ok(again(ben, first, revision, str(uuid.uuid4())))


def test_a_stopped_answer_in_the_inbox_conversation_is_repeated_there(people):
    anna, _, _ = people
    ask = lambda **more: anna.client.post("/api/inbox/chat", json=dict(
        area="preferences", operation_id=str(uuid.uuid4()), **more))
    first = ok(ask(prompt="Was ist eingestellt?"))
    task = stopped(anna, first["id"])
    # A phone without the Inbox right may not repeat what was asked about the Inbox.
    phone = SimpleNamespace(client=mobile(anna.account))
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'inbox') WHERE user_id=%s AND kind='mobile'",
                   (anna.id,))
    assert again(phone, first["id"], task["revision"], str(uuid.uuid4())).status_code == 403
    fresh = ok(again(anna, first["id"], task["revision"], str(uuid.uuid4())))
    assert ok(anna.client.get("/api/inbox/chat", params=dict(area="preferences")))["id"] == fresh["id"]
    finished(fresh["id"])
    assert ok(ask(prompt="Und sonst?", parent_id=fresh["id"]))["parent_id"] == fresh["id"]
