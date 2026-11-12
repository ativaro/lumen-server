"""A delegated Code tool can propose a change, never bypass its original grant."""
import json
from uuid import UUID

import pytest

from server.db import connection
from test_desktop_code_delegation import environment
from test_desktop_code_tool_runs import note, run
from test_desktop_code_tools import tool, submit_test


AREAS = ('code', 'tasks', 'memory', 'notes')


def proposed(monkeypatch, *, areas=AREAS, memory=False, attached=False):
    # This fixture scripts worker.respond, so run the matching worker loop.
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    from server.task_execution import execute
    owner, user, device, native, code, actor = environment(areas)
    source = note(owner)
    if memory:
        settings = owner.get('/api/memory/preferences').json()
        owner.put('/api/memory/preferences', json={**settings, 'enabled': True}).raise_for_status()
    item = tool(code)
    submitted = run(code, item, **({'attachments': [dict(id=source['id'], kind='note',
                    revision=source['revision'], mode='reference')]} if attached else {}))
    assert submitted.status_code == 200, submitted.text
    task = submitted.json()
    decision = dict(action='tool', tool='lumen_memory_propose' if memory else 'lumen_notes_propose_edit',
                    arguments=dict(title='Lumen geprüfter Vorschlag', body='Mehrsprachig\n\n日本語 · عربي'))
    if not memory:
        decision['arguments'].update(id=source['id'], revision=source['revision'], manual_review=True)
    decisions = iter([decision, dict(action='answer', text='Die Vorschau wartet auf deine Freigabe.')])
    monkeypatch.setattr('server.task_execution.respond', lambda *args: json.dumps(next(decisions)))
    execute(UUID(task['id']))
    with connection(user['id']) as db:
        calls = db.execute('SELECT state,error FROM assistant_tool_calls WHERE task_id=%s', (task['id'],)).fetchall()
        rows = db.execute('SELECT * FROM proposals WHERE task_id=%s', (task['id'],)).fetchall()
    return owner, user, device, native, code, item, task, source, calls, rows


def test_code_tool_proposes_exact_note_then_explicit_approval_and_undo(monkeypatch):
    owner, user, device, native, code, item, task, source, calls, rows = proposed(monkeypatch)
    assert len(rows) == 1 and calls[0]['state'] == 'completed', calls
    change = rows[0]
    path = '/api/proposals/' + str(change['id'])
    assert change['state'] == 'pending'
    assert owner.get('/api/documents/' + source['id']).json()['body'] == source['body']
    preview = code.get('/api/tasks/' + task['id'] + '/proposals')
    assert preview.status_code == 200 and preview.json()[0]['id'] == str(change['id']), preview.text
    applied = code.post(path + '/approve', json={})
    assert applied.status_code == 200, applied.text
    assert applied.json()['body'] == 'Mehrsprachig\n\n日本語 · عربي'
    assert applied.json()['revision'] == source['revision'] + 1
    from server.proposals import accepted_revision
    with connection(user['id']) as db:
        current=db.execute('SELECT * FROM documents WHERE id=%s',(source['id'],)).fetchone()
        details=db.execute('SELECT task_id,document_id,document_revision,author_id,applied_by,operation,state,title,body FROM proposals WHERE id=%s',(change['id'],)).fetchone()
        assert accepted_revision(db,task['id'],current,source['revision']),details
    assert code.get('/api/tasks/' + task['id']).status_code == 200
    assert code.get('/api/tasks/' + task['id'] + '/proposals').json()[0]['state'] == 'applied'
    reverted = code.post(path + '/undo', json={})
    assert reverted.status_code == 200, reverted.text
    assert reverted.json()['body'] == source['body']
    assert reverted.json()['revision'] == source['revision'] + 2
    assert code.get('/api/tasks/' + task['id']).status_code == 200
    assert code.post(path + '/approve', json={}).status_code == 409


def test_code_tool_memory_is_only_written_by_explicit_owner_approval(monkeypatch):
    owner, user, device, native, code, item, task, source, calls, rows = proposed(
        monkeypatch, memory=True, areas=('code', 'tasks', 'memory'))
    assert len(rows) == 1 and calls[0]['state'] == 'completed', calls
    assert owner.get('/api/documents', params={'kind': 'memory'}).json() == []
    path = '/api/proposals/' + str(rows[0]['id'])
    accepted = owner.post(path + '/approve', json={})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['kind'] == 'memory' and accepted.json()['confirmed']
    assert accepted.json()['source_task'] == task['id']


