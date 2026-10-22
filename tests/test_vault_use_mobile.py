"""Synthetic intent, transaction and mobile delivery boundaries; no live services or keys."""
import asyncio
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
import httpx

from server import mobile_push, vault_catalogue as vault
from server.db import connection
from server.identity import digest
from test_auth import account
from test_mobile_push import PUSH, TOKEN, no_live_provider, provider
from test_vault_catalogue import credential, request, setup
from test_vault_http import credentials, login, propose
from test_vault_remote_unlock import mobile

pytestmark = pytest.mark.usefixtures('vault_storage')
CHANNEL = 'lumen_vault_use'


def test_unapproved_target_persists_intent_and_stays_blocked_before_network(monkeypatch):
    client, user, _, entry = login(monkeypatch, 'http://synthetic-unapproved.example:8123')
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS', '')
    monkeypatch.setattr(vault.service_access, 'https_request', lambda *a, **kw: pytest.fail('unapproved target dispatched'))
    row = propose(user, entry)
    assert row['state'] == 'pending' and row['target_approval_required'] is True
    assert row['can_approve_target'] is False
    route = '/api/vault/assistant/requests/' + str(row['id'])
    assert client.get(route).json()['target_approval_required'] is True
    assert client.post(route + '/approve', json=credentials(entry['origin'], allow_plaintext=True)).status_code == 400
    with connection(user['id']) as db:
        assert db.execute('SELECT state FROM vault_use_requests WHERE id=%s', (row['id'],)).fetchone()['state'] == 'pending'
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS', entry['origin'])
    assert client.get(route).json()['target_approval_required'] is False


def test_target_approval_capability_requires_full_browser_admin(monkeypatch):
    client, user, _, entry = setup(monkeypatch)
    row = request(user, entry)
    route = '/api/vault/assistant/requests/' + str(row['id'])
    assert client.get(route).json()['can_approve_target'] is False
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    assert client.get(route).json()['can_approve_target'] is True
    phone = mobile(user)
    assert phone.get(route).json()['can_approve_target'] is False
    assert phone.post('/api/services/origins', json={'origin': 'https://unapproved.invalid'}).status_code == 403
    # Even a projected identity carrying a stale admin bit must not advertise elevation.
    projected = dict(user, admin=True, device_id=uuid4(), device_kind='desktop')
    monkeypatch.setattr(vault, 'lock', lambda *a: None)
    assert vault.status(row['id'], projected)['can_approve_target'] is False
    other, _ = account()
    assert other.get(route).status_code == 404


def test_legacy_token_intent_survives_target_block_and_revocation_stays_live(monkeypatch):
    client, user, _, entry = setup(monkeypatch)
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS', '')
    monkeypatch.setattr(vault.service_access, 'https_request', lambda *a, **kw: pytest.fail('target gate bypassed'))
    row = request(user, entry)
    route = '/api/vault/assistant/requests/' + str(row['id'])
    assert row['state'] == 'pending' and row['target_approval_required'] is True
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS', entry['origin'])
    assert client.get(route).json()['target_approval_required'] is False
    # Revoking a target after review still blocks final execution.
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS', '')
    assert client.post(route + '/approve', json=credential()).status_code == 400
    assert client.get(route).json()['state'] == 'pending'


def test_only_new_committed_intents_emit_notification(monkeypatch):
    import os
    client, user, _, entry = setup(monkeypatch)
    identity, action = uuid4(), vault.Action(path='/status')
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL'], autocommit=True) as listener:
        listener.execute('LISTEN ' + CHANNEL)
        # Worker proposals may not load or use an API-only APNs key.
        monkeypatch.setattr(mobile_push, 'config', lambda: pytest.fail('worker read APNs configuration'))
        original = vault.connection
        transactions = []

        @contextmanager
        def before_commit(user_id=None):
            with original(user_id) as db:
                transactions.append(db)
                yield db
                if db is transactions[0]:
                    assert list(listener.notifies(timeout=0.1)) == []

        with monkeypatch.context() as patch:
            patch.setattr(vault, 'connection', before_commit)
            vault.propose(user, identity, 'personal', entry['id'], action, 'Read status')
        notes = list(listener.notifies(timeout=0.2, stop_after=1))
        assert [n.payload for n in notes] == [str(identity)]
        vault.propose(user, identity, 'personal', entry['id'], action, 'Read status')
        assert list(listener.notifies(timeout=0.1)) == []
        @contextmanager
        def rollback(user_id=None):
            with original(user_id) as db:
                yield db
                raise RuntimeError('synthetic transaction rollback')

        monkeypatch.setattr(vault, 'connection', rollback)
        rolled_back = uuid4()
        with pytest.raises(RuntimeError):
            vault.propose(user, rolled_back, 'personal', entry['id'], action, 'Read status')
        assert list(listener.notifies(timeout=0.1)) == []
    with connection(user['id']) as db:
        assert db.execute('SELECT id FROM vault_use_requests WHERE id=%s', (rolled_back,)).fetchone() is None


