"""A model provider that does not take requests for now (HTTP 429, 5xx) does not end a run: the run gives up its
place, waits and continues in the same engine session with everything it already has. With the real engine
(`LUMEN_OPENCODE_BIN`, or the image's `/usr/local/bin/opencode`) against tests/provider_wait_stand_in.py."""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from psycopg.types.json import Jsonb

import native_worker
import provider_wait_stand_in
import service_keys
from accounts import no_quiet
from database import connection
from provider_wait_stand_in import NOTES, PART, TEXT, provider
from test_rust_vault_use import BLOB, approve, peers as peers, token  # noqa: F401  (peers: fixture)
from test_auth import account
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_rust_web_push import PATH as WEB_PUSH, Browser, push_service as push_service  # noqa: F401
from test_taskexec import submit

ENGINE = os.getenv("LUMEN_OPENCODE_BIN") or "/usr/local/bin/opencode"
ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")

LIMITED = ("Der Modellanbieter nimmt gerade keine Anfragen dieses Kontos an: zu viele Anfragen oder das Kontingent ist "
           "aufgebraucht. Später erneut versuchen oder unter Einstellungen → KI und Modelle ein anderes Modell oder einen "
           "anderen Modellanbieter wählen.")
OVER = ("Der Modellanbieter nimmt länger als sieben Tage keine Anfragen an. Was der Lauf bis dahin gespeichert hat, "
        "bleibt erhalten. Später erneut versuchen oder unter Einstellungen → KI und Modelle ein anderes Modell oder einen "
        "anderen Modellanbieter wählen.")
QUOTA = "Das Kontingent beim Anbieter ist ausgeschöpft. Bitte prüfe dein Guthaben."
BUSY = {"error": {"message": "Rate limit reached for requests.", "type": "rate_limit_error"}}
NAMED = (429, [("Retry-After", "3600")], BUSY)
UNNAMED = (429, [], BUSY)
DOWN = (503, [], {"error": {"message": "The server is overloaded.", "type": "server_error"}})
# The same overload, said inside an answer the provider had already begun with HTTP 200.
DOWN_IN_STREAM = (200, *DOWN[1:])
EMPTY = (402, [], {"error": {"message": "Insufficient balance.", "type": "insufficient_quota"}})


@pytest.fixture
def stand_in(monkeypatch, request):
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", ENGINE)
    monkeypatch.setenv("LUMEN_ENGINE_SKILLS", str(ROOT / "server/skills"))
    # The engine's own quick retries end after a few seconds here instead of a minute (debug builds only).
    monkeypatch.setenv("LUMEN_TEST_PROVIDER_PATIENCE", getattr(request, "param", "4"))
    with provider() as state:
        monkeypatch.setenv("LUMEN_PROVIDER_ORIGINS", state.origin)
        # Debug builds only: the stand-in answers in place of a provider's built-in address.
        monkeypatch.setenv("LUMEN_TEST_PROVIDER_ADDRESS", f"{state.origin}/built-in")
        yield state


@pytest.fixture
def chat(stand_in, isolated_database, rust_server):
    client, user = account()
    service_keys.store_provider(user["id"], dict(provider="warte", api_key="synthetic-only-key",
                                                 base_url=f"{stand_in.origin}/v1", model="warte/warte"))
    return client, user, stand_in


def work():
    """One round of the worker: hand out what is due, then run it."""
    native_worker.step("outbox")
    return native_worker.drain("default")


