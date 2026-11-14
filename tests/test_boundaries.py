from test_auth import account
from test_account_sync import share
from database import connection
import task_oracle as jobs
from uuid import uuid4
from fastapi import HTTPException
import pytest

pytestmark = pytest.mark.usefixtures('isolated_database')


def test_search_and_device_target_cannot_cross_user():
    a, u = account()
    b, v = account()
    marker = 'private-' + uuid4().hex
    assert b.post('/api/documents',json=dict(title=marker,body='private')).status_code == 200
    assert a.get('/api/search',params={'q':marker}).json() == []
    device = b.post('/api/devices',json=dict(name='Other desktop')).json()
    assert a.post('/api/tasks',json=dict(target=device['id'],prompt='test',idempotency_key=str(uuid4()))).status_code == 403


def test_role_revocation_stops_queued_work():
    from native_worker import execute
    a, u = account()
    b, v = account()
    shared = share(u,v,'editor')
    task = jobs.submit(jobs.NewTask(data_owner=shared,prompt='test',kind='summary',idempotency_key=str(uuid4())),v)
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,v['id']))
    execute(str(task['id']))
    with connection() as db:
        row = db.execute('SELECT state,result FROM tasks WHERE id=%s',(task['id'],)).fetchone()
    assert row['state'] == 'failed' and not row['result']
    assert b.get('/api/tasks/' + str(task['id'])).status_code == 404


def test_private_backup_reports_cannot_be_published_into_shared_projects(isolated_database):
    # A backup report inherits its destination from the conversation; a project conversation is not private.
    from test_project_chat import setup, start
    client, _, project, _ = setup()
    parent = start(client, project).json()['task']
    report = client.post('/api/tasks', json=dict(kind='backup_check', prompt='Report', parent_id=parent['id'],
                                                 idempotency_key=str(uuid4())))
    assert report.status_code == 403, report.text

