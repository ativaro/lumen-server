from uuid import uuid4

from test_auth import account
from test_project_sync import paired
from server.db import connection
from server.files import immutable_file


def shared_project(owner, reader, role='reader'):
    from test_account_sync import share
    destination = share(owner,reader,role)
    return dict(id=str(destination.project_id),data_owner=destination)


def create(client, title="Reference project"):
    result = client.post("/api/project-collections", json={"id": str(uuid4()), "title": title})
    assert result.status_code == 200, result.text
    return result.json()


def test_project_source_page_batches_note_reads_and_retains_source_rights(monkeypatch):
    from server.db import TimedCursor
    owner, user = account()
    _, stranger = account()
    project = create(owner)
    with connection() as db:
        for index in range(13):
            author = user if index < 12 else stranger
            identity = uuid4()
            db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note',%s,'private body')",
                       (identity, author['data_owner'], author['id'], 'Source '+str(index)))
            db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'note',%s)", (project['id'],identity))
    queries = []
    original = TimedCursor.execute

    def count(cursor, query, *args, **kwargs):
        if isinstance(query, str) and 'FROM documents' in query:
            queries.append(query)
        return original(cursor, query, *args, **kwargs)

    monkeypatch.setattr(TimedCursor, 'execute', count)
    response = owner.get('/api/project-collections/'+project['id'])
    assert response.status_code == 200
    links = response.json()['links']
    assert len(links) == 13 and sum(row['available'] for row in links) == 12
    assert 'private body' not in response.text and 'Source 12' not in response.text
    assert len(queries) == 1


def test_collections_reference_originals_and_recheck_permissions(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    reader, person = account()
    outsider, _ = account()
    with connection() as db:
        projects_before = db.execute("SELECT count(*) AS n FROM project_collections").fetchone()["n"]
    first, second = create(owner), create(owner, "Second project")
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM project_collections").fetchone()["n"] == projects_before+2
        assert db.execute("SELECT to_regclass('workspaces') AS name").fetchone()["name"] is None
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (first["id"], person["id"]))
    file = immutable_file(uuid4(), user["data_owner"], user, "Original.txt", b"Private file body")
    link = dict(kind="file", resource_id=str(file["id"]), revision=1)
    for project in (first, second):
        assert owner.post(f"/api/project-collections/{project['id']}/links", json=link).status_code == 200
    loaded = owner.get(f"/api/project-collections/{first['id']}").json()
    assert loaded["links"][0]["resource"]["title"] == "Original.txt"
    assert "Private file body" not in str(loaded)
    # Sharing a collection is not permission to read its linked source.
    visible = reader.get(f"/api/project-collections/{first['id']}").json()
    assert visible["links"][0]["resource"] is None and not visible["links"][0]["available"]
    assert outsider.get(f"/api/project-collections/{first['id']}").status_code == 404
    assert reader.post(f"/api/project-collections/{first['id']}/links", json={**link, "revision": 2}).status_code in (403, 404)
    assert owner.post(f"/api/project-collections/{first['id']}/links", json=link).status_code == 409
    removed = owner.request("DELETE", f"/api/project-collections/{first['id']}/links", json={**link, "revision": 2})
    assert removed.status_code == 200
    assert owner.get(f"/api/project-collections/{first['id']}").json()["links"] == []
    assert owner.get(f"/api/project-collections/{second['id']}").json()["links"][0]["available"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT id FROM files WHERE id=%s AND current AND NOT trashed", (file["id"],)).fetchone()
    # Revoked source permission invalidates a previously available reference.
    shared = shared_project(user, person)
    shared_file = immutable_file(uuid4(), shared["data_owner"], user, "Shared.txt", b"shared body")
    assert owner.post(f"/api/project-collections/{first['id']}/links", json=dict(kind="file", resource_id=str(shared_file["id"]), revision=3)).status_code == 200
    assert reader.get(f"/api/project-collections/{first['id']}").json()["links"][0]["available"]
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (shared["id"], person["id"]))
    assert not reader.get(f"/api/project-collections/{first['id']}").json()["links"][0]["available"]