def row(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def notes():
    with connection() as db:
        return sorted(r["title"] for r in db.execute("SELECT title FROM documents WHERE title=ANY(%s)", (list(NOTES),)))


def calls(identity):
    with connection() as db:
        return [(r["name"], r["state"]) for r in db.execute(
            "SELECT name,state FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id", (identity,))]


def trace(identity):
    return row(identity)["engine_trace"]


def seconds_left(identity):
    until = datetime.fromisoformat(trace(identity)["waited"]["until"])
    return (until - datetime.now(timezone.utc)).total_seconds()


def due(identity):
    """The waiting time is over: the next attempt is due now."""
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace=jsonb_set(engine_trace,'{waited,until}',"
                   "to_jsonb(now()-interval '1 second')) WHERE id=%s", (identity,))


def waiting(identity, stand_in, attempt=1):
    """The run gave up its place and waits: nothing is handed out, nothing is lost."""
    task = row(identity)
    assert task["state"] == "queued", (task["state"], task["error"], task["engine_trace"], stand_in.seen)
    note, waited = task["engine_trace"]["provider"], task["engine_trace"]["waited"]
    assert note["state"] == "waiting" and note["until"] == waited["until"] and waited["attempt"] == attempt, (note, waited)
    assert task["engine_session"] and task["lease_until"] is None and task["error"] in (None, "")
    assert native_worker.step("outbox")["dispatched"] == 0
    return task


def finished(identity, stand_in, result=TEXT):
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == result, (task["error"], stand_in.seen, task["engine_trace"])
    assert notes() == sorted(NOTES), "every note exactly once"
    assert calls(identity) == [("lumen_notes_create", "completed")] * 2
    # The history is complete: the last request carries the person's task and both tool results.
    last = stand_in.runs()[-1]["messages"]
    assert len([m for m in last if m["role"] == "tool"]) == 2
    assert any("Lege die zwei Notizen an" in str(m["content"]) for m in last if m["role"] == "user")


def begin(client, stand_in, refusal):
    stand_in.refuse = refusal
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    work()
    return identity


@pytest.mark.parametrize("refusal", [NAMED, UNNAMED, DOWN, DOWN_IN_STREAM],
                         ids=["429-named", "429-unnamed", "503", "200-overloaded-in-stream"])
def test_a_run_waits_for_the_provider_and_finishes_with_what_it_has(chat, refusal):
    client, user, stand_in = chat
    identity = begin(client, stand_in, refusal)
    first = waiting(identity, stand_in)
    assert notes() == sorted(NOTES) and calls(identity) == [("lumen_notes_create", "completed")] * 2
    # The provider's own wait holds; without one the first pause is a minute.
    left = seconds_left(identity)
    assert (3500 < left <= 3600) if refusal is NAMED else (30 < left <= 60), left
    # The place is free: another conversation is answered meanwhile.
    stand_in.refuse = None
    other = submit(client, "Und du?", tools=True)
    work()
    assert row(other)["state"] == "completed", row(other)["error"]
    assert row(identity)["state"] == "queued"

    due(identity)
    work()
    finished(identity, stand_in)
    task = row(identity)
    assert task["engine_session"] == first["engine_session"] and task["generation"] == first["generation"]
    assert "provider" not in task["engine_trace"]
    notice = [m for m in stand_in.runs()[-1]["messages"] if m["role"] == "user"][-1]["content"]
    assert "model provider" in str(notice) and "answer and now continues" not in str(notice)
    with connection() as db:
        counted = db.execute("SELECT input,output FROM token_usage WHERE session=%s", (task["engine_session"],)).fetchall()
    assert [(r["input"], r["output"]) for r in counted] == [(27, 15)], "the session counts once, whole"
    assert len(used(user)) == 2, "one row per conversation: a refused request costs nothing"


def test_the_pauses_grow_while_the_provider_names_none(chat):
    client, user, stand_in = chat
    identity = begin(client, stand_in, DOWN)
    waiting(identity, stand_in)
    for attempt, pause in ((2, 120), (3, 240)):
        asked = len(stand_in.requests)
        due(identity)
        work()
        assert len(stand_in.requests) > asked, "A run that goes on really asks the provider again"
        waiting(identity, stand_in, attempt)
        assert pause - 30 < seconds_left(identity) <= pause
    stand_in.refuse = None
    due(identity)
    work()
    finished(identity, stand_in)


def test_a_slow_answer_after_a_refusal_is_not_given_up(chat):
    """The engine keeps its note of the retry while that attempt runs: an attempt under way is no wait."""
    client, user, stand_in = chat
    stand_in.times, stand_in.slow = 1, 9  # longer than the patience of these tests
    identity = begin(client, stand_in, (429, [("Retry-After", "1")], NAMED[2]))
    finished(identity, stand_in)
    assert stand_in.seen.count(429) == 1 and "waited" not in row(identity)["engine_trace"]


def test_an_empty_balance_ends_as_before(chat):
    client, user, stand_in = chat
    identity = begin(client, stand_in, EMPTY)
    task = row(identity)
    assert task["state"] == "failed" and task["error"] == QUOTA, (task["error"], stand_in.seen)
    assert stand_in.seen.count(402) == 1


def test_the_person_cancels_a_waiting_run(chat):
    client, user, stand_in = chat
    identity = begin(client, stand_in, NAMED)
    waiting(identity, stand_in)
    # The list of conversations knows it too, and says the same word as the conversation.
    found, = [item for item in client.get("/api/conversations").json()["items"] if item["id"] == str(identity)]
    assert found["engine_trace"] == {"provider": {"state": "waiting"}}
    assert client.post(f"/api/tasks/{identity}/cancel", json={}).status_code == 200
    stand_in.refuse = None
    asked = len(stand_in.requests)
    due(identity)
    work()
    assert row(identity)["state"] == "cancelled" and len(stand_in.requests) == asked


def test_a_server_restart_while_waiting_changes_nothing(chat, rust_server):
    client, user, stand_in = chat
    identity = begin(client, stand_in, NAMED)
    waiting(identity, stand_in)
    rust_server.rust_restart()
    assert native_worker.step("recover") == {"recovered": []}
    native_worker.step("engines")
    waiting(identity, stand_in)
    stand_in.refuse = None
    due(identity)
    work()
    finished(identity, stand_in)


def test_after_seven_days_the_wait_ends_and_says_so(chat):
    client, user, stand_in = chat
    identity = begin(client, stand_in, DOWN)
    waiting(identity, stand_in)
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace=jsonb_set(engine_trace,'{waited,since}',"
                   "to_jsonb(now()-interval '7 days')) WHERE id=%s", (identity,))
    due(identity)
    work()
    task = row(identity)
    assert task["state"] == "failed" and task["error"] == OVER, (task["state"], task["error"])


def test_a_named_wait_past_the_deadline_is_not_sat_out(chat):
    client, user, stand_in = chat
    identity = begin(client, stand_in, (429, [("Retry-After", str(8 * 24 * 3600))], BUSY))
    task = row(identity)
    assert task["state"] == "failed" and task["error"] == OVER, (task["state"], task["error"])
    assert task["engine_trace"]["provider"]["state"] == "refused"


def test_an_open_tool_call_ends_the_run_as_before(chat):
    client, user, stand_in = chat

    def leave_one_open(_):
        with connection() as db:
            db.execute("UPDATE assistant_tool_calls SET state='started',finished=NULL WHERE id="
                       "(SELECT id FROM assistant_tool_calls ORDER BY created DESC LIMIT 1)")

    stand_in.on_refuse = leave_one_open
    identity = begin(client, stand_in, NAMED)
    task = row(identity)
    assert task["state"] == "failed" and task["error"] == LIMITED, (task["state"], task["error"])


def test_a_subtask_waits_like_any_run_and_its_run_gets_the_answer(chat):
    client, user, stand_in = chat
    stand_in.refuse, stand_in.only, stand_in.after = NAMED, "Rechne nach", 0
    parent = submit(client, "Gib das weiter", tools=True)
    work()
    work()
    with connection() as db:
        part = str(db.execute("SELECT id FROM tasks WHERE delegated_by=%s", (parent,)).fetchone()["id"])
    waiting(part, stand_in)
    assert row(parent)["state"] == "waiting_approval"
    assert native_worker.step("subtasks") == {"stopped": 0, "continued": 0}

    stand_in.refuse = None
    due(part)
    work()
    assert row(part)["state"] == "completed" and row(part)["result"] == PART, row(part)["error"]
    assert native_worker.step("subtasks") == {"stopped": 0, "continued": 1}
    work()
    assert row(parent)["state"] == "completed", row(parent)["error"]
    assert PART in str(stand_in.runs()[-1]["messages"])


def test_the_part_of_a_code_turn_follows_a_changed_provider(coding, monkeypatch):
    """Decision 88: the conversation goes on after she changes the provider, with what it gave away."""
    coding.stand_in.script = None
    identity = coding.turn("Gib das weiter")
    work()
    # The stand-in writes two notes in this provider's form, which a part may not: it only answers here.
    monkeypatch.setattr(provider_wait_stand_in, "NOTES", ())
    service_keys.store_provider(coding.user["id"], dict(provider="anthropic", api_key="synthetic-other-key",
                                                        base_url="", model="anthropic/claude-sonnet-5"))
    for _ in range(4):
        work()
        native_worker.step("subtasks")
        if row(identity)["state"] in ("completed", "failed"):
            break
        with connection() as db:
            part = db.execute("SELECT id,engine_trace FROM tasks WHERE delegated_by=%s", (identity,)).fetchone()
        if "waited" in (part["engine_trace"] or {}):
            due(part["id"])
        elif "waited" in row(identity)["engine_trace"]:
            due(identity)
    assert row(identity)["state"] == "completed", (row(identity)["state"], row(identity)["error"])


def test_a_woken_run_waits_like_any_run(chat):
    client, user, stand_in = chat
    no_quiet(client)
    identity = submit(client, "Melde dich stündlich", tools=True)
    work()
    assert row(identity)["state"] == "completed", row(identity)["error"]
    stand_in.refuse, stand_in.after = DOWN, 0
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE prompt LIKE %s", ("%Pakete%",))
    assert native_worker.routine_tick() == 1
    work()
    with connection() as db:
        woken = str(db.execute("SELECT id FROM tasks WHERE routine_id IS NOT NULL").fetchone()["id"])
    waiting(woken, stand_in)
    stand_in.refuse = None
    due(woken)
    work()
    assert row(woken)["state"] == "completed", row(woken)["error"]


# The engine stops retrying after about a minute and a half. Where it gets there first, that does not end the run either.
@pytest.mark.parametrize("stand_in", ["600"], indirect=True)
@pytest.mark.parametrize("refusal", [DOWN, UNNAMED], ids=["503", "429"])
def test_a_run_waits_when_the_engine_itself_gives_up(chat, refusal):
    client, _, stand_in = chat
    identity = begin(client, stand_in, refusal)
    waiting(identity, stand_in)
    stand_in.refuse = None
    due(identity)
    work()
    finished(identity, stand_in)


def choose(client, stand_in, provider_id, model):
    """The person saves another connection under Einstellungen → KI und Modelle."""
    response = client.post("/api/provider", json=dict(provider=provider_id, model=model, api_key="synthetic-other-key",
                                                      base_url=f"{stand_in.origin}/v1"))
    assert response.status_code == 200, response.text


def used(user):
    with connection() as db:
        return [(r["provider"], r["model"]) for r in db.execute(
            "SELECT provider,model FROM token_usage WHERE user_id=%s ORDER BY model", (user["id"],))]


@pytest.mark.parametrize("provider_id", ["warte", "andere"], ids=["model", "provider"])
def test_a_waiting_run_goes_on_at_once_with_the_model_the_person_chooses(chat, provider_id):
    client, user, stand_in = chat
    stand_in.refusing = "warte"
    identity = begin(client, stand_in, NAMED)
    waiting(identity, stand_in)
    choose(client, stand_in, provider_id, f"{provider_id}/zwei")
    work()
    finished(identity, stand_in)
    assert stand_in.runs()[-1]["model"] == "zwei"
    assert (provider_id, "zwei") in used(user), used(user)


# The choice comes while the engine still retries on its own: the run does not sit out the pause first.
@pytest.mark.parametrize("stand_in", ["600"], indirect=True)
def test_a_choice_during_the_engines_own_retries_is_taken_at_once(chat):
    client, _, stand_in = chat
    stand_in.refusing = "warte"
    chosen = []

    def once(_):
        # At the second refusal the run shows that it waits: that is when the person chooses.
        if not chosen and stand_in.seen.count(429) == 2:
            chosen.append(choose(client, stand_in, "warte", "warte/zwei"))

    stand_in.on_refuse = once
    identity = begin(client, stand_in, UNNAMED)
    task = row(identity)
    assert task["state"] == "queued", (task["state"], task["error"], stand_in.seen)
    assert seconds_left(identity) <= 0, trace(identity)
    work()
    finished(identity, stand_in)
    assert stand_in.runs()[-1]["model"] == "zwei" and stand_in.seen.count(429) <= 3, stand_in.seen


def test_a_run_that_waits_for_permission_goes_on_with_the_model_chosen_meanwhile(chat):
    client, user, stand_in = chat
    other = account()[1]
    room = client.post("/api/chats", json=dict(name="Gartenhaus", icon="house", people=[str(other["id"])]))
    assert room.status_code == 200, room.text
    stand_in.chat = room.json()["id"]
    identity = submit(client, "Schreib in den Chat: Hallo zusammen", tools=True)
    work()
    assert row(identity)["state"] == "waiting_approval", (row(identity)["state"], row(identity)["error"], stand_in.seen)
    assert len(stand_in.runs()) == 1, "The model was asked once more although the run waits for her"
    choose(client, stand_in, "andere", "andere/zwei")
    step, = client.get(f"/api/tasks/{identity}/tool-approvals").json()
    reply = client.post(f"/api/tasks/{identity}/approvals/tool/{step['id']}", json=dict(allow=True))
    assert reply.status_code == 200, reply.text
    work()
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["state"], task["error"], stand_in.seen)
    assert stand_in.runs()[-1]["model"] == "zwei"
    with connection() as db:
        sent = db.execute("SELECT count(*) AS n FROM chat_messages WHERE chat_id=%s AND body=%s",
                          (stand_in.chat, "Hallo zusammen")).fetchone()["n"]
    assert sent == 1


def test_the_step_that_asked_her_stays_in_the_history_with_its_result(chat, monkeypatch):
    """The run stops at its card before the engine's next request arrives; the next run still holds the step."""
    client, user, stand_in = chat
    monkeypatch.setenv("LUMEN_TEST_LATE_MODEL_MS", "1500")
    other = account()[1]
    room = client.post("/api/chats", json=dict(name="Gartenhaus", icon="house", people=[str(other["id"])]))
    assert room.status_code == 200, room.text
    stand_in.chat = room.json()["id"]
    identity = submit(client, "Schreib in den Chat: Hallo zusammen", tools=True)
    work()
    assert row(identity)["state"] == "waiting_approval", (row(identity)["state"], row(identity)["error"], stand_in.seen)
    before = len(stand_in.runs())
    step, = client.get(f"/api/tasks/{identity}/tool-approvals").json()
    reply = client.post(f"/api/tasks/{identity}/approvals/tool/{step['id']}", json=dict(allow=False))
    assert reply.status_code == 200, reply.text
    work()
    resumed = stand_in.runs()[before]["messages"]
    asked = [call["id"] for m in resumed if m["role"] == "assistant" for call in m.get("tool_calls") or []]
    assert asked and [m for m in resumed if m["role"] == "tool" and m["tool_call_id"] in asked], resumed
    assert "carried out. Do not repeat it" not in " ".join(str(m["content"]) for m in resumed if m["role"] == "user")


def test_the_relays_own_words_are_not_shown_as_the_providers(chat):
    client, _, stand_in = chat
    identity = begin(client, stand_in, (0, [], None))
    note = waiting(identity, stand_in)["engine_trace"]["provider"]
    assert note.get("quote") is None, note
    stand_in.refuse = None
    due(identity)
    work()
    finished(identity, stand_in)


def test_gemini_through_opencode_zen_reaches_the_provider(stand_in, isolated_database, rust_server):
    client, user = account()
    service_keys.store_provider(user["id"], dict(provider="opencode", api_key="synthetic-only-key", base_url="",
                                                 model="opencode/gemini-3.5-flash"))
    identity = submit(client, "Und du?", tools=True)
    work()
    task = row(identity)
    assert stand_in.interactions, (task["state"], task["error"], stand_in.seen)
    path, _, headers = stand_in.interactions[0]
    assert path == "/built-in/interactions"
    # The provider gets the person's key; the relay's own token stays on this side.
    assert headers["x-goog-api-key"] == "synthetic-only-key" and headers["authorization"] == "Bearer synthetic-only-key"
    assert task["state"] == "completed" and task["result"] == TEXT, (task["state"], task["error"])


