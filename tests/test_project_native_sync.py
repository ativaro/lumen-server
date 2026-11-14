import os
from uuid import uuid4
import sys
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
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
    device = owner.post("/api/devices", json=dict(name="Projects", capabilities=["projects", "notes"])).json()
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
    assert sync.read_state(a)['all_projects'] is True
    later=a.create('Created after enabling all projects',notes='Automatic project binding',resources=[])
    sync.synchronize(a);sync.synchronize(b)
    assert b.get(later)['notes']=='Automatic project binding'
    sync.configure(a,True,all_projects=False)
    local_only=a.create('Explicitly local',notes='Not selected',resources=[])
    sync.synchronize(a)
    assert local_only not in sync.read_state(a)['projects']
    assert owner.get('/api/projects/'+sync.identity(local_only)).status_code==404
    sync.configure(a,True,all_projects=True)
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
    created = owner.post("/api/project-collections", json={"id": str(uuid4()), "title": "Created in web"}).json()
    sync.synchronize(a)
    sync.synchronize(b)
    assert a.get(created["id"].replace("-", ""))["title"] == "Created in web"
    projects.update(task, status="done")
    sync.synchronize(a)
    sync.synchronize(b)
    assert Projects(b).get(task)["status"] == "done"
    # References are links to originals. Their independent revisions survive offline edits.
    note_ids = [str(uuid4()) for _ in range(3)]
    for note_id in note_ids:
        assert client.post('/bridge/notes/' + note_id, json=dict(revision=0, title='Reference', body='Original')).status_code == 200
    links = [dict(kind='note', resource_id=n) for n in note_ids]
    a.update(root, server_links=[links[0]])
    sync.synchronize(a); sync.synchronize(b)
    assert b.get(root)['server_links'] == [links[0]]
    assert a.get(root)['resources'] == []
    a.update(root, server_links=[links[0], links[1]])
    b.update(root, server_links=[links[0], links[2]])
    sync.synchronize(b)
    result = sync.synchronize(a)
    conflict = 'links:' + space
    assert conflict in result['conflicts']
    assert a.get(root)['server_links'] == [links[0], links[1]]
    sync.resolve(a, conflict, False)
    sync.synchronize(a)
    assert a.get(root)['server_links'] == sync.normalized_links([links[0], links[2]])
    a.update(root, server_links=[])
    sync.synchronize(a); sync.synchronize(b)
    assert b.get(root)['server_links'] == []
    assert all(client.get('/bridge/notes/' + n).json()['body'] == 'Original' for n in note_ids)
    # Source runs and automations are not copied or started.
    assert Projects(b).runs(task) == []

    # Archiving is project metadata, not deleting referenced originals.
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
