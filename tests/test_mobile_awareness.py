"""The assistant sees mobile sign-ins without gaining remote-device privileges."""
from uuid import uuid4

from server import assistant_tools as tools
from server.db import connection
from test_assistant_tools import task_for
from test_auth import account
from test_mobile_login import phone, start


def connect(browser):
    ticket, body = start(browser)
    mobile = phone()
    assert mobile.post('/api/auth/mobile/claim', json=body).status_code == 200
    assert browser.post(f"/api/auth/mobile/{ticket['id']}/approve", json={}).status_code == 200
    assert mobile.post('/api/auth/mobile/exchange', json=body).status_code == 200
    return ticket['id']


def devices(user):
    return tools.invoke(task_for(user), 'lumen_devices_list', {}, uuid4())


def test_mobile_sessions_visible_only_to_owner_until_revoked_or_expired():
    browser, user = account()
    other, stranger = account()
    identity = connect(browser)
    foreign = connect(other)
    rows = devices(user)
    assert [r['id'] for r in rows] == [identity]
    row = rows[0]
    assert row['kind'] == 'mobile' and row['status'] == 'signed_in'
    assert row['last_seen'] is None and row['operations'] == []
    assert row['expires'] and row['owned'] is True
    assert not {'token_hash', 'csrf', 'verifier_hash'} & row.keys()
    assert [r['id'] for r in devices(stranger)] == [foreign]
    assert browser.delete(f'/api/auth/mobile/sessions/{identity}').status_code == 200
    assert devices(user) == []
    identity = connect(browser)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE mobile_id=%s", (identity,))
    assert devices(user) == []


def test_desktop_scoped_tools_do_not_expose_mobile_sessions():
    browser, user = account()
    connect(browser)
    desktop = browser.post('/api/devices', json={
        'name': 'Scoped desktop', 'capabilities': ['tasks', 'desktop', 'system_read'],
    }).json()
    task = task_for(user)
    task['tool_device_id'] = desktop['id']
    rows = tools.invoke(task, 'lumen_devices_list', {}, uuid4())
    assert [r['id'] for r in rows] == [desktop['id']]
    assert len(devices(user)) == 2
