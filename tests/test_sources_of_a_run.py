"""The check of a run asks for all its receipts together (`rust/src/proposal_sources.rs`). Of several sources of one
kind, one is taken away: the run is refused as if each had been asked alone, with the others still there."""
import json
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_worker
from database import connection
from test_auth import account
from test_rust_api import rust_server  # noqa: F401  (fixture)
from test_taskexec import note, submit
from test_taskexec_tools import call, run, value

# `SOURCE_GONE` in rust/src/taskexec.rs.
GONE = ("Eine Quelle, die Lumen in diesem Gespräch gelesen hat, wurde gelöscht, geändert oder Lumen entzogen. "
        "Deshalb geht das Gespräch nicht weiter. Beginne ein neues Gespräch.")

# `rust_server` is asked for by each test, after `peer` where there is one: the native server takes the
# certificate of the fake service only when it starts after it.
pytestmark = pytest.mark.usefixtures("isolated_database")


def judged(monkeypatch, identity, reads, take):
    """The run `identity` makes the calls `reads`, is checked, `take` happens and it is checked again: the run as it
    ends."""
    stood = []

    def respond(task, context, check, progress):
        for number, (name, arguments) in enumerate(reads, 2):
            value(call(task["_native"], name, arguments, number))
        check()
        stood.append(True)
        take()
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    task = run(identity)[1]
    assert stood, task["error"]
    return task


def refused(task, message=GONE):
    assert task["state"] == "failed" and task["result"] in (None, ""), task["state"]
    assert task["error"] == message, task["error"]


def change(sql, *values):
    def take():
        with connection() as db:
            db.execute(sql, values)
    return take


def several(client, count=4):
    return [note(client, f"Plan {i}", f"Synthetic source body {i}", ai_allowed=True)["id"] for i in range(count)]


@pytest.mark.parametrize("taken", ["ai_allowed=false", "deleted=true"])
def test_one_note_of_several(monkeypatch, taken, rust_server):
    client, _ = account()
    notes = several(client)
    reads = [("lumen_notes_search", {"query": "Plan"})] + [("lumen_notes_read", {"id": i}) for i in notes]
    identity = submit(client, tools=True)
    refused(judged(monkeypatch, identity, reads, change(f"UPDATE documents SET {taken} WHERE id=%s", notes[2])))


def test_notes_read_twice_stand_while_nothing_is_taken(monkeypatch, rust_server):
    """The control for the above: a note that only changes is not taken, and the same checks let the run through."""
    client, _ = account()
    notes = several(client)
    reads = [("lumen_notes_read", {"id": i}) for i in notes + notes]
    identity = submit(client, tools=True)
    task = judged(monkeypatch, identity, reads, change("UPDATE documents SET revision=revision+1 WHERE id=%s", notes[2]))
    assert task["state"] == "completed", task["error"]


def test_the_notes_of_a_project_she_leaves_among_her_own(monkeypatch, rust_server):
    from test_account_assistant_context import legacy_content
    client, user = account()
    _, owner = account()
    storage, first = legacy_content(owner, user, title="Geteilt eins")
    _, second = legacy_content(owner, user, title="Geteilt zwei")
    reads = [("lumen_notes_read", {"id": str(i)}) for i in [*several(client, 2), first, second]]
    identity = submit(client, tools=True)
    # Only the membership of the first shared project ends; the second and her own notes stay.
    refused(judged(monkeypatch, identity, reads, change(
        "DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", storage.project_id, user["id"])))


def files(client, count=4):
    made = []
    for i in range(count):
        response = client.post("/api/files", files={"file": (f"Plan {i}.txt", f"Synthetic file {i}".encode())})
        assert response.status_code == 200, response.text
        made.append(response.json()["id"])
    return made


@pytest.mark.parametrize("way", ["found", "read"])
def test_one_file_of_several_goes_to_the_bin(monkeypatch, way, rust_server):
    client, _ = account()
    made = files(client)
    reads = ([("lumen_files_search", {"query": "Plan"})] if way == "found"
             else [("lumen_files_read", {"id": i}) for i in made])
    identity = submit(client, tools=True)
    refused(judged(monkeypatch, identity, reads, change("UPDATE files SET trashed=true WHERE id=%s", made[2])))


def test_one_project_source_of_several_is_unlinked(monkeypatch, rust_server):
    from test_project_chat import setup, start
    client, _, project, first = setup()
    root = "/api/project-collections/" + project["id"]
    sources = [first["id"]]
    for i in range(3):
        made = note(client, f"Projektnotiz {i}", f"Synthetic project body {i}", ai_allowed=True)
        project = client.post(root + "/links", json=dict(
            revision=project["revision"], kind="note", resource_id=made["id"])).json()
        sources.append(made["id"])
    job = start(client, project).json()["task"]["id"]
    reads = [("lumen_project_read", {"project_id": project["id"]})] + [
        ("lumen_project_source_read", {"id": i, "kind": "note", "revision": 1}) for i in sources]

    def take():
        current = client.get(root).json()
        client.request("DELETE", root + "/links", json=dict(
            revision=current["revision"], kind="note", resource_id=sources[2])).raise_for_status()

    # A project question tells no more than this.
    refused(judged(monkeypatch, job, reads, take), "Verarbeitung fehlgeschlagen. Bitte erneut versuchen.")


