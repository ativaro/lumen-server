"""Paired Files selects existing Drive versions; capability never reads content."""
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from server.app import app
from server.db import connection
from server.data_ownership import DataOwner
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
    row = immutable_file(uuid4(), DataOwner(user['id']), user, 'Selected.pdf', b'not read for metadata', 'application/pdf')
    ref = dict(id=str(row['id']), kind='file', revision=row['version'], mode='reference')
    return owner, user, device, native, row, ref


def test_existing_pdf_and_office_use_central_metadata_without_parsing(source, monkeypatch):
    owner, user, device, native, row, ref = source
    monkeypatch.setattr('server.resource_text.read_portion', lambda *a: pytest.fail('Capability must not parse'))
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
    owner, user, _, native, row, ref = source
    _, stranger = account()
    foreign = immutable_file(uuid4(), DataOwner(stranger['id']), stranger, 'Foreign.pdf', b'private', 'application/pdf')
    for identity in (str(uuid4()), str(foreign['id'])):
        assert native.post(PATH, json=dict(ref, id=identity)).status_code == 404
    assert native.post(PATH, json=dict(ref, revision=ref['revision']+1)).status_code == 409
    with connection() as db:
        db.execute('UPDATE files SET current=false WHERE id=%s', (row['id'],))
    assert native.post(PATH, json=ref).status_code == 404
    assert owner.post('/api/context/capability', json=ref).status_code == 200
    with connection() as db:
        db.execute('UPDATE files SET current=true,trashed=true WHERE id=%s', (row['id'],))
    assert native.post(PATH, json=ref).status_code == 404
    for purpose in ('context', 'note_asset'):
        with connection() as db:
            db.execute('UPDATE files SET trashed=false,purpose=%s WHERE id=%s', (purpose,row['id']))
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


def test_type_support_is_shared_and_large_sources_remain_eligible(source):
    owner, _, _, native, row, ref = source
    for name, mime, size in (('model.iso','application/octet-stream',20),
                             ('large.pdf','application/pdf',10*1024**2+1)):
        with connection() as db:
            db.execute('UPDATE files SET name=%s,mime=%s,size=%s WHERE id=%s', (name,mime,size,row['id']))
        response = native.post(PATH, json=ref)
        assert response.status_code == 200
        assert response.json() == owner.post('/api/context/capability', json=ref).json()
        assert response.json()['supported'] is (mime=='application/pdf')
        assert bool(response.json()['reason']) is (mime!='application/pdf')


def test_read_only_member_can_query_capability_without_write_rights(source):
    from test_projects import collection
    owner, user, _, _, _, ref = source
    reader, person = account()
    project = collection(owner)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'],person['id']))
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s', (DataOwner(user['id'],UUID(project['id'])),ref['id']))
    device = reader.post('/api/devices', json=dict(name='Read only Files',capabilities=GRANTS)).json()
    native = TestClient(app, headers={'Authorization':'Bearer ' + device['token']})
    assert native.post(PATH, json=ref).status_code == 200
    assert reader.patch('/api/files/' + ref['id'],json=dict(name='No write',revision=1)).status_code == 403


def test_replacement_before_metadata_snapshot_is_not_current(source, monkeypatch):
    from threading import Event, Thread
    from server import native_conversations
    _, _, _, native, row, ref = source
    original = native_conversations.source_metadata
    started, committed = Event(), Event()
    checkpoints = []
    threads = []
    def before_snapshot(db, value, **kwargs):
        def replace():
            started.set()
            with connection() as writer:
                writer.execute('UPDATE files SET current=false WHERE id=%s', (row['id'],))
            committed.set()
        thread = Thread(target=replace);threads.append(thread);thread.start()
        assert started.wait(1)
        checkpoints.append(committed.wait(.15))
        return original(db,value,**kwargs)
    monkeypatch.setattr(native_conversations,'source_metadata',before_snapshot)
    try:
        response = native.post(PATH, json=ref)
        assert response.status_code == 404, response.text
        assert checkpoints == [True], 'The replacement must commit before metadata is read'
    finally:
        for thread in threads:thread.join(2)
    assert committed.is_set()
    monkeypatch.setattr(native_conversations, 'source_metadata', original)
    assert native.post(PATH, json=ref).status_code == 404
    assert len(threads) == 1, 'The final recheck must not start an unjoined second writer'


def test_replacement_after_metadata_snapshot_preserves_that_snapshot(source, monkeypatch):
    from server import resource_text
    _, _, _, native, row, ref = source
    original=resource_text.capability
    def after_snapshot(value):
        with connection() as db:db.execute('UPDATE files SET current=false WHERE id=%s',(row['id'],))
        return original(value)
    monkeypatch.setattr(resource_text,'capability',after_snapshot)
    response=native.post(PATH,json=ref)
    assert response.status_code == 200 and response.json()['supported'] is True
    assert native.post(PATH,json=ref).status_code == 404
