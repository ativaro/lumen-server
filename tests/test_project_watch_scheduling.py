from rust_tool_fixture import finish_routine_jobs
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import time
import pytest
from datetime import datetime, timedelta, timezone

import native_worker as task_execution

import native_worker
from server.db import connection
from native_worker import routine_tick as tick
from test_project_watch_calendar import fixture


@pytest.mark.parametrize('external', [False, True])
def test_one_hundred_unchanged_ticks_do_not_create_model_jobs(isolated_database, monkeypatch, tmp_path, external):
    from test_project_watch import setup_watch, due, output
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    if external:
        _, _, _, _, routine = fixture()
        result = '{"summary":"Keine Handlung nötig.","findings":[]}'
    else:
        _, _, _, _, note, routine = setup_watch()
        result = output(note)
    calls = []
    def answer(*args):
        calls.append(True)
        return result
    monkeypatch.setattr(task_execution, 'respond', answer)
    task_execution.execute(due(routine)[0]['id'])
    # Force each tick due, including external probes, instead of skipping future next_run.
    for _ in range(100):
        assert len(due(routine)) == 1
    assert calls == [True]


@pytest.mark.parametrize('external', [False, True])
@pytest.mark.parametrize('interrupted', [False, True])
def test_unchanged_sources_recover_after_failed_or_interrupted_check(isolated_database, monkeypatch, tmp_path, external, interrupted):
    from test_project_watch import setup_watch, due, output
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    if external:
        client, project, _, _, routine = fixture()
        answer = '{"summary":"Keine Handlung nötig.","findings":[]}'
    else:
        client, _, project, _, note, routine = setup_watch()
        answer = output(note)
    first = due(routine)[0]
    if interrupted:
        with connection() as db:
            db.execute("UPDATE tasks SET state='running',lease_until=now()-interval '1 second' WHERE id=%s", (first['id'],))
            native_worker.recover_expired(db)
    else:
        def fail(*args):
            raise RuntimeError('Vorübergehend nicht erreichbar.')
        monkeypatch.setattr(task_execution, 'respond', fail)
        task_execution.execute(first['id'])
    retry = due(routine)
    assert len(retry) == 2
    assert retry[0]['id'] != first['id'] and retry[0]['state'] == 'queued'
    monkeypatch.setattr(task_execution, 'respond', lambda *args: answer)
    task_execution.execute(retry[0]['id'])
    assert client.get('/api/tasks/' + str(retry[0]['id'])).json()['state'] == 'completed'
    assert len(due(routine)) == 2


def test_retries_stop_after_three_attempts_for_unchanged_sources(isolated_database, monkeypatch, tmp_path):
    from test_project_watch import setup_watch, due
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, _, project, _, note, routine = setup_watch()
    def fail(*args):
        raise RuntimeError('Vorübergehend nicht erreichbar.')
    monkeypatch.setattr(task_execution, 'respond', fail)
    for attempt in range(3):
        tasks = due(routine)
        assert len(tasks) == attempt + 1
        task_execution.execute(tasks[0]['id'])
        notices = client.get('/api/notifications/feed?view=attention').json()['items']
        assert len(notices) == 1
        if attempt == 0:
            first = notices[0]
            client.post('/api/notifications/' + str(first['id']), json=dict(revision=first['state_revision'], read=True)).raise_for_status()
        else:
            assert notices[0]['id'] == first['id'] and notices[0]['read']
    assert len(due(routine)) == 3
    assert client.get('/api/projects/' + project + '/watch').json()['routine']['project_error']
    # A changed source starts a fresh check and clears the old problem only after success.
    from test_project_watch import output
    note = client.patch('/api/documents/' + note['id'], json={**note, 'body':'Neue bestätigte Lieferung am 23. Oktober.'}).json()
    monkeypatch.setattr(task_execution, 'respond', lambda *args: output(note))
    task_execution.execute(due(routine)[0]['id'])
    assert client.get('/api/notifications/' + str(first['id'])).json()['resolved']
    assert not client.get('/api/projects/' + project + '/watch').json()['routine']['project_error']


