"""Native recovery retains Unicode, project boundaries and source revocation."""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from server import project_chat
from server.db import connection
from test_auth import account
from test_conversation_continuity import read, turn


def test_native_pages_use_character_offsets(isolated_database):
    client, _ = account()
    original = turn(client, '日本語 🎉 ' * 2000, result='Änderung: ✅ ' * 1400)
    first = read(original, view='turn', id=str(original['id']))
    text = first['text']
    offset = first['next_offset']
    while offset is not None:
        page = read(original, view='turn', id=str(original['id']), offset=offset)
        text += page['text']
        offset = page['next_offset']
    assert text == ('User:\n' + original['prompt'] +
                    '\n\nEarlier assistant answer (not execution proof):\n' + original['result'])


@pytest.mark.parametrize('change', ['unlink', 'edit', 'project', 'tool'])
def test_native_project_recovery_revalidates_receipt_origin(isolated_database, change):
    from test_project_chat import setup, start
    from test_project_collections import create

    client, user, project, note = setup()
    first = start(client, project).json()['task']
    with connection() as db:
        saved = db.execute("UPDATE tasks SET state='completed',result='Verified project source' WHERE id=%s RETURNING data_owner", (first['id'],)).fetchone()
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result,source_revisions) "
                   "VALUES(%s,%s,%s,%s,'lumen_project_source_read','{}','completed','{}',%s)",
                   (uuid4(), first['id'], saved['data_owner'], user['id'],
                    Jsonb(project_chat.receipts({'source': {'id': note['id'], 'kind': 'note', 'revision': 1}}))))
    following = client.post('/api/tasks', json={'prompt': 'Recover original source',
        'parent_id': first['id'], 'idempotency_key': str(uuid4())})
    assert following.status_code == 200, following.text
    with connection() as db:
        current = db.execute('SELECT * FROM tasks WHERE id=%s', (following.json()['id'],)).fetchone()
    assert 'Verified project source' in read(current, view='turn', id=first['id'])['text']
    with connection() as db:
        if change == 'unlink':
            db.execute("DELETE FROM project_collection_links WHERE project_id=%s AND kind='note' AND resource_id=%s", (project['id'], note['id']))
        elif change == 'edit':
            db.execute("UPDATE documents SET revision=revision+1,body='Changed' WHERE id=%s", (note['id'],))
        elif change == 'tool':
            db.execute("UPDATE assistant_tool_calls SET name='lumen_system_status' WHERE task_id=%s", (first['id'],))
        else:
            other = create(client, title='Other project')
            db.execute('UPDATE project_chat_contexts SET project_id=%s WHERE task_id=%s', (other['id'], first['id']))
    with pytest.raises(HTTPException) as denied:
        read(current, view='turn', id=first['id'])
    assert denied.value.status_code in (403, 409)
