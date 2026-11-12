"""Real PostgreSQL locks during passive OpenCode preparation and history reads."""
import pytest
from server.db import connection
from test_auth import account


@pytest.mark.parametrize('history', [False, True, 'messages'])
@pytest.mark.parametrize('archive', [False, True])
def test_preparation_releases_entry_lock_and_rechecks_access(isolated_database, code_runtime, history, archive):
    client, user = account()
    entry = client.post('/api/code-library', json={'kind': 'code', 'title': 'Preparation lock regression'}).json()
    with connection() as db:
        db.execute('INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s)',
                   (entry['id'], user['id'], '0' * 40))

    def upstream(method, path, body):
        # The native owner must not hold the entry while the runtime works.
        with connection() as db:
            db.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE NOWAIT', (entry['id'],)).fetchone()
            if archive:
                db.execute('UPDATE code_library SET archived=true WHERE id=%s', (entry['id'],))
        if history == 'messages':
            return 200, {'id': 'ses_synthetic'}
        return 200, [] if history else {'head': 'synthetic-head'}

    code_runtime.reply = upstream
    base = '/api/code-library/' + entry['id'] + '/runtime'
    response = (client.get(base + '/engine/session/ses_synthetic/message') if history == 'messages' else
                client.get(base + '/engine/session') if history else client.post(base + '/open', json={}))
    assert response.status_code == (409 if archive else 200), response.text
