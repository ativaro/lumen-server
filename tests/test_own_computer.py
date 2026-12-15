"""Lumen's own computer (`rust/src/own_computer.rs`): a shell with one folder per conversation, behind the real
kernel boundary of `isolate`, served by the real `lumen-backend code-runtime` and used by the tools of a run."""
from base64 import b64decode
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from accounts import no_quiet
from database import connection
from code_fixtures import fake_runtime as fake_runtime
from rust_tool_fixture import drive_tools as drive_tools
from test_auth import account
from test_code_external_execution import AGENT, AGENTS
from test_paired_computer import done, looked
from test_rust_api import rust_server as rust_server
from test_taskexec_routine import due

TOKEN = "synthetic-runtime-token-" * 2
COMPUTER = {"lumen_computer_run", "lumen_computer_status", "lumen_computer_stop"}
ONLINE = "python3 -c 'import socket; socket.socket(); print(\"network\")'"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Computer:
    def __init__(self, root, binary):
        self.root, self.binary = root, binary
        self.port, self.runtime_port = free_port(), free_port()
        self.start()

    def start(self):
        env = dict(PATH=os.environ["PATH"], LUMEN_CODE_ROOT=str(self.root), LUMEN_CODE_RUNTIME_TOKEN=TOKEN,
                   LUMEN_CODE_RUNTIME_PORT=str(self.runtime_port), LUMEN_COMPUTER_PORT=str(self.port),
                   LUMEN_CODE_AGENT_DIR=str(AGENTS), LUMEN_CODE_SSH_TARGETS=str(self.root.parent / "targets.json"))
        self.process = subprocess.Popen([self.binary, "code-runtime"], env=env)
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=60,
                                   headers={"Authorization": "Bearer " + TOKEN})
        deadline = time.monotonic() + 15
        while True:
            try:
                if self.client.post("/status", json=dict(owner=str(uuid4()), conversation=str(uuid4()))).status_code == 200:
                    return
            except httpx.TransportError:
                if self.process.poll() is not None or time.monotonic() > deadline:
                    self.process.kill()
                    pytest.fail("the code runtime serves no computer")
                time.sleep(0.05)

    def stop(self):
        self.client.close()
        self.process.send_signal(signal.SIGTERM)
        assert self.process.wait(timeout=20) == 0

    def ask(self, operation, desk, status=200, **body):
        reply = self.client.post("/" + operation, json=dict(owner=desk[0], conversation=desk[1], **body))
        assert reply.status_code == status, reply.text
        return reply.json()

    def run(self, desk, command, wait=30, task=None, network=True):
        return self.ask("run", desk, command=command, wait=wait, task=task or str(uuid4()), network=network)

    def folder(self, desk):
        return self.root / ".computer" / desk[0] / desk[1]


@pytest.fixture
def computer(tmp_path, monkeypatch, drive_tools):
    running = Computer(tmp_path / "code-projects", str(drive_tools))
    monkeypatch.setenv("LUMEN_COMPUTER_URL", f"http://127.0.0.1:{running.port}")
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", TOKEN)
    try:
        yield running
    finally:
        if running.process.poll() is None:
            running.stop()


def desk():
    return str(uuid4()), str(uuid4())


