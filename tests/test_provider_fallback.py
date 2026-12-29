"""The person's Ersatzmodell: where a run would wait for its provider or end for an empty balance, it goes on in the same
engine session with the model she chose as a replacement, if she chose one. With the real engine
(`LUMEN_OPENCODE_BIN`, or the image's `/usr/local/bin/opencode`) against two stand-ins of
tests/provider_wait_stand_in.py: her main provider and the one of her replacement."""
import json
import time

import pytest

import native_worker
import service_keys
from database import connection
from provider_wait_stand_in import NOTES, TEXT, provider
from test_auth import account
from test_project_collections import shared_project
from test_provider_wait import (  # noqa: F401
    ASKED, BUSY, DOWN, EMPTY, ENGINE, LIMITED, NAMED, QUOTA, UNNAMED, WRITTEN, begin, calls, code_project, due, notes,
    project_runtime, row, seconds_left, stand_in, trace, work, writes)
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec import submit

from pathlib import Path

pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")

BROKEN = (401, [], {"error": {"message": "Incorrect API key provided.", "type": "invalid_request_error"}})
TOO_LONG = (400, [], {"error": {"message": "This model's maximum context length is 4096 tokens.",
                                "type": "invalid_request_error", "code": "context_length_exceeded"}})


@pytest.fixture
def spare(monkeypatch, stand_in):  # noqa: F811
    with provider() as state:
        monkeypatch.setenv("LUMEN_PROVIDER_ORIGINS", f"{stand_in.origin},{state.origin}")
        # Debug builds only: it also answers in place of a built-in address (Anthropic's).
        monkeypatch.setenv("LUMEN_TEST_PROVIDER_ADDRESS", f"{state.origin}/built-in")
        yield state


@pytest.fixture
def chat(stand_in, spare, isolated_database, rust_server):  # noqa: F811
    client, user = account()
    save(user, ersatz(spare))
    return client, user, stand_in, spare


def ersatz(spare, **changed):
    return {**dict(provider="ersatz", api_key="synthetic-spare-key", base_url=f"{spare.origin}/v1", model="ersatz/zwei"),
            **changed}


def save(user, fallback):
    main = f"{main_origin}/v1"
    service_keys.store_provider(user["id"], dict(provider="warte", api_key="synthetic-only-key", base_url=main,
                                                 model="warte/warte", **({"fallback": fallback} if fallback else {})))


main_origin = ""


@pytest.fixture(autouse=True)
def _main(stand_in):  # noqa: F811
    global main_origin
    main_origin = stand_in.origin


def usage(identity):
    with connection() as db:
        return {(r["provider"], r["model"]): (r["input"], r["output"]) for r in db.execute(
            "SELECT provider,model,sum(input)::int AS input,sum(output)::int AS output FROM token_usage "
            "WHERE session LIKE %s GROUP BY provider,model", (row(identity)["engine_session"] + "%",))}


def switched(identity, stand_in, why):  # noqa: F811
    """The run gave up its place for the replacement: it is due at once, nothing is lost."""
    task = row(identity)
    assert task["state"] == "queued", (task["state"], task["error"], task["engine_trace"], stand_in.seen)
    mark = task["engine_trace"]["fallback"]
    assert (mark["active"], mark["why"], mark["model"], mark["from"]) == (True, why, "zwei", "warte"), mark
    assert "provider" not in task["engine_trace"] and seconds_left(identity) <= 0, task["engine_trace"]
    return task


def done_by(identity, answering):
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["state"], task["error"], task["engine_trace"])
    assert notes() == sorted(NOTES), "every note exactly once"
    assert calls(identity) == [("lumen_notes_create", "completed")] * 2
    last = answering.runs()[-1]["messages"]
    assert len([m for m in last if m["role"] == "tool"]) == 2, "the history and both results went along"
    assert any("Lege die zwei Notizen an" in str(m["content"]) for m in last if m["role"] == "user")
    return task


