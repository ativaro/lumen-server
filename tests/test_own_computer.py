"""Lumen's own computer (`rust/src/own_computer.rs`): a shell with one folder per conversation and one per person
that stays, behind the real kernel boundary of `isolate`, served by the real `lumen-backend code-runtime` and used
by the tools of a run."""
from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
import contextlib
import ctypes
from datetime import datetime, timezone
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import threading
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
from test_mobile_scopes import paired_mobile
from test_paired_computer import done, looked, parked, resumed
from test_rust_api import rust_server as rust_server
from test_rust_subtask import part_of
from test_rust_task_approvals import KEYS, device as paired_desktop
from test_run_continuity import session, started as worker_died, step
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
        self.root, self.binary, self.extra, self.log, self.preexec = root, binary, {}, None, None
        self.port, self.runtime_port = free_port(), free_port()
        self.start()

    def start(self):
        env = dict(PATH=os.environ["PATH"], LUMEN_CODE_ROOT=str(self.root), LUMEN_CODE_RUNTIME_TOKEN=TOKEN,
                   LUMEN_CODE_RUNTIME_PORT=str(self.runtime_port), LUMEN_COMPUTER_PORT=str(self.port),
                   LUMEN_CODE_AGENT_DIR=str(AGENTS), LUMEN_CODE_SSH_TARGETS=str(self.root.parent / "targets.json")) | self.extra
        with open(self.log, "a") if self.log else contextlib.nullcontext() as log:
            self.process = subprocess.Popen([self.binary, "code-runtime"], env=env, stdout=log, stderr=log,
                                            preexec_fn=self.preexec)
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


def kill(word):
    """What a failing run left of a detached program."""
    for pid in processes(word):
        os.kill(pid, signal.SIGKILL)


# As far off as a command can put a program: no environment, a process group and a session of its own.
AWAY = "env -i /usr/bin/setsid "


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


def test_a_server_is_reached_by_a_second_command_and_stopped_with_its_children(computer, request):
    mine = desk()
    started = time.monotonic()
    served = computer.run(mine, "echo hello > index.html; " + AWAY
                          + "/usr/bin/python3 -m http.server $PORT --bind 127.0.0.1 > server.log 2>&1 & echo started")
    request.addfinalizer(lambda: kill(f"http.server {served['port']}"))
    # The command is done with its shell, at once; what it left keeps running.
    assert time.monotonic() - started < 15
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


def test_what_left_its_group_and_its_environment_ends_with_the_cancel_and_with_the_stop(computer):
    mine, other, task = desk(), desk(), str(uuid4())
    assert computer.run(other, "true")["exit_code"] == 0
    try:
        first = computer.run(mine, AWAY + "/usr/bin/sleep 66.1201 > /dev/null 2>&1 & echo left", task=task)
        assert (first["exit_code"], first["running"]) == (0, True), first
        # This one does not end on TERM, and it shuts everybody out again and again.
        loop = 'trap "" TERM; sleep 1; while :; do chmod 000 "$1"; sleep 0.1; done'
        locker = computer.run(mine, AWAY + f"/bin/sh -c '{loop}' locker-66.1202 \"$HOME/../../..\" > /dev/null 2>&1 & echo left")
        assert (locker["exit_code"], locker["running"]) == (0, True), locker
        assert computer.client.post("/cancel", json={"task": task}).json() == {"commands": 1}
        gone("sleep 66.1201")
        assert computer.ask("stop", mine, id=locker["id"]) == {"id": locker["id"], "stopped": True, "exit_code": 0}
        gone("locker-66.1202")
        assert computer.run(other, "echo ok")["output"] == "ok\n"
        assert computer.ask("status", mine, id=locker["id"])["running"] is False
    finally:
        kill("sleep 66.1201")
        kill("locker-66.1202")
        os.chmod(computer.root / ".computer", 0o700)


def test_a_command_cannot_change_the_limits_of_another_program(computer):
    mine, other = desk(), desk()
    computer.run(other, "sleep 66.1301 > /dev/null 2>&1 &")
    try:
        theirs = processes("sleep 66.1301")[0]
        limits = Path(f"/proc/{theirs}/limits")
        before = limits.read_text()
        tried = computer.run(mine, "python3 -c 'import resource;"
                             f" resource.prlimit({theirs}, resource.RLIMIT_NOFILE, (64, 64))' 2>&1 | tail -1")
        assert "PermissionError" in tried["output"] and limits.read_text() == before, tried
        # A command's own limits stay its own to set, as tools do it.
        own = computer.run(mine, "ulimit -n 100; ulimit -n; prlimit --nofile=90:90 sh -c 'ulimit -n'; python3 -c "
                                 "'import resource as r; r.prlimit(0, r.RLIMIT_NOFILE, (80, 80));"
                                 " print(r.getrlimit(r.RLIMIT_NOFILE)[0])'")
        assert own["output"].split() == ["100", "90", "80"], own
    finally:
        kill("sleep 66.1301")


@pytest.mark.parametrize("redirect", [" > /dev/null 2>&1", ""], ids=["quiet", "output-open"])
def test_stop_answers_in_time_and_says_what_is_left(computer, redirect):
    mine = desk()
    started = computer.run(mine, AWAY + f"/usr/bin/sleep 66.1303{redirect} & echo $PPID")
    keeper = int(started["output"].split()[0])
    os.kill(keeper, signal.SIGSTOP)  # a keeper that cannot do its work
    try:
        asked = time.monotonic()
        stopped = computer.ask("stop", mine, id=started["id"])
        assert time.monotonic() - asked < 12
        assert (stopped["stopped"], stopped.get("running"), stopped.get("left")) == (False, True, ["sleep"]), stopped
        assert processes("sleep 66.1303")
        os.kill(keeper, signal.SIGCONT)
        gone("sleep 66.1303")
        assert computer.ask("stop", mine, id=started["id"])["stopped"] is True
    finally:
        kill("sleep 66.1303")
        with contextlib.suppress(ProcessLookupError):
            os.kill(keeper, signal.SIGCONT)


def test_stop_does_not_call_a_command_ended_whose_keeper_was_killed(computer):
    mine = desk()
    started = computer.run(mine, AWAY + "/usr/bin/sleep 66.1305 > /dev/null 2>&1 & echo $PPID")
    try:
        os.kill(int(started["output"]), signal.SIGKILL)
        stopped = computer.ask("stop", mine, id=started["id"])
        assert (stopped["stopped"], stopped.get("running")) == (False, False) and processes("sleep 66.1305"), stopped
    finally:
        kill("sleep 66.1305")


def test_the_service_stops_in_time_while_a_command_cannot_be_ended(computer):
    started = computer.run(desk(), AWAY + "/usr/bin/sleep 66.1304 & echo $PPID")
    keeper = int(started["output"].split()[0])
    os.kill(keeper, signal.SIGSTOP)
    try:
        computer.stop()
    finally:
        kill("sleep 66.1304")
        with contextlib.suppress(ProcessLookupError):
            os.kill(keeper, signal.SIGCONT)


# One process at every moment, each in a new session; it ends by itself after twenty seconds.
CHAIN = r"""#define _GNU_SOURCE
#include <fcntl.h>
#include <sys/file.h>
#include <time.h>
#include <unistd.h>
int main(int argc, char **argv) {
    flock(open(argv[1], O_CREAT | O_RDWR, 0600), LOCK_EX);
    for (time_t end = time(0) + 20; time(0) < end;) {
        if (fork()) _exit(0);
        setsid();
        if (fork()) _exit(0);
    }
}
"""


def held(path):
    """Whether any program still holds the lock it took on this file."""
    with open(path) as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


@pytest.mark.parametrize("redirect", [" > /dev/null 2>&1", ""], ids=["quiet", "output-open"])
def test_nothing_reads_as_ended_while_a_chain_of_new_sessions_still_runs(computer, redirect):
    mine = desk()
    made = computer.run(mine, f"cat > c.c <<'EOF'\n{CHAIN}EOF\ngcc -o c c.c && echo built", wait=90)
    assert made["output"] == "built\n", made
    started = computer.run(mine, f"./c alive{redirect} & echo left", wait=1)
    time.sleep(0.5)
    alive = computer.folder(mine) / "box" / "alive"
    assert held(alive)
    asked = time.monotonic()
    stopped = computer.ask("stop", mine, id=started["id"])
    assert time.monotonic() - asked < 12
    assert not (stopped["stopped"] and held(alive)), stopped


def test_the_tool_texts_say_how_a_server_left_in_the_background_reads():
    tools = json.loads((Path(__file__).parents[1] / "server" / "tool_contract.json").read_text())["tools"]
    assert "A server left in the background" in tools["lumen_computer_run"]["description"]
    assert "background server" in tools["lumen_wake"]["description"]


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
    # A command whose shell ended and left a program, and one the person stopped: both finished by themselves.
    left = computer.run(mine, AWAY + "/usr/bin/sleep 66.1203 > /dev/null 2>&1 & exit 5")
    assert (left["exit_code"], left["running"]) == (5, True), left
    stopped = computer.run(mine, "sleep 66.1204", wait=0)
    code = computer.ask("stop", mine, id=stopped["id"])["exit_code"]
    computer.run(mine, "true")
    computer.stop()
    gone("sleep 63.5511")
    try:
        gone("sleep 66.1203")
    finally:
        kill("sleep 66.1203")
    computer.start()
    for job, expected in ((left, 5), (stopped, code)):
        ended = computer.ask("status", mine, id=job["id"])
        assert (ended["exit_code"], ended["running"]) == (expected, False) and "interrupted" not in ended, ended
    after = computer.ask("status", mine, id=running["id"])
    assert after["exit_code"] == 125 and after["running"] is False and "neu gestartet" in after["interrupted"]
    ended = computer.ask("status", mine, id=kept["id"])
    assert ended["exit_code"] == 3 and "interrupted" not in ended
    assert computer.run(mine, "cat ran")["output"] == "once\nonce\n"
    assert not processes("sleep 63.5511")


# ---- the folder of a person that stays ----

def test_a_person_has_one_folder_that_stays_and_nobody_else_reaches_it(computer):
    person = str(uuid4())
    mine = (person, str(uuid4()))
    made = computer.run(mine, "echo 'print(6*7)' > ~/.lumen-keep/tool.py; readlink ~/.lumen-keep; echo ${KEEP-unset}")
    assert made["exit_code"] == 0, made
    # A link in HOME and no variable: an unset variable would turn a path below it into one below `/`.
    kept, variable = made["output"].split()
    assert kept == str(computer.root / ".computer" / person / "keep") and variable == "unset", made
    # A new conversation of hers, also after a restart of the service; a package installed there is still there.
    other = (person, str(uuid4()))
    assert computer.run(other, "python3 ~/.lumen-keep/tool.py")["output"] == "42\n"
    # Looked through with the slash, as the tool text names it: a bare link given to `find` is not followed.
    assert computer.run(other, "find ~/.lumen-keep/ -name tool.py")["output"].endswith("/.lumen-keep/tool.py\n")
    assert computer.run(mine, "python3 -m venv --without-pip ~/.lumen-keep/venv && "
                              "echo 'answer = 42' > $(echo ~/.lumen-keep/venv/lib/python3*/site-packages)/made.py")["exit_code"] == 0
    computer.stop()
    computer.start()
    found = computer.run((person, str(uuid4())), "~/.lumen-keep/venv/bin/python -c 'import made; print(made.answer)'; cat ~/.lumen-keep/tool.py")
    assert found["output"] == "42\nprint(6*7)\n", found
    # The conversation folders stay apart.
    assert computer.run(mine, "echo apart > own")["exit_code"] == 0
    assert computer.run(other, "ls")["output"] == ""
    # Another person has her own, empty one and reaches nothing of this.
    stranger = desk()
    assert computer.run(stranger, "ls -A ~/.lumen-keep/")["output"] == ""
    for command in (f"cat {kept}/tool.py", f"ls {kept}", f"echo x > {kept}/tool.py", f"ln {kept}/tool.py ~/.lumen-keep/stolen"):
        refused = computer.run(stranger, command)
        assert refused["exit_code"] != 0 and ("Permission denied" in refused["output"] or "not permitted" in refused["output"]
                                              or "cross-device" in refused["output"]), refused
    assert (Path(kept) / "tool.py").read_text() == "print(6*7)\n"


