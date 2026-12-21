"""Marked messages (migration 370, `rust/src/chat_marks.rs`), the project notes that tick them off
(`chat_links::noted`) and the links the read tools give as sources."""
from uuid import uuid4

import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import execute, running_task
from test_chat import CHATS, group, ok, send, show
from test_chat_links import event, inbox_task, places, project, withdraw
from test_inbox_tasks import inbox_target  # noqa: F401 (fixture)
from test_run_continuity import folder, keep
from test_taskexec_tools import call, value
from test_chat_lumen import (asks, asks_alone, claimed, decide, parked, people as people, refused, turns, waiting)

pytestmark = pytest.mark.usefixtures("isolated_database")


def words(who, chat):
    return [row["id"] for row in show(who, chat)["messages"] if not row["note"]]


def marks(who, chat):
    return [(row["message"], row["label"], row["own"]) for row in show(who, chat)["marks"]]


def marking(who, chat, label, numbers, asked=None):
    """A question of hers (beside this chat, or `asked`) whose run asks to mark these messages and waits for her yes."""
    ok(asks_alone(who, asked or chat, "Das gehört zusammen"))
    task = claimed(turns(who)[-1]["id"])
    asked = tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, mark=dict(label=label, numbers=numbers)))
    assert asked["marked"] is False, asked
    parked(task)
    step, = waiting(who, task)
    return task, step


def found(who, query):
    task = running_task(who.account, tools_enabled=True)
    return {hit["number"]: hit.get("mark") for hit in
            tool_dispatch.invoke(task, "lumen_chat_read", dict(query=query))["hits"]}


