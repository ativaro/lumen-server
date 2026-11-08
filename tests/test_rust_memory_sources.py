"""Native source metadata and human grants preserve the original authority boundary."""
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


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


def test_native_collection_permissions_are_not_available_to_mobile(rust_server):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants
    owner, _, mobile, device = paired_mobile()
    grants(owner, device, ['notes'])
    assert owner.get('/api/knowledge-permissions').status_code == 200
    assert rust_server.get('/api/knowledge-permissions', headers=auth(mobile)).status_code == 403
    assert rust_server.put('/api/knowledge-permissions', headers=auth(mobile),
                           json=dict(collection='Notes', allowed=True, revision=0)).status_code == 403
