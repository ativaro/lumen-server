"""A command on Lumen's computer calls the tools of its run (`lumen-tool`): real engine, real computer, a
stand-in for the model provider."""
import json
import os
import re
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import native_worker
import service_keys
from database import connection
from rust_tool_fixture import drive_tools as drive_tools
from test_auth import account
from test_chat import group, ok, texts
from test_chat_lumen import decide, person, waiting
from test_own_computer import computer as computer, desk, processes
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec import submit
from test_taskexec_tools import earlier_writes
from test_taskexec_routine import due

ENGINE = os.getenv("LUMEN_OPENCODE_BIN") or "/usr/local/bin/opencode"
ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")
TEXT = "Fertig."
ENDED = ("completed", "failed", "cancelled", "interrupted", "waiting_approval")
#: what every script starts with
LIB = """
import json, subprocess, sys, time
def call(tool, **arguments):
    done = subprocess.run(["lumen-tool", tool, json.dumps(arguments)], capture_output=True, text=True)
    if done.returncode == 2:
        sys.exit("GONE " + done.stderr)
    return json.loads(done.stdout)
"""
SUM = """
total = count = offset = 0
while True:
    page = call("lumen_notes_search", query="Eintrag", offset=offset)
    if not page:
        break
    for hit in page:
        total += int(call("lumen_notes_read", id=hit["id"])["body"].split()[1])
        count += 1
    offset += len(page)
print("SUM", total, "of", count)
"""


class Model:
    def __init__(self):
        #: the moves of the run: (tool, arguments), a list of those (one step) or a text
        self.moves, self.requests, self.sizes = [], [], []
        #: overrides `moves`: f(request, steps the model has taken) -> move
        self.route = None
        self.origin = ""


