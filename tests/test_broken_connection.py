"""One saved service access that cannot be used (its data cannot be read, belongs elsewhere or names no target)
leaves only that service out: every run goes on, is told which one is missing and why, and the person can still see,
connect again and remove it."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

import native_worker
import service_keys
from code_fixtures import case as case, credential
from database import connection
from test_auth import account
from test_connection_change import NAMES, Run, handshake, read, saved_again, send
from test_provider_wait import ENGINE, UNNAMED, due, row, stand_in as stand_in, work  # noqa: F401  (stand_in: fixture)
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_rust_mcp_watch import peer as peer  # noqa: F401
from test_rust_service_calls import service
from test_rust_task_rerun import changing, header_connection, order
from test_taskexec import submit
from test_taskexec_code import project as project, turn
from test_taskexec_tools import call, value
from rust_tool_fixture import drive_tools as drive_tools  # noqa: F401

UNREADABLE = "Lässt sich nicht lesen. Neu verbinden oder entfernen."
MISASSIGNED = "Die Zuordnung dieses Dienstzugangs ist ungültig."
UNREACHABLE = "Das Dienstziel ist nicht erreichbar oder nicht erlaubt."
REASONS = {"unreadable": UNREADABLE, "misassigned": MISASSIGNED, "unreachable": UNREACHABLE}


def alias(identity):
    return "m_" + identity.replace("-", "")[:12]


def title(identity, name):
    with connection() as db:
        db.execute("UPDATE service_access SET title=%s WHERE id=%s", (name, identity))


def spoil(identity, how, donor=None):
    """What a restored backup, another key or a changed network leaves behind, directly in the database."""
    with connection() as db:
        if how == "unreadable":
            db.execute("UPDATE service_access SET config_cipher='synthetic-garbage' WHERE id=%s", (identity,))
        elif how == "misassigned":
            db.execute("UPDATE service_access SET config_cipher=(SELECT config_cipher FROM service_access WHERE id=%s)"
                       " WHERE id=%s", (donor, identity))
        else:
            saved = db.execute("SELECT * FROM service_access WHERE id=%s", (identity,)).fetchone()
            cfg = {**service_keys.service_config(saved), "url": "https://127.0.0.2/mcp", "origin": "https://127.0.0.2"}
            sealed = service_keys.service_cipher().encrypt(json.dumps(cfg).encode()).decode()
            db.execute("UPDATE service_access SET origin='https://127.0.0.2',config_cipher=%s WHERE id=%s",
                       (sealed, identity))


def finished(identity):
    assert native_worker.step(f"execute:{identity}:1") == {"ran": "native"}
    task = row(identity)
    assert task["state"] == "completed", (task["state"], task["error"])
    return task


def connections(monkeypatch, peer, rust_server):
    """Her account with one connection that works and one of each kind that cannot be used."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, _ = account()
    saved = {how: header_connection(owner, peer)["id"] for how in ("works", *REASONS)}
    for how, identity in saved.items():
        title(identity, f"Dienst {how}")
    for how in REASONS:
        spoil(saved[how], how, saved["works"])
    return owner, saved


@pytest.mark.parametrize("watched", [True, False], ids=["watched", "unwatched"])
def test_a_run_goes_on_without_the_accesses_it_cannot_use(watched, monkeypatch, peer, isolated_database, rust_server):
    owner, saved = connections(monkeypatch, peer, rust_server)
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["offered"], seen["context"] = sorted(native["remote_mcp"]), context
        seen["status"] = value(call(native, "lumen_vault_mcp_status", {}, 2))
        seen["about"] = value(call(native, "lumen_about", {"section": "account"}, 3))
        return "Done"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(owner, tools=True)
    if not watched:
        with connection() as db:
            db.execute("UPDATE tasks SET watched=false WHERE id=%s", (identity,))
    finished(identity)
    assert seen["offered"] == [alias(saved["works"])]
    for how, reason in REASONS.items():
        assert f"„Dienst {how}“: {reason}" in seen["context"], seen["context"]
    assert "Dienst works" not in seen["context"]
    listed = {entry["id"]: entry for entry in seen["status"]}
    assert listed[saved["unreadable"]]["broken"] == UNREADABLE and listed[saved["misassigned"]]["broken"] == MISASSIGNED
    states = {entry["name"]: entry.get("state") for entry in seen["about"]["services"]}
    assert states["Dienst unreadable"] == UNREADABLE and states["Dienst works"] is None


