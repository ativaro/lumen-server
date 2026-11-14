from uuid import uuid4
import pytest
from rust_tool_fixture import drive_tools as drive_tools
import notification_fixtures as notifications
from database import connection
from test_auth import account
from test_mobile_push_reconnect import connect

pytestmark = pytest.mark.usefixtures('drive_tools')


def question(owner, user):
    task = owner.post('/api/tasks', json={'prompt':'Welche Fassung?', 'idempotency_key':str(uuid4())}).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Welche Fassung soll ich verwenden?' WHERE id=%s", (task['id'],))
    with connection(user['id']) as db:
        identity = notifications.publish(db, user['id'], user['data_owner'], 'Welche Fassung?', 'Entwurf oder Finale?',
                                         kind='question', key='question:' + task['id'], task_id=task['id'],
                                         origin={'kind': 'task', 'id': task['id']}, attention=True)
        row = db.execute('SELECT * FROM notifications WHERE id=%s AND user_id=%s', (identity, user['id'])).fetchone()
    return task, row


def test_reply_continues_the_existing_conversation_exactly_once_and_completes_only_the_message():
    owner, user = account()
    task, row = question(owner, user)
    path = '/api/notifications/' + str(row['id']) + '/reply'
    body = {'revision':row['state_revision'], 'text':'Bitte verwende die finale Fassung.', 'request_id':str(uuid4())}
    first = owner.post(path, json=body)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result['task']['parent_id'] == task['id'] and result['task']['conversation_id'] == task['conversation_id']
    assert result['task']['prompt'] == body['text']
    assert result['notification']['read'] and result['notification']['resolved']
    assert owner.post(path, json=body).json()['task']['id'] == result['task']['id']
    assert owner.post(path, json={**body,'request_id':str(uuid4())}).status_code == 409
    assert len(owner.get('/api/tasks').json()) == 2


def test_reply_rechecks_owner_revision_and_device_grants_without_creating_work():
    owner, user = account()
    other, _ = account()
    _, row = question(owner, user)
    path = '/api/notifications/' + str(row['id']) + '/reply'
    body = {'revision':row['state_revision'], 'text':'Finale', 'request_id':str(uuid4())}
    assert other.post(path, json=body).status_code == 404
    owner.post('/api/notifications/' + str(row['id']), json={'revision':row['state_revision'],'read':True}).raise_for_status()
    assert owner.post(path, json=body).status_code == 409
    phone, identity = connect(owner)
    owner.put('/api/devices/' + identity + '/permissions', json={'capabilities':['notifications']}).raise_for_status()
    assert phone.post(path, json={**body,'revision':row['state_revision']+1}).status_code == 403
    assert len(owner.get('/api/tasks').json()) == 1
