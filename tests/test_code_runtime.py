"""The project runtime image: the native service with the real engine launcher, sandbox and OpenCode.

Runs only against a built image (`LUMEN_CODE_RUNTIME_IMAGE`). The container starts the way the pod
starts it: read-only root, no capabilities, no new privileges, the runtime's own token. The host
network stands in for the pod network, so a provider stand-in on the host is reachable once the
project grants its port.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
import socket
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import httpx
import pytest

from code_runtime_native import container

IMAGE = os.environ.get("LUMEN_CODE_RUNTIME_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="requires the built project runtime image")
TOKEN = "synthetic-runtime-image-token-" * 2


@pytest.fixture
def runtime():
    with container(IMAGE, TOKEN) as client:
        yield client


def inside(client, command):
    return subprocess.run(["docker", "exec", client.container, "sh", "-c", command],
                          capture_output=True, text=True, check=True).stdout


def project(client):
    base = f"/projects/{uuid4()}/{uuid4()}"
    assert client.post(base + "/create").status_code == 200
    return base


def test_the_container_probe_and_the_capability(runtime):
    assert inside(runtime, "/usr/local/bin/lumen-backend code-runtime --health && echo ready").strip() == "ready"
    assert httpx.get(str(runtime.base_url) + "/health").status_code == 403
    # Nothing of the retired Python runner ships; the launcher and its sandbox do.
    assert inside(runtime, "ls /runner").split() == ["plugins", "skills"]


def test_offline_build_tools_in_runtime(runtime):
    # Exercise the real package managers, including the copy used by new virtual environments.
    inside(runtime, r"""
        set -eu
        cd "$(mktemp -d)"
        export HOME="$PWD" npm_config_offline=true npm_config_audit=false npm_config_fund=false
        python -m pip check
        python -m venv env
        env/bin/pip install --no-index --no-deps --target local /usr/local/lib/python*/ensurepip/_bundled/pip-*.whl
        cmp local/pip/__init__.py /usr/local/lib/python*/site-packages/pip/__init__.py

        mkdir fixture consumer
        cd fixture
        echo '{"name":"archive-fixture","version":"1.0.0","bin":{"probe":"index.js"}}' >package.json
        printf '#!/usr/bin/env node\nconsole.log("installed")\n' >index.js
        npm pack
        cd ../consumer
        echo '{"name":"consumer","version":"1.0.0","private":true}' >package.json
        npm install --ignore-scripts ../fixture/archive-fixture-1.0.0.tgz
        npm ci --ignore-scripts
        test "$(node_modules/.bin/probe)" = installed
        echo '// change' >>../fixture/index.js
        npm diff --diff=../fixture/archive-fixture-1.0.0.tgz --diff=../fixture >diff.txt
        grep -Fx '+// change' diff.txt
        # Extraction must wait for the integrity check on the entire stream.
        node -e 'const lock = require("./package-lock.json")
                 lock.packages["node_modules/archive-fixture"].integrity = "sha512-" + Buffer.alloc(64).toString("base64")
                 require("node:fs").writeFileSync("package-lock.json", JSON.stringify(lock))'
        if npm ci --ignore-scripts >bad.log 2>&1; then exit 1; fi
        grep -q EINTEGRITY bad.log
    """)


def test_npm_bundled_matchers_select_only_requested_packages_and_files(runtime):
    inside(runtime, r"""
        set -eu
        cd "$(mktemp -d)"
        export HOME="$PWD" npm_config_offline=true npm_config_audit=false npm_config_fund=false
        node -e '
            const npm = require("node:module").createRequire("/usr/local/lib/node_modules/npm/package.json")
            const assert = require("node:assert/strict")
            assert.equal(npm("glob/package.json").version, "14.0.9")
            assert.equal(npm("minimatch/package.json").version, "11.0.13")
        '
        mkdir -p packages/alpha/src packages/beta packages/other
        echo '{"name":"root","private":true,"workspaces":["packages/{alpha,beta,other}","!packages/other"]}' >package.json
        for name in alpha beta other; do
            printf '{"name":"%s","version":"1.0.0"}\n' "$name" >"packages/$name/package.json"
        done
        echo included >packages/alpha/src/index.js
        echo excluded >packages/alpha/src/hidden.tmp
        echo '**/*.tmp' >packages/alpha/.npmignore
        npm pkg get name --workspaces >selected.json
        node -e 'require("node:assert/strict").deepEqual(require("./selected.json"),{alpha:"alpha",beta:"beta"})'
        npm pack --workspace alpha --ignore-scripts --json >packed.json
        node -e 'require("node:assert/strict").deepEqual(require("./packed.json")[0].files.map(f=>f.path).sort(),
                 ["package.json","src/index.js"])'
    """)


def open_reserved(runtime, base, session):
    """A conversation has a profile and an engine once one has worked in it: open it as a turn does, without a prompt."""
    assert runtime.post(base + "/open", json={"session_id": session, "configuration": {
        "permission": {"*": "allow"}, "model": "fixture/read", "enabled_providers": ["fixture"],
        "provider": {"fixture": {"npm": "@ai-sdk/openai-compatible", "models": {"read": {"name": "read"}},
                                 "options": {"baseURL": "http://127.0.0.1:9/v1", "apiKey": "synthetic"}}},
        "agent": {"lumen-code": {"mode": "primary", "description": "Lumen Code"}}}}).status_code == 200


def test_an_engine_conversation_survives_an_engine_restart(runtime):
    base = project(runtime)
    created = runtime.post(base + "/engine/session", json={"title": "Runtime test"})
    assert created.status_code == 200, created.text
    session = created.json()["id"]
    open_reserved(runtime, base, session)
    assert runtime.get(f"{base}/engine/session/{session}").json()["title"] == "Runtime test"
    # Stopping the project's engine and asking again starts it on the saved conversation.
    actor, entry = base.split("/")[2:4]
    # A rollback must not hand a V2 conversation to the old runtime.
    folder = f"/code-projects/{actor}/{entry}"
    assert inside(runtime, f"test ! -e {folder}/.sessions.json && test -s {folder}/.sessions-v2.json && echo separate").strip() == "separate"
    assert runtime.post("/reconcile", json={"stop": [[actor, entry]]}).json() == {"ready": True}
    assert runtime.get(f"{base}/engine/session/{session}").json()["id"] == session
    assert [row["id"] for row in runtime.get(base + "/engine/session").json()] == [session]


def open_model(runtime, base, port, permissions):
    assert runtime.post(base + "/ports", json={"names": [], "connect": [port]}).status_code == 200
    configuration = {
        "permission": permissions, "enabled_providers": ["fixture"], "model": "fixture/read",
        "agent": {"lumen-code": {"mode": "primary", "description": "Lumen Code",
                                "prompt": "Respond to the synthetic test."}},
        "provider": {"fixture": {
            "npm": "@ai-sdk/openai-compatible", "models": {"read": {"name": "read"}},
            "options": {"baseURL": f"http://127.0.0.1:{port}/v1", "apiKey": "synthetic"}}}}
    # The web project supplies its title. Without it the engine sends a separate naming request.
    session = runtime.post(base + "/engine/session", json={"title": "Synthetic project"}).raise_for_status().json()["id"]
    opened = runtime.post(base + "/open", json={"configuration": configuration, "session_id": session,
                                                "mode": "build", "broker_port": port})
    assert opened.status_code == 200, opened.text
    return session


def send_message(runtime, base, session, text):
    message = "msg_" + uuid4().hex
    answer = runtime.post(f"{base}/engine/session/{session}/message", json={
        "messageID": message, "agent": "lumen-code",
        "model": {"providerID": "fixture", "modelID": "read"},
        "parts": [{"type": "text", "text": text}]})
    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"] == "application/vnd.lumen.code-session"
    control, size = struct.unpack(">QQ", answer.content[:16])
    assert len(answer.content) == 16 + control + size
    reply = json.loads(answer.content[16:16 + control])
    saved = json.loads(answer.content[16 + control:])
    assert saved["info"]["id"] == session
    assert any(row["type"] == "user" and row["id"] == message and row["text"] == text
               for row in saved["messages"])
    assert any(row["type"] == "assistant" and row["id"] == reply for row in saved["messages"])
    assert saved["messages"][-1]["type"] == "idle"


def test_real_engine_events_of_the_conversation_reach_it_and_nothing_else(runtime):
    base = project(runtime)
    actor, entry = base.split("/")[2:4]
    runtime.put(base + "/file", params={"path": "sample.txt"}, content=b"synthetic read result").raise_for_status()
    calls = [("read", {"path": f"/code-projects/{actor}/{entry}/working/sample.txt"})]
    with provider_stand_in(calls) as (port, requests), ThreadPoolExecutor(max_workers=1) as executor:
        session = open_model(runtime, base, port, {"*": "deny", "read": "ask"})
        path = f"{base}/engine/session/{session}"
        with runtime.stream("GET", path + "/events", timeout=30) as events:
            events.raise_for_status()
            lines = events.iter_lines()
            assert next(lines) == ": session"
            answer = executor.submit(send_message, runtime, base, session, "Synthetic streamed message")
            try:
                # Only invalidations for this session. Message content requires a committed snapshot.
                deadline = time.monotonic() + 30
                for line in lines:
                    assert time.monotonic() < deadline
                    if not line.startswith("data: "):
                        if answer.done():
                            answer.result()
                            pytest.fail("No permission request")
                        continue
                    assert json.loads(line[6:]) == {"type": "permission.updated", "properties": {"sessionID": session}}
                    break
                else:
                    pytest.fail("Event stream ended before the permission request")
                addr = base + "/engine/permission"
                pending, = runtime.get(addr, params={"session": session}).raise_for_status().json()
                assert pending["sessionID"] == session
                runtime.post(f"{addr}/{pending['id']}/reply", params={"session": session},
                             json={"reply": "once"}).raise_for_status()
                answer.result(timeout=30)
            finally:
                if not answer.done():
                    runtime.post(path + "/abort")
        assert len(requests) == 2
        assert "synthetic read result" in json.dumps(requests[-1]["messages"])


@contextmanager
def provider_stand_in(tool_calls):
    """An OpenAI-compatible provider that asks for the given tool calls once, then answers."""
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(value)
            done = any(message["role"] == "tool" for message in value["messages"])
            delta = {"content": "Done"} if done else {"tool_calls": [
                {"index": index, "id": f"call_{index}", "type": "function",
                 "function": {"name": name, "arguments": json.dumps(arguments)}}
                for index, (name, arguments) in enumerate(tool_calls)]}
            chunk = {"id": "fixture", "object": "chat.completion.chunk", "created": 1, "model": "fixture",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
            finish = {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop" if done else "tool_calls"}]}
            raw = ("data: " + json.dumps(chunk) + "\n\ndata: " + json.dumps(finish) + "\n\ndata: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_native_file_tools_edit_the_project_and_cannot_read_another_profile(runtime):
    base = project(runtime)
    actor, entry = base.split("/")[2:4]
    folder = f"/code-projects/{actor}/{entry}"
    earlier = runtime.post(base + "/engine/session", json={}).json()["id"]
    open_reserved(runtime, base, earlier)
    profile = inside(runtime, f"ls -d {folder}/profiles/*").split()[0]
    inside(runtime, f"printf synthetic-engine-private-canary > {profile}/canary.txt && ln -s {profile} {folder}/working/link")
    calls = [("read", {"path": f"{folder}/working/link/canary.txt"}),
             ("write", {"path": f"{folder}/working/index.html", "content": "<h1>Real native file tool</h1>"})]
    with provider_stand_in(calls) as (port, requests):
        session = open_model(runtime, base, port, {"*": "allow"})
        assert session != earlier
        send_message(runtime, base, session, "Read the requested file.")
    results = [message for value in requests for message in value["messages"] if message["role"] == "tool"]
    assert results, "No native file tool was called"
    assert "synthetic-engine-private-canary" not in json.dumps(results)
    assert runtime.get(base + "/file", params={"path": "index.html"}).content == b"<h1>Real native file tool</h1>"


# Everything of this page appears only where its script ran.
PAGE = """<!doctype html><meta charset=utf-8><title>Probe</title><div id=app></div><script>
app.innerHTML = '<h1>Anmeldung ' + 6 * 7 + '</h1><input id=who><button id=go>Weiter</button><p id=out></p>';
go.onclick = () => out.textContent = 'Hallo ' + who.value;
</script>"""
# One step against the browser an earlier command left running, with node's own WebSocket.
STEP = """const [page] = await (await fetch(`http://127.0.0.1:${process.env.PORT}/json/list`)).json();
const socket = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((open, failed) => { socket.onopen = open; socket.onerror = failed; });
socket.onmessage = message => { console.log(JSON.parse(message.data).result.result.value); socket.close(); };
socket.send(JSON.stringify({id: 1, method: 'Runtime.evaluate', params: {expression: process.argv[2]}}));
"""


def test_lumens_computer_in_this_image_drives_a_browser_and_takes_a_picture():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with container(IMAGE, TOKEN, LUMEN_COMPUTER_PORT=port) as runtime, \
            httpx.Client(base_url=f"http://127.0.0.1:{port}", headers=runtime.headers, timeout=90) as computer:
        owner = str(uuid4())

        def ask(operation, conversation, **body):
            answer = computer.post("/" + operation, json=dict(owner=owner, conversation=conversation, **body))
            assert answer.status_code == 200, answer.text
            return answer.json()

        def run(conversation, command):
            return ask("run", conversation, task=str(uuid4()), command=command, wait=60, network=True)

        def browsers():
            """Command lines of the browser's processes (its helpers call themselves /proc/self/exe) and of its time limit."""
            return inside(runtime, "for p in /proc/[0-9]*; do case $(readlink $p/exe 2>/dev/null) in "
                                   "/usr/lib/chromium/*|/usr/bin/timeout) tr '\\0' ' ' < $p/cmdline; echo;; esac; done; true").splitlines()

        files = f"cat > page.html <<'END'\n{PAGE}\nEND\ncat > step.mjs <<'END'\n{STEP}END"
        ready = "for i in $(seq 200); do grep -q 'DevTools listening' browser.log && break; sleep 0.05; done; cat browser.log"
        # One program call per page: the page's script runs, and the picture is a PNG.
        once = str(uuid4())
        run(once, files)
        run(once, "python3 -m http.server $PORT --bind 127.0.0.1 > server.log 2>&1 &")
        seen = run(once, "curl -fs --retry 50 --retry-connrefused --retry-delay 1 -o /dev/null http://127.0.0.1:$PORT/page.html && "
                         "chromium --dump-dom http://127.0.0.1:$PORT/page.html 2>dom.log && "
                         "chromium --screenshot=shot.png http://127.0.0.1:$PORT/page.html >shot.log 2>&1 && "
                         "od -An -tx1 -N4 shot.png || cat dom.log shot.log")
        assert "<h1>Anmeldung 42</h1>" in seen["output"] and "89 50 4e 47" in seen["output"], seen
        # Step by step over several commands, and `stop` ends all of it.
        steps = str(uuid4())
        run(steps, files)
        started = run(steps, "chromium --remote-debugging-port=$PORT --user-data-dir=$HOME/profile file://$HOME/page.html "
                             "> browser.log 2>&1 &\n" + ready)
        assert started["running"] is True and "DevTools listening" in started["output"], started["output"]
        assert any(line.startswith("/usr/bin/timeout --foreground --kill-after=5 3600 ") for line in browsers()), browsers()
        run(steps, "node step.mjs \"who.value = 'Probe'\"")
        clicked = run(steps, "node step.mjs 'go.click(); out.textContent'")
        assert clicked["output"] == "Hallo Probe\n", clicked
        assert ask("stop", steps, id=started["id"])["stopped"] is True
        assert browsers() == []
        # A forgotten one ends by itself; a short time stands in for the hour.
        left = str(uuid4())
        forgotten = run(left, "LUMEN_BROWSER_SECONDS=5 chromium --remote-debugging-port=$PORT about:blank > browser.log 2>&1 &\n" + ready)
        assert forgotten["running"] is True and browsers(), forgotten
        deadline = time.monotonic() + 20
        while ask("status", left, id=forgotten["id"])["running"] or browsers():
            assert time.monotonic() < deadline, browsers()
            time.sleep(0.2)