def test_the_person_sees_the_broken_access_and_can_connect_it_again_or_remove_it(monkeypatch, peer, isolated_database,
                                                                               rust_server, tmp_path):
    # The inventory page reads the skills of the image; no engine is started for it here.
    monkeypatch.setenv("LUMEN_ENGINE_SKILLS", str(Path(__file__).resolve().parents[1] / "server/skills"))
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", str(tmp_path / "missing-opencode"))
    owner, saved = connections(monkeypatch, peer, rust_server)
    get = lambda path: rust_server.get(path, headers=auth(owner))  # noqa: E731
    listed = get("/api/services/mcp")
    assert listed.status_code == 200, listed.text
    listed = {entry["id"]: entry for entry in listed.json()}
    assert set(listed) == set(saved.values())
    broken = listed[saved["unreadable"]]
    assert (broken["broken"], broken["title"], broken["enabled"], broken["allow_tools"]) == (
        UNREADABLE, "Dienst unreadable", False, False), broken
    assert listed[saved["misassigned"]]["broken"] == MISASSIGNED
    assert "broken" not in listed[saved["works"]] and listed[saved["works"]]["allow_tools"] is True
    # The other pages that read the same accesses stay usable.
    for path in ("/api/services", "/api/services/directory", "/api/acts/levels", "/api/engine/extensions",
                 "/api/infrastructure"):
        answer = get(path)
        assert answer.status_code == 200, (path, answer.text)
        if path == "/api/engine/extensions":
            statuses = {entry["name"]: entry["status"] for entry in answer.json()["mcp"]}
            assert statuses["Dienst unreadable"] == "unreadable" and statuses["Dienst works"] == "configured"
    # Another connection saves while one is broken.
    saved_again(owner, peer, saved["works"])
    # Connected again with its address and header: nothing of the unreadable data is carried over.
    body = dict(id=saved["unreadable"], revision=broken["revision"], title="Again", url=peer["origin"] + "/mcp",
                headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=True)
    nothing = owner.post("/api/services/mcp", json={k: v for k, v in body.items() if k != "url"})
    assert nothing.status_code == 400, nothing.text
    again = owner.post("/api/services/mcp", json=body)
    assert again.status_code == 200, again.text
    assert again.json()["project_ids"] == [] and "broken" not in again.json()
    owner.delete("/api/services/" + saved["misassigned"]).raise_for_status()
    remaining = {entry["id"]: entry for entry in get("/api/services/mcp").json()}
    assert saved["misassigned"] not in remaining and "broken" not in remaining[saved["unreadable"]]


