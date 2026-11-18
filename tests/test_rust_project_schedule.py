"""Native project timers retain existing scheduler and permission contracts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from database import connection
from test_auth import account
from test_projects import collection, create, save
from test_project_automation import setup, due
from test_rust_api import rust_server as rust_server, auth
# Routine jobs run against an isolated database with the native routine fixtures, as in test_project_automation.
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools


def test_native_schedule_activation_is_atomic_and_uses_existing_scheduler(rust_server):
    owner, user = account()
    project = collection(owner)['id']
    _, item = setup(owner, project)
    path = f"/api/projects/{project}/items/{item['id']}/automation"
    body = {'revision':item['revision'], 'enabled':False}
    empty = rust_server.put(path, headers=auth(owner), json=body)
    assert empty.status_code == 200 and empty.json() is None
    assert rust_server.put(path, headers=auth(owner), json={**body, 'routine_revision':None}).status_code == 422
    body['enabled'] = True
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _:rust_server.put(path, headers=auth(owner), json=body), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
    saved = next(r.json() for r in results if r.status_code == 200)
    assert saved['user_id'] == str(user['id']) and saved['enabled']
    assert datetime.fromisoformat(saved['next_run']) > datetime.now(timezone.utc)+timedelta(minutes=59)
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM routines WHERE project_item_id=%s', (item['id'],)).fetchone()['n'] == 1
    due(item['id'])
    runs = owner.get(f"/api/projects/{project}/items/{item['id']}/runs").json()
    assert len(runs) == 1 and runs[0]['state'] == 'queued'
    paused = rust_server.put(path, headers=auth(owner), json={**body, 'enabled':False, 'routine_revision':saved['revision']})
    assert paused.status_code == 200 and not paused.json()['enabled'], paused.text


def test_native_schedule_checks_membership_and_preserves_disabled_owner(rust_server):
    owner, user = account()
    editor, editor_user = account()
    reader, reader_user = account()
    project = collection(owner)['id']
    _, item = setup(owner, project)
    with connection() as db:
        for person, role in ((editor_user, 'editor'), (reader_user, 'reader')):
            db.execute('INSERT INTO project_collection_members VALUES(%s,%s,%s)', (project,person['id'],role))
    path = f"/api/projects/{project}/items/{item['id']}/automation"
    body = {'revision':item['revision'], 'enabled':True, 'routine_revision':0}
    assert rust_server.put(path, headers=auth(reader), json=body).status_code in (403,404)
    saved = rust_server.put(path, headers=auth(owner), json=body).json()
    disabled = rust_server.put(path, headers=auth(editor), json={**body, 'enabled':False, 'routine_revision':saved['revision']})
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()['user_id'] == str(user['id'])
    activated = rust_server.put(path, headers=auth(editor), json={**body, 'routine_revision':disabled.json()['revision']})
    assert activated.status_code == 200, activated.text
    assert activated.json()['user_id'] == str(editor_user['id'])


def test_native_schedule_waits_for_dependencies_at_run_time(rust_server):
    owner, _ = account()
    project = collection(owner)['id']
    parent, item = setup(owner, project)
    dependency = create(owner, project, parent['id'], 'Finish first', 'manual')
    item = save(owner, project, item, depends=[dependency['id']]).json()
    path = f"/api/projects/{project}/items/{item['id']}/automation"
    result = rust_server.put(path, headers=auth(owner), json={'revision':item['revision'], 'enabled':True})
    assert result.status_code == 200, result.text
    due(item['id'])
    assert owner.get(f"/api/projects/{project}/items/{item['id']}/runs").json() == []


@pytest.mark.parametrize('change', ['source', 'item', 'parent'])
def test_native_schedule_rejects_invalid_context_without_creating_timer(rust_server, change):
    owner, _ = account()
    project = collection(owner)['id']
    parent, item = setup(owner, project)
    note = owner.post('/api/documents', json={'title':'Material', 'body':'A source', 'ai_allowed':True}).json()
    item = save(owner, project, item, attachments=[{'id':note['id'], 'kind':'note', 'revision':1, 'mode':'reference'}]).json()
    with connection() as db:
        if change == 'source':
            db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (note['id'],))
        elif change == 'item':
            db.execute('UPDATE project_items SET revision=revision+1 WHERE id=%s', (item['id'],))
        else:
            db.execute('UPDATE project_items SET archived=true WHERE id=%s', (parent['id'],))
    path = f"/api/projects/{project}/items/{item['id']}/automation"
    result = rust_server.put(path, headers=auth(owner), json={'revision':item['revision'], 'enabled':True})
    assert result.status_code in (403,409), result.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM routines WHERE project_item_id=%s', (item['id'],)).fetchone()['n'] == 0
