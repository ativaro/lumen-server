from test_auth import account
from uuid import uuid4
from server.db import connection


def collection(client, title="Independent project"):
    response = client.post("/api/project-collections", json={"id": str(uuid4()), "title": title})
    assert response.status_code == 200, response.text
    return response.json()


def create(client, space, parent, title, kind="initiative"):
    response = client.post(
        f"/api/projects/{space}/items",
        json={
            "id": str(uuid4()),
            "parent_id": parent,
            "kind": kind,
            "title": title,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def save(client, space, item, **changes):
    return client.put(f"/api/projects/{space}/items/{item['id']}", json={**item, **changes})


def test_project_references_real_content_without_storage_scope(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    space = collection(owner, "Research")
    identity = space["id"]
    note = owner.post(
        "/api/documents", json={"title": "Goal", "body": "Synthetic project"}
    ).json()
    file = owner.post(
        "/api/files",
        files={"file": ("plan.txt", b"Explicit source", "text/plain")},
    ).json()
    for revision, kind, source in [(1, "note", note), (2, "file", file)]:
        assert owner.post(f"/api/project-collections/{identity}/links", json={"revision": revision, "kind": kind, "resource_id": source["id"]}).status_code == 200
    response = owner.get("/api/projects/" + identity)
    assert response.status_code == 200
    project = response.json()
    assert [n["id"] for n in project["notes"]] == [note["id"]]
    assert [f["id"] for f in project["files"]] == [file["id"]]
    assert other.get("/api/projects/" + identity).status_code == 404
    assert owner.get("/api/projects/" + str(user["workspace_id"])).status_code == 404


def test_project_hierarchy_permissions_conflicts_and_archive():
    owner, user = account()
    reader, person = account()
    stranger, _ = account()
    space = collection(owner)["id"]
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (space, person["id"]))
    root = owner.get(f"/api/projects/{space}").json()["project"]
    assert root["revision"] == 0
    assert save(owner, space, root, notes="Project notes").status_code == 200
    assert save(owner, space, root, notes="Stale tab").status_code == 409
    initiative = create(owner, space, space, "First initiative")
    task = create(owner, space, initiative["id"], "Manual task", "manual")
    assert save(reader, space, task, notes="Denied").status_code in (403, 404)
    assert stranger.get(f"/api/projects/{space}").status_code == 404
    assert reader.get(f"/api/projects/{space}").json()["items"][1]["id"] == task["id"]
    payload = {"id": str(uuid4()), "parent_id": task["id"], "kind": "manual", "title": "Nested task"}
    assert owner.post(f"/api/projects/{space}/items", json=payload).status_code == 400
    assert (
        owner.post(
            f"/api/projects/{space}/items", json={**payload, "parent_id": str(person["workspace_id"])}
        ).status_code
        == 404
    )
    assert save(owner, space, task, title="  ").status_code == 422
    archived = owner.patch(
        f"/api/projects/{space}/items/{initiative['id']}/archive", json={"revision": 1, "archived": True}
    )
    assert archived.status_code == 200
    assert save(owner, space, task, notes="Archived parent").status_code == 409
    assert (
        owner.patch(
            f"/api/projects/{space}/items/{initiative['id']}/archive", json={"revision": 2, "archived": False}
        ).status_code
        == 200
    )
    assert save(owner, space, task, done=True).json()["done"] is True
    # RLS itself, independently of the HTTP access guard.
    with connection(person["id"]) as db:
        assert (
            db.execute(
                "UPDATE project_items SET notes='denied' WHERE id=%s RETURNING id", (task["id"],)
            ).fetchone()
            is None
        )


def test_project_dependencies_runs_context_and_replay(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    space = collection(owner)["id"]
    initiative = create(owner, space, space, "Plan")
    first = create(owner, space, initiative["id"], "Prepare", "manual")
    second = create(owner, space, initiative["id"], "Analyse", "analysis")
    second = save(owner, space, second, goal="Compare sources", depends=[first["id"]]).json()
    assert save(owner, space, first, depends=[second["id"]]).status_code == 400
    assert save(owner, space, first, depends=[first["id"]]).status_code == 400
    start = f"/api/projects/{space}/items/{second['id']}/runs"
    request = {"revision": second["revision"], "request_id": str(uuid4())}
    assert owner.post(start, json=request).status_code == 409
    assert save(owner, space, first, done=True).status_code == 200
    note = owner.post(
        "/api/documents",
        json={
            "title": "Source",
            "body": "Explicit synthetic material",
            "ai_allowed": True,
        },
    ).json()
    ref = {"id": note["id"], "kind": "note", "mode": "copy", "revision": note["revision"]}
    root = owner.get(f"/api/projects/{space}").json()["project"]
    assert save(owner, space, root, notes="Inherited project note", attachments=[ref]).status_code == 200
    assert save(owner, space, initiative, notes="Inherited initiative note").status_code == 200
    task_response = owner.post(start, json=request)
    assert task_response.status_code == 200, task_response.text
    task = task_response.json()
    assert "Inherited project note" in task["prompt"] and "Inherited initiative note" in task["prompt"]
    assert task["attachments"][0]["text"] == "Explicit synthetic material"
    assert owner.post(start, json=request).json()["id"] == task["id"]
    assert owner.post(start, json={**request, "request_id": str(uuid4())}).status_code == 409
    assert save(owner, space, second, goal="Change during execution").status_code == 409
    assert (
        owner.patch(
            f"/api/projects/{space}/items/{initiative['id']}/archive", json={"revision": 2, "archived": True}
        ).status_code
        == 409
    )
    with connection() as db:
        assert (
            db.execute("SELECT count(*) AS n FROM outbox WHERE task_id=%s", (task["id"],)).fetchone()["n"]
            == 1
        )
        db.execute("UPDATE tasks SET state='completed',result='Synthetic result' WHERE id=%s", (task["id"],))
    history = owner.get(start).json()
    assert len(history) == 1 and history[0]["result"] == "Synthetic result"
    assert len(history[0]["snapshot"]) == 3
    items = owner.get(f"/api/projects/{space}").json()["items"]
    assert next(i for i in items if i["id"] == second["id"])["state"] == "completed"
    again = owner.post(start, json={**request, "request_id": str(uuid4())})
    assert again.status_code == 200 and again.json()["id"] != task["id"]
    assert len(owner.get(start).json()) == 2


def test_project_run_rolls_back_with_association_failure(monkeypatch):
    from server import projects

    owner, user = account()
    space = collection(owner)["id"]
    parent = create(owner, space, space, "Atomic")
    item = create(owner, space, parent["id"], "Research", "research")
    item = save(owner, space, item, goal="Synthetic goal").json()
    real_submit = projects.submit

    def failing_submit(*args, **kwargs):
        real_submit(*args, **kwargs)
        from fastapi import HTTPException

        raise HTTPException(503, "Synthetic failure after queue insertion")

    monkeypatch.setattr(projects, "submit", failing_submit)
    response = owner.post(
        f"/api/projects/{space}/items/{item['id']}/runs",
        json={"revision": item["revision"], "request_id": str(uuid4())},
    )
    assert response.status_code == 503
    assert owner.get("/api/tasks").json() == []
    with connection() as db:
        assert (
            db.execute("SELECT count(*) AS n FROM project_runs WHERE project_id=%s", (space,)).fetchone()[
                "n"
            ]
            == 0
        )


def test_project_drafts_are_not_implicitly_shared_with_paired_mcp():
    from server.devices import token_user
    from server.mcp import caller, lumen_server_project

    owner, user = account()
    space = collection(owner)["id"]
    root = owner.get(f"/api/projects/{space}").json()["project"]
    assert save(owner, space, root, notes="UNSHARED_PROJECT_DRAFT").status_code == 200
    create(owner, space, space, "UNSHARED_INITIATIVE")
    device = owner.post("/api/devices", json={"name": "Limited projects", "capabilities": ["tasks"]}).json()
    marker = caller.set(token_user(device["token"]))
    try:
        import pytest
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as denied:
            lumen_server_project(space)
        assert denied.value.status_code == 403
    finally:
        caller.reset(marker)
