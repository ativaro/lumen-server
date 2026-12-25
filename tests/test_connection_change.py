"""A connection that changes while a run works locks only that service. With the real engine
(`LUMEN_OPENCODE_BIN`, or the image's `/usr/local/bin/opencode`), a scripted model provider and a counting service."""
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

import service_keys
from database import connection
from provider_wait_stand_in import TEXT
from rust_tool_fixture import drive_tools as drive_tools  # noqa: F401
from test_auth import account
from test_provider_wait import ENGINE, UNNAMED, due, row, stand_in as stand_in, work  # noqa: F401  (stand_in: fixture)
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_rust_mcp_watch import peer as peer  # noqa: F401
from test_rust_task_rerun import changing, header_connection, order, restart
from test_taskexec import submit

pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")

#: The engine's MCP client connects the older way.
handshake = pytest.mark.parametrize("peer", ["handshake"], indirect=True)
NAMES = ("lager", "versand", "einkauf")


def tool(connection, name):
    """The name under which the engine offers a tool of a connection."""
    return f"m_{connection.replace('-', '')[:12]}_{name}"


def send(connection, name):
    return tool(connection, "write_state"), order(name)


def read(connection):
    return tool(connection, "read_state"), {"limit": 1}


def saved_again(owner, peer, connection, **change):
    saved, = [one for one in owner.get("/api/services/mcp").json() if one["id"] == connection]
    owner.post("/api/services/mcp", json={**dict(
        id=connection, revision=saved["revision"], title="Synthetic MCP, renamed", url=peer["origin"] + "/mcp",
        headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=True), **change}).raise_for_status()


CHANGES = {
    "saved again": (lambda owner, peer, one: saved_again(owner, peer, one), "inzwischen geändert"),
    "disabled": (lambda owner, peer, one: saved_again(owner, peer, one, enabled=False), "nicht mehr freigegeben"),
    "removed": (lambda owner, peer, one: owner.delete(f"/api/services/{one}").raise_for_status(), "widerrufen"),
}


class Run:
    """One run of hers over two connections to the counting service: `used` and `other`."""

    def __init__(self, request, monkeypatch, peer, stand_in, vault=False):
        self.peer, self.stand_in = peer, stand_in
        if vault:
            self.native, self.owner, _ = changing("Vault release renewed", monkeypatch, request, peer)
            self.other = self.owner.get("/api/services/mcp").json()[0]["id"]
        else:
            self.native = request.getfixturevalue("rust_server")
            monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(self.native.base_url).rstrip("/"))
            self.owner, _ = account()
            self.other = header_connection(self.owner, peer)["id"]
        self.used = header_connection(self.owner, peer)["id"]
        with connection() as db:
            user = db.execute("SELECT user_id FROM service_access WHERE id=%s", (self.used,)).fetchone()["user_id"]
        service_keys.store_provider(user, dict(provider="warte", api_key="synthetic-only-key",
                                               base_url=f"{stand_in.origin}/v1", model="warte/warte"))
        self.read, self.changed = [], False

    def script(self, steps, change=None, before=1):
        """The model takes `steps` one after the other; `change` happens before its request number `before`."""
        def respond(value):
            results = [message["content"] for message in value["messages"] if message["role"] == "tool"]
            self.read[:] = results
            if change and len(results) == before and not self.changed:
                self.changed = True
                change()
            if len(results) >= len(steps):
                return None
            name, arguments = steps[len(results)]
            offered = [one["function"]["name"] for one in value["tools"]]
            if name in offered or not name.startswith("lumen_"):
                return name, arguments
            # One of Lumen's own: listed directly, or behind the tool that calls the others.
            direct = next((one for one in offered if one.endswith(f"_{name}")), None)
            if direct:
                return direct, arguments
            return next(one for one in offered if one.endswith("lumen_tool_call")), {"name": name, "arguments": arguments}

        self.stand_in.script = respond

    def start(self):
        self.identity = submit(self.owner, "Schick den Stand an Lager, Versand und Einkauf", tools=True)
        work()

    def completed(self):
        task = row(self.identity)
        assert task["state"] == "completed" and task["result"] == TEXT, (task["state"], task["error"], self.read)


@handshake
@pytest.mark.parametrize("change", CHANGES)
def test_an_unused_connection_may_change_while_the_run_works(change, request, monkeypatch, peer, stand_in,
                                                            isolated_database):
    run = Run(request, monkeypatch, peer, stand_in)
    run.script([send(run.used, name) for name in NAMES],
               lambda: CHANGES[change][0](run.owner, run.peer, run.other))
    run.start()
    run.completed()
    assert run.changed and run.peer["writes"] == [order(name) for name in NAMES], run.read


