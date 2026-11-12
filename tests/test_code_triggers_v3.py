from datetime import datetime,timedelta,timezone
from uuid import uuid4
import pytest
from test_auth import account
from test_code_block_v3 import node,plan
from test_code_runtime_v3 import entry,start,advance
from server.db import connection
from server.data_ownership import DataOwner
from server.code_block_triggers import tick
from rust_tool_fixture import drive_tools as drive_tools

pytestmark=pytest.mark.usefixtures('isolated_database')


def clock_source(text='Scheduled'):
    return dict(kind='text',text=text,trigger=dict(kind='clock',timezone='Europe/Zurich',clock=dict(kind='interval',time='08:00',date='2026-10-19',days=[0],month_day=1,minutes=15)))


def enable(client,item,enabled=True):
    base='/api/code-library/'+item['id']+'/block-trigger';row=client.get(base).json()
    return client.patch(base,json=dict(revision=item['revision'],trigger_revision=row['revision'],enabled=enabled))


def test_saved(client,item):
    url,run,_=start(client,item,True)
    for _ in range(50):
        run=advance(client,url,run)
        if run['state']=='completed':return run
        assert run['state']=='running',run
    raise AssertionError('Synthetic direct test did not finish')


test_saved.__test__=False


def due(item,now):
    with connection() as db:db.execute('UPDATE code_block_triggers SET next_run=%s WHERE entry_id=%s',(now-timedelta(seconds=1),item['id']))


def test_clock_requires_matching_successful_test_and_has_no_parent_task():
    from test_code_management import payload
    client,user=account();item=entry(client,plan(clock_source(),node('save_note','Clock note')))
    assert enable(client,item).status_code==409
    tested=test_saved(client,item);response=enable(client,item);assert response.status_code==200,response.text
    assert response.json()['test_run_id']==tested['id']
    now=datetime.now(timezone.utc);due(item,now);tick(now);tick(now+timedelta(seconds=1));tick(now+timedelta(seconds=2))
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']==0
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Clock note'").fetchone()['n']==1
        assert db.execute('SELECT count(*) AS n FROM code_block_runs').fetchone()['n']==2
    changed=client.put('/api/code-library/'+item['id'],json=payload(item,title='Edited clock')).json()
    status=client.get('/api/code-library/'+item['id']+'/block-trigger').json();assert not status['enabled'] and status['test_run_id'] is None
    assert enable(client,changed).status_code==409


def test_single_drive_family_follows_only_real_replacement_heads():
    client,user=account()
    first=client.post('/api/files',files={'file':('watched.txt',b'First','text/plain')}).json()
    ref=dict(id=first['id'],kind='file',revision=first['version'],mode='reference')
    item=entry(client,plan(dict(kind='file',ref=ref,trigger={'kind':'file'}),node('save_note','File changed')))
    test_saved(client,item);assert enable(client,item).status_code==200
    now=datetime.now(timezone.utc);due(item,now);tick(now)
    assert len(client.get('/api/code-library/'+item['id']+'/block-runs').json())==1
    # A same-named independent file is not part of the approved version family.
    other=client.post('/api/files',files={'file':('unrelated.txt',b'Unrelated','text/plain')}).json();assert other['family']!=first['family']
    replacement=client.post('/api/files',data={'replaces':first['id']},files={'file':('watched.txt',b'Second content','text/plain')})
    assert replacement.status_code==200,replacement.text
    second=replacement.json();assert second['id']!=first['id'] and second['family']==first['family']
    due(item,now);tick(now);tick(now+timedelta(seconds=1))
    runs=client.get('/api/code-library/'+item['id']+'/block-runs').json();live=next(r for r in runs if not r['testing'])
    assert live['value']['event']['observed']['id']==second['id']
    assert live['value']['event']['observed']['family']==first['family']
    assert live['value']['context']['source_ref']['id']==second['id']
    with connection(user['id']) as db:assert db.execute("SELECT body FROM documents WHERE title='File changed'").fetchone()['body']=='Second content'
    due(item,now);tick(now);assert len(client.get('/api/code-library/'+item['id']+'/block-runs').json())==2