@pytest.mark.parametrize("refusal,why", [(UNNAMED, "limit"), (NAMED, "limit"), (DOWN, "down"), ((0, [], None), "down"),
                                         (EMPTY, "quota")], ids=["429", "429-named", "503", "unreachable", "402"])
def test_a_refused_run_is_finished_by_the_replacement(chat, refusal, why):
    client, user, stand_in, spare = chat
    identity = begin(client, stand_in, refusal)
    first = switched(identity, stand_in, why)
    assert not spare.runs() and notes() == sorted(NOTES)
    work()
    task = done_by(identity, spare)
    assert task["engine_session"] == first["engine_session"] and len(spare.runs()) == 1
    assert spare.runs()[0]["model"] == "zwei"
    assert task["engine_trace"]["stood_in"] == {"why": why, "model": "zwei", "from": "warte"}, task["engine_trace"]
    # The sentence stays with the answer, for her and nobody else's reading of it.
    shown = client.get(f"/api/tasks/{identity}").json()["engine_trace"]["fallback"]
    assert (shown["active"], shown["why"], shown["model"], shown["from"]) == (True, why, "zwei", "warte"), shown
    earlier = client.get(f"/api/tasks/{identity}/history").json()
    assert earlier[-1]["engine_trace"]["fallback"]["model"] == "zwei", earlier
    # Each model counts what it did: two answered steps before, one answer after.
    assert usage(identity) == {("warte", "warte"): (18, 10), ("ersatz", "zwei"): (9, 5)}
    # The next run starts with the main model again.
    stand_in.refuse = None
    other = submit(client, "Und du?", tools=True)
    work()
    assert row(other)["state"] == "completed" and "fallback" not in row(other)["engine_trace"]
    assert len(spare.runs()) == 1 and stand_in.runs()[-1]["model"] == "warte"


# A patience above the engine's longest own pause: only the time since the first failure reaches it.
@pytest.mark.parametrize("stand_in", ["15"], indirect=True)
@pytest.mark.parametrize("spared", [True, False], ids=["replacement", "without"])
@pytest.mark.parametrize("silence", [-1, -2], ids=["says-nothing", "stops-mid-answer"])
def test_a_main_model_that_falls_silent_ends_no_run(chat, monkeypatch, silence, spared):
    """A model server of one's own that hangs: the relay ends the silent request, and the run goes on with the
    replacement, or waits, instead of ending after ten minutes of nothing."""
    client, user, stand_in, spare = chat
    # Debug builds only: five minutes otherwise.
    monkeypatch.setenv("LUMEN_TEST_MODEL_SILENCE", "3")
    if not spared:
        save(user, None)
    started = time.monotonic()
    identity = begin(client, stand_in, (silence, [], None))
    assert time.monotonic() - started < 120
    assert stand_in.seen.count(silence) <= 4, stand_in.seen
    if not spared:
        task = row(identity)
        assert task["state"] == "queued" and task["engine_trace"]["provider"]["state"] == "waiting", (
            task["state"], task["error"], task["engine_trace"])
        return
    switched(identity, stand_in, "down")
    work()
    done_by(identity, spare)


def test_without_a_replacement_nothing_changes(chat):
    client, user, stand_in, spare = chat
    save(user, None)
    identity = begin(client, stand_in, NAMED)
    task = row(identity)
    assert task["state"] == "queued" and task["engine_trace"]["provider"]["state"] == "waiting", task["engine_trace"]
    assert "fallback" not in task["engine_trace"] and not spare.requests and 3500 < seconds_left(identity) <= 3600


def test_a_run_with_a_model_of_its_own_keeps_it(chat):
    client, user, stand_in, spare = chat
    stand_in.refuse = UNNAMED
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    with connection() as db:
        db.execute("UPDATE tasks SET model='warte/warte' WHERE id=%s", (identity,))
    work()
    task = row(identity)
    assert task["state"] == "queued" and task["engine_trace"]["provider"]["state"] == "waiting", task["engine_trace"]
    assert not spare.requests


