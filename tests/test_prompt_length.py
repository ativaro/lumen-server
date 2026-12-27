"""An order or a question to Lumen has no length of its own. Every way in takes a text far above the old limit, a request
that weighs more than the server takes says so, a list carries only the beginning, and a run whose model cannot take the
text says that (`taskexec_engine::TOO_LONG`).
"""
import json
import re
import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import service_keys
import test_notification_actions as notices
from code_plans import encoded, node, plan
from database import connection
from gateway_app import app
from provider_wait_stand_in import provider
from test_auth import account
from test_chat import CHATS, group
from test_chat_lumen import person, show
from test_code_followups import prepared
from test_code_runtime_v3 import advance, entry, start
from test_own_model import SUMMARY, chat as own_chat, server, setup  # noqa: F401
from test_project_collections import create as project
from test_provider_wait import (NAMED, chat, coding, due, lumen_call, project_runtime, row, stand_in, waiting,  # noqa: F401
                                work, writes)
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_rust_mcp_paired import call, pair, post, value
from test_taskexec import submit

# Three times what the longest order was, and two bytes a character: a request weighs bytes.
LONG = 600_000
WHOLE = "ü" * LONG
HEAVY = "x" * (9 * 1024 * 1024)
TOO_HEAVY = ("Das ist zu groß für eine Anfrage an den Server (höchstens 8 MB). "
             "Teile den Text oder hänge ihn als Datei an.")
TOO_LONG = ("Das passt nicht in das gewählte Modell. Wähle ein Modell mit größerem Fenster, hänge lange Texte und Dateien "
            "als Verknüpfung an (die liest Lumen in Teilen) oder beginne ein neues Gespräch.")
# The sentence needs the shared engine to hand on the kind `long`; `ENGINE.diff` of this change adds it.
TOLD = '"long"' in (Path(__file__).parents[1] / "rust/shared/engine/src/response.rs").read_text()

pytestmark = pytest.mark.usefixtures("isolated_database")


def taken(response):
    assert response.status_code == 200, response.text[:500]
    return response.json()


def test_a_task_and_what_follows_it():
    owner, _ = account()
    task = taken(owner.post("/api/tasks", json=dict(prompt=WHOLE, idempotency_key=str(uuid4()))))
    assert task["prompt"] == WHOLE and task["title"] == "ü" * 100
    # The list carries the beginning; the task itself has it whole.
    listed = next(row for row in taken(owner.get("/api/tasks")) if row["id"] == task["id"])
    assert listed["prompt"] == "ü" * 2000
    assert taken(owner.get(f"/api/tasks/{task['id']}"))["prompt"] == WHOLE
    taken(owner.post(f"/api/tasks/{task['id']}/say", json=dict(text=WHOLE, key=str(uuid4()))))
    # „Erneut versuchen“ takes the whole order along.
    stopped = taken(owner.post(f"/api/tasks/{task['id']}/cancel", json={}))
    again = taken(owner.post(f"/api/tasks/{task['id']}/rerun",
                             json=dict(revision=stopped["revision"], request_id=str(uuid4()))))
    assert taken(owner.get(f"/api/tasks/{again['id']}"))["prompt"] == WHOLE
    # The list carries only the beginning of what was said along (above) and of the turns a repeat of a follow-up keeps.
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Antwort' WHERE id=%s", (again["id"],))
    follow = taken(owner.post("/api/tasks", json=dict(prompt=WHOLE, parent_id=again["id"], idempotency_key=str(uuid4()))))
    stopped = taken(owner.post(f"/api/tasks/{follow['id']}/cancel", json={}))
    repeated = taken(owner.post(f"/api/tasks/{follow['id']}/rerun",
                                json=dict(revision=stopped["revision"], request_id=str(uuid4()))))
    rows = owner.get("/api/tasks")
    listed = {row["id"]: row for row in taken(rows)}
    assert [said["text"] for said in listed[task["id"]]["said"]] == ["ü" * 2000]
    assert listed[repeated["id"]]["history_snapshot"][-1]["prompt"] == "ü" * 2000
    assert len(rows.content) < 100_000


