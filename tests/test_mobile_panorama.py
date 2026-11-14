"""Native Panorama uses the same scoped contracts as server-owned views."""
import pytest
from uuid import uuid4

from gateway_app import app
from server.mobile_app_routes import ROUTES
from server.data_ownership import DataOwner
from server.files import immutable_file
from test_auth import account
from test_mobile_scopes import paired_mobile, mobile_storage


def grants(owner, identity, areas):
    path = '/api/devices/' + identity + '/data-access'
    current = owner.get(path).json()
    changed = owner.put(path, json=dict(areas=areas, revision=current['revision']))
    assert changed.status_code == 200, changed.text


def test_reviewed_mobile_routes_are_real_and_unknown_routes_are_not_granted():
    from fastapi.routing import APIRoute
    def routes(router, prefix=''):
        for route in router.routes:
            if hasattr(route, 'original_router'):
                yield from routes(route.original_router, prefix + getattr(route.include_context, 'prefix', ''))
            elif isinstance(route, APIRoute):
                for method in route.methods:
                    yield method, prefix + route.path
            elif hasattr(route, 'routes'):
                yield from routes(route, prefix + getattr(route, 'path', ''))
    assert set(ROUTES) <= set(routes(app))
    assert ('POST', '/api/unknown') not in ROUTES


@pytest.mark.usefixtures("isolated_database")  # /api/household is served natively.
def test_catalogue_v3_respects_grants_and_keeps_older_client_contract():
    owner, _, mobile, identity = paired_mobile()
    grants(owner, identity, ['notes', 'backup', 'inbox', 'device_control'])
    latest = mobile.get('/api/mobile/catalog?client=3').json()
    assert set(latest['apps']) == {'notes', 'backups', 'inbox', 'calendar', 'devices'}
    assert latest['version'] == 3 and 'routines' in latest['supported_apps']
    assert mobile.get('/api/mobile/catalog?client=2').json()['apps'] == ['notes']
    assert mobile.get('/api/household').status_code == 403
    grants(owner, identity, ['notes'])
    assert mobile.get('/api/backups/catalogue').status_code == 403
    assert mobile.get('/api/devices').status_code == 403


def test_mobile_sharing_requires_explicit_grant_owner_and_current_revision(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, mobile, identity = paired_mobile()
    _, recipient = account()
    item = immutable_file(uuid4(), DataOwner(user['id']), user, 'Shared.txt', b'Shared content', mime='text/plain')
    path = '/api/drive/shares/file/' + str(item['id'])
    body = dict(email=recipient['email'], revision=item['revision'])
    grants(owner, identity, ['drive'])
    assert mobile.get(path).json()['can_manage'] is False
    assert mobile.post(path, json=body).status_code == 403
    grants(owner, identity, ['drive', 'drive_sharing'])
    assert mobile.get(path).json()['can_manage'] is True
    assert mobile.post(path, json=dict(body, revision=999)).status_code == 409
    shared = mobile.post(path, json=body)
    assert shared.status_code == 200, shared.text
    grants(owner, identity, ['drive'])
    assert mobile.delete(path + '/' + shared.json()['id'], params={'revision':item['revision']}).status_code == 403
    assert owner.get(path).json()['members'][0]['recipient']['id'] == str(recipient['id'])
    assert mobile.post('/api/drive/shares/file/' + str(uuid4()), json=body).status_code == 403


def test_mobile_can_withdraw_but_never_grant_itself_more_access():
    owner, _, mobile, identity = paired_mobile()
    grants(owner, identity, ['drive', 'device_control'])
    path = '/api/devices/' + identity + '/data-access'
    response = mobile.get(path)
    assert response.status_code == 200, response.text
    revision = response.json()['revision']
    assert mobile.put(path, json=dict(areas=['drive', 'device_control', 'vault_sync'], revision=revision)).status_code == 403
    assert mobile.put('/api/devices/' + identity + '/permissions', json=dict(capabilities=['drive', 'device_control', 'vault_sync'])).status_code == 403
    assert mobile.put(path, json=dict(areas=['device_control'], revision=revision)).status_code == 200


def test_mobile_reconnect_preserves_existing_device_and_cannot_expand_rights():
    from test_backup_recovery import paired
    owner, _, mobile, identity = paired_mobile()
    desktop, _ = paired(owner, 'Panorama desktop')
    assert owner.put('/api/devices/' + desktop['id'] + '/permissions', json=dict(capabilities=['desktop', 'tasks', 'drive'])).status_code == 200
    grants(owner, identity, ['device_control'])
    body = dict(name='Panorama desktop', target_device_id=desktop['id'])
    ticket = mobile.post('/api/device-pairings', json=body)
    assert ticket.status_code == 200, ticket.text
    assert mobile.get('/api/device-pairings/' + ticket.json()['id']).status_code == 200
    assert mobile.post('/api/device-pairings', json=dict(name='New unapproved device')).status_code == 403
    assert mobile.post('/api/device-pairings', json=dict(body, capabilities=['desktop', 'tasks', 'drive', 'vault_sync'])).status_code == 403
    assert mobile.delete('/api/device-pairings/' + ticket.json()['id']).status_code == 200


def test_mobile_file_catalogues_respect_photos_grant(mobile_storage):
    from test_photos import upload
    owner, user, mobile, identity = paired_mobile()
    photo = upload(owner, DataOwner(user['id']))
    _, recipient = account()
    ordinary = owner.post('/api/files', files={'file': ('ordinary.txt', b'plain', 'text/plain')}).json()
    grants(owner, identity, ['drive', 'drive_sharing'])
    assert photo['id'] not in {r['id'] for r in mobile.get('/api/files').json()}
    assert photo['folder_id'] not in {r['id'] for r in mobile.get('/api/file-folders').json()}
    assert photo['folder_id'] not in {r['id'] for r in mobile.get('/api/file-destinations').json()}
    assert mobile.post('/api/file-folders', json=dict(name='Hidden child', parent_id=photo['folder_id'])).status_code == 403
    share = '/api/drive/shares/file/' + photo['id']
    assert mobile.get(share).status_code == 403
    assert mobile.post(share, json=dict(email=recipient['email'], revision=1)).status_code == 403
    assert mobile.patch('/api/file-folders/' + photo['folder_id'], json=dict(name='Forbidden',revision=1)).status_code == 403
    assert mobile.patch('/api/files/' + ordinary['id'], json=dict(name='ordinary.txt',folder_id=photo['folder_id'],revision=1)).status_code == 403
    grants(owner, identity, ['drive', 'photos'])
    assert photo['id'] in {r['id'] for r in mobile.get('/api/files').json()}
