"""Real persisted calls: one receipt per note, replayed and kept against later edits."""

import pytest
from fastapi import HTTPException
import native_tool as rust_tools
from test_auth import account
from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools, running, receipt
from test_remote_mcp import isolated as isolated
from test_rust_api import rust_server as rust_server


def test_note_create_replays_one_receipt_and_preserves_current_data(drive_tools):
    client, user = account()
    task = running(client, user)
    args = dict(title='Eigene Notiz', body='Grüße 👋', collection='Privat')
    call = receipt(task, 'lumen_notes_create', args)
    first = rust_tools.execute(task, 'lumen_notes_create', args, call)
    again = rust_tools.execute(task, 'lumen_notes_create', args, call)
    assert first['created'] and not again['created'] and first['id'] == again['id']
    assert client.get('/api/documents/' + first['id']).json()['collection'] == 'Privat'
    client.patch('/api/documents/' + first['id'], json=dict(revision=1, title='Edited', body='Keep')).raise_for_status()
    with pytest.raises(HTTPException) as error:
        rust_tools.execute(task, 'lumen_notes_create', args, call)
    assert error.value.status_code == 409
    assert client.get('/api/documents/' + first['id']).json()['body'] == 'Keep'