def test_note_proposal_needs_notes_write_grant_not_only_memory_read(monkeypatch):
    owner, user, device, native, code, item, task, source, calls, rows = proposed(monkeypatch, areas=('code', 'tasks', 'memory'))
    assert not rows and calls[0]['state'] == 'failed', calls
    assert owner.get('/api/documents/' + source['id']).json()['body'] == source['body']


@pytest.mark.parametrize('boundary', ['device', 'entry', 'consent'])
def test_proposal_does_not_outlive_its_device_entry_or_source_consent(monkeypatch, boundary):
    owner, user, device, native, code, item, task, source, calls, rows = proposed(monkeypatch)
    assert len(rows) == 1, calls
    if boundary == 'device':
        url = '/api/devices/' + device['id'] + '/data-access'
        revision = owner.get(url).json()['revision']
        removed = owner.put(url, json={'areas': ['notes'], 'revision': revision}).json()
        owner.put(url, json={'areas': list(AREAS), 'revision': removed['revision']}).raise_for_status()
    else:
        with connection(user['id']) as db:
            if boundary == 'entry':
                db.execute('UPDATE code_library SET revision=revision+1 WHERE id=%s', (item['id'],))
            else:
                db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (source['id'],))
    assert owner.post('/api/proposals/' + str(rows[0]['id']) + '/approve', json={}).status_code in (403, 409)
    assert owner.get('/api/documents/' + source['id']).json()['body'] == source['body']


def test_pure_tool_example_cannot_gain_note_or_memory_writes():
    owner, user, device, native, code, actor = environment(AREAS)
    item = tool(code)
    task = submit_test(code, item).json()
    for client in (owner, code):
        result = client.post('/api/tasks/' + task['id'] + '/proposals', json={'title': 'Forbidden', 'body': 'No write'})
        assert result.status_code == 403, result.text
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM proposals WHERE task_id=%s', (task['id'],)).fetchone()


def test_own_proposal_receipt_never_accepts_a_later_manual_edit(monkeypatch):
    owner, user, device, native, code, item, task, source, calls, rows = proposed(monkeypatch)
    assert len(rows) == 1, calls
    url = '/api/proposals/' + str(rows[0]['id'])
    applied = owner.post(url + '/approve', json={})
    assert applied.status_code == 200, applied.text
    changed = owner.patch('/api/documents/' + source['id'], json={
        'revision': applied.json()['revision'], 'title': 'Lumen manueller Stand', 'body': 'Nicht überschreiben'})
    assert changed.status_code == 200, changed.text
    assert code.get('/api/tasks/' + task['id']).status_code == 409
    assert code.post(url + '/undo', json={}).status_code == 409
    assert owner.get('/api/documents/' + source['id']).json()['body'] == 'Nicht überschreiben'


def test_approval_and_undo_hold_original_device_and_entry_in_actual_write_transaction(monkeypatch):
    from psycopg.errors import LockNotAvailable
    from server import proposals

    owner, user, device, native, code, item, task, source, calls, rows = proposed(monkeypatch)
    assert len(rows) == 1, calls
    original = proposals.event
    writes = []
    def observe(db, storage, kind, payload):
        if kind == 'document.changed' and str(payload['id']) == source['id']:
            for query, identity in (
                ('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', device['id']),
                ('UPDATE code_library SET revision=revision+1 WHERE id=%s', item['id']),
            ):
                with pytest.raises(LockNotAvailable):
                    with connection() as other:
                        other.execute("SET LOCAL lock_timeout='75ms'")
                        other.execute(query, (identity,))
            writes.append(payload['revision'])
        return original(db, storage, kind, payload)
    monkeypatch.setattr(proposals, 'event', observe)
    url = '/api/proposals/' + str(rows[0]['id'])
    assert owner.post(url + '/approve', json={}).status_code == 200
    assert owner.post(url + '/undo', json={}).status_code == 200
    assert writes == [source['revision'] + 1, source['revision'] + 2]


def test_undo_requires_original_revision_even_when_browser_owner_requests_it(monkeypatch):
    owner, user, device, native, code, item, task, source, calls, rows = proposed(monkeypatch)
    assert len(rows) == 1, calls
    url = '/api/proposals/' + str(rows[0]['id'])
    approved = owner.post(url + '/approve', json={})
    assert approved.status_code == 200
    permissions = '/api/devices/' + device['id'] + '/data-access'
    revision = owner.get(permissions).json()['revision']
    removed = owner.put(permissions, json={'areas': ['notes'], 'revision': revision}).json()
    owner.put(permissions, json={'areas': list(AREAS), 'revision': removed['revision']}).raise_for_status()
    assert owner.post(url + '/undo', json={}).status_code == 403
    assert owner.get('/api/documents/' + source['id']).json()['body'] == approved.json()['body']