@contextmanager
def model():
    state = Model()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def stream(self, delta, finish):
            chunk = {"id": "s", "object": "chat.completion.chunk", "created": int(time.time()), "model": "skript"}
            usage = {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14}
            raw = "".join("data: " + json.dumps({**chunk, **part}) + "\n\n" for part in (
                {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage}))
            data = (raw + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            value = json.loads(raw)
            if not value.get("tools"):
                return self.stream({"content": "Titel"}, "stop")
            state.requests.append(value)
            state.sizes.append(len(raw))
            done = sum(m["role"] == "assistant" and bool(m.get("tool_calls")) for m in value["messages"])
            move = state.route(value, done) if state.route else state.moves[done] if done < len(state.moves) else TEXT
            if isinstance(move, str):
                return self.stream({"content": move}, "stop")
            calls = [{"index": i, "id": f"call_{done}_{i}", "type": "function", "function": {
                "name": name, "arguments": json.dumps(arguments)}}
                for i, (name, arguments) in enumerate(move if isinstance(move, list) else [move])]
            self.stream({"tool_calls": calls}, "tool_calls")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.origin = f"http://127.0.0.1:{server.server_port}"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def stand_in(monkeypatch, isolated_database, rust_server, computer):
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", ENGINE)
    monkeypatch.setenv("LUMEN_ENGINE_SKILLS", str(ROOT / "server/skills"))
    monkeypatch.setenv("LUMEN_TEST_WEB", "1")
    with model() as state:
        monkeypatch.setenv("LUMEN_PROVIDER_ORIGINS", state.origin)
        state.computer = computer
        yield state


def provide(user, state):
    service_keys.store_provider(user["id"], dict(provider="skript", api_key="synthetic-only-key",
                                                 base_url=f"{state.origin}/v1", model="skript/skript"))


@pytest.fixture
def chat(stand_in):
    client, user = account()
    provide(user, stand_in)
    return client, user, stand_in


def command(script, wait=60):
    return ("lumen_lumen_computer_run", {"command": f"python3 - <<'EOF'\n{LIB}{script}\nEOF", "wait": wait})


def status(job, wait=60):
    return ("lumen_lumen_computer_status", {"id": job, "wait": wait})


def answers(value):
    """The results of the computer tools the model has seen in this request, oldest first."""
    found = []
    for message in value["messages"]:
        if message["role"] == "tool":
            try:
                result = json.loads(message["content"])
            except (TypeError, ValueError):
                continue
            if isinstance(result, dict) and "output" in result:
                found.append(result)
    return found


def follow(first, before=()):
    """Take the moves `before`, run `first`, then look after the command for as long as it runs."""
    def route(value, done):
        if done < len(before):
            return before[done]
        if done == len(before):
            return first
        last = answers(value)
        return status(last[-1]["id"]) if last and last[-1]["running"] and done < len(before) + 12 else TEXT
    return route


def output(state):
    return "".join(answer["output"] for request in state.requests[-1:] for answer in answers(request))


#: something foreign and something private, read first: then a command of a run nobody watches starts without
#: network, and what it calls may reach it
EXPOSED = [[("lumen_lumen_web_read", {"url": "https://vendor.example/seite"}),
            ("lumen_lumen_notes_search", {"query": "x"})]]


def work():
    native_worker.step("outbox")
    return native_worker.drain("default")


def row(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def receipts(identity, name=None):
    with connection() as db:
        rows = db.execute("SELECT * FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id",
                          (identity,)).fetchall()
    return [r for r in rows if name in (None, r["name"])]


def brief(identity):
    return [(r["name"], r["state"], (r["error"] or "")[:80]) for r in receipts(identity)]


def sent(identity, name="lumen_notification_send"):
    """What the run's calls of `name` carried out, by title or name: how often each."""
    titles = [r["arguments"].get("title") or r["arguments"].get("name") for r in receipts(identity, name)
              if r["state"] == "completed" and not r["result"].get("error")]
    return {title: titles.count(title) for title in titles}


def folders(user):
    with connection() as db:
        names = [r["name"] for r in db.execute("SELECT name FROM file_folders WHERE data_owner=%s ORDER BY name",
                                               (user["data_owner"],)).fetchall()]
    return {name: names.count(name) for name in names}


def in_her_routine(client, identity):
    """Make the task a run of her own routine that nobody watches: what only adds to her Drive is done at once."""
    routine = due(client, dict(name="Ordner", kind="assistant", prompt="Lege an."))
    with connection() as db:
        revision = db.execute("SELECT revision FROM routines WHERE id=%s", (routine,)).fetchone()["revision"]
        db.execute("UPDATE tasks SET watched=false,asked=false,routine_id=%s,routine_revision=%s WHERE id=%s",
                   (routine, revision, identity))


def notes(client, count):
    for i in range(count):
        client.post("/api/documents", json=dict(kind="note", title=f"Eintrag {i:03}", ai_allowed=True,
                                                body=f"Wert {i} . " + "Ein Satz dazu. " * 20)).raise_for_status()


def watch(condition, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return bool(condition())


def test_a_script_reads_200_notes_and_only_the_sum_reaches_the_model(chat):
    client, user, state = chat
    notes(client, 200)
    # One call waits at most 150 s; the model looks after a longer command like after any other.
    state.route = follow(command(SUM, wait=150))
    identity = submit(client, "Zaehle die Werte", tools=True)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], brief(identity)[-3:], output(state))
    assert "SUM 19900 of 200" in output(state), output(state)
    assert len(state.requests) <= 3 and "Ein Satz dazu" not in json.dumps(state.requests[-1]["messages"])
    reads = receipts(identity, "lumen_notes_read")
    assert len(reads) == 200 and all(r["state"] == "completed" for r in reads)
    # The receipt of the command says what it was answered with.
    last = receipts(identity)
    looked = [r for r in last if r["name"] in ("lumen_computer_run", "lumen_computer_status")][-1]
    assert looked["result"]["exit_code"] == 0 and "SUM 19900 of 200" in looked["result"]["output"], looked["result"]


def test_a_permission_in_the_middle_is_asked_once_and_nothing_goes_out_twice(stand_in):
    anna, ben = person("Anna"), person("Ben")
    provide(anna.account, stand_in)
    rooms = [group(anna, ben, name="Eins"), group(anna, ben, name="Zwei")]
    stand_in.route = follow(command(f"""
for n, room in enumerate({rooms!r}):
    call("lumen_notification_send", kind="result", title=f"vor {{n}}", body="x")
    print(n, call("lumen_chat_write", chat=room, text=f"Hallo {{n}}").get("sent"), flush=True)
call("lumen_notification_send", kind="result", title="zuletzt", body="x")
print("ENDE")
"""))
    identity = submit(anna.client, "Schreibe in beide Chats", tools=True)
    work()
    for n in range(2):
        assert row(identity)["state"] == "waiting_approval", (row(identity)["error"], brief(identity))
        assert [texts(ben, room) for room in rooms] == [["Hallo 0"]][:n] + [[]] * (2 - n)
        assert sent(identity) == {f"vor {k}": 1 for k in range(n + 1)}
        [asked] = waiting(anna, row(identity))
        ok(decide(anna, row(identity), asked["id"], True))
        work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], brief(identity))
    assert "ENDE" in output(stand_in), output(stand_in)
    assert [texts(ben, room) for room in rooms] == [["Hallo 0"], ["Hallo 1"]]
    assert sent(identity) == {"vor 0": 1, "vor 1": 1, "zuletzt": 1}
    assert len(receipts(identity, "lumen_chat_write")) == 2


