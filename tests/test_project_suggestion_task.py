from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from uuid import uuid4

from test_auth import account
from test_project_watch import setup_watch, due, output
from database import connection
from native_worker import execute
def finding(monkeypatch):
    client, user, project, _, note, routine = setup_watch()
    monkeypatch.setattr('native_worker.respond', lambda *args: output(note))
    task = due(routine)[0]
    execute(task['id'])
    suggestion = client.get(f'/api/projects/{project}/suggestions').json()[0]
    return client, user, project, note, routine, task, suggestion


def test_reviewed_task_is_idempotent_and_keeps_origin_without_starting_action(isolated_database, monkeypatch):
    client, user, project, note, routine, source, suggestion = finding(monkeypatch)
    url = f'/api/projects/{project}/suggestions/{routine["id"]}/task'
    body = dict(key=suggestion['key'], revision=suggestion['revision'], title='Meinen Termin abstimmen',
                notes='Eigener Text\n\nMit zwei Absätzen.')
    created = client.post(url, json=body)
    assert created.status_code == 200, created.text
    identity = created.json()['id']
    base = f'/api/project-collections/{project}/tasks'
    task = client.get(base+'/'+identity).json()
    assert task['title'] == body['title'] and task['notes'] == body['notes']
    assert task['origin'] == dict(id=str(source['id']), available=True)
    assert not task['done'] and task['action'] is None and task['reminder'] is None
    assert client.post(url, json=body).json() == dict(id=identity, created=False)
    assert client.post(url, json={**body, 'title':'Kein stilles Überschreiben'}).json()['id'] == identity
    assert client.get(base+'/'+identity).json()['title'] == body['title']
    assert len(client.get(base).json()['items']) == 1
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks WHERE routine_id=%s', (routine['id'],)).fetchone()['n'] == 1
        assert not db.execute('SELECT 1 FROM project_task_actions WHERE item_id=%s', (identity,)).fetchone()
        assert not db.execute('SELECT 1 FROM project_task_reminders WHERE item_id=%s', (identity,)).fetchone()
        db.execute('UPDATE tasks SET dismissed=true WHERE id=%s', (source['id'],))
    assert client.get(base+'/'+identity).json()['origin'] == dict(id=None, available=False)
    assert client.get(base+'/'+identity).json()['notes'] == body['notes']


def test_stale_foreign_and_invalid_suggestions_do_not_create_tasks(isolated_database, monkeypatch):
    client, user, project, note, routine, source, suggestion = finding(monkeypatch)
    url = f'/api/projects/{project}/suggestions/{routine["id"]}/task'
    body = dict(key=suggestion['key'], revision=suggestion['revision'], title='Geprüft', notes='Text')
    assert client.post(url, json={**body,'title':'\x00'}).status_code == 422
    assert client.post(url, json={**body,'revision':body['revision']+1}).status_code == 409
    other, _ = account()
    assert other.post(url, json=body).status_code in (403,404)
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (note['id'],))
    assert client.post(url, json=body).status_code == 409
    assert client.get(f'/api/project-collections/{project}/tasks').json()['items'] == []


def test_shared_project_copy_does_not_grant_original_conversation(isolated_database, monkeypatch):
    client, user, project, note, routine, source, suggestion = finding(monkeypatch)
    reader, person = account()
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project,person['id']))
    response = client.post(f'/api/projects/{project}/suggestions/{routine["id"]}/task', json=dict(
        key=suggestion['key'],revision=suggestion['revision'],title='Freigegebene Aufgabe',notes='Explizit geprüfter Text'))
    assert response.status_code == 200, response.text
    identity = response.json()['id']
    task = reader.get(f'/api/project-collections/{project}/tasks/{identity}').json()
    assert task['notes'] == 'Explizit geprüfter Text'
    assert task['origin'] == dict(id=None,available=False)
    assert reader.get('/api/tasks/'+str(source['id'])).status_code == 404
    assert reader.post(f'/api/projects/{project}/suggestions/{routine["id"]}/task',json=dict(
        key=suggestion['key'],revision=suggestion['revision'],title='Nicht berechtigt')).status_code in (403,404)
