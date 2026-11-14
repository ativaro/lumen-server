"""The project runtime image: the native service with the real engine launcher, sandbox and OpenCode.

Runs only against a built image (`LUMEN_CODE_RUNTIME_IMAGE`). The container starts the way the pod
starts it: read-only root, no capabilities, no new privileges, the runtime's own token. The host
network stands in for the pod network, so a provider stand-in on the host is reachable once the
project grants its port.
"""
from contextlib import contextmanager
import json
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import httpx
import pytest

IMAGE = os.environ.get("LUMEN_CODE_RUNTIME_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="requires the built project runtime image")
TOKEN = "synthetic-runtime-image-token-" * 2


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def runtime():
    port, name = free_port(), "lumen-runtime-test-" + uuid4().hex[:12]
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "host", "--read-only",
                    "--tmpfs", "/tmp:rw,exec,mode=1777,size=512m",
                    "--tmpfs", "/code-projects:rw,exec,uid=10001,gid=10001,mode=0700,size=1g",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "-e", "LUMEN_CODE_RUNTIME_TOKEN=" + TOKEN, "-e", f"LUMEN_CODE_RUNTIME_PORT={port}", IMAGE],
                   check=True, capture_output=True)
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer " + TOKEN}, timeout=60)
    client.container = name
    deadline = time.monotonic() + 30
    try:
        while True:
            try:
                if client.get("/health").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert time.monotonic() < deadline, subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr
            time.sleep(0.2)
        yield client
    finally:
        client.close()
        subprocess.run(["docker", "stop", "-t", "15", name], capture_output=True)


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
    assert inside(runtime, "ls /runner").split() == ["code_engine.py", "plugins", "sandbox.py", "skills"]
    assert inside(runtime, "readlink /usr/local/bin/lumen-code-shell").strip() == "lumen-backend"


def test_an_engine_conversation_survives_an_engine_restart(runtime):
    base = project(runtime)
    assert runtime.post(base + "/open", json={"configuration": {"permission": {"*": "allow"}}}).status_code == 200
    created = runtime.post(base + "/engine/session", json={"title": "Runtime test"})
    assert created.status_code == 200, created.text
    session = created.json()["id"]
    assert runtime.get(f"{base}/engine/session/{session}").json()["title"] == "Runtime test"
    # Stopping the project's engine and asking again starts it on the saved conversation.
    actor, entry = base.split("/")[2:4]
    assert runtime.post("/reconcile", json={"stop": [[actor, entry]]}).json() == {"ready": True}
    assert runtime.get(f"{base}/engine/session/{session}").json()["id"] == session
    assert [row["id"] for row in runtime.get(base + "/engine/session").json()] == [session]


def test_real_engine_events_of_the_conversation_reach_it_and_nothing_else(runtime):
    base = project(runtime)
    assert runtime.post(base + "/open", json={"configuration": {}}).status_code == 200
    session = runtime.post(base + "/engine/session", json={}).json()["id"]
    found = threading.Event()
    seen = []

    def listen():
        with runtime.stream("GET", f"{base}/engine/session/{session}/events", timeout=60) as events:
            for line in events.iter_lines():
                if not line.startswith("data: "):
                    continue
                value = json.loads(line[6:])
                seen.append(value)
                if value["type"] == "message.part.updated" and \
                        value["properties"]["part"].get("text") == "Synthetic streamed message":
                    found.set()
                    return

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    time.sleep(1)
    sent = runtime.post(f"{base}/engine/session/{session}/message",
                        json={"noReply": True, "parts": [{"type": "text", "text": "Synthetic streamed message"}]})
    assert sent.status_code == 200, sent.text
    assert found.wait(30), [row["type"] for row in seen]
    assert seen[0]["type"] == "ready"
    # Only this conversation's events pass; server-wide ones stay inside the runtime.
    assert all(row["type"] == "ready" or (row.get("properties") or {}).get("sessionID") == session for row in seen)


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
    assert runtime.post(base + "/open", json={"configuration": {}}).status_code == 200
    earlier = runtime.post(base + "/engine/session", json={}).json()["id"]
    assert runtime.get(f"{base}/engine/session/{earlier}").status_code == 200
    profile = inside(runtime, f"ls -d {folder}/profiles/*").split()[0]
    inside(runtime, f"printf synthetic-engine-private-canary > {profile}/canary.txt && ln -s {profile} {folder}/working/link")
    calls = [("read", {"filePath": f"{folder}/working/link/canary.txt"}),
             ("write", {"filePath": f"{folder}/working/index.html", "content": "<h1>Real native file tool</h1>"})]
    with provider_stand_in(calls) as (port, requests):
        assert runtime.post(base + "/ports", json={"names": [], "connect": [port]}).status_code == 200
        configuration = {"permission": {"*": "allow"}, "provider": {"fixture": {
            "npm": "@ai-sdk/openai-compatible", "models": {"read": {"name": "read"}},
            "options": {"baseURL": f"http://127.0.0.1:{port}/v1", "apiKey": "synthetic"}}}}
        # A second conversation gets its own profile; its turn opens the engine with the provider settings.
        session = runtime.post(base + "/engine/session", json={}).json()["id"]
        opened = runtime.post(base + "/open", json={"configuration": configuration, "session_id": session,
                                                    "broker_port": port})
        assert opened.status_code == 200, opened.text
        answer = runtime.post(f"{base}/engine/session/{session}/message", json={
            "agent": "build", "model": {"providerID": "fixture", "modelID": "read"},
            "parts": [{"type": "text", "text": "Read the requested file."}]})
        assert answer.status_code == 200, answer.text
    results = [message for value in requests for message in value["messages"] if message["role"] == "tool"]
    assert results, "No native file tool was called"
    assert "synthetic-engine-private-canary" not in json.dumps(results)
    assert runtime.get(base + "/file", params={"path": "index.html"}).content == b"<h1>Real native file tool</h1>"
