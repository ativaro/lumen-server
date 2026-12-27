"""Target picture, point 7: every run gets at its start the memory entries that fit its order, by the person's
rights (`rust/src/memory_sources.rs`, `rust/src/taskexec.rs`). Memory entries handed along do not count as private
content read (the person's decision of 12.12.2026; `acts::read_private`): a run nobody watches that read only them and
foreign content keeps services and network. A memory entry that only changed does not end the run; a deleted or withdrawn one is not
handed along any further, not even through an engine session in which a run continues.

The model is scripted through the engine's debug seam; search, rights and receipts are the real ones."""
import json
from uuid import uuid4

import pytest

import native_worker
from database import connection
from test_auth import account
from test_native_tools import offered as reachable, rpc
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_taskexec import note, submit

QUESTION = "Wie heißt mein Zahnarzt?"
FACT = "Mein Zahnarzt ist Dr. Quellmann."
# `MEMORY_GONE` in rust/src/taskexec.rs: what the person reads where a memory the conversation was given is gone.
GONE = ("Ein Gedächtnis-Eintrag, den Lumen in diesem Gespräch bekommen hat, wurde gelöscht, vergessen oder Lumen entzogen. "
        "Deshalb geht das Gespräch nicht weiter. Beginne ein neues Gespräch.")


def memory(client, title="Zahnarzt", body=FACT):
    response = client.post("/api/documents", json=dict(kind="memory", title=title, body=body, confirmed=True))
    assert response.status_code == 200, response.text
    return response.json()


def preferences(client, **change):
    current = client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences", json={**current, **change}).raise_for_status()


