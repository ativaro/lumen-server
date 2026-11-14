"""The global association guard must be cheap without weakening its scope."""
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from database import connection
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






