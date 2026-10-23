"""Synthetic inbox owners and mocked APNs; never contacts Apple or a personal device."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from test_auth import account
from test_vault_remote_unlock import mobile
from test_mobile_push import provider, no_live_provider, TOKEN, PUSH
from server import mobile_push
from server.db import connection
from server.findings import parse
from server.notifications import proactive

PREFERENCES = '/api/notifications/preferences'


def notice(user, after=None):
    with connection(user['id']) as db:
        return proactive(db, {'id': None, 'actor_id': user['id'], 'workspace_id': user['workspace_id'], 'title': 'Check'},
                         parse('{"summary":"Report","findings":[{"key":"deadline","title":"Private title","detail":"Private detail"}]}'),
                         after or datetime.now(timezone.utc))


def mock_delivery(monkeypatch, status=200):
    records = []

    class Client:
        def __init__(self, **options):
            assert options == dict(http1=False, http2=True, timeout=3, trust_env=False, follow_redirects=False)

        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass

        async def post(self, url, **options):
            records.append({'url': url, **options})
            return httpx.Response(status, json={'reason': 'BadDeviceToken'} if status == 400 else {})

    monkeypatch.setattr(mobile_push.httpx, 'AsyncClient', Client)
    return records


def test_proactive_inbox_is_private_and_push_is_an_explicit_revisioned_optin(isolated_database):
    owner, user = account()
    other, _ = account()
    assert owner.get(PREFERENCES).json() == {'proactive_push': False, 'revision': 0}
    identity = notice(user)
    row = owner.get('/api/notifications').json()['items'][0]
    assert (row['id'], row['title'], row['body'], row['proactive'], row['attention']) == (identity, 'Private title', 'Private title\nPrivate detail', True, True)
    assert 'push_pending' not in row and other.get('/api/notifications').json()['items'] == []
    assert other.post('/api/notifications/' + str(identity), json={'revision': 1, 'read': True}).status_code == 404
    assert owner.put(PREFERENCES, json={'revision': 0, 'proactive_push': 'true'}).status_code == 422
    assert owner.put(PREFERENCES, json={'revision': 0, 'proactive_push': True}, headers={'X-Lumen-CSRF': 'wrong'}).status_code == 403
    assert owner.put(PREFERENCES, json={'revision': 0, 'proactive_push': True}).json() == {'revision': 1, 'proactive_push': True}
    assert owner.put(PREFERENCES, json={'revision': 0, 'proactive_push': False}).status_code == 409
    queued = notice(user)
    with connection(user['id']) as db:
        assert not db.execute('SELECT push_pending FROM notifications WHERE id=%s', (identity,)).fetchone()['push_pending']
        assert db.execute('SELECT push_pending FROM notifications WHERE id=%s', (queued,)).fetchone()['push_pending']
    assert owner.put(PREFERENCES, json={'revision': 1, 'proactive_push': False}).status_code == 200
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM notifications WHERE push_pending').fetchone()
    assert other.get(PREFERENCES).json()['proactive_push'] is False


def test_generic_hint_works_without_vault_and_retries_do_not_repeat(isolated_database, provider, monkeypatch):
    owner, user = account()
    phone = mobile(user)
    device = phone.get('/api/me').json()['user']['device_id']
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=ARRAY['notifications'] WHERE id=%s", (device,))
    assert phone.put(PUSH, json={'token': TOKEN, 'revision': 0}).status_code == 200
    with connection(user['id']) as db:
        assert db.execute('SELECT * FROM lumen_mobile_push_recipients()').fetchall() == []
        assert len(db.execute('SELECT * FROM lumen_mobile_notification_recipients()').fetchall()) == 1
    owner.put(PREFERENCES, json={'revision': 0, 'proactive_push': True}).raise_for_status()
    identity = notice(user)
    records = mock_delivery(monkeypatch)
    asyncio.run(mobile_push.notify_notification(user['id'], identity))
    asyncio.run(mobile_push.notify_notification(user['id'], identity))
    assert len(records) == 1
    sent = records[0]
    assert sent['json'] == {'aps': {'alert': 'Lumen: Neue Mitteilungen warten auf dich.'}, 'lumen_notification_id': str(identity), 'lumen_origin': mobile_push.notification_origin()}
    assert 'Private' not in str(sent['json'])
    assert sent['headers']['apns-collapse-id'] == 'lumen-notification-' + str(identity)
    assert sent['url'] == 'https://api.sandbox.push.apple.com/3/device/' + TOKEN


@pytest.mark.parametrize('block', ['default', 'quiet', 'read', 'archived', 'snoozed', 'expired', 'revoked', 'capability', 'session', 'foreign'])
def test_delivery_rechecks_quiet_times_owner_state_and_device_access(isolated_database, provider, monkeypatch, block):
    owner, user = account()
    phone = mobile(user)
    phone.put(PUSH, json={'token': TOKEN, 'revision': 0}).raise_for_status()
    if block != 'default':
        owner.put(PREFERENCES, json={'revision': 0, 'proactive_push': True}).raise_for_status()
    identity = notice(user, datetime.now(timezone.utc) + timedelta(hours=1) if block == 'quiet' else None)
    with connection() as db:
        if block in ('read', 'archived'):
            db.execute('UPDATE notifications SET ' + block + '=true WHERE id=%s', (identity,))
        elif block == 'snoozed':
            db.execute("UPDATE notifications SET snoozed_until=now()+interval '1 hour' WHERE id=%s", (identity,))
        elif block == 'expired':
            db.execute("UPDATE notifications SET visible_after=now()-interval '25 hours' WHERE id=%s", (identity,))
        elif block == 'revoked':
            db.execute('UPDATE devices SET revoked=true WHERE user_id=%s', (user['id'],))
        elif block == 'capability':
            db.execute("UPDATE devices SET capabilities=ARRAY['vault_sync'] WHERE user_id=%s", (user['id'],))
        elif block == 'session':
            db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id IN (SELECT id FROM devices WHERE user_id=%s)", (user['id'],))
    records = mock_delivery(monkeypatch)
    recipient = account()[1]['id'] if block == 'foreign' else user['id']
    asyncio.run(mobile_push.notify_notification(recipient, identity))
    assert records == []
    if block == 'quiet':
        assert owner.get('/api/notifications').json()['items'] == []


@pytest.mark.parametrize('status', [400, 503])
def test_failed_push_preserves_inbox_and_only_invalid_tokens_are_removed(isolated_database, provider, monkeypatch, status):
    owner, user = account()
    phone = mobile(user)
    phone.put(PUSH, json={'token': TOKEN, 'revision': 0}).raise_for_status()
    owner.put(PREFERENCES, json={'revision': 0, 'proactive_push': True}).raise_for_status()
    identity = notice(user)
    records = mock_delivery(monkeypatch, status)
    asyncio.run(mobile_push.notify_notification(user['id'], identity))
    assert len(records) == 1 and owner.get('/api/notifications').json()['items'][0]['id'] == identity
    assert phone.get(PUSH).json()['enabled'] is (status != 400)
    with connection(user['id']) as db:
        assert db.execute('SELECT push_pending FROM notifications WHERE id=%s', (identity,)).fetchone()['push_pending'] is (status == 503)


def test_unreachable_recipients_do_not_starve_later_notifications(isolated_database, monkeypatch):
    owner, user = account()
    owner.put(PREFERENCES, json={'revision': 0, 'proactive_push': True}).raise_for_status()
    identities = [notice(user) for _ in range(21)]
    attempts = []
    ticks = 0

    async def unavailable(user_id, identity):
        attempts.append(identity)

    async def next_tick(seconds):
        nonlocal ticks
        ticks += 1
        if ticks == 2:
            raise asyncio.CancelledError()

    monkeypatch.setattr(mobile_push, 'notify_notification', unavailable)
    monkeypatch.setattr(mobile_push.asyncio, 'sleep', next_tick)

    async def run():
        ready = asyncio.Event()
        ready.set()
        with pytest.raises(asyncio.CancelledError):
            await mobile_push._send_notifications(ready)

    asyncio.run(run())
    assert attempts == identities


def test_digest_batches_once_and_does_not_acknowledge_newer_content(isolated_database,provider,monkeypatch):
    from server import notifications
    owner,user=account()
    phone=mobile(user)
    phone.put(PUSH,json={'token':TOKEN,'revision':0}).raise_for_status()
    value=owner.get('/api/notifications/delivery').json()
    value.update(modes={'result':'digest'},quiet_from=0,quiet_until=0)
    owner.put('/api/notifications/delivery',json=value).raise_for_status()
    with connection(user['id']) as db:
        ids=[notifications.publish(db,user['id'],user['workspace_id'],'Ergebnis '+str(i),kind='result',key='result:'+str(i)) for i in range(3)]
        db.execute("UPDATE notifications SET push_after=date_trunc('hour',now()) WHERE user_id=%s",(user['id'],))
    records=mock_delivery(monkeypatch)
    original=mobile_push.httpx.AsyncClient
    class ChangedDuringSend(original):
        async def post(self,url,**options):
            with connection(user['id']) as db:
                notifications.publish(db,user['id'],user['workspace_id'],'Aktualisiertes Ergebnis',kind='result',key='result:0')
            return await super().post(url,**options)
    monkeypatch.setattr(mobile_push.httpx,'AsyncClient',ChangedDuringSend)
    asyncio.run(mobile_push.notify_notification(user['id'],ids[0]))
    assert len(records)==1 and records[0]['headers']['apns-collapse-id'].startswith('lumen-digest-')
    with connection(user['id']) as db:
        rows=db.execute('SELECT id,push_pending FROM notifications ORDER BY id').fetchall()
        assert rows[0]['push_pending'] and not any(row['push_pending'] for row in rows[1:])
    asyncio.run(mobile_push.notify_notification(user['id'],ids[1]))
    assert len(records)==1


def test_reminder_created_days_ago_still_delivers_at_its_planned_due_time(isolated_database,provider,monkeypatch):
    from uuid import uuid4
    owner,user=account()
    phone=mobile(user)
    phone.put(PUSH,json={'token':TOKEN,'revision':0}).raise_for_status()
    value=owner.get('/api/notifications/delivery').json()
    value.update(modes={'reminder':'immediate'},quiet_from=0,quiet_until=0)
    owner.put('/api/notifications/delivery',json=value).raise_for_status()
    row=owner.post('/api/notifications/reminders',json={'title':'Geplant für später','due':(datetime.now(timezone.utc)+timedelta(days=3)).isoformat(),'idempotency_key':str(uuid4())}).json()
    records=mock_delivery(monkeypatch)
    asyncio.run(mobile_push.notify_notification(user['id'],row['id']))
    assert not records
    with connection(user['id']) as db:
        db.execute("UPDATE notifications SET created=now()-interval '3 days',visible_after=now()-interval '3 days',push_after=now()-interval '1 second',snoozed_until=now()-interval '1 second' WHERE id=%s",(row['id'],))
    asyncio.run(mobile_push.notify_notification(user['id'],row['id']))
    assert len(records)==1