def settle(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def executed(identity, generation=1):
    native_worker.execute(identity, generation=generation)
    return settle(identity)


@pytest.fixture
def model(monkeypatch, tmp_path, isolated_database, rust_server):
    """Every model run of the worker, with or without tools. A test puts its steps into `model.during`."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))

    class Model:
        seen = []
        during = None
        data = tmp_path

    def script(task, context, check, progress):
        check()
        Model.seen.append((task, context))
        if Model.during:
            Model.during(task, context, check)
        return "Synthetic answer"

    Model.seen, Model.during = [], None
    monkeypatch.setattr(native_worker, "run", script)
    monkeypatch.setattr(native_worker, "respond", script)
    return Model


@pytest.mark.parametrize("tools", [True, False])
def test_every_run_gets_the_memory_that_fits_and_only_a_run_without_tools_the_notes(model, tools):
    client, _ = account()
    held = memory(client)
    memory(client, "Fahrrad", "Das Fahrrad steht im Keller.")
    noted = note(client, "Zahnarzt Termine", "Zahnarzt NOTIZTEXT", ai_allowed=True)
    task = executed(submit(client, QUESTION, tools=tools))
    assert task["state"] == "completed", task["error"]
    (_, context), = model.seen
    assert FACT in context and f"Source-ID: {held['id']}\nSource-kind: memory; revision: 1" in context
    # Only what fits the task; notes stay as they were: a run with tools searches them itself.
    assert "Keller" not in context and ("NOTIZTEXT" in context) is not tools
    expected = [{"id": held["id"], "revision": 1}] + ([] if tools else [{"id": noted["id"], "revision": 1}])
    assert task["context_sources"] == expected
    # The person sees what the run was given.
    sources = client.get(f"/api/tasks/{task['id']}/sources").json()
    assert held["id"] in {item["id"] for item in sources["items"]}


def test_a_memory_the_prompt_shows_only_in_part_says_so(model):
    client, _ = account()
    guide = memory(client, "Zahnarzt Anleitung", "Zahnarzt Termin: " + "Schritt. " * 600 + "SCHLUSS")
    short = memory(client)
    task = executed(submit(client, QUESTION, tools=True))
    assert task["state"] == "completed", task["error"]
    (_, context), = model.seen
    assert "SCHLUSS" not in context
    cut = "(only a part of it: read all of it with lumen_memory_read before you change it)"
    assert f"Source-ID: {guide['id']}\nSource-kind: memory; revision: 1; reader: lumen_memory_read {cut}\n" in context
    assert f"Source-ID: {short['id']}\nSource-kind: memory; revision: 1; reader: lumen_memory_read\n" in context


def switched_off(client, user):
    preferences(client, enabled=False)
    return submit(client, QUESTION, tools=True)


def asked_by_a_member(client, user):
    """A member's question in someone's shared Bestand works with the owner's rights and gets nothing personal."""
    _, member = account()
    identity = submit(client, QUESTION, tools=True)
    with connection() as db:
        db.execute("UPDATE tasks SET initiator_id=%s WHERE id=%s", (member["id"], identity))
    return identity


def a_project_conversation(client, user):
    """Others may read what a project conversation says."""
    from test_project_identity import collection

    root = "/api/project-collections/" + collection(client)["id"]
    response = client.post(root + "/questions", json=dict(
        request_id=str(uuid4()), revision=client.get(root).json()["project"]["revision"], question=QUESTION,
        project_chat=True, sources=[]))
    assert response.status_code == 200, response.text
    return response.json()["task"]["id"]


def a_step(client, policy):
    from code_plans import node, plan
    from test_code_runtime_v3 import advance, start

    flow = plan(dict(kind="text", text="Eingabe"), node("agent", QUESTION))
    definition = dict(flow=json.dumps(flow), **({"assistant_policy": policy} if policy else {}))
    item = client.post("/api/code-library", json=dict(kind="automation", title="Ablauf", definition=definition))
    assert item.status_code == 200, item.text
    url, run, _ = start(client, item.json(), False)
    run = advance(client, url, advance(client, url, run))
    return run["value"]["steps"][1]["task_id"]


def a_step_that_may_only_read_local_content(client, user):
    return a_step(client, "read")


@pytest.mark.parametrize("without", [switched_off, asked_by_a_member, a_project_conversation,
                                     a_step_that_may_only_read_local_content])
def test_a_run_without_the_right_to_the_memory_gets_none(model, without):
    client, user = account()
    memory(client)
    task = executed(without(client, user))
    assert task["state"] == "completed", task["error"]
    (_, context), = model.seen
    assert "Quellmann" not in context and task["context_sources"] == []


def test_a_step_without_a_saved_policy_is_an_ordinary_run(model):
    client, _ = account()
    memory(client)
    task = executed(a_step(client, ""))
    assert task["state"] == "completed", task["error"]
    assert "Quellmann" in model.seen[-1][1]


@pytest.mark.parametrize("granted", [True, False])
def test_a_phone_gives_its_run_memory_only_with_the_right_to_read_it(model, granted):
    from test_mobile_context_picker import grants
    from test_mobile_scopes import paired_mobile

    owner, _, mobile, device = paired_mobile()
    memory(owner)
    grants(owner, device, ["tasks"] + (["memory"] if granted else []))
    task = executed(submit(mobile, QUESTION, tools=True))
    assert task["state"] == "completed" and task["tool_device_id"], task["error"]
    assert ("Quellmann" in model.seen[-1][1]) is granted and bool(task["context_sources"]) is granted


def test_a_phone_without_the_right_does_not_continue_a_conversation_that_was_given_memory(model):
    from test_mobile_context_picker import grants
    from test_mobile_scopes import paired_mobile

    owner, _, mobile, device = paired_mobile()
    memory(owner)
    grants(owner, device, ["tasks"])
    first = executed(submit(owner, QUESTION, tools=True))
    assert first["state"] == "completed" and first["context_sources"], first["error"]
    # Its answer may say what the memory says: the conversation stays with those who may read the memory.
    second = executed(submit(mobile, "Und jetzt?", tools=True, parent_id=str(first["id"])))
    assert second["state"] == "failed" and len(model.seen) == 1 and second["error"] == GONE, (second["state"], second["error"])


def queued(user, **fields):
    row = native_worker.running_task(user, prompt=QUESTION, tools_enabled=True, state="queued", **fields)
    return str(row["id"])


@pytest.mark.parametrize("granted", [True, False])
def test_a_desktop_gives_its_run_memory_only_with_the_right_to_it(model, granted):
    client, user = account()
    memory(client)
    device = client.post("/api/devices", json=dict(name="Rechner", capabilities=["tasks"] + (["memory"] if granted else []))).json()
    task = executed(queued(user, device=device["id"], watched=False))
    assert task["state"] == "completed", task["error"]
    assert ("Quellmann" in model.seen[-1][1]) is granted


def test_a_subtask_gets_the_memory_that_fits_its_order(model):
    client, user = account()
    memory(client)
    main = native_worker.running_task(user, tools_enabled=True)
    task = executed(queued(user, delegated_by=main["id"], delegated_generation=1, watched=False))
    assert task["state"] == "completed", task["error"]
    assert "Quellmann" in model.seen[-1][1]


def offered(task):
    return reachable(task["_native"])


def foreign(identity):
    """A completed call that read the web, as its receipt keeps it."""
    with connection() as db:
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,finished)
            SELECT %s,id,data_owner,actor_id,'lumen_web_read','{}','{"text":"Seite"}','completed',now() FROM tasks WHERE id=%s""",
                   (uuid4(), identity))


def private(identity, name="lumen_memory_list"):
    """A completed call of a tool that shows the person's own things (`reads_private`), as its receipt keeps it."""
    with connection() as db:
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,finished)
            SELECT %s,id,data_owner,actor_id,%s,'{}','{"text":"Eigenes"}','completed',now() FROM tasks WHERE id=%s""",
                   (uuid4(), name, identity))


def nobody_watches(identity):
    with connection() as db:
        db.execute("UPDATE tasks SET watched=false WHERE id=%s", (identity,))


@pytest.mark.parametrize("where", ["in this run", "in an earlier turn"])
def test_given_memory_is_no_private_content_for_a_run_nobody_watches(model, where):
    """The person's decision of 12.12.2026: the memory every run is given at its start does not close the ways out
    of a run that nobody watches and that read foreign content (`acts::read_private`)."""
    client, _ = account()
    memory(client)
    listed = []

    def read(task, context, check):
        if task["prompt"] != "Und jetzt?" and where == "in an earlier turn":
            return
        listed.append(offered(task))
        foreign(task["id"])
        listed.append(offered(task))

    model.during = read
    identity = submit(client, QUESTION, tools=where == "in this run")
    if where == "in an earlier turn":
        first = executed(identity)
        assert first["state"] == "completed" and first["context_sources"], first["error"]
        identity = submit(client, "Und jetzt?", tools=True, parent_id=identity)
    nobody_watches(identity)
    task = executed(identity)
    assert task["state"] == "completed", task["error"]
    if where == "in an earlier turn":
        assert task["context_sources"] == []
    else:
        assert task["context_sources"], "the run was given the memory"
    # Foreign but nothing private read: the run may still ask for access.
    before, after = listed
    assert "lumen_vault_request" in before and "lumen_vault_request" in after


@pytest.mark.parametrize("reads", ["a tool of its own", "a note given along"])
def test_other_private_content_still_closes_a_run_that_was_given_memory(model, reads):
    """The counter-test: what the run reads itself, and the notes handed to it, stay private content."""
    client, _ = account()
    memory(client)
    noted = note(client, "Zahnarzt Termine", "Zahnarzt NOTIZTEXT", ai_allowed=True)
    listed = []

    def read(task, context, check):
        if task["prompt"] != "Und jetzt?" and reads == "a note given along":
            return
        listed.append(offered(task))
        foreign(task["id"])
        if reads == "a tool of its own":
            private(task["id"])
        listed.append(offered(task))

    model.during = read
    identity = submit(client, QUESTION, tools=reads == "a tool of its own")
    if reads == "a note given along":
        # Without tools the run is given the notes too, and the next turn is in the same conversation.
        first = executed(identity)
        assert {item["id"] for item in first["context_sources"]} >= {noted["id"]}, first["error"]
        identity = submit(client, "Und jetzt?", tools=True, parent_id=identity)
    nobody_watches(identity)
    task = executed(identity)
    assert task["state"] == "completed", task["error"]
    before, after = listed
    assert "lumen_vault_request" in before and "lumen_vault_request" not in after


def test_a_given_memory_that_holds_foreign_content_still_closes_a_run_nobody_watches(model):
    """A memory written after a run read foreign content carries that mark (`documents.holds_foreign`): given to a run, it
    is foreign and stays private, as before the decision of 12.12.2026."""
    client, _ = account()
    held = memory(client)
    with connection() as db:
        db.execute("UPDATE documents SET holds_foreign=true WHERE id=%s", (held["id"],))
    listed = []
    model.during = lambda task, context, check: listed.append(offered(task))
    identity = submit(client, QUESTION, tools=True)
    nobody_watches(identity)
    task = executed(identity)
    assert task["state"] == "completed" and task["context_sources"], task["error"]
    assert "lumen_vault_request" not in listed[0]


def change(client, held, **fields):
    values = dict(revision=held["revision"], title=held["title"], body="Mein Zahnarzt ist Dr. Neumann.", confirmed=True)
    response = client.patch(f"/api/documents/{held['id']}", json={**values, **fields})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("tools", [True, False])
def test_a_memory_that_only_changed_ends_neither_the_run_nor_the_conversation(model, tools):
    client, _ = account()
    held = memory(client)

    def edit(task, context, check):
        if len(model.seen) == 1:
            change(client, held)
            check()

    model.during = edit
    first = executed(submit(client, QUESTION, tools=tools))
    assert first["state"] == "completed", first["error"]
    assert first["context_sources"] == [{"id": held["id"], "revision": 1}] and "Quellmann" in model.seen[0][1]
    second = executed(submit(client, QUESTION, tools=tools, parent_id=str(first["id"])))
    assert second["state"] == "completed", second["error"]
    assert "Neumann" in model.seen[1][1] and second["context_sources"] == [{"id": held["id"], "revision": 2}]


@pytest.mark.parametrize("name", ["lumen_memory_read", "lumen_memory_list"])
def test_a_memory_that_changed_after_a_tool_read_it_ends_neither_the_run_nor_the_conversation(model, name):
    # As it happens when the learning from the last answer saves while the next question reads: the receipt keeps
    # revision 1, the memory is at revision 2.
    client, _ = account()
    held = memory(client)

    def read(task, context, check):
        if len(model.seen) == 1:
            arguments = {"id": held["id"]} if name == "lumen_memory_read" else {"query": "Zahnarzt"}
            result = rpc(task["_native"], "tools/call", {"name": name, "arguments": arguments}, 2).json()["result"]
            assert not result.get("isError") and "Quellmann" in json.dumps(result), result
            change(client, held)
            check()

    model.during = read
    first = executed(submit(client, QUESTION, tools=True))
    assert first["state"] == "completed", first["error"]
    with connection() as db:
        receipts = db.execute("SELECT source_revisions FROM assistant_tool_calls WHERE task_id=%s", (first["id"],))
        assert [row["source_revisions"][held["id"]] for row in receipts] == [1]
    # The stored receipt does not lock the conversation either.
    second = executed(submit(client, "Und jetzt?", tools=True, parent_id=str(first["id"])))
    assert second["state"] == "completed", second["error"]


def delete(client, held):
    client.delete(f"/api/documents/{held['id']}", params={"revision": held["revision"]}).raise_for_status()


def withhold(client, held):
    change(client, held, confirmed=False)


def switch_off(client, held):
    preferences(client, enabled=False)


@pytest.mark.parametrize("tools", [True, False])
@pytest.mark.parametrize("gone", [delete, withhold, switch_off])
def test_a_deleted_or_withdrawn_memory_ends_the_run_and_its_conversation(model, gone, tools):
    client, _ = account()
    held = memory(client)
    went_on = []

    def withdraw(task, context, check):
        assert "Quellmann" in context
        gone(client, held)
        check()
        went_on.append(True)

    model.during = withdraw
    first = executed(submit(client, QUESTION, tools=tools))
    assert first["state"] == "failed" and not went_on and first["result"] != "Synthetic answer"
    model.during = None
    second = executed(submit(client, "Und jetzt?", tools=tools, parent_id=str(first["id"])))
    assert second["state"] == "failed" and len(model.seen) == 1
    # The run and the conversation say what happened and what to do.
    assert first["error"] == second["error"] == GONE


@pytest.mark.parametrize("change_of", ["note", "memory"])
def test_only_a_memory_that_is_gone_is_said_to_be_gone(model, change_of):
    """A conversation with a chosen note and a given memory: where the note is gone, the words are those of a chosen source."""
    client, _ = account()
    held = memory(client)
    noted = note(client, "Plan", "Erste Fassung", ai_allowed=True)
    first = executed(submit(client, QUESTION, tools=True,
                            attachments=[dict(id=noted["id"], kind="note", revision=noted["revision"], mode="reference")]))
    assert first["state"] == "completed" and {row["id"] for row in first["context_sources"]} >= {held["id"]}, first["error"]
    delete(client, noted if change_of == "note" else held)
    second = executed(submit(client, "Und jetzt?", tools=True, parent_id=str(first["id"])))
    assert second["state"] == "failed", second["error"]
    assert second["error"].startswith("Frühere Quelle geändert") if change_of == "note" else second["error"] == GONE


def test_a_conversation_an_app_owns_says_the_same(model, monkeypatch, tmp_path):
    """An Inbox conversation is judged by its owner's guard, not by the sources of its receipts."""
    from test_inbox import setup

    owner, _, _ = setup(monkeypatch, tmp_path)
    held = memory(owner)
    started = owner.post("/api/inbox/chat", json=dict(area="preferences", operation_id=str(uuid4()), prompt=QUESTION))
    assert started.status_code == 200, started.text

    def withdraw(task, context, check):
        assert "Quellmann" in context
        delete(owner, held)
        check()

    model.during = withdraw
    task = executed(started.json()["id"])
    assert task["state"] == "failed" and task["error"] == GONE, (task["state"], task["error"])


