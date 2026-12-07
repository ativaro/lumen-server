"""`lumen_computer_run|status|stop` with `computer`: the person's own paired desktop. The desktop here is a
stand-in that speaks the two routes of Lumen Desktop's connection (`/bridge/programs/poll` and `/reply`);
what it does with a command Lumen Desktop covers in its own tree."""
import threading
import time
from contextlib import contextmanager
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException

import tool_dispatch
from native_worker import running_task
from test_auth import account
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_taskexec_tools import receipts
from test_vault_remote_unlock import mobile


@pytest.fixture(autouse=True)
def isolated(isolated_database, monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))


class Pc:
    """A paired desktop whose person lets Lumen use it (or not): asks, and answers each request once."""

    def __init__(self, server, token, switched_on, answer):
        self.switched_on, self.answer_of = switched_on, answer
        self.running, self.requests, self.stops, self.stop = [], [], [], threading.Event()
        self.asked = threading.Event()
        self.http = httpx.Client(base_url=str(server.base_url), headers={"Authorization": "Bearer " + token}, timeout=40)
        threading.Thread(target=self.ask, daemon=True).start()

    def body(self):
        return {"programs": [], **({"computer": {"running": list(self.running)}} if self.switched_on else {})}

    def ask(self):
        while not self.stop.is_set():
            self.asked.set()
            try:
                answer = self.http.post("/bridge/programs/poll", json=self.body())
            except httpx.HTTPError:
                time.sleep(.1)
                continue
            assert answer.status_code == 200, answer.text
            data = answer.json()
            for job in data.get("stop", []):
                self.stops.append(job)
                if job in self.running:
                    self.running.remove(job)
            if request := data["request"]:
                self.requests.append(request)
                threading.Thread(target=self.reply, args=(request,), daemon=True).start()

    def reply(self, request):
        if (message := self.answer_of(self, request["computer"])) is not None:
            self.http.post("/bridge/programs/reply", json={"id": request["id"], "message": message})


def echo(pc, request):
    return {"id": request["job"], "exit_code": 0, "running": False, "output": request.get("command", "") + "\n",
            "offset": 3, "more": False}


def person(name="Rechner"):
    owner, user = account()
    return owner, user, device(owner, name)


def device(owner, name="Rechner"):
    made = owner.post("/api/devices", json={"name": name, "capabilities": ["tasks"]})
    assert made.status_code == 200, made.text
    return made.json()


@contextmanager
def pc(server, paired, switched_on=True, answer=echo):
    host = Pc(server, paired["token"], switched_on, answer)
    try:
        assert host.asked.wait(10)
        time.sleep(1)  # its question is open
        yield host
    finally:
        host.stop.set()


def run(task, computer, command="echo hallo", name="lumen_computer_run", call=None, **fields):
    arguments = {"computer": computer, **fields}
    if name == "lumen_computer_run":
        arguments["command"] = command
    return tool_dispatch.invoke(task, name, arguments, call)


def refused(task, computer, *words, status=403, name="lumen_computer_run", **fields):
    with pytest.raises(HTTPException) as refusal:
        run(task, computer, name=name, **fields)
    assert refusal.value.status_code == status, refusal.value.detail
    assert all(word in refusal.value.detail for word in words), refusal.value.detail


def test_run_status_and_stop_reach_the_computer_with_a_receipt(rust_server):
    owner, user, desk = person()
    task = running_task(user, UUID(desk["id"]))
    with pc(rust_server, desk) as host:
        call = uuid4()
        done = run(task, desk["id"], "echo hallo", call=call, wait=7)
        assert done == {"id": call.hex, "exit_code": 0, "running": False, "output": "echo hallo\n", "offset": 3, "more": False}
        run(task, desk["id"], name="lumen_computer_status", id=call.hex, offset=3, wait=2)
        run(task, desk["id"], name="lumen_computer_stop", id=call.hex)
        assert [r["computer"] for r in host.requests] == [
            {"op": "run", "conversation": str(task["conversation_id"]), "job": call.hex, "command": "echo hallo", "wait": 7},
            {"op": "status", "conversation": str(task["conversation_id"]), "job": call.hex, "offset": 3, "wait": 2},
            {"op": "stop", "conversation": str(task["conversation_id"]), "job": call.hex}]
    kept = [r for r in receipts(task["id"]) if r["name"].startswith("lumen_computer_")]
    assert len(kept) == 3 and all(r["result"] for r in kept)


