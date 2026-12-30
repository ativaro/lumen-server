"""A server whose images come without OpenCode: a run waits while Lumen fetches the program and goes on by itself; a Code
conversation and the connection check say that they wait. With the real engine (`LUMEN_OPENCODE_BIN`, or the image's
`/usr/local/bin/opencode`), served by a local stand-in for its authors."""
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

import native_worker
import service_keys
from code_runtime_native import runtime
from database import connection
from provider_wait_stand_in import TEXT, provider
from test_auth import account
from test_code_external_execution import AGENTS
from test_compose_pdf_jobs import create, ready as ready  # noqa: F401
from test_desktop_app_tasks import environment as environment  # noqa: F401
from test_own_computer import free_port
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_provider_wait import ASKED, FILE, WRITTEN, writes
from test_taskexec import submit

ROOT = Path(__file__).resolve().parents[1]
ENGINE = os.getenv("LUMEN_OPENCODE_BIN") or "/usr/local/bin/opencode"
PIN = json.loads((ROOT / "deploy/engine/upstream.json").read_text())
NAME = "opencode-linux-x64-baseline.tar.gz"
WAITS = "OpenCode ist noch nicht heruntergeladen. Lumen versucht es weiter; bitte später noch einmal versuchen."


def digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file() or digest(ENGINE) != PIN["release"]["binary_sha256"],
                                reason="needs the pinned engine of the image")


@pytest.fixture
def server(monkeypatch, tmp_path):
    """A server without the program in its image; where the fetched one belongs."""
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", str(tmp_path / "not-in-the-image"))
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN_FILE", str(tmp_path / "runtime" / "token"))
    monkeypatch.setenv("LUMEN_ENGINE_SKILLS", str(ROOT / "server/skills"))
    return tmp_path / "runtime" / "engine" / PIN["version"] / "opencode"


def place(program):
    program.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(ENGINE, program.with_name("laid"))
    os.replace(program.with_name("laid"), program)


@pytest.fixture(scope="module")
def archive(tmp_path_factory):
    path = tmp_path_factory.mktemp("release") / NAME
    with tarfile.open(path, "w:gz", compresslevel=1) as bundle:
        bundle.add(ENGINE, arcname="opencode")
    return path


