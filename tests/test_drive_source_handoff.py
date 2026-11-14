"""Explicit originals are references; model input and source size are separate budgets."""

from rust_tool_fixture import document_invoke
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import context


def test_reference_admission_and_tool_prompt_do_not_extract_or_combine_original_bytes(monkeypatch):
    refs = [context.ContextRef(id=uuid4(), kind='file', revision=1) for _ in range(3)]
    calls = []

    def read(db, ref, *, metadata_only=False, **kwargs):
        calls.append(metadata_only)
        assert metadata_only, 'The tool must read the original after the model chooses it'
        return dict(title='Large invoice.pdf', text='')

    monkeypatch.setattr(context, 'read', read)
    prepared = context.prepare(None, refs)
    prompt = context.text(None, prepared, tool_references=True)
    assert calls == [True] * 6
    assert all(str(ref.id) in prompt for ref in refs)
    assert 'Content has not been read' in prompt and 'next_offset' in prompt
    assert all('text' not in ref for ref in prepared)


def test_copy_and_non_tool_consumers_keep_actual_content_and_limits(monkeypatch):
    ref = context.ContextRef(id=uuid4(), kind='file', revision=1, mode='copy')
    calls = []

    def read(db, ref, *, metadata_only=False, **kwargs):
        calls.append(metadata_only)
        return dict(title='Confirmed source', text='x' * 40000)

    monkeypatch.setattr(context, 'read', read)
    copy = context.prepare(None, [ref])[0]
    assert len(copy['text']) == 40000 and calls == [False]
    assert 'x' * 40000 in context.text(None, [copy], tool_references=True)
    with pytest.raises(HTTPException) as error:
        context.prepare(None, [ref, ref])
    assert error.value.status_code == 413
    original = {**ref.model_dump(mode='json'), 'mode': 'reference'}
    assert 'x' * 40000 in context.text(None, [original])


def test_native_drive_selection_admits_large_originals_reads_and_rechecks_access(isolated_database, monkeypatch):
    from fastapi.testclient import TestClient
    from gateway_app import app
    from server.db import connection
    from server.files import immutable_file
    from server import resource_text
    from test_auth import account
    from test_resource_text import pdf, archive

    owner, user = account()
    other, _ = account()
    device = owner.post('/api/devices', json={'name': 'Synthetic Drive source test'}).json()
    client = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    files = [immutable_file(uuid4(), user['data_owner'], user, name, data, mime) for name, data, mime in (
        ('large.txt', b'A' * 70000 + b'LAST_LINE', 'text/plain'),
        ('invoice.pdf', pdf(), 'application/pdf'),
        ('table.docx', archive({'word/document.xml': '<document><p><t>Office content</t></p></document>'}),
         'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
    )]
    refs = [dict(kind='file', id=str(f['id']), revision=f['version'], mode='reference') for f in files]
    with monkeypatch.context() as m:
        m.setattr(resource_text, 'read_portion', lambda *a, **kw: pytest.fail('Reference admission extracted content'))
        for ref in refs:
            response = client.post('/bridge/context/capability', json=ref)
            assert response.status_code == 200 and response.json()['supported']
        response = client.post('/bridge/tasks', json=dict(prompt='Read selected originals', attachments=refs, idempotency_key=str(uuid4())))
        assert response.status_code == 200, response.text
    task_id = response.json()['id']
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *", (task_id,)).fetchone()
    for ref in refs:
        content = document_invoke(task, 'lumen_files_read', {'id': ref['id']}, uuid4())
        assert content['text'] and content['open_url'].endswith(ref['id'])
    last = document_invoke(task, 'lumen_files_read', {'id': refs[0]['id'], 'offset': 60000, 'revision': 1}, uuid4())
    assert last['text'].endswith('LAST_LINE') and last['next_offset'] is None
    assert other.get('/api/files/' + refs[0]['id'] + '/content').status_code == 404
    changed = owner.patch('/api/files/' + refs[1]['id'], json=dict(name='invoice.pdf', revision=files[1]['revision'], trashed=True))
    assert changed.status_code == 200
    with pytest.raises(HTTPException):
        document_invoke(task, 'lumen_files_read', {'id': refs[1]['id']}, uuid4())