def test_a_turn_of_a_code_project(code_runtime, monkeypatch):
    owner, _, _, base = prepared(monkeypatch)
    turn = taken(owner.post(base + "/turns", json=dict(entry_revision=1, prompt=WHOLE, session_id="ses_test",
                                                       idempotency_key=str(uuid4()))))
    assert turn["prompt"] == WHOLE
    # The list of turns is read every few seconds: it carries her words only where the conversation shows them from it.
    for state, shown in (("queued", WHOLE), ("running", ""), ("waiting_approval", ""), ("completed", ""),
                         ("cancelled", ""), ("failed", WHOLE), ("interrupted", WHOLE)):
        with connection() as db:
            db.execute("UPDATE tasks SET state=%s WHERE id=%s", (state, turn["id"]))
        [listed] = taken(owner.get(base + "/turns"))["items"]
        assert (listed["state"], listed["prompt"]) == (state, shown)


def test_a_code_project_hands_a_model_of_unknown_window_the_whole_text(coding):  # noqa: F811
    text = "Wort " * 300_000
    identity = coding.turn("Fasse das zusammen. " + text)
    work()
    assert row(identity)["state"] == "completed", row(identity)["error"]
    assert any(text.strip() in str(message["content"])
               for asked in coding.stand_in.runs() for message in asked["messages"])


def test_a_conversation_goes_on_after_a_refusal_in_words_the_engine_does_not_know(coding):  # noqa: F811
    state = coding.stand_in
    state.script = None
    # Nobody names this model's window. The provider takes 30,000 tokens and says so in words of its own.
    state.window = (30_000, 400, {"error": {"message": "The request cannot be processed.",
                                            "type": "invalid_request_error"}})
    # A first text is refused as the provider said it: there is nothing before it to shorten.
    identity = coding.turn("Lies. " + "Wort " * 40_000)
    work()
    assert row(identity)["state"] == "failed"
    assert [(refused, summary) for refused, summary in state.weighed if refused or summary] == [(True, False)]
    state.weighed.clear()
    text = "Wort " * 6_000
    for said in ("Eins. " + text, "Zwei. " + text, "Drei. " + text, "Und weiter?"):
        identity = coding.turn(said)
        work()
        assert row(identity)["state"] == "completed", (row(identity)["error"], state.weighed)
    # The conversation grew past the window: the engine shortened what came before and asked again.
    assert any(refused for refused, _ in state.weighed) and any(summary for _, summary in state.weighed)


def test_handing_it_to_another_computer():
    owner, _ = account()
    device = taken(owner.post("/api/devices", json=dict(name="Laptop")))
    task = taken(owner.post("/api/tasks", json=dict(prompt="Weiter", idempotency_key=str(uuid4()))))
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Antwort' WHERE id=%s", (task["id"],))
    task = taken(owner.get(f"/api/tasks/{task['id']}"))
    taken(owner.post(f"/api/tasks/{task['id']}/handoff", json=dict(
        revision=task["revision"], target=device["id"], checkpoint=WHOLE, idempotency_key=str(uuid4()))))
    assert [row["checkpoint"] for row in taken(owner.get("/api/tasks"))] == ["ü" * 2000]
    # The computer asks for what waits for it together with memory and notices: many long ones would end all of it.
    computer = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    [waiting] = taken(computer.get("/bridge/sync"))["tasks"]
    assert waiting["checkpoint"] == "ü" * 2000 and waiting["prompt"] == "Weiter"
    assert taken(computer.get(f"/bridge/tasks/{task['id']}/handoff"))["checkpoint"] == WHOLE


def test_an_order_from_a_paired_program(rust_server):
    owner, _ = account()
    device = pair(owner, ["tasks"])
    whole = "ж" * LONG  # escaped, each is six bytes on this way

    task = value(call(rust_server, device, "lumen_server_submit", dict(prompt=whole, idempotency_key=str(uuid4()))))
    assert value(call(rust_server, device, "lumen_server_task", dict(task_id=task["id"])))["prompt"] == whole
    assert value(call(rust_server, device, "lumen_server_routine_preview", dict(name="Lang", prompt=whole)))["next_runs"]
    # What it weighs is what arrives: 3 MB here, three times that where every sign is written as \uXXXX.
    assert value(call(rust_server, device, "lumen_server_routine_preview", dict(name="Lang", prompt="ж" * 1_500_000)))
    # An order inside an automation it prepares is the same order, and reading it answers it whole.
    flow = encoded(plan({"kind": "text", "text": "Zeile"}, node("ai", whole)))
    item = value(call(rust_server, device, "lumen_server_code_prepare",
                      dict(title="Lang", plan=flow, request_id=str(uuid4()))))
    read = call(rust_server, device, "lumen_server_code_read", dict(entry_id=item["id"]))
    assert read["isError"] is False and whole in read["content"][0]["text"], str(read)[:500]
    too_heavy = post(rust_server, device, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "lumen_server_submit", "arguments": dict(prompt=HEAVY, idempotency_key=str(uuid4()))}})
    assert too_heavy.status_code == 413, too_heavy.text[:500]


