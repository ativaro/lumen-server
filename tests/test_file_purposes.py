import hashlib
from uuid import uuid4, uuid5
from psycopg.types.json import Jsonb
from fastapi.testclient import TestClient
from test_auth import account
from server.app import app
from server.db import connection, migrate
from server.files import immutable_file


def test_app_files_stay_in_apps_and_explicit_copies_are_independent(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, _ = account()
    from test_storage import configure

    data_target = configure(owner, user, monkeypatch, tmp_path, "filesystem")
    assert owner.put("/api/storage/classes/data", json={"target_id": data_target}).status_code == 200
    device = owner.post(
        "/api/devices", json={"name": "Native", "capabilities": ["tasks", "artifacts", "notes"]}
    ).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    context = native.post(
        "/bridge/context-files/" + str(uuid4()), json={"name": "Gedächtnis", "text": "Private context"}
    ).json()
    assert context["purpose"] == "context"
    assert context["storage_target"] == "local-data"
    data = b"note attachment"
    checksum = hashlib.sha256(data).hexdigest()
    attachment = native.post("/bridge/notes/assets/" + checksum, content=data).json()
    assert attachment["purpose"] == "note_asset"
    query = {"workspace": str(user["workspace_id"])}
    assert owner.get("/api/files", params=query).json() == []
    assert owner.get("/api/search", params={**query, "q": "Gedächtnis"}).json() == []
    for item in (context, attachment):
        path = "/api/files/" + item["id"]
        assert owner.get(path + "/content").status_code == 200
        assert owner.patch(path, json={"name": "bad", "revision": 1}).status_code == 409
        assert owner.put(path + "/favorite", json={"favorite": True}).status_code == 409
        assert stranger.post(path + "/save", json={}).status_code == 404
    saved = owner.post("/api/files/" + context["id"] + "/save", json={})
    assert saved.status_code == 200, saved.text
    saved = saved.json()
    assert saved["purpose"] == "user" and saved["saved_from"] == context["id"]
    assert saved["storage_target"] == data_target
    assert saved["id"] != context["id"]
    assert owner.post("/api/files/" + context["id"] + "/save", json={}).json()["id"] == saved["id"]
    assert [r["id"] for r in owner.get("/api/files", params=query).json()] == [saved["id"]]
    assert (
        owner.patch(
            "/api/files/" + saved["id"], json={"name": "My document.txt", "revision": 1, "trashed": True}
        ).status_code
        == 200
    )
    assert owner.get("/api/files/" + context["id"] + "/content").content == b"Private context"
    assert native.get("/bridge/notes/assets/" + checksum).content == data
    usage = owner.get("/api/files-storage", params=query).json()
    assert usage["files"] == len(b"Private context")
    assert usage["application"] == len(b"Private context") + len(data)
    assert usage["used"] == usage["files"] + usage["application"]
    memory = owner.post(
        "/api/documents",
        json={
            "workspace_id": str(user["workspace_id"]),
            "kind": "memory",
            "title": "My memory",
            "body": "Private fact",
        },
    ).json()
    export = owner.get("/api/documents/" + memory["id"] + "/export")
    assert export.status_code == 200 and b"Private fact" in export.content
    assert "attachment" in export.headers["content-disposition"]
    assert stranger.get("/api/documents/" + memory["id"] + "/export").status_code == 404
    assert owner.get("/api/files", params=query).json() == []


def test_migration_uses_provenance_and_preserves_organized_or_ambiguous_files(
    monkeypatch, tmp_path, isolated_database
):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    workspace = user["workspace_id"]

    def file(name, identity=None, body=b"content"):
        return immutable_file(identity or uuid4(), workspace, user, name, body)

    automatic = file("Report.md")
    organized = file("Edited report.md")
    ambiguous = file("Gedächtnis · internal-looking.txt")
    for row in (automatic, organized):
        task = owner.post(
            "/api/tasks",
            json={
                "workspace_id": str(workspace),
                "prompt": "Report",
                "kind": "summary",
                "idempotency_key": str(uuid4()),
            },
        ).json()
        with connection() as db:
            db.execute("UPDATE tasks SET artifact_id=%s WHERE id=%s", (row["id"], task["id"]))
    owner.patch("/api/files/" + str(organized["id"]), json={"name": "User name.md", "revision": 1})
    content = b"asset"
    checksum = hashlib.sha256(content).hexdigest()
    asset = file("Notizanhang-" + checksum, uuid5(workspace, "note-asset:" + checksum), content)
    note = owner.post(
        "/api/documents", json={"workspace_id": str(workspace), "title": "Note", "kind": "note"}
    ).json()
    with connection() as db:
        db.execute(
            "UPDATE documents SET note_assets=%s WHERE id=%s",
            (Jsonb([{"path": "attachments/" + checksum + ".bin", "sha256": checksum}]), note["id"]),
        )
        db.execute("ALTER TABLE files DROP COLUMN purpose")
        db.execute("ALTER TABLE files DROP COLUMN saved_from")
        db.execute(
            "CREATE UNIQUE INDEX files_current_name ON files(workspace_id,coalesce(folder_id,'00000000-0000-0000-0000-000000000000'::uuid),name) WHERE current AND NOT trashed"
        )
        db.execute("DELETE FROM storage_classes WHERE name='app_data'")
        db.execute("DELETE FROM schema_migrations WHERE version='057_file_purposes.sql'")
    migrate()
    for row, purpose in (
        (automatic, "task_result"),
        (organized, "user"),
        (ambiguous, "user"),
        (asset, "note_asset"),
    ):
        response = owner.get("/api/files/" + str(row["id"]))
        assert response.json()["purpose"] == purpose
        assert owner.get("/api/files/" + str(row["id"]) + "/content").status_code == 200
    visible = owner.get("/api/files", params={"workspace": str(workspace)}).json()
    assert {r["id"] for r in visible} == {str(organized["id"]), str(ambiguous["id"])}


def test_cache_measurement_does_not_follow_links(monkeypatch, tmp_path):
    from server.files import cache_usage

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    user, workspace = uuid4(), uuid4()
    root = tmp_path / "engines" / str(user) / str(workspace) / "cache"
    root.mkdir(parents=True)
    (root / "cached").write_bytes(b"abc")
    external = tmp_path / "external"
    external.mkdir()
    (external / "secret").write_bytes(b"do not count")
    (root / "outside").symlink_to(external, target_is_directory=True)
    assert cache_usage(user, workspace) == 3
    assert cache_usage(uuid4(), workspace) == 0
