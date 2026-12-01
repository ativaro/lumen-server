"""One limit for what a tool answers; its receipt keeps the whole result and the model reads on in parts.

`rust/src/tool_dispatch.rs` (`answer`, `kept`) and `rust/src/conversation_read.rs` (`part`). The scripted runs (a note, a
remote service's receipt) are in test_taskexec_tools; here a document page and a sealed receipt.
"""
import json
from uuid import uuid4

import tool_dispatch as tools
from database import connection
from rust_tool_fixture import persist_document_task
from test_assistant_tools import task_for
from test_auth import account
from test_conversation_continuity import turn
from test_drive_content_tools import drive_storage as drive_storage, stored  # noqa: F401  (fixture)

LIMIT = 16000  # `RESULT_LIMIT` in rust/src/tool_dispatch.rs


def read_on(task, first, call):
    """What the model does with a truncated answer: `lumen_conversation_read` from `offset` to the last part."""
    text, offset, parts = first["text"], first["offset"], 0
    while offset is not None:
        part = tools.execute(task, "lumen_conversation_read", dict(view="call", id=str(call), offset=offset), uuid4())
        assert "truncated" not in part and len(json.dumps(part, ensure_ascii=False)) <= LIMIT
        text, offset, parts = text + part["text"], part["next_offset"], parts + 1
    return text, parts


def test_a_document_page_far_over_the_limit_is_read_on_in_parts_and_its_own_paging_stays_intact(drive_storage):
    _, user = account()
    text = 'First source section\n' + 'é🦊 "details"\n' * 9000 + 'LAST_SOURCE_LINE'
    file = stored(user, name='Long source.txt', data=text.encode())
    task = persist_document_task(task_for(user))
    call = uuid4()
    first = tools.execute(task, 'lumen_files_read', {'id': str(file['id'])}, call)
    assert first['truncated'] is True and first['call'] == str(call) and first['size'] > 3 * LIMIT
    assert len(json.dumps(first, ensure_ascii=False)) <= LIMIT and 'next_offset' not in first
    assert 'First source section' in first['text'] and 'LAST_SOURCE_LINE' not in first['text']
    rest, parts = read_on(task, first, call)
    assert parts >= 5
    page = json.loads(rest.removesuffix('}'))
    # The page is what the tool answered, whole; the tool's own next_offset still pages the document.
    whole = tools.invoke(task, 'lumen_files_read', {'id': str(file['id'])}, uuid4())
    assert page == whole and page['next_offset'] == len(page['text']) and page['truncated']
    with connection() as db:
        assert db.execute("SELECT result FROM assistant_tool_calls WHERE id=%s", (call,)).fetchone()['result'] == whole
    second = tools.execute(task, 'lumen_files_read', dict(id=str(file['id']), offset=page['next_offset'], revision=page['revision']), uuid4())
    assert second['truncated'] is True and second['size'] > LIMIT


def test_a_sealed_receipt_is_read_in_parts_and_stays_sealed(isolated_database):
    client, user = account()
    old = turn(client, 'Eine lange Frage', result='Antwort "mit" Zitaten\n' * 3000)
    current = turn(client, 'Weiter', old['id'])
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s", (current['id'],))
        current = db.execute("SELECT * FROM tasks WHERE id=%s", (current['id'],)).fetchone()
    call = uuid4()
    first = tools.execute(current, 'lumen_conversation_read', dict(view='turn', id=str(old['id'])), call)
    assert 'truncated' not in first and first['next_offset'] and len(json.dumps(first, ensure_ascii=False)) <= LIMIT
    with connection() as db:
        sealed = db.execute("SELECT result FROM assistant_tool_calls WHERE id=%s", (call,)).fetchone()['result']
    assert set(sealed) == {'_conversation_cipher'} and 'Zitaten' not in json.dumps(sealed)
    # Its receipt is read by the same tool, in parts: the text is what the first read answered.
    text, offset = '', 0
    while offset is not None:
        part = tools.execute(current, 'lumen_conversation_read', dict(view='call', id=str(call), offset=offset), uuid4())
        assert len(json.dumps(part, ensure_ascii=False)) <= LIMIT
        text, offset = text + part['text'], part['next_offset']
    receipt = json.loads(text)
    assert receipt['arguments'] == dict(view='turn', id=str(old['id'])) and receipt['result'] == first
    with connection() as db:
        for row in db.execute("SELECT result FROM assistant_tool_calls WHERE task_id=%s", (current['id'],)).fetchall():
            assert 'Zitaten' not in json.dumps(row['result'])
