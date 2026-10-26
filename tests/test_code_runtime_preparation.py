"""Real PostgreSQL locks during passive OpenCode preparation and history reads."""
import pytest
from server.db import connection
from server import code_runtime_api
from test_auth import account


@pytest.mark.parametrize('history', [False, True])
@pytest.mark.parametrize('archive', [False, True])
def test_preparation_releases_entry_lock_and_rechecks_access(isolated_database, monkeypatch, history, archive):
    client, _ = account()
    entry = client.post('/api/code-library', json={'kind': 'code', 'title': 'Preparation lock regression'}).json()
    monkeypatch.setattr(code_runtime_api, 'runtime_token', lambda: 'synthetic-runtime-token-' * 3)

    def upstream(*args):
        with connection() as db:
            db.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE NOWAIT', (entry['id'],)).fetchone()
            if archive:
                db.execute('UPDATE code_library SET archived=true WHERE id=%s', (entry['id'],))
        return [] if history else {'head': 'synthetic-head'}

    monkeypatch.setattr(code_runtime_api, 'runtime', upstream)
    base = '/api/code-library/' + entry['id'] + '/runtime'
    response = client.get(base + '/engine/session') if history else client.post(base + '/open', json={})
    assert response.status_code == (409 if archive else 200), response.text