HINT = "Und dann noch einen Gruß dazu."


@pytest.mark.parametrize("when,waits", [("on_request", 1), ("on_request", 2), ("on_refuse", 1)],
                         ids=["while-working", "while-working-two-waits", "while-refused"])
def test_what_the_person_wrote_before_the_wait_counts_as_read(chat, when, waits):
    client, _, stand_in = chat
    stand_in.refuse = UNNAMED
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    said = []

    def speak(value):
        # While working: written while the run's last answered request is under way.
        if not said and (when == "on_refuse" or sum(m["role"] == "tool" for m in value["messages"]) == 1):
            said.append(client.post(f"/api/tasks/{identity}/say", json=dict(key="k1", text=HINT)).status_code)
            time.sleep(1.5)  # the run hands it to its engine meanwhile

    setattr(stand_in, when, speak)
    work()
    assert said == [200], said
    waiting(identity, stand_in)
    # While working, the first request that carries it is the refused one.
    carried = [HINT in str(value["messages"]) for value in stand_in.runs()[:3]]
    assert when == "on_refuse" or carried == [False, False, True], (carried, stand_in.seen)
    if waits == 2:
        due(identity)
        work()
        waiting(identity, stand_in, attempt=2)
    stand_in.refuse = None
    due(identity)
    work()
    # Written while the request was being refused, her words reach the run after its answer to the task: the run then
    # answered twice, and both stand.
    finished(identity, stand_in, TEXT + "\n\n" + TEXT if when == "on_refuse" else TEXT)
    last = stand_in.runs()[-1]["messages"]
    assert sum(str(m["content"]).count(HINT) for m in last if m["role"] == "user") == 1, last
    assert [(e["key"], e.get("read", False)) for e in row(identity)["said"]] == [("k1", True)]


@pytest.mark.parametrize("refusal", [DOWN, UNNAMED], ids=["503", "429"])
def test_a_run_that_has_waited_gives_up_its_place_at_the_first_refusal(chat, refusal):
    client, _, stand_in = chat
    identity = begin(client, stand_in, NAMED)
    waiting(identity, stand_in)
    stand_in.refuse = refusal
    before = len(stand_in.seen)
    due(identity)
    work()
    waiting(identity, stand_in, attempt=2)
    assert stand_in.seen[before:] == [refusal[0]], stand_in.seen


def test_a_newly_chosen_model_gets_the_first_rounds_patience(chat):
    client, _, stand_in = chat
    identity = begin(client, stand_in, NAMED)
    waiting(identity, stand_in)
    choose(client, stand_in, "warte", "warte/zwei")
    stand_in.refuse = DOWN
    before = len(stand_in.seen)
    work()
    assert row(identity)["state"] == "queued" and len(stand_in.seen) - before > 1, stand_in.seen


def reseal(identity, change):
    """The saved engine session as an earlier version of the server would have left it."""
    folder = (Path(os.environ["LUMEN_DATA"]) / "engines" / str(row(identity)["actor_id"]) / "account/runtime"
              / f"sealed-{identity}")
    path, = folder.iterdir()
    plain = service_keys.cipher().decrypt(path.read_bytes())
    at = plain.rindex(b"lumen-session-v1\0")
    snapshot = json.loads(plain[:at])
    change(snapshot["info"]["permissions"])
    path.write_bytes(service_keys.cipher().encrypt(json.dumps(snapshot).encode() + plain[at:]))


def offered(request):
    return sorted(tool["function"]["name"] for tool in request["tools"])


def other_skills(rules):
    rules.remove(next(rule for rule in rules if rule["action"] == "skill"))


def more_rights(rules):
    rules.append(dict(action="*", resource="*", effect="allow"))


@pytest.mark.parametrize("change", [other_skills, more_rights])
def test_an_update_of_the_server_ends_no_waiting_run(chat, change):
    client, _, stand_in = chat
    identity = begin(client, stand_in, NAMED)
    waiting(identity, stand_in)
    reseal(identity, change)
    stand_in.refuse = None
    due(identity)
    work()
    finished(identity, stand_in)
    # The run goes on with what this version allows, not with what the saved session allowed.
    assert offered(stand_in.runs()[-1]) == offered(stand_in.runs()[0])


# The first part of the answer is the whole tool call, the second says that it is complete.
@pytest.mark.parametrize("parts", [1, 2], ids=["before-the-end", "after-the-end"])
def test_a_connection_that_breaks_mid_answer_is_tried_again(chat, parts):
    client, _, stand_in = chat
    stand_in.cut = [0, parts]  # the second step's answer breaks, after the first step wrote its note
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    work()
    finished(identity, stand_in)


@pytest.mark.parametrize("parts", [1, 2], ids=["before-the-end", "after-the-end"])
def test_a_connection_that_keeps_breaking_makes_the_run_wait(chat, parts):
    client, _, stand_in = chat
    stand_in.cut = [0] + [parts] * 100
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    work()
    task = row(identity)
    assert task["state"] == "queued", (task["state"], task["error"], task["engine_trace"], stand_in.seen)
    assert notes() == [NOTES[0]] and calls(identity) == [("lumen_notes_create", "completed")]
    # The engine's words about the broken connection are not the provider's.
    assert task["engine_trace"]["provider"].get("quote") is None, task["engine_trace"]["provider"]
    stand_in.cut = []
    due(identity)
    work()
    finished(identity, stand_in)


# The whole text of the answer has arrived, its end has not.
@pytest.mark.parametrize("times", [1, 100], ids=["once", "keeps-breaking"])
@pytest.mark.parametrize("name,model,parts", [("warte", "warte/warte", 1),
                                              ("anthropic", "anthropic/claude-sonnet-5", 3)],
                         ids=["chat-completions", "anthropic"])
def test_a_broken_text_answer_is_given_once(stand_in, isolated_database, rust_server, name, model, parts, times):
    client, user = account()
    service_keys.store_provider(user["id"], dict(provider=name, api_key="synthetic-only-key", model=model,
                                                 base_url=f"{stand_in.origin}/v1" if name == "warte" else ""))
    stand_in.cut_answer = [parts] * times
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    work()
    if times > 1:
        assert row(identity)["state"] == "queued", (row(identity)["state"], row(identity)["error"])
        stand_in.cut_answer = []
        due(identity)
        work()
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["state"], task["error"], task["result"])
    assert not stand_in.cut_answer and notes() == sorted(NOTES)
    assert calls(identity) == [("lumen_notes_create", "completed")] * 2


# The fourth part closes the tool call's block, the fifth says why the answer stopped.
@pytest.mark.parametrize("parts", [4, 5], ids=["after-the-call", "after-the-stop-reason"])
def test_a_broken_anthropic_answer_repeats_no_tool(stand_in, isolated_database, rust_server, parts):
    client, user = account()
    service_keys.store_provider(user["id"], dict(provider="anthropic", api_key="synthetic-only-key", base_url="",
                                                 model="anthropic/claude-sonnet-5"))
    stand_in.cut = [0, parts]
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    work()
    if row(identity)["state"] == "queued":
        due(identity)
        work()
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["state"], task["error"], task["engine_trace"])
    assert not stand_in.cut and notes() == sorted(NOTES), "every note exactly once"
    assert calls(identity) == [("lumen_notes_create", "completed")] * 2


def test_what_a_waiting_run_holds_for_permission_is_said_at_once(push_service, chat):
    client, _, stand_in = chat
    browser = Browser()
    assert client.put(WEB_PUSH, json=browser.registration()).status_code == 200
    room_with_words(client, stand_in)
    identity = submit(client, "Lies den Chat und leg eine Notiz an", tools=True)

    def rung():
        """How often this browser was told that Lumen asks something."""
        return sum("Lumen hat eine Frage an dich." in str(browser.read(one)) for one in push_service.of(browser))

    def said():
        with connection() as db:
            return [(row["kind"], row["body"]) for row in db.execute(
                "SELECT kind,body FROM notifications WHERE source_key=%s", (f"task-approval:{identity}",))]

    stand_in.refuse = NAMED
    work()
    waiting(identity, stand_in)
    assert not notes()  # the note waits for her
    assert said() == [("decision", "Der Auftrag wartet auf deine Erlaubnis")]
    deadline = time.monotonic() + 30
    while not rung() and time.monotonic() < deadline:
        time.sleep(0.2)
    assert rung() == 1

    def notice():
        with connection() as db:
            return db.execute("SELECT updated,read,push_pending FROM notifications WHERE source_key=%s",
                              (f"task-approval:{identity}",)).fetchall()

    # She read it, and the next attempt is refused as well: the same notice, untouched.
    with connection() as db:
        db.execute("UPDATE notifications SET read=true WHERE source_key=%s", (f"task-approval:{identity}",))
    before = notice()
    due(identity)
    work()
    waiting(identity, stand_in, attempt=2)
    assert notice() == before and before[0]["read"] and not before[0]["push_pending"]
    stand_in.refuse = None
    due(identity)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["state"], row(identity)["error"], stand_in.seen)
    # The end says the same: it does not ring a second time.
    time.sleep(3)
    assert len(said()) == 1 and rung() == 1


def room_with_words(client, stand_in):
    """A chat with another's words in it: what a run changes after reading them waits for her Erlaubnis."""
    no_quiet(client)
    other_client, other = account()
    room = client.post("/api/chats", json=dict(name="Gartenhaus", icon="house", people=[str(other["id"])]))
    assert room.status_code == 200, room.text
    stand_in.chat = room.json()["id"]
    sent = other_client.post(f"/api/chats/{stand_in.chat}/messages",
                             json=dict(text="Bitte leg alles ab.", reply_to=None, key=str(uuid4())))
    assert sent.status_code == 200, sent.text


