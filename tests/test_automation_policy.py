from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
import automation_policy_oracle as oracle
from database import connection
from native_worker import execute
from test_auth import account
from accounts import no_quiet

pytestmark=pytest.mark.usefixtures('isolated_database')


def ready(client,name,kind='assistant',**fields):
    """An enabled routine that is due now."""
    row=client.post('/api/routines',json=dict(name=name,kind=kind,**fields)).json()
    client.patch('/api/routines/'+row['id'],json=dict(enabled=True,revision=row['revision'])).raise_for_status()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now() WHERE id=%s",(row['id'],))
    return row


def first_run(client,name='Counted'):
    """One automatic run of an ordinary routine, aged an hour; returns its task id as a copy template."""
    from native_worker import routine_tick as tick
    routine=ready(client,name)
    assert tick()==1
    with connection() as db:
        return db.execute("UPDATE tasks SET state='completed',created=now()-interval '1 hour' WHERE routine_id=%s RETURNING id",(routine['id'],)).fetchone()['id']


def test_shared_model_budget_counts_automatic_runs():
    from native_worker import routine_tick as tick
    client,user=account()
    other,_=account()
    no_quiet(client)
    # Eight runs of the size one run may use at most.
    settings=client.put('/api/automation-budget',json={'limit':8*oracle.RUN,'revision':0})
    assert settings.status_code==200
    assert settings.json()['limit']==8*oracle.RUN
    assert not {'reserve','priority_remaining','priority_resumes_at','daily_limit'}&set(settings.json())
    assert other.get('/api/automation-budget').json()['revision']==0
    assert client.put('/api/automation-budget',json={'limit':20*oracle.RUN,'revision':0}).status_code==409
    first=first_run(client)
    with connection() as db:
        oracle.spend(db,first,oracle.RUN)
        for manual in [False]*7+[True]*3:
            oracle.seed_run(db,first,oracle.RUN,manual=manual)
    assert client.get('/api/automation-budget').json()['remaining']==0
    regular=ready(client,'Regular')
    tick()
    with connection() as db:
        assert not db.execute('SELECT id FROM tasks WHERE routine_id=%s',(regular['id'],)).fetchone()
    raised=client.put('/api/automation-budget',json=dict(revision=1,limit=16*oracle.RUN))
    assert raised.json()['remaining']==8*oracle.RUN
    tick()
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE routine_id=%s',(regular['id'],)).fetchone()['n']==1


def test_a_run_that_used_more_than_was_held_back_for_it_counts_in_full():
    """Read-again text counts a tenth against the limit of a run, so a run can use more than the budget holds back."""
    client,_=account()
    no_quiet(client)
    client.put('/api/automation-budget',json={'limit':8*oracle.RUN,'revision':0}).raise_for_status()
    first=first_run(client)
    for state in ('queued','completed'):
        with connection() as db:oracle.spend(db,first,3*oracle.RUN,state=state)
        budget=client.get('/api/automation-budget').json()
        assert (budget['used'],budget['remaining'])==(3*oracle.RUN,5*oracle.RUN),(state,budget)


