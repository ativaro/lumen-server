"""Whatever Lumen makes from a message she asked it about („Mach das“) leads back to that message, and the message to
it: a reminder, a new contact, a draft and an event by their record (`chat_links`, migration 432), a message sent and
a mark set by a line under the message like the steps have (`runs[].cards`, `rust/src/chat.rs`). Nobody who may not read
the message learns more than that something was made."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import tool_dispatch
from database import connection
from test_chat import CHATS, group, ok, send, show
from test_chat_lumen import asks_alone, claimed, decide as decide_card, finished, parked, people, person, turns, waiting  # noqa: F401
from test_chat_made import asks_about
from test_held_changes import decide, steps
from test_inbox import setup

pytestmark = pytest.mark.usefixtures("isolated_database")


def made(who, chat, number):
    """What the message with this number leads to, as `who` sees it: kind and id of what they may read, and how many
    records they may not read (only that something was made)."""
    view = show(who, chat)
    message = next(row["id"] for row in view["messages"] if row["seq"] == number)
    rows = [row for row in view["links"] if row["message"] == message and row["how"] == "made"]
    return sorted((row["kind"], row["id"]) for row in rows if not row.get("locked")), sum(1 for row in rows if row.get("locked"))


def places(who, kind, thing):
    return [(row["chat"], row["how"]) for row in ok(who.client.get(f"{CHATS}/linked", params=dict(kind=kind, id=thing)))["places"]]


def asked_about(anna, ben, words):
    """A run of Anna about Ben's message, which has read the chat (so that her changes wait for her yes)."""
    chat = group(anna, ben)
    ok(send(ben, chat, words))
    number = show(anna, chat)["messages"][-1]["seq"]
    ok(asks_about(anna, chat, "Mach das.", number))
    task = claimed(turns(anna)[-1]["id"])
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    return chat, number, task


def test_a_reminder_and_a_new_contact_lead_back_to_the_message_and_the_message_to_them(people):
    anna, ben, cleo = people
    chat, number, task = asked_about(anna, ben, "Erinnere mich in drei Tagen ans Angebot. Mara Beispiel ist die neue Ansprechpartnerin.")
    old = ok(anna.client.post("/api/inbox/contacts", json=dict(
        id=str(uuid.uuid4()), name="Paul Alt", email="paul@example.test", organization="", phone="", note="", favorite=False)))
    due = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    contact = dict(id=str(uuid.uuid4()), name="Mara Beispiel", revision=0)
    assert tool_dispatch.invoke(task, "lumen_notification_remind", dict(title="Angebot prüfen", due=due))["done"] is False
    assert tool_dispatch.invoke(task, "lumen_inbox_contact_save", dict(contact=contact))["done"] is False
    # An existing contact that is only changed is not made from the message.
    edit = dict(id=old["id"], revision=old["revision"], name="Paul Neu", email="paul@example.test")
    assert tool_dispatch.invoke(task, "lumen_inbox_contact_save", dict(contact=edit))["done"] is False
    remind, save, change = steps(anna, task)
    assert made(anna, chat, number) == ([], 0)  # nothing is made before her yes
    assert [decide(anna, row)["state"] for row in (remind, save, change)] == ["done"] * 3
    with connection() as db:
        key = str(db.execute("SELECT reminder_key FROM notifications WHERE title='Angebot prüfen'").fetchone()["reminder_key"])
    assert made(anna, chat, number) == (sorted([("reminder", key), ("contact", contact["id"])]), 0)
    # The chip names what was made, and the reminder and the contact lead back to the message ("In Chat & Meet").
    cards = {row["kind"]: row for row in show(anna, chat)["links"] if row["how"] == "made"}
    assert (cards["reminder"]["title"], cards["contact"]["title"]) == ("Angebot prüfen", "Mara Beispiel")
    assert places(anna, "reminder", key) == [(chat, "made")] == places(anna, "contact", contact["id"])
    assert places(anna, "contact", old["id"]) == []
    # Ben reads the message too: he learns that something was made, nothing of what, and the reminder is no business of his.
    assert made(ben, chat, number) == ([], 2)
    assert all(set(row) <= {"message", "how", "locked"} for row in show(ben, chat)["links"] if row["how"] == "made")
    assert ben.client.get(f"{CHATS}/linked", params=dict(kind="reminder", id=key)).status_code == 404
    # Somebody outside the chat learns nothing of it, not even that something was made.
    assert cleo.client.get(f"{CHATS}/{chat}").status_code in (403, 404)
    for kind, thing in (("reminder", key), ("contact", contact["id"])):
        assert cleo.client.get(f"{CHATS}/linked", params=dict(kind=kind, id=thing)).status_code == 404
    # Taking the reminder back takes its record along; a contact has no way back and its record stays.
    assert ok(anna.client.post(f"/api/acts/{remind['id']}/undo", json={}))["state"] == "undone"
    assert made(anna, chat, number) == ([("contact", contact["id"])], 0)
    assert places(anna, "reminder", key) == []
    # A second reminder that she then closes (it is in the history of Notifications): its chip stays and still leads from the message to it.
    assert tool_dispatch.invoke(task, "lumen_notification_remind", dict(title="Zweite Erinnerung", due=due))["done"] is False
    second = next(row for row in steps(anna, task) if row["state"] == "proposed")
    assert decide(anna, second)["state"] == "done"
    with connection(anna.id) as db:
        notice = db.execute("SELECT id,state_revision,reminder_key FROM notifications WHERE title='Zweite Erinnerung'").fetchone()
    ok(anna.client.post(f"/api/notifications/{notice['id']}", json=dict(revision=notice["state_revision"], archived=True)))
    later = str(notice["reminder_key"])
    assert ("reminder", later) in made(anna, chat, number)[0] and places(anna, "reminder", later) == [(chat, "made")]