def test_selected_note_context_retains_exact_own_write_receipt(monkeypatch):
    owner, user, device, native, code, item, task, source, calls, rows = proposed(monkeypatch, attached=True)
    assert len(rows) == 1, calls
    path = '/api/proposals/' + str(rows[0]['id'])
    approved = code.post(path + '/approve', json={})
    assert approved.status_code == 200, approved.text
    assert code.get('/api/tasks/' + task['id']).status_code == 200
    assert code.post(path + '/undo', json={}).status_code == 200
    assert code.get('/api/tasks/' + task['id']).status_code == 200
    with connection(user['id']) as db:
        assert db.execute('SELECT attachments FROM tasks WHERE id=%s', (task['id'],)).fetchone()['attachments'][0]['revision'] == source['revision']
        db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (source['id'],))
    assert code.get('/api/tasks/' + task['id']).status_code == 403


def test_proposal_catalogue_never_reveals_foreign_code_task_or_change(monkeypatch):
    from test_auth import account

    owner, user, device, native, code, item, task, source, calls, rows = proposed(monkeypatch)
    assert len(rows) == 1, calls
    stranger, _ = account()
    assert stranger.get('/api/tasks/' + task['id'] + '/proposals').status_code == 404
    assert stranger.post('/api/proposals/' + str(rows[0]['id']) + '/approve', json={}).status_code == 404


def test_receipts_follow_only_same_task_exact_approved_revision_chain(monkeypatch):
    owner, user, device, native, code, item, task, source, calls, rows = proposed(monkeypatch)
    first = '/api/proposals/' + str(rows[0]['id'])
    applied = owner.post(first + '/approve', json={})
    assert applied.status_code == 200
    next_change = owner.post('/api/tasks/' + task['id'] + '/proposals', json={
        'title': 'Lumen zweite geprüfte Fassung', 'body': 'Zweite Fassung', 'manual_review': True,
        'document_id': source['id'], 'document_revision': applied.json()['revision'],
    })
    assert next_change.status_code == 200, next_change.text
    second = '/api/proposals/' + next_change.json()['id']
    assert owner.post(second + '/approve', json={}).status_code == 200
    assert code.get('/api/tasks/' + task['id']).status_code == 200
    assert owner.post(second + '/undo', json={}).status_code == 200
    assert code.get('/api/tasks/' + task['id']).status_code == 200
    assert owner.post(first + '/undo', json={}).status_code == 409


def test_existing_explicit_collection_rule_can_apply_after_successful_code_tool(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    from server.task_execution import execute
    owner, user, device, native, code, actor = environment(AREAS)
    owner.put('/api/knowledge-permissions', json={
        'collection': 'Lumen frei', 'allowed': True, 'edit_notes': True, 'revision': 0,
    }).raise_for_status()
    source = owner.post('/api/documents', json={
        'title': 'Lumen ursprünglicher Text', 'body': 'Vorher', 'collection': 'Lumen frei',
    }).json()
    task = run(code, tool(code)).json()
    decisions = iter([
        dict(action='tool', tool='lumen_notes_read', arguments={'id': source['id']}),
        dict(action='tool', tool='lumen_notes_propose_edit', arguments={
            'id': source['id'], 'revision': source['revision'], 'title': source['title'], 'body': 'Nachher',
        }),
        dict(action='answer', text='Lumen Änderung vorbereitet'),
    ])
    def respond(*args):
        assert owner.get('/api/documents/' + source['id']).json()['body'] == 'Vorher'
        return json.dumps(next(decisions))
    monkeypatch.setattr('server.task_execution.respond', respond)
    execute(UUID(task['id']))
    result = code.get('/api/tasks/' + task['id'])
    assert result.status_code == 200 and result.json()['state'] == 'completed', result.text
    assert owner.get('/api/documents/' + source['id']).json()['body'] == 'Nachher'
    preview = code.get('/api/tasks/' + task['id'] + '/proposals').json()[0]
    assert preview['state'] == 'applied' and preview['applied_automatically']
    assert code.post('/api/proposals/' + preview['id'] + '/undo', json={}).status_code == 200
