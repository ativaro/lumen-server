"""Native document APIs use the current source-bound derivatives and account consent."""
from uuid import uuid4
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from server.db import connection
import native_worker
from server.files import immutable_file


def test_native_document_search_status_folder_and_consent(rust_server):
    owner, user = account()
    other, stranger = account()
    first = immutable_file(uuid4(), user['data_owner'], user, 'First.txt', b'Actual ALPINE invoice 12345')
    second = immutable_file(uuid4(), user['data_owner'], user, 'Second.txt', b'Actual ALPINE report')
    hidden = immutable_file(uuid4(), stranger['data_owner'], stranger, 'Private.txt', b'Private ALPINE source')
    folder = owner.post('/api/file-folders', json={'name': 'Only this folder'}).json()
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (folder['id'], second['id']))
    for row in (first, second, hidden):
        native_worker.document_prepare(row['id'])
    prefix = '/api/drive/documents'
    for params in ({'query': 'ALPINE'}, {'query': 'ALPINE', 'folder': folder['id']}, {'query': 'ALPINE', 'folder': str(uuid4())}):
        response = rust_server.get(prefix+'/search', headers=auth(owner), params=params)
        assert response.status_code == 200, response.text
        assert 'db_pool;dur=' in response.headers['server-timing']
        assert response.json() == owner.get(prefix+'/search', params=params).json()
    assert rust_server.get(prefix+'/status', headers=auth(owner)).json() == owner.get(prefix+'/status').json()
    assert [r['id'] for r in rust_server.get(prefix+'/search', headers=auth(other), params={'query': 'ALPINE'}).json()] == [str(hidden['id'])]
    assert rust_server.put(prefix+'/settings', headers=auth(owner), json={'enabled': False}).json() == {'enabled': False}
    assert rust_server.get(prefix+'/status', headers=auth(owner)).json()['enabled'] is False
    assert rust_server.get(prefix+'/search', headers=auth(owner), params={'query': 'ALPINE'}).json() == []
    # Explicit reading still works without a persistent index.
    assert 'ALPINE' in owner.get(prefix+'/'+str(first['id'])+'/content', params={'revision': 1}).json()['text']
    with connection() as db:
        assert not db.execute('SELECT 1 FROM document_sections WHERE file_id=ANY(%s)', ([first['id'], second['id']],)).fetchone()
        assert db.execute('SELECT 1 FROM document_sections WHERE file_id=%s', (hidden['id'],)).fetchone()
    assert rust_server.put(prefix+'/settings', headers=auth(owner), json={'enabled': True}).json() == {'enabled': True}


def test_native_document_retry_only_own_failed_and_budget_derivatives(rust_server):
    owner, user = account()
    _, other = account()
    source = immutable_file(uuid4(), user['data_owner'], user, 'Retry.txt', b'Actual retry source')
    hidden = immutable_file(uuid4(), other['data_owner'], other, 'Hidden.txt', b'Another account source')
    native_worker.document_prepare(source['id'])
    native_worker.document_prepare(hidden['id'])
    with connection() as db:
        db.execute("UPDATE document_preparations SET state='budget',error_code='index_budget'")
    result = rust_server.post('/api/drive/documents/retry', headers=auth(owner))
    assert result.status_code == 200 and result.json() == {'queued': True}
    with connection() as db:
        own = db.execute('SELECT state,error_code FROM document_preparations WHERE file_id=%s', (source['id'],)).fetchone()
        other = db.execute('SELECT state,error_code FROM document_preparations WHERE file_id=%s', (hidden['id'],)).fetchone()
    assert own == {'state': 'partial', 'error_code': None}
    assert other == {'state': 'budget', 'error_code': 'index_budget'}


def test_native_document_api_validation_and_source_visibility(rust_server):
    owner, _ = account()
    prefix = '/api/drive/documents'
    for params in ({}, {'query': ''}, {'query': 'x'*201}, {'query': 'x', 'offset': -1}, {'query': 'x', 'offset': 5001}, {'query': 'x', 'folder': 'invalid'}):
        assert rust_server.get(prefix+'/search', headers=auth(owner), params=params).status_code == 422
    for body in ({}, {'enabled': True, 'unexpected': True}):
        assert rust_server.put(prefix+'/settings', headers=auth(owner), json=body).status_code == 422
    assert rust_server.get(prefix+'/status').status_code == 401
    assert rust_server.put(prefix+'/settings', headers={**auth(owner), 'X-Lumen-CSRF': 'wrong'}, json={'enabled': False}).status_code == 403
