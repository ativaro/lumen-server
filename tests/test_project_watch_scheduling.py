import time
from datetime import datetime, timedelta, timezone

from server import project_watch, worker
from server.db import connection
from server.routines import tick
from test_project_watch_calendar import fixture


def test_slow_external_source_does_not_block_scheduler(isolated_database, monkeypatch):
    client, project, url, event, routine = fixture()
    jobs=[]
    class Queue:
        def configure_task(self, name, **options):
            assert name=='lumen.watch.capture' and options['queue']=='watch-sources'
            return self
        def defer(self, **args):jobs.append(args)
    monkeypatch.setattr(worker, '_dispatch_queue', Queue())
    capture=project_watch.capture
    def slow(*args, **kwargs):
        time.sleep(.6)
        return capture(*args, **kwargs)
    monkeypatch.setattr(project_watch, 'capture', slow)
    now=datetime.now(timezone.utc)
    with connection() as db:db.execute('UPDATE routines SET next_run=%s WHERE id=%s',(now-timedelta(seconds=1),routine['id']))
    start=time.monotonic();tick(now);elapsed=time.monotonic()-start
    print('scheduler_seconds',round(elapsed,4))
    assert elapsed < .3
    assert jobs==[dict(routine_id=str(routine['id']),revision=routine['revision'])]
    with connection() as db:
        assert not db.execute('SELECT 1 FROM tasks WHERE routine_id=%s',(routine['id'],)).fetchone()


def test_pausing_during_slow_probe_remains_responsive(isolated_database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    client,project,url,event,routine=fixture()
    entered,release=Event(),Event()
    capture=project_watch.capture
    def slow(*args,**kwargs):
        entered.set();assert release.wait(5)
        return capture(*args,**kwargs)
    monkeypatch.setattr(project_watch,'capture',slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(project_watch.probe,str(routine['id']),routine['revision'])
        try:
            assert entered.wait(3)
            current=client.get('/api/projects/'+project).json()['project']
            start=time.monotonic()
            response=client.put('/api/projects/'+project+'/watch',json=dict(revision=routine['revision'],project_revision=current['revision'],enabled=False,source_ids=[]))
            elapsed=time.monotonic()-start
            assert response.status_code==200,response.text
            assert elapsed<.3
            print('pause_during_probe_seconds',round(elapsed,4))
        finally:release.set()
        pending.result(timeout=5)
    with connection() as db:assert not db.execute('SELECT 1 FROM tasks WHERE routine_id=%s',(routine['id'],)).fetchone()


def test_watch_interval_is_saved_and_used(isolated_database):
    from server.routines import next_time
    client,project,url,event,routine=fixture()
    current=client.get('/api/projects/'+project).json()['project']
    response=client.put('/api/projects/'+project+'/watch',json=dict(revision=routine['revision'],project_revision=current['revision'],enabled=True,source_ids=routine['source_ids'],interval_minutes=60))
    assert response.status_code==200,response.text
    assert response.json()['interval_minutes']==60
    now=datetime.now(timezone.utc)
    assert next_time(response.json(),now)==now+timedelta(hours=1)
    assert client.put('/api/projects/'+project+'/watch',json=dict(revision=response.json()['revision'],project_revision=current['revision'],enabled=True,source_ids=routine['source_ids'],interval_minutes=1)).status_code==422


def test_temporary_source_failure_retries_but_revocation_pauses(isolated_database,monkeypatch):
    from fastapi import HTTPException
    client,project,url,event,routine=fixture()
    original=project_watch.capture
    def failure(*args,**kwargs):raise HTTPException(503,'Temporary fixture failure')
    monkeypatch.setattr(project_watch,'capture',failure)
    project_watch.probe(str(routine['id']),routine['revision'])
    current=client.get('/api/projects/'+project+'/watch').json()['routine']
    assert current['enabled'] and current['project_error']
    monkeypatch.setattr(project_watch,'capture',original)
    project_watch.probe(str(routine['id']),routine['revision'])
    assert not client.get('/api/projects/'+project+'/watch').json()['routine']['project_error']
    def denied(*args,**kwargs):raise HTTPException(403,'Revoked fixture')
    monkeypatch.setattr(project_watch,'capture',denied)
    project_watch.probe(str(routine['id']),routine['revision'])
    assert not client.get('/api/projects/'+project+'/watch').json()['routine']['enabled']