def test_a_routine_and_a_question_of_a_project():
    owner, _ = account()
    for path in ("/api/routines/preview", "/api/routines"):
        taken(owner.post(path, json=dict(name="Lang", kind="assistant", prompt=WHOLE)))
    held = project(owner)
    asked = taken(owner.post(f"/api/project-collections/{held['id']}/questions", json=dict(
        request_id=str(uuid4()), revision=held["revision"], question=WHOLE, project_chat=True, sources=[])))
    assert asked["task"]["prompt"] == WHOLE


def test_a_question_from_a_chat_and_from_the_inbox():
    anna, ben = person("Anna"), person("Ben")
    chat = group(anna, ben)
    taken(anna.client.post(f"{CHATS}/{chat}/lumen", json=dict(key=str(uuid4()), prompt=WHOLE + "\n\n(Im Chat.)")))
    # The chat page is read again and again: it carries the beginning of a question, its conversation the whole.
    assert [run["question"] for run in show(anna, chat)["runs"]] == ["ü" * 2000 + "…"]
    taken(anna.client.post("/api/inbox/chat", json=dict(area="preferences", operation_id=str(uuid4()), prompt=WHOLE)))


def test_an_answer_to_what_lumen_asked_and_the_audio_studio():
    owner, user = account()
    _, notice = notices.question(owner, user)
    taken(owner.post(f"/api/notifications/{notice['id']}/reply", json=dict(
        revision=notice["state_revision"], text=WHOLE, request_id=str(uuid4()))))
    script = taken(owner.post("/api/media/script", json=dict(
        mode="meeting", text=WHOLE, instruction=WHOLE, idempotency_key=str(uuid4()))))
    assert taken(owner.get(f"/api/tasks/{script['id']}"))["prompt"].count(WHOLE) == 2


def test_a_saved_tool_its_goal_and_its_input():
    owner, _ = account()
    rules = json.dumps(dict(input="Text", output="Kurz", rules=[WHOLE]))
    saved = taken(owner.post("/api/code-library", json=dict(kind="tool", title="Lang", definition=dict(prompt=WHOLE))))
    ran = taken(owner.post(f"/api/code-library/{saved['id']}/runs",
                           json=dict(idempotency_key=str(uuid4()), input=WHOLE)))
    assert ran["prompt"].count(WHOLE) == 2
    taken(owner.post(f"/api/code-library/{saved['id']}/tool-test",
                     json=dict(spec=rules, input=WHOLE, idempotency_key=str(uuid4()))))
    for definition in (dict(prompt=WHOLE), dict(tool_spec=rules)):
        taken(owner.post("/api/code-library", json=dict(kind="tool", title="Lang", definition=definition)))
    taken(owner.post("/api/code-library/creation-plan", json=dict(goal=WHOLE, idempotency_key="goal")))
    taken(owner.post("/api/code-library/block-proposal", json=dict(request=WHOLE, idempotency_key=str(uuid4()))))


@pytest.mark.parametrize("kind", ["ai", "agent"])
def test_the_order_and_the_text_of_an_automation_step(kind):
    owner, user = account()
    order, text = "Ordne. " + "o" * LONG, "Lies. " + "l" * LONG
    item = entry(owner, plan({"kind": "text", "blocks": [{"kind": "text", "text": text}]}, node(kind, order)))
    url, run, _ = start(owner, item)
    run = advance(owner, url, advance(owner, url, run))
    with connection(user["id"]) as db:
        [task] = db.execute("SELECT prompt FROM tasks").fetchall()
    assert order in task["prompt"] and text in task["prompt"]


def prompts(user):
    with connection(user["id"]) as db:
        return [r["prompt"] for r in db.execute("SELECT prompt FROM tasks ORDER BY created")]


