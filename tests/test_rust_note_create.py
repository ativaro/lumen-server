"""Real persisted calls, including changes after the observation read fence is released."""
import json

import pytest
from fastapi import HTTPException
from server import assistant_tools, rust_tools
import native_worker as task_execution
from server.db import connection
from test_auth import account
from test_observation_preparation import prepared_watch
from test_project_watch import due
from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools, running, receipt
from test_remote_mcp import isolated as isolated
from test_rust_mcp_watch import peer as peer
from test_rust_mail_folders import imap_server as imap_server
from test_rust_api import auth, rust_server as rust_server


def test_note_create_replays_one_receipt_and_preserves_current_data(drive_tools):
    client, user = account()
    task = running(client, user)
    args = dict(title='Eigene Notiz', body='Grüße 👋', collection='Privat')
    call = receipt(task, 'lumen_notes_create', args)
    first = assistant_tools.invoke(task, 'lumen_notes_create', args, call)
    again = assistant_tools.invoke(task, 'lumen_notes_create', args, call)
    assert first['created'] and not again['created'] and first['id'] == again['id']
    assert client.get('/api/documents/' + first['id']).json()['collection'] == 'Privat'
    client.patch('/api/documents/' + first['id'], json=dict(revision=1, title='Edited', body='Keep')).raise_for_status()
    with pytest.raises(HTTPException) as error:
        assistant_tools.invoke(task, 'lumen_notes_create', args, call)
    assert error.value.status_code == 409
    assert client.get('/api/documents/' + first['id']).json()['body'] == 'Keep'


@pytest.mark.parametrize('change', ['source', 'permission', 'pause', 'feedback'])
def test_changed_observation_cannot_publish_after_model_context(drive_tools, monkeypatch, tmp_path, change):
    client, user, project_id, project, note, routine = prepared_watch(monkeypatch, tmp_path)
    queued = due(routine)[0]
    original = rust_tools._run
    changed = []
    def run(name, proof, *, mode='tool'):
        if mode == 'routine-jobs' and proof.get('operation') == 'prepare' and not changed:
            changed.append(True)
            if change in ('source', 'permission'):
                client.patch('/api/documents/' + note['id'], json=dict(revision=note['revision'], title=note['title'], body='Changed' if change == 'source' else note['body'], ai_allowed=change != 'permission')).raise_for_status()
            elif change == 'pause':
                client.put(f'/api/projects/{project_id}/watch', json=dict(revision=routine['revision'], project_revision=project['revision'], enabled=False, source_ids=[note['id']])).raise_for_status()
            else:
                with connection(user['id']) as db:
                    db.execute("INSERT INTO routine_findings(routine_id,data_owner,key,title,detail,evidence,next_step,task_id,feedback) VALUES(%s,%s,'new','Changed feedback','Changed','[]','Wait',%s,'done')", (routine['id'], user['data_owner'], queued['id']))
        return original(name, proof, mode=mode)
    monkeypatch.setattr(rust_tools, '_run', run)
    monkeypatch.setattr(task_execution, 'respond', lambda *args: '{"action":"tool","tool":"lumen_notes_create","arguments":{"title":"Must not appear","body":"Old source"}}')
    task_execution.execute(queued['id'])
    assert changed
    assert client.get('/api/documents?collection=Vorbereitungen').json() == []
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM note_receipts').fetchone()['n'] == 0


def external_preparation(monkeypatch, tmp_path, kind, *, peer=None, imap_server=None, rust_server=None):
    if kind == 'calendar':
        from test_project_watch_calendar import fixture
        client, project, _, _, routine = fixture()
    elif kind == 'inbox':
        from test_project_watch_inbox import fixture
        client, _, _, project, _, _, routine = fixture(monkeypatch, tmp_path, imap_server, rust_server)
    else:
        from test_project_watch_mcp import fixture
        client, _, saved, project, root, _, _, _ = fixture(monkeypatch, peer, rust_server)
        tools = rust_server.get(f"/api/projects/{project}/watch/mcp/{saved['id']}/tools", headers=auth(client)).json()
        selector = dict(kind='mcp', connection_id=saved['id'], tool=tools[0]['name'], arguments={})
        response = rust_server.put(f'/api/projects/{project}/watch', headers=auth(client), json=dict(revision=0, project_revision=root['revision'], enabled=True, source_ids=[selector], quiet_start=0, quiet_end=0))
        response.raise_for_status()
        routine = response.json()
    root = client.get(f'/api/projects/{project}').json()['project']
    configured = (rust_server if kind in ('mcp','inbox') else client).put(f'/api/projects/{project}/watch', headers=auth(client) if kind in ('mcp','inbox') else {}, json=dict(revision=routine['revision'], project_revision=root['revision'], enabled=True, source_ids=routine['source_ids'], quiet_start=0, quiet_end=0, preparation=dict(note_collection='Prepared')))
    configured.raise_for_status()
    task = due(configured.json())[0]
    decisions = iter([dict(action='tool', tool='lumen_notes_create', arguments=dict(title='Prepared source', body='Selected source checked.')), dict(action='answer', evaluation=dict(summary='Prepared', findings=[]))])
    monkeypatch.setattr(task_execution, 'respond', lambda *args: json.dumps(next(decisions)))
    task_execution.execute(task['id'])
    calls = client.get(f"/api/tasks/{task['id']}/tools").json()
    assert calls[0]['state'] == 'completed', calls
    notes = client.get('/api/documents?collection=Prepared').json()
    assert len(notes) == 1 and notes[0]['body'] == 'Selected source checked.'


def test_observation_note_uses_selected_calendar(drive_tools, monkeypatch, tmp_path):
    external_preparation(monkeypatch,tmp_path,'calendar')


def test_observation_note_uses_selected_inbox(drive_tools, monkeypatch, tmp_path, imap_server, rust_server):
    external_preparation(monkeypatch,tmp_path,'inbox',imap_server=imap_server,rust_server=rust_server)


def test_observation_note_uses_selected_mcp(drive_tools, monkeypatch, tmp_path, peer, rust_server):
    external_preparation(monkeypatch,tmp_path,'mcp',peer=peer,rust_server=rust_server)