def test_a_broken_access_is_no_house_and_the_run_is_told_why(monkeypatch, peer, isolated_database, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, _ = account()
    home = header_connection(owner, peer)["id"]
    levels = rust_server.get("/api/acts/levels", headers=auth(owner)).json()
    chosen = rust_server.put("/api/acts/levels", headers=auth(owner),
                             json=dict(revision=levels["revision"], house_service=home))
    assert chosen.status_code == 200, chosen.text
    spoil(home, "unreadable")
    seen = {}

    def respond(task, context, check, progress):
        seen["context"] = context
        return "Done"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(owner, tools=True)
    with connection() as db:
        db.execute("UPDATE tasks SET watched=false WHERE id=%s", (identity,))
    finished(identity)
    assert "none chosen" not in seen["context"] and f"cannot be used now ({UNREADABLE})" in seen["context"]
    after = rust_server.get("/api/acts/levels", headers=auth(owner))
    assert after.status_code == 200 and after.json()["house_service"] is None, after.text


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_a_handed_service_that_cannot_be_read_leaves_the_other_usable(monkeypatch, tmp_path, peer, isolated_database,
                                                                      rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, _, body = service(peer, rust_server, always=True, read_path="/.well-known/oauth-protected-resource")
    other = {**body, "id": str(uuid4()), "title": "Broken one"}
    rust_server.post("/api/services", headers=auth(owner), json=other).raise_for_status()
    task = owner.post("/api/tasks", json=dict(prompt="Read both services", service_ids=[body["id"], other["id"]],
                                             idempotency_key=str(uuid4()))).json()
    spoil(other["id"], "unreadable")
    seen = {}

    def run(task, context, check, progress):
        native = task["_native"]
        seen["catalogue"] = value(call(native, "lumen_service_read", {}, 2))["services"]
        seen["works"] = call(native, "lumen_service_read", dict(service_id=body["id"], operation="status"), 3)
        seen["broken"] = call(native, "lumen_service_read", dict(service_id=other["id"], operation="status"), 4)
        return "Done"

    monkeypatch.setattr(native_worker, "run", run)
    finished(task["id"])
    listed = {entry["id"]: entry for entry in seen["catalogue"]}
    assert listed[body["id"]]["operations"]
    assert listed[other["id"]] == dict(id=other["id"], title="Broken one", unavailable=UNREADABLE)
    assert not seen["works"].get("isError"), seen["works"]
    assert seen["broken"]["isError"] and UNREADABLE in json.dumps(seen["broken"], ensure_ascii=False), seen["broken"]


@pytest.mark.parametrize("how", ["no release", "unreadable"])
def test_a_routine_runs_without_the_one_service_it_cannot_have(how, request, monkeypatch, peer, isolated_database):
    native, owner, _ = changing("Vault release renewed", monkeypatch, request, peer)
    vault = owner.get("/api/services/mcp").json()[0]["id"]
    title(vault, "Dienst Tresor")
    works = header_connection(owner, peer)["id"]
    routine = owner.post("/api/routines", json=dict(name="Stand", kind="assistant", prompt="Read the state")).json()
    owner.patch("/api/routines/" + routine["id"], json=dict(enabled=True, revision=routine["revision"])
                ).raise_for_status()
    for identity in (vault, works):
        current, = [one for one in owner.get("/api/services/mcp").json() if one["id"] == identity]
        owner.put(f"/api/services/mcp/{identity}/routines", json=dict(
            revision=current["revision"], ids=[routine["id"]], allow_tools=True)).raise_for_status()
    native.delete(f"/api/services/mcp/{vault}/grant", headers=auth(owner))
    if how == "unreadable":
        spoil(vault, "unreadable")
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine["id"],))
    assert native_worker.routine_tick() == 1
    with connection() as db:
        started = str(db.execute("SELECT id FROM tasks WHERE routine_id=%s", (routine["id"],)).fetchone()["id"])
    seen = {}

    def respond(task, context, check, progress):
        seen["offered"], seen["context"] = sorted(task["_native"]["remote_mcp"]), context
        return "Done"

    monkeypatch.setattr(native_worker, "respond", respond)
    finished(started)
    assert seen["offered"] == [alias(works)]
    reason = UNREADABLE if how == "unreadable" else "no valid Vault session release"
    assert f"„Dienst Tresor“: {reason}" in seen["context"], seen["context"]


def test_a_routine_started_by_hand_goes_on_without_a_handed_service_it_cannot_read(case, peer, rust_server):
    owner = case[0]
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                   (peer["origin"], case[1]["id"]))
    handed = []
    for name in ("Works", "Broken one"):
        body = dict(id=str(uuid4()), title=name, origin=peer["origin"], token_secret="synthetic-mcp-secret",
                    always_on=True, operations=[dict(id="status", title="Status", method="GET", path="/api/status")])
        owner.post("/api/services", json=body).raise_for_status()
        handed.append(body["id"])
    created = owner.post("/api/routines", json=dict(name="Stand", kind="assistant", prompt="Read the state",
                                                    service_ids=handed))
    assert created.status_code == 200, created.text
    routine = created.json()
    device, _, _ = credential(case, "mobile", ["code", "tasks", "services"])
    spoil(handed[1], "unreadable")
    started = rust_server.post(f"/api/routines/{routine['id']}/runs", headers=auth(device),
                               json=dict(revision=routine["revision"], idempotency_key=str(uuid4())))
    assert started.status_code == 200, started.text
    with connection() as db:
        refs = db.execute("SELECT service_refs FROM tasks WHERE id=%s", (started.json()["id"],)).fetchone()
    assert [ref["id"] for ref in refs["service_refs"]] == handed