def test_both_refuse_and_the_run_waits_as_before_main_model_first(chat):
    client, user, stand_in, spare = chat
    spare.refuse, spare.after = DOWN, 0
    identity = begin(client, stand_in, UNNAMED)
    since = None
    for attempt, pause in ((1, 60), (2, 120), (3, 240)):
        if attempt > 1:
            due(identity)
            asked = len(stand_in.seen)
            work()
            # The main model is asked first, once, and then the replacement takes over again.
            assert stand_in.seen[asked:] == [429], stand_in.seen
        switched(identity, stand_in, "limit")
        work()
        task = row(identity)
        assert task["state"] == "queued" and task["engine_trace"]["provider"]["state"] == "waiting", task["engine_trace"]
        assert task["engine_trace"]["fallback"]["active"] is False and "stood_in" not in task["engine_trace"]
        waited = task["engine_trace"]["waited"]
        assert waited["attempt"] == attempt and pause - 30 < seconds_left(identity) <= pause, waited
        since = since or waited["since"]
        assert waited["since"] == since, "the seven days run on"
    stand_in.refuse = None
    due(identity)
    before = len(spare.seen)
    work()
    done_by(identity, stand_in)
    assert len(spare.seen) == before


def test_the_wait_the_main_provider_named_holds(chat):
    client, user, stand_in, spare = chat
    spare.refuse, spare.after = DOWN, 0
    identity = begin(client, stand_in, NAMED)
    switched(identity, stand_in, "limit")
    work()
    assert 3500 < seconds_left(identity) <= 3600, trace(identity)


@pytest.mark.parametrize("failure", [BROKEN, TOO_LONG], ids=["key", "context"])
def test_a_replacement_that_cannot_leaves_the_run_as_without_one(chat, failure):
    client, user, stand_in, spare = chat
    spare.refuse, spare.after = failure, 0
    identity = begin(client, stand_in, UNNAMED)
    work()
    task = row(identity)
    assert task["state"] == "queued" and task["engine_trace"]["provider"]["state"] == "waiting", (
        task["state"], task["error"], task["engine_trace"], spare.seen)
    assert task["engine_trace"]["fallback"]["failed"] is True and task["engine_trace"]["fallback"]["active"] is False
    assert "stood_in" not in task["engine_trace"]
    # Not tried again in this run.
    asked = len(spare.requests)
    due(identity)
    work()
    assert row(identity)["state"] == "queued" and len(spare.requests) == asked
    stand_in.refuse = None
    due(identity)
    work()
    done_by(identity, stand_in)


@pytest.mark.parametrize("second", [EMPTY, BROKEN], ids=["empty-too", "cannot"])
def test_an_empty_balance_with_no_replacement_that_can_ends_as_before(chat, second):
    client, user, stand_in, spare = chat
    spare.refuse, spare.after = second, 0
    identity = begin(client, stand_in, EMPTY)
    work()
    task = row(identity)
    assert task["state"] == "failed" and task["error"] == QUOTA, (task["state"], task["error"], task["engine_trace"])
    assert task["engine_trace"]["fallback"]["failed"] is True and notes() == sorted(NOTES)


def ask(client, prompt, **fields):
    identity = submit(client, prompt, tools=True, **fields)
    work()
    work()
    return identity


