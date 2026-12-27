"""Lumen prepares a new group (`lumen_chat_write` with `group`, `rust/src/chat_tool.rs`). The group exists only with her
yes, made through the same function as by hand (`chat::group`), with exactly the people on the card."""
import json
from pathlib import Path

import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import execute, running_task
from test_auth import account
from test_chat import CHATS, group, listed, notes, ok, send, show, texts
from test_chat_devices import phone_of, rights
from test_chat_guests import invite
from test_chat_lumen import (asks, asks_alone, claimed, decide, parked, people as people, person, refused, turns,  # noqa: F401
                             waiting)
from test_native_tools import receipt
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_run_continuity import folder, keep
from test_taskexec_tools import call, value

pytestmark = pytest.mark.usefixtures("isolated_database")

HELLO = "Hallo ihr zwei,\nbis Samstag."


def groups():
    with connection() as db:
        return db.execute("SELECT id::text AS id,name,icon,created_by::text AS created_by FROM chats WHERE kind='group' ORDER BY created,id").fetchall()


def members(chat):
    with connection() as db:
        return {(row["user_id"], row["admin"]) for row in db.execute(
            "SELECT user_id::text AS user_id,admin FROM chat_members WHERE chat_id=%s", (chat,)).fetchall()}


def make(task, people=("Ben", "Cleo"), name="Urlaub", **group_fields):
    return tool_dispatch.invoke(task, "lumen_chat_write", dict(group=dict(name=name, people=list(people), **group_fields)))


def card(who, task):
    parked(task)
    row, = waiting(who, task)
    return row


def no_group(task, **group_fields):
    """The refusal of a call that asks nothing."""
    return refused(task, "lumen_chat_write", dict(group=dict(dict(name="Urlaub", people=["Ben"]), **group_fields)))


def test_the_group_is_made_only_with_her_yes(people):
    anna, ben, cleo = people
    task = running_task(anna.account, tools_enabled=True)
    asked = make(task, text=HELLO)
    assert asked["created"] is False and groups() == []
    row = card(anna, task)
    assert (row["title"], row["lines"], row["chat"]) == ("Gruppe „Urlaub“ anlegen?", [], None)
    assert row["body"] == "Mit dir in der Gruppe:\nBen\nCleo\n\nErste Nachricht:\n" + HELLO
    assert "du verwaltest sie" in row["note"] and "von Lumen geschrieben" in row["note"]
    # Her yes, nobody else's.
    assert decide(ben, task, row["id"], True).status_code in (403, 404, 409) and groups() == []
    ok(decide(anna, task, row["id"], True))
    # A second click makes no second group.
    assert decide(anna, task, row["id"], True).status_code == 409
    made, = groups()
    assert (made["name"], made["icon"], made["created_by"]) == ("Urlaub", "house", anna.id)
    assert members(made["id"]) == {(anna.id, True), (ben.id, False), (cleo.id, False)}
    for who in (anna, ben, cleo):
        assert made["id"] in listed(who)
    message = show(ben, made["id"])["messages"][-1]
    assert (message["text"], message["sender"], message["lumen"]) == (HELLO, anna.id, True)
    assert notes(ben, made["id"]) == [("created", None)]
    with connection() as db:
        stored = db.execute("SELECT id::text AS id,confirmation FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)).fetchone()
    # The run is told the id of what her yes made: it can go on there, asking again each time.
    assert made["id"] == stored["id"] and made["id"] in stored["confirmation"]["outcome"]["allowed"]
    assert stored["confirmation"]["effect"]["line"] == dict(what="Gruppe anlegen", subject="Urlaub")
    more = running_task(anna.account, tools_enabled=True)
    assert tool_dispatch.invoke(more, "lumen_chat_write", dict(chat=made["id"], text="Noch etwas."))["sent"] is False


def test_without_a_message_and_declined(people):
    anna, ben, _ = people
    task = running_task(anna.account, tools_enabled=True)
    make(task, people=["Ben"])
    row = card(anna, task)
    assert row["body"] == "Mit dir in der Gruppe:\nBen" and "von Lumen" not in row["note"]
    ok(decide(anna, task, row["id"], False))
    assert groups() == []
    task = running_task(anna.account, tools_enabled=True)
    make(task, people=["Ben"])
    ok(decide(anna, task, card(anna, task)["id"], True))
    made, = groups()
    assert members(made["id"]) == {(anna.id, True), (ben.id, False)} and texts(ben, made["id"]) == []


def test_the_same_call_once_more_asks_once(people):
    anna, _, _ = people
    task = running_task(anna.account, tools_enabled=True)
    once = dict(group=dict(name="Urlaub", people=["Ben", "Cleo"]))
    # As the engine calls: there the replay rules apply.
    first, again = (tool_dispatch.call(task, "lumen_chat_write", once, number) for number in (1, 2))
    assert not first.get("isError"), first
    assert again["isError"] and "already_written" in again["content"][0]["text"], again
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM assistant_tool_calls WHERE task_id=%s AND decision_state='pending'",
                          (task["id"],)).fetchone()["n"] == 1


