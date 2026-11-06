"""Rust share management interoperates with Python consumers and historical share IDs."""
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest

from server.db import connection
from server.files import _consumer_file
from test_auth import account
from test_project_sync import paired
from test_mobile_scopes import paired_mobile
from test_desktop_app_session import connect
from test_immutable_file_publication import wait_blocked
from test_rust_api import rust_server as rust_server, auth
from test_rust_content import destination as destination
from test_rust_drive_edit import editing as editing


@pytest.mark.parametrize('kind',['file','folder'])
def test_share_views_inheritance_role_cas_revocation_and_python_retry(editing,kind):
    owner, user, rust = editing
    reader, person = account()
    second, other = account()
    private = owner.post('/api/file-folders',json={'name':'Private'}).json()
    folder = owner.post('/api/file-folders',json={'name':'Shared','parent_id':private['id']}).json()
    file = owner.post('/api/files',data={'folder':folder['id']},files={'file':('Source.txt',b'content')}).json()
    target = file if kind=='file' else folder
    path = '/api/drive/shares/'+kind+'/'+target['id']
    client, _ = paired(reader,['drive'])
    before = client.get('/bridge/drive/inventory').json()['cursor']
    body = {'email':person['email'],'revision':target['revision']}
    grant = rust.post(path,headers=auth(owner),json=body)
    assert grant.status_code == 200, grant.text
    assert grant.json() == owner.post(path,json=body).json()
    assert grant.json() == rust.post(path,headers=auth(owner),json=body).json()
    assert client.get('/bridge/drive/inventory').json()['cursor'] != before
    owner.post(path,json={**body,'email':other['email']}).raise_for_status()
    for viewer in (owner,reader,second):
        result = rust.get(path,headers=auth(viewer))
        assert result.status_code == 200, result.text
        assert result.json() == viewer.get(path).json()
        file_view = '/api/drive/shares/file/'+file['id']
        assert rust.get(file_view,headers=auth(viewer)).json() == viewer.get(file_view).json()
    assert len(rust.get(path,headers=auth(reader)).json()['members']) == 1
    assert reader.get('/api/files/'+file['id']+'/content').content == b'content'
    assert rust.post(path,headers=auth(reader),json={**body,'email':other['email']}).status_code == 403
    assert rust.post(path,headers=auth(owner),json={**body,'role':'editor'}).status_code == 409
    changed = rust.post(path,headers=auth(owner),json={**body,'role':'editor','share_id':grant.json()['id']})
    assert changed.status_code == 200, changed.text
    assert changed.json()['id'] != grant.json()['id']
    assert rust.delete(path+'/'+grant.json()['id'],headers=auth(owner),params={'revision':1}).status_code == 409
    assert rust.post(path,headers=auth(owner),json={**body,'role':'editor','share_id':grant.json()['id']}).status_code == 409
    assert rust.delete(path+'/'+changed.json()['id'],headers=auth(owner),params={'revision':1}).json() == {'ok':True}
    assert reader.get('/api/files/'+file['id']+'/content').status_code == 404
    assert second.get('/api/files/'+file['id']+'/content').status_code == 200
    assert rust.get(path,headers=auth(reader)).status_code == 404


def test_share_input_identity_internal_file_and_stale_revision_guards(editing):
    owner, user, rust = editing
    stranger, other = account()
    file = owner.post('/api/files',files={'file':('Current.txt',b'body')}).json()
    path = '/api/drive/shares/file/'+file['id']
    valid = {'email':other['email'],'revision':1}
    cases = [({**valid,'revision':2},409),({**valid,'email':user['email']},400),
             ({**valid,'email':'nobody@example.invalid'},400),({**valid,'role':'manager'},422),
             ({**valid,'share_id':str(uuid4())},409),({**valid,'extra':True},422)]
    for body,status in cases:
        assert rust.post(path,headers=auth(owner),json=body).status_code == status
    assert rust.post(path,headers=auth(stranger),json=valid).status_code == 404
    assert rust.get('/api/drive/shares/invalid/'+file['id'],headers=auth(owner)).status_code == 422
    assert rust.delete(path+'/'+str(uuid4()),headers=auth(owner)).status_code == 422
    assert rust.post(path,headers={**auth(owner),'X-Lumen-CSRF':'wrong'},json=valid).status_code == 403
    owner.post('/api/files',data={'replaces':file['id']},files={'file':('Current.txt',b'new')}).raise_for_status()
    assert rust.post(path,headers=auth(owner),json=valid).status_code == 409
    with connection() as db:
        db.execute("UPDATE files SET purpose='context' WHERE id=%s",(file['id'],))
    assert rust.get(path,headers=auth(owner)).status_code == 404