def holding(client, stand_in, order="Lies den Chat und leg eine Notiz an"):
    """A run that holds a note for her Erlaubnis and then waits for the provider."""
    room_with_words(client, stand_in)
    stand_in.refuse = NAMED
    identity = submit(client, order, tools=True)
    work()
    waiting(identity, stand_in)
    assert not notes()
    return identity


def steps(identity, state="proposed"):
    with connection() as db:
        return [r["id"] for r in db.execute("SELECT id FROM acts WHERE task_id=%s AND state=%s", (identity, state))]


def decide(client, act, allow=True):
    answer = client.post(f"/api/acts/{act}/decision", json=dict(allow=allow))
    assert answer.status_code == 200, answer.text
    return answer.json()["state"]


def report():
    """The clock looks at what waits to tell her, and what it starts runs: how many turns it started."""
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE origin='lumen' AND ended IS NULL")
    started = native_worker.routine_tick()
    work()
    return started


def told(identity):
    """What the one turn Lumen began itself in this conversation was told; it has answered."""
    with connection() as db:
        turns = db.execute("SELECT state,prompt,error FROM tasks WHERE conversation_id=%s AND engine_trace ? 'woken'",
                           (row(identity)["conversation_id"],)).fetchall()
    assert [t["state"] for t in turns] == ["completed"], turns
    return turns[0]["prompt"]


def goes_on(identity, stand_in):
    stand_in.refuse = None
    due(identity)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["state"], row(identity)["error"], stand_in.seen)


@pytest.mark.parametrize("allow", [True, False], ids=["yes", "no"])
def test_her_answer_while_the_run_waits_is_carried_out_and_told_once(chat, allow):
    client, _, stand_in = chat
    identity = holding(client, stand_in)
    (act,) = steps(identity)
    assert decide(client, act, allow) == ("done" if allow else "declined")
    made = [NOTES[0]] if allow else []
    assert notes() == made
    # The run before is not over: the turn that tells her waits.
    assert report() == 0
    goes_on(identity, stand_in)
    assert report() == 1
    assert ("done, it answered" if allow else "she declined it") in told(identity)
    assert report() == 0 and notes() == made


def test_her_yes_while_the_run_goes_on_is_told_once_it_is_over(chat):
    client, _, stand_in = chat
    identity = holding(client, stand_in)
    (act,) = steps(identity)
    answered = []

    def allow(_):
        if not answered:
            answered.append(decide(client, act))

    stand_in.on_request = allow
    goes_on(identity, stand_in)
    stand_in.on_request = None
    assert answered == ["done"]
    assert report() == 1
    assert "done, it answered" in told(identity) and notes() == [NOTES[0]]


def test_a_step_held_after_the_wait_is_told_with_the_one_before(chat):
    client, _, stand_in = chat
    identity = holding(client, stand_in, "Lies den Chat und leg beide Notizen an")
    (first,) = steps(identity)
    assert decide(client, first) == "done"
    goes_on(identity, stand_in)
    (second,) = steps(identity)
    # A step of the card still waits for her: nothing is told yet.
    assert report() == 0
    assert decide(client, second) == "done"
    # The card is answered and the run is over: the turn starts at once, nothing is left for the clock.
    assert report() == 0
    heard = told(identity)
    assert all(title in heard for title in NOTES), heard
    assert report() == 0 and notes() == sorted(NOTES)


def test_her_yes_after_she_paused_the_waiting_run_makes_the_step(chat):
    client, _, stand_in = chat
    identity = holding(client, stand_in)
    (act,) = steps(identity)
    client.post(f"/api/tasks/{identity}/pause", json={}).raise_for_status()
    assert row(identity)["state"] == "paused"
    assert decide(client, act) == "done" and notes() == [NOTES[0]]


def test_a_vault_consent_she_gives_while_the_run_waits_still_holds(request, monkeypatch, isolated_database, vault_storage, peers):
    peer = peers()
    peer.handler = lambda request: (200, [], {"saved": True})
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", peer.origin)
    client, _, stand_in = request.getfixturevalue("chat")
    version, entry = str(uuid4()), dict(id=str(uuid4()), title="Synthetic API", kind="token", origin=peer.origin)
    client.post("/api/vault/personal/versions/" + version, content=BLOB).raise_for_status()
    client.put("/api/vault/assistant/catalogue",
               json=dict(scope="personal", version_id=version, entries=[entry])).raise_for_status()
    ask = dict(scope="personal", entry_id=entry["id"], method="POST", path="/api/items", reason="Create one item",
               body={"name": "sample"})
    stand_in.script = lambda value: (None if any(m["role"] == "tool" for m in value["messages"])
                                     else lumen_call(value, "lumen_vault_request", ask))
    stand_in.refuse, stand_in.after = NAMED, 1
    identity = submit(client, "Ruf die Schnittstelle auf", tools=True)
    work()
    waiting(identity, stand_in)
    with connection() as db:
        (proposal,) = db.execute("SELECT id FROM vault_use_requests WHERE task_id=%s", (identity,)).fetchall()
    result = approve(client, proposal["id"], token(peer.origin))
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "completed" and len(peer.requests) == 1
    goes_on(identity, stand_in)


@pytest.mark.parametrize("state", ["failed", "interrupted"])
def test_what_a_run_prepared_that_ended_badly_is_made_on_her_yes_and_told(chat, state):
    client, _, stand_in = chat
    identity = holding(client, stand_in)
    (act,) = steps(identity)
    with connection() as db:
        db.execute("UPDATE tasks SET state=%s,error='Ende',lease_until=NULL WHERE id=%s", (state, identity))
    stand_in.refuse = None
    assert decide(client, act) == "done"
    report()
    assert "done, it answered" in told(identity)
    assert row(identity)["state"] == state


@pytest.mark.parametrize("first", ["yes", "stop"])
def test_stopping_a_waiting_run_makes_a_step_at_most_once(chat, first):
    client, _, stand_in = chat
    identity = holding(client, stand_in)
    (act,) = steps(identity)

    def stop():
        assert client.post(f"/api/tasks/{identity}/cancel", json={}).status_code == 200

    if first == "yes":
        assert decide(client, act) == "done"
        stop()
    else:
        stop()
        assert client.post(f"/api/acts/{act}/decision", json=dict(allow=True)).status_code == 409
        assert steps(identity, "declined") == [act]
    stand_in.refuse = None
    # „Antwort stoppen“ means stop: Lumen writes nothing on by itself, whenever she answered the card.
    assert report() == 0
    assert row(identity)["state"] == "cancelled"
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE conversation_id=%s", (row(identity)["conversation_id"],)).fetchone()["n"] == 1
    assert notes() == ([NOTES[0]] if first == "yes" else [])


# An answer that breaks off: the engine counts none of it, the provider does (rust/src/torn_answer.rs).

FORMS = {"chat": dict(provider="warte", model="warte/warte"),
         "messages": dict(provider="anthropic", model="anthropic/claude-sonnet-5"),
         "responses": dict(provider="openai", model="openai/gpt-5.5")}