@pytest.mark.parametrize("spared", [False, True], ids=["without-replacement", "replacement-too-small"])
def test_a_text_a_turn_only_waits_with_does_not_stop_the_conversation(chat, spared):
    """A limit for tokens per minute, or a replacement too small for the whole words, ends no turn: it waits until she
    stops it. The next message quotes the long first order cut and is answered."""
    client, user, stand_in, spare = chat
    mark = "MITTE-DES-ERSTEN-AUFTRAGS"
    if not spared:
        save(user, None)
    stand_in.script = spare.script = lambda value: None
    first = ask(client, "x " * 1000 + mark + " y" * 1000)
    assert row(first)["state"] == "completed", row(first)["error"]
    stand_in.refuse, stand_in.after, stand_in.only = UNNAMED, 0, None if spared else mark
    spare.refuse, spare.after, spare.only = TOO_LONG, 0, mark
    second = ask(client, "Und jetzt?", parent_id=first)
    assert row(second)["state"] == "queued" and row(second)["engine_trace"]["provider"]["state"] == "waiting", (
        row(second)["state"], row(second)["error"], row(second)["engine_trace"])
    assert client.post(f"/api/tasks/{second}/cancel", json={}).status_code == 200
    third = ask(client, "Und nun?", parent_id=second)
    assert row(third)["state"] == "completed", (row(third)["state"], row(third)["error"], row(third)["engine_trace"])
    answering = spare if spared else stand_in
    assert mark not in str(answering.runs()[-1]["messages"])


def test_a_text_too_long_for_the_replacement_does_not_stop_the_conversation(chat):
    """Her main balance is empty and the replacement's model is small: the turn that quotes the long first order whole
    fails, the next one quotes it cut and the replacement answers."""
    client, user, stand_in, spare = chat
    mark = "MITTE-DES-ERSTEN-AUFTRAGS"
    stand_in.script = spare.script = lambda value: None

    first = ask(client, "x " * 1000 + mark + " y" * 1000)
    assert row(first)["state"] == "completed", row(first)["error"]
    stand_in.refuse, stand_in.after = EMPTY, 0
    spare.refuse, spare.after, spare.only = TOO_LONG, 0, mark
    second = ask(client, "Und jetzt?", parent_id=first)
    assert row(second)["state"] == "failed" and row(second)["error"] == QUOTA, (row(second)["state"], row(second)["error"])
    assert mark in str(spare.runs()[-1]["messages"])
    asked = len(spare.runs())
    third = ask(client, "Und nun?", parent_id=second)
    assert row(third)["state"] == "completed", (row(third)["state"], row(third)["error"], row(third)["engine_trace"])
    assert spare.runs()[asked:] and mark not in str(spare.runs()[asked:])


def test_stopping_after_the_switch_asks_the_replacement_nothing(chat):
    client, user, stand_in, spare = chat
    identity = begin(client, stand_in, UNNAMED)
    switched(identity, stand_in, "limit")
    assert client.post(f"/api/tasks/{identity}/cancel", json={}).status_code == 200
    work()
    assert row(identity)["state"] == "cancelled" and not spare.requests
    assert usage(identity) == {("warte", "warte"): (18, 10)}


def test_a_restart_in_the_middle_of_the_switch_changes_nothing(chat, rust_server):  # noqa: F811
    client, user, stand_in, spare = chat
    identity = begin(client, stand_in, UNNAMED)
    switched(identity, stand_in, "limit")
    rust_server.rust_restart()
    assert native_worker.step("recover") == {"recovered": []}
    native_worker.step("engines")
    work()
    done_by(identity, spare)


def test_a_replacement_of_another_kind_of_api_takes_over(chat):
    client, user, stand_in, spare = chat
    save(user, dict(provider="anthropic", api_key="synthetic-spare-key", base_url="", model="anthropic/claude-sonnet-5"))
    identity = begin(client, stand_in, DOWN)
    work()
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["state"], task["error"], task["engine_trace"])
    assert notes() == sorted(NOTES) and calls(identity) == [("lumen_notes_create", "completed")] * 2
    (path, sent), = [(path, value) for path, value in spare.typed if value.get("tools")]
    assert path.endswith("/messages") and sent["model"] == "claude-sonnet-5"
    said = json.dumps(sent["messages"], ensure_ascii=False)
    assert said.count('"tool_result"') == 2 and "Lege die zwei Notizen an" in said


def fallback(client, spare, **changed):
    return client.put("/api/provider/fallback", json={**ersatz(spare), "use_main": False, **changed})