def test_failed_timed_review_retries_without_losing_review_identity(isolated_database, monkeypatch, tmp_path):
    import json
    from test_project_watch import setup_watch, due, output
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, _, _, _, note, routine = setup_watch()
    monkeypatch.setattr(task_execution, 'respond', lambda *args: output(note))
    task_execution.execute(due(routine)[0]['id'])
    review = datetime.now(timezone.utc) - timedelta(seconds=1)
    with connection() as db:
        db.execute('UPDATE routines SET next_review_at=%s WHERE id=%s', (review, routine['id']))
    timed = due(routine)[0]
    def fail(*args):
        raise RuntimeError('Vorübergehend nicht erreichbar.')
    monkeypatch.setattr(task_execution, 'respond', fail)
    task_execution.execute(timed['id'])
    retry = due(routine)[0]
    assert retry['id'] != timed['id'] and retry['watch_review_at'] == timed['watch_review_at']
    monkeypatch.setattr(task_execution, 'respond', lambda *args: json.dumps(dict(summary='Keine Handlung nötig.', findings=[])))
    task_execution.execute(retry['id'])
    assert client.get('/api/tasks/' + str(retry['id'])).json()['state'] == 'completed'
    assert len(due(routine)) == 3


def test_failed_check_cannot_retry_after_source_permission_is_revoked(isolated_database, monkeypatch, tmp_path):
    from test_project_watch import setup_watch, due
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, _, project, _, note, routine = setup_watch()
    calls = []
    def fail(*args):
        calls.append(True)
        raise RuntimeError('Vorübergehend nicht erreichbar.')
    monkeypatch.setattr(task_execution, 'respond', fail)
    task_execution.execute(due(routine)[0]['id'])
    client.patch('/api/documents/' + note['id'], json={**note, 'ai_allowed':False}).raise_for_status()
    assert len(due(routine)) == 1 and calls == [True]
    assert not client.get('/api/projects/' + project + '/watch').json()['routine']['enabled']


def test_slow_external_source_does_not_block_scheduler(isolated_database):
    client, project, url, event, routine = fixture()
    now=datetime.now(timezone.utc)
    tick(now - timedelta(days=1))
    with connection() as db:
        db.execute('UPDATE routines SET next_run=%s WHERE id=%s',(now-timedelta(seconds=1),routine['id']))
    with connection() as db:
        db.execute('LOCK TABLE inbox_calendar_events IN ACCESS EXCLUSIVE MODE')
        start=time.monotonic()
        tick(now)
        assert time.monotonic()-start < .3
    with connection() as db:
        jobs=db.execute("SELECT args FROM procrastinate_jobs WHERE task_name='lumen.watch.capture' AND status='todo'").fetchall()
        assert jobs==[{'args':dict(routine_id=str(routine['id']),revision=routine['revision'])}]
        assert not db.execute('SELECT 1 FROM tasks WHERE routine_id=%s',(routine['id'],)).fetchone()
    # Slow network reads, pause during I/O and recovery are exercised with real TLS in test_rust_watch_jobs.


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




def test_model_review_time_wakes_unchanged_sources_once(isolated_database, monkeypatch, tmp_path):
    import json
    from test_project_watch import setup_watch, due, output
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client,user,project,_,note,routine=setup_watch()
    review=datetime.now(timezone.utc)+timedelta(hours=2)
    value=json.loads(output(note));value['next_review_at']=review.isoformat()
    monkeypatch.setattr(task_execution,'respond',lambda *args:json.dumps(value))
    first=due(routine)[0];task_execution.execute(first['id'])
    with connection() as db:
        row=db.execute('SELECT * FROM routines WHERE id=%s',(routine['id'],)).fetchone()
        assert row['next_review_at']==review
    assert len(due(routine))==1
    with connection() as db:
        now=datetime.now(timezone.utc)
        db.execute('UPDATE routines SET next_review_at=%s,next_run=%s WHERE id=%s',
                   (now-timedelta(seconds=1),now-timedelta(seconds=1),routine['id']))
    tick(now)
    finish_routine_jobs(routine["id"])
    with connection() as db:
        tasks=db.execute('SELECT * FROM tasks WHERE routine_id=%s ORDER BY created',(routine['id'],)).fetchall()
        assert len(tasks)==2 and tasks[-1]['watch_review_at'] is not None
        assert db.execute('SELECT next_review_at FROM routines WHERE id=%s',(routine['id'],)).fetchone()['next_review_at'] is None
    tick(now+timedelta(seconds=1))
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks WHERE routine_id=%s',(routine['id'],)).fetchone()['n']==2


