"""The global association guard must be cheap without weakening its scope."""
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from server.db import connection
from server.files import _artifact_binding
from test_auth import account


class CountQueries:
    def __init__(self, db):
        self.db, self.calls = db, 0

    def execute(self, *args, **kwargs):
        self.calls += 1
        return self.db.execute(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.db, name)


def task(client):
    result = client.post('/api/tasks', json={'kind': 'assistant', 'prompt': 'Binding fixture',
                                           'idempotency_key': str(uuid4())})
    result.raise_for_status()
    return result.json()['id']


def test_unbound_lookup_has_bounded_roundtrips_and_preserves_transaction_scope():
    _, user = account()
    with connection(user['id']) as db:
        before = db.execute('SELECT current_role role,lumen_uid() id').fetchone()
        counted = CountQueries(db)
        assert _artifact_binding(counted, uuid4(), user) == ()
        assert counted.calls <= 2, 'A thumbnail must not run repeated role switches and association queries'
        assert db.execute('SELECT current_role role,lumen_uid() id').fetchone() == before


def test_hidden_association_and_ambiguity_are_still_detected():
    owner, user = account()
    other, _ = account()
    uploaded = owner.post('/api/files', files={'file': ('binding.txt', b'fixture', 'text/plain')})
    uploaded.raise_for_status()
    identity = UUID(uploaded.json()['id'])
    first, second = task(other), task(other)
    with connection() as db:
        db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s', (identity, first))
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM tasks WHERE id=%s', (first,)).fetchone()
        assert _artifact_binding(db, identity, user) == (UUID(first),)
    with connection() as db:
        db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s', (identity, second))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException) as error:
            _artifact_binding(db, identity, user)
        assert error.value.status_code == 404


def test_lookup_outside_the_current_user_transaction_is_rejected():
    _, user = account()
    with connection() as db:
        with pytest.raises(HTTPException) as error:
            _artifact_binding(db, uuid4(), user)
        assert error.value.status_code == 403