def test_what_one_conversation_installed_runs_in_another_and_a_star_does_not_name_the_folder(computer):
    person = str(uuid4())
    first, later = (person, str(uuid4())), (person, str(uuid4()))
    made = computer.run(first, "python3 -m venv --without-pip ~/.lumen-keep/venv && "
                               "printf '#!%s\\nprint(7)\\n' ~/.lumen-keep/venv/bin/python > ~/.lumen-keep/seven && "
                               "chmod +x ~/.lumen-keep/seven")
    assert made["exit_code"] == 0, made
    assert computer.run(later, "~/.lumen-keep/seven")["output"] == "7\n"
    # Hidden: what `rm ~/*` or `rm ~/*/` would be handed does not hold it (looked at with `echo`).
    named = computer.run(first, "touch a; mkdir d; echo ~/* ~/*/")["output"]
    assert "/box/a " in named and ".lumen-keep" not in named, named
    # Without its link the content is untouched, and the link is back with the next command.
    assert computer.run(first, "unlink ~/.lumen-keep")["exit_code"] == 0
    assert computer.run(first, "~/.lumen-keep/seven")["output"] == "7\n"
    # Clearing away a conversation's folder takes its link, not what the link leads to.
    shutil.rmtree(computer.folder(first))
    assert computer.run(later, "ls ~/.lumen-keep")["output"] == "seven\nvenv\n"


def test_the_folder_that_stays_is_the_same_in_a_code_project(computer):
    person = str(uuid4())
    project = CodeProject(computer, person)
    wrote = project.run("echo project > ~/.lumen-keep/note; readlink ~/.lumen-keep")
    assert wrote["output"] == f"{computer.root}/.computer/{person}/keep\n", wrote
    assert computer.run((person, str(uuid4())), "cat ~/.lumen-keep/note; echo chat >> ~/.lumen-keep/note")["output"] == "project\n"
    assert project.run("cat ~/.lumen-keep/note")["output"] == "project\nchat\n"
    for path in ("~/.lumen-keep/note", str(project.root / "home/.lumen-keep/note")):
        taken = project.ask("take", job=uuid4().hex, path=path, offset=0)
        assert b64decode(taken["data"]) == b"project\nchat\n"
    # Without `~` a path means the project's files, as for its commands.
    project.ask("take", status=409, job=uuid4().hex, path=".lumen-keep/note", offset=0)


def test_files_are_brought_into_the_folder_that_stays_and_fetched_from_it(computer):
    mine, content = desk(), b"echo kept"
    # No command has run in this conversation: the folder that stays is there nevertheless.
    put = computer.ask("put", mine, job=uuid4().hex, path="~/.lumen-keep/bin/", name="t.sh", offset=0,
                       data=b64encode(content).decode(), size=len(content), sha256=hashlib.sha256(content).hexdigest())
    assert put["path"] == str(computer.root / ".computer" / mine[0] / "keep/bin/t.sh"), put
    assert not computer.folder(mine).exists()
    other = (mine[0], str(uuid4()))
    bare = computer.ask("put", mine, job=uuid4().hex, path="~/.lumen-keep/", name="n.sh", offset=0,
                        data=b64encode(content).decode(), size=len(content), sha256=hashlib.sha256(content).hexdigest())
    assert bare["path"] == str(computer.root / ".computer" / mine[0] / "keep/n.sh"), bare
    for path in (put["path"], "~/.lumen-keep/bin/t.sh", ".lumen-keep/bin/t.sh",
                 str(computer.folder(other) / "box/.lumen-keep/bin/t.sh")):
        taken = computer.ask("take", other, job=uuid4().hex, path=path, offset=0)
        assert b64decode(taken["data"]) == content
    # Not another person's by its path, and no way out of the folder.
    theirs = desk()
    computer.run(theirs, "true")
    computer.ask("take", theirs, status=409, job=uuid4().hex, path=put["path"], offset=0)
    for path in ("~/.lumen-keep/../jobs", "~/.lumen-keeper/x", "~/.lumen-keep/../../" + theirs[0] + "/keep/x"):
        reply = computer.client.post("/take", json=dict(owner=mine[0], conversation=mine[1], job=uuid4().hex, path=path, offset=0))
        assert reply.status_code in (404, 409), (path, reply.text)
    # A folder that a command put in the link's place is that folder.
    assert computer.run(other, "unlink ~/.lumen-keep; mkdir ~/.lumen-keep; echo here > ~/.lumen-keep/x")["exit_code"] == 0
    taken = computer.ask("take", other, job=uuid4().hex, path="~/.lumen-keep/x", offset=0)
    assert b64decode(taken["data"]) == b"here\n"


# ---- what a command does to the modes of the service's folders ----

def shut(computer, desk, command):
    """Run `command`. Its own answer may be lost: it locks what holds its output."""
    computer.client.post("/run", json=dict(owner=desk[0], conversation=desk[1], command=command, wait=30,
                                           task=str(uuid4()), network=True))


def test_a_mode_that_a_command_changes_shuts_nobody_out(computer):
    mine, other = desk(), desk()
    project = CodeProject(computer)
    try:
        computer.run(other, "echo x > f")
        # The folder of all conversations, then the code root; `$HOME` is four folders below it.
        for lock in ('chmod 000 "$HOME/../../.."', 'chmod 000 "$HOME/../../../.."'):
            shut(computer, mine, lock)
            assert computer.run(other, "cat f")["output"] == "x\n", lock
            assert computer.run(desk(), "echo new")["output"] == "new\n", lock
            shut(computer, mine, lock)
            assert project.run("echo built")["output"] == "built\n", lock
        shut(computer, mine, 'r=$(cd "$HOME/../../../.." && pwd); chmod 000 "$r/.controller.lock" "$r/.computer" "$r"')
        computer.stop()
        computer.start()
        assert computer.run(other, "cat f")["output"] == "x\n"
    finally:
        # So that a failing run leaves nothing that cannot be removed.
        for path, mode in ((computer.root, 0o700), (computer.root / ".computer", 0o700),
                           (computer.root / ".controller.lock", 0o600)):
            os.chmod(path, mode)


def test_a_default_acl_that_a_command_sets_shuts_nobody_out(computer):
    # It would hand „no rights for the owner“ on to everything made below the folder of all conversations.
    acl = ("import os, struct\n"
           "rights = b''.join(struct.pack('<HHI', tag, 0, 0xffffffff) for tag in (1, 4, 32))\n"
           "os.setxattr(os.environ['HOME'] + '/../../..', 'system.posix_acl_default', struct.pack('<I', 2) + rights)\n")
    made = computer.run(desk(), f"python3 - <<'EOF'\n{acl}EOF")
    assert made["exit_code"] == 0, made
    assert computer.run(desk(), "echo x > f && cat f")["output"] == "x\n"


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


