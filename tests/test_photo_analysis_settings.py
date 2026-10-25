"""Automatic local analysis settings, each case in its own disposable database."""
from photo_fixtures import private_owner
import pytest
from photo_fixtures import shared_library,project_folder

from server.db import connection
from test_auth import account


@pytest.fixture(autouse=True)
def private_database(isolated_database):
    yield


def library(client,target=None,**values):
    if target is None:
        folder=client.post('/api/file-folders',json={'name':'Photos'})
        assert folder.status_code==200,folder.text
        folder=folder.json()
    else:folder=project_folder(client,target)
    response = client.put('/api/photos/settings', json={
        'enabled':True,'folder_id':folder['id'],'revision':0,**values,
    })
    assert response.status_code == 200, response.text
    return response.json()


def save(client, previous, **values):
    return client.put('/api/photos/settings', json={
        'library_id': previous['id'], 'enabled': previous['enabled'],
        'folder_id': previous['folder_id'], 'revision': previous['revision'], **values,
    })


@pytest.mark.parametrize('values,expected', [({}, True), ({'auto_analysis': None}, True),
                                            ({'auto_analysis': False}, False), ({'auto_analysis': True}, True)])
def test_new_library_default_and_explicit_choice_are_returned(values, expected):
    client, _ = account()
    created = library(client, **values)
    assert created['auto_analysis'] is expected
    detail = client.get('/api/photos/settings', params={'library_id': created['id']})
    assert detail.status_code == 200, detail.text
    assert detail.json()['auto_analysis'] is expected
    listed = client.get('/api/photos/settings')
    assert listed.status_code == 200, listed.text
    assert listed.json()['libraries'][0]['auto_analysis'] is expected


@pytest.mark.parametrize('values', [{}, {'auto_analysis': None}])
def test_legacy_update_preserves_existing_opt_out(values):
    client, _ = account()
    opted_out = library(client, auto_analysis=False)
    disabled = save(client, opted_out, enabled=False, **values)
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()['auto_analysis'] is False
    resumed = save(client, disabled.json(), enabled=True, **values)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()['auto_analysis'] is False


def test_explicit_toggle_is_revision_bound_and_stale_request_cannot_restore_opt_in():
    client, _ = account()
    created = library(client)
    disabled = save(client, created, auto_analysis=False)
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()['auto_analysis'] is False
    assert disabled.json()['revision'] == created['revision'] + 1
    stale = save(client, created, auto_analysis=True)
    assert stale.status_code == 409
    current = client.get('/api/photos/settings', params={'library_id': created['id']}).json()
    assert current['auto_analysis'] is False
    enabled = save(client, current, auto_analysis=True)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()['auto_analysis'] is True


@pytest.mark.parametrize('role', ['reader', 'editor'])
def test_only_library_manager_can_change_auto_analysis(role):
    owner, user = account()
    guest, person = account()
    target=shared_library(owner,person,role=role)
    created=library(owner,target,auto_analysis=False)
    visible = guest.get('/api/photos/settings', params={'library_id': created['id']})
    assert visible.status_code == 200, visible.text
    assert visible.json()['auto_analysis'] is False
    assert visible.json()['can_manage'] is False
    assert save(guest, created, auto_analysis=True).status_code == 403
    assert owner.get('/api/photos/settings', params={'library_id': created['id']}).json()['auto_analysis'] is False
