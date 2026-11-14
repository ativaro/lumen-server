from database import DataOwner
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from test_auth import account
from rust_tool_fixture import drive_tools as drive_tools, running as drive_task, invoke as drive_invoke, receipt
import native_tool
from test_project_sync import paired
import tool_dispatch as tools
from database import connection
from file_fixtures import immutable_file


def test_drive_search_shared_by_assistant_and_paired_desktop(monkeypatch, tmp_path, isolated_database, drive_tools):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    _, other = account()
    desktop, device = paired(owner, ["drive", "tasks"])
    denied, _ = paired(owner, ["artifacts", "tasks"])

    def create(name, who=user, **kwargs):
        return immutable_file(uuid4(), DataOwner(who['id']), who, name, b"never disclose this body", **kwargs)

    visible = create("Rechnung 100%_Öl.txt")
    create("Rechnung 100abÖl.txt")
    create("Rechnung intern.txt", purpose="context")
    create("Rechnung fremd.txt", other)
    trashed = create("Rechnung Papierkorb.txt")
    old = create("Rechnung alte Version.txt")
    folder = owner.post(
        "/api/file-folders", params={}, json={"name": "Archiv"}
    ).json()
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (folder["id"], visible["id"]))
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (trashed["id"],))
        db.execute("UPDATE files SET current=false WHERE id=%s", (old["id"],))
    task = drive_task(owner, user, device["id"])
    names = {row["name"] for row in tools.catalogue(task)}
    assert "lumen_drive_search" in names and "lumen_files_search" not in names
    result = drive_invoke(task, "lumen_drive_search", {"query": "100%_öl"})
    assert [row["id"] for row in result] == [str(visible["id"])]
    assert set(result[0]) == {"id", "name", "mime", "size", "version", "revision", "folder_id", "updated", "open_url", "download_url", "matches"}
    response = desktop.get("/bridge/drive/search", params={"query": "100%_öl"})
    assert response.status_code == 200 and response.json() == result
    assert len(desktop.get("/bridge/drive/search", params={"query": "Rechnung"}).json()) == 2
    assert denied.get("/bridge/drive/search").status_code == 403
    for params in ({"offset": -1}, {"offset": 5001}, {"query": "x" * 201}):
        assert desktop.get("/bridge/drive/search", params=params).status_code == 422
        with pytest.raises(HTTPException) as invalid:
            drive_invoke(task, "lumen_drive_search", params)
        assert invalid.value.status_code == 422
    # Paginate the same stable order through both public entry points.
    for i in range(51):
        create(f"Page {i:02d}.txt")
    # The tool body's own page; the dispatcher shortens long answers for the model.
    page = {"query": "Page"}
    first = native_tool.execute(task, "lumen_drive_search", page, receipt(task, "lumen_drive_search", page))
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
        drive_invoke(task, "lumen_drive_search", {})


def test_drive_links_open_existing_reader_without_granting_access(monkeypatch, tmp_path, isolated_database, drive_tools):
    from fastapi.testclient import TestClient
    from gateway_app import app
    import paired_mcp as mcp
    from paired_mcp import token_user

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, _ = account()
    _, device = paired(owner, ["drive", "tasks"])
    pdf = immutable_file(uuid4(), DataOwner(user['id']), user, "Grize.pdf",
                         b"%PDF-1.7\nSynthetic PDF fixture", mime="application/pdf")
    task = drive_task(owner, user)
    rows = drive_invoke(task, "lumen_drive_search", {"query": "Grize"})
    assert len(rows) == 1
    row = rows[0]
    identity = str(pdf["id"])
    assert row["open_url"] == f"/?app=reader&file={identity}"
    assert row["download_url"] == f"/api/files/{identity}/content"
    assert drive_invoke(task, "lumen_files_search", {"query": "Grize"}) == rows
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
    # The earlier run named the trashed file, so its next step is refused; a new run finds nothing.
    with pytest.raises(HTTPException):
        drive_invoke(task, "lumen_drive_search", {"query": "Grize"})
    assert drive_invoke(drive_task(owner, user), "lumen_drive_search", {"query": "Grize"}) == []
    # Owners retain the existing ability to download their own trashed versions.
    assert stranger.get(row["download_url"]).status_code == 404