def test_collection_device_grants_and_input_bounds(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    device, _ = paired(owner, ["projects"])
    denied, _ = paired(owner, ["drive"])
    item = create(owner)
    file = immutable_file(uuid4(), user["data_owner"], user, "File.txt", b"content")
    body = dict(kind="file", resource_id=str(file["id"]), revision=1)
    assert device.get("/bridge/project-collections").status_code == 200
    assert denied.get("/bridge/project-collections").status_code == 403
    assert device.post(f"/bridge/project-collections/{item['id']}/links", json=body).status_code == 403
    assert owner.post("/api/project-collections", json={"id": str(uuid4()), "title": "   "}).status_code == 422
    assert owner.get("/api/project-collections?offset=-1").status_code == 422
    assert owner.post(f"/api/project-collections/{item['id']}/links", json={**body, "workspace": str(uuid4())}).status_code == 422
    assert owner.post(f"/api/project-collections/{item['id']}/links", json={**body, "resource_id": str(uuid4())}).status_code == 404


def test_project_tools_have_explicit_project_ids_and_safe_links(monkeypatch, tmp_path):
    from test_assistant_tools import task_for
    from server import assistant_tools as tools
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    _, user = account()
    task = task_for(user)
    file = immutable_file(uuid4(), user["data_owner"], user, "Tool file.txt", b"never read")
    created = tools.invoke(task, "lumen_project_create", {"title": "Tool project"}, uuid4())
    found = tools.invoke(task, "lumen_projects_list", {"query": "Tool project"}, uuid4())
    assert found["items"][0]["id"] == created["id"]
    args = dict(project_id=created["id"], revision=1, kind="file", resource_id=str(file["id"]))
    tools.invoke(task, "lumen_project_link", args, uuid4())
    read = tools.invoke(task, "lumen_project_read", {"project_id": created["id"]}, uuid4())
    assert read["links"][0]["resource"]["title"] == "Tool file.txt"
    tools.invoke(task, "lumen_project_unlink", {**args, "revision": 2}, uuid4())
    assert tools.invoke(task, "lumen_project_read", {"project_id": created["id"]}, uuid4())["links"] == []
    names = {r["name"] for r in tools.catalogue(task)}
    assert "lumen_project_create_item" not in names
    assert "workspace" not in tools.TOOLS["lumen_project_link"]["model"].model_fields


def test_distinct_project_roles_do_not_control_other_projects(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    reader, person = account()
    legacy = shared_project(user, person)
    project = create(owner)
    assert reader.get(f"/api/project-collections/{legacy['id']}").status_code == 200
    assert reader.get(f"/api/project-collections/{project['id']}").status_code == 404
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project["id"], person["id"]))
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (legacy["id"], person["id"]))
    assert reader.get(f"/api/project-collections/{project['id']}").status_code == 200


