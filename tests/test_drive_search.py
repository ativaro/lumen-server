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
    assert set(result[0]) == {"id", "name", "mime", "size", "version", "folder_id", "updated"}
    response = desktop.get("/bridge/drive/search", params={"query": "100%_öl"})
    assert response.status_code == 200 and response.json() == result
    assert len(desktop.get("/bridge/drive/search", params={"query": "Rechnung"}).json()) == 2
    assert denied.get("/bridge/drive/search").status_code == 403
    assert (
        desktop.get("/bridge/drive/search", params={"workspace": str(other["workspace_id"])}).status_code
        == 403
    )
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
