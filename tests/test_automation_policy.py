from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools, finish_routine_jobs
from test_rust_api import rust_server as rust_server
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import json
import pytest
from server import automation_policy as policy
import automation_policy_oracle as oracle
from server.db import connection
from server.task_execution import execute
from test_auth import account
from test_project_watch import setup_watch, due

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_shared_model_budget_reserves_due_work_and_leaves_plain_jobs_running():
    from native_worker import routine_tick as tick
    client,user,_,_,_,watch=setup_watch()
    other,_=account()
    settings=client.put('/api/automation-budget',json={'daily_limit':8,'revision':0})
    assert settings.status_code==200
    assert settings.json()['limit']==7 and settings.json()['reserve']==1
    assert other.get('/api/automation-budget').json()['revision']==0
    assert client.put('/api/automation-budget',json={'daily_limit':20,'revision':0}).status_code==409
    first=due(watch)[0]
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',created=now()-interval '1 hour' WHERE id=%s",(first['id'],))
        for manual in [False]*6+[True]*3:
            db.execute("""INSERT INTO tasks(id,idempotency_key,request_hash,conversation_id,data_owner,actor_id,
                kind,prompt,title,state,routine_id,created,manual_run)
                SELECT gen_random_uuid(),gen_random_uuid(),request_hash,conversation_id,data_owner,actor_id,
                kind,prompt,title,'completed',routine_id,now()-interval '1 hour',%s FROM tasks WHERE id=%s""",(manual,first['id']))
    b=client.get('/api/automation-budget').json()
    assert b['remaining']==0 and b['priority_remaining']==1
    regular=client.post('/api/routines',json=dict(name='Regular',kind='assistant',quiet_start=0,quiet_end=0)).json()
    summary=client.post('/api/routines',json=dict(name='Plain reminder',kind='summary',quiet_start=0,quiet_end=0)).json()
    for r in (regular,summary):
        client.patch('/api/routines/'+r['id'],json=dict(enabled=True,revision=r['revision'])).raise_for_status()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now() WHERE id=ANY(%s::uuid[])",([r['id'] for r in (regular,summary,watch)],))
        db.execute("UPDATE routines SET next_review_at=now()-interval '1 second' WHERE id=%s",(watch['id'],))
    tick()
    finish_routine_jobs(watch["id"])
    with connection() as db:
        assert not db.execute('SELECT id FROM tasks WHERE routine_id=%s',(regular['id'],)).fetchone()
        deterministic=db.execute('SELECT id FROM tasks WHERE routine_id=%s',(summary['id'],)).fetchone()
        assert deterministic
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE routine_id=%s AND watch_review_at IS NOT NULL',(watch['id'],)).fetchone()['n']==1
    execute(deterministic['id'])
    assert client.get('/api/tasks/'+str(deterministic['id'])).json()['state']=='completed'
    assert client.get('/api/automation-budget').json()['priority_remaining']==0
    raised=client.put('/api/automation-budget',json=dict(revision=1,daily_limit=16))
    assert raised.json()['remaining']==6
    tick()
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE routine_id=%s',(regular['id'],)).fetchone()['n']==1


def test_same_short_term_review_pauses_only_the_stuck_topic(monkeypatch):
    client,_,_,_,_,watch=setup_watch()
    answer=json.dumps(dict(summary='No further action.',findings=[]))
    monkeypatch.setattr('server.task_execution.respond',lambda *a:answer)
    execute(due(watch)[0]['id'])
    for i in range(3):
        with connection() as db:
            db.execute("UPDATE routines SET next_review_at=now()-interval '1 second' WHERE id=%s",(watch['id'],))
        task=due(watch)[0]
        assert task['state']=='queued'
        execute(task['id'])
    with connection() as db:
        db.execute("UPDATE routines SET next_review_at=now()-interval '1 second' WHERE id=%s",(watch['id'],))
    assert len(due(watch))==4
    status=client.get('/api/observations').json()['items'][0]
    assert not status['enabled'] and status['project_error'].startswith('Mehrere kurzfristige Wiedervorlagen ohne Fortschritt.')