def processes(word):
    """Running processes of this machine whose command line holds `word`."""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and word.encode() in (entry / "cmdline").read_bytes().replace(b"\0", b" "):
                if (entry / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                    found.append(int(entry.name))
        except OSError:
            pass
    return found


def gone(word):
    deadline = time.monotonic() + 10
    while processes(word):
        assert time.monotonic() < deadline, processes(word)
        time.sleep(0.05)


def test_commands_run_in_the_folder_of_their_conversation_behind_the_boundary(computer):
    mine = desk()
    first = computer.run(mine, "echo kept > note.txt; printf '#!/bin/sh\\necho own script\\n' > s.sh; chmod +x s.sh; ./s.sh;"
                               " python3 -c 'print(6*7)'; echo \"$HOME|$TMPDIR\"; echo warn >&2;"
                               " git init -q repo && cd repo && echo a > a && git add a && git commit -qm one && git log --format=%an")
    assert (first["exit_code"], first["running"], first["more"]) == (0, False, False), first
    box = str(computer.folder(mine) / "box")
    assert first["output"].splitlines() == ["own script", "42", f"{box}|{box}", "warn", "Lumen"], first["output"]
    # A new process each time; the files stay for the follow-up.
    assert computer.run(mine, "cat note.txt; cd /; true")["output"] == "kept\n"
    assert computer.run(mine, "pwd")["output"] == box + "\n"
    assert computer.run(mine, "exit 7")["exit_code"] == 7
    # Longer than one program argument may be: the command comes on standard input.
    assert computer.run(mine, "x='" + "ä" * 90_000 + "'; echo ${#x}")["output"] == "90000\n"
    # Nobody else's folder, nothing beside its own: not the kept output, the controller or a code project.
    project = computer.root / str(uuid4()) / str(uuid4())
    project.mkdir(parents=True)
    (project / "secret.txt").write_text("project secret")
    for other in (desk(), (mine[0], str(uuid4()))):
        for path in (computer.folder(mine) / "box/note.txt", project / "secret.txt", computer.root / ".controller.lock"):
            refused = computer.run(other, f"cat {path}")
            assert refused["exit_code"] != 0 and "Permission denied" in refused["output"], refused
    for command in ("ls ../jobs", "touch ../escape", f"cat /proc/{computer.process.pid}/environ", "touch /tmp/escape-own-computer"):
        refused = computer.run(mine, command)
        assert refused["exit_code"] != 0 and "Permission denied" in refused["output"], refused
    # The services beside it stay closed: the API, the runtime and the computer itself.
    for port in (8090, computer.runtime_port, computer.port):
        refused = computer.run(mine, f"python3 -c 'import socket; socket.create_connection((\"127.0.0.1\", {port}), 2)'")
        assert refused["exit_code"] == 1 and "PermissionError" in refused["output"], (port, refused)
    # The environment holds nothing of the service.
    assert TOKEN not in computer.run(mine, "env")["output"]


def test_without_network_a_command_has_no_socket_at_all(computer):
    mine = desk()
    assert computer.run(mine, ONLINE)["output"] == "network\n"
    offline = computer.run(mine, ONLINE, network=False)
    assert offline["exit_code"] == 1 and "PermissionError" in offline["output"]


def test_a_command_gets_the_packet_pairs_a_browser_needs_and_no_other_way_out(computer):
    probe = ("python3 -c 'import socket\n"
             "a, b = socket.socketpair(type=socket.SOCK_SEQPACKET); a.send(b\"ok\"); print(b.recv(2).decode())\n"
             "for open_one in (lambda: socket.socketpair(type=socket.SOCK_DGRAM), lambda: socket.socket(socket.AF_UNIX)):\n"
             "    try: open_one(); print(\"open\")\n"
             "    except PermissionError: print(\"closed\")'")
    assert computer.run(desk(), probe)["output"] == "ok\nclosed\nclosed\n"


def test_a_server_is_reached_by_a_second_command_and_stopped_with_its_children(computer):
    mine = desk()
    served = computer.run(mine, "echo hello > index.html; python3 -m http.server $PORT --bind 127.0.0.1 > server.log 2>&1 & echo started")
    assert (served["exit_code"], served["running"], served["output"]) == (0, True, "started\n"), served
    fetch = "for i in $(seq 100); do curl -fs http://127.0.0.1:$PORT/index.html && exit; sleep 0.1; done; exit 1"
    assert computer.run(mine, fetch)["output"] == "hello\n"
    # One command cannot end another: only `stop` reaches it.
    pid = processes(f"http.server {served['port']}")
    assert len(pid) == 1
    assert "not permitted" in computer.run(mine, f"kill {pid[0]}")["output"]
    assert computer.ask("stop", mine, id=served["id"]) == {"id": served["id"], "stopped": True, "exit_code": 0}
    gone(f"http.server {served['port']}")
    assert computer.run(mine, "curl -fs -m 2 http://127.0.0.1:$PORT/index.html")["exit_code"] != 0
    # A command that is still running, with a child in its group and one that left it.
    long = computer.run(mine, "echo begun; setsid sleep 61.7531 & sleep 61.7532 & sleep 61.7533", wait=1)
    assert (long["exit_code"], long["running"], long["output"]) == (None, True, "begun\n"), long
    listed = computer.ask("status", mine)["processes"]
    assert [row["running"] for row in listed if row["id"] == long["id"]] == [True]
    assert computer.ask("stop", mine, id=long["id"])["stopped"] is True
    for word in ("sleep 61.7531", "sleep 61.7532", "sleep 61.7533"):
        gone(word)
    after = computer.ask("status", mine, id=long["id"])
    assert after["exit_code"] is not None and after["running"] is False
    # Waiting returns as soon as the command ends.
    slow = computer.run(mine, "sleep 1; echo done", wait=0)
    assert slow["exit_code"] is None
    started = time.monotonic()
    assert computer.ask("status", mine, id=slow["id"], wait=60)["output"] == "done\n"
    assert time.monotonic() - started < 20
    computer.ask("status", mine, status=404, id="0" * 32)
    computer.ask("stop", desk(), status=404, id=slow["id"])


def test_long_output_shows_its_end_and_is_read_on_in_parts(computer):
    mine = desk()
    long = computer.run(mine, "seq 20000")
    assert long["output"].endswith("19999\n20000\n") and long["more"] is False and long["earlier_bytes_not_shown"] > 0
    first = computer.ask("status", mine, id=long["id"], offset=0)
    assert first["output"].startswith("1\n2\n3\n") and first["more"] is True and len(first["output"]) == 12_000
    text, part = first["output"], first
    while part["more"]:
        part = computer.ask("status", mine, id=long["id"], offset=part["offset"])
        text += part["output"]
    assert text == "".join(f"{n}\n" for n in range(1, 20001))
    assert computer.ask("status", mine, id=long["id"], offset=part["offset"])["output"] == ""
    # No part splits a character.
    umlauts = computer.run(mine, "python3 -c 'print(\"x\" + \"ä\" * 20000)'")
    start = computer.ask("status", mine, id=umlauts["id"], offset=0)
    rest = computer.ask("status", mine, id=umlauts["id"], offset=start["offset"])
    assert "�" not in start["output"] + rest["output"] + umlauts["output"]


def test_a_cancel_ends_what_the_task_started_and_a_restart_starts_nothing_again(computer):
    mine, task, other = desk(), str(uuid4()), str(uuid4())
    kept = computer.run(mine, "echo once >> ran; exit 3")
    cancelled = computer.run(mine, "setsid sleep 62.4411 & sleep 62.4412", wait=0, task=task)
    running = computer.run(mine, "echo once >> ran; sleep 63.5511", wait=1, task=other)
    assert computer.client.post("/cancel", json={"task": task}).json() == {"commands": 1}
    gone("sleep 62.4411")
    gone("sleep 62.4412")
    assert processes("sleep 63.5511")
    # A start that was already on its way when the cancel came does not happen.
    computer.ask("run", mine, status=409, command="sleep 64.1", wait=0, task=task, network=True)
    computer.stop()
    gone("sleep 63.5511")
    computer.start()
    after = computer.ask("status", mine, id=running["id"])
    assert after["exit_code"] == 125 and after["running"] is False and "neu gestartet" in after["interrupted"]
    ended = computer.ask("status", mine, id=kept["id"])
    assert ended["exit_code"] == 3 and "interrupted" not in ended
    assert computer.run(mine, "cat ran")["output"] == "once\nonce\n"
    assert not processes("sleep 63.5511")


# ---- the tools of a run ----

def chat(user, **fields):
    return native_worker.running_task(user, tools_enabled=True, **fields)


def use(task, command, **arguments):
    return tool_dispatch.invoke(task, "lumen_computer_run", dict(command=command, **arguments))


def offered(task):
    return {tool["name"] for tool in tool_dispatch.catalogue(task)} & COMPUTER


def routine(client, user):
    identity = due(client, dict(name="Rechnen", kind="assistant", prompt="Rechne."))
    with connection() as db:
        revision = db.execute("SELECT revision FROM routines WHERE id=%s", (identity,)).fetchone()["revision"]
    return chat(user, routine_id=identity, routine_revision=revision, watched=False)


def read(task, name):
    with connection() as db:
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,finished)
            SELECT %s,id,data_owner,actor_id,%s,'{}',%s,'completed',now() FROM tasks WHERE id=%s""", (uuid4(), name, Jsonb({}), task["id"]))


def test_every_run_has_the_computer_by_the_rights_of_the_person(computer, isolated_database):
    client, user = account()
    first = chat(user)
    assert offered(first) == COMPUTER and offered(routine(client, user)) == COMPUTER
    made = use(first, "echo $((6*7)) > answer; cat answer")
    assert (made["exit_code"], made["output"]) == (0, "42\n") and "network" not in made
    # The follow-up of the conversation and its subtask see the folder; another conversation and another person do not.
    follow = chat(user, conversation_id=first["conversation_id"])
    assert use(follow, "cat answer")["output"] == "42\n"
    part = native_worker.running_task(user, delegated_by=follow["id"], delegated_generation=follow["generation"],
                                      watched=False, tools_enabled=True)
    assert offered(part) == {"lumen_computer_status"}
    assert tool_dispatch.invoke(part, "lumen_computer_status", {"id": made["id"]})["output"] == "42\n"
    assert use(chat(user), "cat answer")["exit_code"] == 1
    _, stranger = account()
    foreign = chat(stranger)
    assert tool_dispatch.invoke(foreign, "lumen_computer_status", {}) == {"processes": [], "older_not_shown": 0}
    with pytest.raises(HTTPException) as unknown:
        tool_dispatch.invoke(foreign, "lumen_computer_status", {"id": made["id"]})
    assert unknown.value.status_code == 404
    listed = tool_dispatch.invoke(follow, "lumen_computer_status", {})["processes"]
    assert [row["command"] for row in listed] == ["echo $((6*7)) > answer; cat answer", "cat answer"]
    with connection() as db:
        receipt = db.execute("SELECT state,result FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_computer_run'", (first["id"],)).fetchone()
    assert receipt["state"] == "completed" and receipt["result"]["output"] == "42\n"
    # A command read something foreign: from now on the outflow guard holds for the conversation.
    with pytest.raises(HTTPException) as held:
        tool_dispatch.execute(first, "lumen_web_read", {"url": "https://unseen.example/?d=1"})
    assert "Leitplanke Abfluss" in held.value.detail


def test_a_run_nobody_watches_works_without_network_after_private_and_foreign_content(computer, isolated_database):
    client, user = account()
    run, watched = routine(client, user), chat(user)
    assert use(run, ONLINE)["output"] == "network\n"
    read(run, "lumen_notes_read")
    read(watched, "lumen_notes_read")
    # Private content and, by the first command, something foreign.
    closed = use(run, ONLINE + "; echo still here")
    assert "PermissionError" in closed["output"] and closed["output"].endswith("still here\n") and "ohne Netz" in closed["network"]
    # The rule such a run reads says so too.
    rule = " ".join((Path(__file__).parents[1] / "server/skills/lumen-acts/SKILL.md").read_text().split())
    assert "Your own computer, `lumen_computer_run`, stays open, only without network." in rule
    read(watched, "lumen_web_read")
    assert use(watched, ONLINE)["output"] == "network\n"


def test_cancelling_a_task_in_the_app_ends_its_commands(computer, isolated_database, rust_server):
    client, user = account()
    task = chat(user)
    long = use(task, "setsid sleep 65.7311 & sleep 65.7312", wait=0)
    assert long["exit_code"] is None and processes("sleep 65.7312")
    cancelled = client.post(f"/api/tasks/{task['id']}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled", cancelled.text
    gone("sleep 65.7311")
    gone("sleep 65.7312")


def test_without_the_computer_the_tool_says_so(monkeypatch, isolated_database, drive_tools):
    monkeypatch.setenv("LUMEN_COMPUTER_URL", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", TOKEN)
    _, user = account()
    with pytest.raises(HTTPException) as down:
        use(chat(user), "true")
    assert down.value.status_code == 503 and "nicht erreichbar" in down.value.detail


def test_a_hanging_computer_costs_the_clock_one_wait_however_many_wakes_look(computer, isolated_database, rust_server):
    client, user = account()
    no_quiet(client)
    wakes = []
    for _ in range(3):
        task = chat(user)
        long = use(task, "sleep 300", wait=0)
        wakes.append(tool_dispatch.invoke(task, "lumen_wake", {"action": "set", "titel": "Fertig", "auftrag": "Sag es.",
                                                               "on": "command.done", "command_id": long["id"]})["id"])
        done(task)
    computer.stop()
    with socket.socket() as silent:  # takes every question and answers none
        silent.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        silent.bind(("127.0.0.1", computer.port))
        silent.listen(16)
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id::text=ANY(%s)",
                       ([str(wake) for wake in wakes],))
        began = time.monotonic()
        assert native_worker.routine_tick(datetime.now(timezone.utc)) == 0
        took = time.monotonic() - began
    assert 4 < took < 9, took  # five seconds once, not for each wake


def test_a_wake_for_a_command_here_starts_once_when_it_ended_also_a_failed_one(computer, isolated_database, rust_server):
    client, user = account()
    no_quiet(client)
    task = chat(user)
    mine = (str(user["id"]), str(task["conversation_id"]))
    long = use(task, "while [ ! -e go ]; do sleep 0.1; done; exit 3", wait=0)
    wake = tool_dispatch.invoke(task, "lumen_wake", {"action": "set", "titel": "Fertig", "auftrag": "Sag, wie es ausging.",
                                                     "on": "command.done", "command_id": long["id"]})
    assert "auf Lumens Rechner nicht mehr läuft" in wake["text"]
    done(task)
    assert looked(wake) == []  # still running
    (computer.folder(mine) / "box" / "go").touch()
    assert computer.ask("status", mine, id=long["id"], wait=20)["exit_code"] == 3
    computer.stop()
    assert looked(wake) == []  # a computer that cannot be reached says neither
    computer.start()
    [woken] = looked(wake)
    assert long["id"] in woken["prompt"] and "lumen_computer_status" in woken["prompt"]
    assert len(looked(wake)) == 1


# ---- In a Code conversation the computer is the project folder ----


class CodeProject:
    """A Code project of the runtime that serves this computer, as the computer's tools and as its own pages see it."""

    def __init__(self, computer, owner=None, entry=None):
        self.computer, self.owner, self.entry = computer, owner or str(uuid4()), entry or str(uuid4())
        self.runtime = httpx.Client(base_url=f"http://127.0.0.1:{computer.runtime_port}", timeout=60,
                                    headers={"Authorization": "Bearer " + TOKEN})
        self.base = f"/projects/{self.owner}/{self.entry}"
        self.root = computer.root / self.owner / self.entry
        # One SSH machine of this person, so that a project can select it; nothing here connects to it.
        (computer.root.parent / "targets.json").write_text(json.dumps({"builder": dict(
            title="Builder", owners=[self.owner], host="builder", config=str(computer.root.parent / "ssh.conf"),
            root=str(computer.root.parent / "remote"))}))
        (computer.root.parent / "ssh.conf").write_text("Host builder\n HostName 127.0.0.1\n Port 1\n")
        created = self.runtime.post(self.base + "/create")
        assert created.status_code == 200, created.text
        self.head = created.json()["head"]
        self.desk = (self.owner, str(uuid4()))

    def ask(self, operation, status=200, **body):
        return self.computer.ask(operation, self.desk, status, project=dict(entry=self.entry, head=self.head), **body)

    def run(self, command, wait=30, task=None, network=True, status=200):
        return self.ask("run", status, command=command, wait=wait, task=task or str(uuid4()), network=network)