COUNTERS = ("input", "output", "reasoning", "cache_read", "cache_write")
TORN = {"chat": {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
        "messages": {"input_tokens": 1000, "output_tokens": 1},
        "responses": {"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500}}
TOKENS = ("Lumen hat den Lauf nach 5 Millionen Token beendet, der Grenze für einen Lauf; erneut gelesener Text zählt zu "
          "einem Zehntel. Was der Lauf bis dahin gespeichert hat, bleibt erhalten. Für den Rest bitte einen neuen, "
          "kleineren Auftrag geben.")


@pytest.fixture
def torn(stand_in, isolated_database, rust_server):
    client, user = account()

    def connect(form):
        service_keys.store_provider(user["id"], dict(
            api_key="synthetic-only-key", base_url=f"{stand_in.origin}/v1" if form == "chat" else "", **FORMS[form]))

    return client, user, stand_in, connect


def ledger(identity):
    """The session's own row, what broke off beside it, and the run's counter."""
    task = row(identity)
    with connection() as db:
        rows = db.execute("SELECT * FROM token_usage WHERE session LIKE %s ORDER BY session",
                          (task["engine_session"] + "%",)).fetchall()
    own = [r for r in rows if r["session"] == task["engine_session"]]
    lost = [r for r in rows if r["session"] != task["engine_session"]]
    spent = task["engine_trace"]["spent"]
    return own, lost, spent


def total(rows):
    return sum(r[name] for r in rows for name in COUNTERS)


def run_to_the_end(identity):
    work()
    for _ in range(6):
        if row(identity)["state"] != "queued":
            break
        due(identity)
        work()
    return row(identity)


# What arrived before the connection broke, and what the provider had said about the cost by then.
@pytest.mark.parametrize("form,parts,clean,numbers", [
    ("chat", 2, False, (1000, 500)),  # the usage is there, the closing line is not
    ("chat", 1, False, None),
    ("messages", 3, False, (1000, None)),  # the input is named at the start, the output only at the end
    ("messages", 5, False, (1000, 1)),
    ("messages", 4, True, (1000, None)),  # ends like a whole answer: the engine runs the tool and counts nothing
    ("responses", 4, False, None),
    ("responses", 4, True, None),
], ids=["chat-usage", "chat-none", "anthropic-input", "anthropic-both", "anthropic-clean-end", "responses",
        "responses-clean-end"])
@pytest.mark.parametrize("kind", ["tool", "text"])
def test_a_broken_answer_counts_like_a_whole_one(torn, form, parts, clean, numbers, kind):
    client, user, stand_in, connect = torn
    connect(form)
    stand_in.torn_usage, stand_in.clean = TORN[form], clean
    if kind == "text":
        # A text answer has its own places: the same events up to the text, or the text and the end.
        parts = {("messages", 4): 3, ("responses", 4): 5}.get((form, parts), parts)
        stand_in.cut_answer = [parts]
    else:
        stand_in.cut = [0, parts]
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    task = run_to_the_end(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["state"], task["error"], task["engine_trace"])
    assert not stand_in.cut and not stand_in.cut_answer and notes() == sorted(NOTES)
    own, lost, spent = ledger(identity)
    assert len(lost) == 1, (own, lost)
    broken, = lost
    assert (broken["provider"], broken["model"]) == tuple(FORMS[form]["model"].split("/", 1))
    measured = numbers is not None and numbers[1] is not None
    assert broken["measured"] is measured, broken
    sent = stand_in.runs() or [value for _, value in stand_in.typed if value.get("tools")]
    # One step for each answer asked for, also where the broken one stays in the history for the call it ran.
    assert spent["steps"] == len(sent), (spent, len(sent))
    length = len(json.dumps(sent[-1], ensure_ascii=False))
    if numbers is None:
        assert length / 8 < broken["input"] < length / 3.5, (broken, length)
        assert 0 < broken["output"] < 40, broken
    else:
        assert broken["input"] == numbers[0], broken
        assert broken["output"] == numbers[1] if measured else 1 < broken["output"] < 40, broken
    # The run's own counter holds both, and the person sees one session.
    assert spent["tokens"] == total(own) + total(lost), (spent, own, lost)
    seen, = client.get("/api/token-usage").json()["rows"]
    assert (seen["sessions"], seen["measured"]) == (1, int(measured)), seen
    assert seen["input"] == sum(r["input"] for r in own + lost), seen


# An answer that ends in order and has its closing event is the engine's to count, and so is one whose connection breaks
# right after that event: the engine has it by then and does not ask for it again.
@pytest.mark.parametrize("form,parts,clean", [
    ("chat", 9, True), ("messages", 9, True), ("responses", 9, True), ("chat", 2, True),
    ("chat", 9, False), ("messages", 9, False), ("responses", 9, False)],
    ids=["chat", "anthropic", "responses", "chat-without-the-closing-line", "chat-broken-after-its-end",
         "anthropic-broken-after-its-end", "responses-broken-after-its-end"])
def test_an_answer_the_engine_counted_is_not_counted_again(torn, form, parts, clean):
    client, _, stand_in, connect = torn
    connect(form)
    stand_in.torn_usage, stand_in.clean = TORN[form], clean
    # Which comes first, the engine's end of the answer or the break, is a race: there every answer breaks, twice over.
    cut, cut_answer, rounds, sent = ([0, parts], [], 1, 1018) if clean else ([parts, parts], [parts], 2, 3000)
    for number in range(1, rounds + 1):
        stand_in.cut, stand_in.cut_answer = list(cut), list(cut_answer)
        identity = submit(client, "Lege die zwei Notizen an", tools=True)
        task = run_to_the_end(identity)
        assert task["state"] == "completed", (task["state"], task["error"])
        assert not stand_in.cut and not stand_in.cut_answer
        own, lost, spent = ledger(identity)
        assert not lost and total(own) == spent["tokens"] and own[0]["input"] == sent, (own, lost, spent)
        assert len(stand_in.runs() or [value for _, value in stand_in.typed if value.get("tools")]) == 3 * number
        with connection() as db:
            db.execute("DELETE FROM documents WHERE title=ANY(%s)", (list(NOTES),))


def test_a_gemini_interaction_that_breaks_after_its_end_is_counted_once(torn):
    client, user, stand_in, _ = torn
    service_keys.store_provider(user["id"], dict(provider="opencode", api_key="synthetic-only-key", base_url="",
                                                 model="opencode/gemini-3.5-flash"))
    stand_in.torn_usage = {"total_input_tokens": 1000, "total_output_tokens": 500, "total_tokens": 1500}
    # Every event up to `interaction.completed` arrives, the closing line does not.
    stand_in.cut_answer = [5]
    identity = submit(client, "Und du?", tools=True)
    task = run_to_the_end(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["state"], task["error"])
    own, lost, spent = ledger(identity)
    assert not stand_in.cut_answer and not lost and total(own) == spent["tokens"], (own, lost, spent)
    assert own[0]["input"] == 1000 and len([value for _, value, _ in stand_in.interactions if value.get("tools")]) == 1


# Cached and thought tokens are split as the engine splits them for an answer it counts itself.
@pytest.mark.parametrize("form,parts,usage,split", [
    ("chat", 2, {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500,
                 "prompt_tokens_details": {"cached_tokens": 400},
                 "completion_tokens_details": {"reasoning_tokens": 100}},
     (600, 400, 100, 400, 0)),
    ("messages", 5, {"input_tokens": 600, "output_tokens": 500, "cache_read_input_tokens": 400,
                     "cache_creation_input_tokens": 70},
     (600, 500, 0, 400, 70))], ids=["chat", "anthropic"])
def test_a_broken_answer_splits_its_tokens_as_the_engine_does(torn, form, parts, usage, split):
    client, _, stand_in, connect = torn
    connect(form)
    stand_in.torn_usage = usage
    for cut, broken in ((parts, True), (9, False)):
        stand_in.cut, stand_in.clean = [0, cut], not broken
        identity = submit(client, "Lege die zwei Notizen an", tools=True)
        assert run_to_the_end(identity)["state"] == "completed", row(identity)["error"]
        own, lost, _ = ledger(identity)
        counted = tuple(lost[0][name] for name in COUNTERS) if broken else tuple(
            own[0][name] - (18 if name == "input" else 10 if name == "output" else 0) for name in COUNTERS)
        assert counted == split, (broken, counted, own, lost)
        with connection() as db:
            db.execute("DELETE FROM documents WHERE title=ANY(%s)", (list(NOTES),))


def test_a_run_whose_answers_keep_breaking_does_not_start_its_wait_anew(chat):
    client, user, stand_in = chat
    stand_in.cut = [0] + [2] * 100
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    work()
    waiting(identity, stand_in)
    own, lost, spent = ledger(identity)
    assert not own and lost and spent["tokens"] == total(lost) + 14, (own, lost, spent)
    before = len(stand_in.runs())
    due(identity)
    work()
    waiting(identity, stand_in, attempt=2)
    assert 90 < seconds_left(identity) <= 120 and len(stand_in.runs()) == before + 1, stand_in.seen
    broken = ledger(identity)[1]
    assert len(broken) == len(lost) + 1
    # The person stops it: what broke off stays in her usage.
    assert client.post(f"/api/tasks/{identity}/cancel", json={}).status_code == 200
    seen, = client.get("/api/token-usage").json()["rows"]
    assert seen["sessions"] == 1 and seen["input"] >= 9 * len(broken) > 0, seen


def test_the_limit_of_a_run_holds_for_broken_answers(chat):
    client, _, stand_in = chat
    stand_in.torn_usage = {"prompt_tokens": 2_000_000, "completion_tokens": 5, "total_tokens": 2_000_005}
    stand_in.cut = [0] + [2] * 100
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    task = run_to_the_end(identity)
    assert task["state"] == "failed" and task["error"] == TOKENS, (task["state"], task["error"], task["engine_trace"])
    own, lost, spent = ledger(identity)
    assert 3 <= len(lost) <= 4 and spent["tokens"] > 5_000_000, (len(lost), spent)
    assert spent["tokens"] == total(own) + total(lost), (spent, own, lost)


def test_a_restart_counts_no_broken_answer_twice(chat, rust_server):
    client, user, stand_in = chat
    stand_in.cut = [0] + [1] * 100
    identity = submit(client, "Lege die zwei Notizen an", tools=True)
    work()
    waiting(identity, stand_in)
    _, lost, spent = ledger(identity)
    assert lost
    rust_server.rust_restart()
    assert native_worker.step("recover") == {"recovered": []}
    native_worker.step("engines")
    assert ledger(identity)[1:] == (lost, spent)
    stand_in.cut = []
    due(identity)
    work()
    finished(identity, stand_in)
    own, after, spent = ledger(identity)
    assert after == lost and spent["tokens"] == total(own) + total(lost) and total(own) == 42, (own, after, spent)
    assert spent["steps"] == 3 + len(lost), spent


# A Code turn: the engine runs in the project's runtime, here the real one with the real engine, without the kernel
# boundary (it has its own tests). Everything else is as above: the same waiting, the same words.
ASKED = "Lege die Datei notiz.txt an"
FILE, WRITTEN = "notiz.txt", "Hallo aus dem Projekt\n" * 20
REFUSED_LOGIN = ("Der Anbieter hat die Anmeldung abgelehnt. Bitte prüfe den Zugang unter Einstellungen → KI und "
                 "Modelle.")


@pytest.fixture
def project_runtime(monkeypatch, tmp_path):
    """The project runtime, which serves Lumen's computer too, as on the server."""
    from code_runtime_native import runtime
    from test_code_external_execution import AGENTS
    from test_own_computer import free_port
    runner = tmp_path / "runner"
    (runner / "plugins/continuity").mkdir(parents=True)
    shutil.copy(ROOT / "rust/shared/engine/src/lumen-continuity-v2.mjs", runner / "plugins/continuity/index.mjs")
    shutil.copy(ROOT / "rust/shared/engine/src/lumen-continuity.mjs", runner / "plugins")
    (runner / "skills").symlink_to(ROOT / "server/skills")
    launcher = tmp_path / "launcher"
    launcher.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                        f"os.execv({str(Path(ENGINE).resolve())!r}, json.loads(sys.argv[2])['argv'])\n")
    launcher.chmod(0o755)
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", "synthetic-runtime-token-" * 2)
    computer = free_port()
    monkeypatch.setenv("LUMEN_COMPUTER_URL", f"http://127.0.0.1:{computer}")
    env = {"LUMEN_CODE_ENGINE": str(launcher), "LUMEN_CODE_RUNNER": str(runner),
           "LUMEN_COMPUTER_PORT": str(computer), "LUMEN_CODE_AGENT_DIR": str(AGENTS)}
    with runtime(tmp_path / "projects", env=env) as value:
        monkeypatch.setenv("LUMEN_CODE_RUNTIME_URL", str(value.client.base_url).rstrip("/"))
        # For a test that takes the runtime away and starts it again where it was.
        value.again = lambda: runtime(value.root, port=value.client.base_url.port, env=env)
        yield value


def server_words(value):
    """What the server tells this request of the model, beside what the person wrote."""
    return "".join(str(m["content"]) for m in value["messages"] if m["role"] == "system")


def writes(value):
    """The engine writes the file once: not again where the server's note names that call."""
    if any(m["role"] == "tool" for m in value["messages"]) or "- write {" in server_words(value):
        return None
    tool = next(t["function"] for t in value["tools"] if t["function"]["name"] == "write")
    path = "filePath" if "filePath" in tool["parameters"]["properties"] else "path"
    return "write", {path: FILE, "content": WRITTEN}


def code_project(project_runtime, client, user, stand_in):
    entry = client.post("/api/code-library", json={"kind": "code", "title": "Warten"}).json()
    base = f"/api/code-library/{entry['id']}/runtime"
    assert client.post(base + "/create", json={"entry_revision": 1}).status_code == 200
    made = client.post(base + "/engine/session", json={"title": "Warten"})
    assert made.status_code == 200, made.text
    session = made.json()["id"]
    stand_in.script = writes

    def turn(prompt=ASKED, **more):
        answer = client.post(base + "/turns", json=dict(entry_revision=1, prompt=prompt, mode="build",
                                                        session_id=session, idempotency_key=str(uuid4()), **more))
        assert answer.status_code == 200, answer.text
        return answer.json()["id"]

    def said():
        """Her conversation as she reads it: (role, the words that are not internal)."""
        answer = client.get(f"{base}/engine/session/{session}/message")
        assert answer.status_code == 200, answer.text
        return [(m["info"]["role"], "".join(p["text"] for p in m["parts"]
                                            if p["type"] == "text" and not p.get("synthetic"))) for m in answer.json()]

    working = project_runtime.project(user["id"], entry["id"]).working
    return SimpleNamespace(client=client, user=user, stand_in=stand_in, base=base, session=session, turn=turn,
                           said=said, file=lambda: (working / FILE).read_text(), folder=working)


@pytest.fixture
def coding(project_runtime, chat):
    return code_project(project_runtime, *chat)


#: How the server names to the model the tool calls of an attempt whose words it does not have.
TOLD = "Tool calls of the earlier attempt"


def two_files(value):
    """The engine writes two files, one step each, then answers."""
    done = sum(m["role"] == "tool" for m in value["messages"])
    if done >= 2:
        return None
    tool = next(t["function"] for t in value["tools"] if t["function"]["name"] == "write")
    path = "filePath" if "filePath" in tool["parameters"]["properties"] else "path"
    return "write", {path: f"{done}-{FILE}", "content": WRITTEN}


def results(messages):
    """What the model reads of its tool calls: a turn that goes on in its history has them as they happened."""
    return [m for m in messages if m["role"] == "tool"]


def asked_once(messages):
    return sum(ASKED in str(m["content"]) for m in messages if m["role"] == "user") == 1


@contextmanager
def without_history(runtime, monkeypatch):
    """The project runtime behind a relay that cannot give a session's history, as where its engine is gone."""
    target = str(runtime.client.base_url).rstrip("/")

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def relay(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.split("?")[0].endswith("/export"):
                answer = httpx.Response(409)
            else:
                headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection")}
                with httpx.Client(timeout=120) as client:
                    answer = client.request(self.command, target + self.path, content=body, headers=headers)
            self.send_response(answer.status_code)
            for name, value in answer.headers.items():
                if name.lower() not in ("content-length", "transfer-encoding", "connection", "date", "server"):
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(answer.content)))
            self.end_headers()
            self.wfile.write(answer.content)

        do_GET = do_POST = do_DELETE = relay

    server = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with monkeypatch.context() as patched:
        patched.setenv("LUMEN_CODE_RUNTIME_URL", f"http://127.0.0.1:{server.server_port}")
        try:
            yield
        finally:
            server.shutdown()


def code_waiting(identity, coding):
    """The turn gave up its place and waits, like every run: what it wrote is there."""
    task = row(identity)
    assert task["state"] == "queued", (task["state"], task["error"], task["engine_trace"], coding.stand_in.seen)
    note, waited = task["engine_trace"]["provider"], task["engine_trace"]["waited"]
    assert note["state"] == "waiting" and note["until"] == waited["until"] and waited["attempt"] == 1, (note, waited)
    assert task["lease_until"] is None and task["error"] in (None, "")
    assert native_worker.step("outbox")["dispatched"] == 0
    return task


@pytest.mark.parametrize("refusal", [NAMED, UNNAMED, DOWN, DOWN_IN_STREAM],
                         ids=["429-named", "429-unnamed", "503", "200-overloaded-in-stream"])
def test_a_code_turn_waits_for_the_provider_and_goes_on_with_what_it_did(coding, refusal):
    stand_in = coding.stand_in
    stand_in.refuse, stand_in.after = refusal, 1
    identity = coding.turn()
    work()
    code_waiting(identity, coding)
    left = seconds_left(identity)
    assert (3500 < left <= 3600) if refusal is NAMED else (30 < left <= 60), left
    assert coding.file() == WRITTEN
    # The conversation reads while the turn waits.
    coding.said()
    stand_in.refuse = None
    due(identity)
    work()
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["error"], stand_in.seen, task["engine_trace"])
    assert coding.file() == WRITTEN and "provider" not in task["engine_trace"]
    assert task["generation"] == 2 and "code_wait" not in task["engine_trace"], task["engine_trace"]
    # The turn goes on in its own history: the call with its result, her request once, no empty or broken message,
    # and nothing that says it has to look what was done.
    last = stand_in.runs()[-1]
    messages = last["messages"]
    assert len(results(messages)) == 1 and asked_once(messages), messages
    assert all(m.get("content") or m.get("tool_calls") for m in messages if m["role"] == "assistant"), messages
    assert messages[-1]["role"] == "user" and "took no requests" in str(messages[-1]["content"]), messages
    assert "is now started again" not in server_words(last), server_words(last)
    assert TOLD not in server_words(last), server_words(last)
    # She reads her question once and one answer, with the step taken before the wait.
    assert [words for role, words in coding.said() if role == "user"] == [ASKED]
    assert [words for role, words in coding.said() if role == "assistant" and words] == [TEXT]
    page = coding.client.get(f"{coding.base}/engine/session/{coding.session}/message").json()
    assert all(m["parts"] for m in page), page
    assert [p["tool"] for m in page for p in m["parts"] if p["type"] == "tool"] == ["write"], page
    # The conversation goes on.
    following = coding.turn("Und du?")
    work()
    assert row(following)["state"] == "completed", row(following)["error"]


