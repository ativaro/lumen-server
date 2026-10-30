import json
from uuid import uuid4
from server.db import connection
from test_auth import account
from test_inbox_tasks import inbox_target, create, draft
from test_code_block_v3 import node, plan
from test_code_triggers_v3 import clock_source, test_saved, enable, due


def test_task_automation_reuses_code_and_keeps_task(inbox_target):
    client, user = account(); task = create(client, draft())
    value = plan(clock_source('Task snapshot'), node('notify'))
    body = dict(id=str(uuid4()), revision=task['revision'], name='Task helper', plan=value)
    url = '/api/inbox/tasks/' + task['id'] + '/automation'
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    entry = response.json()
    assert client.post(url, json=body).json()['id'] == entry['id']
    assert client.get('/api/code-library/' + entry['id']).json()['definition'] == entry['definition']
    assert json.loads(entry['definition']['flow']) == value
    assert not client.get('/api/code-library/' + entry['id'] + '/block-trigger').json()['enabled']
    assert client.get('/api/inbox/tasks/' + task['id']).json() == task
    other, _ = account()
    assert other.post(url, json=body).status_code == 404
    assert other.get('/api/code-library/' + entry['id']).status_code == 404
    assert client.post(url, json={**body, 'name': 'Changed request'}).status_code == 409
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM code_library').fetchone()['n'] == 1
        assert not db.execute('SELECT 1 FROM code_block_runs').fetchone()


def test_task_automation_checks_source_and_device_grants(inbox_target):
    from test_desktop_inbox import connect
    owner, user = account(); task = create(owner, draft())
    body = dict(id=str(uuid4()), revision=1, name='Task helper', plan=plan(clock_source('source'), node('notify')))
    url='/api/inbox/tasks/'+task['id']+'/automation'
    _, denied=connect(owner,user,['inbox'])
    assert denied.post(url,json=body).status_code == 403
    _, allowed=connect(owner,user,['inbox','code','tasks'])
    response=allowed.post(url,json=body)
    assert response.status_code == 200,response.text
    assert owner.post(url,json={**body,'id':str(uuid4()),'revision':2}).status_code==409
    assert owner.post(url,json={**body,'plan':{**body['plan'],'version':2}}).status_code==422
    owner.patch('/api/inbox/tasks/'+task['id'],json={'revision':1,'done':False,'trashed':True})
    assert owner.post(url,json={**body,'revision':2,'id':str(uuid4())}).status_code==409


def test_task_automation_rejects_blank_name(inbox_target):
    client, _ = account(); task = create(client, draft())
    response = client.post('/api/inbox/tasks/' + task['id'] + '/automation', json={
        'id': str(uuid4()), 'revision': task['revision'], 'name': '   ',
        'plan': plan(clock_source('source'), node('notify'))})
    assert response.status_code == 422


def test_task_automation_requires_automatic_trigger_and_runs_on_server(inbox_target):
    from datetime import datetime, timedelta, timezone
    from server.code_block_triggers import tick
    client, user = account(); task = create(client, draft())
    url = '/api/inbox/tasks/' + task['id'] + '/automation'
    body = dict(id=str(uuid4()), revision=task['revision'], name='Automatic task',
                plan=plan({'kind':'text','text':'manual'}, node('notify')))
    assert client.post(url, json=body).status_code == 422
    body['plan'] = plan(clock_source('Scheduled task'), node('save_note', 'Automatic task result'))
    response = client.post(url, json=body); assert response.status_code == 200, response.text
    item = response.json()
    assert enable(client, item).status_code == 409
    test_saved(client, item)
    assert enable(client, item).status_code == 200
    now = datetime.now(timezone.utc); due(item, now)
    for second in range(3): tick(now + timedelta(seconds=second))
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE title='Automatic task result'").fetchone()['n'] == 1
        assert db.execute('SELECT count(*) n FROM code_block_runs WHERE NOT testing').fetchone()['n'] == 1
    assert client.get('/api/inbox/tasks/' + task['id']).json() == task
