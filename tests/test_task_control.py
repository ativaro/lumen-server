from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from test_auth import account
from database import connection
from psycopg.types.json import Jsonb
from native_worker import execute
import pytest
from accounts import no_quiet

pytestmark=pytest.mark.usefixtures('isolated_database')


def create(client, user, **values):
    response = client.post(
        "/api/tasks",
        json=dict(
            prompt="Prüfung",
            kind="assistant",
            idempotency_key=str(uuid4()),
            **values,
        ),
    )
    response.raise_for_status()
    return response.json()


def restart(client, task, request_id=None):
    return client.post(
        "/api/tasks/" + task["id"] + "/rerun",
        json={"revision": task["revision"], "request_id": request_id or str(uuid4())},
    )


def test_rerun_is_new_idempotent_run_and_stop_fences_execution(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')  # The structured decision route: the model is mocked.
    monkeypatch.setattr("native_worker.respond", lambda *args: '{"action":"answer","text":"Antwort"}')
    owner, user = account()
    outsider, _ = account()
    task = create(owner, user)
    assert restart(owner, task).status_code == 409
    stopped = owner.post("/api/tasks/" + task["id"] + "/cancel").json()
    execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    assert restart(owner, task).status_code == 409
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: restart(owner, stopped, key), range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    fresh = replies[0].json()
    assert fresh["id"] == replies[1].json()["id"] and fresh["id"] != task["id"]
    assert fresh["rerun_of"] == task["id"] and fresh["state"] == "queued"
    assert restart(owner, stopped).status_code == 409
    assert restart(outsider, stopped).status_code == 404
    execute(fresh["id"])
    finished=owner.get("/api/tasks/"+fresh["id"]).json()
    assert finished["state"]=="completed",finished.get("error")
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    owner.post("/api/tasks/" + fresh["id"] + "/dismiss").raise_for_status()
    assert fresh["id"] not in [
        t["id"] for t in owner.get("/api/tasks").json()
    ]
    rows = owner.get(
        "/api/tasks", params={"include_dismissed": True}
    ).json()
    assert fresh["id"] in [t["id"] for t in rows]
    assert owner.get("/api/tasks/" + fresh["id"] + "/events").json()


def test_rerun_retains_conversation_and_copy_but_checks_references(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')  # This case deliberately mocks worker.respond.
    owner, user = account()
    note = owner.post(
        "/api/documents",
        json={
            "title": "Quelle",
            "body": "Ursprüngliche Kopie",
            "ai_allowed": True,
        },
    ).json()
    first = owner.post(
        "/api/tasks",
        json={
            "prompt": "Erster Gedanke",
            "idempotency_key": str(uuid4()),
        },
    ).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Frühere Antwort' WHERE id=%s", (first["id"],))
    child = owner.post(
        "/api/tasks",
        json={
            "prompt": "Weiterdenken",
            "persona_choice": "professional",
            "parent_id": first["id"],
            "idempotency_key": str(uuid4()),
            "attachments": [{"id": note["id"], "kind": "note", "revision": 1, "mode": "copy"}],
        },
    ).json()
    child = owner.post("/api/tasks/" + child["id"] + "/cancel").json()
    owner.patch("/api/documents/" + note["id"], json={**note, "ai_allowed": False}).raise_for_status()
    fresh = restart(owner, child).json()
    assert fresh["attachments"][0]["text"] == "Ursprüngliche Kopie"
    assert fresh["persona_choice"] == "professional"
    history = owner.get("/api/tasks/" + fresh["id"] + "/history").json()
    assert [t["id"] for t in history] == [first["id"], fresh["id"]]
    seen = []
    monkeypatch.setattr(
        "native_worker.respond",
        lambda task, context, *args: seen.append(context) or '{"action":"answer","text":"Neu"}',
    )
    execute(fresh["id"])
    finished = owner.get("/api/tasks/" + fresh["id"]).json()
    assert finished["state"] == "completed", finished.get("error")
    assert "Frühere Antwort" in seen[0] and "Ursprüngliche Kopie" in seen[0]
    again = restart(owner, owner.get("/api/tasks/" + fresh["id"]).json()).json()
    assert len(owner.get("/api/tasks/" + again["id"] + "/history").json()) == 2
    with connection() as db:
        db.execute(
            "UPDATE tasks SET attachments=%s WHERE id=%s",
            (
                Jsonb(
                    [
                        {
                            "id": note["id"],
                            "kind": "note",
                            "revision": 1,
                            "mode": "reference",
                            "title": "Quelle",
                        }
                    ]
                ),
                child["id"],
            ),
        )
    assert restart(owner, child).status_code == 403


def test_stopping_running_worker_cannot_commit_late_result(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    owner, user = account()
    task = owner.post(
        "/api/tasks",
        json={"prompt": "Arbeit", "idempotency_key": str(uuid4())},
    ).json()

    def engine(task, context, check, progress):
        owner.post("/api/tasks/" + str(task["id"]) + "/cancel").raise_for_status()
        return "Darf nicht übernommen werden"

    monkeypatch.setattr("native_worker.respond", engine)
    execute(task["id"])
    finished = owner.get("/api/tasks/" + task["id"]).json()
    assert finished["state"] == "cancelled" and finished["result"] == "" and finished["artifact_id"] is None


def test_manual_automation_run_does_not_enable_schedule_and_can_be_disabled(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')  # The model is mocked: a routine run answers with its check.
    monkeypatch.setattr("native_worker.respond", lambda *args: '{"summary":"Nichts Neues.","findings":[]}')
    owner, user = account()
    no_quiet(owner)
    routine = owner.post(
        "/api/routines",
        json={
            "name": "Tagesnotizen",
            "kind": "assistant",
        },
    ).json()
    old = create(owner, user)
    with connection() as db:
        db.execute(
            "UPDATE tasks SET state='completed',routine_id=%s,routine_revision=%s WHERE id=%s",
            (routine["id"], routine["revision"], old["id"]),
        )
    old = owner.get("/api/tasks/" + old["id"]).json()
    fresh = restart(owner, old).json()
    assert fresh["manual_run"] and fresh["routine_id"] == routine["id"] and not fresh["routine_enabled"]
    execute(fresh["id"])
    finished=owner.get("/api/tasks/"+fresh["id"]).json()
    assert finished["state"]=="completed",finished.get("error")
    r = owner.get("/api/routines").json()[0]
    assert not r["enabled"] and r["next_run"] == routine["next_run"]
    current = owner.get("/api/tasks/" + fresh["id"]).json()
    next_run = restart(owner, current).json()
    owner.post(
        "/api/tasks/" + next_run["id"] + "/disable-automation", json={"revision": r["revision"]}
    ).raise_for_status()
    execute(next_run["id"])
    assert owner.get("/api/tasks/" + next_run["id"]).json()["state"] == "cancelled"


def test_reader_cannot_control_shared_tasks():
    owner, user = account()
    reader, person = account()
    from test_project_collections import shared_project
    from task_oracle import NewTask
    from task_oracle import submit
    # Retained ACL data exercises reader controls without a public storage selector.
    destination=shared_project(user,person)['data_owner']
    row=submit(NewTask(data_owner=destination,prompt='Shared synthetic task',idempotency_key=str(uuid4())),user)
    task=owner.get('/api/tasks/'+str(row['id'])).json()
    assert reader.post("/api/tasks/" + task["id"] + "/cancel").status_code == 403
    assert restart(reader, task).status_code == 403
    assert (
        reader.post("/api/tasks/" + task["id"] + "/disable-automation", json={"revision": 1}).status_code
        == 403
    )


def test_project_rerun_checks_current_dependencies_and_retains_project_history(monkeypatch):
    from test_projects import create as item, save, collection
    from test_project_automation import schedule

    owner, user = account()
    space = collection(owner)['id']
    parent = item(owner, space, space, "Plan")
    dependency = item(owner, space, parent["id"], "Vorbereitung", "manual")
    work = item(owner, space, parent["id"], "Regelmäßige Analyse", "automation")
    work = save(owner, space, work, goal="Erstes Ziel").json()
    schedule(owner, space, work)
    run = owner.post(
        f"/api/projects/{space}/items/{work['id']}/runs",
        json={"revision": work["revision"], "request_id": str(uuid4())},
    ).json()
    run = owner.post("/api/tasks/" + run["id"] + "/cancel").json()
    work = save(owner, space, work, goal="Neues Ziel", depends=[dependency["id"]]).json()
    assert restart(owner, run).status_code == 409
    save(owner, space, dependency, done=True).raise_for_status()
    fresh = restart(owner, run).json()
    assert fresh["project_item_id"] == work["id"] and "Neues Ziel" in fresh["prompt"]
    assert fresh["manual_run"] and fresh["routine_id"] and not fresh["routine_enabled"]
    seen = []
    monkeypatch.setattr(
        "native_worker.respond", lambda task, *args: seen.append(task) or "Vollständiger Bericht"
    )
    execute(fresh["id"])
    finished=owner.get("/api/tasks/"+fresh["id"]).json()
    assert finished["state"]=="completed",finished.get("error")
    assert seen[0]["project_run"]
    runs = owner.get(f"/api/projects/{space}/items/{work['id']}/runs").json()
    assert len(runs) == 2


@pytest.mark.parametrize('change', ['edit', 'withdraw'])
def test_plain_chat_rerun_rechecks_earlier_turn_sources(monkeypatch, change):
    """A plain retry is a conversation turn: the earlier turns' source receipts are checked as for a new turn."""
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')  # This case deliberately mocks worker.respond.
    owner, user = account()
    note = owner.post('/api/documents', json={'title': 'Quelle', 'body': 'Erste Fassung', 'ai_allowed': True}).json()
    first = owner.post('/api/tasks', json={
        'prompt': 'Lies die Quelle', 'idempotency_key': str(uuid4()),
        'attachments': [{'id': note['id'], 'kind': 'note', 'revision': note['revision'], 'mode': 'reference'}],
    }).json()
    monkeypatch.setattr('native_worker.respond', lambda *args: '{"action":"answer","text":"Gelesen"}')
    execute(first['id'])
    assert owner.get('/api/tasks/' + first['id']).json()['state'] == 'completed'
    child = owner.post('/api/tasks', json={
        'prompt': 'Weiter', 'parent_id': first['id'], 'idempotency_key': str(uuid4())}).json()
    child = owner.post('/api/tasks/' + child['id'] + '/cancel').json()
    update = {'body': 'Geänderte Fassung'} if change == 'edit' else {'ai_allowed': False}
    owner.patch('/api/documents/' + note['id'], json={**note, **update}).raise_for_status()
    fresh = restart(owner, child)
    assert fresh.status_code == 200, fresh.text
    called = []
    monkeypatch.setattr('native_worker.respond', lambda *args: called.append(args) or '{"action":"answer","text":"Neu"}')
    execute(fresh.json()['id'])
    finished = owner.get('/api/tasks/' + fresh.json()['id']).json()
    assert not called and finished['state'] == 'failed', (finished['state'], finished.get('error'), len(called))
    assert 'Frühere Quelle geändert' in finished['error'], finished['error']
