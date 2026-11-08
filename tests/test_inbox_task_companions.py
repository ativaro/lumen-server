import json
from datetime import date,timedelta
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server.code_content import resolve,authorize_snapshot
from server.code_blocks import parse
from server.db import connection
from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target,create,draft
from rust_tool_fixture import drive_tools as drive_tools, running, receipt


def test_task_templates_use_live_inputs_and_skip_empty_work(inbox_target):
    client,user=account()
    for identity in ('task_day','task_due'):
        value=client.get('/api/inbox/task-templates',params={'identity':identity}).json()
        assert parse(value['plan'])==value['plan']
        assert value['policy']=='read'
        source=json.loads(value['plan']['nodes'][0]['config'])
        assert source['trigger']['clock']['kind']=='daily'
        assert source['blocks'][0]['kind']=='inbox_tasks'
        assert value['plan']['nodes'][1]['kind']=='condition'
        response=client.post('/api/inbox/task-automations',json=dict(id=str(uuid4()),revision=1,name=value['title'],plan=value['plan'],policy=value['policy']))
        assert response.status_code==200,response.text
        assert response.json()['definition']['assistant_policy']=='read'
    assert client.get('/api/inbox/task-templates?identity=unknown').status_code==422
    with connection(user['id']) as db:
        assert resolve(db,[dict(kind='inbox_tasks',scope='open')],user)['text']==''


def test_live_task_content_reloads_and_preserves_permissions(inbox_target):
    client,user=account();other,foreign=account()
    item=create(client,{**draft(), 'title':'Choose finish','due':str(date.today())})
    block=dict(kind='inbox_tasks',scope='selected',ids=[item['id']])
    with connection(user['id']) as db:
        snapshot=resolve(db,[block],user)
        assert 'Choose finish' in snapshot['text']
        assert 'Private unknown text' not in snapshot['text'] # No object-body N+1 reads.
    with connection(foreign['id']) as db,pytest.raises(HTTPException):resolve(db,[block],foreign)
    client.patch('/api/inbox/tasks/'+item['id'],json={'revision':1,'done':True,'trashed':False})
    with connection(user['id']) as db:
        assert resolve(db,[block],user)['text']==''
        with pytest.raises(HTTPException):authorize_snapshot(db,snapshot,user)


def test_due_and_search_are_server_filters(inbox_target,drive_tools):
    client,user=account()
    today=date.today()
    due=create(client,{**draft(),'title':'Budget 100%','due':str(today-timedelta(days=1))})
    create(client,{**draft(),'title':'Later','due':str(today+timedelta(days=20))})
    done=create(client,{**draft(),'title':'Finished'})
    client.patch('/api/inbox/tasks/'+done['id'],json={'revision':1,'done':True,'trashed':False})
    assert [r['id'] for r in client.get('/api/inbox/tasks',params={'status':'due','on':str(today)}).json()['items']]==[due['id']]
    assert [r['id'] for r in client.get('/api/inbox/tasks',params={'search':'%'}).json()['items']]==[due['id']]
    assert [r['id'] for r in client.get('/api/inbox/tasks?status=done').json()['items']]==[done['id']]
    from server.assistant_tools import invoke
    task=running(client,user)
    arguments=dict(status='upcoming',on=today.isoformat())
    page=invoke(task,'lumen_inbox_tasks',arguments,receipt(task,'lumen_inbox_tasks',arguments))
    assert [str(r['id']) for r in page['items']]==[due['id']]
    with connection(user['id']) as db:
        result=resolve(db,[dict(kind='inbox_tasks',scope='due')],user)
        assert [r['id'] for r in result['groups'][0]['items']]==[due['id']]


def test_empty_tasks_never_start_model_or_send_notification(inbox_target):
    from test_code_runtime_v3 import start,advance
    client,user=account()
    value=client.get('/api/inbox/task-templates?identity=task_day').json()
    item=client.post('/api/inbox/task-automations',json=dict(id=str(uuid4()),revision=1,name=value['title'],plan=value['plan'],policy='read')).json()
    url,run,_=start(client,item)
    for _ in range(4):
        if run['state']=='completed':break
        run=advance(client,url,run)
    assert run['state']=='completed'
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM tasks').fetchone()
        assert not db.execute('SELECT 1 FROM notifications').fetchone()


def test_full_task_list_stays_bounded_and_does_not_read_bodies(inbox_target,monkeypatch):
    import time,statistics
    from server import storage
    client,user=account()
    for index in range(500):create(client,{**draft(),'title':f'Planning task {index:03}','body':''})
    def forbidden(*args,**kwargs):raise AssertionError('List opened an object body')
    monkeypatch.setattr(storage.Objects,'open',forbidden)
    timings=[]
    for _ in range(20):
        start=time.perf_counter();response=client.get('/api/inbox/tasks?status=open');timings.append((time.perf_counter()-start)*1000)
        assert response.status_code==200,response.text
        assert len(response.json()['items'])==100 and response.json()['next']==100
    from server.code_block_sources import input_value
    from server.inbox_automation_templates import template
    node=template('task_day')['plan']['nodes'][0]
    with connection(user['id']) as db:
        context=input_value(db,node,user)
    assert len(json.dumps(context))<10000
    assert context['content_sources'][0]['count']==500
    assert 'lumen_inbox_tasks' in context['text']
    print('500_TASKS_PERF',json.dumps({'median_ms':statistics.median(timings),'p95_ms':sorted(timings)[18],'samples_ms':timings,'rows':500,'page_size':100}))
