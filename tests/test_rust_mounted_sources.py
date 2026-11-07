"""Real local mount reads stay owner-bound and never follow a symlink."""
import json

import pytest

from server.db import connection
from test_auth import account
from test_rust_api import rust_server as rust_server, auth


@pytest.fixture
def mounts(isolated_database, tmp_path, monkeypatch, request):
    one, two = tmp_path/'one', tmp_path/'two'
    one.mkdir()
    two.mkdir()
    (one/'same.txt').write_text('One')
    (two/'same.txt').write_text('Two')
    (one/'escape').symlink_to(two, target_is_directory=True)
    (one/'nested').mkdir()
    (one/'nested'/'Grüezi.txt').write_text('Nested source')
    monkeypatch.setenv('LUMEN_SOURCE_ROOTS', json.dumps({'one':{'path':str(one),'title':'NAS One'},'two':{'path':str(two),'title':'NAS Two'}}))
    rust = request.getfixturevalue('rust_server')
    owner, user = account()
    other, _ = account()
    assert rust.post('/api/sources', headers=auth(owner), json={'root_key':'one'}).status_code == 403
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    return rust, owner, user, other, one


def test_native_mount_navigation_download_and_retirement(mounts):
    rust, owner, _, other, root = mounts
    assert rust.get('/api/source-options', headers=auth(owner)).json() == owner.get('/api/source-options').json()
    result = rust.post('/api/sources', headers=auth(owner), json={'root_key':'one'})
    assert result.status_code == 200, result.text
    saved = result.json()
    repeated = rust.post('/api/sources', headers=auth(owner), json={'root_key':'one'})
    assert repeated.json() == saved
    assert rust.get('/api/sources', headers=auth(owner)).json() == owner.get('/api/sources').json()
    path = '/api/sources/'+saved['id']
    actual = rust.get(path+'/browse', headers=auth(owner))
    assert actual.status_code == 200, actual.text
    expected = owner.get(path+'/browse').json()
    assert actual.json() == expected
    assert not any(item['name']=='escape' for item in actual.json()['entries'])
    for name in ('same.txt', 'nested/Grüezi.txt'):
        response = rust.get(path+'/content', headers=auth(owner), params={'path':name,'preview':'true'})
        assert response.status_code == 200, response.text
        assert response.content == (root/name).read_bytes()
        assert response.headers['content-security-policy'] == "default-src 'none'; sandbox"
        assert response.headers['cache-control'] == 'no-store'
        assert response.headers['content-disposition'].startswith('inline;')
        expected = owner.get(path+'/content', params={'path':name,'preview':'true'})
        for header in ('content-type', 'content-disposition'):
            assert response.headers[header] == expected.headers[header]
    second = rust.post('/api/sources', headers=auth(owner), json={'root_key':'two'}).json()
    assert rust.get('/api/sources/'+second['id']+'/content', headers=auth(owner), params={'path':'same.txt'}).content == b'Two'
    for suffix in ('/browse', '/content?path=same.txt'):
        assert rust.get(path+suffix, headers=auth(other)).status_code == 404
    assert rust.delete(path, headers=auth(other)).status_code == 404
    assert rust.delete(path, headers=auth(owner)).json() == {'ok':True}
    assert rust.get(path+'/content', headers=auth(owner), params={'path':'same.txt'}).status_code == 404
    assert (root/'same.txt').read_text() == 'One'


@pytest.mark.parametrize('name,status', [('../same.txt',400),('/etc/passwd',400),('nested/../same.txt',400),('escape/same.txt',503),('missing',503),('nested',503),('same.txt\x00',400)])
def test_native_mount_rejects_traversal_symlinks_and_nonfiles(mounts, name, status):
    rust, owner, _, _, _ = mounts
    identity = rust.post('/api/sources', headers=auth(owner), json={'root_key':'one'}).json()['id']
    result = rust.get('/api/sources/'+identity+'/content', headers=auth(owner), params={'path':name})
    assert result.status_code == status, result.text


def test_native_mount_oversize_and_unicode_listing(mounts):
    rust, owner, _, _, root = mounts
    for name in ('ß.txt','SS.txt','A.txt'):
        (root/name).touch()
    with (root/'large.bin').open('wb') as out:
        out.truncate(64*1024*1024+1)
    identity = rust.post('/api/sources', headers=auth(owner), json={'root_key':'one'}).json()['id']
    path = '/api/sources/'+identity
    actual = rust.get(path+'/browse', headers=auth(owner)).json()
    expected = owner.get(path+'/browse').json()
    assert actual == expected
    assert rust.get(path+'/content', headers=auth(owner), params={'path':'large.bin'}).status_code == 413


def test_native_mount_stays_unavailable_to_paired_devices(mounts):
    from test_project_sync import paired
    from test_mobile_scopes import paired_mobile
    rust, owner, _, _, _ = mounts
    native, _ = paired(owner, ['drive'])
    assert rust.get('/api/sources', headers=dict(native.headers)).status_code in (401,403)
    _, _, mobile, _ = paired_mobile()
    assert rust.get('/api/sources', headers=auth(mobile)).status_code == 403


def test_native_mount_limits_directory_and_rejects_fifo(mounts):
    import os
    rust, owner, _, _, root = mounts
    os.mkfifo(root/'pipe')
    identity = rust.post('/api/sources', headers=auth(owner), json={'root_key':'one'}).json()['id']
    path = '/api/sources/'+identity
    assert rust.get(path+'/content', headers=auth(owner), params={'path':'pipe'}, timeout=3).status_code == 503
    for index in range(1002):
        (root/f'item-{index:04}.txt').touch()
    value = rust.get(path+'/browse', headers=auth(owner)).json()
    assert value['truncated'] and len(value['entries']) == 1000
    assert not any(item['name']=='pipe' for item in value['entries'])
