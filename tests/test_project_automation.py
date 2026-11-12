from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools, finish_routine_jobs
from test_rust_api import rust_server as rust_server
from server.data_ownership import DataOwner
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import pytest
from test_auth import account
from test_projects import create, save, collection
from server.db import connection
from native_worker import routine_tick as tick
from server.task_execution import execute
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
    assert response.status_code in ((403, 404) if expected == 403 else (expected,)), response.text
    return response.json()


def due(identity):
    now = datetime.now(timezone.utc)
    with connection() as db:
        db.execute(
            "UPDATE routines SET next_run=%s WHERE project_item_id=%s", (now - timedelta(seconds=1), identity)
        )
    tick(now)
    from rust_tool_fixture import finish_routine_jobs
    with connection() as db:
        routine = db.execute("SELECT id FROM routines WHERE project_item_id=%s", (identity,)).fetchone()
    finish_routine_jobs(routine['id'])


def test_automation_repeats_in_project_history_and_pauses_on_edits(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    space = collection(client)["id"]
    parent, item = setup(client, space)
    assert item["operation"] == "analysis"
    assert client.get(f"/api/projects/{space}").json()["items"][-1]["automation"] is None
    state = schedule(client, space, item)
    assert state["enabled"] and state["user_id"] == str(user["id"])
    assert datetime.fromisoformat(state["next_run"]) > datetime.now(timezone.utc) + timedelta(minutes=59)
    assert client.get("/api/routines").json() == []

    def respond(task, context, check, progress):
        check()
        assert task["project_run"] and task["routine_id"]
        return "# Complete report\n\nUnstructured project output remains intact."

    monkeypatch.setattr("server.task_execution.respond", respond)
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
            json={key: routine[key] for key in ("revision", "name", "kind", "prompt", "trigger", "interval_minutes", "cron", "timezone", "quiet_start", "quiet_end", "source_ids")},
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
    space = collection(client, "Shared automation")["id"]
    with connection() as db:
        for person, role in ((reader_user, "reader"), (editor_user, "editor")):
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,%s)", (space, person["id"], role))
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
    space = collection(client)["id"]
    parent, item = setup(client, space)
    note = client.post(
        "/api/documents",
        json={"title": "Source", "body": "First version", "ai_allowed": True},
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

    monkeypatch.setattr("server.task_execution.respond", fail)
    task = client.get(f"/api/projects/{space}/items/{item['id']}/runs").json()[0]
    execute(task["id"])
    state = client.get(f"/api/projects/{space}").json()["items"][-1]["automation"]
    assert not state["enabled"] and state["project_error"] == "Synthetic execution failure"
    assert client.get("/api/tasks/" + task["id"]).json()["state"] == "failed"


def test_scheduler_waits_for_dependencies_and_never_deadlocks_project_edit(isolated_database):
    client, user = account()
    space = collection(client)["id"]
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


def test_busy_collection_keeps_original_due_actor_and_later_runs_once(isolated_database):
    from uuid import uuid5
    from test_project_scheduler_borrower import payload

    owner, _ = account()
    editor, actor = account()
    space = collection(owner)["id"]
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (space, actor['id']))
    _, item = setup(owner, space)
    schedule(editor, space, item)
    now = datetime.now(timezone.utc)
    with connection() as db:
        original = db.execute("UPDATE routines SET next_run=%s,project_error='Previous finding' "
                              "WHERE project_item_id=%s RETURNING *",
                              (now - timedelta(seconds=1), item['id'])).fetchone()
    before = payload()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(actor['id']) as blocker:
            blocker.execute('SELECT id FROM project_collections WHERE id=%s FOR UPDATE', (space,))
            pool.submit(tick, now).result(timeout=3)
            finish_routine_jobs(original["id"])
            assert payload() == before
    # Neither retry rewrites next_run to manufacture another due occurrence.
    retry_at = now + timedelta(seconds=2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: tick(retry_at), range(2)))
    tick(retry_at + timedelta(seconds=1))
    finish_routine_jobs(original["id"])
    with connection() as db:
        current = db.execute('SELECT * FROM routines WHERE id=%s', (original['id'],)).fetchone()
        tasks = db.execute('SELECT * FROM tasks WHERE routine_id=%s', (original['id'],)).fetchall()
        assert len(tasks) == 1
        task = tasks[0]
        expected = uuid5(original['id'], original['next_run'].isoformat())
        assert task['actor_id'] == actor['id'] and task['data_owner'] == DataOwner(actor['id'])
        assert task['routine_revision'] == original['revision']
        assert task['idempotency_key'] == 'project:' + str(expected)
        run = db.execute('SELECT * FROM project_runs WHERE task_id=%s', (task['id'],)).fetchone()
        assert run['request_id'] == expected
        assert str(run['item_id']) == item['id']
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s', (task['id'],)).fetchone()['n'] == 1
        assert current['next_run'] == retry_at + timedelta(minutes=60)
        assert current['user_id'] == original['user_id'] and current['revision'] == original['revision']
        assert current['enabled'] and current['project_error'] == ''


