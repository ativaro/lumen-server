"""Real PostgreSQL interleavings over the public Code, task and clock paths."""
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
from threading import Event
from time import monotonic, sleep
from psycopg import sql
from uuid import uuid4
import pytest
from psycopg.types.json import Jsonb
from test_auth import account
from test_code_library import make
from test_code_management import payload
from server.db import connection
import native_worker

pytestmark=pytest.mark.usefixtures('isolated_database')


def interleave(monkeypatch,module,name,first,second):
    ready,release,started=Event(),Event(),Event();original=getattr(module,name)
    def hold(*args,**kwargs):
        result=original(*args,**kwargs);ready.set()
        assert release.wait(5),'private race was not released'
        return result
    monkeypatch.setattr(module,name,hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        one=pool.submit(first)
        try:
            assert ready.wait(5),'first operation did not acquire its locks'
            def other():started.set();return second()
            two=pool.submit(other);assert started.wait(5)
        finally:release.set()
        return one.result(timeout=8),two.result(timeout=8)


@contextmanager
def archive_gate():
    """The native archive pauses inside its entry update, still holding its routine and entry locks."""
    with connection() as db:
        db.execute("""CREATE FUNCTION test_archive_gate() RETURNS trigger LANGUAGE plpgsql AS $f$ BEGIN
            IF NEW.archived AND NOT OLD.archived THEN PERFORM pg_advisory_xact_lock(96249102); END IF;
            RETURN NEW; END $f$""")
        db.execute('CREATE TRIGGER test_archive_gate BEFORE UPDATE ON code_library FOR EACH ROW EXECUTE FUNCTION test_archive_gate()')
    try:
        yield
    finally:
        with connection() as db:
            db.execute('DROP TRIGGER test_archive_gate ON code_library')
            db.execute('DROP FUNCTION test_archive_gate()')


def until(check,message):
    deadline=monotonic()+6
    while not (found:=check()):
        assert monotonic()<deadline,message
        sleep(.02)
    return found


def archive_then(first,second):
    """`first` archives and waits at the gate; `second` starts and queues behind its locks."""
    with archive_gate(),ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as holder:
            holder.execute('SELECT pg_advisory_xact_lock(96249102)')
            one=pool.submit(first)
            def gated():
                with connection() as probe:
                    return probe.execute("SELECT pid FROM pg_locks WHERE locktype='advisory' AND objid=96249102 AND NOT granted").fetchone()
            pid=until(gated,'archive did not reach its gate')['pid']
            two=pool.submit(second)
            def queued():
                with connection() as probe:
                    return two.done() or probe.execute('SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))) AS yes',(pid,)).fetchone()['yes']
            until(queued,'second operation did not wait for the archive')
        return one.result(timeout=8),two.result(timeout=8)


@pytest.mark.parametrize('archive_first',[True,False])
def test_archive_and_rerun_have_one_order_and_never_cancel(monkeypatch,archive_first):
    from server import code_library
    client,user=account();entry=make(client);base='/api/code-library/'+entry['id']
    task=client.post(base+'/runs',json={'idempotency_key':uuid4().hex}).json()
    with connection() as db:db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
    archive=lambda:client.put(base,json=payload(entry,archived=True))
    rerun=lambda:client.post('/api/tasks/'+task['id']+'/rerun',json={'revision':task['revision'],'request_id':str(uuid4())})
    if archive_first:
        one,two=archive_then(archive,rerun)
    else:one,two=interleave(monkeypatch,code_library,'check_task_entry',rerun,archive)
    assert one.status_code==200,one.text
    assert two.status_code==409,two.text
    assert client.get(base).json()['archived']==archive_first
    assert client.get('/api/tasks/'+task['id']).json()['state']=='completed'
    if not archive_first:assert client.get('/api/tasks/'+one.json()['id']).json()['state']=='queued'


def waiting(table,count):
    """Wait until other sessions block on a row lock of this table."""
    deadline=monotonic()+5
    while True:
        with connection() as db:
            found=db.execute("SELECT count(*) n FROM pg_stat_activity WHERE wait_event_type='Lock' AND query ILIKE %s",('%'+table+'%FOR UPDATE%',)).fetchone()['n']
        if found>=count:return
        assert monotonic()<deadline,'no session waits on '+table
        sleep(.02)


@pytest.mark.parametrize('archive_first',[True,False])
def test_archive_and_enable_keep_clock_paused(monkeypatch,archive_first):
    client,user=account();clock=client.post('/api/routines',json={'name':'Clock','kind':'assistant','prompt':'Read'}).json()
    entry=make(client,'automation',definition={'routine_id':clock['id']});base='/api/code-library/'+entry['id']
    archive=lambda:client.put(base,json=payload(entry,archived=True))
    enable=lambda:client.patch('/api/routines/'+clock['id'],json={'revision':clock['revision'],'enabled':True})
    if archive_first:
        one,two=archive_then(archive,enable)
        assert two.status_code==409,two.text
    else:
        # The native enable owns Routine and then waits for Entry; archive queues behind its Routine.
        with ThreadPoolExecutor(max_workers=2) as pool:
            with connection() as holder:
                holder.execute('SELECT 1 FROM code_library WHERE id=%s FOR UPDATE',(entry['id'],))
                first=pool.submit(enable);waiting('code_library',1)
                second=pool.submit(archive);waiting('routines',1)
            one,two=first.result(timeout=8),second.result(timeout=8)
        assert two.status_code==200,two.text
    assert one.status_code==200,one.text
    assert client.get(base).json()['archived']
    assert not client.get('/api/routines').json()[0]['enabled']


@pytest.mark.parametrize('rebind',[False,True])
def test_real_scheduler_start_wins_before_archive_or_rebind(monkeypatch,rebind):
    client,user=account();clock=client.post('/api/routines',json={'name':'Clock','kind':'assistant','prompt':'Read','quiet_start':0,'quiet_end':0}).json()
    entry=make(client,'automation',definition={'routine_id':clock['id']});base='/api/code-library/'+entry['id']
    replacement=client.post('/api/routines',json={'name':'Other clock','kind':'assistant','prompt':'Read'}).json()
    now=datetime.now(timezone.utc)
    with connection() as db:
        db.execute('UPDATE routines SET enabled=true,next_run=%s,code_plan=%s WHERE id=%s',(now-timedelta(minutes=1),Jsonb({'fixture':True}),clock['id']))
    change=payload(entry,definition={'routine_id':replacement['id']}) if rebind else payload(entry,archived=True)
    native_worker.routine_tick(now-timedelta(days=1))
    # A real insert barrier holds the native clock after it has locked the library and routine.
    with connection() as db:
        db.execute(sql.SQL("CREATE FUNCTION test_clock_gate() RETURNS trigger LANGUAGE plpgsql AS $f$ BEGIN IF NEW.routine_id={} THEN PERFORM pg_advisory_xact_lock(96249101); END IF; RETURN NEW; END $f$").format(sql.Literal(clock['id'])))
        db.execute('CREATE TRIGGER test_clock_gate BEFORE INSERT ON tasks FOR EACH ROW EXECUTE FUNCTION test_clock_gate()')
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            with connection() as holder:
                holder.execute('SELECT pg_advisory_xact_lock(96249101)')
                started=pool.submit(native_worker.routine_tick,now)
                deadline=monotonic()+6
                while True:
                    with connection() as probe:
                        waiting=probe.execute("SELECT pid FROM pg_locks WHERE locktype='advisory' AND objid=96249101 AND NOT granted").fetchone()
                    if waiting:
                        break
                    assert monotonic()<deadline,'Native clock did not reach the insert barrier'
                    sleep(.02)
                changed=pool.submit(client.put,base,json=change)
                deadline=monotonic()+6
                while True:
                    with connection() as probe:
                        blocked=probe.execute('SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))) AS yes',(waiting['pid'],)).fetchone()['yes']
                    if blocked:
                        break
                    assert monotonic()<deadline,'Code edit did not wait for the native clock'
                    sleep(.02)
            assert started.result(timeout=8)==1
            response=changed.result(timeout=8)
    finally:
        with connection() as db:
            db.execute('DROP TRIGGER test_clock_gate ON tasks')
            db.execute('DROP FUNCTION test_clock_gate()')
    assert response.status_code==409,response.text
    current=client.get(base).json();assert not current['archived']
    assert current['definition']==entry['definition']
    task=client.get('/api/tasks/'+current['last_task']).json()
    assert task['routine_id']==clock['id'] and task['state']=='queued'


def test_archive_wins_before_real_scheduler_tick(monkeypatch):
    client,user=account();clock=client.post('/api/routines',json={'name':'Clock','kind':'assistant','prompt':'Read','quiet_start':0,'quiet_end':0}).json()
    entry=make(client,'automation',definition={'routine_id':clock['id']});base='/api/code-library/'+entry['id']
    now=datetime.now(timezone.utc)
    with connection() as db:db.execute('UPDATE routines SET enabled=true,next_run=%s,code_plan=%s WHERE id=%s',(now-timedelta(minutes=1),Jsonb({'fixture':True}),clock['id']))
    archived,_=archive_then(lambda:client.put(base,json=payload(entry,archived=True)),lambda:native_worker.routine_tick(now))
    assert archived.status_code==200,archived.text
    native_worker.routine_tick(now)
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE routine_id=%s',(clock['id'],)).fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']==0