def test_the_sources_of_a_turn_that_read_its_conversation_are_listed(model):
    from test_taskexec_tools import call, value

    client, _ = account()
    held = memory(client)
    first = executed(submit(client, QUESTION, tools=True))

    def read(task, context, check):
        value(call(task["_native"], "lumen_conversation_read", {}, 2))

    model.during = read
    second = executed(submit(client, QUESTION, tools=True, parent_id=str(first["id"])))
    assert second["state"] == "completed", second["error"]
    sources = client.get(f"/api/tasks/{second['id']}/sources")
    assert sources.status_code == 200, sources.text
    assert [item["id"] for item in sources.json()["items"]] == [held["id"]] and sources.json()["unavailable"] == 0


def continuation(model, user, identity):
    """The run goes on in its engine session: what a wait or a restart leaves, a folder, a session, the next generation."""
    folder = model.data / "engines" / str(user["id"]) / "account" / "runtime" / f"run-{identity}"
    (folder / "data").mkdir(parents=True)
    with connection() as db:
        db.execute("UPDATE tasks SET state='queued',generation=2,engine_session='ses_synthetic',lease_until=NULL,error='' WHERE id=%s",
                   (identity,))


def interrupted(model, client):
    """A run with tools that was given the memory and ended its first generation early."""
    held = memory(client)
    identity = submit(client, QUESTION, tools=True)

    def stop(task, context, check):
        raise RuntimeError("Synthetic stop")

    model.during = stop
    task = executed(identity)
    assert task["state"] == "failed" and task["context_sources"] == [{"id": held["id"], "revision": 1}]
    model.during = None
    return held, identity


