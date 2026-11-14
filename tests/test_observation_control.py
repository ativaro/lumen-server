from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

import tool_dispatch as assistant_tools
from database import connection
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


def test_failed_followup_write_never_returns_a_success_receipt(isolated_database, monkeypatch):
    from native_worker import execute
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    client, user = account()
    saved, _ = observation(client)
    with connection() as db:
        db.execute("""CREATE FUNCTION lumen_test_fail_review() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.kind='observation.rescheduled' THEN RAISE EXCEPTION 'Synthetic write failure'; END IF;
            RETURN NEW; END $$""")
        db.execute('CREATE TRIGGER lumen_test_fail_review BEFORE INSERT ON events FOR EACH ROW EXECUTE FUNCTION lumen_test_fail_review()')
    decisions = iter([dict(action='tool',tool='lumen_observation_control',arguments=schedule(saved)),
                      dict(action='answer',text='Das Speichern ist fehlgeschlagen.')])
    monkeypatch.setattr('native_worker.respond', lambda *args:json.dumps(next(decisions)))
    task = client.post('/api/tasks', json=dict(prompt='Prüfe morgen nochmals.',idempotency_key=str(uuid4()))).json()
    execute(task['id'])
    calls = client.get('/api/tasks/'+task['id']+'/tools').json()
    assert len(calls) == 1 and calls[0]['state'] == 'failed'
    with connection(user['id']) as db:
        receipt = db.execute('SELECT result FROM assistant_tool_calls WHERE task_id=%s', (task['id'],)).fetchone()['result']
        assert 'error' in receipt and 'state' not in receipt
    assert client.get('/api/observations/'+saved['id']).json()['revision'] == saved['revision']






def test_requested_review_survives_earlier_source_check(isolated_database, monkeypatch):
    from test_project_watch import due
    from native_worker import execute
    client, user = account()
    saved, _ = observation(client)
    args = schedule(saved)
    assistant_tools.execute(running(client, user), 'lumen_observation_control', args, uuid4(), lambda:None)
    earlier = due(saved)[0]
    monkeypatch.setattr('native_worker.respond', lambda *a:json.dumps(dict(summary='Noch keine Antwort.',findings=[])))
    execute(earlier['id'])
    assert client.get('/api/tasks/'+str(earlier['id'])).json()['state'] == 'completed'
    current = client.get('/api/observations/'+saved['id']).json()
    assert current['next_review_at'] == args['next_review_at']


def test_review_reports_quiet_hours_and_cancels_old_evaluation(isolated_database, monkeypatch):
    from test_project_watch import setup_watch, due, output
    from native_worker import execute
    client, user, project, _, note, saved = setup_watch()
    old = due(saved)[0]
    with connection(user['id']) as db:
        db.execute("UPDATE routines SET timezone='UTC',quiet_start=22,quiet_end=7 WHERE id=%s", (saved['id'],))
    requested = (datetime.now(timezone.utc)+timedelta(days=1)).replace(hour=23,minute=0,second=0,microsecond=0)
    from rust_tool_fixture import invoke_project_tool
    result = invoke_project_tool(running(client,user), 'lumen_project_watch_control',
        dict(project_id=project,revision=saved['revision'],action='schedule',next_review_at=requested.isoformat()),uuid4())
    assert datetime.fromisoformat(result['effective_review_at']) == (requested+timedelta(days=1)).replace(hour=7)
    monkeypatch.setattr('native_worker.respond', lambda *a:output(note))
    execute(old['id'])
    current = client.get('/api/projects/'+project+'/watch').json()['routine']
    assert current['next_review_at'] == requested.isoformat() and current['revision'] == result['revision']
    assert current['effective_review_at'] == result['effective_review_at']
    listed = next(row for row in client.get('/api/observations').json()['items'] if row['id'] == saved['id'])
    assert listed['effective_review_at'] == result['effective_review_at']
    assert client.get('/api/notifications/feed?view=proactive').json()['items'] == []


def test_conversation_tool_round_returns_the_saved_followup(isolated_database, monkeypatch):
    from native_worker import execute
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    client, user = account()
    saved, _ = observation(client)
    args = schedule(saved)
    decisions = iter([dict(action='tool',tool='lumen_observation_control',arguments=args),
                      dict(action='answer',text='Die angeforderte Wiedervorlage ist gespeichert.')])
    monkeypatch.setattr('native_worker.respond', lambda *a:json.dumps(next(decisions)))
    task = client.post('/api/tasks',json=dict(prompt='Prüfe morgen nochmals.',idempotency_key=str(uuid4()))).json()
    execute(task['id'])
    assert client.get('/api/tasks/'+task['id']).json()['state'] == 'completed'
    with connection(user['id']) as db:
        call = db.execute('SELECT * FROM assistant_tool_calls WHERE task_id=%s', (task['id'],)).fetchone()
        assert call['state'] == 'completed' and call['result']['next_review_at'] == args['next_review_at']
    assert client.get('/api/observations/'+saved['id']).json()['revision'] == call['result']['revision']




def test_pause_rechecks_device_revocation_at_the_write_boundary(isolated_database, monkeypatch):
    import native_tool as rust_tools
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