def simultaneous(first,second):
    # both start together without a lock-acquisition barrier; the native writer has no Python hook.
    with ThreadPoolExecutor(max_workers=2) as pool:
        one=pool.submit(first);two=pool.submit(second)
        return one.result(timeout=8),two.result(timeout=8)


def test_adopt_and_rebind_lock_complete_oppositely_ordered_sets():
    import json
    from test_code_creation import plan
    client,user=account();tool=make(client)
    flow=plan();flow['steps'][0].update(tool_id=tool['id'],tool_revision=1)
    # Entry order A1<A2 deliberately opposes routine order R1>R2; native IDs are random, so pick such a pair.
    created=[]
    while True:
        created.append(make(client,'automation',definition={'flow':json.dumps(flow)}))
        pairs=[(a,b) for a in created for b in created if a['id']<b['id'] and a['definition']['routine_id']>b['definition']['routine_id']]
        if pairs:targets=list(pairs[0]);break
        assert len(created)<12
    first,second=targets;r1=first['definition']['routine_id'];r2=second['definition']['routine_id']
    linked=make(client,'automation',definition={'routine_id':r2})
    adopt=payload(tool,definition={'prompt':'New reviewed instruction'},adopt=[{'id':e['id'],'revision':e['revision']} for e in targets])
    a,b=simultaneous(lambda:client.put('/api/code-library/'+tool['id'],json=adopt),lambda:client.put('/api/code-library/'+linked['id'],json=payload(linked,definition={'routine_id':r1})))
    assert a.status_code==200,a.text
    assert b.status_code==200,b.text
    for target in targets:
        flow=json.loads(client.get('/api/code-library/'+target['id']).json()['definition']['flow'])
        assert flow['steps'][0]['tool_revision']==2
        assert flow['steps'][0]['prompt']=='New reviewed instruction'