def test_she_chooses_and_removes_her_replacement(chat):
    client, user, stand_in, spare = chat
    save(user, None)
    assert client.get("/api/provider").json()["fallback"]["configured"] is False
    response = fallback(client, spare)
    assert response.status_code == 200, response.text
    assert spare.requests, "checked with a short request of its own"
    shown = client.get("/api/provider").json()["fallback"]
    assert shown == {"provider": "ersatz", "base_url": f"{spare.origin}/v1", "model": "ersatz/zwei", "has_key": True,
                     "configured": True, "address_approved": True}, shown
    assert response.json() == shown
    # Saving the main model keeps it.
    response = client.post("/api/provider", json=dict(provider="warte", model="warte/drei", api_key="",
                                                      base_url=f"{stand_in.origin}/v1"))
    assert response.status_code == 200, response.text
    assert client.get("/api/provider").json()["fallback"]["model"] == "ersatz/zwei"
    # „Gesprächszugang übernehmen“: only the model is hers to name.
    response = client.put("/api/provider/fallback", json=dict(provider="", model="vier", api_key="", base_url="",
                                                              use_main=True))
    assert response.status_code == 200, response.text
    shown = client.get("/api/provider").json()["fallback"]
    assert (shown["provider"], shown["model"], shown["base_url"]) == ("warte", "warte/vier", f"{stand_in.origin}/v1")
    response = client.put("/api/provider/fallback", json=dict(model=""))
    assert response.status_code == 200, response.text
    assert client.get("/api/provider").json()["fallback"]["configured"] is False


def test_a_replacement_whose_address_is_not_allowed_any_more_does_not_look_set_up(chat):
    client, user, _stand_in, spare = chat
    assert client.get("/api/provider").json()["fallback"]["address_approved"] is True
    save(user, ersatz(spare, base_url="http://10.0.0.5:11434/v1"))
    now = client.get("/api/provider").json()
    assert (now["fallback"]["address_approved"], now["address_approved"]) == (False, True), now


def test_a_replacement_that_does_not_answer_is_not_saved(chat):
    client, user, stand_in, spare = chat
    spare.deny = BROKEN
    response = fallback(client, spare, model="ersatz/drei")
    assert response.status_code >= 400, response.text
    assert client.get("/api/provider").json()["fallback"]["model"] == "ersatz/zwei"


def test_choosing_a_replacement_lets_a_waiting_run_go_on(chat):
    client, user, stand_in, spare = chat
    save(user, None)
    identity = begin(client, stand_in, NAMED)
    assert row(identity)["state"] == "queued"
    assert fallback(client, spare).status_code == 200
    work()
    switched(identity, stand_in, "limit")
    work()
    done_by(identity, spare)


def test_a_replacement_removed_meanwhile_is_not_asked(chat):
    client, user, stand_in, spare = chat
    identity = begin(client, stand_in, UNNAMED)
    switched(identity, stand_in, "limit")
    assert client.put("/api/provider/fallback", json={"model": ""}).status_code == 200
    stand_in.refuse = None
    work()
    task = done_by(identity, stand_in)
    assert not spare.requests and "fallback" not in task["engine_trace"], task["engine_trace"]


def test_only_she_reads_the_note(chat):
    client, user, stand_in, spare = chat
    identity = begin(client, stand_in, UNNAMED)
    work()
    done_by(identity, spare)
    reader, person = account()
    shared = shared_project(user, person)["data_owner"]
    with connection() as db:
        db.execute("UPDATE tasks SET data_owner=%s WHERE id=%s", (shared, identity))
    # A member of the project reads the run itself, without the note; she still reads it with it.
    response = reader.get(f"/api/tasks/{identity}")
    assert response.status_code == 200, response.text
    assert response.json()["result"] == TEXT and "fallback" not in response.json()["engine_trace"], response.text
    assert "stood_in" not in response.json()["engine_trace"], response.text
    history = reader.get(f"/api/tasks/{identity}/history")
    assert history.status_code == 200 and not any(turn["engine_trace"] for turn in history.json()), history.text
    assert client.get(f"/api/tasks/{identity}").json()["engine_trace"]["fallback"]["model"] == "zwei"
    for mine in (client.get(f"/api/tasks/{identity}").json(), client.get(f"/api/tasks/{identity}/history").json()[-1]):
        assert mine["engine_trace"]["stood_in"]["model"] == "zwei", mine


