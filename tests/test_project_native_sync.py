import os
import sys
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from server.app import app
from test_auth import account


def test_native_projects_create_edit_offline_conflicts_and_reverse(isolated_database, tmp_path, monkeypatch):
    source = Path(
        os.environ.get("LUMEN_DESKTOP_SOURCE", Path(__file__).resolve().parents[2] / "lumen-search-qml/files")
    )
    if not (source / "projects_sync.py").exists():
        pytest.skip("Native project source required")
    monkeypatch.syspath_prepend(str(source))
    if os.environ.get("LUMEN_NATIVE_SITE"):
        sys.path.append(os.environ["LUMEN_NATIVE_SITE"])
    pytest.importorskip("gi")
    from tools_data import Library
    from projects_data import Projects
    import projects_sync as sync
    import lumen_connect

    owner, user = account()
    device = owner.post("/api/devices", json=dict(name="Projects", capabilities=["projects"])).json()
    client = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})

    def request(config, path, body=None):
        response = client.get(path) if body is None else client.post(path, json=body)
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(
        lumen_connect, "read_config", lambda: dict(server="https://test.invalid", token=device["token"])
    )
    monkeypatch.setattr(lumen_connect, "request", request)
    a, b = [Library("workbench", tmp_path / str(i)) for i in range(2)]
    projects = Projects(a)
    Projects(b)
    root = a.create("Native project", notes="Root notes", resources=[])
    initiative = projects.add(root, "", "Initiative", "initiative", notes="Plan")
    task = projects.add(root, initiative, "Task", notes="Details")
    sync.configure(a, True, all_projects=True)
    sync.configure(b, True)
    sync.synchronize(a)
    sync.synchronize(b)
    assert b.get(root)["notes"] == "Root notes"
    assert Projects(b).get(task)["notes"] == "Details"
    space = sync.identity(root)
    api = "/api/projects/" + space
    remote = owner.get(api).json()["project"]
    assert remote["notes"] == "Root notes"
    a.update(root, notes="Offline local")
    assert (
        owner.put(
            api + "/items/" + space,
            json=dict(revision=remote["revision"], title="Web title", notes="Web edit"),
        ).status_code
        == 200
    )
    assert sync.synchronize(a)["conflicts"] == [space]
    assert a.get(root)["notes"] == "Offline local"
    sync.resolve(a, space, False)
    sync.synchronize(a)
    sync.synchronize(b)
    assert a.get(root)["notes"] == b.get(root)["notes"] == "Web edit"
    assert a.get(root)["title"] == "Web title"
    created = owner.post("/api/workspaces", json={"title": "Created in web"}).json()
    sync.synchronize(a)
    sync.synchronize(b)
    assert a.get(created["id"].replace("-", ""))["title"] == "Created in web"
    projects.update(task, status="done")
    sync.synchronize(a)
    sync.synchronize(b)
    assert Projects(b).get(task)["status"] == "done"
    # Source runs and automations are not copied or started.
    assert Projects(b).runs(task) == []

    # Archiving is project metadata, not deleting the workspace or its files.
    a.archive(root, True)
    sync.synchronize(a)
    sync.synchronize(b)
    assert b.get(root)["_archived"]
    a.archive(root, False)
    sync.synchronize(a)
    sync.synchronize(b)
    assert not b.get(root)["_archived"]
    with pytest.raises(ValueError, match="Lumen Server"):
        projects.begin_run(task, {})