@pytest.fixture
def use_provider(provider, monkeypatch):
    class Client(provider[3]):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, *args, **kwargs):
            return super().post(*args, **kwargs)

    monkeypatch.setattr(mobile_push.httpx, 'AsyncClient', Client)
    return provider[2]


def opted_in(user, token=TOKEN):
    phone = mobile(user)
    phone.put(PUSH, json={'token': token, 'revision': 0}).raise_for_status()
    return phone


def test_api_listener_delivers_generic_use_hint_and_shuts_down(monkeypatch, use_provider):
    _, user, _, entry = setup(monkeypatch)
    opted_in(user)

    async def scenario():
        ready = asyncio.Event()
        async with mobile_push.use_request_hints(ready):
            await asyncio.wait_for(ready.wait(), 3)
            row = await asyncio.to_thread(request, user, entry)
            async with asyncio.timeout(3):
                while not use_provider:
                    await asyncio.sleep(0.01)
            assert use_provider[0]['json'] == {
                'aps': {'alert': 'Lumen: Eine Vault-Werkzeuganfrage wartet auf Freigabe.'},
                'lumen_vault_use_request': str(row['id']),
            }
        # No listener or sender survives API shutdown.
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

    asyncio.run(scenario())


def test_only_one_api_listener_leads_and_standby_takes_over(monkeypatch):
    # No APNs configuration or real delivery is needed to exercise PostgreSQL leadership.
    received = []

    async def receive(identity):
        received.append(identity)

    monkeypatch.setattr(mobile_push, 'notify_use', receive)

    async def scenario():
        ready, standby = asyncio.Event(), asyncio.Event()
        first = mobile_push.use_request_hints(ready)
        await first.__aenter__()
        try:
            await asyncio.wait_for(ready.wait(), 3)
            async with mobile_push.use_request_hints(standby):
                await asyncio.sleep(0.1)
                assert not standby.is_set()
                identity = uuid4()
                with connection() as db:
                    db.execute('SELECT pg_notify(%s,%s)', (CHANNEL, str(identity)))
                async with asyncio.timeout(3):
                    while not received:
                        await asyncio.sleep(0.01)
                assert received == [identity]
                await first.__aexit__(None, None, None)
                assert not ready.is_set()
                await asyncio.wait_for(standby.wait(), 4)
        finally:
            await first.__aexit__(None, None, None)
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

    asyncio.run(scenario())