def read(task, name, foreign=None):
    with connection() as db:
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,finished,delivered_foreign)
            SELECT %s,id,data_owner,actor_id,%s,'{}',%s,'completed',now(),%s FROM tasks WHERE id=%s""",
                   (uuid4(), name, Jsonb({}), foreign, task["id"]))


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
    assert offered(part) == COMPUTER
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


def test_routines_wakes_and_new_conversations_find_what_a_run_kept(computer, isolated_database):
    client, user = account()
    assert use(chat(user), "printf 'echo from before' > ~/.lumen-keep/hello.sh")["exit_code"] == 0
    for task in (chat(user), routine(client, user)):
        assert use(task, "sh ~/.lumen-keep/hello.sh")["output"] == "from before\n"
    _, stranger = account()
    assert use(chat(stranger), "ls -A ~/.lumen-keep/")["output"] == ""
    # The model is told so, with the tool itself.
    described = {tool["name"]: tool["description"] for tool in tool_dispatch.catalogue(chat(user))}
    assert "~/.lumen-keep/" in described["lumen_computer_run"]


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
    assert "Your own computer, `lumen_computer_run`, stays open, then without network." in rule
    assert "is foreign but not private: it alone never closes the network." in rule
    read(watched, "lumen_web_read")
    assert use(watched, ONLINE)["output"] == "network\n"


# ---- subtasks ----

def offline(task):
    answer = use(task, ONLINE)
    return "PermissionError" in answer["output"] and "ohne Netz" in answer["network"]


def test_two_subtasks_run_commands_at_the_same_time_and_the_run_reads_what_they_left(computer, isolated_database):
    _, user = account()
    main = chat(user)
    parts = part_of(user, main), part_of(user, main)
    assert all(offered(one) == COMPUTER for one in parts)
    # Each waits for the file of the other: only two commands that run at once get to the end.
    meet = ("echo {0} > {0}.txt; for i in $(seq 200); do [ -s {1}.txt ] && break; sleep 0.05; done; cat {1}.txt")
    with ThreadPoolExecutor(2) as pool:
        met = list(pool.map(use, parts, [meet.format("a", "b"), meet.format("b", "a")]))
    assert [(one["exit_code"], one["output"]) for one in met] == [(0, "b\n"), (0, "a\n")], met
    # One folder: the run has their files, and sees their commands.
    assert use(main, "cat a.txt b.txt")["output"] == "a\nb\n"
    assert len(tool_dispatch.invoke(main, "lumen_computer_status", {})["processes"]) == 3
    # A part stops what it started.
    long = use(parts[0], "sleep 65.7401", wait=0)
    assert tool_dispatch.invoke(parts[0], "lumen_computer_stop", {"id": long["id"]})["stopped"] is True
    gone("sleep 65.7401")


def test_every_conversation_of_a_family_has_its_own_port_and_a_part_reaches_the_one_of_its_run(computer, isolated_database):
    _, user = account()
    main = chat(user)

    def serve(task, name):
        return use(task, f"mkdir {name}; echo {name} > {name}/index.html; "
                   f"python3 -m http.server $PORT --bind 127.0.0.1 -d {name} > {name}.log 2>&1 &")

    def fetch(task, variable="PORT"):
        return use(task, f"for i in $(seq 100); do curl -fs http://127.0.0.1:${variable}/index.html && exit; sleep 0.1; done; exit 1")

    ports = []
    try:
        served = serve(main, "run")
        ports.append(served["port"])
        parts = part_of(user, main), part_of(user, main)
        for one, name in zip(parts, ("a", "b")):
            ports.append(serve(one, name)["port"])
        assert len(set(ports)) == 3, ports
        assert [fetch(one)["output"] for one in parts] == ["a\n", "b\n"]
        assert [fetch(one, "RUN_PORT")["output"] for one in parts] == ["run\n", "run\n"]
        # A part keeps its port for its next command, and the conversation keeps its own in a follow-up turn.
        assert use(parts[0], "echo $PORT")["output"] == f"{ports[1]}\n"
        follow = chat(user, conversation_id=main["conversation_id"])
        assert fetch(follow)["output"] == "run\n" and use(follow, "echo $PORT")["output"] == f"{ports[0]}\n"
    finally:
        for port in ports:
            kill(f"http.server {port}")


def test_the_port_of_a_subtask_is_free_once_it_ended_and_none_of_its_commands_runs(computer, monkeypatch, isolated_database):
    _, user = account()
    main = chat(user)
    one, other = part_of(user, main), part_of(user, main)
    mine = (str(user["id"]), str(main["conversation_id"]))

    def port(part):
        """The port the computer gives the subtask now, asked as the worker asks."""
        return computer.ask("run", mine, command="true", wait=10, task=str(part["id"]), root=str(main["id"]),
                            own=str(part["conversation_id"]), network=True)["port"]

    def change(task, fields):
        with connection() as db:
            db.execute(f"UPDATE tasks SET {fields} WHERE id=%s", (task["id"],))

    try:
        # A subtask that works keeps its port, also between two commands.
        left = use(one, "sleep 65.7441 > /dev/null 2>&1 &")
        given = use(other, "true")["port"]
        assert port(one) == left["port"] and port(other) == given != left["port"]
        # One ends by its own run; while a command of it still runs, the port stays.
        change(one, "state='queued',lease_until=NULL")
        monkeypatch.setattr(native_worker, "run", lambda *_: "Fertig")
        native_worker.execute(one["id"], one["generation"])
        with connection() as db:
            assert db.execute("SELECT state FROM tasks WHERE id=%s", (one["id"],)).fetchone()["state"] == "completed"
        assert port(one) == left["port"]
        kill("sleep 65.7441")
        deadline = time.monotonic() + 10
        while computer.ask("status", mine, id=left["id"], wait=1)["running"]:
            assert time.monotonic() < deadline
        assert port(one) != left["port"]
        # The other ends without a run of its own, as after a lost worker: the clock says so when the run goes on.
        assert port(other) == given
        change(other, "state='interrupted',lease_until=NULL")
        change(main, "state='waiting_approval',lease_until=NULL")
        assert native_worker.step("subtasks") == {"stopped": 0, "continued": 1}
        assert port(other) != given
    finally:
        kill("sleep 65.7441")


def test_what_one_part_reads_takes_the_network_from_the_whole_family(computer, isolated_database):
    client, user = account()
    run, watched = routine(client, user), chat(user)
    one, other = part_of(user, run), part_of(user, run)
    # Private content of her own alone closes nothing: the call that read it delivered nothing foreign.
    read(one, "lumen_notes_read", foreign=False)
    assert use(one, ONLINE)["output"] == "network\n"
    # What that command printed counts as foreign, for the run and every part of it.
    assert offline(other) and offline(run) and offline(one)
    # A part is never watched: it goes offline beside a run she watches, which keeps the network.
    helper = part_of(user, watched)
    read(watched, "lumen_notes_read")
    read(watched, "lumen_web_read")
    assert offline(helper) and use(watched, ONLINE)["output"] == "network\n"


def test_a_part_gets_neither_her_computer_nor_a_change(computer, isolated_database, rust_server):
    _, user = account()
    main = chat(user)
    one = part_of(user, main)
    with pytest.raises(HTTPException) as hers:
        use(one, "true", computer=str(uuid4()))
    assert hers.value.status_code == 403 and "Nicht in Teilaufträgen" in hers.value.detail
    for name in ("lumen_files_transfer", "lumen_notes_create", "lumen_wake", "lumen_subtask"):
        with pytest.raises(HTTPException) as refused:
            tool_dispatch.execute(one, name, {})
        assert refused.value.status_code == 403 and "Teilauftrag" in refused.value.detail, name
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM acts WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 0


def test_stopping_the_run_ends_the_programs_of_its_parts(computer, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    finished, working = part_of(user, main), part_of(user, main)
    try:
        # One part has ended and left a program, one still works; the run itself started nothing.
        use(finished, AWAY + "/usr/bin/sleep 65.7411 > /dev/null 2>&1 &")
        with connection() as db:
            db.execute("UPDATE tasks SET state='completed',lease_until=NULL WHERE id=%s", (finished["id"],))
        use(working, "sleep 65.7412", wait=0)
        assert processes("sleep 65.7411") and processes("sleep 65.7412")
        client.post(f"/api/tasks/{main['id']}/cancel").raise_for_status()
        gone("sleep 65.7411")
        gone("sleep 65.7412")
        # The clock has not stopped the part yet: what it starts now does not start.
        with pytest.raises(HTTPException) as late:
            use(working, "sleep 65.7413", wait=0)
        assert late.value.status_code == 409 and not processes("sleep 65.7413")
    finally:
        kill("sleep 65.7411")


def test_a_run_that_fails_leaves_no_part_running_commands(computer, isolated_database):
    _, user = account()
    main = chat(user)
    one = part_of(user, main)
    use(one, "sleep 65.7421", wait=0)
    assert processes("sleep 65.7421")
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed',lease_until=NULL WHERE id=%s", (main["id"],))
    assert native_worker.step("subtasks") == {"stopped": 1, "continued": 0}
    gone("sleep 65.7421")


def test_a_part_that_stopped_before_a_restart_stops_again_without_asking_her(computer, isolated_database):
    _, user = account()
    main = chat(user)
    one = part_of(user, main)
    first, second = use(one, "sleep 65.7431", wait=0), use(one, "sleep 65.7432", wait=0)
    tool_dispatch.invoke(one, "lumen_computer_stop", {"id": first["id"]})
    # The part runs again after a lost worker: the stop it made counts as one from before the restart.
    with connection() as db:
        receipt = db.execute("SELECT id FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_computer_stop'", (one["id"],)).fetchone()["id"]
        again = db.execute("UPDATE tasks SET generation=2,engine_trace=coalesce(engine_trace,'{}'::jsonb)||%s WHERE id=%s RETURNING *",
                           (Jsonb({"resume": {"before_restart": {str(receipt): True}}}), one["id"])).fetchone()
    answer = tool_dispatch.invoke(again, "lumen_computer_stop", {"id": second["id"]})
    assert answer.get("stopped") is True, answer
    gone("sleep 65.7432")
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM assistant_tool_calls WHERE task_id=%s AND confirmation->>'repeat' IS NOT NULL", (one["id"],)).fetchone()["n"] == 0


def test_cancelling_a_task_in_the_app_ends_its_commands(computer, isolated_database, rust_server):
    client, user = account()
    task = chat(user)
    long = use(task, "setsid sleep 65.7311 & sleep 65.7312", wait=0)
    assert long["exit_code"] is None and processes("sleep 65.7312")
    try:
        # Also a program that its shell left behind, out of reach of its group and environment.
        use(task, AWAY + "/usr/bin/sleep 65.7313 > /dev/null 2>&1 &")
        cancelled = client.post(f"/api/tasks/{task['id']}/cancel")
        assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled", cancelled.text
        gone("sleep 65.7311")
        gone("sleep 65.7312")
        gone("sleep 65.7313")
    finally:
        kill("sleep 65.7313")


def test_the_stop_tool_ends_a_program_that_left_its_shell_group_and_environment(computer, isolated_database):
    _, user = account()
    task = chat(user)
    try:
        started = use(task, AWAY + "/usr/bin/sleep 65.7314 > /dev/null 2>&1 &")
        tool_dispatch.invoke(task, "lumen_computer_stop", {"id": started["id"]})
        gone("sleep 65.7314")
    finally:
        kill("sleep 65.7314")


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
    assert "Dieses Wecken ist mit diesem Start beendet" in woken["prompt"]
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


# Shuts a folder again and again, for forty seconds.
LOCK = """import os, sys, time
time.sleep(1)
end = time.time() + 40
while time.time() < end:
    try: os.chmod(sys.argv[1], 0)
    except OSError: pass
