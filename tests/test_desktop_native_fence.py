"""Native tool principals keep device rights without borrowing an app session."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.errors import LockNotAvailable
from tool_dispatch import principal
from database import connection
from database import DataOwner
from test_auth import account
from test_desktop_app_session import paired
from test_desktop_app_scopes import APPS, app_client, grant_all


def native_actor():
    owner, user, device, native = paired()
    assert owner.put('/api/devices/' + device['id'] + '/permissions', json={
        'capabilities': ['tasks', 'notes', 'projects'],
    }).status_code == 200
    actor = principal({'actor_id': user['id'], 'tool_device_id': device['id']})
    assert actor['device_kind'] == 'desktop' and 'csrf' not in actor
    return owner, user, device, actor




@pytest.mark.parametrize('app', APPS)
def test_only_validated_web_app_profiles_expose_their_app_binding(app):
    owner, user, device, native = grant_all()
    client = app_client(native, user, device, app)
    profile = client.get('/api/me').json()['user']
    assert profile['desktop_app'] == app
    assert 'desktop_app' not in owner.get('/api/me').json()['user']
    assert 'desktop_app' not in native.get('/bridge/me').json()








