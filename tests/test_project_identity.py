from server.data_ownership import DataOwner
from uuid import uuid4

from test_auth import account
from test_project_collections import create as collection
from test_projects import create, save
from server.db import connection


def test_plan_is_independent_of_storage_and_preserves_collection_metadata():
    owner, user = account()
    stranger, _ = account()
    project = collection(owner, "Independent plan")
    identity = project["id"]
    assert identity != str(user['id'])
    assert owner.get(f"/api/projects/{user['id']}").status_code == 404
    info = owner.get(f"/api/projects/{identity}").json()
    assert info["project_id"] == identity and "workspace_id" not in info
    assert stranger.get(f"/api/projects/{identity}").status_code == 404
    root = info["project"]
    assert save(owner, identity, root, notes="Root notes", goal="Preserve goal").status_code == 200
    initiative = create(owner, identity, identity, "First step")
    task = create(owner, identity, initiative["id"], "Verify", "manual")
    assert "workspace_id" not in task and task["project_id"] == identity
    latest = owner.get(f"/api/project-collections/{identity}").json()["project"]
    assert latest["notes"] == "Root notes"
    assert owner.put(f"/api/project-collections/{identity}", json={**latest, "title": "Changed", "notes": "Journal notes"}).status_code == 422
    response = owner.put(f"/api/project-collections/{identity}", json={"revision": latest["revision"], "title": "Changed", "notes": "Journal notes"})
    assert response.status_code == 200, response.text
    updated = owner.get(f"/api/projects/{identity}").json()["project"]
    assert (updated["title"], updated["notes"], updated["goal"]) == ("Changed", "Journal notes", "Preserve goal")
    with connection(user["id"]) as db:
        assert db.execute("SELECT to_regclass('public.workspaces') name").fetchone()['name'] is None
        assert db.execute("SELECT count(*) AS n FROM events WHERE project_id=%s", (identity,)).fetchone()["n"] >= 3


def test_project_permissions_do_not_depend_on_storage_membership():
    owner, user = account()
    reader, person = account()
    project = collection(owner)
    identity = project["id"]
    initiative = create(owner, identity, identity, "Plan")
    task = create(owner, identity, initiative["id"], "Manual", "manual")
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (identity, person["id"]))
    assert reader.get(f"/api/projects/{identity}").status_code == 200
    assert save(reader, identity, task, done=True).status_code in (403, 404)
    with connection(person["id"]) as db:
        assert db.execute("UPDATE project_items SET done=true WHERE id=%s RETURNING id", (task["id"],)).fetchone() is None
        assert db.execute('SELECT lumen_data_role(%s) role',(DataOwner(user['id']),)).fetchone()['role'] is None
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (identity, person["id"]))
    assert reader.get(f"/api/projects/{identity}").status_code == 404
    assert reader.get(f"/api/project-collections/resources/project-task/{task['id']}").status_code == 404


def test_run_uses_personal_destination_and_collection_identity():
    owner, user = account()
    project = collection(owner)
    identity = project["id"]
    initiative = create(owner, identity, identity, "Plan")
    task = create(owner, identity, initiative["id"], "Research", "research")
    task = save(owner, identity, task, goal="List missing evidence").json()
    request = {"revision": task["revision"], "request_id": str(uuid4())}
    url = f"/api/projects/{identity}/items/{task['id']}/runs"
    response = owner.post(url, json=request)
    assert response.status_code == 200, response.text
    run = response.json()
    assert owner.post(url, json=request).json()["id"] == run["id"]
    with connection() as db:
        result = db.execute("SELECT t.data_owner,r.project_id FROM project_runs r JOIN tasks t ON t.id=r.task_id WHERE t.id=%s", (run["id"],)).fetchone()
        assert str(result["project_id"]) == identity
        assert result["data_owner"] == DataOwner(user['id'])
        assert db.execute("SELECT count(*) AS n FROM outbox WHERE task_id=%s", (run["id"],)).fetchone()["n"] == 1
    assert save(owner, identity, task, goal="Cannot replace live goal").status_code == 409