"""


def test_stop_ends_a_command_of_a_code_conversation_that_keeps_the_way_to_it_shut(computer):
    project = CodeProject(computer)
    try:
        started = project.run(AWAY + f"/usr/bin/python3 -c '{LOCK}' \"$HOME/../../..\" locker-66.1302"
                              " > /dev/null 2>&1 & echo left", wait=0)
        # The program has to have shut the folder before anybody asks; on a busy machine that takes longer.
        deadline = time.monotonic() + 15
        while computer.root.stat().st_mode & 0o777 or not processes("locker-66.1302"):
            assert time.monotonic() < deadline, "the program never shut the folder"
            time.sleep(0.05)
        # Somebody else, and another conversation without the project. The person's other conversations about this
        # project may end it, like its terminal, as soon as the folder is open for a moment.
        its = dict(project=dict(entry=project.entry, head=project.head))
        for stranger in (dict(owner=str(uuid4()), conversation=project.desk[1]) | its, dict(owner=project.owner, conversation=str(uuid4()))):
            assert computer.client.post("/stop", json=stranger | dict(id=started["id"])).status_code != 200 and processes("locker-66.1302")
        stopped = project.ask("stop", id=started["id"])
        assert stopped == {"id": started["id"], "stopped": True, "exit_code": 0}, stopped
        gone("locker-66.1302")
        assert project.run("echo ok")["output"] == "ok\n"
    finally:
        kill("locker-66.1302")
        os.chmod(computer.root, 0o700)


def test_a_project_folder_that_a_command_shut_opens_again_for_its_owner(computer):
    project = CodeProject(computer)
    assert project.run("echo made")["output"] == "made\n"
    # The record of the selected machine, as choosing Lumen's computer writes it.
    (project.root / ".execution.json").write_text(json.dumps(dict(target="local", mcp=[])))
    shut = [project.root / name for name in ("working", "home", "jobs/build", "jobs", ".lock", ".execution.json")]
    try:
        for path in shut:
            # Somebody who knows both ids, from a conversation of their own.
            assert computer.run(desk(), f"chmod 000 '{path}'")["exit_code"] == 0
            assert path.stat().st_mode & 0o777 == 0, path
            assert project.run("echo ok")["output"] == "ok\n", path
    finally:
        for path in reversed(shut):
            os.chmod(path, 0o700)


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


# ---- a command whose run restarted ----

class Between:
    """Between the run and the computer: the first `path` is held before the computer gets it (`request`) or before its
    answer goes back (`answer`), so the receipt of that call stays open, as with a worker that is gone."""

    def __init__(self, computer, hold, monkeypatch, path="/run"):
        self.reached, self.release, self.reply = threading.Event(), threading.Event(), None
        self.requests = []
        between = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["content-length"]))
                between.requests.append(self.path)
                held = self.path == path and not between.reached.is_set()
                if held and hold == "drop request":
                    between.reached.set()
                    return
                if held and hold == "request":
                    between.reached.set()
                    between.release.wait(60)
                reply = httpx.post(f"http://127.0.0.1:{computer.port}{self.path}", content=body, timeout=60,
                                   headers={"Authorization": self.headers["authorization"], "content-type": "application/json"})
                if held:
                    between.reply = reply
                    if hold == "drop answer":
                        between.reached.set()
                        return
                    if hold == "answer":
                        between.reached.set()
                        between.release.wait(60)
                try:
                    self.send_response(reply.status_code)
                    self.send_header("content-length", str(len(reply.content)))
                    self.end_headers()
                    self.wfile.write(reply.content)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        monkeypatch.setenv("LUMEN_COMPUTER_URL", f"http://127.0.0.1:{self.server.server_address[1]}")


@contextlib.contextmanager
def cut_off(computer, task, name, arguments, hold, monkeypatch, path="/run"):
    """A call of `name` whose worker hears no answer: it waits on the way to the computer until this ends."""
    between = Between(computer, hold, monkeypatch, path)

    def ask():
        with contextlib.suppress(HTTPException):
            tool_dispatch.invoke(task, name, arguments)

    asking = threading.Thread(target=ask)
    asking.start()
    try:
        assert between.reached.wait(60)
        yield between
    finally:
        between.release.set()
        asking.join(60)
        between.server.shutdown()


@contextlib.contextmanager
def lost(computer, hold, monkeypatch, command):
    """A run that asked for `command` and never heard of it again. Yields the run, its arguments, the way to the
    computer, what a continuation tells of the call, and closes the call that still waits."""
    client, user = account()
    task = chat(user)
    task["_client"] = client
    arguments = {"command": command, "wait": 0}

    def continued():
        (part,) = tool_dispatch._dispatch(task, "resume", messages=session(step("lumen_lumen_computer_run", "running", **arguments)))
        return part["state"].get("output") or part["state"]["error"]

    with cut_off(computer, task, "lumen_computer_run", arguments, hold, monkeypatch) as between:
        yield task, arguments, between, continued


def kept_call(task):
    with connection() as db:
        return db.execute("SELECT id,state,result FROM assistant_tool_calls WHERE task_id=%s ORDER BY created LIMIT 1", (task["id"],)).fetchone()


def its_desk(task):
    return str(task["actor_id"]), str(task["conversation_id"])


def test_a_command_that_still_runs_after_a_restart_is_told_with_its_name_and_followed(computer, isolated_database, monkeypatch):
    with lost(computer, "answer", monkeypatch, "sleep 3; echo done") as (task, _, between, continued):
        told = continued()
        call = kept_call(task)
        job = call["id"].hex
        # The command is named after its call, and the computer was asked what became of it.
        assert "was still running when Lumen looked" in told and job in told and "Do not start it again while it runs" in told, told
        assert (call["state"], call["result"]["id"], call["result"]["running"]) == ("completed", job, True), call
        # Asked for once more, it is told as one that may still run, so that nothing is started beside it.
        again = tool_dispatch.call(task, "lumen_computer_run", {"command": "sleep 3; echo done", "wait": 0}, "rpc-2")
        assert again["isError"] and "kann noch laufen" in again["content"][0]["text"] and job in again["content"][0]["text"], again
        ended = computer.ask("status", its_desk(task), id=job, wait=30)
        assert (ended["exit_code"], ended["output"]) == (0, "done\n"), ended


@pytest.mark.parametrize("case", ["ended", "computer restarted"])
def test_a_command_that_is_over_after_a_restart_is_told_as_it_ended(computer, isolated_database, monkeypatch, case):
    command = "echo eins >> counter; exit 3" if case == "ended" else "echo eins >> counter; sleep 40"
    with lost(computer, "answer", monkeypatch, command) as (task, arguments, between, continued):
        if case == "computer restarted":
            # The command has done its part before the computer goes.
            computer.ask("status", its_desk(task), id=kept_call(task)["id"].hex, wait=2)
            computer.stop()
            computer.start()
        else:
            computer.ask("status", its_desk(task), id=kept_call(task)["id"].hex, wait=30)
        told = continued()
        job = kept_call(task)["id"].hex
        assert job in told, told
        if case == "ended":
            assert "ended with exit code 3" in told, told
        else:
            assert "interrupted by a restart" in told and "Start it again if it is still needed" in told, told
            # The job view does not show it as one that simply ran to its end.
            row, = task["_client"].get(f"/api/tasks/{task['id']}/tools").json()
            assert row["uncertain"] is True, row
            # Nothing forbids that: the same command is no repeat of one that was carried out.
            again = tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-2")
            assert not again.get("isError"), again
            computer.ask("status", its_desk(task), id=json.loads(again["content"][0]["text"])["id"], wait=2)
        assert computer.run(its_desk(task), "cat counter")["output"] == ("eins\n" if case == "ended" else "eins\neins\n")


RUN = "lumen_lumen_computer_run"


def told_of(task, *steps):
    """What a continuation tells of the open steps of a session with these steps, each in a message of its own, as the
    engine writes one for each turn."""
    messages = []
    for number, one in enumerate(steps):
        one["messageID"] = f"msg_22edc57a100{number}YUmlqLo3kVTbq1"
        messages.append({"info": {"id": one["messageID"], "role": "assistant"}, "parts": [one]})
    return [part["state"].get("output") or part["state"]["error"]
            for part in tool_dispatch._dispatch(task, "resume", messages=messages)]


@pytest.mark.parametrize("case", ["never started", "cut off"])
def test_an_older_run_of_the_same_command_does_not_answer_for_the_one_a_restart_ended(
        computer, isolated_database, monkeypatch, case):
    _, user = account()
    task = chat(user)
    arguments = {"command": "echo x >> counter; if test -f slow; then sleep 60; fi", "wait": 5}
    first = tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-1")
    assert not first.get("isError"), first
    if case == "cut off":
        computer.run(its_desk(task), "touch slow")  # the work between the two runs
    hold = "request" if case == "never started" else "answer"
    with cut_off(computer, task, "lumen_computer_run", arguments, hold, monkeypatch):
        if case == "cut off":
            computer.stop()
            computer.start()
        told, = told_of(task, step(RUN, "completed", **arguments), step(RUN, "running", **arguments))
        assert ("never started" if case == "never started" else "interrupted by a restart") in told, told
        computer.run(its_desk(task), "rm -f slow")
        again = tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-3")
        assert not again.get("isError"), again
    ran = "x\nx\n" if case == "never started" else "x\nx\nx\n"
    assert computer.run(its_desk(task), "cat counter")["output"] == ran


@pytest.mark.parametrize("case", ["never started", "cut off"])
def test_after_the_short_answer_a_second_restart_still_knows_which_run_it_ended(computer, isolated_database, monkeypatch,
                                                                                case):
    """No step of this session is closed by a result of the command: the first stays open for good, the short answer
    ran nothing, and the call made again is the one the second restart ends."""
    _, user = account()
    task = chat(user)
    arguments = {"command": "echo x >> counter; if test -f slow; then sleep 60; fi", "wait": 5}
    tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-1")
    lost = step(RUN, "running", **arguments)
    told_of(task, lost)
    short = step(RUN, "error", **arguments)
    short["state"]["error"] = tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-2")["content"][0]["text"]
    assert "already_carried_out" in short["state"]["error"]
    if case == "cut off":
        computer.run(its_desk(task), "touch slow")
    hold = "request" if case == "never started" else "answer"
    with cut_off(computer, task, "lumen_computer_run", arguments, hold, monkeypatch):
        if case == "cut off":
            computer.stop()
            computer.start()
        first, second = told_of(task, lost, short, step(RUN, "running", **arguments))
        assert "WAS carried out" in first, first
        assert ("never started" if case == "never started" else "interrupted by a restart") in second, second
        computer.run(its_desk(task), "rm -f slow")
        again = tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-4")
        assert not again.get("isError"), again
    ran = "x\nx\n" if case == "never started" else "x\nx\nx\n"
    assert computer.run(its_desk(task), "cat counter")["output"] == ran


def test_a_second_restart_tells_each_open_step_of_its_own_call(computer, isolated_database, monkeypatch):
    _, user = account()
    task = chat(user)
    arguments = {"command": "echo x >> counter", "wait": 30}
    tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-1")
    steps = [step(RUN, "completed", **arguments), step(RUN, "running", **arguments)]
    with cut_off(computer, task, "lumen_computer_run", arguments, "request", monkeypatch):
        told_of(task, *steps)
        steps.append(step(RUN, "running", **arguments))
        with cut_off(computer, task, "lumen_computer_run", arguments, "request", monkeypatch):
            told = told_of(task, *steps)
            assert len(told) == 2 and all("never started" in one for one in told), told
            again = tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-4")
            assert not again.get("isError"), again
    assert computer.run(its_desk(task), "cat counter")["output"] == "x\nx\n"


def test_a_session_without_steps_does_not_answer_with_the_older_run_either(computer, isolated_database, monkeypatch):
    """A Code turn that starts again has no messages of the attempt before."""
    _, user = account()
    task = chat(user)
    arguments = {"command": "echo x >> counter", "wait": 30}
    tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-1")
    with cut_off(computer, task, "lumen_computer_run", arguments, "request", monkeypatch):
        tool_dispatch._dispatch(task, "unshown", messages=[])
        again = tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-3")
        assert not again.get("isError"), again
    assert computer.run(its_desk(task), "cat counter")["output"] == "x\nx\n"


def test_a_stop_that_a_restart_cut_off_can_be_made_again(computer, isolated_database, monkeypatch):
    client, user = account()
    task = chat(user)
    run = {"command": "sleep 60", "wait": 0}
    job = json.loads(tool_dispatch.call(task, "lumen_computer_run", run, "rpc-1")["content"][0]["text"])["id"]
    stop = {"id": job}
    with cut_off(computer, task, "lumen_computer_stop", stop, "request", monkeypatch, "/stop"):
        told, = told_of(task, step(RUN, "completed", **run), step("lumen_lumen_computer_stop", "running", **stop))
        assert "Do not repeat" not in told and "does no harm" in told, told
        assert computer.ask("status", its_desk(task), id=job, wait=0)["running"]
        # Nobody looked whether it reached the command: the job view says so.
        stopped, = [row for row in client.get(f"/api/tasks/{task['id']}/tools").json() if row["name"] == "lumen_computer_stop"]
        assert stopped["uncertain"] is True, stopped
        again = tool_dispatch.call(task, "lumen_computer_stop", stop, "rpc-3")
        assert not again.get("isError"), again
        assert not computer.ask("status", its_desk(task), id=job, wait=10)["running"]


def seeded(task, name, arguments, state="started", result=None):
    """A receipt as an earlier attempt left it."""
    call = uuid4()
    with connection() as db:
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result,delivered_foreign) "
                   "SELECT %s,id,data_owner,actor_id,%s,%s,%s,%s,false FROM tasks WHERE id=%s",
                   (call, name, Jsonb(arguments), state, Jsonb(result or {}), task["id"]))
    return call


def test_the_check_of_a_command_on_her_computer_names_that_computer(isolated_database):
    _, user = account()
    task = chat(user)
    machine = str(uuid4())
    arguments, ran = {"computer": machine, "command": "make"}, {"computer": machine, "command": "make again"}
    call = seeded(task, "lumen_computer_run", arguments, result={"stands": False, "left": True})
    told, = told_of(task, step(RUN, "running", **arguments))
    assert f"lumen_computer_status with id {call.hex} (computer {machine})" in told, told
    again = tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-2")["content"][0]["text"]
    assert "outcome_unclear" in again and f"der Kennung {call.hex} (computer {machine})" in again, again
    done = seeded(task, "lumen_computer_run", ran, "completed", {"unclear": "x"})
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace=jsonb_set(coalesce(engine_trace,'{}'),'{resume}',%s) WHERE id=%s",
                   (Jsonb({"carried": [str(done)]}), task["id"]))
    short = tool_dispatch.call(task, "lumen_computer_run", ran, "rpc-3")["content"][0]["text"]
    assert "already_carried_out" in short and f"der Kennung {done.hex} (computer {machine})" in short, short


def test_a_computer_that_starts_a_moment_after_the_worker_is_still_asked(computer, isolated_database, monkeypatch):
    with lost(computer, "request", monkeypatch, "echo eins >> counter") as (_, _, _, continued):
        monkeypatch.setenv("LUMEN_COMPUTER_URL", f"http://127.0.0.1:{computer.port}")
        computer.stop()
        later = threading.Timer(3, computer.start)
        later.start()
        told = continued()
        later.join()
        assert "never started" in told and "Call it again" in told, told


def test_a_command_that_was_looked_up_goes_on_and_its_calls_repeat_nothing(computer, isolated_database, monkeypatch):
    with lost(computer, "answer", monkeypatch, """lumen-tool lumen_drive_create_folder '{"name": "b"}'""") as (task, _, between, continued):
        tool_dispatch.invoke(task, "lumen_drive_create_folder", {"name": "a"})
        continued()
        with connection() as db:
            made = db.execute("SELECT id FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_drive_create_folder'", (task["id"],)).fetchone()["id"]
            # The task runs on after the lost worker: the folder it made itself counts as made before the restart.
            again = db.execute("UPDATE tasks SET generation=2,engine_trace=coalesce(engine_trace,'{}'::jsonb)||%s WHERE id=%s RETURNING *",
                               (Jsonb({"resume": {"before_restart": {str(made): True}}}), task["id"])).fetchone()
        status = tool_dispatch.call(again, "lumen_computer_status", {"id": kept_call(task)["id"].hex, "wait": 30}, "rpc-2")
        ran = json.loads(status["content"][0]["text"])
        assert ran["exit_code"] == 0, ran
        with connection() as db:
            folders = db.execute("SELECT state FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_drive_create_folder' ORDER BY created", (task["id"],)).fetchall()
        assert [one["state"] for one in folders] == ["completed", "completed"], (ran, folders)


def test_a_command_that_never_reached_the_computer_is_never_started_afterwards(computer, isolated_database, monkeypatch):
    with lost(computer, "request", monkeypatch, "echo eins >> counter") as (task, _, between, continued):
        told = continued()
        call = kept_call(task)
        assert "never started" in told and "Call it again" in told, told
        assert (call["state"], call["result"]["interrupted"]) == ("failed", True), call
        # The worker that only hung delivers its command now.
        between.release.set()
        deadline = time.monotonic() + 30
        while between.reply is None:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert between.reply.status_code == 409, between.reply.text
    assert computer.run(its_desk(task), "cat counter")["exit_code"] == 1


def test_a_command_of_a_computer_that_does_not_answer_is_unclear_and_only_it_is_not_made_again(computer, isolated_database, monkeypatch):
    with lost(computer, "request", monkeypatch, "echo eins >> counter") as (task, arguments, between, continued):
        monkeypatch.setenv("LUMEN_COMPUTER_URL", f"http://127.0.0.1:{free_port()}")
        told = continued()
        job = kept_call(task)["id"].hex
        assert "Outcome unclear" in told and job in told and "never started" not in told, told
        again = tool_dispatch.call(task, "lumen_computer_run", arguments, "rpc-2")
        assert again["isError"] and "outcome_unclear" in again["content"][0]["text"] and job in again["content"][0]["text"], again
        other = tool_dispatch.call(task, "lumen_notes_search", {"query": "x"}, "rpc-3")
        assert not other.get("isError"), other


def test_a_command_asked_twice_starts_once_and_a_name_asked_about_stays_refused(computer):
    mine, name = desk(), uuid4().hex
    for _ in range(2):
        computer.ask("run", mine, command="echo eins >> counter", job=name, wait=30, task=str(uuid4()), network=True)
    assert computer.run(mine, "cat counter")["output"] == "eins\n"
    assert computer.ask("lost", mine, id=name)["exit_code"] == 0
    never, elsewhere = uuid4().hex, desk()
    for where in (mine, elsewhere):
        assert computer.ask("lost", where, id=never) == {"never": True}
    computer.stop()
    computer.start()
    computer.ask("run", mine, status=409, command="echo zwei >> counter", job=never, wait=0, task=str(uuid4()), network=True)
    assert computer.run(mine, "cat counter")["output"] == "eins\n"


def test_a_command_whose_output_was_cleared_away_does_not_read_as_never_started(computer):
    computer.stop()
    computer.extra = {"LUMEN_CODE_LOG_BYTES": "65536"}
    computer.start()
    # The finished job with the first name is cleared away first.
    mine, first = desk(), "0" * 32
    computer.ask("run", mine, command="echo eins", job=first, wait=30, task=str(uuid4()), network=True)
    for _ in range(4):
        computer.run(mine, "head -c 30000 /dev/zero | tr '\\0' a")
    computer.ask("status", mine, status=404, id=first)
    assert computer.ask("lost", mine, id=first) == {"gone": True}


def test_a_command_of_a_code_project_is_still_known_after_the_computer_restarts(computer):
    project = CodeProject(computer)
    job = uuid4().hex
    project.ask("run", command="sleep 30", job=job, wait=0, task=str(uuid4()), network=True)
    computer.stop()
    computer.start()
    heard = project.ask("lost", id=job)
    assert heard["interrupted"] and not heard["running"], heard
    assert project.ask("lost", id=uuid4().hex) == {"never": True}


# ---- the browser she operates herself (`lumen_computer_hand_over`, `rust/src/computer_browser.rs`) ----

HAND_OVER = "lumen_computer_hand_over"
PORTAL = "https://portal.example.test/login"
SECRET = "sesam-oeffne-dich-4711"

# Stands in for the headless browser, behind the same boundary: the DevTools protocol on the pipe (3 and 4), a
# greeting on the DevTools port and a log of what it was told in the folder of the conversation. A click at x=5
# downloads `rechnung.pdf`, one at x=6 a file whose name leads out, one at x=4 only half of one; one at x=9 opens a
# window of the page.
FAKE_BROWSER = r'''#!/usr/bin/python3
import base64, json, os, socket, sys, threading, time

# A helper that outlives the browser for a moment, as a real one's processes can.
if os.fork() == 0:
    os.close(3)
    os.close(4)
    time.sleep(0.5)
    os._exit(0)

flags = dict((a.split("=", 1) + [""])[:2] for a in sys.argv[1:] if a.startswith("--"))
port = int(flags["--remote-debugging-port"])
listener = socket.socket()
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", port))
listener.listen()


def hear(peer):
    # One that takes over where downloads go, as Playwright does: once it is gone, the real browser saves none.
    said = b""
    while True:
        try:
            chunk = peer.recv(99)
        except OSError:
            break
        if not chunk:
            break
        said += chunk
    if said == b"take":
        asked["behavior"] = "default"


def greet():
    # The connections stay open, as a DevTools one does.
    while True:
        peer, _ = listener.accept()
        peer.sendall(b"devtools of %d\n" % port)
        threading.Thread(target=hear, args=(peer,), daemon=True).start()


threading.Thread(target=greet, daemon=True).start()
pages, downloads, held, size = {}, "", None, None
asked, count = {}, 0


def log(**entry):
    with open(os.path.join(os.path.dirname(downloads), ".fake-browser.jsonl"), "a") as out:
        out.write(json.dumps(entry) + "\n")


def send(message):
    os.write(4, json.dumps(message).encode() + b"\0")


def attach(number):
    target, session = f"T{number}", f"S{number}"
    pages[session] = dict(target=target, url="about:blank", typed="")
    send(dict(method="Target.attachedToTarget",
              params=dict(sessionId=session, targetInfo=dict(type="page", targetId=target))))


def page_of(target):
    return next(page for page in pages.values() if page["target"] == target)


def download(x):
    # As the real one: "allow" writes under the name the site gave, over what is there; "allowAndName" under an
    # identifier, and says the name. Half a file ends in `.crdownload` and is never called complete.
    global count
    if asked["behavior"] == "default":
        log(download="canceled")
        return
    count += 1
    guid, name = f"0000-{count}", "../weg.pdf" if x == 6 else "rechnung.pdf"
    named = asked["behavior"] == "allowAndName"
    file = (guid if named else os.path.basename(name)) + (".crdownload" if x == 4 else "")
    try:
        os.makedirs(downloads, exist_ok=True)
        with open(os.path.join(downloads, file), "w") as out:
            out.write("PDF" if count == 1 else f"PDF {count}")
    except OSError:
        log(download="refused")
        return
    log(download="written")
    if named and asked.get("eventsEnabled"):
        send(dict(method="Browser.downloadWillBegin", params=dict(guid=guid, suggestedFilename=name)))
        send(dict(method="Browser.downloadProgress",
                  params=dict(guid=guid, state="inProgress" if x == 4 else "completed")))


def heard(message):
    global downloads, held, size
    method, params, session = message["method"], message.get("params", {}), message.get("sessionId")
    result = {}
    if method == "Browser.setDownloadBehavior":
        started, downloads = not downloads, params["downloadPath"]
        asked.update(params)
        if started:
            log(started=port, argv=sys.argv[1:], env={k: os.environ.get(k) for k in ("TZ", "LANG", "LC_ALL")})
    elif method == "Target.setAutoAttach":
        attach(1)
    elif method == "Target.createTarget":
        number = len(pages) + 1
        attach(number)
        result = dict(targetId=f"T{number}")
    elif method == "Target.getTargetInfo":
        url = page_of(params["targetId"])["url"]
        result = dict(targetInfo=dict(url=url, title="Portal"))
    elif method == "Page.navigate":
        log(navigated=params["url"], page=pages[session]["target"])
        flag = os.path.join(os.path.dirname(downloads), ".unreachable")
        if os.path.exists(flag):
            os.unlink(flag)
            send(dict(id=message["id"], result=dict(errorText="net::ERR_NAME_NOT_RESOLVED")))
            return
        if "herunterladen" in params["url"]:
            send(dict(id=message["id"], result=dict(errorText="net::ERR_ABORTED")))
            return
        pages[session]["url"] = params["url"]
        send(dict(method="Page.domContentEventFired", sessionId=session, params={}))
    elif method == "Runtime.evaluate":
        log(evaluated=params["expression"], page=pages[session]["target"])
    elif method == "Page.captureScreenshot":
        pause = os.path.join(os.path.dirname(downloads), ".pause")
        if os.path.exists(pause):
            log(paused=True)
            while os.path.exists(pause):
                time.sleep(0.01)
        if pages[session].pop("moving", None):
            pages[session]["url"] = "https://anderswo.example.test/"
        picture = f"{pages[session]['url']} {size} {pages[session]['typed']}"
        result = {} if pages[session].get("blind") else dict(data=base64.b64encode(picture.encode()).decode())
    elif method == "Emulation.setDeviceMetricsOverride":
        # As the real one: 0 keeps the scale the program was started with.
        size = f"{params['width']}x{params['height']}@{params['deviceScaleFactor'] or flags.get('--force-device-scale-factor', 1)}"
    elif method == "Page.addScriptToEvaluateOnNewDocument":
        log(script=params["source"], page=pages[session]["target"])
    elif method == "Input.dispatchMouseEvent":
        log(mouse=params)
        if params["type"] == "mouseReleased" and params["x"] in (4, 5, 6):
            download(params["x"])
        if params["type"] == "mouseReleased" and params["x"] == 8:
            # The page goes to another host while its next picture is taken.
            pages[session]["moving"] = True
        if params["type"] == "mouseReleased" and params["x"] == 7:
            # It goes to another host and no picture can be taken of it.
            pages[session].update(url="https://dritte.example.test/", blind=True)
        if params["type"] == "mouseReleased" and params["x"] == 9:
            send(dict(method="Page.javascriptDialogOpening", sessionId=session,
                      params=dict(type="confirm", message="Wirklich?")))
            held = message["id"]
            return
    elif method == "Input.dispatchKeyEvent":
        log(key=params["type"], name=params["key"])
        if params["type"] == "keyDown" and params["key"] != "Enter":
            pages[session]["typed"] += params["text"]
    elif method == "Page.handleJavaScriptDialog":
        log(dialog=params)
        send(dict(method="Page.javascriptDialogClosed", sessionId=session, params={}))
        send(dict(id=held, result={}))
    elif method == "Page.getNavigationHistory":
        result = dict(currentIndex=0, entries=[dict(id=1, url="about:blank")])
    send(dict(id=message["id"], result=result))


buffer = b""
while True:
    chunk = os.read(3, 65536)
    if not chunk:
        break
    buffer += chunk
    while b"\0" in buffer:
        raw, buffer = buffer.split(b"\0", 1)
        heard(json.loads(raw))
'''


@pytest.fixture
def browsing(computer, tmp_path):
    """Lumen's computer with a stand-in as its browser; what the service says goes to `computer.log`."""
    program = tmp_path / "fake-browser" / "chromium"
    program.parent.mkdir()
    program.write_text(FAKE_BROWSER)
    program.chmod(0o755)
    computer.stop()
    computer.extra = {"LUMEN_BROWSER_BIN": str(program)}
    computer.log = tmp_path / "computer.log"
    computer.start()
    computer.program = str(program)
    yield computer