def test_switched_off_or_not_connected_says_so_at_once_and_sends_nothing(rust_server):
    owner, user, desk = person()
    task = running_task(user)
    started = time.monotonic()
    refused(task, desk["id"], "nicht verfügbar", "nichts an ihn gesendet", status=503)
    with pc(rust_server, desk, switched_on=False) as host:
        refused(task, desk["id"], "nicht verfügbar", status=503)
        assert host.requests == []
    assert time.monotonic() - started < 30
    # A computer of somebody else, and one nobody has.
    _, _, foreign = person()
    with pc(rust_server, foreign) as host:
        refused(task, foreign["id"], "lumen_devices_list", status=404)
        refused(task, str(uuid4()), "lumen_devices_list", status=404)
        refused(task, "mein-pc", "lumen_devices_list", status=404)
        assert host.requests == []


def test_only_the_persons_own_watched_conversation(rust_server):
    owner, user, desk = person()
    _, other = account()
    with pc(rust_server, desk) as host:
        refused(running_task(user, watched=False), desk["id"], "während sie zuschaut")
        # A subtask is never watched (test_rust_subtask); it may look at its own computer on the Server, not here.
        part = running_task(user, watched=False, delegated_by=running_task(user)["id"], delegated_generation=1)
        refused(part, desk["id"], "Teilaufträgen", name="lumen_computer_status", id="")
        # A member's question in the owner's shared Bestand gets none of the owner's tools, as everywhere.
        refused(running_task(user, initiator_id=other["id"]), desk["id"], "Mitglied", "nichts Persönliches")
        assert host.requests == []


def test_another_device_than_the_conversations_needs_device_control(rust_server):
    owner, user, desk = person()
    second = device(owner, "Zweiter")
    phone = mobile(user)
    handset = UUID(phone.get("/api/me").json()["user"]["device_id"])
    with pc(rust_server, desk) as host:
        # Another desktop of the same person has no device-control right.
        refused(running_task(user, UUID(second["id"])), desk["id"], "Geräte steuern")
        assert run(running_task(user, handset), desk["id"])["exit_code"] == 0
        access = f"/api/devices/{handset}/data-access"
        rights = owner.get(access).json()
        owner.put(access, json={"areas": [a for a in rights["areas"] if a != "device_control"],
                                "revision": rights["revision"]}).raise_for_status()
        refused(running_task(user, handset), desk["id"], "Geräte steuern")
        assert len(host.requests) == 1


def test_the_computers_refusal_is_the_tools_refusal(rust_server):
    owner, user, desk = person()
    with pc(rust_server, desk, answer=lambda pc, request: {"error": "Diesen Befehl kennt der Rechner nicht."}):
        refused(running_task(user), desk["id"], "Diesen Befehl kennt der Rechner nicht.", status=409,
                name="lumen_computer_status", id="f" * 32)


def test_a_missing_answer_is_unclear_and_never_success(rust_server):
    owner, user, desk = person()
    with pc(rust_server, desk, answer=lambda pc, request: None) as host:
        answer = run(running_task(user), desk["id"], name="lumen_computer_stop", id="f" * 32)
        assert set(answer) == {"id", "unclear"} and "Wiederhole nichts blind" in answer["unclear"]
        assert len(host.requests) == 1  # asked once, never repeated


def test_cancelling_the_task_tells_the_computer_which_command_to_end(rust_server):
    owner, user, desk = person()

    def long(pc, request):
        pc.running.append(request["job"])
        return {"id": request["job"], "exit_code": None, "running": True, "output": "", "offset": 0, "more": False}

    task, kept = running_task(user), running_task(user)
    with pc(rust_server, desk, answer=long) as host:
        first, second = uuid4(), uuid4()
        run(task, desk["id"], "sleep 900", call=first, wait=0)
        run(kept, desk["id"], "sleep 900", call=second, wait=0)
        time.sleep(1)
        assert host.stops == []
        cancelled = rust_server.post(f"/api/tasks/{task['id']}/cancel", headers=auth(owner))
        assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled", cancelled.text
        deadline = time.monotonic() + 10  # well below the 25 seconds a question stays open
        while first.hex not in host.stops:
            assert time.monotonic() < deadline, "the computer never heard of the cancel"
            time.sleep(.1)
        time.sleep(1)
        assert set(host.stops) == {first.hex} and host.running == [second.hex]