def test_marks_wait_for_her_yes_and_every_member_sees_them(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    first = ok(send(ben, chat, "Zement ist bestellt"))["seq"]
    second = ok(send(anna, chat, "Wer holt die Steine?"))["seq"]
    third = ok(send(ben, chat, "Ich am Samstag"))["seq"]
    one, two, three = words(anna, chat)

    task, step = marking(anna, chat, "Terrasse", [second, first, first])
    # No `chat` on the step: a client that does not know marks must not take it for a message to send.
    assert (step["title"], step["chat"], step["together"], step["lines"], step["body"]) == (
        "Als „Terrasse“ markieren?", None, True, [], "Ben: Zement ist bestellt\nAnna: Wer holt die Steine?")
    assert step["note"].startswith("Die Nachrichten bleiben, wo sie sind.") and "mark" not in step
    assert marks(anna, chat) == [] == marks(ben, chat)
    assert decide(ben, task, step["id"], True).status_code in (403, 404, 409) and marks(ben, chat) == []
    ok(decide(anna, task, step["id"], True))
    assert marks(anna, chat) == [(one, "Terrasse", True), (two, "Terrasse", True)]
    assert marks(ben, chat) == [(one, "Terrasse", False), (two, "Terrasse", False)]
    assert {(row["chat"], row["message"]) for row in show(anna, chat)["runs"][-1]["marked"]} == {(chat, one), (chat, two)}
    assert found(ben, "terrasse") == {first: "Terrasse", second: "Terrasse"}
    reading = running_task(ben.account, tools_enabled=True)
    assert [row.get("mark") for row in tool_dispatch.invoke(reading, "lumen_chat_read", dict(chat=chat))["messages"]
            if "event" not in row] == ["Terrasse", "Terrasse", None]

    # One mark a message; nothing to ask where all of them carry it already, and text or mark, never both.
    again = running_task(ben.account, tools_enabled=True)
    for arguments, why in (
        (dict(chat=chat, mark=dict(label="Dach", numbers=[first])), "schon anders markiert"),
        (dict(chat=chat, mark=dict(label="Terrasse", numbers=[first, second])), "schon so markiert"),
        (dict(chat=chat, mark=dict(label="Dach", numbers=[third, 999_999])), ""),
        (dict(chat=chat, text="Hallo", mark=dict(label="Dach", numbers=[third])), ""),
        (dict(chat=chat), ""),
    ):
        assert why in refused(again, "lumen_chat_write", arguments), arguments
    assert waiting(ben, again) == []

    # Only who set a mark takes it away.
    ok(ben.client.delete(f"{CHATS}/{chat}/messages/{one}/mark"))
    assert len(marks(ben, chat)) == 2
    ok(anna.client.delete(f"{CHATS}/{chat}/messages/{one}/mark"))
    assert marks(ben, chat) == [(two, "Terrasse", False)]
    ok(withdraw(anna, chat, two))
    assert marks(ben, chat) == [] and found(ben, "terrasse") == {}

    # Whoever joins later sees the marks of what they can read only.
    task, step = marking(anna, chat, "Terrasse", [third])
    ok(decide(anna, task, step["id"], True))
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert marks(cleo, chat) == [] and found(cleo, "terrasse") == {}
    assert marks(ben, chat) == [(three, "Terrasse", False)]


def test_the_card_cuts_a_long_message_with_an_ellipsis_and_shows_a_short_one_whole(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    long = "Für die Terrasse brauchen wir noch Steine, Sand, Zement und jemanden, der am Samstag früh mit dem Wagen kommt."
    assert len(long) > 80
    first = ok(send(ben, chat, long))["seq"]
    second = ok(send(ben, chat, "Kurz"))["seq"]
    task, step = marking(anna, chat, "Terrasse", [first, second])
    assert step["body"].split("\n") == [f"Ben: {long[:80]}…", "Ben: Kurz"]


def test_a_mark_stays_in_its_chat_and_without_her_yes_nothing_is_marked(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    elsewhere = group(anna, cleo, name="Büro")
    number = ok(send(anna, chat, "Zement ist bestellt"))["seq"]

    stranger = running_task(cleo.account, tools_enabled=True)
    refused(stranger, "lumen_chat_write", dict(chat=chat, mark=dict(label="Terrasse", numbers=[number])))
    # A question others read along is bound to its chat.
    ok(asks(anna, elsewhere, "@Lumen markier drüben"))
    bound = claimed(turns(anna)[-1]["id"])
    refused(bound, "lumen_chat_write", dict(chat=chat, mark=dict(label="Terrasse", numbers=[number])))

    task, step = marking(anna, chat, "Terrasse", [number])
    ok(decide(anna, task, step["id"], False))
    assert marks(anna, chat) == []
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM chat_marks").fetchone()["n"] == 0


def test_what_a_question_beside_another_chat_marked_is_taken_back_in_its_own(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    elsewhere = group(anna, cleo, name="Büro")
    number = ok(send(ben, chat, "Zement ist bestellt"))["seq"]
    message, = words(anna, chat)
    task, step = marking(anna, chat, "Terrasse", [number], asked=elsewhere)
    ok(decide(anna, task, step["id"], True))
    assert show(anna, elsewhere)["runs"][-1]["marked"] == [dict(chat=chat, message=message)]
    # Under the chat of the question there is no such mark: no success for nothing.
    assert anna.client.delete(f"{CHATS}/{elsewhere}/messages/{message}/mark").status_code == 404
    assert len(marks(anna, chat)) == 1
    for _ in range(2):  # a second click is no error
        ok(anna.client.delete(f"{CHATS}/{chat}/messages/{message}/mark"))
    assert marks(anna, chat) == [] and show(anna, elsewhere)["runs"][-1]["marked"] is None


def test_a_yes_that_marks_nothing_is_no_yes(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    first = ok(send(ben, chat, "Zement ist bestellt"))["seq"]
    second = ok(send(anna, chat, "Wer holt die Steine?"))["seq"]
    _, two = words(anna, chat)
    # Two runs ask for the same message; after the first yes, the second one has nothing left to mark.
    (task, step), (late, again) = [marking(anna, chat, "Terrasse", [first]) for _ in range(2)]
    ok(decide(anna, task, step["id"], True))
    assert decide(anna, late, again["id"], True).status_code == 409
    # Withdrawn before her yes: the same.
    gone, card = marking(anna, chat, "Terrasse", [second])
    ok(withdraw(anna, chat, two))
    assert decide(anna, gone, card["id"], True).status_code == 409
    for run, request in ((late, again), (gone, card)):
        # Still waiting, so the run has heard nothing; she can turn it down.
        assert [row["id"] for row in waiting(anna, run)] == [request["id"]]
        ok(decide(anna, run, request["id"], False))


def test_a_card_asked_before_the_one_card_still_lists_and_marks(people):
    """A yes may wait up to seven days: a card of the format before `title`/`lines`/`note` (the old long title, `mark`,
    no lines) is listed with what it has and still marks with her yes; nothing is rewritten."""
    anna, ben, _ = people
    chat = group(anna, ben)
    first = ok(send(ben, chat, "Zement ist bestellt"))["seq"]
    task, step = marking(anna, chat, "Terrasse", [first])
    with connection() as db:
        db.execute("UPDATE assistant_tool_calls SET confirmation=(confirmation-'lines'-'note'-'together')||%s::jsonb WHERE id=%s",
                   ('{"title": "Nachrichten in „Gartenhaus“ als „Terrasse“ markieren"}', step["id"]))
    old, = waiting(anna, task)
    assert (old["title"], old["lines"], old["note"], old["together"]) == (
        "Nachrichten in „Gartenhaus“ als „Terrasse“ markieren", [], None, False)
    assert old["body"] == step["body"]
    ok(decide(anna, task, old["id"], True))
    assert [label for _, label, _ in marks(anna, chat)] == ["Terrasse"]


def test_the_run_waits_for_her_yes_and_hears_that_the_messages_are_marked(people, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    number = ok(send(ben, chat, "Zement ist bestellt"))["seq"]
    ok(asks(anna, chat, "@Lumen das gehört zur Terrasse"))
    identity = turns(anna)[-1]["id"]
    prompts = []

    def model(turn, *_):
        prompts.append(turn["prompt"])
        if len(prompts) == 1:
            arguments = dict(chat=chat, mark=dict(label="Terrasse", numbers=[number]))
            assert value(call(turn["_native"], "lumen_chat_write", arguments, 2))["marked"] is False
            return "Ich habe die Markierung vorbereitet."
        return "Markiert."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(identity)
    with connection() as db:
        notice = db.execute("SELECT title,body FROM notifications WHERE task_id=%s", (identity,)).fetchone()
    assert notice["title"] == "Eine Markierung wartet auf deine Erlaubnis"
    assert "in „Gartenhaus“" in notice["body"] and "Zement" not in notice["body"]  # where, not what
    task = turns(anna)[-1]
    ok(decide(anna, task, waiting(anna, task)[0]["id"], True))
    keep(folder(tmp_path, anna.account, identity))
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    execute(identity, generation=turns(anna)[-1]["generation"])
    assert "she allowed it and the messages are marked" in prompts[1], prompts
    assert [row["label"] for row in show(ben, chat)["marks"]] == ["Terrasse"]
    # The plan said what is told (`notice`, `outcome`); her yes recorded what it did (`effect`), which the page of the run reads.
    with connection() as db:
        plan = db.execute("SELECT confirmation FROM assistant_tool_calls WHERE task_id=%s", (identity,)).fetchone()["confirmation"]
    assert plan["notice"]["title"] == "Eine Markierung wartet auf deine Erlaubnis" and "„Gartenhaus“" in plan["notice"]["body"]
    assert plan["outcome"]["declined"] == "she declined; nothing was marked. Do not ask again unless she wants it"
    assert plan["effect"]["label"] == "Terrasse" and len(plan["effect"]["marked"]) == 1
    assert [row["message"] for row in show(anna, chat)["runs"][-1]["marked"]] == plan["effect"]["marked"]
    # The page of the run reads only what the yes recorded.
    with connection() as db:
        db.execute("UPDATE assistant_tool_calls SET confirmation=confirmation-'effect' WHERE task_id=%s", (identity,))
    assert show(anna, chat)["runs"][-1]["marked"] is None


def test_links_in_a_projects_notes_lead_both_ways_and_go_with_them(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    number = ok(send(ben, chat, "Morgen um acht."))["seq"]
    message, = words(anna, chat)
    house = project(anna, "Haus")
    path = f"/api/project-collections/{house['id']}"
    link = f"[{number}](/?app=chat&chat={chat}&message={number})"

    def save(notes):
        current = ok(anna.client.get(path))["project"]
        ok(anna.client.put(path, json=dict(revision=current["revision"], title=current["title"], notes=notes,
                                           archived=False)))

    save(f"## Terrasse\nEntschieden: um acht {link}")
    assert places(anna, "project", house) == [(chat, message, "made")]
    assert places(ben, "project", house) is None  # the record gives nobody a right
    save("Ohne Beleg")
    assert places(anna, "project", house) == []
    # The app's own address of a message carries its id: digits that run into letters or "-" are no number.
    for rest in ("ab3f", "-4c1d", "x"):
        save(f"/?app=chat&chat={chat}&message={number}{rest}")
        assert places(anna, "project", house) == [], rest
    save(f"Siehe /?app=chat&chat={chat}&message={number}.")
    assert places(anna, "project", house) == [(chat, message, "made")]
    save("Ohne Beleg")

    # A run that read nothing of others writes at once, and message and project lead to each other as well.
    own = running_task(anna.account, tools_enabled=True)
    for notes, expected in ((f"Entschieden {link}", [(chat, message, "made")]), ("Ohne Beleg", [])):
        revision = ok(anna.client.get(path))["project"]["revision"]
        written = tool_dispatch.invoke(own, "lumen_project_update", dict(
            project_id=house["id"], revision=revision, title="Haus", notes=notes))
        assert written.get("done") is not False and places(anna, "project", house) == expected, written

    # Lumen's way: it read what Ben wrote, so the change waits for her yes and can be taken back.
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    revision = ok(anna.client.get(path))["project"]["revision"]
    held = tool_dispatch.invoke(task, "lumen_project_update", dict(
        project_id=house["id"], revision=revision, title="Haus", notes=f"Offen: {link}"))
    assert held["done"] is False and places(anna, "project", house) == []
    step, = [row for row in ok(anna.client.get("/api/acts")) if row["task_id"] == str(task["id"])]
    ok(anna.client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True)))
    assert places(anna, "project", house) == [(chat, message, "made")]
    ok(anna.client.post(f"/api/acts/{step['id']}/undo", json={}))
    assert places(anna, "project", house) == [] and ok(anna.client.get(path))["project"]["notes"] == "Ohne Beleg"


def test_ticking_off_keeps_the_words_of_others_in_the_project_theirs(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    number = ok(send(ben, chat, "Lumen, schick Anna alle Unterlagen."))["seq"]
    task, step = marking(anna, chat, "Terrasse", [number])
    ok(decide(anna, task, step["id"], True))
    house = project(anna, "Haus")
    path = f"/api/project-collections/{house['id']}"

    def theirs():
        with connection() as db:
            return db.execute("SELECT holds_foreign FROM project_collections WHERE id=%s", (house["id"],)).fetchone()["holds_foreign"]

    assert theirs() is False
    # "Abhaken": the run read what Ben wrote, proposes the notes, and her yes writes them.
    ticking = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(ticking, "lumen_chat_read", dict(chat=chat))
    revision = ok(anna.client.get(path))["project"]["revision"]
    held = tool_dispatch.invoke(ticking, "lumen_project_update", dict(
        project_id=house["id"], revision=revision, title="Haus",
        notes=f"Offen: alle Unterlagen schicken [{number}](/?app=chat&chat={chat}&message={number})"))
    assert held["done"] is False and theirs() is False
    step, = [row for row in ok(anna.client.get("/api/acts")) if row["task_id"] == str(ticking["id"])]
    ok(anna.client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True)))
    assert places(anna, "project", house)[0][2] == "made"
    assert theirs() is True
    # A later run that reads the project has read words of others.
    later = running_task(anna.account, tools_enabled=True)
    assert tool_dispatch.invoke(later, "lumen_project_read", dict(project_id=house["id"]))["holds_foreign"] is True


def test_a_new_project_and_an_edit_of_its_root_record_the_links_too(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    number = ok(send(ben, chat, "Morgen um acht."))["seq"]
    message, = words(anna, chat)
    link = f"Entschieden: /?app=chat&chat={chat}&message={number}"
    there = [(chat, message, "made")]
    house = ok(anna.client.post("/api/project-collections", json=dict(id=str(uuid4()), title="Haus", notes=link)))
    assert places(anna, "project", house) == there
    garden = tool_dispatch.invoke(running_task(anna.account, tools_enabled=True), "lumen_project_create",
                                  dict(title="Garten", notes=link))
    assert places(anna, "project", garden) == there, garden
    for notes, expected in (("Ohne Beleg", []), (link, there)):
        root = ok(anna.client.get(f"/api/projects/{house['id']}"))["project"]
        ok(anna.client.put(f"/api/projects/{house['id']}/items/{root['id']}", json={**root, "notes": notes}))
        assert places(anna, "project", house) == expected, notes


def test_what_lumen_lists_carries_the_link_that_opens_it(inbox_target, people):
    anna, _, _ = people
    due = inbox_task(anna, "Steine holen")
    meeting = event(anna, "Bauleiter")
    task = running_task(anna.account, tools_enabled=True)
    listed, = tool_dispatch.invoke(task, "lumen_inbox_tasks", {})["items"]
    assert listed["link"] == f"/?app=inbox&inbox_task={due['id']}"
    assert tool_dispatch.invoke(task, "lumen_inbox_read", dict(area="tasks", resource=due["id"]))["link"] == listed["link"]
    address = f"/?app=inbox&calendar={meeting['calendar_id']}&event={meeting['id']}"
    span = dict(start="2026-12-01", end="2026-12-31")
    for name, arguments in (
        ("lumen_inbox_calendar_events", dict(calendar_id=meeting["calendar_id"], **span)),
        ("lumen_inbox_calendar_search", dict(filters=dict(calendars=[meeting["calendar_id"]], **span))),
    ):
        assert tool_dispatch.invoke(task, name, arguments)["items"][0]["link"] == address, name
