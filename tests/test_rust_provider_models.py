"""Real native HTTP and isolated subprocess; no provider or personal account is contacted."""
import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
import sys
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

import service_keys as engine
from provider_wait_stand_in import provider as model_stand_in
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


@pytest.fixture
def runtime(request, monkeypatch, tmp_path):
    binary = tmp_path / "synthetic-opencode"
    # The server asks the engine it starts for the pinned version; the sandboxed stand-in cannot read the pin.
    pin = json.loads((Path(__file__).parents[1] / "deploy/engine/upstream.json").read_text())
    # The engine sandbox reads /usr only; a virtual environment's interpreter links there.
    binary.write_text('#!' + os.path.realpath(os.sys.executable) + f'\nVERSION = {pin["version"]!r}\n' + '''import base64, json, os, sys, time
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
        if cfg["provider"][provider].get("options", {}).get("apiKey") == "candidate-slow": time.sleep(1.5)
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
        if path == "/api/info": data = {"version":"1.18.34" if provider == "wrongversion" else VERSION}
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
            # As the real engine: a model the configuration names is in the list of a built-in provider.
            if provider in ("anthropic", "openai", "google", "openrouter", "opencode"):
                named = cfg.get("provider", {}).get(provider, {}).get("models", {})
                there = {(row["providerID"], row["id"]) for row in data}
                data += [{"providerID":provider, "id":key, **({"name":value["name"]} if "name" in value else {})}
                         for key, value in named.items() if (provider, key) not in there]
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


def test_native_setup_takes_the_first_model_and_saves_after_success(runtime):
    client, root = runtime
    owner, user = configured()
    # Her voice for talking live is a connection of its own and stays.
    live = dict(provider="openai", api_key="synthetic-live-key", model="openai/gpt-live-1.2", base_url="", consent=True)
    engine.store_provider(user["id"], dict(engine.load_config(user["id"]), live=live))
    response = client.post("/api/provider/setup", headers=auth(owner), json={"provider": "second", "api_key": "candidate-only"})
    assert response.status_code == 200, response.text
    assert response.json()["model"] == {"id": "second/one", "name": "First model", "provider": "second", "free": True}
    stored = engine.load_config(user["id"])
    assert stored["provider"] == "second" and stored["model"] == "second/one"
    assert stored["model_name"] == "First model" and stored["verified_at"]
    assert stored["live"] == live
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
        pending = pool.submit(client.post, "/api/provider/setup", headers=auth(owner), json={"provider": "deadline", "model": "one"}, timeout=12)
        deadline = time.monotonic() + 11
        while not list(root.rglob("pid")) and time.monotonic() < deadline:
            time.sleep(.02)
        assert list(root.rglob("pid"))
        # While it runs, a second one of the same person waits for it.
        assert client.get("/api/provider/models", headers=auth(owner)).status_code == 429
        # The caller gives up (a read timeout closes the connection).
        assert isinstance(pending.exception(timeout=20), httpx.ReadTimeout)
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



FUTURE = "2099-01-01T00:00:00Z"
LATER, EARLIER = 4070908800, 946684800  # 2099 and 2000 as the seconds some providers answer in
ROWS = {"anthropic/one", "anthropic/paid", "anthropic/notfree", "other/two"}


# A run inside the built image has neither `deploy/engine` beside the tests nor a way to stand in for a provider: the
# release build asks the built-in addresses only. The cases with a stand-in are not collected there, because a skipped
# case fails such a run.
IN_IMAGE = os.environ.get("LUMEN_TEST_INSTALLED_PHOTOS") == "1"


def with_stand_in(case):
    case.__test__ = not IN_IMAGE
    return case


def carried(name):
    """A list Lumen carries, as it is in this tree: an engine update changes what these cases take from it."""
    return json.loads(gzip.decompress((Path(__file__).resolve().parents[1] / "deploy/engine" / name).read_bytes()))


if IN_IMAGE:
    ENGINE_HAS, GOOGLE_KNOWN, ZEN_USUAL = {"anthropic": [""], "openai": [""]}, "", ""
else:
    ENGINE_HAS = {name: sorted(row["ids"]) for name, row in carried("engine-catalog.json.gz")["providers"].items()}
    IMAGES = carried("models.dev-api.json.gz")
    # A model only the list of the images names, where there is one: known all the same.
    GOOGLE_KNOWN = (sorted(set(IMAGES["google"]["models"]) - set(ENGINE_HAS["google"])) or ENGINE_HAS["google"])[0]
    ZEN_USUAL = IMAGES["opencode"]["api"]
ZEN_OTHER = "/".join(ZEN_USUAL.split("/")[:3]) + "/another/anthropic/v1"  # the same origin, another way


@pytest.fixture
def offering(request, monkeypatch):
    """A stand-in for the providers' own model lists, in place of every built-in address."""
    state = SimpleNamespace(answer=(200, {"data": []}), seen=[])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass

        def do_GET(self):
            state.seen.append((self.path, {key.lower(): value for key, value in self.headers.items()}))
            status, body = state.answer
            if not status:  # nobody answers in time
                time.sleep(7)
                status = 200
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except OSError:
                pass  # the server gave up

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LUMEN_TEST_PROVIDER_ADDRESS", f"http://127.0.0.1:{server.server_port}/v1")
    client, root = request.getfixturevalue("runtime")
    yield client, root, state
    server.shutdown()


def claude(identity, name, created=FUTURE, **more):
    """A model as Anthropic lists it."""
    return {"type": "model", "id": identity, "display_name": name, "created_at": created, **more}


def models(client, owner, **candidate):
    if candidate:
        response = client.post("/api/provider/models", headers=auth(owner), json=candidate)
    else:
        response = client.get("/api/provider/models", headers=auth(owner))
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()}


def new(rows):
    return {identity for identity, row in rows.items() if row.get("new")}


def named_to_the_engine(root, model):
    """What a running engine's configuration says about `model`, once it says its limits."""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        for path in root.rglob("environment.json"):
            try:
                cfg = json.loads(json.loads(path.read_text())["OPENCODE_CONFIG_CONTENT"])
            except (OSError, ValueError):
                continue
            entry = next(iter(cfg.get("provider", {}).values()), {}).get("models", {}).get(model, {})
            # An engine that only lists is told no window (`{"context": 0}`: nobody has named one yet).
            if entry.get("limit", {}).get("context"):
                return entry
        time.sleep(.02)
    raise AssertionError("no engine was told the limits of " + model)


def checked(client, root, owner, provider, model):
    """The set-up of `model`, and what the engine of its check was told about it."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, "/api/provider/setup", headers=auth(owner),
                              json={"provider": provider, "api_key": "candidate-slow", "model": model})
        named = named_to_the_engine(root, model)
        response = pending.result(timeout=20)
    assert response.status_code == 200, response.text
    return named


@with_stand_in
def test_a_newer_model_of_the_provider_is_offered_saved_and_named_to_the_engine(offering):
    client, root, provider = offering
    owner, user = configured("anthropic")
    limit = {"context": 1000000, "output": 128000}
    provider.answer = 200, {"data": [claude("claude-lumen-9", "Claude Lumen 9", max_input_tokens=1000000, max_tokens=128000)]}
    rows = client.get("/api/provider/models", headers=auth(owner)).json()
    assert rows[0]["id"] == "anthropic/one"
    assert rows[-1] == {"id": "anthropic/claude-lumen-9", "name": "Claude Lumen 9", "provider": "anthropic",
                        "free": False, "new": True}
    path, headers = provider.seen[-1]
    assert path == "/v1/models?limit=1000" and headers["x-api-key"] == "synthetic-only-key"
    assert headers["anthropic-version"] == "2023-06-01" and "authorization" not in headers
    # "Automatisch auswählen" takes what it took before.
    response = client.post("/api/provider/setup", headers=auth(owner), json={"provider": "anthropic"})
    assert response.status_code == 200 and response.json()["model"]["id"] == "anthropic/one", response.text
    assert "model_info" not in engine.load_config(user["id"])

    assert checked(client, root, owner, "anthropic", "claude-lumen-9") == {"name": "Claude Lumen 9", "limit": limit}
    about = {"id": "anthropic/claude-lumen-9", "name": "Claude Lumen 9", "limit": limit}
    stored = engine.load_config(user["id"])
    assert stored["model_info"] == about and stored["model_name"] == "Claude Lumen 9"

    # The provider is down: her model stays in the list with what is known of it, also when saved again.
    provider.answer = 500, {}
    assert models(client, owner)["anthropic/claude-lumen-9"]["name"] == "Claude Lumen 9"
    for path in ("/api/provider/setup", "/api/provider"):
        response = client.post(path, headers=auth(owner), json={"provider": "anthropic", "model": "claude-lumen-9"})
        assert response.status_code == 200, response.text
        assert engine.load_config(user["id"])["model_info"] == about, path
    assert client.post("/api/provider", headers=auth(owner), json={"provider": "anthropic", "model": "one"}).status_code == 200
    assert "model_info" not in engine.load_config(user["id"])


@with_stand_in
@pytest.mark.parametrize("answer", [
    (500, {"data": [claude("claude-lumen-9", "Claude Lumen 9")]}),
    (200, b"not a list of models"),
    (200, {"data": "not a list"}),
    (200, {"data": [claude("claude-lumen-9", "Claude Lumen 9")], "padding": "x" * (4 * 1024 * 1024)}),
    (0, {"data": [claude("claude-lumen-9", "Claude Lumen 9")]}),
], ids=["refused", "not-json", "wrong-form", "too-large", "silent"])
def test_a_provider_that_does_not_answer_properly_leaves_the_list_as_it_was(offering, answer):
    client, _, provider = offering
    owner, _ = configured("anthropic")
    provider.answer = answer
    started = time.monotonic()
    assert set(models(client, owner)) == ROWS
    assert provider.seen and time.monotonic() - started < 9


@with_stand_in
@pytest.mark.parametrize("name,answer,offered,path,sent", [
    ("openai", {"data": [
        {"id": "gpt-lumen-9", "object": "model", "created": LATER},
        {"id": "gpt-old-9", "object": "model", "created": EARLIER},
        {"id": ENGINE_HAS["openai"][0], "object": "model", "created": LATER}]},
     "openai/gpt-lumen-9", "/v1/models", {"authorization": "Bearer candidate-only"}),
    # Google names no date: what can converse counts, but nothing Lumen's lists already name.
    ("google", {"models": [
        {"name": "models/gemini-lumen-9", "displayName": "Gemini Lumen 9", "inputTokenLimit": 1000000,
         "outputTokenLimit": 65536, "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/embedding-lumen-9", "supportedGenerationMethods": ["embedContent"]},
        {"name": "models/" + GOOGLE_KNOWN, "supportedGenerationMethods": ["generateContent"]}]},
     "google/gemini-lumen-9", "/v1/models?pageSize=1000", {"x-goog-api-key": "candidate-only"}),
    ("openrouter", {"data": [
        {"id": "maker/lumen-9", "name": "Maker: Lumen 9", "created": LATER, "context_length": 200000,
         "top_provider": {"max_completion_tokens": 8000}, "architecture": {"output_modalities": ["text"]}},
        {"id": "maker/lumen-9:batch", "created": LATER, "architecture": {"output_modalities": ["text"]}},
        {"id": "maker/paint-9", "created": LATER, "architecture": {"output_modalities": ["image", "text"]}},
        {"id": "maker/old-9", "created": EARLIER, "architecture": {"output_modalities": ["text"]}}]},
     "openrouter/maker/lumen-9", "/v1/models", {"authorization": "Bearer candidate-only"}),
], ids=["openai", "google", "openrouter"])
def test_of_each_providers_answer_only_new_models_that_converse_are_offered(offering, name, answer, offered, path, sent):
    client, _, provider = offering
    owner, _ = account()
    provider.answer = 200, answer
    rows = models(client, owner, provider=name, api_key="candidate-only")
    assert new(rows) == {offered}
    asked, headers = provider.seen[-1]
    assert asked == path and "anthropic-version" not in headers
    assert {key: headers[key] for key in sent} == sent


def zen(identity, package="@ai-sdk/openai-compatible", address=ZEN_USUAL, **more):
    """A model as OpenCode Zen lists it: `created` is only the time of the request."""
    return {"id": identity, "name": identity.title(), "type": "chat", "release_date": FUTURE[:10], "created": LATER,
            "limit": {"context": 1000000, "output": 128000}, "recommended_api": "this",
            "api": {"this": {"base_url": address, "sdk": {"aisdk": package}}}, **more}


@with_stand_in
def test_zen_offers_a_model_with_another_way_where_choosing_it_keeps_that_way(offering):
    client, root, provider = offering
    owner, user = configured("opencode")
    anthropic = dict(npm="@ai-sdk/anthropic", api=ZEN_OTHER)
    provider.answer = 200, {"data": [
        zen("claude-lumen-9", anthropic["npm"], anthropic["api"]),
        zen("plain-lumen-9"),
        zen("foreign-lumen-9", "@ai-sdk/anthropic", "https://elsewhere.invalid/v1"),
        zen("unknown-lumen-9", "@ai-sdk/from-tomorrow"),
        zen("embed-lumen-9", type="embedding"),
        zen("old-lumen-9", release_date="2001-01-01"),
        zen("nowhere-lumen-9", recommended_api="another")]}
    claude9, plain = "opencode/claude-lumen-9", "opencode/plain-lumen-9"
    assert new(models(client, owner, provider="opencode")) == {claude9, plain}
    assert provider.seen[-1][1]["authorization"] == "Bearer synthetic-only-key"
    # A list whose choice keeps no details offers only what is reached without them.
    assert new(models(client, owner)) == {plain}

    named = checked(client, root, owner, "opencode", "claude-lumen-9")
    assert named["provider"] == anthropic and named["limit"] == {"context": 1000000, "output": 128000}
    stored = engine.load_config(user["id"])["model_info"]
    assert (stored["id"], stored["npm"], stored["api"]) == (claude9, anthropic["npm"], anthropic["api"])
    # Her own model carries its way, so every list has it.
    assert new(models(client, owner)) == {claude9, plain}


@with_stand_in
@pytest.mark.parametrize("part", ["vision", "fallback"])
def test_the_model_for_images_and_the_replacement_keep_the_same_details(offering, part):
    client, _, provider = offering
    owner, user = configured("anthropic")
    provider.answer = 200, {"data": [claude("claude-lumen-9", "Claude Lumen 9", max_input_tokens=200000, max_tokens=64000)]}
    body = {"provider": "anthropic", "api_key": "candidate-only", "model": "claude-lumen-9"}
    listed = client.post(f"/api/provider/{part}/models", headers=auth(owner), json=body)
    assert listed.status_code == 200 and listed.json()[-1]["new"], listed.text
    response = client.put(f"/api/provider/{part}", headers=auth(owner), json=body)
    assert response.status_code == 200, response.text
    assert engine.load_config(user["id"])[part]["model_info"]["limit"] == {"context": 200000, "output": 64000}


@with_stand_in
def test_a_task_asks_the_provider_only_for_a_model_the_engine_lacks(offering):
    client, _, provider = offering
    owner, _ = configured("anthropic")
    provider.answer = 200, {"data": [claude("claude-lumen-9", "Claude Lumen 9")]}

    def task(model):
        return client.post("/api/tasks", headers=auth(owner), json={
            "kind": "assistant", "prompt": "Synthetic question", "idempotency_key": str(uuid4()), "model": model})

    # The engine has this one: whether the account's list holds it is decided without asking.
    task("anthropic/" + ENGINE_HAS["anthropic"][0])
    assert not provider.seen
    response = task("anthropic/claude-lumen-9")
    assert response.status_code == 200 and provider.seen, response.text


ENGINE = os.getenv("LUMEN_OPENCODE_BIN") or "/usr/local/bin/opencode"


@pytest.fixture
def real_engine(request, monkeypatch, tmp_path):
    """The engine of the image behind a launcher that sends a built-in provider's requests to a stand-in."""
    with model_stand_in() as state:
        launcher = tmp_path / "launcher"
        launcher.write_text(f"#!{sys.executable}\n" + f'''import json, os, sys
cfg = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])
for entry in cfg["provider"].values():
    entry.setdefault("options", {{}})["baseURL"] = {state.origin + "/v1"!r}
