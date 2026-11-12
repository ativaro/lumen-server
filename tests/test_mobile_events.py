"""The mobile stream sends only bounded, currently authorized invalidations."""
import asyncio
from types import SimpleNamespace

import pytest
from starlette.requests import Request
from test_mobile_scopes import paired_mobile
from server.db import connection
from server.data_ownership import DataOwner

pytestmark = pytest.mark.usefixtures('isolated_database')


def request(client, headers=None):
    values = {'cookie': 'lumen_session=' + client.cookies.get('lumen_session'), **(headers or {})}
    return Request({'type': 'http', 'method': 'GET', 'path': '/api/mobile/events/stream',
                    'headers': [(k.lower().encode(), v.encode()) for k, v in values.items()],
                    'query_string': b'', 'route': SimpleNamespace(path='/api/mobile/events/stream')}, receive=lambda: asyncio.sleep(0, result={'type': 'http.request'}))


def event(user, kind, payload, *, project=None):
    from server.content import event as publish
    with connection(user['id']) as db:
        if project:
            from server.project_collections import changed
            changed(db, project, payload)
        else:
            publish(db, DataOwner(user['id']), kind, payload)
        return db.execute('SELECT max(id) AS id FROM events').fetchone()['id']


def frames(client, after=0, revision=None, scope=None):
    from server.auth import current_user
    from mobile_events_reference import batch
    from server.identity import digest
    return batch(current_user(request(client)), after, revision, session_hash=digest(client.cookies.get('lumen_session')), scope=scope)


def test_stream_cursor_limits_and_route_is_mobile_only(monkeypatch):
    owner, _, mobile, _ = paired_mobile()
    assert owner.get('/api/mobile/events/stream').status_code == 403
    for header in ('garbage', '-1', str(2**63), '9'*300):
        assert mobile.get('/api/mobile/events/stream', headers={'Last-Event-ID': header}).status_code == 400
    assert mobile.get('/api/mobile/events/stream?after='+str(2**63)).status_code == 422
    # Existing web route and opaque mobile route remain separate.
    assert mobile.get('/api/events/stream').status_code == 403
