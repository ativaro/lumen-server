"""Notification intent and completion are independent of reading and underlying jobs."""
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
import notification_fixtures as notifications
from test_auth import account
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools, receipt

pytestmark = pytest.mark.usefixtures('drive_tools')


def publish(user, **fields):
    with connection(user['id']) as db:
        return notifications.publish(db, user['id'], user['data_owner'], 'Recherche fertig',
                                     'Drei wichtige Ergebnisse.', key='research:one', **fields)


def test_intent_completion_and_cross_device_revision_are_distinct():
    owner, user = account()
    other, _ = account()
    identity = publish(user, kind='result')
    row = owner.get('/api/notifications').json()['items'][0]
    assert row['kind'] == 'result' and not row['resolved'] and not row['read']
    assert other.get('/api/notifications/' + str(identity) + '/context').status_code == 404
    path = '/api/notifications/' + str(identity)
    read = owner.post(path, json={'revision': row['state_revision'], 'read': True}).json()
    assert read['read'] and not read['resolved']
    done = owner.post(path, json={'revision': read['state_revision'], 'resolved': True}).json()
    assert done['resolved'] and done['state_revision'] > read['state_revision']
    assert owner.post(path, json={'revision': row['state_revision'], 'resolved': False}).status_code == 409
    assert other.post(path, json={'revision': done['state_revision'], 'resolved': False}).status_code == 404


def test_same_incident_updates_one_card_and_unchanged_delivery_stays_quiet():
    owner, user = account()
    identity = publish(user, kind='problem')
    path = '/api/notifications/' + str(identity)
    row = owner.post(path, json={'revision': 1, 'read': True, 'resolved': True}).json()
    assert publish(user, kind='problem') == identity
    assert owner.get('/api/notifications').json()['items'][0]['state_revision'] == row['state_revision']
    assert publish(user, kind='result') == identity
    rows = owner.get('/api/notifications').json()['items']
    assert len(rows) == 1 and rows[0]['kind'] == 'result' and not rows[0]['read'] and not rows[0]['resolved']


def test_selected_message_prepares_a_draft_without_sending_or_creating_a_task():
    owner, user = account()
    identity = publish(user, kind='question')
    response = owner.get('/api/notifications/' + str(identity) + '/context')
    assert response.status_code == 200
    draft = response.json()
    assert draft['parent_id'] is None and 'Recherche fertig' in draft['prompt']
    assert 'Drei wichtige Ergebnisse.' in draft['prompt']
    assert owner.get('/api/tasks').json() == []
    assert not owner.get('/api/notifications').json()['items'][0]['resolved']
    device = owner.post('/api/devices', json={'name': 'Meldungen', 'capabilities': ['notifications']}).json()
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    assert native.get('/bridge/notifications/' + str(identity) + '/context').status_code == 403


def test_notification_reference_is_not_an_executable_url():
    _, user = account()
    import pytest
    with pytest.raises(ValueError):
        publish(user, kind='suggestion', origin={'kind': 'url', 'id': 'https://untrusted.invalid/run'})
    with pytest.raises(ValueError):
        publish(user, kind='suggestion', origin={'kind': 'file', 'id': str(uuid4()), 'url': 'javascript:run()'})


def test_model_message_keeps_one_task_context_and_cannot_create_an_approval():
    import paired_mcp as mcp
    from paired_mcp import token_user
    owner, user = account()
    other, _ = account()
    response = owner.post('/api/tasks', json={'prompt':'Bitte recherchiere', 'idempotency_key':str(uuid4())})
    assert response.status_code == 200
    task = response.json()
    device = owner.post('/api/devices', json={'name': 'Message client', 'capabilities': ['notifications', 'tasks']}).json()
    marker = mcp.caller.set(token_user(device['token']))
    key = str(uuid4())
    try:
        first = mcp.lumen_notification_send('question', 'Welche Fassung?', 'Welche der zwei Fassungen soll ich verwenden?', key, task['id'])
        assert mcp.lumen_notification_send('question', 'Welche Fassung?', 'Welche der zwei Fassungen soll ich verwenden?', key, task['id'])['id'] == first['id']
    finally:
        mcp.caller.reset(marker)
    draft = owner.get('/api/notifications/' + str(first['id']) + '/context').json()
    assert draft['parent_id'] == task['id'] and draft['origin'] == {'kind':'task','id':task['id']}
    import pytest
    from fastapi import HTTPException
    foreign = other.post('/api/devices', json={'name': 'Other message client', 'capabilities': ['notifications', 'tasks']}).json()
    marker = mcp.caller.set(token_user(foreign['token']))
    try:
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_notification_send('question', 'Welche Fassung?', 'No foreign task', str(uuid4()), task['id'])
        assert denied.value.status_code in (403, 404)
        with pytest.raises(HTTPException) as invalid:
            mcp.lumen_notification_send('decision', 'Ausführen', 'Keine echte Freigabeanfrage vorhanden.', str(uuid4()))
        assert invalid.value.status_code == 422
    finally:
        mcp.caller.reset(marker)