def test_causal_feedback_survives_events_and_pauses_one_routine():
    from server.content import event, personal_owner
    from native_worker import routine_tick as tick
    client,user=account()
    def routine(name):
        row=client.post('/api/routines',json=dict(name=name,kind='summary',trigger='document.changed',quiet_start=0,quiet_end=0)).json()
        client.patch('/api/routines/'+row['id'],json=dict(revision=row['revision'],enabled=True)).raise_for_status()
        return row
    first,second=routine('First'),routine('Healthy')
    chain=oracle.next_origin([],user['id'],first['id'])
    chain=oracle.next_origin(chain,user['id'],uuid4())
    with connection(user['id']) as db, policy.originating(chain):
        event(db,personal_owner(user),'document.changed',{'kind':'note','id':str(uuid4())})
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now() WHERE id IN (%s,%s)",(first['id'],second['id']))
    tick()
    with connection() as db:
        bad=db.execute('SELECT enabled,project_error FROM routines WHERE id=%s',(first['id'],)).fetchone()
        assert not bad['enabled'] and bad['project_error']==oracle.LOOP_REASON
        assert not db.execute('SELECT id FROM tasks WHERE routine_id=%s',(first['id'],)).fetchone()
        row=db.execute('SELECT engine_trace FROM tasks WHERE routine_id=%s',(second['id'],)).fetchone()
        assert row['engine_trace']['automation_origin']==oracle.next_origin(chain,user['id'],second['id'])


def test_two_project_automations_stop_at_first_return_to_origin():
    from test_projects import collection, create
    from test_code_triggers_v3 import test_saved, enable
    from test_code_block_v3 import node,plan
    from test_code_runtime_v3 import entry
    from code_clock import tick
    client,user=account()
    left,right=collection(client,'Left'),collection(client,'Right')
    parents={p['id']:create(client,p['id'],p['id'],'Activities')['id'] for p in (left,right)}
    left,right=[client.get('/api/project-collections/'+p['id']).json()['project'] for p in (left,right)]
    def linked(source,target):
        start=dict(kind='project',project_id=source['id'],revision=source['revision'],trigger={'kind':'project'})
        return entry(client,plan(start,node('create_task',{'project_id':target['id'],'parent_id':parents[target['id']]})))
    a,b=linked(left,right),linked(right,left)
    for item in (a,b):
        test_saved(client,item)
        enable(client,item).raise_for_status()
    client.put('/api/project-collections/'+left['id'],json=dict(revision=left['revision'],title='Left',notes='User change',archived=False)).raise_for_status()
    now=datetime.now(timezone.utc)
    for turn in range(6):
        at=now+timedelta(seconds=20*turn)
        tick(at)
    status=lambda item:client.get('/api/code-library/'+item['id']+'/block-trigger').json()
    assert status(a)['error']==oracle.LOOP_REASON and not status(a)['enabled']
    assert status(b)['enabled']
    with connection(user['id']) as db:
        for item in (a,b):
            live=db.execute("SELECT state,value FROM code_block_runs WHERE entry_id=%s AND NOT testing",(item['id'],)).fetchall()
            assert len(live)==1 and live[0]['state']=='completed'
        for project in (left,right):
            assert db.execute("SELECT count(*) AS n FROM project_items WHERE project_id=%s AND kind='manual'",(project['id'],)).fetchone()['n']==1


