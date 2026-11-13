"""Actual native source reads: current byte evidence, prepared portions and page images."""
import hashlib
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_document_read import reader as reader, ready as ready, environment as environment
from test_reader_office import documents
from test_resource_text import pdf
from server.db import connection
import native_worker
from server.files import immutable_file
from photo_fixtures import private_owner


def stored(owner, name, raw, mime='application/octet-stream'):
    user = owner.get('/api/me').json()['user']
    return immutable_file(uuid4(), private_owner(user), user, name, raw, mime=mime)


def path(row):
    return '/api/drive/documents/'+str(row['id'])+'/content'


@pytest.mark.parametrize('format', ['docx', 'docm', 'xlsx', 'xlsm', 'pptx', 'pptm', 'odt', 'ods', 'odp', 'pdf', 'txt'])
def test_native_live_document_content_matches_existing_reader(reader, format):
    rust, _, _, ready = reader
    owner = ready['owner']
    raw = pdf() if format == 'pdf' else 'Grüezi 漢字\n'.encode() if format == 'txt' else documents()[format]
    row = stored(owner, 'Actual.'+format, raw)
    expected = owner.get(path(row), params={'revision': 1})
    assert expected.status_code == 200, expected.text
    result = rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=30)
    assert result.status_code == 200, result.text
    assert result.json() == expected.json()
    assert result.headers['cache-control'] == 'no-store'
    assert result.json()['evidence']['sha256'] == hashlib.sha256(raw).hexdigest()
    assert owner.get('/api/files/'+str(row['id'])+'/content').content == raw


def test_native_visual_page_and_source_errors(reader):
    rust, _, _, ready = reader
    owner = ready['owner']
    row = stored(owner, 'Visual.pdf', pdf())
    result = rust.get(path(row), headers=auth(owner), params={'revision': 1, 'page': 1}, timeout=30)
    assert result.status_code == 200, result.text
    value = result.json()
    assert value['_image']['mime_type'] == 'image/jpeg'
    assert value['blocks'][0]['location'] == {'page': 1}
    assert 'text layer was not inspected' in value['text']
    for params in ({}, {'revision': 0}, {'revision': 1, 'page': 0}, {'revision': 1, 'page': 2001}, {'revision': 1, 'page': 1, 'offset': 1}):
        assert rust.get(path(row), headers=auth(owner), params=params).status_code == 422
    assert rust.get(path(row), headers=auth(owner), params={'revision': 2}).status_code == 409
    outsider, _ = account()
    assert rust.get(path(row), headers=auth(outsider), params={'revision': 1}).status_code == 404
    for name, raw, code in [('Encrypted.pdf', pdf(password='only-test'), 'password_required'), ('Broken.pdf', b'not a PDF', 'parse_failed')]:
        bad = stored(owner, name, raw)
        response = rust.get(path(bad), headers=auth(owner), params={'revision': 1}, timeout=30)
        assert response.status_code == 422
        assert response.headers['x-lumen-document-error'] == code
        assert 'only-test' not in response.text


def test_native_unicode_continuation_and_wrong_digest(reader):
    rust, _, _, ready = reader
    owner = ready['owner']
    raw = '漢字 🙂\n'*15000
    row = stored(owner, 'Unicode.txt', raw.encode(), 'text/plain')
    first = rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=30).json()
    assert first['next_offset'] == 60000
    second = rust.get(path(row), headers=auth(owner), params={'revision': 1, 'offset': 60000}, timeout=30).json()
    assert first['text']+second['text'] == raw and second['next_offset'] is None
    assert first['evidence']['end_offset'] == second['evidence']['offset']
    missing = stored(owner, 'Changed checksum.txt', b'Actual verified source', 'text/plain')
    result = rust.get(path(missing), headers=auth(owner), params={'revision': 1}, timeout=30)
    assert result.status_code == 200, result.text
    assert result.json()['evidence']['sha256'] == hashlib.sha256(b'Actual verified source').hexdigest()
    assert result.json()['text'] == 'Actual verified source'
    with connection() as db:
        db.execute('UPDATE files SET sha256=%s WHERE id=%s', ('f'*64, missing['id']))
    assert rust.get(path(missing), headers=auth(owner), params={'revision': 1}, timeout=30).status_code == 409


@pytest.fixture
def cached_reader(ready, monkeypatch, request, tmp_path):
    monkeypatch.setattr(sys, 'executable', str(Path(sys.prefix)/'bin/python'))
    worker = Path(__file__).resolve().parents[1]/'server/resource_portion_worker.py'
    wrapper = tmp_path/'owned-document-worker.py'
    wrapper.write_text('import runpy\nrunpy.run_path('+repr(str(worker))+', run_name="__main__")\n')
    monkeypatch.setenv('LUMEN_READER_PYTHON', str(Path(sys.prefix)/'bin/python'))
    monkeypatch.setenv('LUMEN_READER_WORKER', str(wrapper))
    return request.getfixturevalue('rust_server'), ready['owner'], wrapper


def test_native_pure_cache_never_grants_access_or_ignores_changed_source(cached_reader):
    rust, owner, worker = cached_reader
    row = stored(owner, 'Cached.txt', b'Actual cached source', 'text/plain')
    before = rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=30)
    assert before.status_code == 200, before.text
    worker.unlink()
    assert rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=30).json() == before.json()
    outsider, _ = account()
    assert rust.get(path(row), headers=auth(outsider), params={'revision': 1}).status_code == 404
    with connection() as db:
        db.execute('UPDATE files SET sha256=%s WHERE id=%s', ('f'*64, row['id']))
    assert rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=30).status_code == 409