def test_historical_routine_rerun_and_reverse_rebind_share_one_lock_order(monkeypatch):
    client,user=account()
    clocks=[client.post('/api/routines',json={'name':name,'kind':'assistant','prompt':'Synthetic'}).json() for name in ('A','B')]
    clocks.sort(key=lambda c:c['id']);r1,r2=clocks
    entry=make(client,'automation',definition={'routine_id':r1['id']});base='/api/code-library/'+entry['id']
    task=client.post(base+'/runs',json={'idempotency_key':uuid4().hex}).json()
    with connection() as db:db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
    rebound=client.put(base,json=payload(entry,definition={'routine_id':r2['id']}));assert rebound.status_code==200,rebound.text
    entry=rebound.json()
    a,b=simultaneous(lambda:client.post('/api/tasks/'+task['id']+'/rerun',json={'revision':task['revision'],'request_id':str(uuid4())}),lambda:client.put(base,json=payload(entry,definition={'routine_id':r1['id']})))
    assert a.status_code==200,a.text
    assert b.status_code in (200,409),b.text
    assert client.get('/api/tasks/'+task['id']).json()['state']=='completed'
    assert client.get('/api/tasks/'+a.json()['id']).json()['state']=='queued'


def test_empty_entry_lookup_is_rechecked_after_historical_routine_lock(monkeypatch):
    from contextlib import contextmanager
    from server import task_control
    client,user=account()
    first=client.post('/api/routines',json={'name':'Standalone','kind':'summary','quiet_start':0,'quiet_end':0}).json()
    second=client.post('/api/routines',json={'name':'Current binding','kind':'summary'}).json()
    entry=make(client,'automation',definition={'routine_id':second['id']});base='/api/code-library/'+entry['id']
    now=datetime.now(timezone.utc)
    with connection() as db:db.execute('UPDATE routines SET enabled=true,next_run=%s WHERE id=%s',(now-timedelta(minutes=1),first['id']))
    native_worker.routine_tick(now)
    with connection() as db:
        task=db.execute("UPDATE tasks SET state='completed' WHERE routine_id=%s RETURNING *",(first['id'],)).fetchone()
    ready,release=Event(),Event();original=task_control.connection
    class Cursor:
        def __init__(self,cursor):self.cursor=cursor
        def fetchall(self):
            rows=self.cursor.fetchall()
            if not rows and not ready.is_set():
                ready.set();assert release.wait(5),'empty lookup race not released'
            return rows
        def __getattr__(self,key):return getattr(self.cursor,key)
    class DB:
        def __init__(self,db):self.db=db
        def execute(self,query,*args,**kwargs):
            cursor=self.db.execute(query,*args,**kwargs)
            # Gate the real empty ownership query, before any later routine lock.
            return Cursor(cursor) if 'SELECT e.id' in query and 'FROM code_library e' in query else cursor
        def __getattr__(self,key):return getattr(self.db,key)
    @contextmanager
    def controlled(*args,**kwargs):
        with original(*args,**kwargs) as db:yield DB(db)
    monkeypatch.setattr(task_control,'connection',controlled)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(lambda:client.post('/api/tasks/'+str(task['id'])+'/rerun',json={'revision':task['revision'],'request_id':str(uuid4())}))
        try:
            assert ready.wait(5),'empty ownership read did not occur'
            archived=client.put(base,json=payload(entry,definition={'routine_id':first['id']},archived=True))
            assert archived.status_code==200,archived.text
            with connection() as db:before=db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']
        finally:release.set()
        response=pending.result(timeout=8)
    assert response.status_code==409,response.text
    assert client.get(base).json()['archived']
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='completed'
    with connection() as db:assert db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']==before