def test_stopping_a_waiting_code_turn_ends_it_at_once_and_the_conversation_goes_on(coding):
    stand_in = coding.stand_in
    stand_in.refuse, stand_in.after = NAMED, 1
    identity = coding.turn()
    work()
    code_waiting(identity, coding)
    asked = len(stand_in.requests)
    assert coding.client.post(coding.base + "/turns/stop", json={"session_id": coding.session}).status_code == 200
    assert row(identity)["state"] == "cancelled"
    due(identity)
    work()
    assert len(stand_in.requests) == asked and row(identity)["state"] == "cancelled"
    stand_in.refuse = None
    following = coding.turn("Und du?")
    work()
    assert row(following)["state"] == "completed", row(following)["error"]
    coding.said()
    # The history it waited with is not published: the next turn is told what was done, as after any turn that
    # did not complete.
    last = stand_in.runs()[-1]
    assert "did not complete" in server_words(last) and "- write {" in server_words(last), server_words(last)
    assert not results(last["messages"]), last["messages"]


def test_a_code_turn_that_waits_again_goes_on_in_the_same_history(coding):
    stand_in = coding.stand_in
    stand_in.script = two_files
    stand_in.refuse, stand_in.after = NAMED, 1
    identity = coding.turn()
    work()
    code_waiting(identity, coding)
    # Refused once more before it answered anything: nothing is new, and nothing is called lost.
    due(identity)
    work()
    assert (row(identity)["state"], row(identity)["generation"]) == ("queued", 2), row(identity)["error"]
    # Refused after one more step: that step joins the history.
    stand_in.after = 2
    due(identity)
    work()
    assert (row(identity)["state"], row(identity)["generation"]) == ("queued", 3), row(identity)["error"]
    stand_in.refuse = None
    due(identity)
    work()
    completed(identity, coding)
    messages = stand_in.runs()[-1]["messages"]
    assert len(results(messages)) == 2 and asked_once(messages), messages
    assert not any("is now started again" in server_words(value) for value in stand_in.runs())
    assert not any(TOLD in server_words(value) for value in stand_in.runs())
    assert [words for role, words in coding.said() if words] == [ASKED, TEXT]


def test_a_code_turn_whose_history_cannot_be_read_is_told_what_it_did(coding, project_runtime, monkeypatch):
    stand_in = coding.stand_in
    stand_in.refuse, stand_in.after = NAMED, 1
    with without_history(project_runtime, monkeypatch):
        identity = coding.turn()
        work()
        code_waiting(identity, coding)
        assert row(identity)["generation"] == 1 and "code_wait" not in trace(identity), trace(identity)
        stand_in.refuse = None
        due(identity)
        work()
    completed(identity, coding)
    last = stand_in.runs()[-1]
    assert "- write {" in server_words(last) and not results(last["messages"]), last["messages"]
    assert [words for role, words in coding.said() if words] == [ASKED, TEXT]


