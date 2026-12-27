"""MCP programs on the person's own computer: ordinary connected services whose last stretch is the
paired desktop asking the Server. The desktop here is a stand-in that speaks the two routes of
`lumen-service server-programs run` (Lumen Desktop covers that program in its own tree)."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

import native_worker
import tool_dispatch
from database import connection
from service_keys import ticket
from test_auth import account
from test_native_tools import running
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_taskexec import submit
from test_taskexec_tools import call, receipts, run, value

PROGRAM, OTHER = "a" * 32, "b" * 32
BRAVE = [{"id": PROGRAM, "name": "brave"}]
TOOLS = [{"name": "read_page", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
         {"name": "click", "inputSchema": {"type": "object"}}]


@pytest.fixture(autouse=True)
def isolated(isolated_database):
    yield


class Desk:
    """A paired desktop that offers programs: asks, and answers each request once as its program would."""

    def __init__(self, server, token, programs):
        self.programs, self.requests, self.stop = programs, [], threading.Event()
        self.http = httpx.Client(base_url=str(server.base_url), headers={"Authorization": "Bearer " + token}, timeout=40)
        threading.Thread(target=self.ask, daemon=True).start()

    def ask(self):
        while not self.stop.is_set():
            try:
                answer = self.http.post("/bridge/programs/poll", json={"programs": self.programs})
            except httpx.HTTPError:
                time.sleep(.1)
                continue
            if answer.status_code != 200:
                time.sleep(.1)
            elif request := answer.json()["request"]:
                self.requests.append(request)
                threading.Thread(target=self.answer, args=(request,), daemon=True).start()

    def offer(self, programs):
        """The list changes: said at once, not only when the open question ends."""
        self.programs = programs
        threading.Thread(target=lambda: self.http.post("/bridge/programs/poll", json={"programs": programs}), daemon=True).start()
        time.sleep(.5)

    def answer(self, request):
        message = request["message"]
        arguments = (message.get("params") or {}).get("arguments") or {}
        if message["method"] == "initialize":
            result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "stand-in", "version": "1"}}
        elif message["method"] == "tools/list":
            result = {"tools": TOOLS}
        else:
            time.sleep(arguments.get("wait", 0))
            result = {"content": [{"type": "text", "text": json.dumps(arguments, sort_keys=True)}]}
        self.http.post("/bridge/programs/reply", json={"id": request["id"], "message": {"jsonrpc": "2.0", "id": message["id"], "result": result}})


def computer(name="Rechner"):
    owner, user = account()
    # Offering programs needs no right of the device beyond being the person's paired desktop.
    device = owner.post("/api/devices", json={"name": name, "capabilities": ["tasks"]})
    assert device.status_code == 200, device.text
    return owner, user, device.json()


def offered(server, owner):
    answer = server.get("/api/services/mcp/programs", headers=auth(owner))
    assert answer.status_code == 200, answer.text
    return answer.json()


@contextmanager
def desk(server, owner, device, programs=BRAVE):
    host = Desk(server, device["token"], programs)
    try:
        deadline = time.monotonic() + 10
        while not any(row["device"] == device["id"] for row in offered(server, owner)):
            assert time.monotonic() < deadline, "the desktop never appeared"
            time.sleep(.05)
        yield host
    finally:
        host.stop.set()


def save(server, owner, body):
    return server.post("/api/services/mcp", headers=auth(owner), json=body)


def entry(device, program=PROGRAM, **extra):
    return {"id": str(uuid4()), "revision": 0, "title": "Browser", "program": {"device": device["id"], "id": program},
            "allow_tools": True, **extra}


def connect(server, owner, device):
    saved = save(server, owner, entry(device))
    assert saved.status_code == 200, saved.text
    return saved.json()


def relay(server, task, saved, identity=1, method="tools/call", name="click", arguments=None):
    params = {"name": name, "arguments": arguments or {}} if method == "tools/call" else {}
    return server.post("/api/internal/remote-mcp/" + saved["id"], timeout=30,
                       headers={"Authorization": "Bearer " + ticket(task, saved, "remote-mcp"), "Content-Type": "application/json"},
                       json={"jsonrpc": "2.0", "id": identity, "method": method, "params": params})


def service_receipts(task):
    return [row for row in receipts(task["id"]) if row["name"].startswith("remote_mcp.")]


def test_a_program_is_an_ordinary_service_and_a_run_reaches_it_with_a_receipt(monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user, device = computer()
    with desk(rust_server, owner, device) as host:
        assert offered(rust_server, owner) == [{"device": device["id"], "device_name": "Rechner", "connected": True, "programs": BRAVE}]
        saved = connect(rust_server, owner, device)
        assert saved["origin"] == "desktop://" + device["id"] and not saved["target_approval_required"]
        assert saved["program"] == {"device": device["id"], "id": PROGRAM, "name": "brave"}
        row, = rust_server.get("/api/services/mcp", headers=auth(owner)).json()
        assert row["connected"] is True and row["program"]["device_name"] == "Rechner"
        # It is no stored HTTP access and cannot be the house.
        assert rust_server.get("/api/services", headers=auth(owner)).json() == []
        levels = rust_server.get("/api/acts/levels", headers=auth(owner)).json()
        assert levels["houses"] == []
        house = rust_server.put("/api/acts/levels", headers=auth(owner), json={"revision": levels["revision"], "house_service": saved["id"]})
        assert house.status_code == 409, house.text
        seen = {}

        def respond(task, context, check, progress):
            native = task["_native"]
            (alias, remote), = native["remote_mcp"].items()
            seen["timeout"] = remote.get("timeout")
            headers = {**remote["headers"], "Accept": "application/json, text/event-stream"}

            def send(**body):
                return httpx.post(remote["url"], headers=headers, timeout=20, json={"jsonrpc": "2.0", **body})

            seen["opened"] = send(id=1, method="initialize", params={"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "synthetic", "version": "1"}}).json()
            seen["noted"] = send(method="notifications/initialized").status_code
            seen["stream"] = httpx.get(remote["url"], headers=headers, timeout=20).status_code
            seen["listed"] = send(id=2, method="tools/list").json()
            seen["called"] = send(id=3, method="tools/call", params={"name": "click", "arguments": {"x": 1}}).json()
            seen["status"] = value(call(native, "lumen_vault_mcp_status", {}, 4))
            check()
            return "Done"

        monkeypatch.setattr(native_worker, "respond", respond)
        identity = submit(owner, tools=True)
        step, task = run(identity)
        assert task["state"] == "completed", task["error"]
        assert seen["opened"]["result"]["protocolVersion"] == "2025-11-25" and seen["timeout"] == 86_400_000
        # Notifications are answered here, there is no stream; only requests reach the computer, each once.
        assert (seen["noted"], seen["stream"]) == (202, 405)
        assert [tool["name"] for tool in seen["listed"]["result"]["tools"]] == ["read_page", "click"]
        assert seen["called"]["id"] == 3 and seen["called"]["result"]["content"][0]["text"] == '{"x": 1}'
        assert [request["message"]["method"] for request in host.requests] == ["initialize", "tools/list", "tools/call"]
        assert {request["program"] for request in host.requests} == {PROGRAM}
        assert seen["status"][0]["connected"] is True and seen["status"][0]["program"]["name"] == "brave"
        receipt, = service_receipts(task)
        assert receipt["name"] == f"remote_mcp.{saved['id']}.click" and receipt["state"] == "completed"
        assert receipt["result"]["uncertain"] is False
        assert receipt["source_revisions"]["_remote_mcp"]["origin"] == "desktop://" + device["id"]


def test_two_runs_use_one_program_at_once_and_each_gets_its_own_answer(rust_server):
    owner, user, device = computer()
    with desk(rust_server, owner, device) as host:
        saved = connect(rust_server, owner, device)
        tasks = [running(owner, user), running(owner, user)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(relay, rust_server, tasks[0], saved, 1, "tools/call", "click", {"n": 1, "wait": 1.5})
            time.sleep(.2)
            fast = pool.submit(relay, rust_server, tasks[1], saved, 1, "tools/call", "click", {"n": 2})
            answers = [fast.result(timeout=15), slow.result(timeout=15)]
        assert [answer.status_code for answer in answers] == [200, 200], [answer.text for answer in answers]
        assert [json.loads(answer.json()["result"]["content"][0]["text"])["n"] for answer in answers] == [2, 1]
        assert len({request["id"] for request in host.requests}) == 2
        assert [row["state"] for task in tasks for row in service_receipts(task)] == ["completed", "completed"]


def test_without_the_computer_or_the_entry_nothing_is_sent_and_no_receipt_begins(rust_server):
    owner, user, device = computer()
    with desk(rust_server, owner, device) as host:
        saved = connect(rust_server, owner, device)
        task = running(owner, user)
        # The entry is removed on the computer.
        host.offer([])
        answer = relay(rust_server, task, saved)
        assert answer.status_code == 200 and answer.json()["error"]["code"] == -32600, answer.text
        assert "nicht verbunden" in answer.json()["error"]["message"]
        assert rust_server.get("/api/services/mcp", headers=auth(owner)).json()[0]["connected"] is False
    # A server that was never asked by the computer.
    rust_server.rust_restart()
    answer = relay(rust_server, task, saved, 2)
    assert answer.json()["error"]["code"] == -32600
    assert service_receipts(task) == [] and offered(rust_server, owner) == []
    # The saved connection can still be edited, and keeps its program.
    renamed = save(rust_server, owner, {"id": saved["id"], "revision": saved["revision"], "title": "Anders", "allow_tools": True, "enabled": False})
    assert renamed.status_code == 200 and renamed.json()["program"] == saved["program"], renamed.text


def test_a_removed_computer_or_connection_fails_alone(monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user, device = computer()
    with desk(rust_server, owner, device):
        saved = connect(rust_server, owner, device)
        seen = {}

        def respond(task, context, check, progress):
            (_, remote), = task["_native"]["remote_mcp"].items()
            assert owner.delete("/api/devices/" + device["id"]).status_code == 200
            seen["refused"] = httpx.post(remote["url"], headers={**remote["headers"], "Accept": "application/json"}, timeout=10,
                                         json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "click", "arguments": {}}}).status_code
            check()
            return "Went on without the computer"

        monkeypatch.setattr(native_worker, "respond", respond)
        identity = submit(owner, tools=True)
        step, task = run(identity)
        assert task["state"] == "completed" and seen["refused"] == 403, (task["error"], seen)

        # The next run is not offered the connection and is otherwise an ordinary run.
        def after(task, context, check, progress):
            seen["after"] = task["_native"]["remote_mcp"]
            check()
            return "Done"

        monkeypatch.setattr(native_worker, "respond", after)
        identity = submit(owner, tools=True)
        step, task = run(identity)
        assert task["state"] == "completed" and seen["after"] == {}, task["error"]
        row, = rust_server.get("/api/services/mcp", headers=auth(owner)).json()
        assert row["program"]["device_name"] is None and row["connected"] is False
        later = running(owner, user)
        assert relay(rust_server, later, saved).status_code == 403
        assert tool_dispatch.catalogue(later)
        assert rust_server.delete("/api/services/" + saved["id"], headers=auth(owner)).status_code == 200
        assert relay(rust_server, later, saved).status_code in (403, 404, 409)


def test_only_the_persons_own_desktop_offers_and_answers(rust_server):
    owner, user, device = computer()
    stranger, other, theirs = computer("Fremd")

    def ask(headers, body=None):
        return rust_server.post("/bridge/programs/poll", headers=headers, json=body or {"programs": []}, timeout=40)

    assert ask(auth(owner)).status_code == 401
    assert ask({"Authorization": "Bearer unknown"}).status_code == 401
    phone = owner.post("/api/devices", json={"name": "Telefon", "capabilities": ["desktop"]}).json()
    with connection() as db:
        db.execute("UPDATE devices SET kind='mobile' WHERE id=%s", (phone["id"],))
    assert ask({"Authorization": "Bearer " + phone["token"]}).status_code == 403
    token = {"Authorization": "Bearer " + device["token"]}
    for body in ({"programs": [{"id": "short", "name": "x"}]}, {"programs": BRAVE + BRAVE},
                 {"programs": [{"id": PROGRAM, "name": ""}]}, {"programs": [], "extra": 1}):
        assert ask(token, body).status_code == 422, body
    with desk(rust_server, owner, device) as host:
        assert offered(rust_server, stranger) == []
        # Another account cannot connect this computer, and an unknown program connects nothing.
        assert save(rust_server, stranger, entry(device)).status_code == 409
        assert save(rust_server, owner, entry(device, OTHER)).status_code == 409
        assert save(rust_server, owner, entry(theirs)).status_code == 409
        # A program has no address, header or login, and a connection does not change its sort.
        for wrong in ({"url": "https://192.168.120.30/mcp"}, {"headers": {"Authorization": "x"}}, {"oauth": True}, {"allow_plaintext": True}):
            assert save(rust_server, owner, entry(device, **wrong)).status_code == 422, wrong
        saved = connect(rust_server, owner, device)
        task = running(owner, user)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(relay, rust_server, task, saved, 1, "tools/call", "click", {"wait": 1.5})
            deadline = time.monotonic() + 10
            while not host.requests:
                assert time.monotonic() < deadline
                time.sleep(.02)
            forged = rust_server.post("/bridge/programs/reply", headers={"Authorization": "Bearer " + theirs["token"]},
                                      json={"id": host.requests[0]["id"], "message": {"jsonrpc": "2.0", "id": 1, "result": {"content": []}}})
            assert forged.status_code == 409, forged.text
            answer = pending.result(timeout=15)
        assert answer.json()["result"]["content"][0]["text"] == '{"wait": 1.5}'
        # Another account's run gets nothing from this connection.
        assert relay(rust_server, running(stranger, other), saved).status_code in (403, 404)
        assert len(host.requests) == 1


def test_an_unwatched_run_and_a_routine_only_read_and_only_where_selected(rust_server):
    owner, user, device = computer()
    with desk(rust_server, owner, device) as host:
        saved = connect(rust_server, owner, device)
        task = running(owner, user)
        with connection() as db:
            task = db.execute("UPDATE tasks SET watched=false WHERE id=%s RETURNING *", (task["id"],)).fetchone()
        assert relay(rust_server, task, saved, 2, "tools/list").status_code == 200
        assert relay(rust_server, task, saved, 4, name="read_page").status_code == 200
        # A change waits for her on a card: it does not reach the program, and the run starts nothing new.
        held = relay(rust_server, task, saved, 3)
        assert held.status_code == 403 and "Karte" in held.text, held.text
        assert relay(rust_server, task, saved, 8, name="read_page").status_code == 409
        assert [request["message"].get("params", {}).get("name") for request in host.requests] == [None, "read_page"]
        # A routine reaches the program only once the person chose it for this connection.
        routine = owner.post("/api/routines", json={"name": "Seite lesen", "kind": "assistant"}).json()
        task = running(owner, user)
        with connection() as db:
            task = db.execute("UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true,watched=false WHERE id=%s RETURNING *",
                              (routine["id"], routine["revision"], task["id"])).fetchone()
        assert relay(rust_server, task, saved, 5, name="read_page").status_code == 403
        chosen = rust_server.put(f"/api/services/mcp/{saved['id']}/routines", headers=auth(owner),
                                 json={"revision": saved["revision"], "ids": [routine["id"]], "allow_tools": True})
        assert chosen.status_code == 200, chosen.text
        # The connection changed: what its program reads is learnt from its list again.
        assert relay(rust_server, task, chosen.json(), 6, "tools/list").status_code == 200
        assert relay(rust_server, task, chosen.json(), 7, name="read_page").status_code == 200


def test_the_former_browser_path_is_gone_and_its_right_leaves_saved_devices(rust_server):
    owner, user, device = computer()
    token = {"Authorization": "Bearer " + device["token"]}
    for path in ("/bridge/browser/access", "/bridge/browser/poll", "/bridge/browser/reply"):
        assert rust_server.post(path, headers=token, json={}).status_code == 404, path
    assert rust_server.get("/api/browsers/conversation/" + str(uuid4()), headers=auth(owner)).status_code == 404
    assert not [name for name in tool_dispatch.CONTRACT["tools"] if name.startswith("lumen_browser")]
    assert owner.post("/api/devices", json={"name": "Alt", "capabilities": ["desktop", "browser"]}).status_code == 422
    with connection() as db:
        before = db.execute("UPDATE devices SET capabilities=ARRAY['desktop','browser','tasks'] WHERE id=%s RETURNING permissions_revision",
                            (device["id"],)).fetchone()
        db.execute((Path(__file__).resolve().parents[1] / "server/migrations/277_browser_right_removed.sql").read_text())
        after = db.execute("SELECT capabilities,permissions_revision FROM devices WHERE id=%s", (device["id"],)).fetchone()
    assert after["capabilities"] == ["desktop", "tasks"] and after["permissions_revision"] == before["permissions_revision"]
    path = "/api/devices/" + device["id"] + "/data-access"
    current = owner.get(path).json()
    assert owner.put(path, json={"areas": ["tasks", "notes"], "revision": current["revision"]}).status_code == 200
