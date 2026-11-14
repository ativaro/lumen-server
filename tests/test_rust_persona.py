"""Profile text keeps the established Unicode rules without weakening revisions."""
import pytest

from test_auth import account
from test_rust_api import auth, rust_server as rust_server




def test_native_profile_large_revision_cannot_wrap_to_current(rust_server):
    owner,_=account()
    first=rust_server.put('/api/persona',headers=auth(owner),json=dict(revision=0,profile=dict(name='Keep')))
    assert first.status_code==200,first.text
    response=rust_server.put('/api/persona',headers=auth(owner),json=dict(revision=2**32+1,profile=dict(name='Changed')))
    assert response.status_code==409,response.text
    assert rust_server.get('/api/persona',headers=auth(owner)).json()['profile']['name']=='Keep'


def test_app_cookie_cannot_read_or_change_account_persona(rust_server):
    from test_desktop_app_session import connect
    _,_,_,_,desktop,_,_=connect()
    assert desktop.get('/api/persona').status_code==403
    assert rust_server.get('/api/persona',headers=auth(desktop)).status_code==403
    assert rust_server.put('/api/persona',headers=auth(desktop),json=dict(revision=0,profile=dict(name='Denied'))).status_code==403