def test_a_run_that_fails_names_its_step_in_the_log(monkeypatch, capsys, isolated_database, rust_server):
    owner, _ = account()

    def respond(task, context, check, progress):
        raise OSError("synthetic engine failure with a secret word")

    monkeypatch.setattr(native_worker, "respond", respond)
    monkeypatch.setenv("LUMEN_TEST_TRACE", "1")
    identity = submit(owner, tools=True)
    native_worker.step(f"execute:{identity}:1")
    assert row(identity)["state"] == "failed"
    logged = [json.loads(line[line.index("{"):]) for line in capsys.readouterr().out.splitlines()
              if '"task.failed"' in line]
    assert logged == [dict(event="task.failed", detail=identity, step="engine", owner="lumen-backend worker")]


def test_a_code_turn_goes_on_without_it_and_does_not_name_it_to_the_project(project, peer):
    broken = header_connection(project["client"], peer)["id"]
    title(broken, "Dienst privat")
    spoil(broken, "unreadable")
    task = turn(project)
    assert task["state"] == "completed", task["error"]
    message = next(call for call in project["runtime"].calls
                   if call["path"].endswith("/message") and call["method"] == "POST")
    prompt, note = message["body"]["parts"]
    assert prompt["text"] == "Lege die Datei an." and note["synthetic"] is True
    # Others read a project conversation, and nothing says any more that this access was released to it.
    assert f"A saved connection: {UNREADABLE}" in note["text"] and "Dienst privat" not in note["text"]


engine = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")


@engine
@handshake
@pytest.mark.parametrize("change", ["saved again", "removed", "unreadable"])
def test_after_a_pause_the_run_reads_why_the_used_connection_is_gone(change, request, monkeypatch, peer, stand_in,
                                                                   isolated_database):
    run = Run(request, monkeypatch, peer, stand_in)
    title(run.used, "Dienst benutzt")
    run.script([send(run.used, "lager"), send(run.used, "versand"), send(run.other, "einkauf")])
    stand_in.after, stand_in.refuse = 1, UNNAMED
    run.start()
    assert row(run.identity)["state"] == "queued", row(run.identity)["error"]
    if change == "saved again":
        saved_again(run.owner, run.peer, run.used)
        title(run.used, "Dienst benutzt")
    elif change == "removed":
        run.owner.delete(f"/api/services/{run.used}").raise_for_status()
    else:
        spoil(run.used, "unreadable")
    stand_in.refuse = None
    before = len(stand_in.requests)
    due(run.identity)
    work()
    run.completed()
    told = json.dumps(stand_in.requests[before:], ensure_ascii=False)
    reason = UNREADABLE if change == "unreadable" else "since this run used it"
    assert "„Dienst benutzt“: " in told and reason in told, told[-3000:]
    # Nothing was sent twice, and the other service still writes.
    assert run.peer["writes"] == [order("lager"), order("einkauf")], run.read


@engine
@handshake
def test_a_connection_that_becomes_unreadable_while_the_run_works_is_locked_alone(request, monkeypatch, peer, stand_in,
                                                                                isolated_database):
    run = Run(request, monkeypatch, peer, stand_in)
    run.script([send(run.used, "lager"), send(run.used, "versand"), read(run.used), send(run.other, "einkauf")],
               lambda: spoil(run.used, "unreadable"))
    run.start()
    run.completed()
    assert run.peer["writes"] == [order("lager"), order("einkauf")], run.read
    assert UNREADABLE in run.read[1] and UNREADABLE in run.read[2], run.read
    # A later turn of the conversation still runs.
    follow = submit(run.owner, "Und was noch?", tools=True, parent_id=run.identity)
    run.script([])
    work()
    assert row(follow)["state"] == "completed", row(follow)["error"]


@engine
@handshake
def test_a_service_that_never_answers_leaves_only_itself_out(request, monkeypatch, peer, stand_in, isolated_database):
    run = Run(request, monkeypatch, peer, stand_in)
    saved_again(run.owner, peer, run.other, headers={"Authorization": "Bearer silent"})
    peer["silent"] = "Bearer silent"
    run.script([send(run.used, "lager")])
    try:
        run.start()
    finally:
        peer["call_release"].set()
    run.completed()
    assert peer["writes"] == [order("lager")], run.read
    told = json.dumps(stand_in.requests, ensure_ascii=False)
    assert "Unavailable remote MCP connections" in told and alias(run.other) in told