def hand_over(task, url=PORTAL, reason="Melde dich bitte an."):
    return tool_dispatch.invoke(task, HAND_OVER, {"url": url, "reason": reason})


def waits(task, url=PORTAL, words="Noch nicht übergeben"):
    """The call asks her; the run waits."""
    with pytest.raises(HTTPException) as asked:
        hand_over(task, url)
    assert asked.value.status_code == 403 and words in asked.value.detail, asked.value.detail
    parked(task)


def card(client, task):
    listed = client.get(f"/api/tasks/{task['id']}/tool-approvals?repeat=true")
    assert listed.status_code == 200, listed.text
    row, = listed.json()
    return row


def act(client, task, row, status=200, **action):
    reply = client.post(f"/api/tasks/{task['id']}/approvals/tool/{row['id']}/browser", json=action)
    assert reply.status_code == status, (reply.status_code, reply.text)
    return reply.json()


def look(client, task, row, **size):
    return act(client, task, row, **(dict(do="look", width=390, height=700, scale=2) | size))


def click(client, task, row, x, y=10):
    act(client, task, row, do="mouse", phase="down", x=x, y=y, width=390, height=700)
    return act(client, task, row, do="mouse", phase="up", x=x, y=y, width=390, height=700)


def answered(client, task, row, allow=True):
    reply = client.post(f"/api/tasks/{task['id']}/approvals/tool/{row['id']}", json={"allow": allow})
    assert reply.status_code == 200 and reply.json() == {"state": "queued" if allow else "declined"}, reply.text
    return resumed(task)


