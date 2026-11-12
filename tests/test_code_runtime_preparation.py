"""Real PostgreSQL locks during passive OpenCode preparation and history reads."""
import pytest
from server.db import connection
from server import code_runtime_api
from test_auth import account


@pytest.mark.parametrize('history', [False, True, 'messages'])
@pytest.mark.parametrize('archive', [False, True])
def test_preparation_releases_entry_lock_and_rechecks_access(isolated_database, monkeypatch, code_runtime, history, archive):
    client, user = account()
    entry = client.post('/api/code-library', json={'kind': 'code', 'title': 'Preparation lock regression'}).json()
    monkeypatch.setattr(code_runtime_api, 'runtime_token', lambda: 'synthetic-runtime-token-' * 3)

    with connection() as db:
        db.execute('INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s)',
                   (entry['id'], user['id'], '0' * 40))
    if history == 'messages':
        import httpx
        from server import code_runtime_client

        class RuntimeHTTP:
            def __init__(self, **kwargs):
                pass
            def build_request(self, *args, **kwargs):
                return httpx.Request('GET', 'http://synthetic/project')
            async def send(self, *args, **kwargs):
                return httpx.Response(200, stream=httpx.ByteStream(b'[]'))
            async def aclose(self):
                pass

        monkeypatch.setattr(code_runtime_api.httpx, 'AsyncClient', RuntimeHTTP)

    def upstream(*args):
        with connection() as db:
            db.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE NOWAIT', (entry['id'],)).fetchone()
            if archive:
                db.execute('UPDATE code_library SET archived=true WHERE id=%s', (entry['id'],))
        if history == 'messages':
            return {'id': 'ses_synthetic'}
        return [] if history else {'head': 'synthetic-head'}

    monkeypatch.setattr(code_runtime_api, 'runtime', upstream)
    code_runtime.reply = lambda method, path, body: (200, upstream())
    if history == 'messages':
        monkeypatch.setattr(code_runtime_client, 'request', upstream)
    base = '/api/code-library/' + entry['id'] + '/runtime'
    response = (client.get(base + '/engine/session/ses_synthetic/message') if history == 'messages' else
                client.get(base + '/engine/session') if history else client.post(base + '/open', json={}))
    assert response.status_code == (409 if archive else 200), response.text