def test_code_waits_at_model_step_then_continues_once(monkeypatch):
    from code_clock import tick
    from test_code_block_v3 import node,plan
    from test_code_runtime_v3 import entry,start,advance
    from test_code_triggers_v3 import enable, clock_source, due as trigger_due
    client,user=account()
    monkeypatch.setattr('server.task_execution.respond', lambda *args,**kw:'{"text":"Checked"}')
    item=entry(client,plan(clock_source(),node('save_note','Before KI'),node('ai','First'),node('ai','Second'),node('save_note','After KI')))
    url,trial,_=start(client,item,True)
    for i in range(15):
        trial=advance(client,url,trial)
        if trial['state']=='completed':break
        step=trial['value']['steps'][trial['cursor']]
        if step.get('task_id'):execute(step['task_id'])
    assert trial['state']=='completed'
    client.put('/api/automation-budget',json=dict(revision=0,daily_limit=1)).raise_for_status()
    enable(client,item).raise_for_status()
    now=datetime.now(timezone.utc);trigger_due(item,now)
    for i in range(8):
        tick(now+timedelta(seconds=i))
        runs=client.get(url).json()
        live=next(r for r in runs if not r['testing'])
        for step in live['value']['steps']:
            if step.get('task_id'):execute(step['task_id'])
    assert live['value']['model_wait_until'] and live['state']=='running' and live['cursor']==3
    assert live['value']['executions']==3
    assert client.get('/api/automation-budget').json()['remaining']==0
    client.put('/api/automation-budget',json=dict(revision=1,daily_limit=2)).raise_for_status()
    for i in range(8,15):
        tick(now+timedelta(seconds=i))
        live=next(r for r in client.get(url).json() if not r['testing'])
        for step in live['value']['steps']:
            if step.get('task_id'):execute(step['task_id'])
    assert live['state']=='completed' and live['value']['executions']==5
    assert client.get('/api/automation-budget').json()['remaining']==0
    with connection(user['id']) as db:
        notes=db.execute("SELECT title FROM documents WHERE title IN ('Before KI','After KI') ORDER BY title").fetchall()
        assert [r['title'] for r in notes]==['After KI','Before KI']
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE idempotency_key LIKE %s",('block:'+live['id']+':%',)).fetchone()['n']==2


def test_final_regular_slot_serializes_competing_starts():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    client,user,_,_,_,watch=setup_watch()
    client.put('/api/automation-budget',json={'revision':0,'daily_limit':2}).raise_for_status()
    template=due(watch)[0]
    barrier=Barrier(2)
    def admit():
        with connection(user['id']) as db:
            barrier.wait(timeout=5)
            if not oracle.budget_status(db,user['id'],lock=True)['remaining']:
                return False
            db.execute("""INSERT INTO tasks(id,idempotency_key,request_hash,conversation_id,data_owner,actor_id,
                kind,prompt,title,state,routine_id) SELECT gen_random_uuid(),gen_random_uuid(),request_hash,
                conversation_id,data_owner,actor_id,kind,prompt,title,'completed',routine_id FROM tasks WHERE id=%s""",(template['id'],))
            return True
    with ThreadPoolExecutor(2) as pool:
        attempts=[pool.submit(admit) for _ in range(2)]
        assert sorted(job.result(timeout=10) for job in attempts)==[False,True]


def test_independent_events_are_deferred_without_pausing_or_consuming_the_cursor():
    client,user,_,_,_,watch=setup_watch()
    first=due(watch)[0]
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(first['id'],))
        for _ in range(5):
            db.execute("""INSERT INTO tasks(id,idempotency_key,request_hash,conversation_id,data_owner,actor_id,
                kind,prompt,title,state,routine_id) SELECT gen_random_uuid(),gen_random_uuid(),request_hash,
                conversation_id,data_owner,actor_id,kind,prompt,title,'completed',routine_id FROM tasks WHERE id=%s""",(first['id'],))
        now=datetime.now(timezone.utc)
    current=client.get('/api/documents/'+str(first['context_ids'][0])).json()
    client.patch('/api/documents/'+current['id'],json={**current,'body':'New independent information.'}).raise_for_status()
    assert len(due(watch))==6
    with connection() as db:
        row=db.execute('SELECT enabled,project_error,last_event,next_run FROM routines WHERE id=%s',(watch['id'],)).fetchone()
        assert row['enabled'] and row['project_error']==oracle.BURST_REASON
        assert now < row['next_run'] <= now+timedelta(minutes=5)
        db.execute("UPDATE tasks SET created=now()-interval '6 minutes' WHERE routine_id=%s",(watch['id'],))
    assert len(due(watch))==7