def test_one_call_one_thing_and_a_group_needs_no_chat(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    task = running_task(anna.account, tools_enabled=True)
    said = refused(task, "lumen_chat_write", dict(text="x", group=dict(name="Urlaub", people=["Ben"])))
    assert "genau eines" in said, said
    assert "lass chat weg" in refused(task, "lumen_chat_write", dict(chat=chat, group=dict(name="Urlaub", people=["Ben"])))
    assert "chat fehlt" in refused(task, "lumen_chat_write", dict(text="x"))
    assert "mindestens eine weitere Person" in no_group(task, people=["anna", "Anna"])
    no_group(task, name="  ")
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM assistant_tool_calls WHERE task_id=%s AND decision_state IS NOT NULL",
                          (task["id"],)).fetchone()["n"] == 0
    assert len(groups()) == 1


def test_who_is_meant_is_never_guessed(people):
    anna, ben, cleo = people
    first, second = person("Dora Weber"), person("Dora Weber")
    family = group(anna, first, name="Familie")
    ok(anna.client.post(CHATS, json=dict(person=first.id)))
    invite(anna, family, "Frau Keller")
    task = running_task(anna.account, tools_enabled=True)
    said = no_group(task, people=["dora weber"])
    assert first.id in said and second.id in said, said
    assert "Familie" in said and "Chat zu zweit" in said and "kein gemeinsamer Chat" in said, said
    # A first name, an unknown one, a guest and a guest's id: each is named back with who there is, nothing is asked.
    for wanted in ("Dora", "Emil", "Frau Keller"):
        said = no_group(task, people=["Ben", wanted])
        assert f"„{wanted}“" in said and "Rate nicht" in said, said
    # As the skill says it: the exact name where it is clear whom she means, a question only where it is not.
    assert "Nimm den genauen Namen, wo klar ist, wen sie meint, sonst frag sie" in no_group(task, people=["Dora"])
    assert first.id in no_group(task, people=["Dora"])
    with connection() as db:
        guest = db.execute("SELECT id::text AS id FROM chat_guests").fetchone()["id"]
    assert "Rate nicht" in no_group(task, people=[guest])
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM assistant_tool_calls WHERE task_id=%s AND (decision_state IS NOT NULL OR state<>'failed')",
                          (task["id"],)).fetchone()["n"] == 0
    assert [row["name"] for row in groups()] == ["Familie"]
    # With the id it is clear, and the card says which of the two it is.
    make(task, people=[second.id, "Cleo"])
    row = card(anna, task)
    assert row["body"] == "Mit dir in der Gruppe:\nDora Weber (kein gemeinsamer Chat)\nCleo"
    ok(decide(anna, task, row["id"], True))
    assert members(groups()[-1]["id"]) == {(anna.id, True), (second.id, False), (cleo.id, False)}
    # Two that nothing of hers tells apart: the end of the account's id does.
    first, second = person("Emil"), person("Emil")
    task = running_task(anna.account, tools_enabled=True)
    make(task, people=[first.id, second.id])
    body = card(anna, task)["body"]
    assert f"…{first.id[-4:]}" in body and f"…{second.id[-4:]}" in body, body


def test_an_account_that_is_gone_at_her_yes_makes_nothing_and_the_card_says_why(people):
    anna, ben, cleo = people
    task = running_task(anna.account, tools_enabled=True)
    make(task, text=HELLO)
    row = card(anna, task)
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (cleo.id,))
    response = decide(anna, task, row["id"], True)
    assert response.status_code == 409 and "kein aktives Konto" in response.json()["detail"], response.text
    assert groups() == []
    after, = waiting(anna, task)
    assert after["id"] == row["id"] and after["lines"] == [dict(label="Nicht angelegt", text="Cleo: kein aktives Konto mehr")]
    assert decide(anna, task, row["id"], True).status_code == 409 and groups() == []
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (ben.id,))
    assert decide(anna, task, row["id"], True).status_code == 409 and groups() == []
    assert waiting(anna, task)[0]["lines"] == [dict(label="Nicht angelegt", text="Ben, Cleo: kein aktives Konto mehr")]
    ok(decide(anna, task, row["id"], False))
    with connection() as db:
        heard = db.execute("SELECT confirmation->'outcome'->>'declined' AS said FROM assistant_tool_calls WHERE id=%s",
                           (row["id"],)).fetchone()["said"]
    # The run hears that accounts were missing, not only that she said no, and can offer the group without them.
    assert "Ben, Cleo" in heard and "no active account" in heard and "without them" in heard, heard