def test_project_snapshot_uses_current_collection_revision_and_ignores_self_append():
    from test_projects import collection
    client,user=account();project=collection(client);ref=dict(project_id=project['id'],revision=project['revision'])
    item=entry(client,plan(dict(kind='project',**ref,trigger={'kind':'project'}),node('project_note',ref)))
    test_saved(client,item);assert enable(client,item).status_code==200
    response=client.put('/api/project-collections/'+project['id'],json=dict(revision=project['revision'],title=project['title'],notes='External change',archived=False));assert response.status_code==200,response.text
    new=response.json();now=datetime.now(timezone.utc);due(item,now);tick(now);tick(now+timedelta(seconds=1))
    runs=client.get('/api/code-library/'+item['id']+'/block-runs').json();live=next(r for r in runs if not r['testing'])
    assert live['state']=='completed',live
    assert live['value']['context']['project_revision']==new['revision']
    current=client.get('/api/project-collections/'+project['id']).json()['project'];assert current['revision']==new['revision']+1
    due(item,now);tick(now);assert len(client.get('/api/code-library/'+item['id']+'/block-runs').json())==2


def test_manual_run_continues_without_browser_and_delay_never_sleeps():
    client,user=account();item=entry(client,plan(dict(kind='text',text='Durable'),node('delay','30'),node('save_note','After server wait')))
    _,run,_=start(client,item);now=datetime.now(timezone.utc)
    tick(now);tick(now);tick(now+timedelta(seconds=29))
    waiting=client.get('/api/code-library/'+item['id']+'/block-runs').json()[0];assert waiting['cursor']==1 and waiting['value']['executions']==2
    tick(now+timedelta(seconds=31));tick(now+timedelta(seconds=32))
    assert client.get('/api/code-library/'+item['id']+'/block-runs').json()[0]['state']=='completed'
    with connection(user['id']) as db:assert db.execute("SELECT count(*) AS n FROM documents WHERE title='After server wait'").fetchone()['n']==1


def test_revoked_account_cannot_crash_other_scheduled_starts(monkeypatch):
    from server import code_block_triggers
    client,user=account();other,second_user=account()
    one=entry(client,plan(clock_source(),node('save_note','Revoked')));two=entry(other,plan(clock_source(),node('save_note','Allowed')))
    for account_client,item in ((client,one),(other,two)):test_saved(account_client,item);assert enable(account_client,item).status_code==200
    now=datetime.now(timezone.utc)
    for item in (one,two):due(item,now)
    original=code_block_triggers.record
    def revoke(db,identity,*args,**kwargs):
        if str(identity)==one['id']:
            with connection() as admin:admin.execute('UPDATE users SET active=false WHERE id=%s',(user['id'],))
        return original(db,identity,*args,**kwargs)
    monkeypatch.setattr(code_block_triggers,'record',revoke)
    tick(now);tick(now+timedelta(seconds=1))
    with connection() as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Revoked'").fetchone()
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Allowed'").fetchone()['n']==1


def test_waiting_batch_does_not_starve_a_later_ready_run():
    for index in range(20):
        if index%7==0:client,user=account()
        item=entry(client,plan(dict(kind='text',text='Later'),node('delay','3600'),node('notify')))
        url,run,_=start(client,item);run=advance(client,url,run);advance(client,url,run)
    with connection() as db:db.execute("UPDATE code_block_runs SET updated=now()-interval '1 hour'")
    fast=entry(client,plan(dict(kind='text',text='Ready'),node('save_note','Ready despite waits')))
    start(client,fast);now=datetime.now(timezone.utc)
    for offset in range(3):tick(now+timedelta(seconds=offset))
    with connection(user['id']) as db:assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Ready despite waits'").fetchone()['n']==1


def test_file_revocation_pauses_and_requires_explicit_reactivation():
    client,user=account();file=client.post('/api/files',files={'file':('explicit.txt',b'Only this file','text/plain')}).json()
    _,manager=account();project=uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Selected file project')",(project,manager['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,user['id']))
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s',(DataOwner(manager['id'],project),file['id']))
    ref=dict(id=file['id'],kind='file',revision=file['version'],mode='reference')
    item=entry(client,plan(dict(kind='file',ref=ref,trigger={'kind':'file'}),node('notify')))
    test_saved(client,item);assert enable(client,item).status_code==200
    with connection() as db:db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(project,user['id']))
    now=datetime.now(timezone.utc);due(item,now);tick(now)
    status=client.get('/api/code-library/'+item['id']+'/block-trigger').json();assert not status['enabled'] and status['error']
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,user['id']))
    tick(now+timedelta(seconds=20));assert not client.get('/api/code-library/'+item['id']+'/block-trigger').json()['enabled']
    assert enable(client,item).status_code==200
    assert len(client.get('/api/code-library/'+item['id']+'/block-runs').json())==1


