"""The shipped connector against real authentication, permissions and PostgreSQL."""
from contextlib import closing
import json
import sqlite3
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account
from test_connector import client, paired_service


def test_personal_mirror_pairing_switch_and_revocation(isolated_database, tmp_path, monkeypatch, paired_service):
    monkeypatch.setattr(client, 'ROOT', tmp_path)
    monkeypatch.setattr(client, 'CONFIG', tmp_path/'connection.json')
    monkeypatch.setattr(client, 'desktop_requests', lambda *args: None)
    pairs = []
    for title in ('First account', 'Second account'):
        owner, user = account()
        device = owner.post('/api/devices', json=dict(name='Synthetic desktop', capabilities=['memory'])).json()
        config = dict(server='https://same.example.test', device_id=device['id'], token=device['token'])
        note = owner.post('/api/documents', json=dict(
            kind='memory', title=title, body=title, confirmed=True)).json()
        pairs.append((owner, device, config, note))

    def request(config, path, body=None):
        native = TestClient(app, headers={'Authorization': 'Bearer '+config['token']})
        try:
            response = native.get(path) if body is None else native.post(path, json=body)
        finally:
            native.close()
        if response.is_error:
            raise HTTPError(config['server'], response.status_code, 'Synthetic API rejection', None, None)
        return response.json()

    monkeypatch.setattr(client, 'request', request)
    mirror = tmp_path / 'memory.sqlite3'

    def snapshot():
        # The SDK writes the rows and their owner together. The native reader enforces that owner.
        with closing(sqlite3.connect(mirror.as_uri() + '?mode=ro', uri=True)) as db:
            owner, = db.execute('SELECT scope FROM memory_owner').fetchone()
            return owner, db.execute('SELECT id, source FROM memories ORDER BY id').fetchall()

    assert not mirror.exists()
    for owner, device, config, note in pairs:
        client.save_private(client.CONFIG, json.dumps(config))
        scope = client.connection_scope(client.read_config())
        if mirror.exists():
            assert snapshot()[0] != scope
        client.synchronize(config)
        assert snapshot() == (scope, [(note['id'], config['server'])])
    owner, device, config, note = pairs[-1]
    owner.put('/api/devices/'+device['id']+'/permissions', json={'capabilities': []}).raise_for_status()
    client.synchronize(config)
    assert snapshot() == (scope, [])
    owner.delete('/api/devices/'+device['id']).raise_for_status()
    with pytest.raises(HTTPError) as rejected:
        client.synchronize(config)
    rejected.value.close()
    assert rejected.value.code == 401
    assert not client.CONFIG.exists()
    assert snapshot() == (scope, [])
