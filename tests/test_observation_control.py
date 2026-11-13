from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import assistant_tools, native_tools
from server.db import connection
from test_auth import account
from test_native_tools import running, rpc
from rust_tool_fixture import invoke_project_tool


def observation(client):
    note = client.post('/api/documents', json=dict(title='Unterlagen', body='Antwort noch offen.', ai_allowed=True)).json()
    identity = str(uuid4())
    saved = client.put('/api/observations/'+identity, json=dict(revision=0, enabled=True,
        title='Unterlagen nachverfolgen', prompt='Prüfe, ob die Antwort eingetroffen ist.',
        source_ids=[note['id']], quiet_start=0, quiet_end=0))
    saved.raise_for_status()
    return saved.json(), note


def schedule(saved):
    return dict(id=saved['id'], revision=saved['revision'], action='schedule',
                next_review_at=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat())


def test_native_followup_is_persisted_once_and_readable_after_reopening(isolated_database):
    client, user = account()
    saved, _ = observation(client)
    task = running(client, user)
    args = schedule(saved)
    with native_tools.binding(task, lambda: None) as native:
        result = rpc(native, 'tools/call', dict(name='lumen_observation_control', arguments=args), 2).json()['result']
        assert not result.get('isError'), result
        receipt = json.loads(result['content'][0]['text'])
        assert receipt['state'] == 'active' and receipt['revision'] == saved['revision']+1
        assert receipt['id'] == saved['id'] and receipt['next_review_at'] == args['next_review_at']
        replay = rpc(native, 'tools/call', dict(name='lumen_observation_control', arguments=args), 2).json()['result']
        assert not replay.get('isError') and json.loads(replay['content'][0]['text']) == receipt
    # A new client/tool session reads the same durable state, without the old connection.
    with native_tools.binding(running(client, user), lambda: None) as reopened:
        read = rpc(reopened, 'tools/call', dict(name='lumen_observation_read', arguments={'id':saved['id']}), 2).json()['result']
        current = json.loads(read['content'][0]['text'])
        assert current['revision'] == receipt['revision']
        assert current['next_review_at'] == args['next_review_at']
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM routines WHERE id=%s',(saved['id'],)).fetchone()['n'] == 1
    import subprocess
    import sys
    restarted = subprocess.run([sys.executable, '-c', '''
import json, sys
from uuid import UUID
from server.project_watch import personal_observation
row=personal_observation(UUID(sys.argv[1]), {'id':UUID(sys.argv[2])})
print(json.dumps({key:row[key] for key in ('id','revision','next_review_at')}, default=str))
''', saved['id'],str(user['id'])], capture_output=True, text=True, timeout=20)
    assert restarted.returncode == 0, 'Fresh process could not read the saved observation'
    reread = json.loads(restarted.stdout)
    assert reread['id'] == saved['id'] and reread['revision'] == receipt['revision']
    assert datetime.fromisoformat(reread['next_review_at']) == datetime.fromisoformat(args['next_review_at'])


def test_followup_rejects_stale_revoked_foreign_and_paused_without_widening_authority(isolated_database):
    client, user = account()
    saved, note = observation(client)
    task = running(client, user)
    args = schedule(saved)
    result = invoke_project_tool(task, 'lumen_observation_control', args, uuid4())
    with pytest.raises(HTTPException, match='409'):
        invoke_project_tool(task, 'lumen_observation_control', args, uuid4())
    args['revision'] = result['revision']
    foreign, foreign_user = account()
    with pytest.raises(HTTPException, match='404'):
        invoke_project_tool(running(foreign, foreign_user), 'lumen_observation_control', args, uuid4())
    client.patch('/api/documents/'+note['id'], json={**note, 'ai_allowed':False}).raise_for_status()
    with pytest.raises(HTTPException):
        invoke_project_tool(task, 'lumen_observation_control', args, uuid4())
    paused = invoke_project_tool(task, 'lumen_observation_control', dict(id=saved['id'], revision=result['revision'], action='pause'), uuid4())
    assert paused['state'] == 'paused' and paused['next_review_at'] is None
    with pytest.raises(HTTPException):
        invoke_project_tool(task, 'lumen_observation_control', {**args,'revision':paused['revision']}, uuid4())
    with connection(user['id']) as db:
        row = db.execute('SELECT * FROM routines WHERE id=%s', (saved['id'],)).fetchone()
        assert not row['enabled'] and row['revision'] == paused['revision']
        assert row['source_ids'] == saved['source_ids'] and row['preparation'] == saved['preparation']


