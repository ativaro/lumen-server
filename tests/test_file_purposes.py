import hashlib
import pytest
from uuid import uuid4
from pathlib import Path
from fastapi.testclient import TestClient
from test_auth import account
from gateway_app import app
from database import connection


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
    query = {}
    assert owner.get("/api/files", params=query).json() == []
    found = owner.get("/api/search", params={**query, "q": "Gedächtnis"}).json()["groups"]
    assert [group["hits"] for group in found] == [[]] * 4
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


@pytest.fixture
def old_file_schema(monkeypatch,request):
    import database
    def legacy_schema():
        with connection() as db:
            db.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY)')
            for path in sorted((Path(__file__).parents[1]/'server/migrations').glob('*.sql')):
                if path.name>='057':break
                db.execute(path.read_text())
                db.execute('INSERT INTO schema_migrations VALUES(%s)',(path.name,))
    with monkeypatch.context() as setup:
        setup.setattr(database,'migrate',legacy_schema)
        request.getfixturevalue('isolated_database')


def test_native_migration_refuses_an_installation_before_the_ownership_cutover(old_file_schema):
    """A pre-cutover schema is not migrated natively and keeps its rows; the cutover was Python's."""
    import os
    import subprocess
    from database import database_url
    from native_worker import binary

    with connection() as db:
        before = db.execute("SELECT count(*) n FROM schema_migrations").fetchone()["n"]
    result = subprocess.run([str(binary()), "migrate"], capture_output=True, text=True, timeout=600,
                            env={**os.environ, "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"])})
    assert result.returncode != 0 and "predates the ownership cut-over" in result.stderr
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM schema_migrations").fetchone()["n"] == before
        assert db.execute("SELECT to_regclass('workspaces') IS NOT NULL ok").fetchone()["ok"]