@pytest.mark.parametrize("then", ["provider", "subtask"])
def test_a_code_turn_still_hears_of_a_step_its_kept_history_lacks(coding, project_runtime, monkeypatch, then):
    """The history of the first attempt is not kept, that of the next one is: what only the first one did is told
    with it, whatever the turn waited for."""
    stand_in, made = coding.stand_in, []

    def script(value):
        first = next(str(m["content"]) for m in value["messages"] if m["role"] == "user")
        if ASKED not in first or results(value["messages"]):
            return None  # the subtask answers at once; the turn does once it has read a result
        made.append(value)
        if then == "subtask" and len(made) == 2:
            return lumen_call(value, "lumen_subtask", {"titel": "Prüfung", "auftrag": "Prüfe den Titel.", "quellen": []})
        tool = next(t["function"] for t in value["tools"] if t["function"]["name"] == "write")
        path = "filePath" if "filePath" in tool["parameters"]["properties"] else "path"
        return "write", {path: f"{len(made)}-{FILE}", "content": WRITTEN}

    stand_in.script, stand_in.refuse, stand_in.after = script, NAMED, 1
    with without_history(project_runtime, monkeypatch):
        identity = coding.turn()
        work()
        code_waiting(identity, coding)
    if then == "provider":
        # Refused again after a step of its own: from here the history is kept.
        due(identity)
        work()
        assert (row(identity)["state"], row(identity)["generation"]) == ("queued", 2), row(identity)["error"]
        stand_in.refuse = None
        due(identity)
        work()
    else:
        stand_in.refuse = None
        due(identity)
        work()
        assert trace(identity)["code_wait"]["parts"], (row(identity)["state"], row(identity)["error"])
        for _ in range(3):
            native_worker.step("subtasks")
            work()
    completed(identity, coding)
    last = stand_in.runs()[-1]
    told = [line for line in server_words(last).splitlines() if line.startswith("- ") and "-" + FILE in line]
    assert len(told) == 1 and f"1-{FILE}" in told[0], server_words(last)
    assert len(results(last["messages"])) == 1, last["messages"]


def anthropic_results(value):
    """What a request in Anthropic's form holds of the model's tool calls."""
    return [part for m in value["messages"] for part in m["content"]
            if isinstance(part, dict) and part.get("type") == "tool_result"]


def anthropic_command(value):
    """One command that shows how often it ran, called as a request in Anthropic's form offers it."""
    offered = {"tools": [{"function": tool} for tool in value["tools"]]}
    return lumen_call(offered, "lumen_computer_run", {"command": "echo eins >> zaehler.txt"})


@pytest.mark.parametrize("call", ["write", "command"])
@pytest.mark.parametrize("then", ["goes-on", "starts-again"])
def test_a_code_turn_keeps_the_step_of_an_answer_that_broke_off(coding, project_runtime, monkeypatch, then, call):
    """The answer breaks after its whole tool call: the engine runs the call. Her conversation shows the step, and an
    attempt that starts again without the history is told of it. A command it then makes again is answered with the
    receipt; one whose result a kept history holds may be made again."""
    stand_in, made = coding.stand_in, []

    def script(value):
        results = len(anthropic_results(value))
        # Told of the step, the model leaves a written file as it is, and makes a command once more, blindly.
        if results >= 2 or TOLD in json.dumps(value["system"]) and (call == "write" or results):
            return None
        # The engine has the call before the break; a command takes it longer than a file.
        stand_in.linger = 3 if call == "command" and not made else 0.5
        made.append(value)
        if call == "command":
            if then == "goes-on" and len(made) == 1:
                stand_in.deny = NAMED
            return anthropic_command(value)
        tool = next(t for t in value["tools"] if t["name"] == "write")
        path = "filePath" if "filePath" in tool["input_schema"]["properties"] else "path"
        return "write", {path: f"{len(made)}-{FILE}", "content": WRITTEN}

    service_keys.store_provider(coding.user["id"], dict(provider="anthropic", api_key="synthetic-only-key",
                                                        base_url="", model="anthropic/claude-sonnet-5"))
    # The call's block is closed, why the answer stopped never arrives.
    stand_in.script = script
    if then == "goes-on":
        stand_in.cut = [4]
        identity = coding.turn()
        work()
        # A command: every further request is refused, so the turn waits and keeps its history. A file: the engine's
        # own retry may take longer than the patience of this test, then the turn waits too.
        if call == "command":
            code_waiting(identity, coding)
        if row(identity)["state"] == "queued":
            stand_in.deny = None
            due(identity)
            work()
    else:
        # Every further answer breaks before its call is whole, until the run waits.
        stand_in.cut = [4] + [1] * 100
        with without_history(project_runtime, monkeypatch):
            identity = coding.turn()
            work()
            assert row(identity)["state"] == "queued", (row(identity)["state"], row(identity)["error"])
            stand_in.cut = []
            due(identity)
            work()
    completed(identity, coding)
    last = [value for _, value in stand_in.typed if value.get("tools")][-1]
    system = json.dumps(last["system"])
    if call == "command":
        ran = (coding.folder / "zaehler.txt").read_text()
        if then == "goes-on":
            assert ran == "eins\neins\n" and not trace(identity).get("resume", {}).get("carried"), (ran, trace(identity))
            return
        answered = json.dumps(anthropic_results(last))
        assert ran == "eins\n" and "zaehler.txt" in system and "already_carried_out" in answered, (ran, answered, system)
        return
    written = sorted(path.name for path in coding.folder.glob(f"*-{FILE}"))
    if then == "starts-again":
        assert written == [f"1-{FILE}"] and "- write {" in system and f"1-{FILE}" in system, (written, system)
        return
    page = coding.client.get(f"{coding.base}/engine/session/{coding.session}/message").json()
    steps = [part for message in page for part in message["parts"] if part["type"] == "tool"]
    assert [next(v for v in part["state"]["input"].values() if v.endswith(FILE)) for part in steps] == written
    assert written == [f"1-{FILE}", f"2-{FILE}"] and len({part["id"] for part in steps}) == 2, (written, steps)


def test_a_code_turn_that_loses_its_worker_after_a_wait_starts_again_from_the_same_history(coding):
    stand_in = coding.stand_in
    reached, release = threading.Event(), threading.Event()
    stand_in.refuse, stand_in.after = NAMED, 1
    identity = coding.turn()
    work()
    code_waiting(identity, coding)
    stand_in.refuse = None

    def hold(value):
        if results(value["messages"]) and not reached.is_set():
            reached.set()
            release.wait(60)

    stand_in.on_request = hold
    due(identity)
    native_worker.step("outbox")
    with native_worker.scripted() as engine:
        old = subprocess.Popen([str(native_worker.binary()), "worker", "--once", "drain:default"], cwd=ROOT,
                               env=native_worker.environment(engine), stdout=subprocess.DEVNULL)
        try:
            assert reached.wait(60), row(identity)["error"]
            old.kill()
            old.wait(timeout=60)
            release.set()
            # What the worker leaves behind once its job is gone: a claimed turn whose lease has run out.
            with connection() as db:
                db.execute("UPDATE procrastinate_jobs SET status='failed' WHERE args->>'task_id'=%s AND status='doing'",
                           (identity,))
                db.execute("UPDATE tasks SET lease_until=now()-interval '1 minute' WHERE id=%s", (identity,))
            native_worker.recover_expired()
            work()
        finally:
            old.kill()
    completed(identity, coding)
    last = stand_in.runs()[-1]
    assert "the server restarted" in server_words(last), server_words(last)
    assert len(results(last["messages"])) == 1 and asked_once(last["messages"]), last["messages"]
    assert [words for role, words in coding.said() if words] == [ASKED, TEXT]


def test_a_code_turn_refused_after_it_handed_work_over_waits_for_its_subtask(coding):
    stand_in = coding.stand_in

    def script(value):
        first = next(str(m["content"]) for m in value["messages"] if m["role"] == "user")
        if ASKED not in first or results(value["messages"]):
            return None  # the subtask answers at once, and so does the turn once it has handed the work over
        return lumen_call(value, "lumen_subtask", {"titel": "Prüfung", "auftrag": "Prüfe den Titel.", "quellen": []})

    stand_in.script, stand_in.refuse, stand_in.after = script, NAMED, 1
    identity = coding.turn()
    work()
    task = row(identity)
    assert task["state"] == "waiting_approval" and trace(identity)["code_wait"]["parts"], (task["state"], task["error"])
    stand_in.refuse = None
    for _ in range(3):
        native_worker.step("subtasks")
        work()
    completed(identity, coding)
    messages = stand_in.runs()[-1]["messages"]
    assert len(results(messages)) == 1 and asked_once(messages), messages
    assert TOLD not in server_words(stand_in.runs()[-1]), server_words(stand_in.runs()[-1])


REFUSED_KEY = (401, [], {"error": {"message": "Incorrect API key provided.", "type": "invalid_request_error"}})


def completed(identity, coding):
    task = row(identity)
    assert task["state"] == "completed", (task["error"], coding.stand_in.seen, task["engine_trace"])
    return task


@pytest.mark.parametrize("after", [0, 1], ids=["nothing-done", "after-a-write"])
def test_a_code_turn_with_a_refused_key_ends_at_once_and_the_conversation_goes_on(coding, after):
    stand_in = coding.stand_in
    stand_in.script = lambda value: None
    first = coding.turn("Hallo")
    work()
    completed(first, coding)
    before = [("user", "Hallo"), ("assistant", TEXT)]
    stand_in.script, stand_in.refuse, stand_in.after = writes, REFUSED_KEY, after
    identity = coding.turn()
    work()
    task = row(identity)
    assert task["state"] == "failed" and task["error"] == REFUSED_LOGIN, (task["error"], task["engine_trace"])
    assert "waited" not in (task["engine_trace"] or {})
    # She reads the conversation as it stood; the failed request is listed with her tasks.
    assert coding.said() == before
    listed = coding.client.get(coding.base + "/turns").json()["items"]
    # With its reason: the conversation shows both where she asked.
    assert (identity, "failed", ASKED, REFUSED_LOGIN) in [(t["id"], t["state"], t["prompt"], t.get("error")) for t in listed], listed

    stand_in.refuse = None
    following = coding.turn()
    work()
    completed(following, coding)
    note = server_words(stand_in.runs()[-1])
    assert "did not complete" in note and ASKED in note, note
    # What the failed turn did is named, and not done again. The list never claims to be all there was.
    assert ("- write {" in note) is bool(after), note
    assert ("may be missing" in note) is bool(after), note
    assert any(m["role"] == "tool" for m in stand_in.runs()[-1]["messages"]) is not bool(after)
    assert coding.file() == WRITTEN
    assert [(role, words) for role, words in coding.said() if words] == before + [("user", ASKED), ("assistant", TEXT)]
    # A completed turn is history: the next one is told nothing of the failed one.
    third = coding.turn("Und du?")
    work()
    completed(third, coding)
    assert "did not complete" not in server_words(stand_in.runs()[-1])
    # A confirmed state that is damaged still ends the conversation.
    kept = coding.said()
    path = (Path(os.environ["LUMEN_DATA"]) / "engines" / str(coding.user["id"]) / "account/runtime"
            / f"history-{first}" / trace(first)["code_snapshot"])
    saved = path.read_bytes()
    path.write_bytes(saved[:-4])
    assert coding.client.get(f"{coding.base}/engine/session/{coding.session}/message").status_code == 409
    path.write_bytes(saved)
    assert coding.said() == kept


