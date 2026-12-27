"""What Lumen asks her yes for in a chat (a message, marked messages, a guest, a new group) is written whole in her language when it is
asked (`rust/src/chat_tool.rs`, `chat_marks.rs`): the question, the words of the card, what it adds and what her yes means.
Only the words of the people stay as they were written. The Mitteilung that goes with it is stored in German and read in
her language (`rust/src/english.rs` for the iPhone app, `web/src/notifications.tsx`): with the time the request lapses, the
way the server writes it (`taskexec.rs`; the others that wait, `{more}`, are in the unit test of `english.rs`).

One test for every card, in both languages: the English must not leave a German word on the card (the invitation said "liest
ab heute" and "Nicht zu sehen" in English), and the German stays as it was."""
import re
from zoneinfo import ZoneInfo

import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import execute, running_task
from test_chat import CHATS, group, ok, send, show
from test_chat_lumen import asks, parked, people as people, turns, waiting
from test_chat_marks import marking
from test_taskexec_tools import call, value

pytestmark = pytest.mark.usefixtures("isolated_database")

PHONE = {"User-Agent": "LumenMobile/53 CFNetwork/1600 Darwin/25.0", "Accept-Language": "en-GB,en;q=0.9"}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sept", "Oct", "Nov", "Dec"]


def language(who, name):
    ok(who.client.put("/api/sync-preferences", json={"revision": 0, "enabled": False,
                                                      "profile": {"language": name, "appearance": "glass"}}))


def english_day(day):
    """19.12.2026 as English writes it: 19 Dec 2026."""
    d, m, y = day.split(".")
    return f"{int(d)} {MONTHS[int(m) - 1]} {y}"


def card(who, chat, **arguments):
    task = running_task(who.account, tools_enabled=True)
    asked = tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, **arguments) if chat else arguments)
    assert False in (asked.get("sent"), asked.get("invited"), asked.get("created")), asked
    parked(task)
    step, = waiting(who, task)
    return step


@pytest.mark.parametrize("name", ["de", "en"])
def test_every_card_of_a_chat_is_written_in_her_language(people, name):
    anna, ben, _ = people
    chat = group(anna, ben)
    number = ok(send(ben, chat, "Termin ist Freitag"))["seq"]
    language(anna, name)
    today = ok(anna.client.post(f"{CHATS}/{chat}/guests/preview", json=dict(name="Frau Keller")))["today"]
    own = card(anna, chat, text="Ich bringe Brot mit.")
    mark = marking(anna, chat, "Terrasse", [number])[1]
    guest = card(anna, chat, guest=dict(name="Frau Keller"))
    new = card(anna, None, group=dict(name="Terrasse", people=["Ben"], text="Bis Samstag."))
    shown = lambda step: {key: step[key] for key in ("title", "body", "note", "lines")}  # noqa: E731
    if name == "de":
        assert shown(own) == dict(
            title="Nachricht in „Gartenhaus“ senden?", body="Ich bringe Brot mit.", lines=[],
            note="Mit deiner Erlaubnis steht genau dieser Text in deinem Namen im Chat, als von Lumen geschrieben.")
        assert shown(mark) == dict(
            title="Als „Terrasse“ markieren?", body="Ben: Termin ist Freitag", lines=[],
            note="Die Nachrichten bleiben, wo sie sind. Alle Mitglieder des Chats „Gartenhaus“ sehen die Markierung.")
        assert shown(guest) == dict(
            title="Frau Keller als Gast in „Gartenhaus“ einladen?", lines=[],
            note="Der Link gilt ohne Konto. Er steht danach im Chat unter Info.",
            body=f"Frau Keller liest ab heute ({today}) mit und kann schreiben, ohne Konto.\n\n1 Nachricht von heute:\n"
                 "Ben: Termin ist Freitag\n\nNicht zu sehen: Früheres, andere Chats, Aufgaben, Kalender, Drive.")
        assert shown(new) == dict(
            title="Gruppe „Terrasse“ anlegen?", lines=[],
            body="Mit dir in der Gruppe:\nBen\n\nErste Nachricht:\nBis Samstag.",
            note="Mit deiner Erlaubnis entsteht die Gruppe mit genau diesen Personen, und du verwaltest sie. Die erste Nachricht steht dort in deinem Namen, als von Lumen geschrieben.")
    else:
        assert shown(own) == dict(
            title="Send this message to “Gartenhaus”?", body="Ich bringe Brot mit.", lines=[],
            note="With your permission exactly this text appears in the chat in your name, marked as written by Lumen.")
        assert shown(mark) == dict(
            title="Mark as “Terrasse”?", body="Ben: Termin ist Freitag", lines=[],
            note="The messages stay where they are. All members of the chat “Gartenhaus” see the mark.")
        assert shown(guest) == dict(
            title="Invite Frau Keller as a guest to “Gartenhaus”?", lines=[],
            note="The link works without an account. You then find it in the chat under Info.",
            body=f"Frau Keller reads along from today ({english_day(today)}) and can write, without an account.\n\n"
                 "1 message from today:\nBen: Termin ist Freitag\n\n"
                 "Not visible: anything earlier, other chats, tasks, calendar, Drive.")
        assert shown(new) == dict(
            title="Create the group “Terrasse”?", lines=[],
            body="In the group with you:\nBen\n\nFirst message:\nBis Samstag.",
            note="With your permission the group is created with exactly these people, and you manage it. The first message appears there in your name, marked as written by Lumen.")