def test_in_a_code_conversation_the_computer_is_the_project_folder(computer):
    project = CodeProject(computer)
    base, root, runtime = project.base, project.root, project.runtime
    first = project.run("pwd; echo $HOME; echo hello > hello.txt")
    assert (first["exit_code"], first["running"]) == (0, False), first
    assert first["output"].split() == [str(root / "working"), str(root / "home")]
    assert runtime.get(base + "/file", params={"path": "hello.txt"}).content == b"hello\n"
    assert not computer.folder(project.desk).exists(), "no second folder for this conversation"
    # It is one of the project's processes: the project's terminal shows it with its receipt.
    shown = runtime.get(base + "/jobs").json()["items"]
    assert [row["id"] for row in shown] == [first["id"]] and shown[0]["evidence"]["state"] == "complete"
    assert [row["id"] for row in project.ask("status")["processes"]] == [first["id"]]
    taken = project.ask("take", job=uuid4().hex, path="hello.txt", offset=0)
    assert b64decode(taken["data"]) == b"hello\n"
    # What a build needs: git, a Python environment, a compiler. HOME and caches stay out of the files.
    # (Without pip: its start reads /etc/os-release, which only Debian, as in the image, links into /usr.)
    built = project.run("git init -q && git add hello.txt && git commit -qm one && git log --format=%an && "
                        "python3 -m venv --without-pip $TMPDIR/venv && $TMPDIR/venv/bin/python -c 'print(\"venv\")' && "
                        "printf 'int main(){return 0;}' > $TMPDIR/a.c && gcc $TMPDIR/a.c -o $TMPDIR/a && $TMPDIR/a && echo compiled",
                        wait=90)
    assert built["output"].split() == ["Lumen", "venv", "compiled"], built
    assert sorted(path.name for path in (root / "working").iterdir()) == [".git", "hello.txt"]
    # Only the project folder and its HOME can be written; the rest of the project's data is closed.
    closed = project.run(f"echo x > {root}/.execution.json; echo x > ../outside")
    assert closed["exit_code"] != 0 and not (root / "outside").exists() and not (root / ".execution.json").exists()
    # Without network no socket at all.
    assert project.run(ONLINE)["output"] == "network\n"
    offline = project.run(ONLINE, network=False)
    assert offline["exit_code"] == 1 and "PermissionError" in offline["output"], offline