def test_a_stop_in_the_middle_ends_the_script_and_nothing_more_goes_out(chat):
    client, user, state = chat
    state.route = follow(command("""
for i in range(30):
    call("lumen_drive_create_folder", name=f"n{i:02}")
    time.sleep(0.2)
"""), EXPOSED)
    identity = submit(client, "Lang", tools=True)
    in_her_routine(client, identity)
    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    assert watch(lambda: len(folders(user)) >= 3), (brief(identity), output(state))
    client.post(f"/api/tasks/{identity}/cancel").raise_for_status()
    worker.join(90)
    assert not worker.is_alive()
    count = folders(user)
    assert watch(lambda: not processes("lumen-tool"), 20), processes("lumen-tool")
    time.sleep(2)
    assert folders(user) == count and set(count.values()) == {1} and len(count) < 30, count


def test_a_computer_that_goes_away_in_the_middle_ends_the_call_and_not_the_run(chat):
    client, user, state = chat
    state.route = lambda value, done: command("""
print(call("lumen_drive_create_folder", name="n0").get("error", "ok"), flush=True)
time.sleep(20)
""") if done == 0 else TEXT
    identity = submit(client, "Weg", tools=True)
    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    try:
        assert watch(lambda: receipts(identity, "lumen_drive_create_folder")), brief(identity)
        time.sleep(1)
    finally:
        # Asked to end, it may still answer what is waited for.
        state.computer.process.kill()
        state.computer.process.wait(timeout=20)
    worker.join(90)
    assert not worker.is_alive() and row(identity)["state"] == "completed", (row(identity)["error"], brief(identity))
    [told] = [m["content"] for m in state.requests[-1]["messages"] if m["role"] == "tool"]
    assert "lumen_computer_status before you start anything again" in told, told


