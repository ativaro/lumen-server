"""Chosen stored content has no length of its own (only the weight of a request to the server holds), a run whose
conversation the engine shortened says so on its result, and an order stands in a request once."""
import re
import sys
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

import native_worker
import service_keys
from accounts import no_quiet
from code_plans import node, plan
from database import connection
from native_tool import reader_launcher
from test_auth import account
from test_chat import group
from test_chat_lumen import asks_alone, person, show
from test_code_runtime_v3 import advance, entry, start
from test_prompt_length import TOO_BIG, lines, model_of, read_once
from test_provider_wait import (NAMED, chat, coding, due, lumen_call, project_runtime, row, stand_in,  # noqa: F401
                                waiting, work)
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_rust_routine_tools import made
from test_taskexec import submit

TOO_HEAVY = ("Die gewählten Inhalte sind zusammen größer als 8 MB. Bitte weniger auswählen oder als Verknüpfung "
             "hinzufügen.")
TOO_LONG = ("Das passt nicht in das gewählte Modell. Wähle ein Modell mit größerem Fenster, hänge lange Texte und Dateien "
            "als Verknüpfung an (die liest Lumen in Teilen) oder beginne ein neues Gespräch.")
TOO_LONG_WHOLE = ("Das passt nicht in das gewählte Modell. Wähle ein Modell mit größerem Fenster oder gib weniger "
                  "Inhalt mit.")
CARRIED = ("Mit den früheren Inhalten dieses Gesprächs sind es mehr als 8 MB. Beginne ein neues Gespräch oder hänge "
           "Inhalte als Verknüpfung an.")

pytestmark = pytest.mark.usefixtures("isolated_database")


def note(client, text, title="Lang"):
    response = client.post("/api/documents", json=dict(title=title, body=text, ai_allowed=True))
    assert response.status_code == 200, response.text[:500]
    return dict(id=response.json()["id"], kind="note", revision=response.json()["revision"], mode="copy")


def file(client, text, name="lang.txt", mime="text/plain"):
    data = text if isinstance(text, bytes) else text.encode()
    begun = client.post(f"/api/drive/uploads/{uuid4()}", json=dict(
        name=name, size=len(data), sha256=sha256(data).hexdigest(), mime=mime))
    assert begun.status_code == 200, begun.text
    path = "/api/drive/uploads/" + begun.json()["id"]
    for offset in range(0, len(data), 4 << 20):
        sent = client.put(f"{path}?offset={offset}", content=data[offset:offset + (4 << 20)],
                          headers={"Content-Type": "application/octet-stream"})
        assert sent.status_code == 200, sent.text
    saved = client.post(path + "/finish", json={})
    assert saved.status_code == 200, saved.text[:500]
    return dict(id=saved.json()["id"], kind="file", revision=saved.json()["version"], mode="copy")


def missing(text, given):
    return [line for line in text.splitlines()[::50] if line not in given]


@pytest.mark.parametrize("tools", [True, False])
def test_chosen_content_is_given_whole_however_long(monkeypatch, tmp_path, tools):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    noted, filed, picked = lines(90_000, "N"), lines(200_000, "D"), lines(70_000, "K")
    referenced = lines(100_000, "R")
    attachments = [note(owner, noted), file(owner, filed), {**file(owner, referenced, "bezug.txt"), "mode": "reference"}]
    seen = []
    monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress: seen.append(context) or "Gut")
    identity = submit(owner, "Fasse das zusammen.", tools=tools, attachments=attachments,
                      context_ids=[note(owner, picked, "Gewählt")["id"]])
    native_worker.execute(identity)
    task = row(identity)
    assert task["state"] == "completed", task["error"]
    [given] = seen
    assert not missing(noted, given) and not missing(filed, given) and not missing(picked, given)
    # What is linked is read in parts where the run has tools for that, and whole where it has none.
    assert (not missing(referenced, given)) is not tools, given.count("[R")
    assert "Partial source" not in given
    # A list carries the beginning of what was taken along; the task itself has it whole.
    [listed] = [entry for entry in owner.get("/api/tasks").json() if entry["id"] == identity]
    assert max(len(ref.get("text", "")) for ref in listed["attachments"]) == 2000
    assert max(len(ref.get("text", "")) for ref in owner.get(f"/api/tasks/{identity}").json()["attachments"]) > 100_000