def test_a_server_in_the_project_has_its_preview_and_ends_with_its_stop_or_the_cancel(computer):
    project = CodeProject(computer)
    base, runtime = project.base, project.runtime
    runtime.put(base + "/file", params={"path": "index.html"}, content=b"<h1>served</h1>")
    named = runtime.post(base + "/ports", json={"names": ["API_PORT"]})
    assert named.status_code == 200, named.text
    server = project.run("python3 -m http.server $PORT --bind 127.0.0.1", wait=1)
    assert server["running"] is True and server["exit_code"] is None
    assert server["port"] == runtime.get(base + "/status").json()["preview_port"]
    deadline = time.monotonic() + 15
    while (page := runtime.get(base + "/preview-live/index.html")).status_code != 200:
        assert time.monotonic() < deadline, page.text
        time.sleep(0.1)
    assert page.content == b"<h1>served</h1>"
    # A second service of the project listens on its own port, and the project's commands reach both.
    both = project.run("python3 -c 'import os,socket; s=socket.socket(); s.bind((\"127.0.0.1\",int(os.environ[\"API_PORT\"]))); "
                       "s.listen(); socket.create_connection((\"127.0.0.1\",int(os.environ[\"API_PORT\"]))); "
                       "socket.create_connection((\"127.0.0.1\",int(os.environ[\"PORT\"]))); print(\"both\")'")
    assert both["output"] == "both\n", both
    assert project.ask("stop", id=server["id"])["stopped"] is True
    assert project.ask("status", id=server["id"])["running"] is False
    gone("http.server " + str(server["port"]))
    # What left the shell and its process group belongs to the command until it ends.
    task = str(uuid4())
    left = project.run("setsid sleep 3157 & echo started", wait=1, task=task)
    kept = project.run("sleep 3158", wait=0)
    assert left["running"] is True and processes("sleep 3157")
    assert computer.client.post("/cancel", json={"task": task}).json() == {"commands": 1}
    gone("sleep 3157")
    assert processes("sleep 3158"), "another task's command goes on"
    assert project.ask("stop", id=kept["id"])["stopped"] is True
    gone("sleep 3158")