def test_project_try_busy_retains_its_existing_fifteen_second_policy(isolated_database):
    from uuid import uuid5
    from test_project_scheduler_borrower import scheduled

    _, project, _, original, now = scheduled()
    with connection() as blocker:
        blocker.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('project:' + project,))
        tick(now)
        finish_routine_jobs(original["id"])
    with connection() as db:
        row = db.execute('SELECT * FROM routines WHERE id=%s', (original['id'],)).fetchone()
        assert now + timedelta(seconds=15) <= row['next_run'] <= datetime.now(timezone.utc) + timedelta(seconds=15)
        assert row['enabled'] and row['revision'] == original['revision']
        assert row['project_error'] == original['project_error']
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 0
    tick(row["next_run"] - timedelta(seconds=1))
    tick(row["next_run"] + timedelta(seconds=1))
    finish_routine_jobs(original["id"])
    with connection() as db:
        run = db.execute('SELECT request_id FROM project_runs').fetchone()
        assert run['request_id'] == uuid5(original['id'], row['next_run'].isoformat())


def test_project_quota_http_failure_still_deactivates(isolated_database, monkeypatch):
    from test_project_scheduler_borrower import scheduled

    _, _, _, original, now = scheduled()
    monkeypatch.setenv('LUMEN_USER_PENDING_TASKS', '0')
    tick(now)
    finish_routine_jobs(original['id'])
    with connection() as db:
        row = db.execute('SELECT * FROM routines WHERE id=%s', (original['id'],)).fetchone()
        assert not row['enabled'] and row['revision'] == original['revision'] + 1
        assert row['project_error'].startswith('Auftragslimit erreicht.')
        assert row['next_run'] == now + timedelta(minutes=60)
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 0
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 0


@pytest.mark.parametrize('gate', ['quiet', 'daily_limit', 'queued', 'running', 'idle', 'dependency'])
def test_project_skip_gates_keep_existing_advance_policy(isolated_database, gate):
    from uuid import uuid4
    from test_project_scheduler_borrower import scheduled
    from server.routines import quiet_until

    client, project, item, original, now = scheduled()
    if gate == 'dependency':
        prerequisite = create(client, project, item['parent_id'], 'Not done', 'manual')
        item = save(client, project, item, depends=[prerequisite['id']]).json()
        with connection() as db:
            state = db.execute('SELECT * FROM routines WHERE id=%s', (original['id'],)).fetchone()
        schedule(client, project, item, version=state['revision'])
    elif gate == 'quiet':
        with connection() as db:
            db.execute("UPDATE routines SET timezone='UTC',quiet_start=%s,quiet_end=%s WHERE id=%s",
                       (now.hour, (now.hour + 1) % 24, original['id']))
    elif gate == 'idle':
        response = client.post(f'/api/projects/{project}/items/{item["id"]}/runs',
                               json={'revision': item['revision'], 'request_id': str(uuid4())})
        assert response.status_code == 200, response.text
    else:
        tasks = []
        limit = 1
        if gate == 'daily_limit':
            settings=client.put('/api/automation-budget',json={'daily_limit':8,'revision':0})
            settings.raise_for_status()
            limit=settings.json()['limit']
        for _ in range(limit):
            response = client.post('/api/tasks', json={'prompt': 'Synthetic quota fixture',
                                                       'idempotency_key': uuid4().hex})
            assert response.status_code == 200, response.text
            tasks.append(response.json()['id'])
            if gate == 'daily_limit':
                with connection() as db:
                    db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (tasks[-1],))
        with connection() as db:
            db.execute('UPDATE tasks SET routine_id=%s,state=%s WHERE id=ANY(%s::uuid[])',
                       (original['id'], 'completed' if gate == 'daily_limit' else gate, tasks))
    with connection() as db:
        original = db.execute('UPDATE routines SET next_run=%s WHERE id=%s RETURNING *',
                              (now - timedelta(seconds=1), original['id'])).fetchone()
        before = db.execute('SELECT (SELECT count(*) FROM tasks) tasks,'
                            '(SELECT count(*) FROM outbox) outbox,(SELECT count(*) FROM project_runs) runs').fetchone()
    tick(now)
    finish_routine_jobs(original['id'])
    with connection() as db:
        current = db.execute('SELECT * FROM routines WHERE id=%s', (original['id'],)).fetchone()
        after = db.execute('SELECT (SELECT count(*) FROM tasks) tasks,'
                           '(SELECT count(*) FROM outbox) outbox,(SELECT count(*) FROM project_runs) runs').fetchone()
    assert before == after
    assert current['enabled'] and current['revision'] == original['revision']
    if gate == 'daily_limit':
        budget=client.get('/api/automation-budget').json()
        assert budget['remaining']==0
        resume=datetime.fromisoformat(budget['resumes_at'])
        assert current['next_run']==(quiet_until(original,resume) or resume)
    else:
        assert current['next_run'] == (quiet_until(original, now) if gate == 'quiet' else now + timedelta(minutes=60))
    if gate in ('idle', 'dependency'):
        assert current['project_error'] and current['project_error'] != original['project_error']
    else:
        assert current['project_error'] == original['project_error']
