"""Native tool principals keep device rights without borrowing an app session."""
from uuid import uuid4

import pytest
from database import connection
from test_auth import account
from test_desktop_app_scopes import APPS, app_client, grant_all






@pytest.mark.parametrize('app', APPS)
def test_only_validated_web_app_profiles_expose_their_app_binding(app):
    owner, user, device, native = grant_all()
    client = app_client(native, user, device, app)
    profile = client.get('/api/me').json()['user']
    assert profile['desktop_app'] == app
    assert 'desktop_app' not in owner.get('/api/me').json()['user']
    assert 'desktop_app' not in native.get('/bridge/me').json()