@pytest.mark.parametrize('failure_at', ['dispatch', 'event_write'])
def test_failed_followup_write_never_returns_a_success_receipt(isolated_database, monkeypatch, failure_at):
    from server.task_execution import execute
    from server import rust_tools
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    client, user = account()
    saved, _ = observation(client)
    if failure_at == 'dispatch':
        original = rust_tools._run
        def fail(name, *args, **kwargs):
            if name == 'lumen_observation_control':
                raise RuntimeError('Synthetic dispatch failure')
            return original(name, *args, **kwargs)
        monkeypatch.setattr(rust_tools, '_run', fail)
    else:
        with connection() as db:
            db.execute("""CREATE FUNCTION lumen_test_fail_review() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN IF NEW.kind='observation.rescheduled' THEN RAISE EXCEPTION 'Synthetic write failure'; END IF;
                RETURN NEW; END $$""")
            db.execute('CREATE TRIGGER lumen_test_fail_review BEFORE INSERT ON events FOR EACH ROW EXECUTE FUNCTION lumen_test_fail_review()')
    decisions = iter([dict(action='tool',tool='lumen_observation_control',arguments=schedule(saved)),
                      dict(action='answer',text='Das Speichern ist fehlgeschlagen.')])
    monkeypatch.setattr('server.task_execution.respond', lambda *args:json.dumps(next(decisions)))
    task = client.post('/api/tasks', json=dict(prompt='Prüfe morgen nochmals.',idempotency_key=str(uuid4()))).json()
    execute(task['id'])
    calls = client.get('/api/tasks/'+task['id']+'/tools').json()
    assert len(calls) == 1 and calls[0]['state'] == 'failed'
    with connection(user['id']) as db:
        receipt = db.execute('SELECT result FROM assistant_tool_calls WHERE task_id=%s', (task['id'],)).fetchone()['result']
        assert 'error' in receipt and 'state' not in receipt
        if failure_at == 'dispatch':
            assert receipt['uncertain'] is True
    assert client.get('/api/observations/'+saved['id']).json()['revision'] == saved['revision']


def test_lost_ack_is_uncertain_but_readback_prevents_a_second_write(isolated_database, monkeypatch):
    from server import rust_tools
    client, user = account()
    saved, _ = observation(client)
    task = running(client, user)
    args = schedule(saved)
    original = rust_tools._run
    def lost_ack(*a, **kw):
        original(*a, **kw)
        raise RuntimeError('Synthetic response lost after commit')
    monkeypatch.setattr(rust_tools, '_run', lost_ack)
    result = assistant_tools.execute(task, 'lumen_observation_control', args, uuid4(), lambda:None)
    assert result['uncertain'] is True
    with pytest.raises(RuntimeError, match='nicht automatisch wiederholt'):
        assistant_tools.history(task)
    current = client.get('/api/observations/'+saved['id']).json()
    assert current['revision'] == saved['revision']+1 and current['next_review_at'] == args['next_review_at']
    from server.observation_tools import preparation_revision
    with connection(user['id']) as db:
        assert preparation_revision(db, dict(actor_id=user['id'], routine_id=saved['id'],
            routine_revision=current['revision'])) == saved['revision']
    monkeypatch.setattr(rust_tools, '_run', original)
    with pytest.raises(HTTPException, match='409'):
        invoke_project_tool(running(client,user), 'lumen_observation_control', args, uuid4())
    assert client.get('/api/observations/'+saved['id']).json()['revision'] == current['revision']


def test_review_replay_rechecks_source_permission(isolated_database):
    client, user = account()
    saved, note = observation(client)
    task = running(client, user)
    args = schedule(saved)
    with native_tools.binding(task, lambda: None) as native:
        request = dict(name='lumen_observation_control', arguments=args)
        assert not rpc(native, 'tools/call', request, 2).json()['result'].get('isError')
        client.patch('/api/documents/'+note['id'], json={**note,'ai_allowed':False}).raise_for_status()
        assert rpc(native, 'tools/call', request, 2).json()['result']['isError'] is True
    assert client.get('/api/observations/'+saved['id']).json()['revision'] == saved['revision']+1


def test_requested_review_survives_earlier_source_check(isolated_database, monkeypatch):
    from test_project_watch import due
    from server.task_execution import execute
    client, user = account()
    saved, _ = observation(client)
    args = schedule(saved)
    assistant_tools.execute(running(client, user), 'lumen_observation_control', args, uuid4(), lambda:None)
    earlier = due(saved)[0]
    monkeypatch.setattr('server.task_execution.respond', lambda *a:json.dumps(dict(summary='Noch keine Antwort.',findings=[])))
    execute(earlier['id'])
    assert client.get('/api/tasks/'+str(earlier['id'])).json()['state'] == 'completed'
    current = client.get('/api/observations/'+saved['id']).json()
    assert current['next_review_at'] == args['next_review_at']