def test_collection_archive_preserves_sources_and_retry_identity(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    identity = str(uuid4())
    body = dict(id=identity, title="Retried project", notes="Keep these notes")
    first = owner.post("/api/project-collections", json=body)
    assert first.status_code == 200
    assert owner.post("/api/project-collections", json=body).json() == first.json()
    assert owner.post("/api/project-collections", json={**body, "title": "Collision"}).status_code == 409
    file = immutable_file(uuid4(), user["data_owner"], user, "Kept.txt", b"original")
    link = dict(kind="file", resource_id=str(file["id"]), revision=1)
    assert owner.post(f"/api/project-collections/{identity}/links", json=link).status_code == 200
    archived = owner.put(f"/api/project-collections/{identity}", json=dict(revision=2, title=body["title"], notes=body["notes"], archived=True))
    assert archived.status_code == 200 and archived.json()["archived"]
    assert owner.request("DELETE", f"/api/project-collections/{identity}/links", json={**link, "revision":3}).status_code == 409
    detail = owner.get(f"/api/project-collections/{identity}").json()
    assert detail["links"][0]["available"]
    assert detail["project"]["notes"] == body["notes"]
    assert owner.put(f"/api/project-collections/{identity}", json=dict(revision=3, title=body["title"], notes=body["notes"], archived=False)).status_code == 200
    assert owner.request("DELETE", f"/api/project-collections/{identity}/links", json={**link, "revision":4}).status_code == 200
    with connection(user["id"]) as db:
        assert db.execute("SELECT sha256 FROM files WHERE id=%s AND current AND NOT trashed", (file["id"],)).fetchone()["sha256"] == file["sha256"]


def test_planned_task_open_rechecks_source_access():
    from test_projects import create as planned
    owner, user = account()
    other, _ = account()
    scope = create(owner)["id"]
    owner.get(f"/api/projects/{scope}")
    initiative = planned(owner, scope, scope, "Existing initiative")
    task = planned(owner, scope, initiative["id"], "Existing task", "manual")
    route = f"/api/project-collections/resources/project-task/{task['id']}"
    opened = owner.get(route)
    assert opened.status_code == 200
    assert opened.json()["item"]["id"] == task["id"]
    assert opened.json()["project"]["id"] == scope
    assert other.get(route).status_code == 404
    assert owner.get(f"/api/project-collections/resources/project-task/{scope}").status_code == 404


def test_project_search_paginates_literal_queries_without_cross_user_data():
    owner, _ = account()
    outsider, _ = account()
    for index in range(51):
        create(owner, f"Collection 100%_ {index:02}")
    create(owner, "Collection 100ab no wildcard")
    create(outsider, "Collection 100%_ invisible")
    first = owner.get("/api/project-collections", params={"query":"100%_"}).json()
    second = owner.get("/api/project-collections", params={"query":"100%_", "offset":first["next_offset"]}).json()
    assert len(first["items"]) == 50 and len(second["items"]) == 1
    assert second["next_offset"] is None
    assert len({r["id"] for r in first["items"] + second["items"]}) == 51


def test_paired_mcp_uses_same_collections_and_source_grants(monkeypatch, tmp_path):
    import pytest
    from fastapi import HTTPException
    from server.devices import token_user
    from server import mcp
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    _, device = paired(owner, ["projects", "drive"])
    marker = mcp.caller.set(token_user(device["token"]))
    original = immutable_file(uuid4(), user["data_owner"], user, "MCP source.txt", b"not read")
    try:
        project = mcp.lumen_server_project_create("MCP collection", str(uuid4()), "Saved notes")
        assert mcp.lumen_server_projects("MCP collection")["items"][0]["id"] == project["id"]
        assert mcp.lumen_server_project_resources("file", "MCP source")["items"][0]["id"] == str(original["id"])
        mcp.lumen_server_project_link(project["id"], 1, "file", str(original["id"]))
        assert mcp.lumen_server_project(project["id"])["links"][0]["available"]
        mcp.lumen_server_project_unlink(project["id"], 2, "file", str(original["id"]))
        assert mcp.lumen_server_project(project["id"])["links"] == []
        mcp.lumen_server_project_update(project["id"], 3, "Archived", "Saved notes", True)
        assert mcp.lumen_server_project(project["id"])["project"]["archived"]
        with pytest.raises(ValueError):
            mcp.lumen_server_project_resources("invalid")
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY['projects']::text[] WHERE id=%s", (device["id"],))
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_server_project_resources("file")
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


def test_long_project_notes_keep_structured_tool_results(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "true")
    from server import assistant_tools as tools, worker
    from server.db import connection
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    notes = "\\" * 12000
    project = owner.post("/api/project-collections", json=dict(id=str(uuid4()), title="Long notes", notes=notes)).json()
    listing = owner.get("/api/project-collections").json()
    assert "notes" not in listing["items"][0]
    job = owner.post("/api/tasks", json=dict(prompt="Read project", idempotency_key=str(uuid4()))).json()
    from test_native_tools import rpc
    def respond(task,*args,**kwargs):
        response=rpc(task['_native'],'tools/call',dict(name='lumen_project_read',arguments=dict(project_id=project['id'])))
        assert response.status_code==200 and not response.json()['result'].get('isError'),response.text
        return 'Read'
    monkeypatch.setattr('server.engine.respond',respond)
    worker.execute(job["id"])
    with connection(user["id"]) as db:
        result = db.execute("SELECT result FROM assistant_tool_calls WHERE task_id=%s", (job["id"],)).fetchone()
    assert result["result"]["project"]["notes"] == notes
    assert "truncated" not in result["result"]


def test_resource_search_results_filter_type_before_pagination():
    from test_projects import create as planned
    owner, user = account()
    outsider, _ = account()
    project_id = create(owner)["id"]
    assert owner.get(f"/api/projects/{project_id}").status_code == 200
    parent = planned(owner, project_id, project_id, "Picker initiative")
    result = planned(owner, project_id, parent["id"], "Picker research", "research")
    for i in range(51):
        planned(owner, project_id, parent["id"], f"Picker ordinary {i}", "manual")
    path = "/api/project-collections/resources/search?kind=project_task&query=Picker"
    filtered = owner.get(path + "&category=results")
    assert filtered.status_code == 200, filtered.text
    assert [(r["id"], r["task_kind"]) for r in filtered.json()["items"]] == [(result["id"], "research")]
    assert filtered.json()["next_offset"] is None
    assert owner.get(path).json()["next_offset"] == 50
    assert outsider.get(path + "&category=results").json()["items"] == []
    assert owner.get(path + "&category=unknown").status_code == 422
    assert owner.get("/api/project-collections/resources/search?kind=note&category=results").status_code == 422
    device, _ = paired(owner, ["projects"])
    assert device.get(path.replace('/api/', '/bridge/') + "&category=results").json() == filtered.json()
    with connection() as db:
        for kind in ("research", "summary", "photo_analyze", "assistant", "manual"):
            identity = uuid4()
            db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,state,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,%s,'Fixture',%s,'completed',%s,'fixture',%s)", (identity, user['data_owner'], user['id'], 'Typed '+kind, kind, str(identity), identity))
    runs = owner.get("/api/project-collections/resources/search?kind=task&category=results&query=Typed").json()
    assert {r['task_kind'] for r in runs['items']} == {'research', 'summary', 'photo_analyze'}
    assert outsider.get("/api/project-collections/resources/search?kind=task&category=results&query=Typed").json()['items'] == []
    assert device.get("/bridge/project-collections/resources/search?kind=task&category=results").status_code == 403