def test_task_status_event_triggers_without_fake_collection_revision():
    from test_projects import collection,create,save
    client,user=account();project=collection(client);parent=create(client,project['id'],project['id'],'Goal');task=create(client,project['id'],parent['id'],'Done?','manual')
    current=client.get('/api/project-collections/'+project['id']).json()['project']
    item=entry(client,plan(dict(kind='project',project_id=project['id'],revision=current['revision'],trigger={'kind':'project'}),node('notify')))
    test_saved(client,item);assert enable(client,item).status_code==200
    assert save(client,project['id'],task,done=True).status_code==200
    assert client.get('/api/project-collections/'+project['id']).json()['project']['revision']==current['revision']
    now=datetime.now(timezone.utc);due(item,now);tick(now);tick(now+timedelta(seconds=1))
    live=next(r for r in client.get('/api/code-library/'+item['id']+'/block-runs').json() if not r['testing'])
    assert live['state']=='completed' and live['value']['context']['project_status']=='completed'
    assert live['value']['event']['observed']['event_id']>0


def test_once_schedule_becomes_paused_after_its_completed_run():
    from zoneinfo import ZoneInfo
    client,user=account();future=(datetime.now(timezone.utc)+timedelta(hours=1)).astimezone(ZoneInfo('Europe/Zurich')).replace(second=0,microsecond=0)
    source=clock_source();source['trigger']['clock'].update(kind='once',date=future.date().isoformat(),time=future.strftime('%H:%M'))
    item=entry(client,plan(source,node('notify')));test_saved(client,item);assert enable(client,item).status_code==200
    tick(future+timedelta(seconds=1));tick(future+timedelta(seconds=2))
    status=client.get('/api/code-library/'+item['id']+'/block-trigger').json();assert not status['enabled'] and status['next_run'] is None


def test_interval_clock_distinguishes_both_repeated_hour_instants():
    client,user=account();item=entry(client,plan(clock_source(),node('notify')))
    test_saved(client,item);assert enable(client,item).status_code==200
    for slot in (datetime(2026,10,25,0,15,tzinfo=timezone.utc),datetime(2026,10,25,1,15,tzinfo=timezone.utc)):
        with connection() as db:db.execute('UPDATE code_block_triggers SET next_run=%s WHERE entry_id=%s',(slot,item['id']))
        tick(slot);tick(slot+timedelta(seconds=1));tick(slot+timedelta(seconds=1))
    with connection(user['id']) as db:
        rows=db.execute("SELECT idempotency_key FROM code_block_runs WHERE entry_id=%s AND NOT testing",(item['id'],)).fetchall()
        assert len(rows)==2 and rows[0]['idempotency_key']!=rows[1]['idempotency_key']


def test_edit_pause_covers_all_open_runs_and_keeps_child_tasks_on_stale_and_success():
    client,user=account();item=entry(client,plan(dict(kind='text',text='Explicit edit'),node('ai','Summarize'),node('notify')))
    for index in range(7):
        url,run,_=start(client,item)
        if index==0:run=advance(client,url,advance(client,url,run))
    assert len(client.get(url).json())==7
    base='/api/code-library/'+item['id']+'/block-trigger';status=client.get(base).json()
    with connection(user['id']) as db:before=db.execute('SELECT id,state,revision FROM code_block_runs ORDER BY id').fetchall()
    payload=dict(revision=item['revision'],trigger_revision=status['revision']+1,enabled=False,pause_runs=True)
    assert client.patch(base,json=payload).status_code==409
    with connection(user['id']) as db:assert db.execute('SELECT id,state,revision FROM code_block_runs ORDER BY id').fetchall()==before
    response=client.patch(base,json={**payload,'trigger_revision':status['revision']});assert response.status_code==200,response.text
    with connection(user['id']) as db:
        after=db.execute('SELECT id,state,revision FROM code_block_runs ORDER BY id').fetchall()
        assert len(after)==7 and all(row['state']=='paused' and row['revision']==old['revision']+1 for row,old in zip(after,before))
        assert db.execute('SELECT state FROM tasks').fetchone()['state']=='queued'