def test_review_reports_quiet_hours_and_cancels_old_evaluation(isolated_database, monkeypatch):
    from test_project_watch import setup_watch, due, output
    from server.task_execution import execute
    client, user, project, _, note, saved = setup_watch()
    old = due(saved)[0]
    with connection(user['id']) as db:
        db.execute("UPDATE routines SET timezone='UTC',quiet_start=22,quiet_end=7 WHERE id=%s", (saved['id'],))
    requested = (datetime.now(timezone.utc)+timedelta(days=1)).replace(hour=23,minute=0,second=0,microsecond=0)
    from rust_tool_fixture import invoke_project_tool
    result = invoke_project_tool(running(client,user), 'lumen_project_watch_control',
        dict(project_id=project,revision=saved['revision'],action='schedule',next_review_at=requested.isoformat()),uuid4())
    assert datetime.fromisoformat(result['effective_review_at']) == (requested+timedelta(days=1)).replace(hour=7)
    monkeypatch.setattr('server.task_execution.respond', lambda *a:output(note))
    execute(old['id'])
    current = client.get('/api/projects/'+project+'/watch').json()['routine']
    assert current['next_review_at'] == requested.isoformat() and current['revision'] == result['revision']
    assert current['effective_review_at'] == result['effective_review_at']
    listed = next(row for row in client.get('/api/observations').json()['items'] if row['id'] == saved['id'])
    assert listed['effective_review_at'] == result['effective_review_at']
    assert client.get('/api/notifications/feed?view=proactive').json()['items'] == []


def test_conversation_tool_round_returns_the_saved_followup(isolated_database, monkeypatch):
    from server.task_execution import execute
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    client, user = account()
    saved, _ = observation(client)
    args = schedule(saved)
    decisions = iter([dict(action='tool',tool='lumen_observation_control',arguments=args),
                      dict(action='answer',text='Die angeforderte Wiedervorlage ist gespeichert.')])
    monkeypatch.setattr('server.task_execution.respond', lambda *a:json.dumps(next(decisions)))
    task = client.post('/api/tasks',json=dict(prompt='Prüfe morgen nochmals.',idempotency_key=str(uuid4()))).json()
    execute(task['id'])
    assert client.get('/api/tasks/'+task['id']).json()['state'] == 'completed'
    with connection(user['id']) as db:
        call = db.execute('SELECT * FROM assistant_tool_calls WHERE task_id=%s', (task['id'],)).fetchone()
        assert call['state'] == 'completed' and call['result']['next_review_at'] == args['next_review_at']
    assert client.get('/api/observations/'+saved['id']).json()['revision'] == call['result']['revision']


def test_review_control_and_receipt_do_not_fetch_external_content(isolated_database, monkeypatch):
    from test_project_watch_calendar import fixture
    client, project, _, _, saved = fixture()
    with connection() as db:
        user = {'id':db.execute('SELECT user_id FROM routines WHERE id=%s',(saved['id'],)).fetchone()['user_id']}
    def no_fetch(*a, **kw):
        raise AssertionError('Timing and receipt validation must not fetch external source contents')
    monkeypatch.setattr('server.calendar_shared.read_events', no_fetch)
    task = running(client,user)
    args = schedule(saved)
    args['project_id'] = project
    del args['id']
    result = assistant_tools.execute(task,'lumen_project_watch_control',args,uuid4(),lambda:None)
    assert result['state'] == 'active'
    assert assistant_tools.history(task)[0]['state'] == 'completed'


def test_pause_rechecks_device_revocation_at_the_write_boundary(isolated_database, monkeypatch):
    from server import rust_tools
    from test_observation_control_scopes import mobile_case, routine_state
    client, user, access, saved, task = mobile_case()
    before = routine_state(user, saved['id'])
    original = rust_tools.execute
    def revoke_then_write(*a, **kw):
        current = client.get(access).json()
        client.put(access, json={'areas':['notes'],'revision':current['revision']}).raise_for_status()
        return original(*a, **kw)
    monkeypatch.setattr(rust_tools, 'execute', revoke_then_write)
    with pytest.raises(HTTPException) as error:
        invoke_project_tool(task,'lumen_observation_control',dict(id=saved['id'],revision=saved['revision'],action='pause'),uuid4())
    assert error.value.status_code == 403
    assert routine_state(user, saved['id']) == before
