"""Native source metadata and human grants preserve the original authority boundary."""
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from rust_tool_fixture import drive_tools as drive_tools, running


def test_native_worker_recall_receipts_are_bounded_current_and_private(drive_tools):
    from fastapi import HTTPException
    from native_tool import task_context
    owner, user = account()
    other, _ = account()
    note = owner.post('/api/documents', json=dict(title='Cobalt train', body='Cobalt '*2000, ai_allowed=True)).json()
    other.post('/api/documents', json=dict(title='Cobalt private', body='FOREIGN', ai_allowed=True)).raise_for_status()
    task = running(owner, user)
    with connection(user['id']) as db:
        db.execute('UPDATE tasks SET prompt=%s WHERE id=%s', ('Cobalt train',task['id']))
    rows = task_context(task, 'memory_recall', {})
    assert [row['id'] for row in rows] == [note['id']]
    assert len(rows[0]['body']) == 1900
    assert not {'data_owner','owner_user_id','owner_project_id'} & rows[0].keys()
    refs = [dict(id=note['id'], revision=1)]
    assert task_context(task, 'memory_sources_record', refs) == {'ok':True}
    assert task_context(task, 'memory_sources_check', [str(task['id'])]) == {'ok':True}
    changed = owner.patch('/api/documents/'+note['id'], json=dict(revision=1,title='Cobalt train',body='New',ai_allowed=True))
    changed.raise_for_status()
    # A note she changes stands, whichever revision the receipt names; one she takes away does not.
    assert task_context(task, 'memory_sources_check', [str(task['id'])]) == {'ok':True}
    assert task_context(task, 'memory_sources_record', refs) == {'ok':True}
    owner.patch('/api/documents/'+note['id'], json={**changed.json(),'ai_allowed':False}).raise_for_status()
    with pytest.raises(HTTPException) as taken:
        task_context(task, 'memory_sources_check', [str(task['id'])])
    assert taken.value.status_code == 403
    with pytest.raises(HTTPException):
        task_context(task, 'memory_sources_record', refs)
    with connection(user['id']) as db:
        assert db.execute('SELECT context_sources FROM tasks WHERE id=%s',(task['id'],)).fetchone()['context_sources'] == refs


def test_native_recall_and_receipts_follow_current_mobile_grants(drive_tools):
    from fastapi import HTTPException
    from native_tool import task_context
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants
    owner, user, mobile, device = paired_mobile()
    note = owner.post('/api/documents', json=dict(title='Cobalt',body='Cobalt note',ai_allowed=True)).json()
    memory = owner.post('/api/documents', json=dict(title='Cobalt memory',body='Cobalt preference',kind='memory',confirmed=True)).json()
    grants(owner,device,['tasks','notes'])
    task = running(mobile,user,device)
    with connection(user['id']) as db:
        db.execute('UPDATE tasks SET prompt=%s WHERE id=%s',('Cobalt',task['id']))
    assert [row['id'] for row in task_context(task,'memory_recall',{})] == [note['id']]
    grants(owner,device,['tasks','notes','memory'])
    assert {row['id'] for row in task_context(task,'memory_recall',{})} == {note['id'],memory['id']}
    task_context(task,'memory_sources_record',[dict(id=memory['id'],revision=1)])
    grants(owner,device,['tasks','notes'])
    with pytest.raises(HTTPException) as denied:
        task_context(task,'memory_sources_check',[str(task['id'])])
    assert denied.value.status_code == 403


def test_native_collection_consent_inheritance_revoke_and_revision(rust_server):
    owner, _ = account()
    stranger, _ = account()
    url = '/api/knowledge-permissions'
    notes = [owner.post('/api/documents', json=dict(title='Synthetic', collection=c, **extra)).json()
             for c, extra in [('Notes', {}), ('Notes/Child', {}), ('Notes', {'ai_override': True})]]
    granted = rust_server.put(url, headers=auth(owner), json=dict(collection='Notes', allowed=True, revision=0))
    assert granted.status_code == 200, granted.text
    for note in notes:
        assert owner.get('/api/documents/' + note['id']).json()['ai_allowed']
    assert rust_server.get(url, headers=auth(owner)).json() == owner.get(url).json()
    assert rust_server.get(url, headers=auth(stranger)).json() == []
    assert rust_server.get(url, params={'document_id': notes[0]['id']}, headers=auth(stranger)).status_code == 404
    assert rust_server.put(url, headers=auth(owner), json=dict(collection='Notes', allowed=False, revision=0)).status_code == 409
    denied = rust_server.put(url, headers=auth(owner), json=dict(collection='Notes', allowed=False, revision=1))
    assert denied.status_code == 200, denied.text
    assert [owner.get('/api/documents/' + note['id']).json()['ai_allowed'] for note in notes] == [False, False, True]
    assert rust_server.put(url, headers=auth(owner), json=dict(collection='Notes', allowed=False, edit_notes=True, revision=2)).status_code == 422
    assert rust_server.put(url, headers=auth(owner), json=dict(collection='../Outside', allowed=True, revision=0)).status_code == 422


