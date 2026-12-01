"""Real native draft calls retain identity, source fences and current Inbox authority."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

import tool_dispatch as assistant_tools
import paired_mcp as mcp
import native_tool as rust_tools

from database import connection
from paired_mcp import token_user
from test_auth import account
from test_inbox import setup
from test_project_sync import paired
from test_rust_api import rust_server as rust_server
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
    first = rust_tools.execute(task, 'lumen_inbox_draft', args, call)
    again = rust_tools.execute(task, 'lumen_inbox_draft', args, call)
    assert first['created'] and not again['created'] and first['id'] == again['id'] == str(call)
    assert first['state'] == 'pending' and first['scheduled_at'] is None
    foreign, _ = account()
    assert foreign.get('/api/inbox/drafts/' + first['id']).status_code == 404
    with pytest.raises(HTTPException) as mismatch:
        assistant_tools.invoke(task, 'lumen_inbox_draft', {**args, 'body':'Changed receipt'}, call)
    assert mismatch.value.status_code == 409
    client.put('/api/inbox/drafts/' + first['id'], json={**args,'id':first['id'],'revision':1,'body':'User edit'}).raise_for_status()
    with pytest.raises(HTTPException) as changed:
        rust_tools.execute(task, 'lumen_inbox_draft', args, call)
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
