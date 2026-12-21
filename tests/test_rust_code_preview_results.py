"""Native confirmed Code results: targets, reviewed-file ETag, device grants and exactly-once writes."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4, uuid5

import pytest

from database import connection
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")
HEAD = "b" * 40
SHA = "c" * 64
LENGTH = "Titel oder Inhalt überschreiten die unterstützte Länge der Ziel-App. Der vollständige Inhalt bleibt im Code-Projekt."


@pytest.fixture
def runner(monkeypatch):
    """A synthetic runtime that serves one reviewed file with a fixed ETag."""
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append(dict(path=self.path, headers={k.lower(): v for k, v in self.headers.items()}))
            found = parse_qs(urlsplit(self.path).query).get("path") == ["src/result.md"]
            self.send_response(200 if found else 404)
            if found:
                self.send_header("etag", SHA)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", "t" * 40)
    try:
        yield calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def prepare(folder=True):
    client, user = account()
    entry = client.post("/api/code-library", json=dict(kind="code", title="Result source")).json()
    if folder:
        with connection() as db:
            db.execute("INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s)", (entry["id"], user["id"], HEAD))
    project = client.post("/api/project-collections", json={"id": str(uuid4()), "title": "Result project"}).json()
    return client, user, "/api/code-library/" + entry["id"] + "/runtime", entry["id"], project["id"]


def count(sql, *args):
    with connection() as db:
        return db.execute(sql, args).fetchone()["n"]


def test_targets_list_writable_projects(runner, rust_server):
    client, _, base, _, project = prepare()
    archived = client.post("/api/project-collections", json={"id": str(uuid4()), "title": "Archived"}).json()
    client.post("/api/project-collections", json={"id": str(uuid4()), "title": "another"})
    with connection() as db:
        db.execute("UPDATE project_collections SET archived=true WHERE id=%s", (archived["id"],))
    response = client.get(base + "/targets")
    assert response.status_code == 200, response.text
    assert [item["title"] for item in response.json()["items"]] == ["another", "Result project"]
    assert response.json()["items"][1] == {"id": project, "title": "Result project"}
    stranger, _ = account()
    assert stranger.get(base + "/targets").status_code == 404
    assert client.get("/api/code-library/not-a-uuid/runtime/targets").status_code == 422


def test_note_result_is_written_once_with_python_operation_id(runner, rust_server):
    client, _, base, entry, _ = prepare()
    operation = str(uuid4())
    body = {"operation_id": operation, "kind": "note", "title": "Reviewed result", "body": "Inhalt #thema",
            "path": "src/result.md", "sha256": SHA}
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: client.post(base + "/result", json=body), range(2)))
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    items = [r.json()["item"] for r in responses]
    assert items[0]["id"] == items[1]["id"] and responses[0].json()["kind"] == "note"
    assert items[0]["tags"] == ["thema"] and "data_owner" not in items[0]
    assert client.post(base + "/result", json=body).json()["item"]["id"] == items[0]["id"]
    expected = uuid5(UUID(entry), operation)
    assert count("SELECT count(*) n FROM note_receipts WHERE operation_id=%s", expected) == 1
    assert count("SELECT count(*) n FROM documents WHERE title='Reviewed result' AND ai_override IS false") == 1
    assert runner[-1]["path"].endswith("/" + entry + "/file?path=src%2Fresult.md")
    assert runner[-1]["headers"]["x-lumen-code-head"] == HEAD
    assert runner[-1]["headers"]["authorization"] == "Bearer " + "t" * 40
    changed = client.post(base + "/result", json={**body, "operation_id": str(uuid4()), "sha256": "d" * 64})
    assert changed.status_code == 409 and changed.json()["detail"].startswith("Die Projektdatei wurde geändert")
    missing = client.post(base + "/result", json={**body, "operation_id": str(uuid4()), "path": "src/other.md"})
    assert missing.status_code == 409
    reused = client.post(base + "/result", json={**body, "title": "Different"})
    assert reused.status_code == 409
    assert count("SELECT count(*) n FROM documents WHERE kind='note'") == 1
    for invalid in ({**body, "sha256": "C" * 64}, {**body, "extra": 1}, {k: v for k, v in body.items() if k != "path"},
                    {**body, "kind": "memory"}, {**body, "title": ""}):
        assert client.post(base + "/result", json=invalid).status_code == 422
    long = client.post(base + "/result", json={**body, "operation_id": str(uuid4()), "title": "x" * 201})
    assert long.status_code == 422 and long.json()["detail"] == LENGTH


def test_result_requires_project_folder(runner, rust_server):
    client, _, base, _, _ = prepare(folder=False)
    response = client.post(base + "/result", json={"operation_id": str(uuid4()), "kind": "note", "title": "T", "body": "",
                                                   "path": "src/result.md", "sha256": SHA})
    assert response.status_code == 409 and response.json()["detail"] == "Der Projektordner wurde noch nicht angelegt."
    assert not runner


def test_task_app_result_is_created_once(runner, rust_server):
    client, _, base, entry, project = prepare()
    operation = str(uuid4())
    body = {"operation_id": operation, "kind": "task", "title": "  Follow up  ", "body": "Notes from the app"}
    missing = client.post(base + "/app-result", json=body)
    assert missing.status_code == 422 and missing.json()["detail"] == "Bitte ein Projekt für die Aufgabe auswählen."
    body["project_id"] = project
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: client.post(base + "/app-result", json=body), range(2)))
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    item = responses[0].json()["item"]
    assert responses[0].json()["kind"] == "task" and item["id"] == str(uuid5(UUID(entry), operation))
    assert item["title"] == "Follow up" and item["notes"] == "Notes from the app"
    assert client.post(base + "/app-result", json=body).json()["item"]["id"] == item["id"]
    assert count("SELECT count(*) n FROM project_items WHERE project_id=%s AND kind='manual'", project) == 1
    assert client.post(base + "/app-result", json={**body, "body": "Changed"}).status_code == 409
    for value in ({**body, "operation_id": str(uuid4()), "title": "x" * 161}, {**body, "operation_id": str(uuid4()), "body": "x" * 12001}):
        response = client.post(base + "/app-result", json=value)
        assert response.status_code == 422 and response.json()["detail"] == LENGTH
    assert client.post(base + "/app-result", json={**body, "path": "x", "sha256": SHA}).status_code == 422
    assert not runner


def test_a_task_from_a_result_makes_the_project_foreign(runner, rust_server):
    client, _, base, _, project = prepare()
    mark = "SELECT holds_foreign AS n FROM project_collections WHERE id=%s"
    assert count(mark, project) is False
    body = {"operation_id": str(uuid4()), "kind": "task", "title": "Follow up", "body": "Text of an app", "project_id": project}
    response = client.post(base + "/app-result", json=body)
    assert response.status_code == 200, response.text
    assert count(mark, project) is True


def test_bridge_targets_and_app_result_follow_device_grants(runner, rust_server):
    client, _, _, entry, project = prepare()
    paired = client.post("/api/devices", json={"name": "Synthetic Code device", "capabilities": ["tasks", "artifacts"]}).json()
    grant = "/api/devices/" + paired["id"] + "/data-access"

    def areas(*names):
        assert client.put(grant, json={"areas": list(names), "revision": client.get(grant).json()["revision"]}).status_code == 200

    native = {"Authorization": "Bearer " + paired["token"]}
    base = "/bridge/code-library/" + entry + "/runtime"
    note = {"operation_id": str(uuid4()), "kind": "note", "title": "From the device", "body": "Body"}
    areas("code", "tasks", "artifacts")
    denied = rust_server.post(base + "/app-result", headers=native, json=note)
    assert denied.status_code == 403 and denied.json()["detail"] == "Bitte die Gerätefreigabe für diese Lumen-App erteilen."
    assert rust_server.get(base + "/targets", headers=native).status_code == 403
    assert count("SELECT count(*) n FROM documents WHERE kind='note'") == 0
    areas("code", "tasks", "artifacts", "notes", "projects")
    targets = rust_server.get(base + "/targets", headers=native)
    assert targets.status_code == 200 and [i["id"] for i in targets.json()["items"]] == [project]
    saved = rust_server.post(base + "/app-result", headers=native, json=note)
    assert saved.status_code == 200, saved.text
    assert rust_server.post(base + "/app-result", headers=native, json=note).json()["item"]["id"] == saved.json()["item"]["id"]
    assert count("SELECT count(*) n FROM documents WHERE kind='note'") == 1
    assert rust_server.post(base + "/app-result", json=note).status_code == 401
    areas("tasks", "artifacts", "notes")
    assert rust_server.post(base + "/app-result", headers=native, json=note).status_code == 403
