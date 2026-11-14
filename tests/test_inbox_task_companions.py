import json
from datetime import date,timedelta
from uuid import uuid4
import pytest
from fastapi import HTTPException
from database import connection
from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target,create,draft
from rust_tool_fixture import drive_tools as drive_tools, running, receipt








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
    import object_store as storage
    client,user=account()
    for index in range(500):create(client,{**draft(),'title':f'Planning task {index:03}','body':''})
    def forbidden(*args,**kwargs):raise AssertionError('List opened an object body')
    monkeypatch.setattr(storage.Objects,'open',forbidden)
    timings=[]
    for _ in range(20):
        start=time.perf_counter();response=client.get('/api/inbox/tasks?status=open');timings.append((time.perf_counter()-start)*1000)
        assert response.status_code==200,response.text
        assert len(response.json()['items'])==100 and response.json()['next']==100
    print('500_TASKS_PERF',json.dumps({'median_ms':statistics.median(timings),'p95_ms':sorted(timings)[18],'samples_ms':timings,'rows':500,'page_size':100}))