def finished(user, run, step, state="completed", result="", error=""):
    """The model's run of a step of an automation ends like this."""
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET state=%s,result=%s,error=%s WHERE id=%s",
                   (state, result, error, run["value"]["steps"][step]["task_id"]))


@pytest.mark.parametrize("kind", ["ai", "agent"])
def test_a_step_gets_every_text_once_however_long_and_says_why_it_failed(kind):
    owner, user = account()
    typed, answer = "Lies. " + "l" * LONG, "Antwort: " + "a" * LONG
    item = entry(owner, plan({"kind": "text", "blocks": [{"kind": "text", "text": typed}]},
                             node(kind, "Ordne."), node("ai", "Kurz fassen.")))
    url, run, _ = start(owner, item)
    run = advance(owner, url, advance(owner, url, run))
    assert [prompt.count(typed) for prompt in prompts(user)] == [1]
    finished(user, run, 1, result=json.dumps(dict(text=answer)) if kind == "ai" else answer)
    run = advance(owner, url, advance(owner, url, run))
    assert run["state"] == "running", run["value"]["steps"]
    # A step is given what the one before hands on, not beside it what the source held.
    assert (prompts(user)[-1].count(answer), prompts(user)[-1].count(typed)) == (1, 0)
    finished(user, run, 2, state="failed", error=TOO_LONG)
    run = advance(owner, url, run)
    assert (run["state"], run["value"]["steps"][2]["error"]) == ("failed", TOO_LONG)


@pytest.mark.parametrize("kind", ["ai", "agent"])
def test_a_step_that_failed_without_a_word_keeps_the_general_sentence(kind):
    owner, user = account()
    item = entry(owner, plan({"kind": "text", "text": "Zeile"}, node(kind, "Ordne.")))
    url, run, _ = start(owner, item)
    run = advance(owner, url, advance(owner, url, run))
    finished(user, run, 1, state="failed", error="" if kind == "ai" else TOO_LONG)
    run = advance(owner, url, run)
    assert run["value"]["steps"][1]["error"] == ("KI-Schritt fehlgeschlagen oder gestoppt." if kind == "ai" else TOO_LONG)


def test_a_loop_takes_lines_of_any_length_and_says_how_many_it_takes():
    owner, _ = account()

    def looped(text):
        body, end = node("filter_text", ""), node("end_each")
        loop = node("for_each", dict(nodes=[body["id"]], end=end["id"]))
        end["config"] = loop["id"]
        url, run, _ = start(owner, entry(owner, plan({"kind": "text", "text": text}, loop, body, end)))
        while run["state"] == "running":
            run = advance(owner, url, run)
        return run

    text = "x" * LONG + "\nkurz"
    run = looped(text)
    assert (run["state"], run["value"]["text"]) == ("completed", text), [s["error"] for s in run["value"]["steps"]]
    run = looped("Zeile\n" * 21)
    assert run["state"] == "failed" and [s["error"] for s in run["value"]["steps"] if s["error"]] == [
        "Eine Wiederholung nimmt höchstens 20 Textzeilen. Bitte vorher filtern oder zusammenfassen."]


def test_a_step_in_a_repetition_is_given_its_line_alone_and_once():
    owner, user = account()
    lines = ["Erste " + "e" * LONG, "Zweite " + "z" * LONG]
    ask, end = node("ai", "Kurz."), node("end_each")
    loop = node("for_each", dict(nodes=[ask["id"]], end=end["id"]))
    end["config"] = loop["id"]
    blocks = [{"kind": "text", "text": line} for line in lines]
    url, run, _ = start(owner, entry(owner, plan({"kind": "text", "blocks": blocks}, loop, ask, end)))
    # The start, the repetition, its step for the first line.
    run = advance(owner, url, advance(owner, url, advance(owner, url, run)))
    [asked] = prompts(user)
    assert [asked.count(line) for line in lines] == [1, 0]