def test_one_thing_let_be_read_in_a_chat_of_several_is_ended(monkeypatch, rust_server):
    from test_chat import group, last, ok, CHATS
    from test_chat_links import end
    from test_chat_lumen import asks_alone, person
    anna, ben = person("Anna"), person("Ben")
    chat = group(anna, ben)
    sent = []
    for i in range(3):
        plan = ok(anna.client.post("/api/documents", json=dict(
            kind="note", title=f"Plan {i}", body=f"Synthetic lent body {i}", ai_allowed=False,
            operation_id=str(uuid4()))))
        ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
            text=f"Schau {i}", reply_to=None, key=str(uuid4()), links=[dict(kind="note", id=plan["id"], read=True)])))
        sent.append((plan, last(ben, chat)["id"]))
    job = ok(asks_alone(ben, chat, "Was steht da?"))["task"]
    with connection() as db:
        db.execute("UPDATE tasks SET tools_enabled=true WHERE id=%s", (job,))
        numbers = [r["seq"] for r in db.execute(
            "SELECT seq FROM chat_messages WHERE chat_id=%s AND id=ANY(%s) ORDER BY seq",
            (chat, [message for _, message in sent])).fetchall()]
    reads = [("lumen_chat_read", {"chat": chat, "number": n, "item": 1}) for n in numbers]
    refused(judged(monkeypatch, job, reads, lambda: ok(end(anna, chat, sent[1][1], sent[1][0]))))


@pytest.mark.parametrize("taken", ["deleted=true", "ai_allowed=false"])
def test_one_turn_of_several_that_the_run_read_loses_its_source(monkeypatch, taken, rust_server):
    client, _ = account()
    notes = several(client, 3)
    earlier = []
    for source in notes:
        monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress, source=source: (
            value(call(task["_native"], "lumen_notes_read", {"id": source}, 2)), check(), "Gelesen")[-1])
        identity = submit(client, "Lies die Notiz", tools=True)
        assert run(identity)[1]["state"] == "completed"
        earlier.append(identity)
    reads = [("lumen_conversation_read", {"view": "turn", "conversation": i, "id": i}) for i in earlier]
    identity = submit(client, "Was stand da?", tools=True)
    refused(judged(monkeypatch, identity, reads, change(f"UPDATE documents SET {taken} WHERE id=%s", notes[1])))


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_one_connected_service_of_two_that_a_turn_called_changes(monkeypatch, peer, rust_server):
    """The words of a turn are shown only while every service it called is asked as ever, also when the other one is
    asked first in the same check."""
    from test_run_continuity import remote
    from test_rust_task_rerun import header_connection, open_session
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    client, _ = account()
    services = {s["id"]: s for s in (header_connection(client, peer), header_connection(client, peer))}
    asked = {}

    def writes(task, context, check, progress):
        entries = list(task["_native"]["remote_mcp"].items())
        assert len(entries) == 2
        number = 10
        for _, entry in entries:
            open_session(entry)
        for round_ in range(2):
            for _, entry in entries:
                number += 1
                sent = remote(entry, "read_state", {"limit": 2}, number)
                assert sent.status_code == 200, (round_, sent.text)
        check()
        return "Der Dienst antwortet: Zauberwort"

    monkeypatch.setattr(native_worker, "respond", writes)
    first = submit(client, "Schick es", tools=True)
    assert run(first)[1]["state"] == "completed"
    with connection() as db:
        used = [r["id"] for r in db.execute(
            "SELECT source_revisions->'_remote_mcp'->>'id' AS id FROM assistant_tool_calls "
            "WHERE task_id=%s ORDER BY created,id", (first,)).fetchall()]
    assert set(used) == set(services)

    def reads(task, context, check, progress):
        asked["got"] = call(task["_native"], "lumen_conversation_read",
                            {"view": "turn", "conversation": first, "id": first}, 2)
        check()
        return "Gelesen"

    def shown():
        monkeypatch.setattr(native_worker, "respond", reads)
        identity = submit(client, "Was war neulich?", tools=True)
        task = run(identity)[1]
        assert task["state"] == "completed", task["error"]
        return "Zauberwort" in json.dumps(asked["got"])

    assert shown()
    # Saved again: only the service of the turn's second receipt, so the other one is asked before it.
    second = services[used[1]]
    client.post("/api/services/mcp", json=dict(
        id=second["id"], revision=second["revision"], title="Synthetic MCP, renamed", url=peer["origin"] + "/mcp",
        headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=True)).raise_for_status()
    assert not shown()


def test_one_shared_bestand_of_two_is_no_longer_shared(monkeypatch, target, rust_server):
    from test_infrastructure import ORIGINS, administrator, enter_ssh
    from test_infrastructure_shares import SHARES, named
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    admin.post(ORIGINS, json={"origin": target.origin}).raise_for_status()
    manager, managing = named("Bo Bauer")
    owners = []
    for name in ("Ada Owner", "Cy Owner"):
        owner, user = named(name)
        assert enter_ssh(owner, target)[1].status_code == 200
        assert owner.post(SHARES, json=dict(email=managing["email"], role="manage")).status_code == 200
        owners.append((owner, user))
    reads = [("lumen_infrastructure_read", {"bestand": str(user["id"])}) for _, user in owners] * 2
    identity = submit(manager, "Wie steht es?", tools=True)

    def take():
        owners[1][0].delete(f"{SHARES}/{managing['id']}").raise_for_status()

    refused(judged(monkeypatch, identity, reads, take))


from test_infrastructure import target  # noqa: E402,F401  (fixture)
from test_rust_mcp_watch import peer  # noqa: E402,F401  (fixture)
