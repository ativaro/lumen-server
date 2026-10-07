"""Actual native notebook adapter against ASGI + PostgreSQL, synthetic data only."""

import os
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from server.app import app
from test_auth import account


def test_native_notebooks_and_web_collections(isolated_database, tmp_path, monkeypatch):
    source = Path(
        os.environ.get("LUMEN_DESKTOP_SOURCE", Path(__file__).resolve().parents[2] / "lumen-search-qml/files")
    )
    if not (source / "wissen_sync_folders.py").exists():
        pytest.skip("Native collection adapter source required")
    monkeypatch.syspath_prepend(str(source))
    # Optional native runtime path; only needed for the real Gio-backed adapter.
    if os.environ.get("LUMEN_NATIVE_SITE"):
        import sys
        sys.path.append(os.environ["LUMEN_NATIVE_SITE"])
    pytest.importorskip("gi")
    from lumen_store import Store
    from wissen_data import Notebook
    import wissen_sync as sync
    import lumen_connect

    owner, user = account()
    device = owner.post("/api/devices", json=dict(name="Synthetic notebook", capabilities=["notes"])).json()
    client = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})

    def request(config, path, body=None):
        response = client.get(path) if body is None else client.post(path, json=body)
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(
        lumen_connect, "read_config", lambda: dict(server="https://test.invalid", token=device["token"])
    )
    monkeypatch.setattr(lumen_connect, "request", request)
    books = [Notebook(Store(tmp_path / f"s{i}"), tmp_path / f"n{i}", create=True) for i in range(2)]
    for book in books:
        sync.sync_config(book, sync.scope(book, lumen_connect.read_config()), True)
    a, b = books
    a.create_collection("Desktop Empty")
    original = a.create("Desktop note", "Body", folder="Desktop Empty")
    sync.sync(a)
    sync.sync(b)
    assert (b.root / "Desktop Empty").is_dir()
    assert b.scan()["notes"][0]["note_id"] == a.read(original["path"])["note_id"]
    route = "/api/note-collections?workspace=" + str(user["workspace_id"])
    owner.post(route, json={"collection": "Web Empty"})
    response = owner.patch(route, json=dict(collection="Desktop Empty", target="Renamed"))
    assert response.status_code == 200, response.text
    sync.sync(a)
    sync.sync(b)
    for book in books:
        assert (book.root / "Web Empty").is_dir()
        assert not (book.root / "Desktop Empty").exists()
        assert book.scan()["notes"][0]["path"].startswith("Renamed/")
    owner.request("DELETE", route, json={"collection": "Web Empty"})
    sync.sync(a)
    sync.sync(b)
    assert not (a.root / "Web Empty").exists() and not (b.root / "Web Empty").exists()
    web = owner.post(
        "/api/documents",
        json=dict(
            workspace_id=str(user["workspace_id"]), title="Web new", body="Reverse", collection="From web"
        ),
    ).json()
    sync.sync(a)
    sync.sync(b)
    for book in books:
        assert any(n["note_id"] == web["id"] for n in book.scan()["notes"])