def test_review_time_obeys_quiet_hours_and_source_revocation(isolated_database, monkeypatch, tmp_path):
    from test_project_watch import setup_watch, due, output
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,_,note,routine=setup_watch()
    monkeypatch.setattr(task_execution,'respond',lambda *args:output(note))
    first=due(routine)[0];task_execution.execute(first['id'])
    now=datetime.now(timezone.utc).replace(hour=2)
    with connection() as db:
        db.execute("UPDATE routines SET next_review_at=%s,next_run=%s,timezone='UTC',quiet_start=22,quiet_end=7 WHERE id=%s",(now-timedelta(minutes=1),now-timedelta(minutes=1),routine['id']))
    tick(now)
    finish_routine_jobs(routine["id"])
    with connection() as db:
        row=db.execute('SELECT * FROM routines WHERE id=%s',(routine['id'],)).fetchone()
        assert row['next_review_at'] is not None and row['next_run'].hour==7
    client.patch('/api/documents/'+note['id'],json={**note,'ai_allowed':False}).raise_for_status()
    tick(now.replace(hour=8))
    finish_routine_jobs(routine["id"])
    with connection() as db:
        assert not db.execute('SELECT enabled FROM routines WHERE id=%s',(routine['id'],)).fetchone()['enabled']
        assert db.execute('SELECT count(*) n FROM tasks WHERE routine_id=%s',(routine['id'],)).fetchone()['n']==1


def test_review_time_requires_bounded_explicit_timezone():
    import json
    import pytest
    from server.project_watch import parse
    for value in ['2027-01-01T09:00:00', (datetime.now(timezone.utc)-timedelta(hours=1)).isoformat(),
                  (datetime.now(timezone.utc)+timedelta(days=400)).isoformat()]:
        with pytest.raises(RuntimeError):
            parse(json.dumps(dict(summary='Nothing changed',findings=[],next_review_at=value)),[])


def test_exhausted_rolling_budget_is_visible_and_does_not_consume_saved_review(isolated_database):
    daily_limit = 8
    from test_project_watch import setup_watch,due
    client,user,project,_,_,routine=setup_watch()
    client.put('/api/automation-budget',json={'revision':0,'daily_limit':daily_limit}).raise_for_status()
    first=due(routine)[0]
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',created=now()-interval '2 hours' WHERE id=%s",(first['id'],))
        for _ in range(daily_limit-1):
            db.execute("INSERT INTO tasks(id,idempotency_key,request_hash,conversation_id,data_owner,actor_id,kind,prompt,title,state,routine_id,created) SELECT gen_random_uuid(),gen_random_uuid(),request_hash,conversation_id,data_owner,actor_id,kind,prompt,title,'completed',routine_id,now()-interval '1 hour' FROM tasks WHERE id=%s",(first['id'],))
        review=datetime.now(timezone.utc)-timedelta(seconds=2)
        db.execute('UPDATE routines SET next_run=%s,next_review_at=%s WHERE id=%s',(review,review,routine['id']))
    tick()
    finish_routine_jobs(routine["id"])
    current=client.get('/api/projects/'+project+'/watch').json()['routine']
    assert current['budget']['remaining']==0
    resume=datetime.fromisoformat(current['budget']['resumes_at'])
    assert datetime.now(timezone.utc)+timedelta(hours=21)<resume<datetime.now(timezone.utc)+timedelta(hours=23)
    assert datetime.fromisoformat(current['effective_review_at'])>=resume
    assert datetime.fromisoformat(current['next_review_at'])==review
    assert datetime.fromisoformat(current['next_run'])>=resume
    assert client.get('/api/observations').json()['items'][0]['budget']==current['budget']
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==daily_limit

    # Only the expired run frees one slot; the saved review can then proceed once.
    with connection() as db:
        db.execute("UPDATE tasks SET created=now()-interval '24 hours 1 second' WHERE id=%s",(first['id'],))
        db.execute('UPDATE routines SET next_run=now() WHERE id=%s',(routine['id'],))
    tick()
    finish_routine_jobs(routine["id"])
    with connection() as db:
        rows=db.execute('SELECT state FROM tasks WHERE actor_id=%s',(user['id'],)).fetchall()
        assert len(rows)==daily_limit+1 and sum(r['state']=='queued' for r in rows)==1