def test_after_a_restart_the_script_goes_on_and_nothing_goes_out_twice(chat):
    client, user, state = chat
    first = follow(command("""
for i in range(8):
    answer = call("lumen_drive_create_folder", name=f"n{i}")
    print(i, answer.get("error", "ok"), flush=True)
    if i == 2:
        time.sleep(12)
""", wait=60), EXPOSED)
    later = command('print(call("lumen_drive_create_folder", name="m0").get("error", "ok"))')

    def route(value, done):
        """As a model told of a restart does: the command is not run again. Its receipt names it."""
        told = re.findall(r"lumen_computer_run \(receipt ([0-9a-f-]{36})\): carried out", json.dumps(value["messages"]))
        if not told:
            return first(value, done)
        seen = [m["content"] for m in value["messages"] if m["role"] == "tool"]
        jobs = re.findall(r'id\\*": ?\\*"([0-9a-f]{32})', json.dumps(seen))
        if not jobs:
            return ("lumen_lumen_conversation_read", {"view": "call", "id": told[-1]})
        last = answers(value)
        if done < 14 and (not last or last[-1]["running"]):
            return status(jobs[-1])
        # The script is through: a command started after the restart.
        return later if done < 14 and len({answer["id"] for answer in last}) == 1 else TEXT

    state.route = route
    identity = submit(client, "Neustart", tools=True)
    in_her_routine(client, identity)

    def start():
        return subprocess.Popen([str(native_worker.binary()), "worker"], env=native_worker.environment(None),
                                cwd=native_worker.ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    worker = start()
    try:
        assert watch(lambda: len(folders(user)) >= 3), (brief(identity), row(identity)["state"])
        time.sleep(1)
        worker.kill()
        worker.wait(timeout=5)
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (identity,))
        worker = start()
        watch(lambda: row(identity)["state"] in ENDED, 120)
    finally:
        worker.kill()
        worker.wait(timeout=5)
    # The script ran through the loss and goes on where it stood: all eight, each once. A command started after it
    # meets the rule every run has after a restart: a further change of the same tool waits for her.
    assert row(identity)["state"] == "waiting_approval", (row(identity)["error"], brief(identity))
    assert folders(user) == {f"n{i}": 1 for i in range(8)}, (folders(user), brief(identity))
    held = receipts(identity, "lumen_drive_create_folder")[-1]
    assert held["arguments"] == {"name": "m0"} and held["state"] == "failed", held["result"]


def test_a_call_taken_again_is_read_back_and_done_once(chat):
    """As when an answer was lost on its way to the command: the same call comes again."""
    client, user, state = chat
    state.route = follow(command("""
import os, pathlib
folder = pathlib.Path(os.environ["LUMEN_CALLS"])
name = "e" * 32
def take():
    (folder / (name + ".new")).write_text(json.dumps(
        {"name": "lumen_drive_create_folder", "arguments": {"name": "einmal"}}))
    (folder / (name + ".new")).rename(folder / (name + ".call"))
    while (folder / (name + ".call")).exists():
        time.sleep(0.05)
    answer = folder / (name + ".answer")
    text = answer.read_text()
    answer.unlink()
    return json.loads(text)
first, second = take(), take()
print(first == second, "error" in first)
"""), EXPOSED)
    identity = submit(client, "Zweimal", tools=True)
    in_her_routine(client, identity)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], brief(identity))
    assert output(state).split() == ["True", "False"], (output(state), brief(identity))
    assert folders(user) == {"einmal": 1} and len(receipts(identity, "lumen_drive_create_folder")) == 1


def test_a_routine_that_writes_is_stopped_once_and_started_again_offline(chat):
    """Without having read before: the first private call makes a command with network one that may not go on."""
    client, user, state = chat
    again = command("""
for i in range(3):
    answer = call("lumen_drive_create_folder", name=f"r{i}")
    print(i, answer.get("error_code") or answer.get("error") or "ok", flush=True)
""")
    state.route = lambda value, done: again if done < 2 else TEXT
    identity = submit(client, "Routine", tools=True)
    in_her_routine(client, identity)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], brief(identity))
    first, second = answers(state.requests[-1])
    assert "withheld" in first["calls"] and "already_written" in first["calls"], first
    assert second["output"].split() == ["0", "already_written", "1", "ok", "2", "ok"], second
    assert folders(user) == {"r0": 1, "r1": 1, "r2": 1}


def test_what_a_run_without_her_read_does_not_reach_a_command_with_network(chat):
    client, user, state = chat
    note = client.post("/api/documents", json=dict(kind="note", title="Privat", body="GEHEIM-4711", ai_allowed=True))
    note.raise_for_status()
    script = f"""
print("web", "error" not in call("lumen_web_read", url="https://vendor.example/seite"))
print(call("lumen_notes_read", id="{note.json()['id']}")["body"])
"""

    def route(value, done):
        return command(script) if done < 2 else TEXT

    state.route = route
    identity = submit(client, "Allein", tools=True)
    with connection() as db:
        db.execute("UPDATE tasks SET watched=false WHERE id=%s", (identity,))
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], brief(identity))
    first, second = answers(state.requests[-1])
    assert "GEHEIM" not in first["output"] and "withheld" in first["calls"], first
    # The next one has no network, and its calls work.
    assert "GEHEIM-4711" in second["output"] and "network" in second, second