def test_unwatched_after_foreign_content_the_card_waits(people):
    anna, _, _ = people
    task = running_task(anna.account, tools_enabled=True, watched=False)
    receipt(task, "lumen_web_search", {"text": "x"}, {"query": "y"})
    assert make(task)["created"] is False
    row = card(anna, task)
    assert groups() == [] and row["title"] == "Gruppe „Urlaub“ anlegen?"


def test_somebody_else_asking_in_a_chat_asks_only_for_themselves(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(asks(ben, chat, "@Lumen mach eine Gruppe Urlaub mit Cleo"))
    task = claimed(turns(ben)[-1]["id"])
    make(task, people=["Cleo"])
    row = card(ben, task)
    assert anna.client.get(f"/api/tasks/{task['id']}/tool-approvals").status_code in (403, 404)
    assert decide(anna, task, row["id"], True).status_code in (403, 404, 409) and len(groups()) == 1
    ok(decide(ben, task, row["id"], True))
    made = groups()[-1]["id"]
    assert members(made) == {(ben.id, True), (cleo.id, False)}
    with connection() as db:
        heard = db.execute("SELECT confirmation->'outcome'->>'allowed' AS said FROM assistant_tool_calls WHERE id=%s",
                           (row["id"],)).fetchone()["said"]
    assert made in heard and "her own conversation" in heard and "lumen_chat_write" not in heard, heard


def test_where_others_read_along_the_refusal_names_nothing_of_hers(people):
    anna, ben, _ = people
    first, second = person("Dora Weber"), person("Dora Weber")
    group(anna, first, name="Geheime Runde")
    chat = group(anna, ben)
    ok(asks(anna, chat, "@Lumen mach eine Gruppe mit Dora"))
    task = claimed(turns(anna)[-1]["id"])
    said = no_group(task, people=["Dora"])
    assert first.id in said and second.id in said and "Geheime" not in said, said
    # „Nur ich“ is hers alone: there her chats tell the two apart.
    alone = ok(asks_alone(anna, chat, "Mach eine Gruppe mit Dora"))["task"]
    assert "Geheime Runde" in no_group(claimed(alone), people=["Dora"])
    # Somebody without an account reads along: not a name of an account.
    invite(anna, chat, "Frau Keller")
    ok(asks(anna, chat, "@Lumen mach eine Gruppe mit Dora"))
    task = claimed(turns(anna)[-1]["id"])
    said = no_group(task, people=["Dora"])
    assert "Weber" not in said and first.id not in said and "Ben" not in said, said
    # What is clear is prepared there like anywhere.
    assert make(task, people=["Ben"])["created"] is False


def test_the_resumed_run_hears_the_id_of_the_new_group(people, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(asks_alone(anna, chat, "Mach eine Gruppe Urlaub mit Ben"))
    identity = turns(anna)[-1]["id"]
    prompts = []

    def model(turn, *_):
        prompts.append(turn["prompt"])
        if len(prompts) == 1:
            assert value(call(turn["_native"], "lumen_chat_write", dict(group=dict(name="Urlaub", people=["Ben"])), 2))["created"] is False
            return "Ich habe die Gruppe vorbereitet."
        assert value(call(turn["_native"], "lumen_chat_write", dict(chat=groups()[-1]["id"], text="Los geht's."), 3))["sent"] is False
        return "Angelegt."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(identity)
    with connection() as db:
        notice = db.execute("SELECT title,body FROM notifications WHERE task_id=%s", (identity,)).fetchone()
    assert notice["title"] == "Eine Gruppe wartet auf deine Erlaubnis" and "„Urlaub“" in notice["body"]
    task = turns(anna)[-1]
    ok(decide(anna, task, waiting(anna, task)[0]["id"], True))
    made = groups()[-1]["id"]
    keep(folder(tmp_path, anna.account, identity))
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    execute(identity, generation=turns(anna)[-1]["generation"])
    assert made in prompts[1] and "the group has been created" in prompts[1], prompts
    asked, = waiting(anna, turns(anna)[-1])
    assert asked["title"] == "Nachricht in „Urlaub“ senden?" and asked["body"] == "Los geht's.", asked


def test_the_card_is_in_english_for_her(people):
    anna, _, _ = people
    ok(anna.client.put("/api/sync-preferences", json={"revision": 0, "enabled": False,
                                                      "profile": {"language": "en", "appearance": "glass"}}))
    first, _second = person("Dora"), person("Dora")
    ok(anna.client.post(CHATS, json=dict(person=first.id)))
    task = running_task(anna.account, tools_enabled=True)
    make(task, people=[first.id, "Ben"], text="Bis Samstag.")
    row = card(anna, task)
    assert row["title"] == "Create the group “Urlaub”?"
    assert row["body"] == "In the group with you:\nDora (one-to-one chat)\nBen\n\nFirst message:\nBis Samstag."
    assert row["note"] == ("With your permission the group is created with exactly these people, and you manage it. "
                           "The first message appears there in your name, marked as written by Lumen.")
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (first.id,))
    assert decide(anna, task, row["id"], True).status_code == 409
    after, = waiting(anna, task)
    assert after["lines"] == [dict(label="Not created", text="Dora: no active account any more")]


def test_her_own_name_does_not_pick_a_namesake_unasked(people):
    anna, _, _ = people
    other = person("Anna")
    task = running_task(anna.account, tools_enabled=True)
    said = no_group(task, people=["Anna", "Ben"])
    assert f"Anna [id {other.id}; kein gemeinsamer Chat]" in said and "sie selbst" in said, said
    make(task, people=[other.id, "Ben"])
    assert card(anna, task)["body"] == "Mit dir in der Gruppe:\nAnna (kein gemeinsamer Chat)\nBen"


def test_the_card_tells_a_name_from_a_longer_one_that_holds_it(people):
    anna, _, _ = people
    weber, _plain = person("Dora Weber"), person("Dora")
    group(anna, weber, name="Familie")
    task = running_task(anna.account, tools_enabled=True)
    make(task, people=["Dora"])
    # She may have meant Dora Weber of her family: the card says that this one is not.
    assert card(anna, task)["body"] == "Mit dir in der Gruppe:\nDora (kein gemeinsamer Chat)"
    task = running_task(anna.account, tools_enabled=True)
    make(task, people=["Dora Weber", "Ben"])
    assert card(anna, task)["body"] == "Mit dir in der Gruppe:\nDora Weber\nBen"


def test_spaces_do_not_make_two_names(people):
    anna, _, _ = people
    first, second = person("Dora Weber"), person("Dora  Weber")
    task = running_task(anna.account, tools_enabled=True)
    said = no_group(task, people=["Dora Weber"])
    assert first.id in said and second.id in said, said
    make(task, people=[first.id, second.id])
    one, two = card(anna, task)["body"].split("\n")[1:]
    assert one != two and f"…{first.id[-4:]}" in one + two and f"…{second.id[-4:]}" in one + two, (one, two)


def test_a_refusal_stays_short_enough_to_say_who_there_is(people):
    anna, _, _ = people
    person("Zora " + "z" * 1500)
    task = running_task(anna.account, tools_enabled=True)
    said = no_group(task, people=[f"{number} " + "x" * 190 for number in range(12)])
    # Beyond 2,000 characters only one fixed sentence is left (`api::carried`).
    assert "→ Ben, Cleo" in said and "+1" in said, said


def test_a_phone_with_the_right_chat_alone_sees_and_allows_the_card():
    phone, anna, identity = phone_of("Anna")
    ben = person("Ben")
    chat = group(anna, ben)
    ok(asks_alone(anna, chat, "Mach eine Gruppe Urlaub mit Ben"))
    task = claimed(turns(anna)[-1]["id"])
    make(task, people=["Ben"])
    parked(task)
    rights(anna.client, identity, ["chat"])
    row, = waiting(phone, task)
    ok(decide(phone, task, row["id"], True))
    assert groups()[-1]["name"] == "Urlaub" and len(groups()) == 2


def test_the_texts_say_what_the_tool_does():
    root = Path(__file__).resolve().parents[1]
    spec = json.loads((root / "server/tool_contract.json").read_text())["tools"]["lumen_chat_write"]
    for said in (spec["description"], (root / "server/skills/lumen-chat/SKILL.md").read_text(), (root / "docs/apps.md").read_text()):
        # With `guest` the same tool does let somebody into a group that exists.
        said = " ".join(said.split())
        assert "adds nobody" not in said and "adds no account to a group that exists" in said, said[:200]
    # One label for every step of the tool: a message, a guest, marks or a new group.
    assert spec["label"] == "Im Chat etwas vorbereiten"
    assert json.loads((root / "web/src/en.json").read_text())[spec["label"]] == "Prepare something in chat"


def test_her_own_shorter_name_is_not_dropped_beside_a_longer_one(people):
    anna, _, _ = people
    person("Anna Weber")
    task = running_task(anna.account, tools_enabled=True)
    said = no_group(task, people=["Anna", "Ben"])
    assert "Anna [sie selbst, ist schon dabei], Anna Weber" in said, said
    make(task, people=["Anna Weber", "Ben"])
    assert card(anna, task)["body"] == "Mit dir in der Gruppe:\nAnna Weber\nBen"
