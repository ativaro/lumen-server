from test_auth import account
from test_account_sync import share
from server.db import connection
from server import jobs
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
    assert a.get('/api/search',params={'workspace':str(uuid4()),'q':marker}).status_code == 410
    device = b.post('/api/devices',json=dict(name='Other desktop')).json()
    assert a.post('/api/tasks',json=dict(target=device['id'],prompt='test',idempotency_key=str(uuid4()))).status_code == 403


def test_role_revocation_stops_queued_work():
    from server.task_execution import execute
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


def test_private_backup_reports_cannot_be_published_into_shared_projects():
    from server.task_execution import execute
    a, u = account()
    _, guest = account()
    shared = share(u,guest)
    with pytest.raises(HTTPException) as caught:
        jobs.submit(jobs.NewTask(data_owner=shared,kind='backup_check',prompt='Report',idempotency_key=str(uuid4())),u)
    assert caught.value.status_code == 403
    for route,fields in [('/api/tasks',dict(kind='backup_check',prompt='Report',idempotency_key=str(uuid4()))),('/api/routines',dict(kind='backup_check',name='Backup report'))]:
        assert a.post(route,json={**fields,'workspace_id':str(shared.project_id)}).status_code == 422
        assert a.post(route,json=fields).status_code == 200
    legacy = jobs.submit(jobs.NewTask(data_owner=shared,kind='summary',prompt='Old report',idempotency_key=str(uuid4())),u)
    with connection() as db:
        db.execute("UPDATE tasks SET kind='backup_check' WHERE id=%s",(legacy['id'],))
    execute(str(legacy['id']))
    result = a.get('/api/tasks/' + str(legacy['id'])).json()
    assert result['state'] == 'failed' and not result['result']