@pytest.mark.parametrize("seconds", [3600, 8 * 86_400], ids=["an-hour", "eight-days"])
def test_the_replacements_own_wait_does_not_hold_the_main_model_back(chat, seconds):
    client, user, stand_in, spare = chat
    spare.refuse, spare.after = (429, [("Retry-After", str(seconds))], BUSY), 0
    identity = begin(client, stand_in, UNNAMED)
    switched(identity, stand_in, "limit")
    work()
    task = row(identity)
    assert task["state"] == "queued", (task["state"], task["error"], task["engine_trace"])
    assert 30 < seconds_left(identity) <= 60, task["engine_trace"]
    assert task["engine_trace"]["provider"]["quote"] is None, "the replacement's words are not the main provider's"


def test_the_same_model_with_another_key_is_a_replacement(chat):
    client, user, stand_in, spare = chat
    save(user, dict(provider="warte", api_key="synthetic-second-key", base_url=f"{stand_in.origin}/v1",
                    model="warte/warte"))
    identity = begin(client, stand_in, UNNAMED)
    task = row(identity)
    assert task["engine_trace"].get("fallback", {}).get("active") is True, task["engine_trace"]


def test_changing_the_replacement_drops_the_note_of_a_run_that_waits_for_her(chat):
    client, user, stand_in, spare = chat
    identity = begin(client, stand_in, UNNAMED)
    switched(identity, stand_in, "limit")
    with connection() as db:
        db.execute("UPDATE tasks SET state='waiting_approval' WHERE id=%s", (identity,))
    assert client.put("/api/provider/fallback", json={"model": ""}).status_code == 200
    task = row(identity)
    assert task["state"] == "waiting_approval" and "fallback" not in task["engine_trace"], task["engine_trace"]


@pytest.mark.parametrize("then", [DOWN, BROKEN], ids=["refuses", "cannot"])
def test_what_the_replacement_did_stays_said_after_the_run_goes_back_to_the_main_model(chat, then):
    client, user, stand_in, spare = chat
    # The main model does one step, the replacement the next, then it takes no request either.
    stand_in.after, spare.refuse, spare.after = 1, then, 2
    identity = begin(client, stand_in, UNNAMED)
    switched(identity, stand_in, "limit")
    work()
    stood_in = {"why": "limit", "model": "zwei", "from": "warte"}
    task = row(identity)
    assert task["state"] == "queued" and task["engine_trace"]["fallback"]["active"] is False, task["engine_trace"]
    assert task["engine_trace"]["stood_in"] == stood_in, task["engine_trace"]
    if then is DOWN:
        # Round two: it is asked again and refuses at once.
        due(identity)
        work()
        work()
        assert row(identity)["engine_trace"]["stood_in"] == stood_in, trace(identity)
    # Another choice of hers drops the note of which model works now, not what has happened.
    assert client.put("/api/provider/fallback", json={"model": ""}).status_code == 200
    stand_in.refuse = None
    work()
    task = done_by(identity, stand_in)
    assert "fallback" not in task["engine_trace"] and task["engine_trace"]["stood_in"] == stood_in, task["engine_trace"]
    for shown in (client.get(f"/api/tasks/{identity}").json(), client.get(f"/api/tasks/{identity}/history").json()[-1]):
        assert shown["engine_trace"]["stood_in"] == stood_in, shown