def test_the_input_of_an_automation_typed_in_its_start_and_at_the_run():
    owner, user = account()
    typed_text, order, given = "t" * LONG, "Ordne. " + "o" * LONG, "Lies. " + "l" * LONG
    typed = entry(owner, plan({"kind": "text", "text": typed_text}, node("ai", "Kurz fassen")))
    url, run, _ = start(owner, typed)
    advance(owner, url, advance(owner, url, run))
    old = taken(owner.post("/api/code-library", json=dict(kind="automation", title="Alt", definition=dict(flow=json.dumps(
        dict(version=2, nodes=[node("manual"), node("ai", order)]))))))
    url = f"/api/code-library/{old['id']}/block-runs"
    run = taken(owner.post(url, json=dict(revision=1, testing=False, input=given, idempotency_key="alt")))
    advance(owner, url, advance(owner, url, run))
    with connection(user["id"]) as db:
        first, second = [r["prompt"] for r in db.execute("SELECT prompt FROM tasks ORDER BY created")]
    assert typed_text in first and order in second and given in second
    # A flow of the earlier format hands a long answer on too, and names why a step failed.
    old = taken(owner.post("/api/code-library", json=dict(kind="automation", title="Alt2", definition=dict(flow=json.dumps(
        dict(version=2, nodes=[node("manual"), node("ai", "Eins"), node("ai", "Zwei")]))))))
    url = f"/api/code-library/{old['id']}/block-runs"
    run = taken(owner.post(url, json=dict(revision=1, testing=False, input="Zeile", idempotency_key="alt2")))
    run = advance(owner, url, advance(owner, url, run))
    finished(user, run, 1, result=given)
    run = advance(owner, url, advance(owner, url, run))
    assert run["value"]["steps"][1]["output"] == given and given in prompts(user)[-1], run["value"]["steps"]
    finished(user, run, 2, state="failed", error=TOO_LONG)
    run = advance(owner, url, run)
    assert (run["state"], run["value"]["steps"][2]["error"]) == ("failed", TOO_LONG)


def test_a_request_heavier_than_the_server_takes_says_so(rust_server):
    owner, _ = account()
    held = project(owner)
    task = taken(owner.post("/api/tasks", json=dict(prompt="Kurz", idempotency_key=str(uuid4()))))
    for path, body in (
        ("/api/tasks", dict(prompt=HEAVY, idempotency_key=str(uuid4()))),
        (f"/api/tasks/{task['id']}/say", dict(text=HEAVY, key=str(uuid4()))),
        ("/api/routines", dict(name="Schwer", kind="assistant", prompt=HEAVY)),
        (f"/api/project-collections/{held['id']}/questions", dict(
            request_id=str(uuid4()), revision=held["revision"], question=HEAVY, project_chat=True, sources=[])),
        ("/api/code-library/creation-plan", dict(goal=HEAVY, idempotency_key="heavy")),
    ):
        # Over a real socket: the sentence has to arrive although the server answers a request it does not take.
        response = rust_server.post(path, headers=auth(owner), json=body)
        assert response.status_code == 413 and response.json()["detail"] == TOO_HEAVY, (path, response.text[:500])


def test_an_order_the_model_writes_itself_arrives_whole(stand_in, rust_server):  # noqa: F811
    client, user = account()
    service_keys.store_provider(user["id"], dict(provider="warte", api_key="synthetic-only-key",
                                                 base_url=f"{stand_in.origin}/v1", model="warte/warte"))
    order = "o" * LONG
    wake = dict(action="set", titel="Später", auftrag=order, every={"minutes": 60})
    stand_in.script = lambda value: (None if any(m["role"] == "tool" for m in value["messages"])
                                     else lumen_call(value, "lumen_wake", wake))
    submit(client, "Erinnere dich später daran.", tools=True)
    work()
    with connection() as db:
        assert [r["prompt"] for r in db.execute("SELECT prompt FROM routines WHERE user_id=%s", (user["id"],))] == [order]


@pytest.mark.parametrize("named", ["own-address", "built-in"])
def test_a_model_whose_window_nobody_names_gets_the_whole_text(stand_in, rust_server, named):  # noqa: F811
    client, user = account()
    chosen = (dict(provider="warte", base_url=f"{stand_in.origin}/v1", model="warte/warte") if named == "own-address"
              else dict(provider="openrouter", base_url="", model="openrouter/lumen/from-tomorrow"))
    service_keys.store_provider(user["id"], dict(api_key="synthetic-only-key", **chosen))
    # 1.5 million characters, far above what the engine takes for the window of a model it does not know.
    text = "Wort " * 300_000
    identity = submit(client, "Fasse das zusammen. " + text, tools=True)
    work()
    assert row(identity)["state"] == "completed", row(identity)["error"]
    [asked] = stand_in.runs()
    assert any(text.strip() in str(message["content"]) for message in asked["messages"])