def test_listener_shutdown_cancels_inflight_http(monkeypatch, use_provider):
    _, user, _, entry = setup(monkeypatch)
    opted_in(user)

    async def scenario():
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def blocked(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        monkeypatch.setattr(mobile_push.httpx.AsyncClient, 'post', blocked)
        ready = asyncio.Event()
        async with mobile_push.use_request_hints(ready):
            await asyncio.wait_for(ready.wait(), 3)
            await asyncio.to_thread(request, user, entry)
            await asyncio.wait_for(started.wait(), 3)
        assert cancelled.is_set()
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

    asyncio.run(scenario())


def test_listener_discards_malformed_and_excess_hints_without_growing_backlog():
    async def scenario():
        ready = asyncio.Event()
        queue = asyncio.Queue(maxsize=2)
        listener = asyncio.create_task(mobile_push._listen_use_requests(queue, ready))
        try:
            await asyncio.wait_for(ready.wait(), 3)
            with connection() as db:
                for payload in ['invalid', str(uuid4()).upper(), *[str(uuid4()) for _ in range(50)]]:
                    db.execute('SELECT pg_notify(%s,%s)', (CHANNEL, payload))
            async with asyncio.timeout(3):
                while queue.qsize() != 2:
                    await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert queue.qsize() == 2 and not listener.done()
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
        assert not ready.is_set()

    asyncio.run(scenario())


@pytest.mark.parametrize('mode', ['failure', 'unregistered'])
def test_use_delivery_failure_is_advisory_and_token_removal_is_fenced(monkeypatch, use_provider, caplog, mode):
    client, user, _, entry = setup(monkeypatch)
    phone = opted_in(user)
    row = request(user, entry)

    async def send(*args, **kwargs):
        if mode == 'failure':
            raise httpx.ConnectError(TOKEN)
        return httpx.Response(410, json={'reason': 'Unregistered'})

    monkeypatch.setattr(mobile_push.httpx.AsyncClient, 'post', send)
    asyncio.run(mobile_push.notify_use(row['id']))
    assert client.get('/api/vault/assistant/requests/' + str(row['id'])).json()['state'] == 'pending'
    assert TOKEN not in caplog.text
    if mode == 'unregistered':
        assert phone.get(PUSH).json()['revision'] == 2
        assert phone.get(PUSH).json()['enabled'] is False
        assert phone.put(PUSH, json={'token': TOKEN, 'revision': 1}).status_code == 409


@pytest.mark.parametrize('change', ['expired', 'declined', 'version', 'hidden', 'origin', 'kind', 'inactive', 'revoked', 'revision', 'capability', 'session', 'optout'])
def test_use_hint_rechecks_current_authorities(monkeypatch, use_provider, change):
    client, user, body, entry = setup(monkeypatch)
    phone = opted_in(user)
    row = request(user, entry)
    with connection() as db:
        if change == 'expired':
            db.execute("UPDATE vault_use_requests SET expires=now()-interval '1 second' WHERE id=%s", (row['id'],))
        elif change == 'declined':
            db.execute("UPDATE vault_use_requests SET state='declined' WHERE id=%s", (row['id'],))
        elif change == 'inactive':
            db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
        elif change in ('revoked', 'revision', 'capability'):
            device = db.execute('SELECT device_id FROM sessions WHERE token_hash=%s', (digest(phone.cookies['lumen_session']),)).fetchone()['device_id']
            if change == 'revoked':
                db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device,))
            elif change == 'revision':
                db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device,))
            else:
                db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'vault_sync') WHERE id=%s", (device,))
        elif change == 'session':
            db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=%s", (digest(phone.cookies['lumen_session']),))
    if change == 'version':
        client.post('/api/vault/personal/versions/' + str(uuid4()), params={'expected': body['version_id']}, content=bytes.fromhex('03d9a29a67fb4bb501000400') + b'changed').raise_for_status()
    elif change in ('hidden', 'origin', 'kind'):
        entries = [] if change == 'hidden' else [{**entry, change: 'note' if change == 'kind' else 'https://changed.invalid'}]
        client.put('/api/vault/assistant/catalogue', json={**body, 'entries': entries}).raise_for_status()
    elif change == 'optout':
        phone.delete(PUSH).raise_for_status()
    asyncio.run(mobile_push.notify_use(row['id']))
    assert use_provider == []


def test_shared_hint_stays_with_request_owner_and_revoked_membership_blocks(monkeypatch, use_provider):
    owner, owner_user, _, entry = setup(monkeypatch)
    reader, user = account()
    opted_in(owner_user, 'aa' * 32)
    opted_in(user)
    other, stranger = account()
    opted_in(stranger, 'bb' * 32)
    shared = owner.post('/api/vault/shared', json={'title': 'Synthetic shared'}).json()
    route = '/api/vault/shared/' + shared['id']
    version = str(uuid4())
    blob = bytes.fromhex('03d9a29a67fb4bb501000400') + b'shared'
    owner.post(route + '/versions/' + version + '?epoch=1', content=blob).raise_for_status()
    owner.post(route + '/members', json={'email': user['email'], 'role': 'reader'}).raise_for_status()
    scope = 'shared/' + shared['id']
    reader.put('/api/vault/assistant/catalogue', json={'scope': scope, 'version_id': version, 'entries': [entry]}).raise_for_status()
    row = vault.propose(user, uuid4(), scope, entry['id'], vault.Action(path='/status'), 'Read status')
    asyncio.run(mobile_push.notify_use(row['id']))
    assert len(use_provider) == 1 and use_provider[0]['url'].endswith('/' + TOKEN)
    assert reader.get('/api/vault/assistant/requests').json()[0]['id'] == str(row['id'])
    use_provider.clear()
    owner.post(route + '/versions/' + str(uuid4()) + '?epoch=1&expected=' + version + '&revoke=' + str(user['id']), content=blob + b'new').raise_for_status()
    asyncio.run(mobile_push.notify_use(row['id']))
    assert use_provider == [] and reader.get('/api/vault/assistant/requests').json() == []