@pytest.mark.parametrize('scheduled',[True,False])
def test_locked_entry_never_blocks_another_ready_entry(scheduled):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    client,user=account();one=entry(client,plan(clock_source() if scheduled else {'kind':'text','text':'One'},node('notify')));two=entry(client,plan(clock_source() if scheduled else {'kind':'text','text':'Two'},node('notify')))
    now=datetime.now(timezone.utc)
    if scheduled:
        for item in (one,two):test_saved(client,item);assert enable(client,item).status_code==200;due(item,now)
    else:
        for item in (one,two):start(client,item)
    ready=Event()
    with connection(user['id']) as held,ThreadPoolExecutor(max_workers=1) as pool:
        held.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE',(one['id'],))
        def work():
            try:tick(now)
            finally:ready.set()
        task=pool.submit(work)
        try:finished=ready.wait(2)
        finally:held.rollback()
        task.result(timeout=5)
    assert finished,'A locked entry held up an unrelated ready automation'
    with connection(user['id']) as db:
        run=db.execute('SELECT cursor FROM code_block_runs WHERE entry_id=%s AND NOT testing',(two['id'],)).fetchone()
        assert run and run['cursor']==1


@pytest.mark.parametrize('scheduled',[True,False])
def test_stale_error_cleanup_cannot_overwrite_new_user_revision(monkeypatch,scheduled):
    from contextlib import contextmanager
    from fastapi import HTTPException
    from server import code_block_triggers,code_block_runtime
    client,user=account();item=entry(client,plan(clock_source() if scheduled else {'kind':'text','text':'Retry'},node('notify')));now=datetime.now(timezone.utc)
    if scheduled:test_saved(client,item);assert enable(client,item).status_code==200;due(item,now)
    else:url,run,_=start(client,item)
    original=code_block_triggers.connection;changed={}
    @contextmanager
    def user_changes_after_transaction(*args,**kwargs):
        try:
            with original(*args,**kwargs) as db:yield db
        finally:
            if args and args[0]==user['id'] and not changed:
                changed['started']=True
                if scheduled:
                    response=enable(client,item);assert response.status_code==200,response.text;changed['revision']=response.json()['revision']
                else:
                    current=client.get(url).json()[0];paused=advance(client,url,current,'pause');resumed=advance(client,url,paused,'resume');changed['revision']=resumed['revision']
    monkeypatch.setattr(code_block_triggers,'connection',user_changes_after_transaction)
    if scheduled:
        monkeypatch.setattr(code_block_triggers,'dispatch',lambda *args:(_ for _ in ()).throw(HTTPException(409,'Old trigger error')))
    else:
        advance_original=code_block_runtime.advance
        def fail_next(db,item,run,command,*args,**kwargs):
            if command=='next':raise HTTPException(409,'Old run error')
            return advance_original(db,item,run,command,*args,**kwargs)
        monkeypatch.setattr(code_block_runtime,'advance',fail_next)
    tick(now)
    assert changed.get('revision')
    if scheduled:
        current=client.get('/api/code-library/'+item['id']+'/block-trigger').json();assert current['enabled'] and current['revision']==changed['revision']
    else:
        current=client.get(url).json()[0];assert current['state']=='running' and current['revision']==changed['revision']


def test_old_open_runs_remain_visible_after_newer_completed_tests_and_can_close():
    client,user=account();item=entry(client,plan(clock_source(),node('notify')));open_ids=set()
    for _ in range(7):
        _,run,_=start(client,item);open_ids.add(run['id'])
    for _ in range(6):test_saved(client,item)
    url='/api/code-library/'+item['id']+'/block-runs';runs=client.get(url).json()
    assert {r['id'] for r in runs if r['state'] not in ('completed','cancelled')}==open_ids
    assert len([r for r in runs if r['state']=='completed'])==5
    assert enable(client,item).status_code==409
    for run in runs:
        if run['id'] in open_ids:advance(client,url,run,'cancel')
    assert enable(client,item).status_code==200


