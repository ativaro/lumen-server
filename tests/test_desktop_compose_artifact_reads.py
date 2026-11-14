"""Exact published Compose bytes under a real current reader, without route activation."""
import asyncio
import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request
import file_fixtures as files
from gateway_app import app
from database import connection
from database import DataOwner
from paired_mcp import token_user
from test_auth import account
from test_desktop_app_tasks import environment as environment, queued
from test_desktop_app_scopes import app_client
from test_desktop_compose_pause import principal, wait_blocked, expose_corrupt_bound_row


@pytest.fixture
def published(environment, monkeypatch, tmp_path, request):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    from test_result_artifact_saves import native_environment
    native_environment(request.getfixturevalue('rust_server'))  # devices2: /bridge/artifacts is native
    task, _ = queued(environment)
    data = ('Current published result: Grüezi 世界\n' * 10000).encode()
    with connection(environment[1]['id']) as db:
        task = db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s RETURNING *",
                          (data.decode(), task['id'])).fetchone()
        identity = files.result_artifact(db, task, data.decode())
        db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s', (identity, task['id']))
    return environment, task, identity, data


def grant(environment, areas, device=None):
    owner = environment[0]
    path = '/api/devices/' + (device or environment[2])['id'] + '/data-access'
    owner.put(path, json=dict(areas=areas, revision=owner.get(path).json()['revision'])).raise_for_status()


def snapshot():
    with connection() as db:
        return {table: db.execute('SELECT to_jsonb(r) value FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts',
                              'files', 'events', 'storage_objects', 'storage_gc')}


def request(headers=()):
    return Request({'type':'http', 'method':'GET', 'headers':[(k.encode(), v.encode()) for k,v in headers]})


def consume(response):
    async def read():
        return b''.join([chunk async for chunk in response.body_iterator])
    return asyncio.run(read())




@pytest.mark.parametrize('reader', ['browser', 'native'])
def test_real_http_ranges_etag_no_store_and_if_range(published, reader):
    env, _, identity, data = published
    if reader == 'native':
        grant(env, ['artifacts'])
    client = env[0] if reader == 'browser' else env[3]
    path = ('/api/files/' + str(identity) + '/content' if reader == 'browser'
            else '/bridge/artifacts/' + str(identity))
    etag = '"' + hashlib.sha256(data).hexdigest() + '"'
    for value, expected in [('bytes=7-19', data[7:20]), ('bytes=-11', data[-11:]), ('bytes=370000-', data[370000:])]:
        response = client.get(path, headers={'Range':value, 'If-Range':etag})
        assert response.status_code == 206 and response.content == expected
        assert response.headers['etag'] == etag and response.headers['cache-control'] == 'no-store'
    full = client.get(path, headers={'Range':'bytes=7-19', 'If-Range':'"other"'})
    assert full.status_code == 200 and full.content == data
    invalid = client.get(path, headers={'Range':'bytes=99999999-'})
    assert invalid.status_code == 416 and invalid.headers['content-range'] == 'bytes */' + str(len(data))






def test_foreign_editor_never_inherits_private_result_read_rights(published):
    env, task, identity, _ = published
    stranger, person = account()
    assert env[0].get('/api/files/' + str(identity) + '/content').status_code == 200
    assert stranger.get('/api/files/' + str(identity)).status_code == 404
    scope = expose_corrupt_bound_row(task, env[1], person)
    with connection() as db:
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s', (scope, identity))
    with connection(person['id']) as db:
        assert db.execute('SELECT id FROM files WHERE id=%s', (identity,)).fetchone()
    before = snapshot()
    response = stranger.get('/api/files/' + str(identity) + '/content')
    assert response.status_code == 403 and snapshot() == before
























def classification_query(query):
    return isinstance(query,str) and 'FROM lumen_file_task_bindings(' in query