def place(computer, task):
    with connection() as db:
        row = db.execute("SELECT actor_id,conversation_id FROM tasks WHERE id=%s", (task["id"],)).fetchone()
    return str(row["actor_id"]), str(row["conversation_id"])


def told(computer, task):
    """What the stand-in was told, in the folder of the task's conversation."""
    log = computer.folder(place(computer, task)) / "box/.fake-browser.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def ports(computer, task):
    return [entry["started"] for entry in told(computer, task) if "started" in entry]


def reaches(port):
    return f"python3 -c 'import os, socket; print(socket.create_connection((\"127.0.0.1\", {port}), 2).recv(99).decode(), end=\"\")'"


def picture(view):
    return b64decode(view["image"]).decode()


def test_she_signs_in_herself_and_only_then_the_run_has_the_browser(browsing, isolated_database, rust_server):
    client, user = account()
    other = "https://zweite.example.test/"
    main = chat(user, prompt=f"Hol die Rechnungen von {PORTAL} und {other}")
    assert HAND_OVER in {tool["name"] for tool in tool_dispatch.catalogue(main)}
    assert HAND_OVER not in {tool["name"] for tool in tool_dispatch.catalogue(part_of(user, chat(user)))}
    waits(main)
    row = card(client, main)
    assert (row["title"], row["body"]) == ("Lumen braucht deine Anmeldung", "Melde dich bitte an.")
    assert row["lines"] == [{"label": "Adresse", "text": PORTAL}, {"label": "Browser", "field": {
        "at": 0, "name": "browser", "type": "browser", "label": "Browser öffnen"}}]
    assert row["code"] is False and "Nur du bedienst diesen Browser" in row["note"]
    # Without her looking at it nothing runs, and the card alone starts no browser.
    assert not processes(browsing.program) and not told(browsing, main)

    first = look(client, main, row)
    assert (first["fresh"], first["host"], first["title"], first["width"], first["height"], first["dialog"]) == \
        (True, "portal.example.test", "Portal", 390, 700, None), first
    assert picture(first) == f"{PORTAL} 390x700@2 "
    port, = ports(browsing, main)
    # No command reaches the port while she is at it, also one that names it.
    before = browsing.run(place(browsing, main), reaches(port), task=str(main["id"]))
    assert before["exit_code"] == 1 and "PermissionError" in before["output"], before

    # The scale holds for the browser's life. An emulated one, changed under a page, put every later tap at half its
    # place in the real browser.
    second = look(client, main, row, width=800, height=600, scale=1)
    assert second["fresh"] is False and picture(second) == f"{PORTAL} 800x600@2 "
    click(client, main, row, 20, 30)
    act(client, main, row, do="wheel", x=1, y=2, dx=0, dy=120, width=800, height=600)
    typed = act(client, main, row, do="text", text=SECRET)
    assert picture(typed).endswith(SECRET)
    act(client, main, row, do="key", key="Enter")
    act(client, main, row, do="key", key="Tab", shift=True)
    act(client, main, row, do="back")
    # A window of the page: it is shown, nothing else acts until it is closed.
    opened = click(client, main, row, 9)
    assert opened["dialog"] == {"kind": "confirm", "text": "Wirklich?"}, opened
    act(client, main, row, do="text", text="nicht")
    assert act(client, main, row, do="dialog", accept=True)["dialog"] is None
    click(client, main, row, 5)
    events = told(browsing, main)
    assert [entry["mouse"]["type"] for entry in events if "mouse" in entry][:3] == [
        "mousePressed", "mouseReleased", "mouseWheel"]
    assert [entry["name"] for entry in events if entry.get("key") == "keyDown"] == list(SECRET) + ["Enter"]
    assert [entry["dialog"] for entry in events if "dialog" in entry] == [{"accept": True, "promptText": ""}]
    assert (browsing.folder(place(browsing, main)) / "box/Downloads/rechnung.pdf").read_text() == "PDF"
    started = next(entry for entry in events if "started" in entry)
    assert "--mute-audio" in started["argv"] and started["env"]["LANG"] == "de_DE.UTF-8", started
    # Without a UTF-8 locale that is there, the real one names a download with an umlaut "download".
    assert started["env"]["LC_ALL"] == "C.UTF-8", started
    assert "--force-device-scale-factor=2" in started["argv"], started

    task = answered(client, main, row)
    # The finished card shows nothing any more.
    act(client, task, row, status=404, do="look", width=390, height=700, scale=1)
    back = hand_over(task)
    assert (back["handed_back"], back["browser_port"]) == (True, port), back
    after = use(task, "echo $BROWSER_PORT; " + reaches("int(os.environ[\"BROWSER_PORT\"])"))
    assert (after["exit_code"], after["output"]) == (0, f"{port}\ndevtools of {port}\n"), after
    # Never a part of the run.
    part = part_of(user, task)
    refused = use(part, f"echo \"[$BROWSER_PORT]\"; " + reaches(port))
    assert refused["output"].startswith("[]\n") and "PermissionError" in refused["output"], refused

    # Another address in the same run: she is asked again, and it opens in a page of its own in the same browser.
    waits(task, other)
    again = card(client, task)
    # The port went back before she was asked: the card says the same as the first.
    assert again["note"] == row["note"]
    seen = look(client, task, again)
    assert (seen["fresh"], seen["host"]) == (False, "zweite.example.test") and ports(browsing, task) == [port], seen
    assert [(e["page"], e["navigated"]) for e in told(browsing, task) if "navigated" in e] == [("T1", PORTAL), ("T2", other)]
    # Every page draws its select lists itself: the browser's own list takes no tap. Told before the page gets an
    # address, and again once its document is there, for a window the page opens runs no script of the first kind.
    steps = [(e["page"], "address" if "navigated" in e else "before" if "script" in e else "there")
             for e in told(browsing, task) if "navigated" in e or "base-select" in e.get("script", e.get("evaluated", ""))]
    for page in ("T1", "T2"):
        assert [step for held, step in steps if held == page] == ["before", "address", "there"], steps