def test_collection_metadata_distinguishes_active_trigger_from_completed_test():
    from test_code_blocks import make
    client,user=account();manual=entry(client,plan(None,node('notify')));legacy=make(client,[('manual',''),('notify','')])
    scheduled=entry(client,plan(clock_source(),node('notify')));test_saved(client,scheduled);assert enable(client,scheduled).status_code==200
    items={row['id']:row for row in client.get('/api/code-library').json()['items']}
    assert items[scheduled['id']]['block_state']=='completed' and items[scheduled['id']]['block_trigger_enabled'] is True
    assert items[manual['id']]['block_trigger_enabled'] is None and items[legacy['id']]['block_trigger_enabled'] is None
    assert enable(client,scheduled,False).status_code==200
    assert client.get('/api/code-library/'+scheduled['id']).json()['block_trigger_enabled'] is False


@pytest.mark.parametrize('scheduled',[True,False])
def test_worker_completion_without_project_event_changes_snapshot_and_fences_effect(monkeypatch,scheduled,drive_tools):
    import json
    from test_projects import collection,create,save
    from server.code_block_sources import project_event
    from server.worker import execute
    client,user=account();project=collection(client);parent=create(client,project['id'],project['id'],'Goal');analysis=create(client,project['id'],parent['id'],'Analyze','analysis')
    response=save(client,project['id'],analysis,goal='Describe the provided project basis');assert response.status_code==200,response.text;analysis=response.json()
    response=client.post('/api/projects/'+project['id']+'/items/'+analysis['id']+'/runs',json={'revision':analysis['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text;task=response.json()
    current=client.get('/api/project-collections/'+project['id']).json()['project'];source=dict(kind='project',project_id=project['id'],revision=current['revision'])
    if scheduled:source['trigger']={'kind':'project'}
    item=entry(client,plan(source,node('save_note','Project status body')))
    if scheduled:test_saved(client,item);assert enable(client,item).status_code==200
    else:url,run,_=start(client,item);run=advance(client,url,run)
    with connection(user['id']) as db:before=project_event(db,project['id'])
    respond=lambda task,*args,**kwargs:json.dumps({'action':'answer','text':'Completed project result'}) if task.get('_service_schema') else 'Completed project result'
    monkeypatch.setattr('server.worker.respond',respond)
    monkeypatch.setattr('server.engine.respond',respond)
    execute(task['id']);assert client.get('/api/tasks/'+task['id']).json()['state']=='completed'
    with connection(user['id']) as db:assert project_event(db,project['id'])==before
    if scheduled:
        now=datetime.now(timezone.utc);due(item,now);tick(now);tick(now+timedelta(seconds=1))
        live=next(row for row in client.get('/api/code-library/'+item['id']+'/block-runs').json() if not row['testing'])
        assert live['state']=='completed' and live['value']['context']['project_status']=='completed'
    else:
        run=advance(client,url,run);assert run['state']=='failed'
        with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Project status body'").fetchone()


def test_own_project_task_updates_only_its_expected_metadata_and_never_self_triggers():
    from test_projects import collection,create,save
    client,user=account();project=collection(client);parent=create(client,project['id'],project['id'],'Goal');old=create(client,project['id'],parent['id'],'Existing task','manual')
    current=client.get('/api/project-collections/'+project['id']).json()['project']
    source=dict(kind='project',project_id=project['id'],revision=current['revision'],trigger={'kind':'project'})
    item=entry(client,plan(source,node('create_task',dict(project_id=project['id'],parent_id=parent['id'])),node('notify')))
    test_saved(client,item);assert enable(client,item).status_code==200
    assert save(client,project['id'],old,done=True).status_code==200
    now=datetime.now(timezone.utc);due(item,now)
    for offset in range(3):tick(now+timedelta(seconds=offset))
    live=next(row for row in client.get('/api/code-library/'+item['id']+'/block-runs').json() if not row['testing']);assert live['state']=='completed',live
    with connection(user['id']) as db:assert db.execute("SELECT count(*) AS n FROM project_items WHERE kind='manual'").fetchone()['n']==2
    due(item,now);tick(now);assert len(client.get('/api/code-library/'+item['id']+'/block-runs').json())==2