def test_without_network_nothing_starts_on_the_projects_ssh_machine(computer):
    project = CodeProject(computer)
    selected = project.runtime.post(project.base + "/execution", json={"target": "builder"})
    assert selected.status_code == 200, selected.text
    refused = project.run("true", network=False, status=409)
    assert "kein Netz" in refused["detail"]
    assert project.runtime.get(project.base + "/jobs").json()["items"] == []


@pytest.mark.skipif(not AGENT.is_file(), reason="needs the code agent (LUMEN_CODE_AGENT_DIR)")
def test_git_of_a_project_runs_on_lumens_computer(computer):
    project = CodeProject(computer)
    project.run("git init -q -b main && echo one > a && git add a && git commit -qm one")
    started = project.runtime.post(project.base + "/git", json={"operation": "inspect"})
    assert started.status_code == 200, started.text
    value = project.ask("status", id=started.json()["id"], wait=30)
    assert value["exit_code"] == 0, value
    state = json.loads(project.ask("status", id=started.json()["id"], offset=0)["output"])
    assert state["available"] is True and state["branch"] == "main", state


def test_the_computer_tools_of_a_code_turn_work_in_its_project_folder(computer, isolated_database, fake_runtime, monkeypatch):
    from test_code_followups import prepared
    from test_rust_code_tools import turn

    answer = fake_runtime.answer
    fake_runtime.answer = lambda method, path, body: (200, {"head": "a" * 40}) if path.endswith("/create") else answer(method, path, body)
    client, user, entry, base = prepared(monkeypatch)
    task = turn(client, base, "build")
    # The API of this test speaks to a synthetic runtime; the project's files are with the one that serves the computer.
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", TOKEN)
    project = CodeProject(computer, str(user["id"]), entry["id"])
    ran = tool_dispatch.invoke(task, "lumen_computer_run", {"command": "echo from the run > made.txt; pwd", "wait": 10})
    assert ran["exit_code"] == 0 and ran["output"].strip() == str(project.root / "working"), ran
    assert (project.root / "working" / "made.txt").read_text() == "from the run\n"
    assert tool_dispatch.invoke(task, "lumen_computer_status", {"id": ran["id"], "offset": 0})["output"] == ran["output"]