def test_only_she_sees_her_browser_and_nothing_she_types_is_kept(browsing, isolated_database, rust_server, tmp_path):
    client, user, phone, _ = paired_mobile()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    act(client, main, row, do="text", text=SECRET)
    # Another person, her own paired phone and a card that does not exist get no picture.
    stranger, _ = account()
    act(stranger, main, row, status=404, do="look", width=390, height=700, scale=1)
    # The phone is signed in and sees her tasks; her browser is not for it.
    assert phone.get(f"/api/tasks/{main['id']}/tool-approvals").status_code == 200
    act(phone, main, row, status=404, do="look", width=390, height=700, scale=1)
    act(client, main, dict(id=str(uuid4())), status=404, do="look", width=390, height=700, scale=1)
    # What is not one of the actions is turned away, without repeating what came.
    for wrong in (dict(do="text", text=SECRET, extra=1), dict(do="navigate", url=SECRET), dict(do=SECRET),
                  dict(do="back", x=1), dict(do="look", width=SECRET, height=1, scale=1), dict(do="release")):
        reply = client.post(f"/api/tasks/{main['id']}/approvals/tool/{row['id']}/browser", json=wrong)
        assert reply.status_code in (400, 422) and SECRET not in reply.text, (wrong, reply.status_code, reply.text)
    # The computer is gone: a sentence, nothing of what was typed.
    browsing.stop()
    reply = client.post(f"/api/tasks/{main['id']}/approvals/tool/{row['id']}/browser",
                        json=dict(do="text", text=SECRET))
    assert reply.status_code == 409 and SECRET not in reply.text, reply.text
    with connection() as db:
        tables = [r["table_name"] for r in db.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")]
        for table in tables:
            found = db.execute(f'SELECT count(*) AS n FROM public."{table}" t WHERE t::text LIKE %s',
                               ("%" + SECRET + "%",)).fetchone()["n"]
            assert not found, table
    for written in (browsing.log, tmp_path / "rust.log"):
        assert SECRET not in written.read_text(), written


def cards(task):
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM assistant_tool_calls WHERE task_id=%s AND decision_state IS NOT NULL",
                          (task["id"],)).fetchone()["n"]


def test_only_her_watched_conversation_gets_a_browser(browsing, isolated_database, rust_server, fake_runtime, monkeypatch):
    from test_code_followups import prepared
    from test_project_chat import setup, start
    from test_rust_code_tools import turn

    client, user = account()
    unwatched = routine(client, user)
    main = chat(user)
    for task in (unwatched, part_of(user, main), native_worker.running_task(user, tools_enabled=True, watched=False)):
        with pytest.raises(HTTPException) as refused:
            hand_over(task)
        assert refused.value.status_code == 403, refused.value.detail
        assert "Nichts wurde geöffnet" in refused.value.detail or "Teilauftrag" in refused.value.detail, refused.value.detail
        assert cards(task) == 0
    # A project conversation keeps its boundary: the tool is neither offered nor made.
    reader, _, project, _ = setup()
    with connection() as db:
        shared = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '10 minutes' WHERE id=%s RETURNING *",
                            (start(reader, project).json()["task"]["id"],)).fetchone()
    assert HAND_OVER not in {tool["name"] for tool in tool_dispatch.catalogue(shared)}
    with pytest.raises(HTTPException) as refused:
        hand_over(shared)
    assert refused.value.status_code == 403 and cards(shared) == 0, refused.value.detail
    for url in ("http://portal.example.test/", "portal.example.test", "file:///etc/passwd", "about:blank", "data:text/html,x"):
        with pytest.raises(HTTPException) as refused:
            hand_over(main, url)
        assert refused.value.status_code == 422 and "https" in refused.value.detail, (url, refused.value.detail)
    answer = fake_runtime.answer
    fake_runtime.answer = lambda method, path, body: (200, {"head": "a" * 40}) if path.endswith("/create") else answer(method, path, body)
    coder, _, _, base = prepared(monkeypatch)
    code = turn(coder, base, "build")
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", TOKEN)
    with pytest.raises(HTTPException) as refused:
        hand_over(code)
    assert refused.value.status_code == 403 and "Code-Projekten" in refused.value.detail, refused.value.detail
    assert cards(code) == 0 and not processes(browsing.program)


def test_after_foreign_content_only_a_seen_address_goes_into_her_browser(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user, prompt=f"Hol die Rechnung von {PORTAL}")
    use(main, "echo https://gedruckt.example.test/login")
    read(main, "lumen_web_read")
    with pytest.raises(HTTPException) as held:
        hand_over(main, "https://gedruckt.example.test/login")
    assert "Leitplanke Abfluss" in held.value.detail and "lumen_web_search" in held.value.detail, held.value.detail
    waits(main)


def test_the_browser_ends_with_its_run_and_after_a_restart_she_is_asked_again(browsing, isolated_database, rust_server):
    client, user = account()
    # Cancelling a run that only used the browser ends it.
    stopped = chat(user)
    waits(stopped)
    look(client, stopped, card(client, stopped))
    assert processes(browsing.program)
    assert client.post(f"/api/tasks/{stopped['id']}/cancel").json()["state"] == "cancelled"
    gone(browsing.program)
    # "Nicht jetzt" closes it, and the run is not asked again.
    declined = chat(user)
    waits(declined)
    row = card(client, declined)
    look(client, declined, row)
    assert act(client, declined, row, do="close") == {"closed": True}
    gone(browsing.program)
    task = answered(client, declined, row, allow=False)
    with pytest.raises(HTTPException) as refused:
        hand_over(task)
    assert "Frage nicht erneut" in refused.value.detail, refused.value.detail
    # A restart of the computer: the next look starts a new one with a new port.
    main = chat(user)
    waits(main)
    row = card(client, main)
    assert look(client, main, row)["fresh"] is True
    browsing.stop()
    gone(browsing.program)
    browsing.start()
    act(client, main, row, status=409, do="text", text="x")
    assert look(client, main, row)["fresh"] is True
    first, second = ports(browsing, main)
    assert first != second
    # Restarted after her "Fertig": she is asked again, and told why.
    task = answered(client, main, row)
    browsing.stop()
    browsing.start()
    waits(task, words="weg")
    again = card(client, task)
    assert "läuft nicht mehr" in again["note"]
    assert look(client, task, again)["fresh"] is True
    # Her browser ends where the run is cleaned up as ended.
    browsing.client.post("/over", json={"task": str(task["id"]), "ended": True}).raise_for_status()
    gone(browsing.program)


def test_where_the_service_is_the_first_process_nothing_of_the_browser_stays(browsing, isolated_database, rust_server):
    # In a pod without an init the service adopts what the browser leaves behind, as a subreaper does here (36).
    browsing.stop()
    browsing.preexec = lambda: ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)
    browsing.start()
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    assert act(client, main, row, do="close") == {"closed": True}
    time.sleep(1)
    left = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError):
            name, rest = stat.read_text().rsplit(")", 1)
            if rest.split()[:2] == ["Z", str(browsing.process.pid)]:
                left.append(name)
    assert not left, left


def test_a_download_never_leaves_the_folder_of_the_conversation(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user, prompt=f"Hol die Rechnung von {PORTAL}")
    other = desk()
    assert browsing.run(other, "true")["exit_code"] == 0
    target = browsing.folder(other) / "box"
    assert use(main, f"ln -s {target} Downloads")["exit_code"] == 0
    waits(main)
    row = card(client, main)
    look(client, main, row)
    click(client, main, row, 5)
    assert [e["download"] for e in told(browsing, main) if "download" in e] == ["refused"]
    assert not (target / "rechnung.pdf").exists()


def files(folder):
    return {file.name: file.read_text() for file in folder.iterdir() if not file.is_symlink()}