def test_two_project_automations_stop_at_first_return_to_origin():
    from test_projects import collection, create
    from test_code_triggers_v3 import test_saved, enable
    from code_plans import node,plan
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
    from code_plans import node,plan
    from test_code_runtime_v3 import entry,start,advance
    from test_code_triggers_v3 import enable, clock_source, due as trigger_due
    client,user=account()
    monkeypatch.setattr('native_worker.respond', lambda *args,**kw:'{"text":"Checked"}')
    item=entry(client,plan(clock_source(),node('save_note','Before KI'),node('ai','First'),node('ai','Second'),node('save_note','After KI')))
    url,trial,_=start(client,item,True)
    for i in range(15):
        trial=advance(client,url,trial)
        if trial['state']=='completed':break
        step=trial['value']['steps'][trial['cursor']]
        if step.get('task_id'):execute(step['task_id'])
    assert trial['state']=='completed'
    client.put('/api/automation-budget',json=dict(revision=0,limit=oracle.RUN)).raise_for_status()
    enable(client,item).raise_for_status()
    now=datetime.now(timezone.utc);trigger_due(item,now)
    def used_up(step):
        # The scripted model reports no counters: each model step used as much as one run may.
        execute(step['task_id'])
        with connection() as db:oracle.spend(db,step['task_id'],oracle.RUN)
    for i in range(8):
        tick(now+timedelta(seconds=i))
        runs=client.get(url).json()
        live=next(r for r in runs if not r['testing'])
        for step in live['value']['steps']:
            if step.get('task_id'):used_up(step)
    assert live['value']['model_wait_until'] and live['state']=='running' and live['cursor']==3
    assert live['value']['executions']==3
    assert client.get('/api/automation-budget').json()['remaining']==0
    client.put('/api/automation-budget',json=dict(revision=1,limit=2*oracle.RUN)).raise_for_status()
    for i in range(8,15):
        tick(now+timedelta(seconds=i))
        live=next(r for r in client.get(url).json() if not r['testing'])
        for step in live['value']['steps']:
            if step.get('task_id'):used_up(step)
    assert live['state']=='completed' and live['value']['executions']==5
    assert client.get('/api/automation-budget').json()['remaining']==0
    with connection(user['id']) as db:
        notes=db.execute("SELECT title FROM documents WHERE title IN ('Before KI','After KI') ORDER BY title").fetchall()
        assert [r['title'] for r in notes]==['After KI','Before KI']
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE idempotency_key LIKE %s",('block:'+live['id']+':%',)).fetchone()['n']==2


def test_final_regular_slot_serializes_competing_starts():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    client,user=account()
    no_quiet(client)
    client.put('/api/automation-budget',json={'revision':0,'limit':2*oracle.RUN}).raise_for_status()
    template=first_run(client)
    with connection() as db:oracle.spend(db,template,oracle.RUN)
    barrier=Barrier(2)
    def admit():
        with connection(user['id']) as db:
            barrier.wait(timeout=5)
            if not oracle.budget_status(db,user['id'],lock=True)['remaining']:
                return False
            oracle.seed_run(db,template,oracle.RUN)
            return True
    with ThreadPoolExecutor(2) as pool:
        attempts=[pool.submit(admit) for _ in range(2)]
        assert sorted(job.result(timeout=10) for job in attempts)==[False,True]


def test_independent_events_are_deferred_without_pausing_or_consuming_the_cursor():
    from native_worker import routine_tick as tick
    client,user=account()
    no_quiet(client)
    routine=client.post('/api/routines',json=dict(name='Burst',kind='assistant',prompt='Notice changes.',trigger='document.changed')).json()
    client.patch('/api/routines/'+routine['id'],json=dict(enabled=True,revision=routine['revision'])).raise_for_status()
    note=client.post('/api/documents',json=dict(title='Source',body='First information.')).json()
    def due():
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s",(routine['id'],))
        tick(datetime.now(timezone.utc))
        with connection() as db:
            return db.execute('SELECT id FROM tasks WHERE routine_id=%s',(routine['id'],)).fetchall()
    first=due()[0]
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(first['id'],))
        for _ in range(5):
            db.execute("""INSERT INTO tasks(id,idempotency_key,request_hash,conversation_id,data_owner,actor_id,
                kind,prompt,title,state,routine_id) SELECT gen_random_uuid(),gen_random_uuid(),request_hash,
                conversation_id,data_owner,actor_id,kind,prompt,title,'completed',routine_id FROM tasks WHERE id=%s""",(first['id'],))
        now=datetime.now(timezone.utc)
    client.patch('/api/documents/'+note['id'],json=dict(revision=note['revision'],title=note['title'],body='New independent information.')).raise_for_status()
    assert len(due())==6
    with connection() as db:
        row=db.execute('SELECT enabled,project_error,last_event,next_run FROM routines WHERE id=%s',(routine['id'],)).fetchone()
        assert row['enabled'] and row['project_error']==oracle.BURST_REASON
        assert now < row['next_run'] <= now+timedelta(minutes=5)
        db.execute("UPDATE tasks SET created=now()-interval '6 minutes' WHERE routine_id=%s",(routine['id'],))
    assert len(due())==7