def test_more_than_a_request_takes_is_refused_and_says_so(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    # Each half fits, both together do not; neither does one file that is more alone.
    halves = [file(owner, "x" * 79 + "\n" + lines(4_600_000, key), f"{key}.txt") for key in "HZ"]
    one = [file(owner, lines(9_500_000, "E"), "eins.txt")]
    for attachments in (halves, one):
        response = owner.post("/api/tasks", json=dict(prompt="Kurz", attachments=attachments,
                                                      idempotency_key=str(uuid4())))
        assert (response.status_code, response.json().get("detail")) == (413, TOO_HEAVY), response.text[:500]


def test_a_run_without_tools_says_why_it_cannot_take_a_linked_file(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    linked = {**file(owner, lines(9_500_000, "E")), "mode": "reference"}
    identity = submit(owner, "Kurz", tools=False, attachments=[linked])
    native_worker.execute(identity)
    assert (row(identity)["state"], row(identity)["error"]) == (
        "failed", "Die Auswahl ist größer als 8 MB. Bitte weniger Inhalte auswählen.")


@pytest.mark.parametrize("added", ["a copy", "a note"])
def test_what_a_conversation_carries_along_is_weighed_when_it_is_sent(monkeypatch, tmp_path, added):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress: "Gut")

    def sent(prompt, **fields):
        return owner.post("/api/tasks", json=dict(prompt=prompt, idempotency_key=str(uuid4()), **fields))

    held = file(owner, lines(8_700_000, "A"), "A.txt")
    first = submit(owner, "Eins.", tools=False, attachments=[held])
    native_worker.execute(first)
    assert row(first)["state"] == "completed", row(first)["error"]
    more = (dict(context_ids=[note(owner, "\u20ac" * 200_000, "B")["id"]]) if added == "a note"
            else dict(attachments=[file(owner, lines(900_000, "B"), "B.txt")]))
    refused = sent("Zwei.", parent_id=first, **more)
    assert (refused.status_code, refused.json().get("detail")) == (413, CARRIED), refused.text[:500]
    # Nothing of it was taken up: the conversation goes on.
    second = submit(owner, "Drei.", tools=False, parent_id=first)
    native_worker.execute(second)
    assert row(second)["state"] == "completed", row(second)["error"]
    if added == "a copy":
        # The way out: what was held as a copy becomes a link, and there is room again.
        linked = sent("Vier.", parent_id=second, attachments=[{**held, "mode": "reference"}, *more["attachments"]])
        assert linked.status_code == 200, linked.text[:500]
        return
    # A note that grew after it was taken along: the run says what the conversation holds, and the way out.
    small = note(owner, lines(100_000, "C"), "C")
    third = submit(owner, "Fünf.", tools=False, parent_id=second, context_ids=[small["id"]])
    owner.patch(f"/api/documents/{small['id']}", json=dict(
        revision=small["revision"], title="C", body="\U0001F600" * 200_000)).raise_for_status()
    native_worker.execute(third)
    assert (row(third)["state"], row(third)["error"]) == ("failed", CARRIED)


@pytest.mark.parametrize("sections", ["all", "the first"])
def test_a_copy_takes_what_is_prepared_and_reads_only_the_rest(monkeypatch, tmp_path, sections):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    text = lines(150_000, "I")
    ref = file(owner, text)
    for offset in (0, 60_000, 120_000) if sections == "all" else (0,):
        assert native_worker.document_prepare(ref["id"], offset), offset
    if sections == "all":
        # Without a reader on the server: what is prepared needs none.
        monkeypatch.setenv("LUMEN_DOCUMENT_BIN", str(tmp_path / "no-reader"))
    response = owner.post("/api/tasks", json=dict(prompt="Lies.", attachments=[ref], idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text[:500]
    [copy] = owner.get(f"/api/tasks/{response.json()['id']}").json()["attachments"]
    assert copy["text"] == text, (len(copy["text"]), len(text))


def test_a_long_pdf_is_read_on_from_its_last_prepared_page(monkeypatch, tmp_path):
    from test_taskexec_tools import long_pdf

    monkeypatch.setattr(sys, "executable", str(Path(sys.prefix) / "bin/python"))
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    positions = tmp_path / "positions"
    # The reader is told the page it starts at; 0 is the beginning.
    monkeypatch.setenv("LUMEN_READER_SANDBOX", str(reader_launcher(tmp_path / "reader.py",
        before=f'import json\nopen({str(positions)!r}, "a").write(json.loads(sys.argv[2])["argv"][-1] + "\\n")')))
    owner, _ = account()
    data = long_pdf()

    def copied(prepare):
        ref = file(owner, data, "Part.pdf" if prepare else "Long.pdf", "application/pdf")
        if prepare:
            assert native_worker.document_prepare(ref["id"], 0)
        positions.write_text("")
        response = owner.post("/api/tasks", json=dict(prompt="Lies.", attachments=[ref], idempotency_key=str(uuid4())))
        assert response.status_code == 200, response.text[:500]
        [copy] = owner.get(f"/api/tasks/{response.json()['id']}").json()["attachments"]
        return copy["text"], positions.read_text().split()

    whole, begun = copied(False)
    assert begun == ["0"] and len(whole) > 60_000 and "Page 30 line 59" in whole, (begun, len(whole))
    joined, begun = copied(True)
    assert joined == whole, (len(joined), len(whole))
    assert len(begun) == 1 and int(begun[0]) > 0, begun


@pytest.mark.parametrize("way", ["read", "prepared"])
def test_a_page_that_could_not_be_read_is_named_where_it_is_missing(monkeypatch, tmp_path, way):
    monkeypatch.setattr(sys, "executable", str(Path(sys.prefix) / "bin/python"))
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    # Stands in for the reader: of three pages the second cannot be read.
    monkeypatch.setenv("LUMEN_READER_SANDBOX", str(reader_launcher(tmp_path / "gap.py", before=(
        'import json\n'
        'if os.pread(0, 4, 0) == b"GAPS":\n'
        '    print(json.dumps({"info": {"pages": 3}}))\n'
        '    for n in (1, 2, 3):\n'
        '        print(json.dumps({"unread": n} if n == 2 else\n'
        '                         {"text": f"Page {n}\\nWort{n}\\n", "location": {"page": n}, "method": "ocr"}))\n'
        '    sys.exit(0)'))))
    owner, _ = account()
    scan = file(owner, "GAPS scan", "Scan.pdf", "application/pdf")
    if way == "prepared":
        assert native_worker.document_prepare(scan["id"], 0)
    response = owner.post("/api/tasks", json=dict(prompt="Lies.", attachments=[scan], idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text[:500]
    [copy] = owner.get(f"/api/tasks/{response.json()['id']}").json()["attachments"]
    assert copy["text"] == "Page 1\nWort1\n[Page 2 could not be read.]\nPage 3\nWort3\n"
    assert copy["evidence"]["pages_unreadable"] == [2]
    # An automation that reads the file is told the same.
    ref = dict(kind="file", id=scan["id"], revision=scan["revision"], mode="reference")
    url, run, _ = start(owner, entry(owner, plan(None, node("read_file", ref))))
    while run["state"] == "running":
        run = advance(owner, url, run)
    assert run["state"] == "completed", [step["error"] for step in run["value"]["steps"]]
    assert run["value"]["text"] == copy["text"], run["value"]["text"]


def test_a_long_list_is_cut_before_it_reaches_the_server_process(monkeypatch, tmp_path, rust_server):  # noqa: F811
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    ref = file(owner, lines(5_000_000, "M"))
    for number in range(10):
        response = owner.post("/api/tasks", json=dict(prompt=f"Auftrag {number}", attachments=[ref],
                                                      idempotency_key=str(uuid4())))
        assert response.status_code == 200, response.text[:500]

    # Test builds prove every row of a page against the row reader, which loads one whole text after the other
    # (`LUMEN_TEST_TASK_PAGE`, scripts/test-server.sh): up to 30 MB. Here the list alone is measured. Off in both
    # places: with the next request the gateway route (conftest) hands this environment on to the server.
    monkeypatch.delenv("LUMEN_TEST_TASK_PAGE", raising=False)
    rust_server.rust_env.pop("LUMEN_TEST_TASK_PAGE", None)
    rust_server.rust_restart()

    def memory(name):
        status = Path(f"/proc/{rust_server.rust_pid()}/status").read_text()
        return int(re.search(rf"{name}:\s+(\d+) kB", status)[1])

    assert owner.get("/api/tasks").status_code == 200  # the server is up and its pools are warm
    Path(f"/proc/{rust_server.rust_pid()}/clear_refs").write_text("5")
    before = memory("VmRSS")
    listed = owner.get("/api/tasks")
    assert listed.status_code == 200 and len(listed.json()) == 10
    assert [len(entry["attachments"][0]["text"]) for entry in listed.json()] == [2000] * 10
    assert memory("VmHWM") - before < 30_000, (before, memory("VmHWM"))


def test_an_automation_takes_stored_content_of_any_length(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    noted, filed = lines(150_000, "N"), lines(130_000, "D")
    chosen, document = note(owner, noted), file(owner, filed)
    refs = [dict(kind=ref["kind"], id=ref["id"]) for ref in (chosen, document)]
    ref = dict(kind="file", id=document["id"], revision=document["revision"], mode="reference")
    for value, expected in (
        (plan({"kind": "text", "blocks": [{"kind": "sources", "scope": "selected", "refs": refs}]}, node("notify")),
         (noted, filed)),
        (plan(None, node("read_file", ref)), (filed,)),
    ):
        url, run, _ = start(owner, entry(owner, value))
        while run["state"] == "running":
            run = advance(owner, url, run)
        assert run["state"] == "completed", [step["error"] for step in run["value"]["steps"]]
        assert not any(missing(text, run["value"]["text"]) for text in expected), len(run["value"]["text"])


def test_a_project_task_takes_a_copy_of_any_length(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    held = str(uuid4())
    assert owner.post("/api/project-collections", json=dict(id=held, title="Küche")).status_code == 200
    item = str(uuid4())
    made = owner.post(f"/api/projects/{held}/items", json=dict(id=item, parent_id=held, kind="initiative", title="Plan"))
    assert made.status_code == 200, made.text
    text = lines(90_000, "P")
    saved = owner.put(f"/api/projects/{held}/items/{item}", json=dict(
        revision=made.json()["revision"], title="Plan", done=False, attachments=[note(owner, text)]))
    assert saved.status_code == 200, saved.text[:500]
    assert saved.json()["attachments"][0]["mode"] == "copy"


@pytest.mark.parametrize("tools,sentence", [(True, TOO_LONG), (False, TOO_LONG_WHOLE)])
def test_chosen_content_that_does_not_fit_is_told_so_where_it_stands(chat, tools, sentence):  # noqa: F811
    client, user, stand_in = chat
    # A model server of her own with a small window: a run without tools asks it directly.
    service_keys.store_provider(user["id"], dict(
        provider="warte", api_key="synthetic-only-key", base_url=f"{stand_in.origin}/v1", model="warte/warte",
        model_info=dict(id="warte/warte", name="Warte", limit=dict(context=32_000, output=4_000))))
    stand_in.window = (32_000, 400, TOO_BIG)
    identity = submit(client, "Fasse das zusammen.", tools=tools, attachments=[file(client, lines(600_000))])
    work()
    assert (row(identity)["state"], row(identity)["error"]) == ("failed", sentence), stand_in.weighed


def shortened(identity):
    return (row(identity)["engine_trace"] or {}).get("shortened")


def reads_twice(client, stand_in, then=lambda: None):
    """The model reads a long note in two parts and then answers: what it read first is summarized away."""
    long = note(client, lines(200_000, "L"), "Lange Notiz")
    calls = []

    def script(value):
        if len(calls) == 2:
            return None
        calls.append(len(calls))
        if len(calls) == 2:
            then()
        return lumen_call(value, "lumen_notes_read", {"id": long["id"], "offset": 60_000 * calls[-1]})

    stand_in.script = script


def test_a_run_whose_history_was_shortened_says_so(chat):  # noqa: F811
    client, user, stand_in = chat
    model_of(user, stand_in, 32_000)
    # Her own words alone: the engine sends them whole again after a summary, so nothing can be missed.
    for chars in (4_000, 76_000):
        identity = submit(client, "Lies.\n" + lines(chars), tools=True)
        work()
        assert row(identity)["state"] == "completed", (row(identity)["error"], stand_in.weighed)
        assert shortened(identity) is None, (row(identity)["engine_trace"], stand_in.weighed)
    assert any(summary for _, summary in stand_in.weighed), stand_in.weighed
    reads_twice(client, stand_in)
    asked = len(stand_in.weighed)
    identity = submit(client, "Lies die lange Notiz.", tools=True)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], stand_in.weighed[asked:])
    assert any(summary for _, summary in stand_in.weighed[asked:]), stand_in.weighed[asked:]
    assert shortened(identity) is True, (row(identity)["engine_trace"], stand_in.weighed[asked:])
    assert client.get(f"/api/tasks/{identity}").json()["engine_trace"]["shortened"] is True
    # The earlier turns of a conversation keep saying it.
    stand_in.script = None
    later = submit(client, "Und weiter?", tools=True, parent_id=identity)
    work()
    turns = client.get(f"/api/tasks/{later}/history").json()
    assert [turn["engine_trace"].get("shortened") if turn["engine_trace"] else None for turn in turns][:1] == [True]


def test_a_run_that_waited_after_shortening_still_says_so(chat):  # noqa: F811
    client, user, stand_in = chat
    model_of(user, stand_in, 32_000)

    def refuse():
        stand_in.refuse, stand_in.after = NAMED, 0

    reads_twice(client, stand_in, refuse)
    identity = submit(client, "Lies die lange Notiz.", tools=True)
    work()
    waiting(identity, stand_in)
    stand_in.refuse = None
    due(identity)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], stand_in.weighed)
    assert shortened(identity) is True, (row(identity)["engine_trace"], stand_in.weighed)


def test_a_routine_shows_that_its_run_was_shortened(chat):  # noqa: F811
    client, user, stand_in = chat
    no_quiet(client)
    model_of(user, stand_in, 32_000)
    reads_twice(client, stand_in)
    routine = made(client, enabled=False, prompt="Lies die lange Notiz.")
    answer = client.post(f"/api/routines/{routine['id']}/runs",
                         json=dict(revision=routine["revision"], idempotency_key=str(uuid4())))
    assert answer.status_code == 200, answer.text
    work()
    identity = answer.json()["id"]
    assert row(identity)["state"] == "completed", (row(identity)["error"], stand_in.weighed)
    assert shortened(identity) is True, (row(identity)["engine_trace"], stand_in.weighed)
    [run] = client.get(f"/api/routines/{routine['id']}/history").json()
    assert run["engine_trace"] == {"shortened": True}, run


def test_an_automation_step_says_that_it_was_shortened(chat):  # noqa: F811
    client, user, stand_in = chat
    model_of(user, stand_in, 32_000)
    reads_twice(client, stand_in)
    url, run, _ = start(client, entry(client, plan(None, node("agent", "Lies die lange Notiz."))))
    for _ in range(6):
        if run["state"] != "running":
            break
        run = advance(client, url, run)
        work()
    assert run["state"] == "completed", (run["state"], run["value"]["steps"], stand_in.weighed)
    assert run["value"]["steps"][-1]["shortened"] is True, (run["value"]["steps"], stand_in.weighed)


def test_a_code_turn_says_so_only_where_it_was_shortened(coding):  # noqa: F811
    state = coding.stand_in
    model_of(coding.user, state, 32_000)
    state.script = None
    first = coding.turn("Lies.\n" + lines(76_000, "A"))
    work()
    assert row(first)["state"] == "completed", (row(first)["error"], state.weighed)
    assert any(summary for _, summary in state.weighed), state.weighed
    assert shortened(first) is None, (row(first)["engine_trace"], state.weighed)
    # The second order leaves no room for the first: the model answers from a summary of it.
    second = coding.turn("Lies.\n" + lines(76_000, "B"))
    work()
    assert row(second)["state"] == "completed", (row(second)["error"], state.weighed)
    sent = str(state.requests[-1]["messages"])
    assert "[B00000]" in sent and "[A00000]" not in sent, "the turn before still stands whole in the request"
    assert shortened(second) is True, (row(second)["engine_trace"], state.weighed)
    model_of(coding.user, state, 200_000)
    third = coding.turn("Und weiter?")
    work()
    assert row(third)["state"] == "completed", row(third)["error"]
    assert shortened(third) is None, row(third)["engine_trace"]
    listed = {item["id"]: item.get("shortened") for item in coding.client.get(coding.base + "/turns").json()["items"]}
    assert listed == {first: None, second: True, third: None}, listed


def test_a_code_turn_that_waited_after_shortening_says_so(coding):  # noqa: F811
    state = coding.stand_in
    model_of(coding.user, state, 32_000)
    state.script = None
    coding.turn("Lies.\n" + lines(76_000, "A"))
    work()
    state.refuse, state.after = NAMED, 0
    identity = coding.turn("Lies.\n" + lines(76_000, "B"))
    work()
    assert row(identity)["state"] == "queued", (row(identity)["error"], state.seen)
    state.refuse = None
    due(identity)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], state.weighed)
    assert shortened(identity) is True, (row(identity)["engine_trace"], state.weighed)


def test_a_question_alone_in_a_chat_says_so(chat):  # noqa: F811
    client, user, stand_in = chat
    anna = SimpleNamespace(client=client, id=str(user["id"]), account=user)
    held = group(anna, person("Ben"))
    model_of(user, stand_in, 32_000)
    reads_twice(client, stand_in)
    asked = asks_alone(anna, held, "Lies die lange Notiz.")
    assert asked.status_code == 200, asked.text[:500]
    work()
    [run] = show(anna, held)["runs"]
    assert run["state"] == "completed", run
    assert run["engine_trace"]["shortened"] is True, run["engine_trace"]


@pytest.mark.parametrize("chars,window,after", [(12_000, None, 0), (52_000, None, 0), (52_000, 32_000, 0),
                                                (12_000, None, 1)],
                         ids=["short", "long", "long-shortened", "after-a-step"])
def test_after_a_pause_the_order_stands_in_a_request_once(chat, chars, window, after):  # noqa: F811
    client, user, stand_in = chat
    if window:
        model_of(user, stand_in, window)
    order = lines(chars)
    if after:
        stand_in.script = lambda value: (None if any(m["role"] == "tool" for m in value["messages"])
                                         else lumen_call(value, "lumen_notes_search", {"query": "x"}))
    stand_in.refuse, stand_in.after = NAMED, after
    identity = submit(client, "Lies.\n" + order, tools=True)
    work()
    waiting(identity, stand_in)
    stand_in.refuse = None
    due(identity)
    asked = len(stand_in.runs())
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], stand_in.seen)
    requests = stand_in.runs()[asked:]
    # The order stands once. Beside it the rule for the language of the answer names the first 500 characters of her
    # words, on purpose, where the turn is Lumen's notice (`taskexec_engine::language`).
    mark = order.splitlines()[0]
    assert requests and all(read_once(dict(messages=value["messages"][1:]), order) for value in requests), [
        [(message["role"], str(message["content"]).count(mark), str(message["content"])[:200])
         for message in value["messages"]] for value in requests]
    assert all(value["messages"][0]["role"] == "system"
               and len(set(re.findall(r"\[Z\d{5}\]", str(value["messages"][0]["content"])))) <= 9 for value in requests)
