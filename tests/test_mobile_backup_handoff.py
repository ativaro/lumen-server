"""Backup-only phones see recovery targets, not device-management details."""
import pytest
from test_auth import account
from test_backup_recovery import paired
from test_mobile_scopes import paired_mobile

pytestmark = pytest.mark.usefixtures('isolated_database')


def test_backup_targets_have_minimal_owned_metadata_and_current_device_grant():
    owner, _, mobile, phone = paired_mobile()
    desktop, _ = paired(owner, 'Backup destination')
    outsider, _ = account()
    foreign, _ = paired(outsider, 'Not yours')
    path = '/api/devices/' + phone + '/data-access'
    before = owner.get(path).json()
    assert owner.put(path, json=dict(areas=['backup'], revision=before['revision'])).status_code == 200
    assert mobile.get('/api/devices').status_code == 403
    response = mobile.get('/api/backups/devices')
    assert response.status_code == 200, response.text
    rows = response.json()
    assert [row['id'] for row in rows] == [desktop['id']]
    assert rows[0]['can_restore'] is True
    assert not {'capabilities', 'wake_profile', 'inventory', 'token', 'backup_token', 'token_cipher', 'token_hash'} & rows[0].keys()
    assert foreign['id'] not in response.text and phone not in response.text
    assert owner.delete('/api/devices/' + desktop['id']).status_code == 200
    assert mobile.get('/api/backups/devices').json()[0]['can_restore'] is False
    before = owner.get(path).json()
    assert owner.put(path, json=dict(areas=['notes'], revision=before['revision'])).status_code == 200
    assert mobile.get('/api/backups/devices').status_code == 403
