"""Real native HTTP and isolated subprocess; no provider or personal account is contacted."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
import time

import httpx
import pytest

import service_keys as engine
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


@pytest.fixture
def runtime(request, monkeypatch, tmp_path):
    binary = tmp_path / "synthetic-opencode"
    # The engine sandbox reads /usr only; a virtual environment's interpreter links there.
    binary.write_text('#!' + os.path.realpath(os.sys.executable) + '\n' + '''import base64, json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
cfg = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])
provider = next(iter(cfg.get("provider", {"fixture": {}})))
root = Path(os.environ["HOME"])
(root / "pid").write_text(str(os.getpid()))
(root / "environment.json").write_text(json.dumps(dict(os.environ)))
sid = "ses_fixture"
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def reply(self, data):
        content = json.dumps(data if self.path == "/api/info" else {"data": data}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)
    def history(self):
        if not hasattr(self.server, "prompt"): return []
        if provider == "deadline":
            time.sleep(19)
            return []
        prompt = self.server.prompt
        idle = {"id":"idle", "type":"idle", "outcome":"succeeded", "time":{"created":32}}
        if provider == "reject":
            idle.update(outcome="failed", error={"type":"provider.invalid-request", "message":"private upstream rejection"})
        text = "OK"
        if self.server.session["agent"] == "lumen-image":
            if provider == "slowimage": time.sleep(1.3)
            text = json.dumps({"left":"blue" if provider == "wrongimage" else "red","right":"blue"})
        return [idle, {"id":"a", "type":"assistant", "time":{"created":30}, "finish":"stop",
                       "content":[{"type":"text", "text":text}]},
                {**prompt, "type":"user", "time":{"created":29}}]
    def do_GET(self):
        expected = "Basic " + base64.b64encode(("opencode:" + os.environ["OPENCODE_SERVER_PASSWORD"]).encode()).decode()
        if self.headers.get("Authorization") != expected:
            self.send_response(401); self.end_headers(); return
        path = self.path.partition("?")[0]
        if path == "/api/info": data = {"version":"1.18.34" if provider == "wrongversion" else "2.4.6"}
        elif path in ("/api/session", "/api/form", "/api/permission/request"): data = []
        elif path == "/api/agent": data = [{"name":name} for name in cfg["agent"]]
        elif path == "/api/mcp":
            data = [{"name":name, "status":{"status":"connected"}} for name in cfg["mcp"]]
        elif path == "/api/skill":
            data = [{"id":f.parent.name} for f in (root / "config/opencode/skills").glob("*/SKILL.md")]
        elif path == "/api/experimental/session/" + sid + "/export":
            data = {"info":self.server.session, "messages":[self.server.user]}
        elif path == "/api/plugin":
            data = [{"id":"lumen-continuity", "state":{"status":"active"},
                     "source":{"type":"local","path":cfg["plugins"][-1].removeprefix("file://")}}]
            if provider == "inactive": data[0]["state"]["status"] = "failed"
            if provider == "foreignplugin": data[0]["source"]["path"] = "/wrong"
        elif path == "/api/session/active": data = {sid:{"type":"running"}} if provider == "deadline" else {}
        elif path == "/api/session/" + sid: data = self.server.session
        elif path == "/api/session/" + sid + "/message": data = self.history()
        elif path in ("/api/provider", "/api/integration"):
            data = [{"id":p, "activation":"enabled"} for p in (provider, "opencode", "other")]
        elif path == "/api/model":
            if provider == "slow": time.sleep(1.3)
            if provider == "malformed": data = "not a catalogue"
            else: data = [
                {"providerID":provider, "id":"one", "name":"First model", "cost":[{"input":0,"output":0}]},
                {"providerID":provider, "id":"paid", "cost":[{"input":1,"output":2}]},
                {"providerID":provider, "id":"old", "status":"deprecated"},
                {"providerID":provider, "id":"notfree", "cost":[{"input":False,"output":False}]},
                {"providerID":"opencode", "id":"anonymous"},
                {"providerID":"other", "id":"two"}]
        else: self.send_error(404); return
        self.reply(data)
    def body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"null")
    def do_PUT(self):
        assert self.path == "/api/experimental/session/" + sid + "/instructions/entries/lumen"
        assert self.body()["value"].strip()
        self.reply(None)
    def do_POST(self):
        body = self.body()
        if self.path == "/api/session":
            rules = [{"action":"*", "resource":"*", "effect":"deny"}]
            if "lumen" in cfg.get("mcp", {}):
                rules += [{"action":"skill", "resource":name, "effect":"allow"}
                          for name, access in cfg["permission"]["skill"].items() if access == "allow"]
                rules.append({"action":"lumen_*", "resource":"*", "effect":"allow"})
            assert body["permissions"][0] == rules[0]
            def ordered(rows):
                return sorted(rows, key=lambda row: (row["action"], row["resource"]))
            assert ordered(body["permissions"]) == ordered(rules)
            self.server.session = {**body, "id":sid, "projectID":"project", "location":{"directory":os.getcwd()}}
            data = self.server.session
        elif self.path == "/api/session/" + sid + "/interrupt":
            data = None
        else:
            assert self.path == "/api/session/" + sid + "/prompt"
            if self.server.session["agent"] == "lumen-image":
                image, = body["files"]
                assert image["name"] and image["uri"].startswith("data:image/jpeg;base64,")
                (root / "image-prompt.json").write_text(json.dumps(body))
            elif provider == "worker":
                parts = body["text"].rsplit("\\n\\n", 1)
                assert parts[-1] == "Native worker acceptance"
                if "lumen" in cfg.get("mcp", {}):
                    # Use the worker's actual tool connection, even in the installed package.
                    self.server.user = {**body, "type":"user", "sessionID":sid}
                    from urllib.request import Request, urlopen
                    target = cfg["mcp"]["lumen"]
                    headers = {**target["headers"], "Content-Type":"application/json",
                               "Accept":"application/json, text/event-stream"}
                    query = {"name":"lumen_files_search", "arguments":{"query":"Native-worker"}}
                    request = {"jsonrpc":"2.0", "id":2, "method":"tools/call", "params":query}
                    with urlopen(Request(target["url"], json.dumps(request).encode(), headers), timeout=10) as reply:
                        result = json.load(reply)["result"]
                    assert not result.get("isError")
                    assert json.loads(result["content"][0]["text"])[0]["name"] == "Native-worker.txt"
                elif len(parts) > 1:
                    assert "worker source context" in json.loads(parts[0])["lumen_context"]
            else:
                assert body["text"] == "Reply with only OK." and not body["files"]
            self.server.prompt = body
            data = {"id":body["id"], "sessionID":sid}
        self.reply(data)
    def do_DELETE(self):
        self.send_response(204); self.end_headers()
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), Handler).serve_forever()
''')
    binary.chmod(0o700)
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", str(binary))
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    client = request.getfixturevalue("rust_server")
    yield client, tmp_path / "data"


def configured(provider="fixture"):
    owner, user = account()
    engine.store_provider(user["id"], dict(provider=provider, api_key="synthetic-only-key", model=provider + "/one"))
    return owner, user


def test_native_model_list_reads_full_catalogue_and_reaps(runtime):
    client, root = runtime
    owner, _ = configured()
    response = client.get("/api/provider/models", headers=auth(owner))
    assert response.status_code == 200, response.text
    assert {m["id"] for m in response.json()} == {"fixture/one", "fixture/paid", "fixture/notfree", "other/two"}
    assert next(m for m in response.json() if m["id"] == "fixture/one")["free"] is True
    assert next(m for m in response.json() if m["id"] == "fixture/notfree")["free"] is False
    assert "synthetic-only-key" not in response.text
    assert not list(root.rglob("pid")), "Short-lived engine profile leaked"


def test_native_code_project_lists_only_the_models_of_its_account_provider(runtime):
    client, _ = runtime
    owner, _ = configured()
    stranger, _ = account()
    entry = client.post("/api/code-library", headers=auth(owner), json={"kind": "code", "title": "Model choice"}).json()
    path = "/api/code-library/" + entry["id"] + "/runtime/models"
    response = client.get(path, headers=auth(owner))
    assert response.status_code == 200, response.text
    listed = response.json()
    assert listed["selected"] == "fixture/one" and listed["provider"] == "fixture"
    assert {m["id"] for m in listed["items"]} == {"fixture/one", "fixture/paid", "fixture/notfree"}
    assert "synthetic-only-key" not in response.text
    assert client.get(path, headers=auth(stranger)).status_code == 404


def test_native_preview_filters_provider_and_preserves_saved_connection(runtime):
    client, _ = runtime
    owner, user = configured()
    previous = engine.load_config(user["id"])
    response = client.post("/api/provider/models", headers=auth(owner), json={"provider": "second", "api_key": "candidate-only"})
    assert response.status_code == 200, response.text
    assert {m["provider"] for m in response.json()} == {"second"}
    assert engine.load_config(user["id"]) == previous


def test_native_model_query_is_single_per_user_but_other_users_progress(runtime):
    client, root = runtime
    owner, _ = configured("slow")
    other, _ = configured()
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(client.get, "/api/provider/models", headers=auth(owner))
        deadline = time.monotonic() + 3
        paths = []
        while not paths and time.monotonic() < deadline:
            paths = list(root.rglob("environment.json"))
            time.sleep(.02)
        assert paths
        captured = json.loads(paths[0].read_text())
        assert not any(k.startswith("LUMEN_") for k in captured)
        assert "OPENCODE_SERVER_PASSWORD" in captured
        cfg = json.loads(captured["OPENCODE_CONFIG_CONTENT"])
        assert cfg["permission"] == {"*": "deny"}
        assert client.get("/api/provider/models", headers=auth(owner)).status_code == 429
        assert client.get("/api/provider/models", headers=auth(other)).status_code == 200
        assert pending.result(timeout=4).status_code == 200
    assert not list(root.rglob("pid"))


def test_native_bad_catalogue_is_safe_and_does_not_poison_next_attempt(runtime):
    client, root = runtime
    owner, user = configured("malformed")
    response = client.get("/api/provider/models", headers=auth(owner))
    assert response.status_code == 502, response.text
    assert "synthetic-only-key" not in response.text
    engine.store_provider(user["id"], dict(provider="fixture", api_key="replacement", model="fixture/one"))
    assert client.get("/api/provider/models", headers=auth(owner)).status_code == 200
    assert not list(root.rglob("pid"))


def test_native_model_query_revocation_during_wait_hides_catalogue(runtime):
    client, root = runtime
    owner, _ = configured("slow")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.get, "/api/provider/models", headers=auth(owner))
        deadline = time.monotonic() + 3
        while not list(root.rglob("pid")) and time.monotonic() < deadline:
            time.sleep(.02)
        assert list(root.rglob("pid"))
        assert owner.post("/api/auth/logout").status_code == 200
        response = pending.result(timeout=4)
        assert response.status_code == 401, response.text
    assert not list(root.rglob("pid"))


def test_native_model_query_without_connection_never_starts_engine(runtime):
    client, root = runtime
    owner, _ = account()
    response = client.get("/api/provider/models", headers=auth(owner))
    assert response.status_code == 200 and response.json() == []
    assert not list(root.rglob("pid"))
    assert client.get("/api/provider/models").status_code == 401


def test_native_setup_chooses_preferred_model_and_saves_after_success(runtime):
    client, root = runtime
    owner, user = configured()
    response = client.post("/api/provider/setup", headers=auth(owner), json={"provider": "second", "api_key": "candidate-only"})
    assert response.status_code == 200, response.text
    assert response.json()["model"] == {"id": "second/one", "name": "First model", "provider": "second", "free": True}
    stored = engine.load_config(user["id"])
    assert stored["provider"] == "second" and stored["model"] == "second/one"
    assert stored["model_name"] == "First model" and stored["verified_at"]
    assert "candidate-only" not in response.text
    assert not list(root.rglob("pid"))


@pytest.mark.parametrize("provider,model,status", [("reject", "one", 502), ("fixture", "missing", 400), ("opencode", "", 400)])
def test_native_setup_failure_keeps_previous_connection(runtime, provider, model, status):
    client, root = runtime
    owner, user = configured()
    previous = engine.load_config(user["id"])
    body = {"provider": provider, "model": model, "api_key": "" if provider == "opencode" else "candidate-only"}
    response = client.post("/api/provider/setup", headers=auth(owner), json=body)
    assert response.status_code == status, response.text
    assert "private upstream rejection" not in response.text
    assert "candidate-only" not in response.text
    assert engine.load_config(user["id"]) == previous
    assert not list(root.rglob("pid"))


def test_native_setup_does_not_overwrite_a_concurrent_saved_change(runtime):
    client, root = runtime
    owner, user = configured()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, "/api/provider/setup", headers=auth(owner), json={"provider":"slow", "api_key":"candidate-only"})
        deadline = time.monotonic() + 3
        while not list(root.rglob("pid")) and time.monotonic() < deadline:
            time.sleep(.02)
        assert list(root.rglob("pid"))
        newest = dict(provider="newest", api_key="preserve-this", model="newest/one")
        engine.store_provider(user["id"], newest)
        response = pending.result(timeout=4)
        assert response.status_code == 409, response.text
    assert engine.load_config(user["id"]) == newest
    assert not list(root.rglob("pid"))


def test_native_bridge_models_use_current_paired_authority(runtime):
    client, _ = runtime
    owner, _ = configured()
    device = owner.post("/api/devices", json={"name": "Model catalogue fixture", "capabilities": ["tasks"]}).json()
    headers = {"Authorization": "Bearer " + device["token"]}
    result = client.get("/bridge/models", headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()["selected"] == "fixture/one"
    assert {m["id"] for m in result.json()["items"]} == {"fixture/one", "fixture/paid", "fixture/notfree", "other/two"}
    assert client.get("/bridge/models", headers=auth(owner)).status_code == 401
    assert owner.delete("/api/devices/" + device["id"]).status_code == 200
    assert client.get("/bridge/models", headers=headers).status_code == 401


@pytest.mark.parametrize("provider", ["wrongversion", "inactive", "foreignplugin"])
def test_native_engine_refuses_wrong_version_or_unverified_continuity(runtime, provider):
    client, root = runtime
    owner, _ = configured(provider)
    response = client.get("/api/provider/models", headers=auth(owner))
    assert response.status_code == 502, response.text
    assert not list(root.rglob("pid"))


def test_native_probe_has_no_time_of_its_own_and_the_person_ends_it(runtime):
    """The check of a connection is an exchange on the one rule of every run (stillstand, steps, tokens), not on a clock of its own:
    an engine that stays busy is not cut off after the 45 seconds this check once had; the person's change ends it."""
    client, root = runtime
    owner, user = configured("deadline")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, "/api/provider/setup", headers=auth(owner), json={"provider": "deadline", "model": "one"}, timeout=90)
        deadline = time.monotonic() + 3
        while not list(root.rglob("pid")) and time.monotonic() < deadline:
            time.sleep(.02)
        assert list(root.rglob("pid"))
        time.sleep(50)
        assert not pending.done(), "the check ended on a time of its own"
        newest = dict(provider="newest", api_key="preserve-this", model="newest/one")
        engine.store_provider(user["id"], newest)
        response = pending.result(timeout=25)
        assert response.status_code == 409, response.text
    assert engine.load_config(user["id"]) == newest
    assert not list(root.rglob("pid"))


