"""Native project runtime operations: caller authority, entry fences and the runtime contract."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from gateway_app import app
from database import connection
from test_auth import account
from test_rust_api import auth

pytestmark = pytest.mark.usefixtures("isolated_database")
HEAD = "a" * 40


def project(client, title="Native runtime"):
    entry = client.post("/api/code-library", json={"kind": "code", "title": title}).json()
    return entry, "/api/code-library/" + entry["id"] + "/runtime"


def replies(code_runtime, **values):
    def reply(method, path, body):
        value = values.get(path, {"head": HEAD})
        return value if isinstance(value, tuple) else (200, value)
    code_runtime.reply = reply


def turn(client, base, monkeypatch, session="ses_native"):
    from test_code_followups import connect
    connect(client.get("/api/me").json()["user"], model="synthetic/test", provider="synthetic", api_key="synthetic-only-key")
    body = dict(entry_revision=1, prompt="Build", mode="build", session_id=session, idempotency_key=str(uuid4()))
    response = client.post(base + "/turns", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_project_operations_reach_the_runtime_with_the_saved_head(code_runtime, monkeypatch):
    client, user = account()
    stranger, _ = account()
    entry, base = project(client)
    replies(code_runtime, **{"engine/session/ses_native": {"id": "ses_native"}, "parallel": {"source": None, "children": []},
                             "merge-fork": {"merged": True, "conflicts": []}, "git": {"id": "job"},
                             "execution-check": {"target": "builder", "ready": True}})
    assert client.post(base + "/open", json={}).json()["detail"] == "Bitte zuerst einen Projektordner anlegen oder importieren."
    assert client.post(base + "/create", json={"entry_revision": 2}).status_code == 409
    assert stranger.post(base + "/create", json={"entry_revision": 1}).status_code == 404
    assert client.post(base + "/create", json={"entry_revision": 1, "extra": 1}).status_code == 422
    assert code_runtime.calls == []
    created = client.post(base + "/create", json={"entry_revision": 1, "remote": None})
    assert created.status_code == 200 and created.json() == {"head": HEAD}, created.text
    assert client.post(base + "/create", json={"entry_revision": 1}).json() == {"head": HEAD}
    assert [c["path"] for c in code_runtime.calls] == ["create"]
    assert code_runtime.calls[0]["owner"] == str(user["id"]) and code_runtime.calls[0]["head"] is None
    assert code_runtime.calls[0]["authorization"] == "Bearer " + "synthetic-runtime-token-" * 2
    assert client.get(base + "/info").json() == {k: entry[k] for k in ("id", "revision", "title", "kind")}
    for route, body, sent in [("open", {}, {"mode": None, "passive": True}), ("open", {"mode": "plan"}, {"mode": "plan", "passive": True})]:
        code_runtime.calls.clear()
        assert client.post(base + "/" + route, json=body).status_code == 200
        call = code_runtime.calls[0]
        assert call["path"] == "open" and call["head"] == HEAD
        assert call["body"] == {"configuration": {
            "enabled_providers": [],
            "permission": {"*": "allow", "external_directory": "deny", "lumen_*": "ask"},
        }, **sent}
    # Choosing the mode is a call of its own: it starts no engine, and only it changes the mode.
    code_runtime.calls.clear()
    assert client.post(base + "/mode", json={}).status_code == 200
    assert [(call["path"], call["head"], call["body"]) for call in code_runtime.calls] == [("mode", HEAD, {"mode": "build"})]
    for body in ({"mode": None}, {"mode": "other"}, {"other": 1}):
        assert client.post(base + "/open", json=body).status_code == 422
    code_runtime.calls.clear()
    assert client.post(base + "/git", json={"operation": "reset"}).status_code == 422
    assert client.post(base + "/git", json={"operation": "commit", "tree": "z" * 40}).status_code == 422
    assert client.post(base + "/git", json={"branch": "x" * 201}).status_code == 422
    assert client.post(base + "/execution", json={"target": "../other-user"}).status_code == 422
    assert client.post(base + "/execution/check", json={"target": "builder", "host": "127.0.0.1"}).status_code == 422
    assert code_runtime.calls == []
    assert client.post(base + "/git", json={"operation": "inspect"}).json() == {"id": "job"}
    assert code_runtime.calls[-1]["body"] == {"operation": "inspect", "branch": "", "base": "", "expected_head": "", "tree": "",
                                              "message": "", "remote": "", "remote_head": "", "provider": "forgejo", "title": "", "body": ""}
    assert client.post(base + "/execution", json={"target": "builder"}).status_code == 200
    assert code_runtime.calls[-1]["body"] == {"target": "builder", "mcp": []} and code_runtime.calls[-1]["head"] is None
    assert client.post(base + "/execution/check", json={"target": "builder", "mcp": ["x"]}).json() == {"target": "builder", "ready": True}
    assert code_runtime.calls[-1]["body"] == {"target": "builder"}
    assert client.get(base + "/execution").status_code == 200 and code_runtime.calls[-1]["method"] == "GET"
    assert client.post(base + "/cancel-git").status_code == 200 and code_runtime.calls[-1]["body"] == {}
    assert client.get(base + "/parallel").json() == {"source": None, "children": []}
    assert stranger.get(base + "/parallel").status_code == 404
    # A model turn on the project fences every state-changing runtime operation.
    task = turn(client, base, monkeypatch)
    assert client.get(base + "/turns").json()["items"][0]["id"] == task["id"]
    assert client.get(base + "/turns?offset=-1").json()["detail"] == "Ungültige Verlaufsposition."
    assert client.get(base + "/turns?offset=x").status_code == 422
    calls = len(code_runtime.calls)
    for route, body in [("mode", {}), ("git", {}), ("execution", {"target": ""}), ("apply", {"head": HEAD, "tree": "b" * 40})]:
        response = client.post(base + "/" + route, json=body)
        assert response.status_code == 409 and response.json()["detail"] == "Bitte den laufenden Code-Auftrag zuerst beenden.", route
    assert len(code_runtime.calls) == calls
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
    assert client.post(base + "/apply", json={"head": "c" * 40, "tree": "b" * 40}).status_code == 409
    replies(code_runtime, apply={"head": "d" * 40})
    applied = client.post(base + "/apply", json={"head": HEAD, "tree": "b" * 40})
    assert applied.status_code == 200 and applied.json() == {"head": "d" * 40}
    with connection(user["id"]) as db:
        row = db.execute("SELECT head,applied_through FROM code_native_projects WHERE entry_id=%s", (entry["id"],)).fetchone()
        assert row["head"] == "d" * 40 and row["applied_through"] is not None


def test_runtime_failures_pass_through_and_authority_is_rechecked(code_runtime, monkeypatch):
    client, user = account()
    entry, base = project(client)
    other, other_base = project(client, "Other copy")
    assert client.post(base + "/create", json={"entry_revision": 1}).status_code == 200
    replies(code_runtime, git=(409, {"detail": "Der Arbeitsbranch ist nicht aktuell."}),
            parallel={"source": other["id"], "children": [str(uuid4()), "not-a-uuid", other["id"]]})
    failed = client.post(base + "/git", json={})
    assert failed.status_code == 409 and failed.json() == {"detail": "Der Arbeitsbranch ist nicht aktuell."}
    listed = client.get(base + "/parallel").json()
    assert listed == {"source": {"id": other["id"], "title": "Other copy"}, "children": [{"id": other["id"], "title": "Other copy"}]}
    assert client.post(base + "/merge-fork", json={"other": entry["id"]}).json()["detail"] == "Bitte eine andere Arbeitskopie wählen."
    assert client.post(base + "/merge-fork", json={"other": other["id"]}).status_code == 200
    with connection(user["id"]) as db:
        db.execute("UPDATE code_library SET archived=true WHERE id=%s", (other["id"],))
    assert client.get(base + "/parallel").json()["source"] is None
    assert client.post(base + "/merge-fork", json={"other": other["id"]}).status_code == 409

    def archive(method, path, body):
        with connection(user["id"]) as db:
            db.execute("UPDATE code_library SET archived=true WHERE id=%s", (entry["id"],))
        return 200, {"target": "builder", "ready": True}
    code_runtime.reply = archive
    revoked = client.post(base + "/execution/check", json={"target": "builder"})
    assert revoked.status_code == 409 and revoked.json()["detail"] == "Das Code-Projekt ist nicht zur Bearbeitung verfügbar."


def test_unconfigured_runtime_is_unavailable(code_runtime, monkeypatch):
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", "short")
    client, _ = account()
    _, base = project(client)
    response = client.post(base + "/create", json={"entry_revision": 1})
    assert response.status_code == 503 and response.json()["detail"] == "Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet."
    assert code_runtime.calls == []


def test_paired_bridge_needs_desktop_code_and_artifacts(code_runtime):
    client, _ = account()
    device = client.post("/api/devices", json={"name": "Synthetic native Code", "capabilities": ["tasks", "artifacts"]}).json()
    path = "/api/devices/" + device["id"] + "/data-access"
    assert client.put(path, json={"areas": ["code", "tasks", "artifacts"], "revision": client.get(path).json()["revision"]}).status_code == 200
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    entry, _ = project(client)
    base = "/bridge/code-library/" + entry["id"] + "/runtime"
    assert native.post(base + "/create", json={"entry_revision": 1}).status_code == 200
    assert native.get(base + "/info").json()["id"] == entry["id"]
    assert TestClient(app).get(base + "/info").json()["detail"] == "Geräteschlüssel fehlt."
    assert client.put(path, json={"areas": ["code", "tasks"], "revision": client.get(path).json()["revision"]}).status_code == 200
    denied = native.get(base + "/info")
    assert denied.status_code == 403 and denied.json()["detail"] == "Die Coding-Lesefreigabe oder Sitzung ist nicht mehr gültig."
    assert client.put(path, json={"areas": ["tasks", "artifacts"], "revision": client.get(path).json()["revision"]}).status_code == 200
    assert native.get(base + "/info").json()["detail"] == "Die Coding-Lesefreigabe oder Sitzung ist nicht mehr gültig."


def test_streamed_project_functions_keep_path_rules_headers_and_sessions(code_runtime, monkeypatch):
    client, user = account()
    stranger, _ = account()
    entry, base = project(client)
    assert client.get(base + "/status").json()["detail"] == "Bitte zuerst einen Projektordner anlegen oder importieren."
    assert client.post(base + "/create", json={"entry_revision": 1}).status_code == 200
    replies(code_runtime, **{"file": {"sha256": "x"}, "engine/session": [{"id": "ses_a"}, {"id": "ses_b"}, {"id": "ses_c"}],
                             "engine/session/ses_b": {"parentID": "ses_b"}, "engine/session/ses_a": {}, "engine/session/ses_c": {}})
    code_runtime.calls.clear()
    data = bytes(range(256)) * 64
    saved = client.put(base + "/file?path=assets/a%20b.bin", content=data, headers={"Content-Type": "application/octet-stream", "If-Match": "e"})
    assert saved.status_code == 200 and saved.json() == {"sha256": "x"}, saved.text
    call = code_runtime.calls[-1]
    assert call["path"] == "file" and call["query"] == "path=assets/a%20b.bin" and call["body"] == data and call["head"] == HEAD
    assert call["headers"]["if-match"] == "e" and "cookie" not in call["headers"]
    read = client.get(base + "/file?path=x")
    assert read.headers["content-disposition"] == "attachment" and read.headers["cache-control"] == "no-store"
    assert read.headers["x-content-type-options"] == "nosniff"
    assert stranger.get(base + "/status").status_code == 404
    for method, path, status in [("GET", "/engine/config", 404), ("GET", "/secrets", 404), ("POST", "/execution/x", 405),
                                 ("GET", "/engine/session/other", 422), ("GET", "/engine/question", 422),
                                 ("POST", "/engine/session/ses_a/message", 403), ("PUT", "/engine/session", 403)]:
        assert client.request(method, base + path, json={}).status_code == status, (method, path)
    listed = client.get(base + "/engine/session?limit=5")
    assert listed.status_code == 200 and listed.json() == [{"id": "ses_a"}, {"id": "ses_c"}]
    assert client.get(base + "/engine/session?limit=1").json() == [{"id": "ses_a"}]
    assert client.get(base + "/engine/session?limit=-1").status_code == 422
    turn(client, base, monkeypatch, "ses_a")
    assert client.post(base + "/engine/session", json={}).json()["detail"] == "Bitte den laufenden Code-Auftrag zuerst beenden."
    assert client.post(base + "/engine/session/ses_a/abort", json={}).status_code == 200
    stopped = client.post(base + "/turns/stop", json={"session_id": "ses_a"})
    assert stopped.status_code == 200 and stopped.json() == {"cancelled": 1}, stopped.text
    assert client.post(base + "/turns/stop", json={"session_id": "bad"}).status_code == 422


def test_event_stream_rechecks_revocation_during_silence(code_runtime, rust_server):
    import time
    from test_rust_api import auth
    client, user = account()
    entry, base = project(client)
    assert client.post(base + "/create", json={"entry_revision": 1}).status_code == 200

    def events(output):
        output.write(b'data: {"type":"ready"}\n\n')
        output.flush()
        time.sleep(6)
    code_runtime.reply = lambda method, path, body: (200, events if path.endswith("/events") else {})
    started = time.monotonic()
    with rust_server.stream("GET", base + "/engine/session/ses_live/events", headers=auth(client), timeout=10) as response:
        assert response.status_code == 200 and response.headers["content-type"] == "text/event-stream"
        stream = response.iter_raw()
        assert next(stream).startswith(b"data:")
        with connection(user["id"]) as db:
            db.execute("UPDATE code_library SET archived=true WHERE id=%s", (entry["id"],))
        with pytest.raises(Exception):
            for _ in stream:
                pass
    assert time.monotonic() - started < 5


def test_paired_preview_forwards_only_its_own_cookies(code_runtime):
    client, _ = account()
    device = client.post("/api/devices", json={"name": "Preview", "capabilities": ["tasks", "artifacts"]}).json()
    path = "/api/devices/" + device["id"] + "/data-access"
    assert client.put(path, json={"areas": ["code", "tasks", "artifacts"], "revision": client.get(path).json()["revision"]}).status_code == 200
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    entry, _ = project(client)
    base = "/bridge/code-library/" + entry["id"]
    assert native.post(base + "/runtime/create", json={"entry_revision": 1}).status_code == 200
    code_runtime.calls.clear()
    response = native.get(base + "/preview/src/main.js", headers={"X-Lumen-App-Cookie": "app=1", "Range": "bytes=0-1"})
    assert response.status_code == 200, response.text
    call = code_runtime.calls[-1]
    assert call["path"] == "preview/src/main.js" and call["headers"]["range"] == "bytes=0-1"
    assert call["headers"].get_all("cookie") == ["app=1"]
    assert native.get(base + "/preview/").status_code == 200 and code_runtime.calls[-1]["path"] == "preview/"
    denied = native.get(base + "/preview/", headers={"Cookie": "lumen_session=x"})
    assert denied.status_code == 403 and denied.json()["detail"] == "Die Vorschau benötigt einen eigenen Browserbereich."
    assert client.get(base + "/preview/").status_code == 401


def test_paired_folder_import_is_revision_bound_and_never_replaces(code_runtime):
    client, user = account()
    device = client.post("/api/devices", json={"name": "Import", "capabilities": ["tasks", "artifacts"]}).json()
    path = "/api/devices/" + device["id"] + "/data-access"
    assert client.put(path, json={"areas": ["code", "tasks", "artifacts"], "revision": client.get(path).json()["revision"]}).status_code == 200
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    entry, _ = project(client)
    url = "/bridge/code-library/" + entry["id"] + "/runtime/import"
    archive = b"synthetic tar " * 4096
    assert native.post(url, content=archive).status_code == 422
    assert native.post(url + "?revision=2", content=archive).json()["detail"] == "Code-Projekt inzwischen geändert. Bitte neu laden."
    replies(code_runtime, **{"import": (400, {"detail": "Ungültiges Archiv."})})
    failed = native.post(url + "?revision=1", content=archive)
    assert failed.status_code == 400 and failed.json() == {"detail": "Ungültiges Archiv."}
    replies(code_runtime, **{"import": {"head": "e" * 40}})
    imported = native.post(url + "?revision=1", content=archive)
    assert imported.status_code == 200 and imported.json() == {"head": "e" * 40}, imported.text
    call = code_runtime.calls[-1]
    assert call["path"] == "import" and call["body"] == archive and call["head"] is None
    with connection(user["id"]) as db:
        assert db.execute("SELECT head FROM code_native_projects WHERE entry_id=%s", (entry["id"],)).fetchone()["head"] == "e" * 40
    again = native.post(url + "?revision=1", content=archive)
    assert again.status_code == 409 and "bereits angelegt" in again.json()["detail"]
    assert client.post("/api/code-library/" + entry["id"] + "/runtime/import?revision=1", content=archive).status_code in (404, 405)


def test_a_private_git_access_is_saved_after_the_clone_and_shows_up_nowhere(code_runtime, rust_server, tmp_path):
    person, other = account()[0], account()[0]
    token, remote = "glpat-" + uuid4().hex, "https://git.example.org/team/app.git"
    access = {"username": "kai", "token": token}

    def clone(client, **body):
        entry = rust_server.post("/api/code-library", headers=auth(client), json={"kind": "code", "title": "Private"}).json()
        return rust_server.post(f"/api/code-library/{entry['id']}/runtime/create", headers=auth(client),
                                json={"entry_revision": 1, "remote": remote, **body})

    def saved(client):
        return rust_server.get("/api/code-git-access", headers=auth(client)).json()["items"]

    def sent():
        return code_runtime.calls[-1]["body"]

    assert clone(person, access={"username": "kai", "token": "two\nlines"}).status_code == 400
    assert code_runtime.calls == []
    # Nothing is saved for a clone that did not work.
    code_runtime.reply = lambda method, path, body: (409, {"detail": "Das Repository wurde nicht geklont."})
    failed = clone(person, access=access)
    assert failed.status_code == 409 and token not in failed.text and saved(person) == []
    code_runtime.reply = lambda method, path, body: (200, {"head": HEAD})
    done = clone(person, access=access)
    assert done.status_code == 200 and token not in done.text, done.text
    assert sent() == {"remote": remote, "access": access}
    listed = rust_server.get("/api/code-git-access", headers=auth(person))
    assert listed.json() == {"items": [{"origin": "https://git.example.org", "username": "kai"}]} and token not in listed.text
    with connection() as db:
        rows = db.execute("SELECT config_cipher FROM code_git_access").fetchall()
    assert len(rows) == 1 and token not in rows[0]["config_cipher"]
    # The next clone from that host uses it; another person and another host get nothing.
    assert clone(person).status_code == 200 and sent()["access"] == access
    assert clone(other).status_code == 200 and sent()["access"] is None and saved(other) == []
    assert clone(person, remote="https://git.example.net/team/app.git").status_code == 200 and sent()["access"] is None
    host = {"origin": "https://git.example.org"}
    assert rust_server.request("DELETE", "/api/code-git-access", headers=auth(other), json=host).status_code == 200
    assert len(saved(person)) == 1
    assert rust_server.request("DELETE", "/api/code-git-access", headers=auth(person), json=host).json() == {"ok": True}
    assert saved(person) == [] and clone(person).status_code == 200 and sent()["access"] is None
    assert token not in (tmp_path / "rust.log").read_text()
