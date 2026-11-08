from uuid import uuid4
import pytest
from rust_tool_fixture import drive_tools as drive_tools
from server import notifications, service_access
from server.db import connection
from test_auth import account
from test_service_access import setup_service, SECRET
from test_mobile_push_reconnect import connect

pytestmark = pytest.mark.usefixtures('drive_tools')


def question(owner, user):
    task = owner.post('/api/tasks', json={'prompt':'Welche Fassung?', 'idempotency_key':str(uuid4())}).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Welche Fassung soll ich verwenden?' WHERE id=%s", (task['id'],))
    with connection(user['id']) as db:
        identity = notifications.publish(db, user['id'], user['data_owner'], 'Welche Fassung?', 'Entwurf oder Finale?',
                                         kind='question', key='question:' + task['id'], task_id=task['id'],
                                         origin={'kind': 'task', 'id': task['id']}, attention=True)
        row = notifications.owned(db, identity, user)
    return task, row


def test_reply_continues_the_existing_conversation_exactly_once_and_completes_only_the_message():
    owner, user = account()
    task, row = question(owner, user)
    path = '/api/notifications/' + str(row['id']) + '/reply'
    body = {'revision':row['state_revision'], 'text':'Bitte verwende die finale Fassung.', 'request_id':str(uuid4())}
    first = owner.post(path, json=body)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result['task']['parent_id'] == task['id'] and result['task']['conversation_id'] == task['conversation_id']
    assert result['task']['prompt'] == body['text']
    assert result['notification']['read'] and result['notification']['resolved']
    assert owner.post(path, json=body).json()['task']['id'] == result['task']['id']
    assert owner.post(path, json={**body,'request_id':str(uuid4())}).status_code == 409
    assert len(owner.get('/api/tasks').json()) == 2


def test_reply_rechecks_owner_revision_and_device_grants_without_creating_work():
    owner, user = account()
    other, _ = account()
    _, row = question(owner, user)
    path = '/api/notifications/' + str(row['id']) + '/reply'
    body = {'revision':row['state_revision'], 'text':'Finale', 'request_id':str(uuid4())}
    assert other.post(path, json=body).status_code == 404
    owner.post('/api/notifications/' + str(row['id']), json={'revision':row['state_revision'],'read':True}).raise_for_status()
    assert owner.post(path, json=body).status_code == 409
    phone, identity = connect(owner)
    owner.put('/api/devices/' + identity + '/permissions', json={'capabilities':['notifications']}).raise_for_status()
    assert phone.post(path, json={**body,'revision':row['state_revision']+1}).status_code == 403
    assert len(owner.get('/api/tasks').json()) == 1


def decision(monkeypatch):
    owner, user, config = setup_service(monkeypatch, always=True)
    call = owner.post('/api/services/' + config['id'] + '/calls', json={
        'id':str(uuid4()), 'operation':'change', 'body':{'title':'Freigegeben', 'secret':SECRET},
    }).json()
    assert call['state'] == 'pending'
    with connection(user['id']) as db:
        identity = notifications.publish(db,user['id'],user['data_owner'],'Dienstaktion prüfen',
                                         kind='decision',key='call:'+call['id'],origin={'kind':'service_call','id':call['id']})
    return owner,user,config,call,'/api/notifications/'+str(identity)


def test_decision_is_read_only_until_explicit_confirmation_and_does_not_replay(monkeypatch):
    owner, user, _, call, path = decision(monkeypatch)
    sent=[]
    monkeypatch.setattr(service_access,'send',lambda cfg,op,body:sent.append(body) or (200,{'ok':True}))
    other,_ = account()
    assert other.get(path+'/decision').status_code == 404
    preview=owner.get(path+'/decision')
    assert preview.status_code == 200 and SECRET not in preview.text
    assert preview.json()['call']['id'] == call['id'] and not sent
    assert owner.post(path,json={'revision':1,'resolved':True}).status_code == 409
    body={'revision':preview.json()['revision'],'choice':'approve'}
    result=owner.post(path+'/decision',json=body)
    assert result.status_code == 200 and result.json()['notification']['resolved']
    assert len(sent)==1
    assert owner.post(path+'/decision',json=body).status_code==200 and len(sent)==1


def test_decision_rechecks_current_service_revision_and_mobile_permission(monkeypatch):
    owner,user,config,_,path = decision(monkeypatch)
    sent=[]
    monkeypatch.setattr(service_access,'send',lambda *a:sent.append(True) or (200,{}))
    phone,identity=connect(owner)
    owner.put('/api/devices/'+identity+'/permissions',json={'capabilities':['notifications']}).raise_for_status()
    assert phone.get(path+'/decision').status_code==403
    assert phone.post(path+'/decision',json={'revision':1,'choice':'approve'}).status_code==403
    owner.post('/api/services', json={**config, 'revision':1, 'title':'Changed service'}).raise_for_status()
    assert owner.post(path+'/decision',json={'revision':1,'choice':'approve'}).status_code==409
    assert not sent
    decline=owner.post(path+'/decision',json={'revision':1,'choice':'decline'})
    assert decline.status_code==200, decline.text
    assert decline.json()['notification']['resolved'] and not sent


def test_task_linked_approval_resumes_without_holding_an_inbox_lock(monkeypatch,tmp_path):
    import json
    from server import worker
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path/'data'))
    owner,user,service=setup_service(monkeypatch,always=True)
    sent=[]
    monkeypatch.setattr(service_access,'send',lambda *a:sent.append(True) or (200,{}))
    monkeypatch.setattr(worker,'respond',lambda *a:json.dumps({'action':'call','service_id':service['id'],'operation':'change','body':{'title':'Approved'}}))
    task=owner.post('/api/tasks',json={'prompt':'Change the selected service','service_ids':[service['id']],'idempotency_key':str(uuid4())}).json()
    worker.execute(task['id'])
    row=owner.get('/api/notifications/feed?view=attention').json()['items'][0]
    assert row['kind']=='decision' and row['origin']['kind']=='service_call'
    path='/api/notifications/'+str(row['id'])+'/decision'
    phone,identity=connect(owner)
    owner.put('/api/devices/'+identity+'/permissions',json={'capabilities':['notifications','services']}).raise_for_status()
    assert phone.get(path).status_code==403
    assert phone.post(path,json={'revision':row['state_revision'],'choice':'approve'}).status_code==403
    assert owner.post(path,json={'revision':row['state_revision'],'choice':'acknowledge'}).status_code==409
    response=owner.post(path,json={'revision':row['state_revision'],'choice':'approve'})
    assert response.status_code==200,response.text
    assert response.json()['notification']['resolved'] and len(sent)==1
    assert owner.get('/api/tasks/'+task['id']).json()['state']=='queued'
