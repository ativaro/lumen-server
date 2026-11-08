"""The private learning worker rechecks the exact source and consent snapshot."""
import pytest
from fastapi import HTTPException

from server.db import connection
from server.native_learning import backend
from test_auth import account
from test_memory_learner import completed
from rust_tool_fixture import drive_tools as drive_tools


def enable(owner):
    old = owner.get('/api/memory/preferences').json()
    response = owner.put('/api/memory/preferences', json={**old, 'enabled': True, 'learn': True})
    response.raise_for_status()
    return response.json()


def test_native_preparation_is_once_and_consent_bound(drive_tools):
    owner, user = account()
    task = completed(owner, user, 'Keep replies concise.')
    assert backend(task, 'prepare', {}) is None
    settings = enable(owner)
    prepared = backend(task, 'prepare', {})
    assert prepared['proof']['settings'] == settings
    assert prepared['candidates'] == [] and prepared['context'] == {}
    assert backend(task, 'prepare', {}) is None
    assert backend(task, 'check', prepared['proof']) == {'active': True}
    owner.put('/api/memory/preferences', json={**settings, 'learn': False}).raise_for_status()
    with pytest.raises(HTTPException) as refused:
        backend(task, 'check', prepared['proof'])
    assert refused.value.status_code == 409
    backend(task, 'finish', 'failed')
    with connection(user['id']) as db:
        assert db.execute('SELECT memory_learning FROM tasks WHERE id=%s', (task['id'],)).fetchone()['memory_learning'] == 'failed'


@pytest.mark.parametrize('mutation', ['edit', 'unconfirm', 'delete'])
def test_native_learning_snapshot_does_not_survive_changed_source(drive_tools, mutation):
    owner, user = account()
    enable(owner)
    memory = owner.post('/api/documents', json=dict(kind='memory', title='Preference', body='Concise', confirmed=True)).json()
    task = completed(owner, user, 'Keep replies concise.')
    prepared = backend(task, 'prepare', {})
    assert prepared['proof']['sources'] == [dict(id=memory['id'], revision=1)]
    if mutation == 'delete':
        owner.delete('/api/documents/' + memory['id'], params={'revision': 1}).raise_for_status()
    else:
        owner.patch('/api/documents/' + memory['id'], json=dict(revision=1, title='Preference',
                    body='Changed' if mutation == 'edit' else 'Concise', confirmed=mutation != 'unconfirm')).raise_for_status()
    with pytest.raises(HTTPException) as refused:
        backend(task, 'check', prepared['proof'])
    assert refused.value.status_code == 409
