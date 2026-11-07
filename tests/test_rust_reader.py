"""Real native PDF marks preserve version identity and current project access."""
from uuid import uuid4

from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from photo_fixtures import shared_library, project_folder
from server.db import connection
from test_project_sync import paired


def pdf(client, **fields):
    response = client.post('/api/files', data=fields, files={'file': ('read.pdf', b'%PDF-1.7 reader fixture', 'application/pdf')})
    assert response.status_code == 200, response.text
    return response.json()


def test_native_marks_replay_unicode_version_and_current_owner(rust_server):
    owner, _ = account()
    outsider, _ = account()
    source = pdf(owner)
    path = '/api/files/' + source['id'] + '/marks'
    body = dict(id=str(uuid4()), page=2, quote='日本語 — مرحبا', note='<script>untrusted</script>')
    saved = rust_server.post(path, headers=auth(owner), json=body)
    assert saved.status_code == 200, saved.text
    assert 'db_pool;dur=' in saved.headers['server-timing']
    assert saved.json() == owner.get(path).json()[0]
    with connection() as db:
        db.execute("UPDATE reader_marks SET created='2026-11-07T12:00:00.123450+00:00' WHERE id=%s", (body['id'],))
    assert rust_server.get(path, headers=auth(owner)).json() == owner.get(path).json()
    repeated = rust_server.post(path, headers=auth(owner), json=body).json()
    assert repeated == owner.get(path).json()[0]
    assert repeated['created'] == '2026-11-07T12:00:00.123450+00:00'
    assert rust_server.post(path, headers=auth(owner), json={**body, 'note': 'changed'}).status_code == 409
    for method, route in [('GET', path), ('POST', path), ('DELETE', path+'/'+body['id'])]:
        response = rust_server.request(method, route, headers=auth(outsider), **({'json': body} if method == 'POST' else {}))
        assert response.status_code == 404
    newer = pdf(owner, replaces=source['id'])
    assert rust_server.get('/api/files/'+newer['id']+'/marks', headers=auth(owner)).json() == []
    assert rust_server.get(path, headers=auth(owner)).json()[0]['quote'] == body['quote']
    assert rust_server.delete(path+'/'+body['id'], headers=auth(owner)).json() == {'ok': True}
    assert rust_server.delete(path+'/'+body['id'], headers=auth(owner)).json() == {'ok': True}
    assert rust_server.get(path, headers=auth(owner)).json() == []


def test_native_marks_shared_reader_and_bounds(rust_server):
    owner, _ = account()
    reader, user = account()
    target = shared_library(owner, user)
    folder = project_folder(owner, target, 'Reader material')
    source = pdf(owner, folder=folder['id'])
    path = '/api/files/'+source['id']+'/marks'
    body = dict(id=str(uuid4()), page=1, note='Visible to project readers')
    assert rust_server.post(path, headers=auth(owner), json=body).status_code == 200
    assert rust_server.get(path, headers=auth(reader)).json()[0]['note'] == body['note']
    assert rust_server.post(path, headers=auth(reader), json={**body, 'id': str(uuid4())}).status_code == 403
    assert rust_server.delete(path+'/'+body['id'], headers=auth(reader)).status_code == 403
    for change in ({'page': 0}, {'page': 2001}, {'quote': 'x'*4001}, {'note': 'x'*4001}):
        assert rust_server.post(path, headers=auth(owner), json={**body, **change}).status_code == 422
    assert rust_server.post(path, headers={**auth(owner), 'X-Lumen-CSRF': 'wrong'}, json=body).status_code == 403


def test_native_mark_collision_and_per_version_limit(rust_server):
    owner, _ = account()
    outsider, _ = account()
    source, other = pdf(owner), pdf(outsider)
    body = dict(id=str(uuid4()), page=1)
    other_path = '/api/files/'+other['id']+'/marks'
    path = '/api/files/'+source['id']+'/marks'
    assert rust_server.post(other_path, headers=auth(outsider), json=body).status_code == 200
    assert rust_server.post(path, headers=auth(owner), json=body).status_code == 409
    assert rust_server.get(other_path, headers=auth(outsider)).json()[0]['id'] == body['id']
    with connection() as db:
        db.execute('INSERT INTO reader_marks(id,data_owner,file_id,author_id,page,quote,note) SELECT gen_random_uuid(),data_owner,id,author_id,1,\'\',\'\' FROM files CROSS JOIN generate_series(1,1000) WHERE id=%s', (source['id'],))
    assert rust_server.post(path, headers=auth(owner), json={**body, 'id': str(uuid4())}).status_code == 429


def test_native_reader_marks_mcp_preserves_artifacts_only_grant_and_large_results(monkeypatch, isolated_database):
    import os
    from pathlib import Path
    import pytest
    from fastapi import HTTPException
    from server import mcp
    from server.devices import token_user
    from test_rust_access import rust_test_database_url

    monkeypatch.setenv('LUMEN_DATABASE_URL', rust_test_database_url())
    binary = Path(os.getenv('LUMEN_RUST_TOOL_BINARY', str(Path(__file__).resolve().parents[1]/'rust/target/debug/lumen-backend')))
    assert binary.is_file()
    monkeypatch.setenv('LUMEN_RUST_TOOL_BINARY', str(binary))
    owner, _ = account()
    source = pdf(owner)
    with connection() as db:
        db.execute('INSERT INTO reader_marks(id,data_owner,file_id,author_id,page,quote,note) SELECT gen_random_uuid(),data_owner,id,author_id,1,%s,%s FROM files CROSS JOIN generate_series(1,1000) WHERE id=%s', ('拠'*200, 'é'*700, source['id']))
    _, device = paired(owner, ['artifacts'])
    context = mcp.caller.set(token_user(device['token']))
    try:
        rows = mcp.lumen_reader_marks(source['id'])
        assert len(rows) == 1000 and rows[0]['quote'] == '拠'*200
        assert rows[0]['note'] == 'é'*700
        response = owner.put('/api/devices/'+device['id']+'/permissions', json={'capabilities': []})
        assert response.status_code == 200
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_reader_marks(source['id'])
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(context)


def test_native_marks_reject_non_pdf_and_missing_session(rust_server):
    owner, _ = account()
    uploaded = owner.post('/api/files', files={'file': ('Text.txt', b'Actual text', 'text/plain')})
    assert uploaded.status_code == 200
    path = '/api/files/'+uploaded.json()['id']+'/marks'
    body = dict(id=str(uuid4()), page=1)
    for method, route in [('GET', path), ('POST', path), ('DELETE', path+'/'+body['id'])]:
        kwargs = {'json': body} if method == 'POST' else {}
        assert rust_server.request(method, route, headers=auth(owner), **kwargs).status_code == 400
        assert rust_server.request(method, route, headers={'Origin': 'http://testserver',
            'X-Lumen-CSRF': owner.headers['X-Lumen-CSRF']}, **kwargs).status_code == 401