def test_a_script_gets_refusals_and_the_run_goes_on(chat):
    client, user, state = chat
    state.moves = [command("""
print(call("lumen_nope").get("error_code"))
print(call("lumen_computer_run", command="id")["error"][:40])
print(call("lumen_computer_status")["error"][:40])
print(subprocess.run(["lumen-tool", "lumen_notes_search", "[1]"], capture_output=True, text=True).returncode)
print(subprocess.run(["lumen-tool", "lumen_notes_search"], input=json.dumps({"query": "x"}),
                     capture_output=True, text=True).stdout.strip())
""")]
    identity = submit(client, "Falsch", tools=True)
    work()
    assert row(identity)["state"] == "completed", (row(identity)["error"], brief(identity))
    lines = output(state).split("\n")
    assert lines[0] == "unknown_tool", lines
    assert lines[1].startswith("Not executed") and lines[2].startswith("Not executed"), lines
    assert lines[3:5] == ["2", "[]"], lines
    assert len(receipts(identity, "lumen_computer_run")) == 1


def test_the_write_limit_of_a_run_holds_for_a_script(chat):
    client, user, state = chat
    state.moves = [command("""
for i in range(45):
    call("lumen_notification_send", kind="result", title=f"n{i}", body="x")
""")]
    identity = submit(client, "Viele", tools=True)
    earlier_writes(identity, 460)  # 500 writes of a run (`taskexec_engine::LIMITS`), from a script too
    work()
    assert row(identity)["state"] == "failed" and len(sent(identity)) == 40, (row(identity)["error"], brief(identity)[-2:])


def test_only_the_task_that_started_a_command_takes_its_calls(computer, tmp_path):
    here, mine, other = desk(), "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
    secret = tmp_path / "secret"
    secret.write_text('{"name":"stolen","arguments":{}}')
    # A link planted as a call names a file of the service's own reach; it is answered, never read.
    link = f"ln -s {secret} \"$LUMEN_CALLS/{'a' * 32}.call\"; "
    started = computer.run(here, link + "lumen-tool lumen_probe '{\"x\":1}'; echo \" $?\"", wait=20, task=mine)
    assert started["running"] and started["calls"] is True, started
    job = started["id"]
    foreign = computer.ask("call", here, id=job, task=other, take=True, wait=1)
    assert "call" not in foreign and foreign["online"] is False, foreign
    taken = computer.ask("call", here, id=job, task=mine, take=True, wait=5)
    assert taken["call"]["name"] == "lumen_probe" and taken["call"]["arguments"] == {"x": 1}, taken
    # Another command in the same folders cannot speak for this one.
    other_folder = computer.folder(here) / "jobs" / f"{job}.calls"
    spoken = computer.run(here, f"touch {other_folder}/{'b' * 32}.call || echo refused", task=other)
    assert "refused" in spoken["output"] and not (other_folder / f"{'b' * 32}.call").exists(), spoken
    ignored = computer.ask("call", here, id=job, task=other, request=taken["call"]["request"], result={"no": 1},
                           wait=0)
    assert ignored["running"], ignored
    done = computer.ask("call", here, id=job, task=mine, request=taken["call"]["request"], result={"ok": "ja"},
                        take=True, wait=10)
    assert done["running"] is False and done["output"].split() == ['{"ok":"ja"}', "0"], done
    assert "stolen" not in done["output"]
    # The folder of calls goes with the command.
    assert watch(lambda: not list(computer.folder(here).glob("jobs/*.calls")), 10)