def test_mobile_requires_distinct_share_grant_and_machine_sessions_cannot_manage(editing):
    _, _, rust = editing
    owner, user, phone, device = paired_mobile()
    _, recipient = account()
    file = owner.post('/api/files',files={'file':('Mobile.txt',b'mobile')}).json()
    path = '/api/drive/shares/file/'+file['id']
    access = '/api/devices/'+device+'/data-access'
    body = {'email':recipient['email'],'revision':1}
    owner.put(access,json={'areas':['drive'],'revision':owner.get(access).json()['revision']}).raise_for_status()
    assert rust.get(path,headers=auth(phone)).json() == phone.get(path).json()
    assert not rust.get(path,headers=auth(phone)).json()['can_manage']
    assert rust.post(path,headers=auth(phone),json=body).status_code == 403
    owner.put(access,json={'areas':['drive','drive_sharing'],'revision':owner.get(access).json()['revision']}).raise_for_status()
    share = rust.post(path,headers=auth(phone),json=body)
    assert share.status_code == 200, share.text
    assert rust.get(path,headers=auth(phone)).json()['can_manage']
    assert rust.delete(path+'/'+share.json()['id'],headers=auth(phone),params={'revision':1}).status_code == 200
    _, _, _, _, desktop, _, _ = connect()
    assert rust.get(path,headers=auth(desktop)).status_code == 403
    assert rust.post(path,headers=auth(desktop),json=body).status_code == 403
    client, _ = paired(owner,['drive'])
    assert rust.get(path,headers=dict(client.headers)).status_code == 401
    assert rust.post(path,headers={**dict(client.headers),'Origin':'http://testserver'},json=body).status_code == 401


def test_revoke_waits_for_inflight_python_consumer(editing):
    owner, _, rust = editing
    reader, person = account()
    file = owner.post('/api/files',files={'file':('Read lease.txt',b'read lease')}).json()
    path = '/api/drive/shares/file/'+file['id']
    share = rust.post(path,headers=auth(owner),json={'email':person['email'],'revision':1}).json()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(person['id']) as db:
            _consumer_file(db,UUID(file['id']),person)
            attempt = pool.submit(rust.delete,path+'/'+share['id'],headers=auth(owner),params={'revision':1})
            assert 'pg_advisory_xact_lock' in wait_blocked(db.info.backend_pid,attempt)
            assert not attempt.done()
        assert attempt.result(timeout=5).status_code == 200
    assert reader.get('/api/files/'+file['id']+'/content').status_code == 404


def test_share_change_rolls_back_when_event_write_fails(editing):
    owner, _, rust = editing
    reader, person = account()
    file = owner.post('/api/files',files={'file':('Atomic share.txt',b'keep')}).json()
    path = '/api/drive/shares/file/'+file['id']
    with connection() as db:
        db.execute("CREATE FUNCTION test_share_fail() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN IF NEW.kind='drive.share_changed' THEN RAISE EXCEPTION 'synthetic share fault'; END IF; RETURN NEW; END$$")
        db.execute('CREATE TRIGGER test_share_fault BEFORE INSERT ON events FOR EACH ROW EXECUTE FUNCTION test_share_fail()')
    try:
        assert rust.post(path,headers=auth(owner),json={'email':person['email'],'revision':1}).status_code == 503
        assert reader.get('/api/files/'+file['id']+'/content').status_code == 404
        assert not owner.get(path).json()['members']
    finally:
        with connection() as db:
            db.execute('DROP TRIGGER test_share_fault ON events')
            db.execute('DROP FUNCTION test_share_fail()')
