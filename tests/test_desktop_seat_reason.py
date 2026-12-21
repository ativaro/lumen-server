"""Review 01.12.2026, Fund 3: a run that is not watched because her desktop is not connected once more says so.

Without the person's own key of the desktop a session bound to it is not hers for the Server: its tasks are not
watched, a change waits for her yes, and the model needs the reason and the way out to tell her (the rules of its run).
"""
from fastapi.testclient import TestClient

import native_worker
from database import connection
from gateway_app import app
from test_auth import account
from test_desktop_seat import bearer, pair, send, task
from test_project_chat import start
from test_project_collections import create
from test_desktop_seat import app_session
from test_tool_rights import notes, routine_task
import tool_dispatch

REASON = "Dieses Gespräch läuft ohne den Schlüssel der Person"
WAY = "Verbindung wiederherstellen"


def flag(identity):
    return task(identity)["device_key_missing"]


def test_the_task_remembers_whether_a_missing_key_is_why_nobody_watches(isolated_database, rust_server):
    owner, user = account()
    # A desktop that is not connected once more has no key: her conversation over the device token is typed by
    # her, not hers for the Server.
    old = pair(owner, seat=False)
    plain = task(send(bearer(old["token"])).json()["id"])
    assert plain["watched"] is False and plain["device_key_missing"] is True
    desktop = pair(owner)
    project = create(owner, "Projekt")
    # A desktop with a key sends it from her conversation: the device token alone is a program on her computer
    # (the command line `task`). Nobody watches, and connecting once more is not the way out.
    program = task(send(bearer(desktop["token"])).json()["id"])
    assert program["watched"] is False and program["device_key_missing"] is False
    # With her own key: watched, nothing missing.
    mine = task(send(bearer(desktop["seat_token"])).json()["id"])
    assert mine["watched"] is True and mine["device_key_missing"] is False
    # An app session of her desktop issued with the device token: the same, whatever app asks.
    window, _ = app_session(bearer(desktop["token"]), user, desktop)
    current = owner.get("/api/project-collections/" + project["id"]).json()["project"]
    asked = task(start(window, current).json()["task"]["id"])
    assert asked["watched"] is False and asked["device_key_missing"] is True
    # A browser conversation and a routine's run have no desktop to reconnect.
    assert flag(owner.post("/api/tasks", json=dict(prompt="Hallo", idempotency_key=str(__import__("uuid").uuid4()))).json()["id"]) is False
    assert routine_task(owner, user)["device_key_missing"] is False


def test_a_program_on_the_desktop_is_no_reason_to_reconnect(isolated_database, rust_server):
    """Review 01.12.2026, M3: only her own desktop application could have shown the key and did not. A program that
    holds the device token (an MCP client) or reaches a route that offers no key (a project question over the bridge)
    left nothing out; telling the model to reconnect would name a cause that is not why nobody watches."""
    from uuid import uuid4

    from test_mcp_native_tasks import client as mcp_client, rpc

    owner, user = account()
    desktop = pair(owner)
    token, key = bearer(desktop["token"]), bearer(desktop["seat_token"])
    # Over MCP (`create_by_program`: the device token alone, no key is taken here).
    with mcp_client(desktop) as native:
        submitted = rpc(native, "lumen_server_submit", {"prompt": "Vom Programm", "idempotency_key": str(uuid4())})
    program = task(submitted["id"])
    assert program["watched"] is False and program["device_key_missing"] is False
    # A project question over the bridge: the route takes the device token alone.
    project = create(owner, "Projekt")
    current = owner.get("/api/project-collections/" + project["id"]).json()["project"]
    asked = token.post("/bridge/project-collections/" + project["id"] + "/questions", json=dict(
        request_id=str(uuid4()), revision=current["revision"], question="Welche Quellen gibt es?", project_chat=True, sources=[]))
    assert asked.status_code == 200, asked.text
    over_bridge = task(asked.json()["task"]["id"])
    assert over_bridge["watched"] is False and over_bridge["device_key_missing"] is False
    # Her conversation with the key is not flagged either; the one flagged case is a desktop without a key
    # (`test_the_task_remembers_whether_a_missing_key_is_why_nobody_watches`).
    assert flag(send(token).json()["id"]) is False
    assert flag(send(key).json()["id"]) is False


def test_a_change_without_the_key_waits_for_her_yes_like_that_of_a_routine_and_the_reason_is_in_the_rules(isolated_database):
    client, user = account()
    keyless = native_worker.running_task(user, watched=False, device_key_missing=True)
    held = tool_dispatch.invoke(keyless, "lumen_notes_create", dict(title="Direkt", body="x"))
    assert held["done"] is False and "setting for this area" in held["status"], held
    # Another run nobody watches gets the same: a routine has no desktop to reconnect.
    routine = routine_task(client, user)
    other = tool_dispatch.invoke(routine, "lumen_notes_create", dict(title="Zweite", body="x"))
    assert other["done"] is False and other["act"] != held["act"], other
    # What the model is told about the reason, and the way out, is in the rules of the run (`acts::KEY_MISSING`).
    from pathlib import Path

    text = (Path(__file__).parents[1] / "rust/src/acts.rs").read_text()
    rule = next(line for line in text.splitlines() if line.startswith("pub(crate) const KEY_MISSING"))
    assert REASON in rule and WAY in rule and "Desktop-Anwendung" in rule
    # A conversation she watches has the tool itself: it runs now.
    tool_dispatch.invoke(native_worker.running_task(user), "lumen_notes_create", dict(title="Sofort", body="x"))
    assert notes(user, "Sofort") == 1 and notes(user, "Direkt") == 0


def test_what_a_code_turn_without_the_key_loses_and_what_it_keeps():
    """The Code app's own file and shell tools belong to the engine, not to the catalogue; what a run nobody
    watches loses are the catalogue's tools that change at once (git, ports), and the reading ones stay;
    commands follow the rule of every run (`lumen_computer_run`). The doc (acts.md) says so; this pins the
    contract it rests on."""
    import tool_dispatch

    for name in ("lumen_code_git", "lumen_code_ports"):
        assert tool_dispatch.TOOLS[name]["effect"] == "changes", name
    for name in ("lumen_code_material_read", "lumen_code_result"):
        assert tool_dispatch.TOOLS[name].get("writes") is not True, name
    assert tool_dispatch.TOOLS["lumen_computer_run"]["effect"] == "sets_up"