@pytest.mark.skipif(not TOLD, reason="the shared engine does not hand on that a text did not fit (ENGINE.diff)")
@pytest.mark.parametrize("refusal", [
    (400, {"error": {"message": "maximum context length", "type": "invalid_request_error",
                     "code": "context_length_exceeded"}}),
    (413, {"error": {"message": "Request too large", "type": "request_too_large"}}),
])
def test_a_model_that_cannot_take_the_text_is_told_so(stand_in, rust_server, refusal):  # noqa: F811
    client, user = account()
    service_keys.store_provider(user["id"], dict(provider="warte", api_key="synthetic-only-key",
                                                 base_url=f"{stand_in.origin}/v1", model="warte/warte"))
    # The model takes no request above 30,000 tokens, and writes the summary the engine asks for when it shortens.
    stand_in.window = (30_000, *refusal)
    identity = submit(client, "Fasse das zusammen. " + "Wort " * 60_000, tools=True)
    work()
    assert (row(identity)["state"], row(identity)["error"]) == ("failed", TOO_LONG)


@pytest.mark.skipif(not TOLD, reason="the shared engine does not hand on that a text did not fit (ENGINE.diff)")
def test_an_own_model_with_a_small_window_is_told_so(own_chat):  # noqa: F811
    own_chat.server.enforce = True
    own_chat.server.script = lambda value: SUMMARY if "summarize the conversation above" in json.dumps(
        value["messages"][-1:]) else None
    setup(own_chat)
    identity = submit(own_chat.client, "Fasse das zusammen. " + "Wort " * 60_000, tools=True)
    work()
    assert (row(identity)["state"], row(identity)["error"]) == ("failed", TOO_LONG)


# What the person wrote and no model has read yet: word for word in the request the model answers, or the run says that it
# does not fit. The engine shortens such a message like any other (`lumen-continuity-v2.mjs`).
TOO_BIG = {"error": {"message": "maximum context length", "type": "invalid_request_error",
                     "code": "context_length_exceeded"}}


def lines(chars, tag="Z"):
    return "".join(f"[{tag}{number:05d}] alpha bravo charlie delta echo foxtrot golf hotel.\n"
                   for number in range(chars // 64))


def read_whole(value, text):
    said = json.dumps(value["messages"])
    return all(mark in said for mark in re.findall(r"\[\w\d{5}\]", text))


def read_once(value, text):
    """Whole, and not twice: a text in the request a second time takes its room a second time."""
    said = json.dumps(value["messages"])
    return all(said.count(mark) == 1 for mark in re.findall(r"\[\w\d{5}\]", text))


def model_of(user, stand_in, window, named=True, output=4_000):  # noqa: F811
    """Her model at a provider with a built-in address: it takes no request above `window` tokens and writes summaries.
    `named`: the engine knows the window, and shortens before it asks."""
    model = "openrouter/lumen/from-tomorrow"
    info = dict(model_info=dict(id=model, name="From tomorrow", limit=dict(context=window, output=output))) if named else {}
    service_keys.store_provider(user["id"], dict(provider="openrouter", api_key="synthetic-only-key", base_url="",
                                                 model=model, **info))
    stand_in.window = (window, 400, TOO_BIG)


@pytest.mark.parametrize("chars,named,fits", [(19_000, True, True), (76_000, True, True), (140_000, True, False),
                                              (140_000, False, False)],
                         ids=["19k", "76k", "140k", "140k-window-unnamed"])
def test_a_long_order_is_read_whole_or_the_run_says_so(chat, chars, named, fits):  # noqa: F811
    client, user, stand_in = chat
    model_of(user, stand_in, 32_000, named)
    order = lines(chars)
    identity = submit(client, "Fasse das zusammen.\n" + order, tools=True)
    work()
    task = row(identity)
    if fits:
        assert task["state"] == "completed", task["error"]
        assert stand_in.runs() and all(read_whole(value, order) for value in stand_in.runs()), stand_in.weighed
    else:
        assert (task["state"], task["error"]) == ("failed", TOO_LONG), stand_in.weighed
    # From 76,000 characters on the engine shortens at this window, and it goes in no circle of that and refusing.
    assert any(summary for _, summary in stand_in.weighed) == (chars > 19_000), stand_in.weighed
    assert len(stand_in.weighed) <= 6, stand_in.weighed


def test_the_orders_of_a_code_conversation_are_read_whole(coding):  # noqa: F811
    state = coding.stand_in
    model_of(coding.user, state, 32_000)
    # A later order comes after a tool step of the earlier one; each writes a file and is read again after that.
    for tag, chars in (("A", 76_000), ("B", 76_000)):
        order, step = lines(chars, tag), [writes]
        state.script = lambda value: step.pop()(dict(value, messages=[])) if step else None
        asked = len(state.runs())
        identity = coding.turn("Lies.\n" + order)
        work()
        assert row(identity)["state"] == "completed", (row(identity)["error"], state.weighed)
        requests = state.runs()[asked:]
        # The model reads it whole before its first answer. What the engine shortens after that, it shortens as
        # in any long run.
        assert len(requests) == 2 and read_once(requests[0], order), state.weighed
    identity = coding.turn("Lies.\n" + lines(140_000, "C"))
    work()
    assert (row(identity)["state"], row(identity)["error"]) == ("failed", TOO_LONG), state.weighed
    # The conversation goes on.
    identity = coding.turn("Und weiter?")
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], state.weighed)
    assert "[C01000]" not in json.dumps(state.runs()[-1]["messages"])


