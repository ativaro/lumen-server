from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from test_auth import account
from test_projects import create, save
from server.db import connection
from server.routines import tick
from server.worker import execute


def setup(client, space):
    parent = create(client, space, space, "Recurring work")
    item = create(client, space, parent["id"], "Weekly review", "automation")
    response = save(client, space, item, goal="A full report, not a findings summary.", interval_minutes=60)
    assert response.status_code == 200, response.text
    return parent, response.json()


def schedule(client, space, item, enabled=True, version=0, expected=200):
    response = client.put(
        f"/api/projects/{space}/items/{item['id']}/automation",
        json={
            "revision": item["revision"],
            "routine_revision": version,
            "enabled": enabled,
        },
    )
    assert response.status_code == expected, response.text
    return response.json()


def due(identity):
    now = datetime.now(timezone.utc)
    with connection() as db:
        db.execute(
            "UPDATE routines SET next_run=%s WHERE project_item_id=%s", (now - timedelta(seconds=1), identity)
        )
    tick(now)


def test_automation_repeats_in_project_history_and_pauses_on_edits(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    space = str(user["workspace_id"])
    parent, item = setup(client, space)
    assert item["operation"] == "analysis"
    assert client.get(f"/api/projects/{space}").json()["items"][-1]["automation"] is None
    state = schedule(client, space, item)
    assert state["enabled"] and state["user_id"] == str(user["id"])
    assert datetime.fromisoformat(state["next_run"]) > datetime.now(timezone.utc) + timedelta(minutes=59)
    assert client.get(f"/api/routines?workspace={space}").json() == []

    def respond(task, context, check, progress):
        check()
        assert task["project_run"] and task["routine_id"]
        return "# Complete report\n\nUnstructured project output remains intact."

    monkeypatch.setattr("server.worker.respond", respond)
    for count in (1, 2):
        due(item["id"])
        tick()
        history = client.get(f"/api/projects/{space}/items/{item['id']}/runs").json()
        assert len(history) == count
        execute(history[0]["id"])
        result = client.get("/api/tasks/" + history[0]["id"]).json()
        assert result["state"] == "completed", result
        assert result["result"].startswith("# Complete report") and result["artifact_id"]
    with connection() as db:
        routine = db.execute("SELECT * FROM routines WHERE project_item_id=%s", (item["id"],)).fetchone()
    assert (
        client.patch(
            "/api/routines/" + str(routine["id"]), json={"revision": routine["revision"], "enabled": False}
        ).status_code
        == 400
    )
    assert client.delete("/api/routines/" + str(routine["id"])).status_code == 400
    assert (
        client.put(
            "/api/routines/" + str(routine["id"]),
            json={
                **{
                    k: v
                    for k, v in routine.items()
                    if k not in ("id", "workspace_id", "user_id", "project_item_id", "next_run", "created")
                },
                "workspace_id": space,
            },
        ).status_code
        == 409
    )
    changed = save(client, space, item, operation="research", interval_minutes=10080).json()
    current = client.get(f"/api/projects/{space}").json()["items"][-1]["automation"]
    assert not current["enabled"]
    due(item["id"])
    assert len(client.get(f"/api/projects/{space}/items/{item['id']}/runs").json()) == 2
    state = schedule(client, space, changed, version=current["revision"])
    schedule(client, space, changed, False, current["revision"], expected=409)
    state = schedule(client, space, changed, False, state["revision"])
    assert not state["enabled"]
    # Paused automations can still be run explicitly.
    from uuid import uuid4

    response = client.post(
        f"/api/projects/{space}/items/{item['id']}/runs",
        json={"revision": changed["revision"], "request_id": str(uuid4())},
    )
    assert response.status_code == 200 and "Recherchiere" in response.json()["prompt"]


def test_context_edits_archive_and_shared_permissions(isolated_database):
    client, user = account()
    reader, reader_user = account()
    editor, editor_user = account()
    space = client.post("/api/workspaces", json={"title": "Shared automation"}).json()["id"]
    for person, role in ((reader_user, "reader"), (editor_user, "editor")):
        assert (
            client.post(
                f"/api/workspaces/{space}/members", json={"email": person["email"], "role": role}
            ).status_code
            == 200
        )
    parent, item = setup(client, space)
    state = schedule(client, space, item)
    schedule(reader, space, item, False, state["revision"], expected=403)
    state = schedule(editor, space, item, False, state["revision"])
    state = schedule(editor, space, item, True, state["revision"])
    assert state["user_id"] == str(editor_user["id"])
    root = client.get(f"/api/projects/{space}").json()["project"]
    assert (
        save(client, space, root, notes="Changed context requires explicit reactivation").status_code == 200
    )
    state = reader.get(f"/api/projects/{space}").json()["items"][-1]["automation"]
    assert not state["enabled"]
    state = schedule(client, space, item, version=state["revision"])
    archived = client.patch(
        f"/api/projects/{space}/items/{parent['id']}/archive",
        json={"revision": parent["revision"], "archived": True},
    )
    assert archived.status_code == 200
    state = client.get(f"/api/projects/{space}").json()["items"][-1]["automation"]
    assert not state["enabled"]
    schedule(client, space, item, version=state["revision"], expected=409)
    due(item["id"])
    assert client.get(f"/api/projects/{space}/items/{item['id']}/runs").json() == []


def test_sources_and_worker_failure_pause_automation(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    space = str(user["workspace_id"])
    parent, item = setup(client, space)
    note = client.post(
        "/api/documents",
        json={"workspace_id": space, "title": "Source", "body": "First version", "ai_allowed": True},
    ).json()
    ref = {"id": note["id"], "kind": "note", "revision": note["revision"], "mode": "reference"}
    item = save(client, space, item, attachments=[ref]).json()
    schedule(client, space, item)
    note = client.patch("/api/documents/" + note["id"], json={**note, "body": "New version"}).json()
    due(item["id"])
    state = client.get(f"/api/projects/{space}").json()["items"][-1]["automation"]
    assert not state["enabled"] and state["project_error"]
    assert client.get(f"/api/projects/{space}/items/{item['id']}/runs").json() == []
    item = save(client, space, item, attachments=[{**ref, "revision": note["revision"]}]).json()
    schedule(client, space, item, version=state["revision"])
    due(item["id"])

    def fail(*args):
        raise RuntimeError("Synthetic execution failure")

    monkeypatch.setattr("server.worker.respond", fail)
    task = client.get(f"/api/projects/{space}/items/{item['id']}/runs").json()[0]
    execute(task["id"])
    state = client.get(f"/api/projects/{space}").json()["items"][-1]["automation"]
    assert not state["enabled"] and state["project_error"] == "Synthetic execution failure"
    assert client.get("/api/tasks/" + task["id"]).json()["state"] == "failed"


def test_scheduler_waits_for_dependencies_and_never_deadlocks_project_edit(isolated_database):
    client, user = account()
    space = str(user["workspace_id"])
    parent, item = setup(client, space)
    prerequisite = create(client, space, parent["id"], "First step", "manual")
    item = save(client, space, item, depends=[prerequisite["id"]]).json()
    schedule(client, space, item)
    due(item["id"])
    assert client.get(f"/api/projects/{space}/items/{item['id']}/runs").json() == []
    assert save(client, space, prerequisite, done=True).status_code == 200
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("project:" + space,))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(due, item["id"]).result(timeout=3)
    assert client.get(f"/api/projects/{space}/items/{item['id']}/runs").json() == []
    due(item["id"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: tick(), range(2)))
    assert len(client.get(f"/api/projects/{space}/items/{item['id']}/runs").json()) == 1