def test_a_command_of_an_ended_run_is_told_that_no_answer_comes(computer):
    here, task = desk(), "33333333-3333-4333-8333-333333333333"
    started = computer.run(here, "lumen-tool lumen_probe; echo \"code $?\"", wait=20, task=task)
    # A run that goes on after its subtasks still takes the calls.
    computer.client.post("/over", json=dict(task=task, ended=False)).raise_for_status()
    assert computer.ask("status", here, id=started["id"], task=task, wait=1)["running"]
    computer.client.post("/over", json=dict(task=task, ended=True)).raise_for_status()
    done = computer.ask("status", here, id=started["id"], wait=20)
    assert done["running"] is False and "no answer comes" in done["output"] and "code 2" in done["output"], done


def mine(pid):
    """Whether the process descends from this test: a measurement counts nothing else of the machine."""
    while pid > 1:
        if pid == os.getpid():
            return True
        pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
    return False


@pytest.mark.skipif(not os.getenv("LUMEN_SCRIPT_MEASURE"), reason="a measurement, run by hand")
@pytest.mark.parametrize("way", ["script", "one step", "one per step"])
def test_measure(chat, way):
    client, user, state = chat
    notes(client, 200)
    with connection() as db:
        ids = [str(r["id"]) for r in db.execute(
            "SELECT id FROM documents WHERE data_owner=%s AND kind='note' ORDER BY title",
            (user["data_owner"],)).fetchall()]
    read = [("lumen_lumen_notes_read", {"id": i}) for i in ids]
    if way == "script":
        state.route = follow(command(SUM, wait=150))
    else:
        state.moves = {"one step": [read], "one per step": read}[way]
    peak, over = {}, threading.Event()

    def sample():
        while not over.wait(0.05):
            now = {}
            for entry in Path("/proc").iterdir():
                try:
                    words = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                    kind = ("engine" if words.split(" ")[0].endswith("opencode") else
                            "computer" if " code-runtime" in words or " computer-command" in words else
                            "script" if "lumen-tool" in words.split(" ")[0] or words.startswith("python3 - ") else
                            "worker" if "lumen-backend" in words.split(" ")[0] and " worker" in words else None)
                    if kind is None or not mine(int(entry.name)):
                        continue
                    pages = int((entry / "statm").read_text().split()[1])
                except (OSError, ValueError, IndexError):
                    continue
                now[kind] = now.get(kind, 0) + pages * os.sysconf("SC_PAGE_SIZE")
            for kind, size in now.items():
                peak[kind] = max(peak.get(kind, 0), size)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    identity = submit(client, f"Zaehle {way}", tools=True)
    # A worker of its own: a step per call takes longer than one drained queue may.
    worker = subprocess.Popen([str(native_worker.binary()), "worker"], env=native_worker.environment(None),
                              cwd=native_worker.ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    started = time.monotonic()
    try:
        watch(lambda: row(identity)["state"] in ENDED, 1500)
        took = time.monotonic() - started
    finally:
        worker.kill()
        worker.wait(timeout=5)
    over.set()
    sampler.join()
    calls = receipts(identity, "lumen_notes_read")
    # How long one call takes: from one read's receipt to the next one's, the first ten and the last ten.
    every = receipts(identity)
    gaps = [(b["created"] - a["created"]).total_seconds() * 1000 for a, b in zip(every, every[1:])
            if a["name"] == b["name"] == "lumen_notes_read"]
    print(f"\nMEASURE {way}: first_ten_ms={sum(gaps[:10]) / 10:.0f} last_ten_ms={sum(gaps[-10:]) / 10:.0f}")
    print(f"MEASURE {way}: state={row(identity)['state']} seconds={took:.1f} requests={len(state.requests)} "
          f"reads_done={sum(c['state'] == 'completed' for c in calls)} chars_to_model={sum(state.sizes)} "
          f"tokens~={sum(state.sizes) // 4} first_request={state.sizes[0]} last_request={state.sizes[-1]} "
          f"peak_MiB={ {k: round(v / 2**20) for k, v in sorted(peak.items())} }")