@pytest.mark.parametrize("name", ["de", "en"])
def test_a_card_names_the_writer_of_a_gone_account_in_her_language(people, name):
    """A message of an account that is no longer there: its line on the card said "a former account" to everybody."""
    anna, ben, _ = people
    chat = group(anna, ben)
    number = ok(send(ben, chat, "Termin ist Freitag"))["seq"]
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (ben.id,))
    language(anna, name)
    who = "ein früheres Konto" if name == "de" else "a former account"
    mark = marking(anna, chat, "Terrasse", [number])[1]
    assert mark["body"] == f"{who}: Termin ist Freitag"
    answer = card(anna, chat, text="Gerne.", answers_number=number)
    assert [line["text"] for line in answer["lines"] if "Termin" in line["text"]] == [f"{who}: Termin ist Freitag"], answer["lines"]


def test_the_notice_of_a_waiting_invitation_reads_in_english_with_its_time(people, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Termin ist Freitag"))
    ok(asks(anna, chat, "@Lumen lade Frau Keller ein und sag Bescheid"))
    identity = turns(anna)[-1]["id"]

    def model(turn, *_):
        assert value(call(turn["_native"], "lumen_chat_write", dict(chat=chat, guest=dict(name="Frau Keller")), 2))["invited"] is False
        return "Ich habe die Einladung vorbereitet."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(identity)
    with connection() as db:
        stored = db.execute("SELECT id,title,body FROM notifications WHERE task_id=%s", (identity,)).fetchone()
    # Stored as the server writes it, German; the German person reads it as it is.
    assert stored["title"] == "Eine Einladung wartet auf deine Erlaubnis"
    assert re.fullmatch(r"Lumen möchte einen Gast in „Gartenhaus“ einladen\. Offen bis \d\d\.\d\d\.\d{4}, \d\d:\d\d; "
                        r"ohne deine Erlaubnis kommt niemand dazu\. .*", stored["body"]), stored["body"]
    # The iPhone app reads it in the language of the device.
    notice = ok(anna.client.get(f"/api/notifications/{stored['id']}", headers=PHONE))
    assert notice["title"] == "An invitation is waiting for your permission"
    assert re.fullmatch(r"Lumen wants to invite a guest to “Gartenhaus”\. Open until \d{1,2} [A-Z][a-z]+ \d{4} at \d\d:\d\d; "
                        r"without your permission nobody is added\. In the task in Lumen in the browser you see what the guest would see\.",
                        notice["body"]), notice["body"]


def test_the_time_a_request_lapses_is_named_in_the_zone_of_her_notification_settings(people, monkeypatch, tmp_path):
    """The page hands the zone of the browser to the settings once (`web/tests/account-zone.browser.js`); from then on the
    Mitteilung of a waiting request names its time there, as the header of the Mitteilung shows the time of the browser."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    saved = ok(anna.client.get("/api/notifications/delivery"))
    assert (saved["revision"], saved["timezone"]) == (0, "UTC")
    ok(anna.client.put("/api/notifications/delivery", json=saved | dict(timezone="Pacific/Kiritimati")))
    ok(asks(anna, chat, "@Lumen lade Frau Keller ein und sag Bescheid"))
    identity = turns(anna)[-1]["id"]

    def model(turn, *_):
        assert value(call(turn["_native"], "lumen_chat_write", dict(chat=chat, guest=dict(name="Frau Keller")), 2))["invited"] is False
        return "Ich habe die Einladung vorbereitet."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(identity)
    with connection() as db:
        body = db.execute("SELECT body FROM notifications WHERE task_id=%s", (identity,)).fetchone()["body"]
        lapses = db.execute("SELECT decision_expires FROM assistant_tool_calls WHERE task_id=%s", (identity,)).fetchone()["decision_expires"]
    there = lapses.astimezone(ZoneInfo("Pacific/Kiritimati")).strftime("%d.%m.%Y, %H:%M")
    assert there != lapses.astimezone(ZoneInfo("UTC")).strftime("%d.%m.%Y, %H:%M")
    assert f"Offen bis {there};" in body, (body, there)
