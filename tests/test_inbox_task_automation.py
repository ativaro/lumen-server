import json
from uuid import UUID, uuid4
from server.db import connection
from test_auth import account
from test_inbox_tasks import inbox_target, create, draft
from test_code_block_v3 import node, plan


def test_task_automation_reuses_code_and_keeps_task(inbox_target):
    client, user = account(); task = create(client, draft())
    value = plan({'kind': 'text', 'text': 'Task snapshot'}, node('notify'))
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
    body = dict(id=str(uuid4()), revision=1, name='Task helper', plan=plan({'kind':'text','text':'source'}, node('notify')))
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
        'plan': plan({'kind':'text','text':'source'}, node('notify'))})
    assert response.status_code == 422