@pytest.mark.parametrize("refusal,why", [(NAMED, "limit"), (EMPTY, "quota")], ids=["429-named", "402"])
def test_a_refused_code_turn_is_finished_by_the_replacement(project_runtime, chat, refusal, why):  # noqa: F811
    client, user, stand_in, spare = chat
    coding = code_project(project_runtime, client, user, stand_in)
    spare.script = writes
    stand_in.refuse, stand_in.after = refusal, 1
    identity = coding.turn()
    work()
    task = row(identity)
    assert task["state"] == "queued", (task["state"], task["error"], task["engine_trace"], stand_in.seen)
    mark = task["engine_trace"]["fallback"]
    assert (mark["active"], mark["why"], mark["model"], mark["from"]) == (True, why, "zwei", "warte"), mark
    assert seconds_left(identity) <= 0 and not spare.requests and coding.file() == WRITTEN
    work()
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["error"], spare.seen, task["engine_trace"])
    assert coding.file() == WRITTEN and [run["model"] for run in spare.runs()] == ["zwei"]
    assert task["engine_trace"]["stood_in"] == {"why": why, "model": "zwei", "from": "warte"}, task["engine_trace"]
    # The replacement reads the history of the turn: the step her model took, with its result.
    assert [m["role"] for m in spare.runs()[0]["messages"]].count("tool") == 1, spare.runs()[0]["messages"]
    # The next turn asks her main model again, and the conversation is whole.
    stand_in.refuse = None
    other = coding.turn("Und du?")
    work()
    assert row(other)["state"] == "completed", row(other)["error"]
    assert len(spare.runs()) == 1 and stand_in.runs()[-1]["model"] == "warte"
    assert [words for role, words in coding.said() if role == "user"] == [ASKED, "Und du?"]
    assert [words for role, words in coding.said() if role == "assistant" and words] == [TEXT, TEXT]



def test_a_later_code_turn_takes_its_history_to_the_replacement(project_runtime, chat):  # noqa: F811
    client, user, stand_in, spare = chat
    coding = code_project(project_runtime, client, user, stand_in)
    spare.script = writes
    first = coding.turn()
    work()
    assert row(first)["state"] == "completed", row(first)["error"]
    stand_in.refuse, stand_in.after = NAMED, 0
    identity = coding.turn("Und jetzt?")
    work()
    work()
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["error"], spare.seen, task["engine_trace"])
    said = [str(m["content"]) for m in spare.runs()[0]["messages"] if m["role"] == "user"]
    assert any(ASKED in text for text in said) and any("Und jetzt?" in text for text in said), said
    assert [words for role, words in coding.said() if role == "user"] == [ASKED, "Und jetzt?"]
    assert [words for role, words in coding.said() if role == "assistant" and words] == [TEXT, TEXT]


@pytest.mark.parametrize("change", ["model", "provider"])
def test_a_code_conversation_goes_on_under_the_model_she_chooses_meanwhile(project_runtime, chat, change):  # noqa: F811
    """The saved history was written under another model: a later turn reads it all the same, whether she chose the
    model for this task or another provider in Settings."""
    client, user, stand_in, spare = chat
    coding = code_project(project_runtime, client, user, stand_in)
    first = coding.turn()
    work()
    assert row(first)["state"] == "completed", row(first)["error"]
    if change == "provider":
        service_keys.store_provider(user["id"], ersatz(spare))
    identity = coding.turn("Und jetzt?", **({"model": "warte/anders"} if change == "model" else {}))
    work()
    task = row(identity)
    answering = stand_in if change == "model" else spare
    assert task["state"] == "completed", (task["error"], answering.seen, task["engine_trace"])
    asked = answering.runs()[-1]
    assert asked["model"] == ("anders" if change == "model" else "zwei")
    said = [str(m["content"]) for m in asked["messages"] if m["role"] == "user"]
    assert any(ASKED in text for text in said) and any("Und jetzt?" in text for text in said), said
    assert any(m["role"] == "tool" for m in asked["messages"]), "the first turn's step went along"
    assert [words for role, words in coding.said() if role == "user"] == [ASKED, "Und jetzt?"]
