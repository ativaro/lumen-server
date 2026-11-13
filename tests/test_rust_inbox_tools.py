"""Real native draft calls retain identity, source fences and current Inbox authority."""
import json
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import assistant_tools, mcp, rust_tools

import native_worker as task_execution
from server.db import connection
from server.devices import token_user
from test_auth import account
from test_inbox import setup
from test_project_sync import paired
from test_project_watch import due
from test_project_watch_inbox import fixture
from test_rust_api import auth, rust_server as rust_server
from test_rust_mail_folders import imap_server as imap_server
from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools, running, receipt


@pytest.fixture(autouse=True)
def isolated(isolated_database):
    yield


def test_native_draft_replays_and_keeps_edits_private(drive_tools, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    task = running(client, user)
    args = dict(account_id=cfg['id'], recipients=['lea@example.test'], subject='Für Lea', body='Grüße 👋')
    call = receipt(task, 'lumen_inbox_draft', args)
    first = assistant_tools.invoke(task, 'lumen_inbox_draft', args, call)
    again = assistant_tools.invoke(task, 'lumen_inbox_draft', args, call)
    assert first['created'] and not again['created'] and first['id'] == again['id'] == str(call)
    assert first['state'] == 'pending' and first['scheduled_at'] is None
    foreign, _ = account()
    assert foreign.get('/api/inbox/drafts/' + first['id']).status_code == 404
    with pytest.raises(HTTPException) as mismatch:
        assistant_tools.invoke(task, 'lumen_inbox_draft', {**args, 'body':'Changed receipt'}, call)
    assert mismatch.value.status_code == 409
    client.put('/api/inbox/drafts/' + first['id'], json={**args,'id':first['id'],'revision':1,'body':'User edit'}).raise_for_status()
    with pytest.raises(HTTPException) as changed:
        assistant_tools.invoke(task, 'lumen_inbox_draft', args, call)
    assert changed.value.status_code == 409
    assert client.get('/api/inbox/drafts/' + first['id']).json()['body'] == 'User edit'


def test_paired_mcp_inbox_only_unicode_and_revoke(drive_tools, monkeypatch, tmp_path):
    owner, _, cfg = setup(monkeypatch, tmp_path)
    _, device = paired(owner, ['inbox'])
    context = mcp.caller.set(token_user(device['token']))
    identity = str(uuid4())
    try:
        body = '🙂' * 60000
        first = mcp.lumen_inbox_draft(cfg['id'], identity, ['lea@example.test'], 'Large draft', body)
        assert first['created'] and first['body'] == body
        assert not mcp.lumen_inbox_draft(cfg['id'], identity, ['lea@example.test'], 'Large draft', body)['created']
        assert first['state'] == 'pending'
        with connection() as db:
            db.execute('UPDATE devices SET capabilities=ARRAY[]::text[] WHERE id=%s', (device['id'],))
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_inbox_draft(cfg['id'], str(uuid4()), ['lea@example.test'], 'Denied', 'No')
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(context)


def watched(monkeypatch, tmp_path, imap_server, rust_server):
    client, user, cfg, project, messages, _, routine = fixture(monkeypatch, tmp_path, imap_server, rust_server)
    root = client.get('/api/projects/' + project).json()['project']
    response = rust_server.put('/api/projects/' + project + '/watch', headers=auth(client), json=dict(
        revision=routine['revision'], project_revision=root['revision'], enabled=True,
        source_ids=routine['source_ids'], quiet_start=0, quiet_end=0, preparation={'mail_drafts':True}))
    assert response.status_code == 200, response.text
    task = due(response.json())[0]
    source = task['watch_snapshot']['external'][0]['entries'][0]['id']
    args = dict(account_id=cfg['id'], source_id=source, recipients=['lea@example.test'], subject='Re: Frist', body='Vorgemerkt.')
    return client, user, cfg, project, messages, response.json(), task, args


def test_observation_prepares_one_pending_draft(drive_tools, monkeypatch, tmp_path, imap_server, rust_server):
    client, _, _, _, _, _, task, args = watched(monkeypatch, tmp_path, imap_server, rust_server)
    choices = iter([dict(action='tool',tool='lumen_inbox_draft',arguments=args),
                    dict(action='answer',evaluation=dict(summary='Vorbereitet',findings=[]))])
    monkeypatch.setattr(task_execution, 'respond', lambda *a: json.dumps(next(choices)))
    task_execution.execute(task['id'])
    calls = client.get(f"/api/tasks/{task['id']}/tools").json()
    assert calls[0]['state'] == 'completed', json.dumps(calls)
    drafts = client.get('/api/inbox/drafts').json()
    assert len(drafts) == 1 and drafts[0]['state'] == 'pending'
    assert str(drafts[0]['source_id']) == args['source_id']
    assert client.get('/api/notifications/feed?view=proactive').json()['items'][0]['prepared'][0]['id'] == drafts[0]['id']


@pytest.mark.parametrize('change', ['source', 'account', 'pause'])
def test_observed_draft_rejects_changes_after_model_context(drive_tools, monkeypatch, tmp_path, imap_server, rust_server, change):
    client, _, cfg, project, messages, routine, task, args = watched(monkeypatch, tmp_path, imap_server, rust_server)
    original, changed = rust_tools._run, []
    def run(name, proof, *, mode='tool'):
        if mode == 'routine-jobs' and proof.get('operation') == 'prepare' and not changed:
            changed.append(True)
            if change == 'account':
                client.delete('/api/inbox/accounts/' + cfg['id']).raise_for_status()
            elif change == 'source':
                messages[0]['subject'] = 'Changed'
            else:
                root = client.get('/api/projects/' + project).json()['project']
                rust_server.put('/api/projects/' + project + '/watch', headers=auth(client), json=dict(revision=routine['revision'],
                    project_revision=root['revision'],enabled=False,source_ids=routine['source_ids'])).raise_for_status()
        return original(name, proof, mode=mode)
    monkeypatch.setattr(rust_tools, '_run', run)
    monkeypatch.setattr(task_execution, 'respond', lambda *a: json.dumps(dict(action='tool',tool='lumen_inbox_draft',arguments=args)))
    task_execution.execute(task['id'])
    assert changed and client.get('/api/inbox/drafts').json() == []


def test_native_observation_rejects_unselected_source(drive_tools, monkeypatch, tmp_path, imap_server, rust_server):
    _, _, _, _, _, _, task, args = watched(monkeypatch, tmp_path, imap_server, rust_server)
    args['source_id'] = str(uuid4())
    call = receipt(task, 'lumen_inbox_draft', args)
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s", (task['id'],))
    with pytest.raises(HTTPException) as denied:
        rust_tools._run('routines', dict(operation='prepare',task=str(task['id']),generation=task['generation'],call=str(call),feedback_guard=sha256(b'[]').hexdigest(),name='lumen_inbox_draft',arguments=args),mode='routine-jobs')
    assert denied.value.status_code == 403


def test_watched_draft_cannot_bypass_the_native_service_through_the_cli(drive_tools, monkeypatch, tmp_path, imap_server, rust_server):
    client, _, _, _, _, _, task, args = watched(monkeypatch, tmp_path, imap_server, rust_server)
    call = receipt(task, 'lumen_inbox_draft', args)
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s", (task['id'],))
    with pytest.raises(HTTPException) as denied:
        rust_tools._run('lumen_inbox_draft', dict(task=str(task['id']), call=str(call), generation=task['generation']), mode='inbox-draft')
    assert denied.value.status_code == 403
    assert client.get('/api/inbox/drafts').json() == []