def test_downloads_of_one_name_are_all_kept(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    click(client, main, row, 5)
    click(client, main, row, 5)
    # A link under the next name is a file of that name like any other: it stays, and nothing is written through it.
    linked = browsing.run(place(browsing, main), "ln -s ../nirgends 'Downloads/rechnung (3).pdf'", task=str(main["id"]))
    assert linked["exit_code"] == 0, linked
    click(client, main, row, 5)
    # Half a file never stands under its name, and a name that leads out of the folder is not taken.
    click(client, main, row, 4)
    click(client, main, row, 6)
    box = browsing.folder(place(browsing, main)) / "box"
    assert files(box / "Downloads") == {"rechnung.pdf": "PDF", "rechnung (2).pdf": "PDF 2", "rechnung (4).pdf": "PDF 3",
                                        "0000-4.crdownload": "PDF 4", "0000-5": "PDF 5"}
    assert os.readlink(box / "Downloads/rechnung (3).pdf") == "../nirgends"
    assert not (box / "nirgends").exists() and not (box / "weg.pdf").exists()


def test_a_download_is_not_named_behind_a_link(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user, prompt=f"Hol die Rechnung von {PORTAL}")
    assert use(main, "mkdir anderswo && ln -s anderswo Downloads")["exit_code"] == 0
    waits(main)
    row = card(client, main)
    look(client, main, row)
    click(client, main, row, 5)
    # The browser wrote there behind its boundary; the service, which has none, does not follow it.
    assert files(browsing.folder(place(browsing, main)) / "box/anderswo") == {"0000-1": "PDF"}


def test_the_browser_view_is_no_card_for_a_paired_computer(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    # Her browser shows the card; her paired computer's own list leaves it out, as the list without fields does.
    assert card(client, main)["tool"] == HAND_OVER
    _, desktop = paired_desktop(client, ["tasks", "approvals"])
    for listed in (rust_server.get(f"/bridge/tasks/{main['id']}/approvals", headers=desktop),
                   client.get(f"/api/tasks/{main['id']}/tool-approvals")):
        assert listed.status_code == 200 and listed.json() == [], listed.text


def test_only_her_web_browser_answers_the_browser_card(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    _, desktop = paired_desktop(client, ["tasks", "approvals"])
    key = {"Authorization": "Bearer " + KEYS[desktop["Authorization"].split(" ", 1)[1]]}
    # Her paired program cannot show the card and so answers it neither way, also with her own key and its id.
    for allow in (True, False):
        refused = rust_server.post(f"/bridge/tasks/{main['id']}/approvals/tool/{row['id']}", headers=key, json={"allow": allow})
        assert refused.status_code == 409, refused.text
    assert card(client, main) == row
    answered(client, main, row)


@pytest.mark.parametrize("allow", [True, False])
def test_the_call_that_asked_her_is_no_failed_step(browsing, isolated_database, rust_server, allow):
    client, user = account()
    main = chat(user)
    waits(main)

    def listed():
        row, = client.get(f"/api/tasks/{main['id']}/tools").json()
        return row["state"], row["step"], row["error"]

    # The receipt ends refused so that the run makes the call again; her list says what became of the question.
    # Allowed is not executed: the call that carries it out comes after, with a receipt of its own.
    assert listed() == ("completed", "proposed", None)
    answered(client, main, card(client, main), allow)
    assert listed() == ("completed", "allowed" if allow else "declined", None)


# A command that holds a connection to her browser and stays.
HOLD = ("python3 -c 'import os, socket, time; s = socket.create_connection((\"127.0.0.1\", int(os.environ[\"BROWSER_PORT\"])));"
        " print(s.recv(99).decode(), end=\"\", flush=True); time.sleep(600)' {0} > {0}.log 2>&1 & sleep 1; cat {0}.log")


def test_a_further_hand_over_takes_the_port_back_until_she_is_done_again(browsing, isolated_database, rust_server, request):
    request.addfinalizer(lambda: kill("holder-8471"))
    request.addfinalizer(lambda: kill("holder-8473"))
    request.addfinalizer(lambda: kill("sleep 61.8472"))
    client, user = account()
    main = chat(user, prompt=f"Hol die Rechnung von {PORTAL}")
    waits(main)
    row = card(client, main)
    look(client, main, row)
    task = answered(client, main, row)
    port = hand_over(task)["browser_port"]
    # A command of the run holds a connection to her browser; a subtask of the run has a command of its own.
    held = use(task, HOLD.format("holder-8471"))
    assert held["output"] == f"devtools of {port}\n" and processes("holder-8471"), held
    part = part_of(user, task)
    assert use(part, "sleep 61.8472 > /dev/null 2>&1 & echo on")["output"] == "on\n"
    waits(task)
    # The command that had the port has ended, the one of the subtask has not; no new one reaches the port.
    gone("holder-8471")
    assert processes("sleep 61.8472") and processes(browsing.program)
    for of in (task, part):
        refused = browsing.run(place(browsing, task), 'echo "[$BROWSER_PORT]"; ' + reaches(port), task=str(of["id"]))
        assert refused["output"].startswith("[]\n") and "PermissionError" in refused["output"], refused
    again = card(client, task)
    assert again["note"] == row["note"]
    # Browser, page and sign-in stay: a second factor in the middle of a sign-in needs that.
    assert look(client, task, again)["fresh"] is False and ports(browsing, task) == [port]
    act(client, task, again, do="text", text=SECRET)
    # As with every question, her answer sends the run on once its subtask has ended.
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (part["id"],))
    task = answered(client, task, again)
    assert hand_over(task)["browser_port"] == port
    assert use(task, reaches('int(os.environ["BROWSER_PORT"])'))["output"] == f"devtools of {port}\n"
    # One that ended holds nothing, also once the output of later ones has pushed its record out: the browser stays.
    use(task, "head -c 20000000 /dev/zero | tr '\\0' x")
    waits(task)
    last = card(client, task)
    assert look(client, task, last)["fresh"] is False and ports(browsing, task) == [port]
    task = answered(client, task, last)
    assert hand_over(task)["browser_port"] == port
    # A command whose keeper was killed cannot be ended for certain: the browser ends instead.
    keeper = int(use(task, HOLD.format("holder-8473") + "; echo $PPID")["output"].split()[-1])
    os.kill(keeper, signal.SIGKILL)
    assert processes("holder-8473")
    waits(task, words="weg")
    gone(browsing.program)
    last = card(client, task)
    assert "läuft nicht mehr" in last["note"]
    assert look(client, task, last)["fresh"] is True and ports(browsing, task)[-1] != port


def test_her_downloads_are_saved_after_a_command_that_took_them_over(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user, prompt=f"Hol die Rechnung von {PORTAL}")
    waits(main)
    row = card(client, main)
    look(client, main, row)
    task = answered(client, main, row)
    hand_over(task)
    took = use(task, "python3 -c 'import os, socket; s = socket.create_connection((\"127.0.0.1\", int(os.environ[\"BROWSER_PORT\"])));"
                     " s.recv(99); s.sendall(b\"take\")'")
    assert took["exit_code"] == 0, took
    waits(task)
    again = card(client, task)
    look(client, task, again)
    click(client, task, again, 5)
    assert files(browsing.folder(place(browsing, task)) / "box/Downloads") == {"rechnung.pdf": "PDF"}


def test_no_project_reaches_a_port_of_her_browser_or_of_a_conversation(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    port, = ports(browsing, main)
    own = int(browsing.run(place(browsing, main), "echo $PORT", task=str(main["id"]))["output"])
    project = CodeProject(browsing)

    def grant(taken):
        return project.runtime.post(project.base + "/ports", json={"names": [], "connect": [taken]})

    # A command of a project may connect to what its project was granted: never to these.
    for taken in (port, own):
        refused = grant(taken)
        assert refused.status_code == 409, (taken, refused.status_code, refused.text)
    assert act(client, main, row, do="close") == {"closed": True}
    # The next command clears what ended away: the number is free again.
    browsing.run(place(browsing, main), "true", task=str(main["id"]))
    assert grant(port).status_code == 200, grant(port).text


@pytest.mark.parametrize("end", ["its worker is gone", "never begun again", "her account is off"])
def test_a_run_that_ends_without_its_worker_takes_her_browser_along(browsing, isolated_database, rust_server, end):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    reply = client.post(f"/api/tasks/{main['id']}/approvals/tool/{row['id']}", json={"allow": True})
    assert reply.status_code == 200, reply.text
    assert processes(browsing.program)
    with connection() as db:
        generation = db.execute("SELECT generation FROM tasks WHERE id=%s", (main["id"],)).fetchone()["generation"]
    if end == "its worker is gone":
        # For the fourth time: no further continuation.
        worker_died(main["id"], count=3)
        native_worker.recover_expired()
    elif end == "never begun again":
        with connection() as db:
            db.execute("UPDATE tasks SET updated=now()-interval '2 minutes',engine_trace=jsonb_build_object('start',"
                       "jsonb_build_object('generation',generation,'count',2)) WHERE id=%s", (main["id"],))
            db.execute("INSERT INTO outbox(task_id,queued) VALUES(%s,true) ON CONFLICT(task_id) DO UPDATE SET queued=true",
                       (main["id"],))
        native_worker.recover_expired()
    else:
        with connection() as db:
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        native_worker.execute(main["id"], generation=generation)
    with connection() as db:
        state = db.execute("SELECT state FROM tasks WHERE id=%s", (main["id"],)).fetchone()["state"]
    assert state == {"its worker is gone": "interrupted", "never begun again": "failed", "her account is off": "cancelled"}[end]
    gone(browsing.program)


def test_the_model_is_told_only_what_is_known_about_her_browser(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    act(client, main, row, do="close")
    task = answered(client, main, row, allow=False)
    with connection() as db:
        outcome = db.execute("SELECT confirmation->'outcome' AS said FROM assistant_tool_calls WHERE id=%s",
                             (row["id"],)).fetchone()["said"]
    # She may well have paid a bill there herself before she said "Not now".
    for said in (outcome["declined"], outcome["expired"]):
        assert "you got no access through this card" in said and "What she did there herself is unknown" in said, said
        assert "nothing was done" not in said, said
    with pytest.raises(HTTPException) as refused:
        hand_over(task)
    assert "nicht zurückgegeben" in refused.value.detail and "nicht bedient" not in refused.value.detail
    # "Done" is her word, not a proof of a sign-in.
    other = chat(user)
    waits(other)
    row = card(client, other)
    look(client, other, row)
    back = hand_over(answered(client, other, row))
    assert "check that the page is signed in" in back["next"] and "already signed in" not in back["next"], back


def test_a_download_before_done_is_said_to_her_and_to_the_model(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    assert "liegt aber sofort bei Lumen" in row["note"], row["note"]
    look(client, main, row)
    click(client, main, row, 5)
    # It is in the folder of the conversation before her "Done", and after "Not now" as well.
    act(client, main, row, do="close")
    answered(client, main, row, allow=False)
    assert (browsing.folder(place(browsing, main)) / "box/Downloads/rechnung.pdf").exists()
    with connection() as db:
        outcome = db.execute("SELECT confirmation->'outcome' AS said FROM assistant_tool_calls WHERE id=%s",
                             (row["id"],)).fetchone()["said"]
    assert all("Downloads/" in outcome[how] for how in ("declined", "expired")), outcome


def test_a_picture_never_stands_under_the_name_of_another_page(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    moved = click(client, main, row, 8)
    assert (moved["host"], picture(moved).split()[0]) == ("anderswo.example.test", "https://anderswo.example.test/"), moved
    blind = click(client, main, row, 7)
    assert (blind["host"], blind["image"]) == ("dritte.example.test", ""), blind


def test_an_address_that_did_not_open_is_said_and_tried_again(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    browsing.run(place(browsing, main), "touch .unreachable", task=str(main["id"]))
    failed = act(client, main, row, status=409, do="look", width=390, height=700, scale=2)
    assert failed["detail"] == "Die Seite ließ sich nicht öffnen.", failed
    assert look(client, main, row)["host"] == "portal.example.test"
    assert [entry["navigated"] for entry in told(browsing, main) if "navigated" in entry] == [PORTAL, PORTAL]
    # An address that answers with a download is aborted, not failed.
    other = chat(user)
    waits(other, "https://herunterladen.example.test/rechnung")
    look(client, other, card(client, other))


def test_a_tap_lands_in_the_size_of_the_picture_she_saw(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    # Her computer keeps its view open and gives the page its own size while she taps on the phone.
    wide = dict(width=1200, height=800, scale=1)
    for done in (dict(do="mouse", phase="down", x=5, y=5), dict(do="wheel", x=1, y=1, dx=0, dy=9)):
        assert picture(look(client, main, row, **wide)).split()[1] == "1200x800@2"
        seen = act(client, main, row, width=390, height=700, **done)
        assert (seen["width"], seen["height"], picture(seen).split()[1]) == (390, 700, "390x700@2"), seen


def test_a_second_window_looks_between_close_and_decline(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    act(client, main, row, do="close")
    # The second window had the same card open before the first one's decision arrived.
    look(client, main, row)
    answered(client, main, row, allow=False)
    act(client, main, row, status=404, do="look", width=390, height=700, scale=2)
    gone(browsing.program)


@contextlib.contextmanager
def slow_look(computer, client, task, row, status=200):
    """A look whose picture is not there before the block ends."""
    pause = computer.folder(place(computer, task)) / "box/.pause"
    pause.touch()
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(act, client, task, row, status=status, do="look", width=390, height=700, scale=2)
        try:
            deadline = time.monotonic() + 5
            while not any(entry.get("paused") for entry in told(computer, task)):
                assert time.monotonic() < deadline
                time.sleep(0.01)
            yield pending
        finally:
            pause.unlink()


def test_a_slow_look_holds_up_no_decision(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    with slow_look(browsing, client, main, row) as pending:
        # What an answer, a stop or a deletion takes.
        with connection() as db:
            assert db.execute("SELECT id FROM tasks WHERE id=%s FOR UPDATE SKIP LOCKED", (main["id"],)).fetchone()
    assert pending.result()["fresh"] is False
    task = answered(client, main, row)
    act(client, main, row, status=404, do="look", width=390, height=700, scale=2)
    assert [hand_over(task)["browser_port"]] == ports(browsing, task)


@pytest.mark.parametrize("state,status", [("declined", 404), ("queued", 200)])
def test_a_look_that_starts_a_browser_after_the_decision(browsing, isolated_database, rust_server, state, status):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    act(client, main, row, do="close")
    gone(browsing.program)
    with slow_look(browsing, client, main, row, status) as pending:
        # Decided, and its close was there before this look.
        with connection() as db:
            db.execute("UPDATE assistant_tool_calls SET decision_state=%s WHERE id=%s", (state, row["id"]))
    pending.result()
    if state == "declined":
        gone(browsing.program)
    else:
        assert processes(browsing.program)


def test_an_expired_question_leaves_no_browser(browsing, isolated_database, rust_server):
    client, user = account()
    main = chat(user)
    waits(main)
    row = card(client, main)
    look(client, main, row)
    with connection() as db:
        db.execute("UPDATE assistant_tool_calls SET decision_expires=now()-interval '1 second' WHERE id=%s", (row["id"],))
    assert native_worker.step("requests")["declined"] == 1
    gone(browsing.program)
