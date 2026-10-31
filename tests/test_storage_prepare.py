import json
from contextlib import closing
import socket
from unittest.mock import Mock
from uuid import uuid4

from server import storage
from server.db import connection
from server.engine import cipher


def test_preparation_only_initializes_active_allowed_client(isolated_database, monkeypatch, caplog):
    endpoint = 'https://objects.invalid'
    monkeypatch.setenv('LUMEN_STORAGE_S3_ORIGINS', endpoint)
    active, unused = uuid4().hex, uuid4().hex
    with connection() as db:
        for identity in (active, unused):
            db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher) VALUES(%s,'Preparation fixture','s3',%s)",
                       (identity, cipher().encrypt(json.dumps({'endpoint':endpoint}).encode()).decode()))
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES('app_data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (active,))
    client = Mock()
    called = []
    monkeypatch.setattr(storage.RawObjects, 's3', lambda self: called.append(self.row['id']) or client)
    storage.prepare_clients()
    assert called == [active]
    client.close.assert_called_once()
    client.get_object.assert_not_called()
    client.put_object.assert_not_called()

    called.clear()
    monkeypatch.setenv('LUMEN_STORAGE_S3_ORIGINS', '')
    storage.prepare_clients()
    assert called == []

    monkeypatch.setenv('LUMEN_STORAGE_S3_ORIGINS', endpoint)
    monkeypatch.setattr(storage.RawObjects, 's3', Mock(side_effect=RuntimeError('private error detail')))
    storage.prepare_clients()  # An unavailable optional destination does not block other apps.
    assert 'private error detail' not in caplog.text


def test_constructing_s3_client_does_not_connect(monkeypatch):
    endpoint = 'https://objects.invalid'
    monkeypatch.setenv('LUMEN_STORAGE_S3_ORIGINS', endpoint)
    connect = Mock(side_effect=AssertionError('Startup attempted network access'))
    monkeypatch.setattr(socket.socket, 'connect', connect)
    row = {'kind':'s3', 'config':{'endpoint':endpoint, 'region':'us-east-1',
                                  'access_key':'fixture', 'secret_key':'fixture'}}
    with closing(storage.RawObjects(row).s3()):
        pass
    connect.assert_not_called()