def test_native_prepared_section_needs_no_parser_and_remains_source_bound(cached_reader):
    from native_worker import document_prepare as prepare
    rust, owner, worker = cached_reader
    row = stored(owner, 'Prepared.txt', b'Actual durable prepared source', 'text/plain')
    prepare(row['id'])
    worker.unlink()
    value = rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=10)
    assert value.status_code == 200, value.text
    assert value.json()['text'] == 'Actual durable prepared source'
    with connection() as db:
        db.execute('UPDATE files SET sha256=%s WHERE id=%s', ('f'*64, row['id']))
    assert rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=10).status_code == 409


def test_native_prepared_content_is_not_reused_after_a_format_change(cached_reader):
    from native_worker import document_prepare as prepare
    rust, owner, _ = cached_reader
    row = stored(owner, 'Interpretation.txt', b'Actual plain text, not a PDF', 'text/plain')
    prepare(row['id'])
    changed = owner.patch('/api/files/'+str(row['id']), json={'revision': row['revision'], 'name': 'Interpretation.pdf'})
    assert changed.status_code == 200, changed.text
    response = rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=10)
    assert response.status_code == 422, response.text
    assert response.headers['x-lumen-document-error'] == 'parse_failed'


@pytest.mark.parametrize('change', ['format', 'reader'])
def test_search_never_returns_an_unqualified_preparation(cached_reader, change):
    from native_worker import document_prepare as prepare
    rust, owner, _ = cached_reader
    row = stored(owner, 'Neutral.txt', b'UNIQUE_PREPARED_PASSAGE', 'text/plain')
    prepare(row['id'])
    if change == 'reader':
        with connection() as db:
            db.execute('UPDATE document_preparations SET reader=2 WHERE file_id=%s', (row['id'],))
    else:
        assert owner.patch('/api/files/'+str(row['id']), json={'revision': row['revision'], 'name': 'Neutral.pdf'}).status_code == 200
    for client, headers in ((owner, {}), (rust, auth(owner))):
        result = client.get('/api/drive/documents/search', headers=headers, params={'query': 'UNIQUE_PREPARED_PASSAGE'})
        assert result.status_code == 200 and result.json() == [], result.text
        state = client.get('/api/drive/documents/status', headers=headers)
        assert state.status_code == 200 and state.json()['states'][0]['state'] == 'queued', state.text


def test_unchanged_format_rename_keeps_prepared_content(cached_reader, monkeypatch):
    from server import context
    rust, owner, worker = cached_reader
    row = stored(owner, 'Before.txt', b'Actual preserved preparation', 'text/plain')
    native_worker.document_prepare(row['id'])
    assert owner.patch('/api/files/'+str(row['id']), json={'revision': row['revision'], 'name': 'After.txt'}).status_code == 200
    monkeypatch.setattr(context, 'file_portion', lambda *a, **kw: pytest.fail('Harmless rename reparsed'))
    native_worker.document_prepare(row['id'])
    worker.unlink()
    result = rust.get(path(row), headers=auth(owner), params={'revision': 1})
    assert result.status_code == 200 and result.json()['text'] == 'Actual preserved preparation', result.text
    assert result.json()['title'] == 'After.txt'


def test_native_reader_shares_the_existing_two_global_spool_admissions(reader):
    rust, _, _, ready = reader
    owner = ready['owner']
    row = stored(owner, 'Admission.txt', b'Actual admitted source', 'text/plain')
    with connection() as db:
        for key in (86249067, 86249068):
            db.execute('SELECT pg_advisory_xact_lock(%s)', (key,))
        response = rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=10)
        assert response.status_code == 503
    result = rust.get(path(row), headers=auth(owner), params={'revision': 1}, timeout=10)
    assert result.status_code == 200 and result.json()['text'] == 'Actual admitted source'


@pytest.fixture
def blocked_reader(ready, monkeypatch, request, tmp_path):
    original = Path(__file__).resolve().parents[1]/'server/resource_portion_worker.py'
    started, release = tmp_path/'started', tmp_path/'release'
    wrapper = tmp_path/'owned-reader-barrier.py'
    wrapper.write_text('from pathlib import Path\nimport time,runpy\n'
        'Path('+repr(str(started))+').write_text("ready")\n'
        'while not Path('+repr(str(release))+').exists(): time.sleep(.01)\n'
        'runpy.run_path('+repr(str(original))+',run_name="__main__")\n')
    monkeypatch.setenv('LUMEN_READER_PYTHON', str(Path(sys.prefix)/'bin/python'))
    monkeypatch.setenv('LUMEN_READER_WORKER', str(wrapper))
    return request.getfixturevalue('rust_server'), ready['owner'], started, release


@pytest.mark.parametrize('change,status', [('digest', 409), ('trash', 404), ('logout', 401)])
def test_native_document_rechecks_authority_after_real_decode(blocked_reader, change, status):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    rust, owner, started, release = blocked_reader
    row = stored(owner, 'Live source.txt', b'Actual source must not escape revoked authority', 'text/plain')
    headers = auth(owner)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(rust.get, path(row), headers=headers, params={'revision': 1}, timeout=10)
        try:
            deadline = monotonic()+5
            while not started.exists():
                assert monotonic()<deadline and not future.done()
                sleep(.01)
            if change == 'logout':
                assert owner.post('/api/auth/logout').status_code == 200
            else:
                with connection() as db:
                    if change == 'digest':
                        db.execute('UPDATE files SET sha256=%s WHERE id=%s', ('f'*64, row['id']))
                    else:
                        db.execute('UPDATE files SET trashed=true WHERE id=%s', (row['id'],))
        finally:
            release.write_text('release')
        response = future.result(timeout=10)
        assert response.status_code == status, response.text
        assert 'must not escape revoked authority' not in response.text