def test_project_automation_has_independent_project_reference():
    owner, user = account()
    project = collection(owner)
    identity = project["id"]
    initiative = create(owner, identity, identity, "Plan")
    task = create(owner, identity, initiative["id"], "Analyse", "analysis")
    task = save(owner, identity, task, goal="Describe missing material").json()
    response = owner.put(f"/api/projects/{identity}/items/{task['id']}/automation", json={"revision": task["revision"], "enabled": True})
    assert response.status_code == 200, response.text
    with connection() as db:
        routine = db.execute("SELECT * FROM routines WHERE project_item_id=%s", (task["id"],)).fetchone()
        assert str(routine["project_id"]) == identity and routine["data_owner"] == DataOwner(user['id'])
    assert save(owner, identity, task, goal="New question").status_code == 200
    with connection() as db:
        assert not db.execute("SELECT enabled FROM routines WHERE id=%s", (routine["id"],)).fetchone()["enabled"]


def test_project_member_management_never_grants_original_source_access():
    owner, user = account()
    reader, person = account()
    project = collection(owner)
    identity = project["id"]
    note = owner.post("/api/documents", json={"title": "Private source title", "body": "Private content", "ai_allowed": True}).json()
    root = owner.get(f"/api/projects/{identity}").json()["project"]
    result = save(owner, identity, root, attachments=[{"kind": "note", "id": note["id"], "revision": note["revision"], "mode": "reference"}])
    assert result.status_code == 200, result.text
    current = owner.get(f"/api/project-collections/{identity}").json()["project"]
    url = f"/api/project-collections/{identity}/members"
    response = owner.put(url, json={"revision": current["revision"], "email": person["email"], "role": "reader"})
    assert response.status_code == 200, response.text
    assert len(response.json()["items"]) == 2
    viewed = reader.get(f"/api/projects/{identity}")
    assert viewed.status_code == 200 and "Private source title" not in viewed.text and "Private content" not in viewed.text
    assert not viewed.json()["project"]["attachments"][0]["available"]
    assert reader.get("/api/documents/" + note["id"]).status_code in (403, 404)
    assert reader.put(url, json={"revision": response.json()["revision"], "email": person["email"], "role": "manager"}).status_code in (403, 404)
    removed = owner.delete(url + f"/{person['id']}?revision={response.json()['revision']}")
    assert removed.status_code == 200, removed.text
    assert reader.get(f"/api/projects/{identity}").status_code == 404
    assert owner.get("/api/documents/" + note["id"]).json()["body"] == "Private content"


def test_other_project_editor_cannot_start_concurrent_private_run():
    owner, user = account()
    editor, person = account()
    project = collection(owner)
    identity = project["id"]
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (identity, person["id"]))
    initiative = create(owner, identity, identity, "Plan")
    task = create(owner, identity, initiative["id"], "Analyse", "analysis")
    task = save(owner, identity, task, goal="Describe missing evidence").json()
    url = f"/api/projects/{identity}/items/{task['id']}/runs"
    first = owner.post(url, json={"revision": task["revision"], "request_id": str(uuid4())})
    assert first.status_code == 200, first.text
    assert editor.get("/api/tasks/" + first.json()["id"]).status_code in (403, 404)
    assert editor.post(url, json={"revision": task["revision"], "request_id": str(uuid4())}).status_code == 409
    assert editor.get(url).json() == []


def test_private_attachment_titles_are_masked_in_every_project_item_response():
    owner, user = account()
    reader, person = account()
    project = collection(owner)
    identity = project["id"]
    initiative = create(owner, identity, identity, "Shared plan")
    task = create(owner, identity, initiative["id"], "Shared task", "manual")
    note = owner.post("/api/documents", json={"title": "Private source title", "body": "Private content", "ai_allowed": True}).json()
    task = save(owner, identity, task, attachments=[{"kind": "note", "id": note["id"], "revision": note["revision"], "mode": "reference"}]).json()
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (identity, person["id"]))
    url = f"/api/project-collections/resources/project-task/{task['id']}"
    def masked(response):
        assert response.status_code == 200, response.text
        assert "Private source title" not in response.text and "Private content" not in response.text
        return response.json()
    exposed = masked(reader.get(url))["item"]
    assert not exposed["attachments"][0]["available"]
    updated = masked(save(reader, identity, exposed, notes="Reader can edit the plan"))
    archived = masked(reader.patch(f"/api/projects/{identity}/items/{task['id']}/archive", json={"revision": updated["revision"], "archived": True}))
    # The owner retains access and the stored source metadata is not destroyed.
    assert owner.get(url).json()["item"]["attachments"][0]["title"] == "Private source title"
    assert reader.get("/api/documents/" + note["id"]).status_code in (403, 404)
