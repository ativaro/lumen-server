from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from test_auth import account
from test_assistant_tools import task_for
from test_project_sync import paired
from server import assistant_tools as tools
from server.db import connection
from server.files import immutable_file


def test_drive_search_shared_by_assistant_and_paired_desktop(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    _, other = account()
    desktop, device = paired(owner, ["drive", "tasks"])
    denied, _ = paired(owner, ["artifacts", "tasks"])
    workspace = user["workspace_id"]

    def create(name, who=user, **kwargs):
        return immutable_file(uuid4(), who["workspace_id"], who, name, b"never disclose this body", **kwargs)

    visible = create("Rechnung 100%_Öl.txt")
    create("Rechnung 100abÖl.txt")
    create("Rechnung intern.txt", purpose="context")
    create("Rechnung fremd.txt", other)
    trashed = create("Rechnung Papierkorb.txt")
    old = create("Rechnung alte Version.txt")
    folder = owner.post(
        "/api/file-folders", params={"workspace": str(workspace)}, json={"name": "Archiv"}
    ).json()
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (folder["id"], visible["id"]))
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (trashed["id"],))
        db.execute("UPDATE files SET current=false WHERE id=%s", (old["id"],))
    task = task_for(user)
    task["tool_device_id"] = device["id"]
    names = {row["name"] for row in tools.catalogue(task)}
    assert "lumen_drive_search" in names and "lumen_files_search" not in names
    result = tools.invoke(task, "lumen_drive_search", {"query": "100%_öl"}, uuid4())
    assert [row["id"] for row in result] == [str(visible["id"])]
    assert set(result[0]) == {"id", "name", "mime", "size", "version", "folder_id", "updated", "open_url", "download_url"}
    response = desktop.get("/bridge/drive/search", params={"query": "100%_öl"})
    assert response.status_code == 200 and response.json() == result
    assert len(desktop.get("/bridge/drive/search", params={"query": "Rechnung"}).json()) == 2
    assert denied.get("/bridge/drive/search").status_code == 403
    # Legacy query parameters cannot select another account's Drive.
    response = desktop.get("/bridge/drive/search", params={"workspace": str(other["workspace_id"]), "query": "100%_öl"})
    assert response.status_code == 200 and response.json() == result
    for params in ({"offset": -1}, {"offset": 5001}, {"query": "x" * 201}):
        assert desktop.get("/bridge/drive/search", params=params).status_code == 422
        with pytest.raises(ValidationError):
            tools.invoke(task, "lumen_drive_search", params, uuid4())
    with pytest.raises(ValidationError):
        tools.invoke(task, "lumen_drive_search", {"workspace": str(other["workspace_id"])}, uuid4())
    # Paginate the same stable order through both public entry points.
    for i in range(51):
        create(f"Page {i:02d}.txt")
    first = tools.invoke(task, "lumen_drive_search", {"query": "Page"}, uuid4())
    second = desktop.get("/bridge/drive/search", params={"query": "Page", "offset": 50}).json()
    assert len(first) == 50 and len(second) == 1
    assert len({r["id"] for r in first + second}) == 51
    # Rights are checked again after discovery, without caching permission grants.
    with connection() as db:
        db.execute(
            "UPDATE devices SET capabilities=ARRAY['tasks']::text[] WHERE id=%s", (UUID(device["id"]),)
        )
    assert desktop.get("/bridge/drive/search").status_code == 403
    with pytest.raises(HTTPException):
        tools.invoke(task, "lumen_drive_search", {}, uuid4())


def test_drive_links_open_existing_reader_without_granting_access(monkeypatch, tmp_path, isolated_database):
    from fastapi.testclient import TestClient
    from server.app import app
    from server import mcp
    from server.devices import token_user

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, _ = account()
    _, device = paired(owner, ["drive", "tasks"])
    pdf = immutable_file(uuid4(), user["workspace_id"], user, "Grize.pdf",
                         b"%PDF-1.7\nSynthetic PDF fixture", mime="application/pdf")
    task = task_for(user)
    rows = tools.invoke(task, "lumen_drive_search", {"query": "Grize"}, uuid4())
    assert len(rows) == 1
    row = rows[0]
    identity = str(pdf["id"])
    assert row["open_url"] == f"/?app=reader&file={identity}"
    assert row["download_url"] == f"/api/files/{identity}/content"
    assert tools.invoke(task, "lumen_files_search", {"query": "Grize"}, uuid4()) == rows
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        assert mcp.lumen_server_read("lumen_drive_search", {"query": "Grize"})["result"] == rows
    finally:
        mcp.caller.reset(marker)
    # Following a link checks the current session and file ACL, not possession of the URL.
    for url in (f"/api/files/{identity}", row["download_url"]):
        assert owner.get(url).status_code == 200
        assert stranger.get(url).status_code == 404
        assert TestClient(app).get(url).status_code == 401
    assert owner.get(row["download_url"]).content == b"%PDF-1.7\nSynthetic PDF fixture"
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (pdf["id"],))
    assert tools.invoke(task, "lumen_drive_search", {"query": "Grize"}, uuid4()) == []
    # Owners retain the existing ability to download their own trashed versions.
    assert stranger.get(row["download_url"]).status_code == 404


def test_drive_links_available_through_native_engine_mcp(monkeypatch, tmp_path, isolated_database):
    import json
    from server import native_tools
    from test_native_tools import running, rpc

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    file = immutable_file(uuid4(), user["workspace_id"], user, "Native link.pdf", b"%PDF-1.7", mime="application/pdf")
    _, device = paired(client, ["tasks", "drive", "artifacts"])
    task = running(client, user)
    task["tool_device_id"] = device["id"]
    with native_tools.binding(task, lambda: None) as native:
        names = {row["name"] for row in rpc(native, "tools/list").json()["result"]["tools"]}
        assert {"lumen_drive_search", "lumen_files_search"} <= names
        for n, name in enumerate(("lumen_drive_search", "lumen_files_search"), 2):
            result = rpc(native, "tools/call", dict(name=name, arguments={"query": "Native link"}), n).json()["result"]
            assert not result.get("isError")
            rows = json.loads(result["content"][0]["text"])
            assert len(rows) == 1 and rows[0]["open_url"] == f"/?app=reader&file={file['id']}"
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY['tasks']::text[] WHERE id=%s", (UUID(device["id"]),))
        denied = rpc(native, "tools/call", dict(name="lumen_drive_search", arguments={}), 4).json()["result"]
        assert denied["isError"]