@pytest.mark.parametrize('mutation', ['edit', 'revoke', 'delete', 'preferences'])
def test_native_source_receipt_tracks_current_authority(rust_server, mutation):
    owner, user = account()
    stranger, _ = account()
    kind = 'memory' if mutation == 'preferences' else 'note'
    note = owner.post('/api/documents', json=dict(title='Source title', body='Never return this body',
                     kind=kind, confirmed=True, ai_allowed=True)).json()
    task = owner.post('/api/tasks', json=dict(prompt='Synthetic', idempotency_key=str(uuid4()))).json()
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='completed',result='Result',context_sources=%s WHERE id=%s",
                   (Jsonb([dict(id=note['id'], revision=note['revision'])]), task['id']))
    url = '/api/tasks/' + task['id'] + '/sources'
    initial = rust_server.get(url, headers=auth(owner))
    assert initial.status_code == 200, initial.text
    assert initial.json() == owner.get(url).json()
    assert 'Never return this body' not in initial.text
    assert rust_server.get(url, headers=auth(stranger)).status_code == 404
    if mutation == 'delete':
        owner.delete('/api/documents/' + note['id'], params={'revision': note['revision']}).raise_for_status()
    elif mutation == 'preferences':
        preferences = owner.get('/api/memory/preferences').json()
        owner.put('/api/memory/preferences', json={**preferences, 'enabled': False}).raise_for_status()
    else:
        owner.patch('/api/documents/' + note['id'], json=dict(revision=note['revision'],
                    title='Changed title', body='Changed body', ai_override=mutation != 'revoke')).raise_for_status()
    current = rust_server.get(url, headers=auth(owner))
    assert current.status_code == 200, current.text
    assert current.json() == owner.get(url).json()
    if mutation == 'edit':
        assert current.json()['items'][0]['state'] == 'changed'
    else:
        assert current.json() == dict(items=[], unavailable=1)


def test_native_listing_shows_only_the_documents_of_a_receipt_that_keeps_more(rust_server):
    """A receipt keeps beside its documents what it quoted or called; the listing names documents the person may see."""
    owner, user = account()
    stranger, _ = account()
    note = owner.post('/api/documents', json=dict(title='Own', body='Own body', ai_allowed=True)).json()
    other = stranger.post('/api/documents', json=dict(title='Foreign', body='Never listed', ai_allowed=True)).json()
    task = owner.post('/api/tasks', json=dict(prompt='Synthetic', idempotency_key=str(uuid4()))).json()
    receipts = {'lumen_conversation_read': {'_conversation': [dict(id=task['id'], revision=1, generation=1)], note['id']: 1},
                'remote_mcp.synthetic': {'_remote_mcp': dict(id=str(uuid4()), revision=1), other['id']: 1}}
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Result' WHERE id=%s", (task['id'],))
        for name, revisions in receipts.items():
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,finished,source_revisions)
                SELECT %s,id,data_owner,actor_id,%s,'{}','{}','completed',now(),%s FROM tasks WHERE id=%s""",
                       (uuid4(), name, Jsonb(revisions), task['id']))
    url = '/api/tasks/' + task['id'] + '/sources'
    listed = rust_server.get(url, headers=auth(owner))
    assert listed.status_code == 200, listed.text
    assert [item['id'] for item in listed.json()['items']] == [note['id']] and listed.json()['unavailable'] == 1
    assert 'Foreign' not in listed.text and 'Never listed' not in listed.text
    assert rust_server.get(url, headers=auth(stranger)).status_code == 404


def test_native_collection_permissions_are_not_available_to_mobile(rust_server):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants
    owner, _, mobile, device = paired_mobile()
    grants(owner, device, ['notes'])
    assert owner.get('/api/knowledge-permissions').status_code == 200
    assert rust_server.get('/api/knowledge-permissions', headers=auth(mobile)).status_code == 403
    assert rust_server.put('/api/knowledge-permissions', headers=auth(mobile),
                           json=dict(collection='Notes', allowed=True, revision=0)).status_code == 403


def test_automatic_recall_skips_busy_note_but_explicit_receipt_does_not_wait(drive_tools):
    from time import monotonic
    from native_tool import task_context
    owner, user = account()
    note = owner.post('/api/documents', json=dict(title='Cobalt train', body='Cobalt train source', ai_allowed=True)).json()
    task = running(owner, user)
    with connection() as db:
        db.execute('UPDATE tasks SET prompt=%s WHERE id=%s', ('Cobalt train', task['id']))
    with connection() as held:
        held.execute('SELECT id FROM documents WHERE id=%s FOR UPDATE', (note['id'],))
        started = monotonic()
        assert task_context(task, 'memory_recall', {}) == []
        assert monotonic() - started < 1
        assert task_context(task, 'memory_sources_record', []) == {'ok': True}
        # The explicit receipt is checked by visibility without a row lock (a project reader may not
        # share-lock): it does not wait for the writer.
        started = monotonic()
        assert task_context(task, 'memory_sources_record', [dict(id=note['id'], revision=1)]) == {'ok': True}
        assert monotonic() - started < 1
    assert [r['id'] for r in task_context(task, 'memory_recall', {})] == [note['id']]


def test_closed_selection_never_recalls_matching_notes_or_memories(isolated_database, drive_tools):
    from native_tool import task_context
    owner, user = account()
    for kind in ("note", "memory"):
        owner.post("/api/documents", json=dict(title="Cobalt", body="Cobalt hidden", kind=kind,
                                              confirmed=True, ai_allowed=True)).raise_for_status()
    task = running(owner, user)
    with connection() as db:
        db.execute("UPDATE tasks SET prompt='Cobalt' WHERE id=%s", (task["id"],))
    assert task_context(task, "memory_recall", {})
    with connection() as db:
        db.execute("UPDATE tasks SET quellen='[]' WHERE id=%s", (task["id"],))
    assert task_context(task, "memory_recall", {}) == []
