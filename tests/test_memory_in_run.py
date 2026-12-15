"""Learning in the ordinary run, with scripted engines and the real proposal writer."""
import json
from pathlib import Path

import pytest

import native_worker
from test_auth import account
from test_content_origin import receipt
from test_memory_guides import allow, propose, switched_on, turns, working
from test_memory_in_every_run import executed, model, queued, settle  # noqa: F401
from test_memory_learner import completed, submit as learn
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec import submit
from test_taskexec_routine import due, run
from test_taskexec_tools import value

SERVER = Path(__file__).resolve().parents[1] / "server"
LEARN = "propose lasting facts, preferences and decisions"


@pytest.mark.parametrize("source", ["tool", "skill"])
def test_proposal_instructions_keep_requests_and_allow_learning_only_from_the_person(source):
    if source == "tool":
        text = json.loads((SERVER / "tool_contract.json").read_text())["tools"]["lumen_memory_propose"]["description"]
    else:
        text = " ".join((SERVER / "skills/lumen-memory/SKILL.md").read_text().split())
    assert "only when requested" not in text
    assert "when the person asks" in text and "when your instructions say the person allows learning" in text
    assert "without being asked" in text and "lasting" in text and "useful" in text
    assert "one-off" in text and "external sources" in text


@pytest.mark.parametrize("routine", [False, True])
@pytest.mark.parametrize("settings,expected", [
    ({}, True), ({"solutions": False}, True), ({"learn": False}, False), ({"enabled": False}, False),
])
def test_ordinary_instruction_depends_on_learning_not_guides(model, routine, settings, expected):
    client, _ = account()
    switched_on(client, **settings)
    prompt = "Ich arbeite dauerhaft in Bern."
    task = (run(due(client, dict(name="Arbeit", kind="assistant", prompt=prompt))) if routine
            else executed(submit(client, prompt, tools=True)))
    assert task["state"] == "completed"
    assert (LEARN in turns(model)[-1][0]["_system"]) is expected


def test_no_learning_instruction_without_the_tool(model):
    client, user = account()
    switched_on(client)
    main = native_worker.running_task(user, tools_enabled=True)
    for identity in (submit(client), queued(user, delegated_by=main["id"], delegated_generation=1, watched=False)):
        assert executed(identity)["state"] == "completed"
        assert LEARN not in turns(model)[-1][0]["_system"]


@pytest.mark.parametrize("title,body,other_title,other_body", [
    ("Wohnort", "Ich wohne in Bern.", "Stadt", "Ich wohne in Bern."),
    ("Adresse", "Ich wohne in Bern.", "Stadt", "Wohnsitz ist Bern."),
    ("Home city", "I live in Bern.", "home CITY", "My home is in Bern."),
])
def test_both_passes_keep_one_card_and_the_second_pass_can_still_find_another_fact(
        model, title, body, other_title, other_body):
    client, _ = account()
    switched_on(client, solutions=False)
    first = []
    working(model, lambda task, *_: first.append(value(propose(task, title=title, body=body, kind="fact"))))
    task = executed(submit(client, body + " I work in Basel.", tools=True))
    assert task["state"] == "completed"
    model.during = lambda task, *_: learn(task, [
        dict(title=other_title, text=other_body, evidence=body, kind="fact", scope="global"),
        dict(title="Workplace", text="I work in Basel.", evidence="Basel", kind="fact", scope="global"),
    ])
    native_worker.memory_learn(task["id"])
    assert settle(task["id"])["memory_learning"] == "completed"
    cards = client.get("/api/memory/review").json()["proposals"]
    assert sorted(card["body"] for card in cards) == sorted([body, "I work in Basel."])
    assert all(card["state"] == "pending" for card in cards)
    assert client.get("/api/documents", params=dict(kind="memory")).json() == []
    assert allow(client, first[0])["body"] == body


@pytest.mark.parametrize("source", ["lumen_web_read", "lumen_notes_read"])
def test_content_read_from_outside_cannot_be_proposed_as_a_personal_fact(model, source):
    client, _ = account()
    switched_on(client)
    replies = []

    def read_then_propose(task, *_):
        receipt(task, source, delivered_foreign=source == "lumen_notes_read")
        replies.append(propose(task, title="City", body="I live in Bern."))

    working(model, read_then_propose)
    task = executed(submit(client, "What does the source say?", tools=True))
    assert task["state"] == "completed"
    assert client.get("/api/memory/review").json()["proposals"] == []
    assert replies[0]["isError"]


def test_a_phone_without_memory_rights_is_not_asked_to_learn(model):
    from test_mobile_context_picker import grants
    from test_mobile_scopes import paired_mobile

    owner, _, mobile, device = paired_mobile()
    switched_on(owner)
    grants(owner, device, ["tasks"])
    assert executed(submit(mobile, tools=True))["state"] == "completed"
    assert LEARN not in turns(model)[-1][0]["_system"]


def test_explicit_request_still_works_with_learning_off(model):
    client, _ = account()
    switched_on(client, learn=False)
    working(model, lambda task, *_: value(propose(task, title="Units", body="Use metric units.", kind="preference")))
    assert executed(submit(client, "Remember that I use metric units.", tools=True))["state"] == "completed"
    card, = client.get("/api/memory/review").json()["proposals"]
    assert card["state"] == "pending" and card["body"] == "Use metric units."


def test_correction_of_the_same_entry_keeps_the_first_preview(model):
    client, user = account()
    switched_on(client)

    old = "I live in Basel."
    model.during = lambda task, *_: learn(task, [
        dict(title="Home", text=old, evidence=old, kind="fact", scope="global"),
    ])
    native_worker.learn(completed(client, user, old))
    original, = client.get("/api/memory/review").json()["proposals"]
    saved = allow(client, original)
    working(model, lambda task, *_: value(propose(task, id=saved["id"], revision=1,
                                                 title="Address", body="New home in Bern.")))
    task = executed(submit(client, "I moved to Bern.", tools=True))
    assert task["state"] == "completed"
    model.during = lambda task, *_: learn(task, [
        dict(path=saved["id"], correction=True, title="Home", text="I live in Bern.",
             evidence="I moved to Bern.", kind="fact", scope="global"),
    ])
    native_worker.memory_learn(task["id"])
    assert settle(task["id"])["memory_learning"] == "completed"
    change, = client.get("/api/memory/review").json()["proposals"]
    assert change["document_id"] == saved["id"] and change["body"] == "New home in Bern."
    assert client.get("/api/documents/" + saved["id"]).json()["body"] == old