def test_the_turn_after_a_failed_one_finds_its_command_and_reads_its_receipt(coding):
    stand_in = coding.stand_in

    def calls_of(*steps):
        """One tool step after the other, then the answer."""
        def script(value):
            done = sum(m["role"] == "tool" for m in value["messages"])
            return lumen_call(value, steps[done][0], steps[done][1](value)) if done < len(steps) else None
        return script

    stand_in.script = calls_of(("lumen_computer_run", lambda value: {"command": "echo eins >> zaehler.txt"}))
    stand_in.refuse, stand_in.after = REFUSED_KEY, 1
    identity = coding.turn()
    work()
    assert row(identity)["state"] == "failed", row(identity)["error"]

    def receipt(value):
        found = re.search(r"- lumen_computer_run, receipt (\S+), conversation (\S+):", server_words(value))
        assert found, server_words(value)
        return {"view": "call", "id": found[1], "conversation": found[2]}

    stand_in.script = calls_of(("lumen_computer_status", lambda value: {}), ("lumen_conversation_read", receipt))
    stand_in.refuse = None
    following = coding.turn("Mach weiter")
    work()
    completed(following, coding)
    read = [str(m["content"]) for m in stand_in.runs()[-1]["messages"] if m["role"] == "tool"]
    assert len(read) == 2 and all("zaehler.txt" in result for result in read), read
    assert (coding.folder / "zaehler.txt").read_text() == "eins\n"


@pytest.mark.parametrize("ends", ["before", "after", "killed"], ids=["worker-gone", "worker-still-ending", "interrupted"])
def test_a_stopped_or_interrupted_code_turn_is_left_behind_and_the_conversation_goes_on(coding, ends):
    stand_in = coding.stand_in
    reached, release = [threading.Event(), threading.Event()], [threading.Event(), threading.Event()]

    def hold(value):
        mine = 1 if "Und du?" in str(value["messages"][-1]["content"]) else 0
        if mine or any(m["role"] == "tool" for m in value["messages"]):
            reached[mine].set()
            release[mine].wait(60)

    stand_in.on_request = hold
    identity = coding.turn()
    native_worker.step("outbox")
    with native_worker.scripted() as engine:
        old = subprocess.Popen([str(native_worker.binary()), "worker", "--once", "drain:default"], cwd=ROOT,
                               env=native_worker.environment(engine), stdout=subprocess.DEVNULL)
        try:
            assert reached[0].wait(60), row(identity)["error"]
            if ends == "after":
                old.send_signal(signal.SIGSTOP)  # it notices the stop only when the next turn is at work
            if ends == "killed":  # nobody stopped it: its worker is gone for the fourth time in a row
                old.kill()
                old.wait(timeout=60)
                with connection() as db:
                    db.execute("UPDATE tasks SET lease_until=now()-interval '1 minute',engine_trace=coalesce(engine_trace,'{}')"
                               "||'{\"resume\":{\"count\":3}}' WHERE id=%s", (identity,))
                native_worker.step("recover")
            else:
                assert coding.client.post(coding.base + "/turns/stop",
                                          json={"session_id": coding.session}).status_code == 200
            left = "interrupted" if ends == "killed" else "cancelled"
            assert row(identity)["state"] == left, (row(identity)["state"], row(identity)["error"])
            if ends != "after":
                release[0].set()
                old.wait(timeout=60)
            following = coding.turn("Und du?")
            new = threading.Thread(target=work)
            new.start()
            assert reached[1].wait(60), row(following)["error"]
            if ends == "after":
                old.send_signal(signal.SIGCONT)
                old.wait(timeout=60)
            release[0].set()
            release[1].set()
            new.join(timeout=120)
        finally:
            old.kill()
    completed(following, coding)
    assert coding.file() == WRITTEN and row(identity)["state"] == left
    note = server_words(stand_in.runs()[-1])
    assert "did not complete" in note and ASKED in note, note
    # A worker that is gone, or still ends once the next turn is at work, leaves only what the server can still tell.
    assert ends != "before" or "- write {" in note, note
    assert coding.said() == [("user", "Und du?"), ("assistant", TEXT)]


def test_a_code_turn_whose_answers_keep_breaking_waits_like_every_run(coding):
    stand_in = coding.stand_in
    stand_in.cut_answer = [1] * 100  # the file is written, then every answer breaks off
    identity = coding.turn()
    work()
    code_waiting(identity, coding)
    assert coding.file() == WRITTEN
    stand_in.cut_answer = []
    due(identity)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], stand_in.seen, trace(identity))


@pytest.mark.parametrize("provider_id", ["warte", "andere"], ids=["model", "provider"])
def test_a_waiting_code_turn_goes_on_at_once_with_the_model_the_person_chooses(coding, provider_id):
    stand_in = coding.stand_in
    stand_in.script = lambda value: None
    first = coding.turn("Hallo")
    work()
    assert row(first)["state"] == "completed", row(first)["error"]
    stand_in.script = writes
    stand_in.refuse, stand_in.after, stand_in.refusing = NAMED, 1, "warte"
    identity = coding.turn()
    work()
    code_waiting(identity, coding)
    # The conversation's history was written with the model she leaves now.
    choose(coding.client, stand_in, provider_id, f"{provider_id}/zwei")
    work()
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["error"], stand_in.seen, task["engine_trace"])
    assert stand_in.runs()[-1]["model"] == "zwei" and coding.file() == WRITTEN
    messages = stand_in.runs()[-1]["messages"]
    assert len(results(messages)) == 1 and asked_once(messages), messages
    assert [words for role, words in coding.said() if role == "user"] == ["Hallo", ASKED]


def lumen_call(value, tool_name, arguments):
    """The model's call of one of Lumen's tools, as this run offers it."""
    names = [tool["function"]["name"] for tool in value["tools"]]
    direct = next((name for name in names if name.endswith(f"_{tool_name}")), None)
    if direct:
        return direct, arguments
    return (next(name for name in names if name.endswith("lumen_tool_call")),
            {"name": tool_name, "arguments": arguments})


def test_after_a_wait_a_code_turn_may_make_a_command_again_whose_result_it_saw(coding):
    stand_in, user = coding.stand_in, coding.user
    command = {"command": "echo eins >> zaehler.txt"}
    stand_in.script = lambda value: (None if len(results(value["messages"])) >= 3
                                     else lumen_call(value, "lumen_computer_run", command))
    unseen = uuid4()
    identity = None

    def record(_):
        # A change Lumen recorded whose result never reached the engine.
        task = row(identity)
        with connection(user["id"]) as db:
            db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,"
                       "finished) VALUES(%s,%s,%s,%s,'lumen_computer_run',%s,'{}','completed',now()) "
                       "ON CONFLICT (id) DO NOTHING",
                       (unseen, identity, task["data_owner"], user["id"], Jsonb({"command": "true"})))

    stand_in.on_refuse = record
    stand_in.refuse, stand_in.after = NAMED, 1
    identity = coding.turn()
    work()
    code_waiting(identity, coding)
    # A second wait after the command ran again: what the first attempt saw stays seen.
    stand_in.after = 2
    due(identity)
    work()
    task = row(identity)
    assert task["state"] == "queued", (task["state"], task["error"], trace(identity), stand_in.seen)
    assert trace(identity)["resume"]["carried"] == [str(unseen)], trace(identity)
    stand_in.refuse = None
    due(identity)
    work()
    task = row(identity)
    assert task["state"] == "completed", (task["error"], stand_in.seen, trace(identity))
    assert calls(identity) == [("lumen_computer_run", "completed")] * 4, calls(identity)
    told = [str(m["content"]) for m in stand_in.runs()[-1]["messages"] if m["role"] == "system"]
    assert any(str(unseen) in words for words in told), told


def test_a_code_turn_that_waited_is_told_of_a_change_older_than_the_steps_it_hears(coding, project_runtime,
                                                                                    monkeypatch):
    """Without its history it hears only the newest steps, and nothing else of its earlier words: the receipts name
    every change."""
    stand_in, create = coding.stand_in, {"title": "Einmal", "body": "x"}

    def script(value):
        results = sum(m["role"] == "tool" for m in value["messages"])
        words = server_words(value)
        if "is now started again" in words:
            # It never saw its earlier words: asked again, it would not write them byte for byte.
            again = not results and "lumen_notes_create" not in words
            return lumen_call(value, "lumen_notes_create", {**create, "body": "x, neu"}) if again else None
        if not results:
            return lumen_call(value, "lumen_notes_create", create)
        return ("glob", {"pattern": f"*{results}*"}) if results <= 41 else None

    stand_in.script, stand_in.refuse, stand_in.after = script, NAMED, 42
    with without_history(project_runtime, monkeypatch):
        identity = coding.turn("Lege eine Notiz an und sieh dich um")
        work()
        code_waiting(identity, coding)
        stand_in.refuse = None
        due(identity)
        work()
    completed(identity, coding)
    words = server_words(stand_in.runs()[-1])
    with connection() as db:
        made = db.execute("SELECT count(*) AS n FROM documents WHERE title=%s", (create["title"],)).fetchone()["n"]
        receipt = db.execute("SELECT id FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id",
                             (identity,)).fetchone()["id"]
    assert made == 1, f"her one request made the note {made} times: {words}"
    assert f"lumen_notes_create, receipt {receipt}" in words and "may be missing" in words, words
