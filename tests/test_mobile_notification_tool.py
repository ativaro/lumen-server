"""Lumen notifications use the running task's authority, not a browser cookie."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import assistant_tools as tools
from server.db import connection
from test_auth import account
from test_mobile_scopes import paired_mobile
from rust_tool_fixture import drive_tools as drive_tools, receipt

pytestmark = pytest.mark.usefixtures('drive_tools')


def running_task(mobile, user):
    response = mobile.post('/api/tasks', json={
        'prompt': 'Send me a Lumen test notification', 'idempotency_key': str(uuid4()),
    })
    assert response.status_code == 200, response.text
    with connection(user['id']) as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' "
                          "WHERE id=%s RETURNING *", (response.json()['id'],)).fetchone()


def send(task):
    return tools.execute(task, 'lumen_notification_send', {
        'kind': 'result', 'title': 'Lumen test', 'body': 'Requested notification',
    }, uuid4(), lambda: None)


def test_mobile_task_sends_one_owned_notification_with_delivery_intent():
    owner, user, mobile, device = paired_mobile()
    settings = owner.get('/api/notifications/delivery').json()
    settings.update(modes={'result': 'immediate'}, quiet_from=0, quiet_until=0)
    owner.put('/api/notifications/delivery', json=settings).raise_for_status()
    task = running_task(mobile, user)
    result = send(task)
    assert 'error' not in result, result
    assert result['user_id'] == str(user['id'])
    assert result['origin'] == {'kind': 'task', 'id': str(task['id'])}
    assert result['push_pending'] and result['push_mode'] == 'immediate'
    assert result['delivery_mode'] == 'immediate'
    assert result['eligible_mobile_devices'] == 0  # Inbox/queue success is not physical delivery.
    assert send(task)['id'] == result['id']
    items = mobile.get('/api/notifications').json()['items']
    assert [item['id'] for item in items] == [result['id']]
    with connection(user['id']) as db:
        calls = db.execute('SELECT state,error FROM assistant_tool_calls WHERE task_id=%s', (task['id'],)).fetchall()
    assert len(calls) == 2 and all(c['state'] == 'completed' and c['error'] is None for c in calls)


@pytest.mark.parametrize('revocation', ['device', 'tasks', 'notifications', 'session', 'cancelled', 'generation', 'lease'])
def test_mobile_task_cannot_publish_after_authority_changes(revocation):
    owner, user, mobile, device = paired_mobile()
    task = running_task(mobile, user)
    tools.principal(task)
    with connection() as db:
        if revocation == 'device':
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device,))
        elif revocation in ('tasks', 'notifications'):
            db.execute('UPDATE devices SET capabilities=array_remove(capabilities,%s) WHERE id=%s', (revocation, device))
        elif revocation == 'session':
            db.execute('UPDATE sessions SET expires=now()-interval \'1 second\' WHERE device_id=%s', (device,))
        elif revocation == 'cancelled':
            db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task['id'],))
        elif revocation == 'generation':
            db.execute('UPDATE tasks SET generation=generation+1 WHERE id=%s', (task['id'],))
        else:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task['id'],))
    # Revoke after principal creation too: the writer must lock the live authority.
    with pytest.raises(HTTPException):
        args = dict(kind='result', title='Lumen test', body='Must not send')
        tools.invoke(task, 'lumen_notification_send', args, receipt(task, 'lumen_notification_send', args))
    with connection(user['id']) as db:
        assert not db.execute('SELECT id FROM notifications WHERE user_id=%s', (user['id'],)).fetchall()


def test_notification_tool_cannot_use_another_task_or_a_forged_generation():
    owner, user, mobile, _ = paired_mobile()
    task = running_task(mobile, user)
    _, foreign = account()
    principal = tools.principal(task)
    with pytest.raises(HTTPException):
        args = dict(kind='result', title='Denied', body='No foreign task')
        tools.invoke({**task, 'actor_id': foreign['id']}, 'lumen_notification_send', args, receipt(task, 'lumen_notification_send', args))
    with pytest.raises(HTTPException):
        args = dict(kind='result', title='Denied', body='No stale task')
        tools.invoke({**task, 'generation': task['generation']+1}, 'lumen_notification_send', args, receipt(task, 'lumen_notification_send', args))
    # HTTP result readers still require the real Mobile cookie proof.
    from server.jobs import get_task
    with pytest.raises(HTTPException) as denied:
        get_task(task['id'], principal)
    assert denied.value.status_code == 403
    assert mobile.get('/api/tasks/' + str(task['id'])).status_code == 200
    assert owner.get('/api/notifications').json()['items'] == []


@pytest.mark.parametrize('kind', ['browser', 'desktop'])
def test_existing_browser_and_desktop_task_producers_still_send(kind):
    owner, user = account()
    task = running_task(owner, user)
    if kind == 'desktop':
        device = owner.post('/api/devices', json={'name': 'Synthetic desktop', 'capabilities': ['tasks', 'notifications']}).json()
        with connection(user['id']) as db:
            task = db.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *', (device['id'], task['id'])).fetchone()
    assert 'error' not in send(task)
    assert len(owner.get('/api/notifications').json()['items']) == 1


def test_mobile_notification_works_through_real_native_mcp_transport():
    import json
    from server import native_tools
    from test_native_tools import rpc

    owner, user, mobile, _ = paired_mobile()
    task = running_task(mobile, user)
    with native_tools.binding(task, lambda: None) as native:
        names = {item['name'] for item in rpc(native, 'tools/list').json()['result']['tools']}
        assert 'lumen_notification_send' in names
        response = rpc(native, 'tools/call', {'name': 'lumen_notification_send', 'arguments': {
            'kind': 'result', 'title': 'Lumen test', 'body': 'Through native MCP',
        }}, 2).json()['result']
        assert not response.get('isError'), response
        result = json.loads(response['content'][0]['text'])
    assert result['eligible_mobile_devices'] == 0
    assert not result['push_pending'] and result['delivery_mode'] == 'inbox'
    assert [item['id'] for item in owner.get('/api/notifications').json()['items']] == [result['id']]
