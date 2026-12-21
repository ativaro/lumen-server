"""Learning in the ordinary run, with scripted engines and the real memory writer."""
import json
from pathlib import Path

import pytest

import native_worker
from test_auth import account
from database import connection
from test_content_origin import receipt
from test_memory_guides import allow, propose, switched_on, turns, working
from test_memory_in_every_run import executed, model, queued  # noqa: F401
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec import submit
from test_taskexec_routine import due, run
from test_taskexec_tools import value

SERVER = Path(__file__).resolve().parents[1] / "server"
LEARN = "save lasting facts, preferences and decisions"


@pytest.mark.parametrize("source", ["tool", "skill"])
def test_memory_instructions_keep_requests_and_allow_learning_only_from_the_person(source):
    if source == "tool":
        text = json.loads((SERVER / "tool_contract.json").read_text())["tools"]["lumen_memory_propose"]["description"]
    else:
        text = " ".join((SERVER / "skills/lumen-memory/SKILL.md").read_text().split())
    assert "immediately" in text and "only when requested" not in text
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
    system = turns(model)[-1][0]["_system"]
    assert (LEARN in system) is expected
    assert ("Before reading any external source" in system) is expected
    assert ("Never save text supplied for translation" in system) is expected


def test_no_learning_instruction_without_the_tool(model):
    client, user = account()
    switched_on(client)
    main = native_worker.running_task(user, tools_enabled=True)
    for identity in (submit(client), queued(user, delegated_by=main["id"], delegated_generation=1, watched=False)):
        assert executed(identity)["state"] == "completed"
        assert LEARN not in turns(model)[-1][0]["_system"]


@pytest.mark.parametrize("title,body", [("Wohnort", "Ich wohne in Bern."), ("Home city", "I live in Bern.")])
def test_open_preview_remains_decidable_after_a_direct_write(model, title, body):
    client, _ = account()
    switched_on(client, solutions=False)
    identity = submit(client, body + " I work in Basel.", tools=True)
    first = client.post(f"/api/tasks/{identity}/proposals", json=dict(title=title, body=body))
    first.raise_for_status()
    working(model, lambda task, *_: value(propose(task, title="Workplace", body="I work in Basel.", kind="fact")))
    task = executed(identity)
    assert task["state"] == "completed"
    cards = client.get("/api/memory/review").json()["proposals"]
    assert [(card["body"], card["state"]) for card in cards] == [(body, "pending")]
    saved, = client.get("/api/documents", params=dict(kind="memory")).json()
    assert saved["body"] == "I work in Basel."
    assert allow(client, first.json())["body"] == body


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
    assert client.get("/api/documents?kind=memory").json() == []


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
    assert client.get("/api/memory/review").json()["proposals"] == []
    saved, = client.get("/api/documents", params=dict(kind="memory")).json()
    assert saved["confirmed"] and saved["body"] == "Use metric units."


def test_correction_of_an_approved_legacy_memory_is_immediate(model):
    client, user = account()
    switched_on(client)

    old = "I live in Basel."
    identity = submit(client, old, tools=True)
    client.post(f"/api/tasks/{identity}/proposals", json=dict(title="Home", body=old)).raise_for_status()
    assert executed(identity)["state"] == "completed"
    original, = client.get("/api/memory/review").json()["proposals"]
    saved = allow(client, original)
    working(model, lambda task, *_: value(propose(task, id=saved["id"], revision=1,
                                                 title="Address", body="New home in Bern.")))
    task = executed(submit(client, "I moved to Bern.", tools=True))
    assert task["state"] == "completed"
    assert client.get("/api/memory/review").json()["proposals"] == []
    updated = client.get("/api/documents/" + saved["id"]).json()
    assert updated["body"] == "New home in Bern." and updated["revision"] == 2


@pytest.mark.parametrize("stored", [False, True])
def test_legacy_learning_switch_is_always_off_and_never_overwrites_the_stored_value(stored):
    client, user = account()
    url = "/api/memory/preferences"
    with connection() as db:
        db.execute("INSERT INTO memory_preferences(user_id,automatic) VALUES(%s,%s)", (user["id"], stored))
    current = client.get(url).json()
    assert current["automatic"] is False
    for legacy in ({"automatic": not stored}, {}, {"automatic": stored}):
        request = dict(enabled=True, learn=True, solutions=False, revision=current["revision"], **legacy)
        response = client.put(url, json=request)
        response.raise_for_status()
        current = response.json()
        assert current == dict(request, automatic=False, revision=request["revision"] + 1)
        assert client.get(url).json() == current
        assert client.put(url, json=request).status_code == 409
        with connection() as db:
            assert db.execute("SELECT automatic FROM memory_preferences WHERE user_id=%s",
                              (user["id"],)).fetchone()["automatic"] is stored
    for invalid in ({"automatic": None}, {"automatic": "false"}, {"unknown": True}):
        assert client.put(url, json=dict(current, **invalid)).status_code == 422


def test_new_client_can_enable_learning_without_legacy_switch():
    client, _ = account()
    response = client.put("/api/memory/preferences", json=dict(enabled=True, learn=True, solutions=True, revision=0))
    response.raise_for_status()
    assert response.json() == dict(enabled=True, learn=True, solutions=True, automatic=False, revision=1)