@pytest.fixture
def authors(monkeypatch, archive):
    """The program's authors: half of the archive at once, the rest when the test says so."""
    state = SimpleNamespace(rest=threading.Event(), asked=0)
    data = archive.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            state.asked += 1
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data[:len(data) // 2])
            self.wfile.flush()
            state.rest.wait(50)
            self.wfile.write(data[len(data) // 2:])

    web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    monkeypatch.setenv("LUMEN_TEST_OPENCODE", json.dumps({
        "version": PIN["version"], "url": f"http://127.0.0.1:{web.server_port}/{NAME}",
        "release": {**PIN["release"], "archive_bytes": len(data), "archive_sha256": digest(archive)}}))
    try:
        yield state
    finally:
        state.rest.set()
        web.shutdown()


@pytest.fixture
def model(monkeypatch):
    with provider() as state:
        monkeypatch.setenv("LUMEN_PROVIDER_ORIGINS", state.origin)
        yield state


def person(model):
    client, user = account()
    config = dict(provider="warte", api_key="synthetic-only-key", base_url=f"{model.origin}/v1", model="warte/warte")
    service_keys.store_provider(user["id"], config)
    return client, user, config


def row(identity):
    with connection() as db:
        return db.execute("SELECT t.*,o.queued FROM tasks t JOIN outbox o ON o.task_id=t.id WHERE t.id=%s",
                          (identity,)).fetchone()


def until(check, seconds=60):
    deadline = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < deadline, "did not happen"
        time.sleep(0.1)
    return found


def test_a_run_waits_while_lumen_fetches_the_program_and_then_runs_to_its_end(
        server, authors, model, isolated_database, rust_server, tmp_path):
    client, user, config = person(model)
    engine = lambda: client.get("/api/health").json().get("engine")  # noqa: E731
    percent = until(lambda: (engine() or {}).get("percent"))
    assert 0 < percent < 100 and not server.exists()
    held = submit(client, "Warte auf OpenCode", tools=False)
    # A speech run of the same conversation needs no OpenCode: the one that waits stands in nobody's way.
    speech = submit(client, "Lies vor", tools=False)
    with connection() as db:
        db.execute("UPDATE tasks SET kind='speech',conversation_id=(SELECT conversation_id FROM tasks WHERE id=%s)"
                   " WHERE id=%s", (held, speech))
    assert native_worker.step("outbox")["dispatched"] == 1
    waiting = row(held)
    assert (waiting["state"], waiting["queued"], waiting["error"] or "") == ("queued", False, ""), waiting
    assert waiting["engine_trace"] is None or not {"waited", "start"} & set(waiting["engine_trace"])
    assert row(speech)["queued"]
    client.post(f"/api/tasks/{speech}/cancel")
    # The connection check cannot wait in a queue: it says what is going on.
    check = dict(config, clear_key=False)
    answer = client.post("/api/provider/setup", json=check)
    assert (answer.status_code, answer.json()["detail"]) == (503, WAITS), answer.text
    # A task with a chosen model is taken although the engine's own list cannot be asked yet.
    other, somebody = account()
    service_keys.store_provider(somebody["id"], dict(provider="openai", api_key="synthetic-only-key",
                                                     model="openai/gpt-5.4"))
    chosen = submit(other, "Mit gewähltem Modell", tools=False, model="openai/gpt-5.4")
    other.post(f"/api/tasks/{chosen}/cancel")

    authors.rest.set()
    until(lambda: engine() is None, 120)
    assert digest(server) == PIN["release"]["binary_sha256"] and os.access(server, os.X_OK)
    assert [entry.name for entry in server.parent.iterdir()] == ["opencode"] and authors.asked == 1
    native_worker.step("outbox")
    native_worker.drain("default")
    done = row(held)
    assert (done["state"], done["result"]) == ("completed", "Titel"), (done["state"], done["error"])
    answer = client.post("/api/provider/setup", json=check)
    assert answer.status_code == 200, answer.text
    # It starts from its new place behind the engine's own boundary.
    profile = tmp_path / "profile"
    profile.mkdir()
    spec = {"root": str(profile), "binary": str(server), "argv": [str(server), "--version"], "scope": {"network": True}}
    started = subprocess.run([str(native_worker.binary()), "isolate", json.dumps(spec)], capture_output=True, text=True,
                             timeout=60, env={"HOME": str(profile), "TMPDIR": str(profile), "PATH": "/usr/bin:/bin"})
    assert started.returncode == 0 and PIN["version"] in started.stdout, started.stderr


def test_a_run_already_handed_out_is_given_back_without_a_start_counted(server, model, isolated_database, rust_server):
    place(server)
    client, _, _ = person(model)
    identity = submit(client, "Schon in der Schlange", tools=False)
    assert native_worker.step("outbox")["dispatched"] == 1
    server.unlink()
    native_worker.drain("default")
    given_back = row(identity)
    assert (given_back["state"], given_back["queued"], given_back["generation"]) == ("queued", False, 1), given_back
    assert given_back["engine_trace"] is None or "start" not in given_back["engine_trace"]
    assert native_worker.step("outbox")["dispatched"] == 0
    place(server)
    assert native_worker.step("outbox")["dispatched"] == 1
    native_worker.drain("default")
    done = row(identity)
    assert (done["state"], done["result"]) == ("completed", "Titel"), (done["state"], done["error"])


@pytest.fixture
def projects(server, monkeypatch, tmp_path):
    """The Code runtime of such a server: the real engine behind its real boundary, once the program is there."""
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", "synthetic-runtime-token-" * 2)
    token = server.parents[2] / "token"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text("not for the engine")
    # What the image of the Code runtime has at /runner.
    runner = tmp_path / "runner"
    (runner / "plugins/continuity").mkdir(parents=True)
    shutil.copy(ROOT / "rust/shared/engine/src/lumen-continuity-v2.mjs", runner / "plugins/continuity/index.mjs")
    shutil.copy(ROOT / "rust/shared/engine/src/lumen-continuity.mjs", runner / "plugins")
    (runner / "skills").symlink_to(ROOT / "server/skills")
    computer = free_port()
    monkeypatch.setenv("LUMEN_COMPUTER_URL", f"http://127.0.0.1:{computer}")
    env = {name: os.environ[name] for name in ("LUMEN_OPENCODE_BIN", "LUMEN_CODE_RUNTIME_TOKEN_FILE")}
    env |= {"LUMEN_CODE_RUNNER": str(runner), "LUMEN_COMPUTER_PORT": str(computer), "LUMEN_CODE_AGENT_DIR": str(AGENTS)}
    with runtime(tmp_path / "code-projects", env=env) as value:
        monkeypatch.setenv("LUMEN_CODE_RUNTIME_URL", str(value.client.base_url).rstrip("/"))
        # The runtime taken away and started again where it was.
        value.again = lambda: runtime(value.root, port=value.client.base_url.port, env=env)
        yield value


def test_a_code_conversation_is_there_at_once_and_opens_once_the_program_is(server, projects):
    base = f"/projects/{uuid4()}/{uuid4()}"
    assert projects.client.post(base + "/create").status_code == 200
    configuration = {"permission": {"*": "allow"}, "model": "warte/warte", "enabled_providers": ["warte"],
                     "provider": {"warte": {"npm": "@ai-sdk/openai-compatible", "models": {"warte": {"name": "warte"}},
                                            "options": {"baseURL": "http://127.0.0.1:9/v1", "apiKey": "synthetic"}}},
                     "agent": {"lumen-code": {"mode": "primary", "description": "Lumen Code"}}}
    assert projects.client.post(base + "/open", json={"configuration": configuration, "passive": True}).status_code == 200
    made = projects.client.post(base + "/engine/session", json={"title": "Wartet"})
    assert made.status_code == 200, made.text
    session = made.json()["id"]
    assert [row["id"] for row in projects.client.get(base + "/engine/session").json()] == [session]
    assert projects.client.get(f"{base}/engine/session/{session}").json()["title"] == "Wartet"
    opening = {"configuration": configuration, "session_id": session}
    answer = projects.client.post(base + "/open", json=opening)
    assert (answer.status_code, answer.json()["detail"]) == (503, WAITS), answer.text
    place(server)
    for _ in range(2):
        answer = projects.client.post(base + "/open", json=opening)
        assert answer.status_code == 200, answer.text
    # The engine made it under the name she has had, and it is still the one in her list.
    assert [row["id"] for row in projects.client.get(base + "/engine/session").json()] == [session]


def test_a_code_message_waits_in_the_queue_while_lumen_loads_the_program(
        server, projects, model, isolated_database, rust_server):
    """Also the first one of a new conversation: taken at once, kept over a restart, stopped like any run, started by
    itself."""
    client, user, _ = person(model)
    entry = client.post("/api/code-library", json={"kind": "code", "title": "Warten"}).json()
    base = f"/api/code-library/{entry['id']}/runtime"
    assert client.post(base + "/create", json={"entry_revision": 1}).status_code == 200
    model.script = writes
    # Choosing how to work needs no engine either.
    answer = client.post(base + "/mode", json={"mode": "plan"})
    assert answer.status_code == 200, answer.text
    assert client.get(base + "/status").json()["mode"] == "plan"
    assert client.post(base + "/open", json={"mode": "build"}).status_code == 200  # only reads; plan mode stays
    assert client.get(base + "/status").json()["mode"] == "plan"
    assert client.post(base + "/mode", json={"mode": "build"}).status_code == 200

    def conversation(title):
        made = client.post(base + "/engine/session", json={"title": title})
        assert made.status_code == 200, made.text
        return made.json()["id"]

    def send(session):
        answer = client.post(base + "/turns", json={"entry_revision": 1, "prompt": ASKED, "mode": "build",
                                                    "session_id": session, "idempotency_key": str(uuid4())})
        assert answer.status_code == 200, answer.text
        assert answer.json()["state"] == "queued", answer.text
        return answer.json()["id"]

    def waits(identity):
        assert native_worker.step("outbox")["dispatched"] == 0
        held = row(identity)
        assert (held["state"], held["queued"], held["error"] or "", held["generation"]) == ("queued", False, "", 1), held
        assert not held["engine_trace"] or "start" not in held["engine_trace"], held["engine_trace"]

    given_up = conversation("Aufgegeben")
    stopped = send(given_up)
    waits(stopped)
    answer = client.post(base + "/turns/stop", json={"session_id": given_up})
    assert (answer.status_code, answer.json()) == (200, {"cancelled": 1}), answer.text

    session = conversation("Erste Nachricht")
    first = send(session)
    waits(first)
    assert session in [s["id"] for s in client.get(base + "/engine/session").json()]
    assert client.get(f"{base}/engine/session/{session}/message").json() == []
    # A restart of the runtime keeps the conversation; the message waits in the queue every run waits in.
    projects.process.terminate()
    projects.process.wait(timeout=15)
    with projects.again():
        assert session in [s["id"] for s in client.get(base + "/engine/session").json()]
        waits(first)
        place(server)
        assert native_worker.step("outbox")["dispatched"] == 1
        native_worker.drain("default")
        done = row(first)
        assert (done["state"], done["result"]) == ("completed", TEXT), (done["state"], done["error"], model.seen)
        assert row(stopped)["state"] == "cancelled"
        working = projects.project(user["id"], entry["id"]).working
        assert (working / FILE).read_text() == WRITTEN
        # The next message goes on in the same conversation, and only the ones that run are in it.
        second = send(session)
        assert native_worker.step("outbox")["dispatched"] == 1
        native_worker.drain("default")
        done = row(second)
        assert (done["state"], done["result"]) == ("completed", TEXT), (done["state"], done["error"], model.seen)
        said = client.get(f"{base}/engine/session/{session}/message").json()
        # The first turn wrote the file in a step of its own, so it has two answers.
        assert [message["info"]["role"] for message in said] == ["user", "assistant", "assistant", "user", "assistant"], said
        assert client.get(f"{base}/engine/session/{given_up}/message").json() == []


def test_the_boundary_gives_the_engine_the_one_file_and_not_the_key_beside_it(tmp_path):
    token = tmp_path / "token"
    token.write_text("not for the engine")
    program = tmp_path / "engine" / "opencode"
    program.parent.mkdir()
    shutil.copy("/bin/cat", program)
    profile = tmp_path / "profile"
    profile.mkdir()
    spec = {"root": str(profile), "binary": str(program), "argv": ["opencode", str(token)], "scope": {"network": True}}
    read = subprocess.run([str(native_worker.binary()), "isolate", json.dumps(spec)], capture_output=True, text=True,
                          timeout=30)
    assert read.returncode != 0 and "Permission denied" in read.stderr and "not for" not in read.stdout, read


def test_the_update_service_learns_why_a_fetch_failed(server, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_TEST_OPENCODE", json.dumps({
        "version": PIN["version"], "url": f"http://127.0.0.1:9/{NAME}", "release": PIN["release"]}))
    fetch = lambda: subprocess.run([str(native_worker.binary()), "engine-fetch"], capture_output=True, text=True,  # noqa: E731
                                   timeout=60, check=True, env=dict(os.environ)).stdout
    assert fetch() == "network\n" and not server.exists()
    place(server)
    assert fetch() == ""
    # An image that carries the program needs nothing.
    server.unlink()
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", ENGINE)
    assert fetch() == "" and not server.exists()


@pytest.fixture
def wrong_file(server, monkeypatch):
    """The authors cannot be reached, and another file than the pinned one was laid there by hand."""
    monkeypatch.setenv("LUMEN_TEST_OPENCODE", json.dumps({
        "version": PIN["version"], "url": f"http://127.0.0.1:9/{NAME}", "release": PIN["release"]}))
    laid = server.parent.parent / NAME
    laid.parent.mkdir(parents=True)
    laid.write_bytes(b"another file")


def test_the_pages_name_the_version_a_hand_laid_file_needs(wrong_file, rust_server):
    client, _ = account()

    def said():
        engine = client.get("/api/health").json().get("engine") or {}
        return "cause" in engine and engine

    assert until(said) == {"cause": "file", "version": PIN["version"]}


def test_a_pdf_translation_waits_like_every_run_and_then_runs(server, ready, monkeypatch):
    service_keys.store_provider(ready["user"]["id"], dict(provider="openai", api_key="synthetic-only-key",
                                                          model="openai/gpt-5.4"))

    def translate(task, context, check):
        check()
        segments = json.loads(task["prompt"].split("<source_data>\n", 1)[1].split("\n</source_data>")[0])
        return json.dumps({"segments": [dict(id=s["id"], parts=["Grüezi"] * len(s["parts"])) for s in segments]})

    monkeypatch.setattr(native_worker, "respond", translate)
    identity = create(ready)["id"]
    assert native_worker.step("outbox")["dispatched"] == 0
    waiting = row(identity)
    assert (waiting["state"], waiting["error"] or "") == ("queued", ""), waiting
    server.parent.mkdir(parents=True, exist_ok=True)
    server.write_text("a stand-in: the run only asks whether it is there")
    assert native_worker.step("outbox")["dispatched"] == 1
    native_worker.execute(identity)
    done = row(identity)
    assert done["state"] == "completed", (done["state"], done["error"])


def test_the_audio_settings_open_while_the_program_is_missing(server, isolated_database, rust_server):
    client, user = account()
    service_keys.store_provider(user["id"], dict(provider="openai", api_key="synthetic-only-key",
                                                 model="openai/gpt-5.4"))
    answer = client.get("/api/media/processing")
    assert answer.status_code == 200, answer.text
    assert (answer.json()["models"], answer.json()["generation"]["model"]) == ([], "openai/gpt-5.4")


@pytest.mark.skipif(not shutil.which("unshare") or subprocess.run(["unshare", "-Urm", "true"],
                    capture_output=True).returncode != 0, reason="needs user namespaces")
def test_a_data_folder_that_runs_no_program_is_said_instead_of_taken_for_fetched(server, monkeypatch, tmp_path):
    program = "#!/bin/sh\necho stand-in\n"
    monkeypatch.setenv("LUMEN_TEST_OPENCODE", json.dumps({
        "version": "1.2.3", "url": "http://127.0.0.1:9/a", "release": {
            "archive_bytes": 1, "archive_sha256": "0" * 64, "binary_bytes": len(program),
            "binary_sha256": hashlib.sha256(program.encode()).hexdigest()}}))
    volume = tmp_path / "volume"
    volume.mkdir()
    # A right program on a volume mounted `noexec`: it is there, and it can never be started.
    script = ('mount -t tmpfs -o noexec none "$1" && mkdir -p "$1/runtime/engine/1.2.3" && '
              'printf "%s" "$3" > "$1/runtime/engine/1.2.3/opencode" && '
              'LUMEN_CODE_RUNTIME_TOKEN_FILE="$1/runtime/token" "$2" engine-fetch')
    said = subprocess.run(["unshare", "-Urm", "sh", "-c", script, "sh", str(volume), str(native_worker.binary()),
                           program], capture_output=True, text=True, timeout=60, check=True)
    assert said.stdout == "folder\n", said
