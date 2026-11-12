"""Native project runtime operations: caller authority, entry fences and the runtime contract."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server import engine
from server.app import app
from server.db import connection
from test_auth import account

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
    monkeypatch.setattr(engine, "load_config", lambda *a: {"model": "synthetic/test", "provider": "synthetic"})
    monkeypatch.setattr(engine, "models", lambda **kw: [{"id": "synthetic/test", "name": "Test"}])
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
    assert client.head(base + "/info").status_code == 405
    for route, body, sent in [("open", {}, {"mode": None, "passive": True}), ("open", {"mode": "plan"}, {"mode": "plan", "passive": True}),
                              ("mode", {}, {"mode": "build"})]:
        code_runtime.calls.clear()
        assert client.post(base + "/" + route, json=body).status_code == 200
        call = code_runtime.calls[0]
        assert call["path"] == "open" and call["head"] == HEAD
        assert call["body"] == {"configuration": {"permission": {"*": "allow", "external_directory": "deny", "lumen_*": "ask"}}, **sent}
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