def test_an_order_stands_in_a_request_once(coding):  # noqa: F811
    state = coding.stand_in
    model_of(coding.user, state, 32_000)
    state.script = None
    identity = coding.turn("Hallo")
    work()
    # A shortening before the first answer carries a text of this size along word for word.
    for tag, chars in (("A", 19_000), ("B", 40_000), ("C", 52_000)):
        order, asked = lines(chars, tag), len(state.runs())
        identity = coding.turn("Lies.\n" + order)
        work()
        assert row(identity)["state"] == "completed", (tag, row(identity)["error"], state.weighed)
        requests = state.runs()[asked:]
        assert requests and all(read_once(value, order) for value in requests), (tag, state.weighed)
    assert any(summary for _, summary in state.weighed)


@pytest.mark.parametrize("chars,files", [(19_000, 3), (76_000, 5)], ids=["19k", "76k"])
def test_after_a_long_order_a_tool_result_still_arrives_whole(coding, chars, files):  # noqa: F811
    state = coding.stand_in
    model_of(coding.user, state, 32_000)
    state.script = None
    identity = coding.turn("Lies.\n" + lines(12_000, "E"))
    work()
    assert row(identity)["state"] == "completed", row(identity)["error"]
    for number in range(files):
        (coding.folder / f"akte-{number}.txt").write_text(lines(12_000, "F") + f"ENDE-AKTE-{number}\n")
    seen, reads = set(), []

    def read(value):
        """The model reads each file until its last line has reached it."""
        shown = json.dumps([m["content"] for m in value["messages"] if m["role"] == "tool"])
        seen.update(number for number in range(files) if f"ENDE-AKTE-{number}" in shown)
        left = [number for number in range(files) if number not in seen]
        if not left or len(reads) >= 3 * files:
            return None
        reads.append(left[0])
        tool = next(t["function"] for t in value["tools"] if t["function"]["name"] == "read")
        path = "filePath" if "filePath" in tool["parameters"]["properties"] else "path"
        return "read", {path: f"akte-{left[0]}.txt"}

    state.script = read
    order, asked = lines(chars, "A"), len(state.runs())
    identity = coding.turn("Lies.\n" + order)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], state.weighed)
    assert seen == set(range(files)), (seen, reads, state.weighed)
    assert read_once(state.runs()[asked], order), state.weighed


def test_what_is_put_back_is_not_asked_for_on_top(chat):  # noqa: F811
    client, user, stand_in = chat
    # A provider that counts the asked answer length into the window, and a model that may answer at length.
    model_of(user, stand_in, 64_000, output=32_000)
    stand_in.whole = True
    stand_in.script = lambda value: (None if any(m["role"] == "tool" for m in value["messages"])
                                     else lumen_call(value, "lumen_notes_search", {"query": "Rechnung"}))
    order = lines(170_000)
    identity = submit(client, "Lies.\n" + order, tools=True)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], stand_in.weighed)