# Nothing else leaves this machine.
os.environ.update(OPENCODE_CONFIG_CONTENT=json.dumps(cfg), HTTPS_PROXY="http://127.0.0.1:9",
                  HTTP_PROXY="http://127.0.0.1:9", NO_PROXY="127.0.0.1")
os.execv({str(Path(ENGINE).resolve())!r}, json.loads(sys.argv[2])["argv"])
''')
        launcher.chmod(0o755)
        monkeypatch.setenv("LUMEN_OPENCODE_BIN", ENGINE)
        monkeypatch.setenv("LUMEN_ENGINE_SANDBOX", str(launcher))
        monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
        monkeypatch.setenv("LUMEN_TEST_PROVIDER_ADDRESS", f"{state.origin}/v1")
        yield request.getfixturevalue("rust_server"), state


@with_stand_in
@pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")
@pytest.mark.parametrize("name,model", [("anthropic", "claude-lumen-9"), ("openrouter", "maker/lumen-9")])
def test_a_model_id_typed_by_hand_that_no_list_has_is_asked(real_engine, name, model):
    client, state = real_engine
    owner, _ = account()
    response = client.post("/api/provider/setup", headers=auth(owner), timeout=90,
                           json={"provider": name, "api_key": "synthetic-key", "model": model})
    assert response.status_code == 200, (response.text, state.seen)
    assert response.json()["model"]["id"] == f"{name}/{model}"
    asked = [value["model"] for _, value in state.typed] + [value["model"] for value in state.requests]
    assert model in asked, asked