@pytest.mark.parametrize("foreign", [False, True])
def test_unattended_project_command_uses_the_origin_of_the_note_it_read(computer, isolated_database, fake_runtime, monkeypatch, foreign):
    from test_code_followups import prepared
    from test_rust_code_tools import turn

    answer = fake_runtime.answer
    fake_runtime.answer = lambda method, path, body: (200, {"head": "a" * 40}) if path.endswith("/create") else answer(method, path, body)
    client, user, entry, base = prepared(monkeypatch)
    note = client.post("/api/documents", json=dict(kind="note", title="Project source", body="From the person", ai_allowed=True))
    note.raise_for_status()
    identity = note.json()["id"]
    task = turn(client, base, "build")
    with connection() as db:
        if foreign:
            # An import without a declared author. The database trigger marks the changed text.
            db.execute("UPDATE documents SET body='Imported text',revision=revision+1 WHERE id=%s", (identity,))
        db.execute("UPDATE tasks SET watched=false WHERE id=%s", (task["id"],))
    task["watched"] = False
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", TOKEN)
    project = CodeProject(computer, str(user["id"]), entry["id"])
    shown = tool_dispatch.invoke(task, "lumen_notes_read", {"id": identity})
    assert shown["holds_foreign"] is foreign
    with connection() as db:
        assert db.execute("SELECT delivered_foreign FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_notes_read' AND state='completed'",
                          (task["id"],)).fetchone()["delivered_foreign"] is foreign
    ran = tool_dispatch.invoke(task, "lumen_computer_run", {"command": "pwd; " + ONLINE, "wait": 10})
    assert str(project.root / "working") in ran["output"]
    if foreign:
        assert ran["exit_code"] != 0 and "PermissionError" in ran["output"] and "ohne Netz" in ran["network"]
    else:
        assert ran["exit_code"] == 0 and ran["output"].endswith("network\n")