def test_a_message_sent_and_a_mark_set_by_her_yes_are_lines_under_the_message(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    first = ok(send(ben, chat, "Zement ist bestellt"))["seq"]
    message = next(row["id"] for row in show(anna, chat)["messages"] if row["seq"] == first)

    def cards(task):
        """Each card of the run as the page gets it: how it stands and what it says; waiting, it is the question itself."""
        run = next(row for row in show(anna, chat)["runs"] if row["task"] == str(task["id"]))
        return [(row["state"], (row["effect"] or {}).get("line", row["title"])) for row in run["cards"]]

    def sent_of(task):
        run = next(row for row in show(anna, chat)["runs"] if row["task"] == str(task["id"]))
        return [row["sent"] for row in run["cards"]]

    def asking(call):
        ok(asks_about(anna, chat, "Mach das.", first))
        task = claimed(turns(anna)[-1]["id"])
        call(task)
        parked(task)
        return task, waiting(anna, task)[0]

    # A mark: the card waits as a line, her yes makes it done, and taking the mark away says so.
    task, step = asking(lambda task: tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, mark=dict(label="Terrasse", numbers=[first]))))
    assert cards(task) == [("proposed", "Als „Terrasse“ markieren?")]
    ok(decide_card(anna, task, step["id"], True))
    assert cards(task) == [("done", dict(what="Markieren", subject="Terrasse"))]
    ok(anna.client.delete(f"{CHATS}/{chat}/messages/{message}/mark"))
    assert cards(task) == [("undone", dict(what="Markieren", subject="Terrasse"))]

    # A message: the way back is the one of any message of hers (withdrawing it); the line follows. A declined one leaves no line.
    task, step = asking(lambda task: tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Bis Samstag, Ben!")))
    assert [state for state, _ in cards(task)] == ["proposed"]
    ok(decide_card(anna, task, step["id"], True))
    assert cards(task) == [("done", dict(what="Nachricht senden", subject="Bis Samstag, Ben!"))]
    sent = next(row for row in reversed(show(anna, chat)["messages"]) if row.get("lumen"))
    assert sent_of(task) == [dict(chat=chat, message=sent["id"])]
    ok(anna.client.delete(f"{CHATS}/{chat}/messages/{sent['id']}"))
    assert cards(task) == [("undone", dict(what="Nachricht senden", subject="Bis Samstag, Ben!"))] and sent_of(task) == [None]
    # A guest let in: like a message, no way back from the line.
    task, step = asking(lambda task: tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, guest=dict(name="Frau Keller"))))
    assert [state for state, _ in cards(task)] == ["proposed"]
    ok(decide_card(anna, task, step["id"], True))
    assert cards(task) == [("done", dict(what="Gast einladen", subject="Frau Keller"))]
    # A new group: no way back from the line, and withdrawing its first message does not take the group back.
    task, step = asking(lambda task: tool_dispatch.invoke(task, "lumen_chat_write", dict(group=dict(name="Urlaub", people=["Ben"], text="Hallo ihr"))))
    assert cards(task) == [("proposed", "Gruppe „Urlaub“ anlegen?")]
    ok(decide_card(anna, task, step["id"], True))
    assert cards(task) == [("done", dict(what="Gruppe anlegen", subject="Urlaub"))] and sent_of(task) == [None]
    with connection() as db:
        greeting = db.execute("SELECT chat_id,id FROM chat_messages WHERE body='Hallo ihr'").fetchone()
    ok(anna.client.delete(f"{CHATS}/{greeting['chat_id']}/messages/{greeting['id']}"))
    assert cards(task) == [("done", dict(what="Gruppe anlegen", subject="Urlaub"))]
    task, step = asking(lambda task: tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Doch nicht")))
    ok(decide_card(anna, task, step["id"], False))
    assert cards(task) == []
    # What she asked is hers alone; a run without a message carries lines of its own as well, for the page to place.
    assert show(ben, chat)["runs"] == []
    with connection(ben.id) as db:
        assert db.execute("SELECT count(*) n FROM chat_runs").fetchone()["n"] == 0


def test_a_run_whose_steps_are_done_says_so_also_where_her_yes_continued_it(people):
    """`done`: its answer reports what was done, so there is nothing to take over into the chat (`chat-lumen.tsx`)."""
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Das Angebot brauche ich bis Freitag."))
    ok(asks_alone(anna, chat, "Erinnere mich in drei Tagen ans Angebot."))
    task = claimed(turns(anna)[-1]["id"])
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    due = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    tool_dispatch.invoke(task, "lumen_notification_remind", dict(title="Angebot prüfen", due=due))

    def done():
        return {row["task"]: row["done"] for row in show(anna, chat)["runs"]}

    assert done() == {str(task["id"]): False}  # it waits for her
    finished(task["id"])
    step, = steps(anna, task)
    assert decide(anna, step)["state"] == "done"
    runs = done()
    assert len(runs) == 2 and all(runs.values()), runs  # the turn her yes continued only reports it
    ok(anna.client.post(f"/api/acts/{step['id']}/undo", json={}))
    assert not any(done().values())


def test_a_draft_and_an_event_of_a_run_lead_back_to_the_message(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    with connection() as db:
        db.execute("UPDATE users SET name='Anna' WHERE id=%s", (user["id"],))
    from types import SimpleNamespace
    anna = SimpleNamespace(client=owner, id=str(user["id"]), name="Anna", account=user)
    ben = person("Ben")
    chat, number, task = asked_about(anna, ben, "Schreib Lea eine Antwort und trag das Treffen ein.")
    calendar = ok(owner.post("/api/calendar/local", json=dict(id=str(uuid.uuid4()), title="Büro")))["id"]
    draft = tool_dispatch.invoke(task, "lumen_inbox_draft", dict(account_id=cfg["id"], recipients=["lea@example.test"], subject="Treffen", body="Gern."))
    assert tool_dispatch.invoke(task, "lumen_inbox_calendar_propose", dict(
        calendar_id=calendar, title="Treffen mit Lea", start="2026-11-01T08:00:00Z", end="2026-11-01T09:00:00Z"))["done"] is False
    # The draft exists at once and leads back; the event only exists with her yes in the calendar.
    assert made(anna, chat, number) == ([("mail_draft", draft["id"])], 0)
    assert places(anna, "mail_draft", draft["id"]) == [(chat, "made")]
    decide(anna, steps(anna, task)[-1])
    event, = ok(owner.get(f"/api/calendar/local/{calendar}/events", params=dict(start="2026-11-01", end="2026-11-02")))["items"]
    assert made(anna, chat, number) == (sorted([("mail_draft", draft["id"]), ("event", event["id"])]), 0)
    assert places(anna, "event", event["id"]) == [(chat, "made")]
    # One she declines leaves no record, and Ben sees locks only.
    assert tool_dispatch.invoke(task, "lumen_inbox_calendar_propose", dict(
        calendar_id=calendar, title="Anderer Termin", start="2026-11-02T08:00:00Z", end="2026-11-02T09:00:00Z"))["done"] is False
    decide(anna, steps(anna, task)[-1], allow=False)
    assert made(anna, chat, number)[0] == sorted([("mail_draft", draft["id"]), ("event", event["id"])])
    assert made(ben, chat, number) == ([], 2)
