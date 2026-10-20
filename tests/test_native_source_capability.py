"""Paired Files selects existing Drive versions; capability never reads content."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server.app import app
from server.db import connection
from server.files import immutable_file
from test_auth import account

PATH = '/bridge/context/capability'
GRANTS = ['tasks', 'artifacts', 'drive']


@pytest.fixture
def source(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    device = owner.post('/api/devices', json=dict(name='Synthetic Files source', capabilities=GRANTS)).json()
    native = TestClient(app, headers={'Authorization':'Bearer ' + device['token']})
    row = immutable_file(uuid4(), user['workspace_id'], user, 'Selected.pdf', b'not read for metadata', 'application/pdf')
    ref = dict(id=str(row['id']), kind='file', revision=row['version'], mode='reference')
    return owner, user, device, native, row, ref


def test_existing_pdf_and_office_use_central_metadata_without_parsing(source, monkeypatch):
    owner, user, device, native, row, ref = source
    monkeypatch.setattr('server.resource_text.extract', lambda *a: pytest.fail('Capability must not parse'))
    monkeypatch.setattr('server.context.open_content', lambda *a: pytest.fail('Capability must not open content'))
    for name, mime in (('Selected.pdf','application/pdf'), ('Selected.docx','application/octet-stream')):
        with connection() as db:
            db.execute('UPDATE files SET name=%s,mime=%s,revision=27 WHERE id=%s', (name,mime,row['id']))
        expected = owner.post('/api/context/capability', json=ref)
        response = native.post(PATH, json=ref)
        assert response.status_code == expected.status_code == 200, response.text
        assert response.json() == expected.json()
        result = response.json()
        assert result['supported'] is True and result['readable'] is None
        assert {key:result[key] for key in ref} == ref
        assert not ({'text','body','token','workspace_id'} & set(result))
        assert device['token'] not in response.text


def test_missing_old_foreign_and_deleted_versions_fail_closed(source):
    _, user, _, native, row, ref = source
    _, stranger = account()
    foreign = immutable_file(uuid4(), stranger['workspace_id'], stranger, 'Foreign.pdf', b'private', 'application/pdf')
    for identity in (str(uuid4()), str(foreign['id'])):
        assert native.post(PATH, json=dict(ref, id=identity)).status_code == 404
    assert native.post(PATH, json=dict(ref, revision=ref['revision']+1)).status_code == 409
    with connection() as db:
        db.execute('UPDATE files SET current=false WHERE id=%s', (row['id'],))
    assert native.post(PATH, json=ref).status_code == 404
    with connection() as db:
        db.execute('UPDATE files SET current=true,trashed=true WHERE id=%s', (row['id'],))
    assert native.post(PATH, json=ref).status_code == 404


def test_each_grant_and_device_revocation_are_current(source):
    owner, _, device, native, _, ref = source
    for missing in GRANTS:
        response = owner.put('/api/devices/' + device['id'] + '/permissions', json=dict(capabilities=[g for g in GRANTS if g != missing]))
        assert response.status_code == 200
        assert native.post(PATH, json=ref).status_code == 403
    owner.put('/api/devices/' + device['id'] + '/permissions', json=dict(capabilities=GRANTS))
    assert native.post(PATH, json=ref).status_code == 200
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    assert native.post(PATH, json=ref).status_code == 401


def test_copy_other_kinds_bad_versions_and_extra_fields_are_rejected(source):
    owner, _, _, native, _, ref = source
    for change in (dict(mode='copy'), dict(kind='note'), dict(kind='conversation'),
                   dict(revision=0), dict(id='../file'), dict(path='/tmp/file'),
                   dict(workspace_id=str(uuid4())), dict(token='not accepted')):
        response = native.post(PATH, json=dict(ref, **change))
        assert response.status_code == 422, response.text
    # Browser cookies are not connector credentials.
    assert owner.post(PATH, json=ref).status_code == 401


def test_unsupported_and_oversized_sources_return_central_reasons(source):
    owner, _, _, native, row, ref = source
    for name, mime, size in (('model.iso','application/octet-stream',20),
                             ('large.pdf','application/pdf',10*1024**2+1)):
        with connection() as db:
            db.execute('UPDATE files SET name=%s,mime=%s,size=%s WHERE id=%s', (name,mime,size,row['id']))
        response = native.post(PATH, json=ref)
        assert response.status_code == 200
        assert response.json() == owner.post('/api/context/capability', json=ref).json()
        assert response.json()['supported'] is False and response.json()['reason']