@handshake
@pytest.mark.parametrize("change", CHANGES)
def test_a_used_connection_that_changes_is_locked_alone(change, request, monkeypatch, peer, stand_in,
                                                       isolated_database):
    run = Run(request, monkeypatch, peer, stand_in)
    alter, reason = CHANGES[change]
    run.script([send(run.used, "lager"), send(run.used, "versand"), read(run.used),
                ("lumen_tasks_list", {}), send(run.other, "einkauf")],
               lambda: alter(run.owner, run.peer, run.used))
    run.start()
    run.completed()
    # Nothing more reaches the changed service; Lumen's own tools and the other service go on.
    assert run.peer["writes"] == [order("lager"), order("einkauf")], run.read
    assert reason in run.read[1] and reason in run.read[2], run.read
    assert "Schick den Stand" in run.read[3] and "Written" in run.read[4], run.read


def during_the_write(peer, act):
    """`act` happens after the service has written and before it answers."""
    peer["block_write"] = True

    def meanwhile():
        assert peer["call_ready"].wait(30)
        act()
        time.sleep(1)  # Lumen looks at the connection twice a second
        peer["block_write"] = False
        peer["call_release"].set()

    helper = threading.Thread(target=meanwhile)
    helper.start()
    return helper


@handshake
@pytest.mark.parametrize("change", CHANGES)
def test_a_call_that_went_out_before_the_change_is_called_unclear(change, request, monkeypatch, peer, stand_in,
                                                                 isolated_database):
    run = Run(request, monkeypatch, peer, stand_in)
    helper = during_the_write(peer, lambda: CHANGES[change][0](run.owner, run.peer, run.used))
    run.script([send(run.used, "lager"), send(run.other, "einkauf")])
    run.start()
    helper.join()
    run.completed()
    assert run.peer["writes"] == [order("lager"), order("einkauf")], run.read
    assert "unklar, ob er ausgeführt wurde" in run.read[0] and "Written" in run.read[1], run.read


@handshake
def test_a_new_try_may_read_the_receipt_of_an_unclear_call(request, monkeypatch, peer, stand_in, isolated_database):
    run = Run(request, monkeypatch, peer, stand_in)
    helper = during_the_write(peer, lambda: run.owner.post(f"/api/tasks/{run.identity}/cancel").raise_for_status())
    run.script([send(run.used, "lager")])
    run.start()
    helper.join()
    with connection() as db:
        receipt = db.execute("SELECT c.id,t.conversation_id,c.result->>'uncertain' AS uncertain FROM assistant_tool_calls c "
                             "JOIN tasks t ON t.id=c.task_id WHERE t.id=%s", (run.identity,)).fetchone()
    assert receipt["uncertain"] == "true"
    run.script([("lumen_conversation_read", dict(view="call", id=str(receipt["id"]),
                                                 conversation=str(receipt["conversation_id"])))])
    fresh = restart(run.native, run.owner, run.owner.get(f"/api/tasks/{run.identity}").json())
    assert fresh.status_code == 200, fresh.text
    run.identity = fresh.json()["id"]
    work()
    run.completed()
    assert "lager@example.test" in run.read[0] and run.peer["writes"] == [order("lager")], run.read


@handshake
def test_the_end_of_the_vault_release_of_an_unused_connection_ends_no_run(request, monkeypatch, peer, stand_in,
                                                                         isolated_database):
    run = Run(request, monkeypatch, peer, stand_in, vault=True)
    run.script([send(run.used, name) for name in NAMES],
               lambda: run.native.delete(f"/api/services/mcp/{run.other}/grant",
                                         headers=auth(run.owner)).raise_for_status())
    run.start()
    run.completed()
    assert run.changed and run.peer["writes"] == [order(name) for name in NAMES], run.read


@handshake
@pytest.mark.parametrize("which", ["unused", "used"])
def test_a_connection_that_changes_while_the_run_waits_ends_no_run(which, request, monkeypatch, peer, stand_in,
                                                                  isolated_database):
    """The provider takes no requests for a while; the run goes on in its saved session."""
    run = Run(request, monkeypatch, peer, stand_in)
    changed = run.used if which == "used" else run.other
    run.script([send(run.used, "lager"), send(run.used, "versand"), send(run.other, "einkauf")])
    stand_in.after, stand_in.refuse = 1, UNNAMED
    run.start()
    assert row(run.identity)["state"] == "queued" and row(run.identity)["engine_session"], row(run.identity)["error"]
    saved_again(run.owner, run.peer, changed)
    stand_in.refuse = None
    due(run.identity)
    work()
    run.completed()
    expected = ["lager", "versand", "einkauf"] if which == "unused" else ["lager", "einkauf"]
    assert run.peer["writes"] == [order(name) for name in expected], run.read