def test_an_order_that_fits_alone_is_read_whole_after_a_long_history(coding):  # noqa: F811
    state = coding.stand_in
    model_of(coding.user, state, 64_000)
    state.script = None
    for tag, chars in (("A", 100_000), ("B", 120_000)):
        order = lines(chars, tag)
        identity = coding.turn("Lies.\n" + order)
        work()
        assert row(identity)["state"] == "completed", (row(identity)["error"], state.weighed)
        assert read_whole(state.runs()[-1], order), state.weighed
    assert any(summary for _, summary in state.weighed)


@pytest.mark.parametrize("window,chars,more_chars", [(64_000, 76_000, 140_000), (32_000, 19_000, 40_000)],
                         ids=["140k", "40k"])
def test_what_she_says_while_a_run_works_is_read_whole(chat, window, chars, more_chars):  # noqa: F811
    client, user, stand_in = chat
    model_of(user, stand_in, window)
    order, more, said = lines(chars), lines(more_chars, "S"), []

    def speak(value):
        if said:
            return None
        said.append(client.post(f"/api/tasks/{identity}/say", json=dict(key="k1", text=more)).status_code)
        time.sleep(1.5)  # the run hands it to its engine meanwhile
        return lumen_call(value, "lumen_notes_search", {"query": "Rechnung"})

    stand_in.script = speak
    identity = submit(client, "Lies.\n" + order, tools=True)
    work()
    assert said == [200] and row(identity)["state"] == "completed", (said, row(identity)["error"], stand_in.weighed)
    assert any(summary for _, summary in stand_in.weighed) and read_once(stand_in.runs()[-1], more), stand_in.weighed


def test_a_long_order_is_still_whole_after_the_run_has_waited(chat):  # noqa: F811
    client, user, stand_in = chat
    model_of(user, stand_in, 32_000)
    order = lines(76_000)
    # The engine shortens, and the request for the answer is refused for now: the run goes on in another engine.
    stand_in.refuse, stand_in.after = NAMED, 0
    identity = submit(client, "Lies.\n" + order, tools=True)
    work()
    waiting(identity, stand_in)
    stand_in.refuse = None
    due(identity)
    asked = len(stand_in.runs())
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], stand_in.weighed)
    requests = stand_in.runs()[asked:]
    assert any(summary for _, summary in stand_in.weighed), stand_in.weighed
    assert requests and all(read_whole(value, order) for value in requests), stand_in.weighed


def test_a_long_order_the_provider_never_took_is_still_owed(chat):  # noqa: F811
    client, user, stand_in = chat
    model_of(user, stand_in, 32_000, named=False)
    limit, stand_in.window = stand_in.window, None
    order = lines(140_000)
    # Refused for now before anything was shortened: the run goes on in another engine, and only there the order turns
    # out to be too much. An answer without it would be no answer to it.
    stand_in.refuse, stand_in.after = NAMED, 0
    identity = submit(client, "Lies.\n" + order, tools=True)
    work()
    waiting(identity, stand_in)
    stand_in.refuse, stand_in.window = None, limit
    due(identity)
    work()
    assert (row(identity)["state"], row(identity)["error"]) == ("failed", TOO_LONG), stand_in.weighed


def test_a_pause_before_the_first_answer_keeps_what_only_the_summary_carried(coding):  # noqa: F811
    state = coding.stand_in
    model_of(coding.user, state, 32_000)
    state.script = None
    identity = coding.turn("Lies.\n" + lines(12_000, "E"))
    work()
    order = lines(40_000, "A")
    # Shortened, and the request for the answer is refused for now: the run goes on in another engine, which shortens
    # once more, and that does not carry the earlier summary's own words on.
    state.refuse, state.after = NAMED, 0
    identity = coding.turn("Lies.\n" + order)
    work()
    assert row(identity)["state"] == "queued", (row(identity)["state"], row(identity)["error"], state.seen)
    state.refuse = None
    due(identity)
    asked, weighed = len(state.runs()), len(state.weighed)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], state.weighed)
    assert any(summary for _, summary in state.weighed[weighed:]), state.weighed
    requests = state.runs()[asked:]
    assert requests and all(read_once(value, order) for value in requests), state.weighed