def test_a_run_never_goes_on_in_a_session_that_holds_a_deleted_memory(model):
    client, user = account()
    held, identity = interrupted(model, client)
    continuation(model, user, identity)
    delete(client, held)
    task = executed(identity, generation=2)
    assert task["state"] == "failed" and len(model.seen) == 1 and task["error"] == GONE, task["error"]


def test_a_continued_run_keeps_on_record_what_its_session_holds(model):
    client, user = account()
    held, identity = interrupted(model, client)
    continuation(model, user, identity)
    # It no longer fits the task, and six others do: a new search would not find it. The session holds it all the same.
    change(client, held, title="Garten", body="Rosen im März schneiden.")
    for number in range(6):
        memory(client, f"Zahnarzt {number}", f"Zahnarzt Termin Nummer {number}.")

    def withdraw(task, context, check):
        # The session holds the task and its context already: nothing is sent into it again.
        assert context == ""
        check()
        delete(client, {**held, "revision": 2})
        check()

    model.during = withdraw
    task = executed(identity, generation=2)
    assert len(model.seen) == 2 and task["state"] == "failed" and task["error"] == GONE, (task["state"], task["error"])
    assert task["context_sources"] == [{"id": held["id"], "revision": 1}]


def test_what_a_run_is_given_of_the_memory_has_a_fixed_limit(model):
    client, _ = account()
    for number in range(8):
        memory(client, f"Zahnarzt {number} " + "t" * 180, f"Zahnarzt {number} " + "wort " * 3000)
    task = executed(submit(client, QUESTION, tools=True))
    assert task["state"] == "completed", task["error"]
    given = model.seen[-1][1].split("\n\nNow: ")[0]
    # `MEMORY_CHARS` in rust/src/taskexec.rs: whole entries, best first, never more than this.
    assert 8000 < len(given) <= 12000
    assert given.count("Source-kind: memory") == len(task["context_sources"]) == 5