def test_native_probe_goes_with_its_caller_and_frees_the_person(runtime):
    """The lock of a check (one per person) and its engine belong to the request: when the caller goes away (tab closed, request
    cancelled) the check ends with it, so that the person can start the next one at once."""
    client, root = runtime
    owner, _ = configured("deadline")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, "/api/provider/setup", headers=auth(owner), json={"provider": "deadline", "model": "one"}, timeout=4)
        deadline = time.monotonic() + 3
        while not list(root.rglob("pid")) and time.monotonic() < deadline:
            time.sleep(.02)
        assert list(root.rglob("pid"))
        # While it runs, a second one of the same person waits for it.
        assert client.get("/api/provider/models", headers=auth(owner)).status_code == 429
        # The caller gives up (a read timeout closes the connection).
        assert isinstance(pending.exception(timeout=10), httpx.ReadTimeout)
    deadline = time.monotonic() + 5
    while True:
        status = client.get("/api/provider/models", headers=auth(owner)).status_code
        if status != 429 or time.monotonic() > deadline:
            break
        time.sleep(.1)
    assert status == 200, "the lock of the person outlived the request"
    deadline = time.monotonic() + 5
    while list(root.rglob("pid")) and time.monotonic() < deadline:
        time.sleep(.1)
    assert not list(root.rglob("pid")), "the engine of the check outlived the request"