def test_feed_searches_older_owned_messages_and_pages_updated_incidents():
    owner,user=account()
    other,_=account()
    with connection(user['id']) as db:
        old=notifications.publish(db,user['id'],user['data_owner'],'Ältester Fund','gesuchtes Unikat',key='old')
        for i in range(103):
            notifications.publish(db,user['id'],user['data_owner'],f'Neu {i}',key='new:'+str(i))
    page=owner.get('/api/notifications/feed').json()
    assert len(page['items'])==100 and page['next']
    tail=owner.get('/api/notifications/feed',params={'cursor':page['next']}).json()
    assert len(tail['items'])==4 and tail['next'] is None
    assert owner.get('/api/notifications/feed',params={'q':'Unikat'}).json()['items'][0]['id']==old
    with connection(user['id']) as db:
        notifications.publish(db,user['id'],user['data_owner'],'Aktualisierter Fund','noch relevant',key='old',kind='problem')
    assert owner.get('/api/notifications/feed?view=attention').json()['items'][0]['id']==old
    assert other.get('/api/notifications/'+str(old)).status_code==404
    assert not other.get('/api/notifications/feed').json()['items']
    assert owner.get('/api/notifications/feed?cursor=bad').status_code==422


def test_conversation_feedback_reuses_current_finding_state_and_rejects_stale_client(isolated_database, monkeypatch, tmp_path):
    import json
    from datetime import datetime, timedelta, timezone
    import pytest
    from fastapi import HTTPException
    import tool_dispatch as assistant_tools
    import native_worker as task_execution
    from test_native_tools import running
    from test_observation_preparation import prepared_watch
    from test_project_watch import due, output
    client, user, _, _, note, routine = prepared_watch(monkeypatch, tmp_path)
    monkeypatch.setattr(task_execution, 'respond', lambda *args: json.dumps(dict(action='answer', evaluation=json.loads(output(note)))))
    task_execution.execute(due(routine)[0]['id'])
    notice = client.get('/api/notifications/feed?view=proactive').json()['items'][0]
    chat = running(client, user)
    def change(revision, **fields):
        args = dict(identity=notice['id'], revision=revision, **fields)
        return assistant_tools.invoke(chat, 'lumen_notification_state', args, receipt(chat, 'lumen_notification_state', args))
    def finding():
        with connection(user['id']) as db:
            return db.execute('SELECT feedback,snoozed_until FROM routine_findings WHERE routine_id=%s AND active', (routine['id'],)).fetchone()
    read = change(notice['state_revision'], read=True)
    assert finding()['feedback'] == 'open' and not read['resolved']
    tomorrow = (datetime.now(timezone.utc)+timedelta(days=1)).replace(microsecond=0).isoformat()
    later = change(read['state_revision'], snoozed_until=tomorrow)
    assert finding()['snoozed_until'] == datetime.fromisoformat(tomorrow)
    with pytest.raises(HTTPException, match='409'):
        change(read['state_revision'], resolved=True)
    done = change(later['state_revision'], resolved=True)
    assert finding()['feedback'] == 'done' and finding()['snoozed_until'] is None
    assert done['resolved']
    replay = change(later['state_revision'], resolved=True)
    assert replay['state_revision'] == done['state_revision']
    with connection(user['id']) as db:
        assert db.execute('SELECT enabled FROM routines WHERE id=%s', (routine['id'],)).fetchone()['enabled']
