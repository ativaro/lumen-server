"""Optional generic APNs hints; fresh authenticated Vault requests remain the authority."""
import asyncio
import importlib.util
import logging
import os
import re
import stat
import time
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

import httpx
import jwt
import psycopg
from psycopg.rows import dict_row
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .db import connection
from .engine import cipher
from .mobile_devices import lock as lock_mobile
from .vault_remote_unlock import live
from .identity import digest
from .vault_catalogue import USE_CHANNEL

router = APIRouter(prefix='/api/mobile/push')
HOSTS = {'production': 'api.push.apple.com', 'sandbox': 'api.sandbox.push.apple.com'}
_provider_tokens = {}
_provider_lock = threading.Lock()
# HTTP/2 header debug and HTTP client URL logs otherwise expose bearer/device tokens.
logging.getLogger('hpack.hpack').setLevel(logging.WARNING)
logging.getLogger('httpx').addFilter(lambda record: not any(host in record.getMessage() for host in HOSTS.values()))


class Registration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(pattern=r'^(?:[A-Fa-f0-9]{2}){32,100}$')
    revision: int = Field(ge=0, strict=True)


def config():
    path = Path(os.environ.get('LUMEN_APNS_KEY_FILE', ''))
    team = os.environ.get('LUMEN_APNS_TEAM_ID', '')
    key_id = os.environ.get('LUMEN_APNS_KEY_ID', '')
    topic = os.environ.get('LUMEN_APNS_TOPIC', '')
    environment = os.environ.get('LUMEN_APNS_ENVIRONMENT', 'production')
    if (not path.is_absolute() or not re.fullmatch(r'[A-Z0-9]{10}', team)
            or not re.fullmatch(r'[A-Z0-9]{10}', key_id)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{2,254}', topic)
            or environment not in HOSTS or importlib.util.find_spec('h2') is None):
        return None
    try:
        # Resolve Secret-mount symlinks once, then validate/read the same protected regular file.
        with os.fdopen(os.open(path.resolve(), os.O_RDONLY | os.O_NOFOLLOW), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid not in (0, os.geteuid()):
                return None
            pem = stream.read(16385)
        if len(pem) > 16384:
            return None
        key = serialization.load_pem_private_key(pem, password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            return None
        return {'pem': pem, 'team': team, 'key_id': key_id, 'topic': topic, 'host': HOSTS[environment]}
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
        return None


def principal(db, request):
    proof = digest(request.cookies.get('lumen_session', ''))
    who = db.execute('SELECT * FROM lumen_mobile_notification_session(%s)', (proof,)).fetchone()
    if not who:
        raise HTTPException(403, 'Eine aktuelle mobile Benachrichtigungsfreigabe wird benötigt.')
    lock_mobile(db, {'device_kind': 'mobile', 'device_id': who['device_id']}, 'notifications')
    return proof, who


def setting(db, proof, who):
    return db.execute(
        """SELECT revision,token_cipher IS NOT NULL AND session_hash=%s AND permissions_revision=%s AS enabled
        FROM mobile_push_tokens WHERE device_id=%s""",
        (proof, who['permissions_revision'], who['device_id']),
    ).fetchone() or {'enabled': False, 'revision': 0}


def lock_setting(db, device_id):
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('mobile-push:' + str(device_id),))


@router.get('')
def status(request: Request, user=Depends(current_user)):
    with connection(user['id']) as db:
        proof, who = principal(db, request)
        return {'available': config() is not None, **setting(db, proof, who)}


@router.put('')
def register(body: Registration, request: Request, user=Depends(current_user)):
    with connection(user['id']) as db:
        proof, who = principal(db, request)
        lock_setting(db, who['device_id'])
        if body.revision != setting(db, proof, who)['revision']:
            raise HTTPException(409, 'Die Push-Einstellung hat sich geändert. Bitte erneut prüfen.')
        if config() is None:
            raise HTTPException(409, 'Push ist auf diesem Server noch nicht eingerichtet.')
        row = db.execute(
            """INSERT INTO mobile_push_tokens(device_id,user_id,session_hash,permissions_revision,token_cipher,revision)
            VALUES(%s,%s,%s,%s,%s,1) ON CONFLICT(device_id) DO UPDATE SET session_hash=excluded.session_hash,
            permissions_revision=excluded.permissions_revision,token_cipher=excluded.token_cipher,
            revision=mobile_push_tokens.revision+1,updated=clock_timestamp() RETURNING revision""",
            (who['device_id'], user['id'], proof, who['permissions_revision'], cipher().encrypt(body.token.lower().encode()).decode()),
        ).fetchone()
    return {'available': True, 'enabled': True, 'revision': row['revision']}


@router.delete('')
def unregister(request: Request, user=Depends(current_user)):
    with connection(user['id']) as db:
        proof, who = principal(db, request)
        lock_setting(db, who['device_id'])
        row = db.execute(
            """INSERT INTO mobile_push_tokens(device_id,user_id,session_hash,permissions_revision,token_cipher,revision)
            VALUES(%s,%s,%s,%s,NULL,1) ON CONFLICT(device_id) DO UPDATE SET token_cipher=NULL,
            revision=mobile_push_tokens.revision+1,updated=clock_timestamp() RETURNING revision""",
            (who['device_id'], user['id'], proof, who['permissions_revision']),
        ).fetchone()
    return {'available': config() is not None, 'enabled': False, 'revision': row['revision']}


def provider_token(pem, team, key_id):
    identity = (pem, team, key_id)
    with _provider_lock:
        cached = _provider_tokens.get(identity)
        now = time.monotonic()
        if cached is None or now - cached[1] >= 1800:
            token = jwt.encode({'iss': team, 'iat': int(time.time())}, pem, algorithm='ES256', headers={'kid': key_id})
            _provider_tokens.clear()
            _provider_tokens[identity] = (token, now)
        return _provider_tokens[identity][0]


def notify(user_id, identity):
    """Background hint only: failures never alter the request or interrupt foreground polling."""
    settings = config()
    if settings is None:
        return
    try:
        with connection(user_id) as db:
            recipients = db.execute('SELECT * FROM lumen_mobile_push_recipients() LIMIT 20').fetchall()
        with httpx.Client(http1=False, http2=True, timeout=3, trust_env=False, follow_redirects=False) as client:
            for recipient in recipients:
                with connection(user_id) as db:
                    row = db.execute("SELECT * FROM vault_unlock_requests WHERE id=%s AND state='pending'", (identity,)).fetchone()
                    live(db, row)
                    if not db.execute('SELECT 1 FROM lumen_mobile_push_recipients() WHERE device_id=%s AND token_cipher=%s',
                                      (recipient['device_id'], recipient['token_cipher'])).fetchone():
                        continue
                token = cipher().decrypt(recipient['token_cipher'].encode()).decode()
                if not re.fullmatch(r'(?:[a-f0-9]{2}){32,100}', token):
                    continue
                response = client.post(
                    'https://' + settings['host'] + '/3/device/' + token,
                    headers={'authorization': 'bearer ' + provider_token(settings['pem'], settings['team'], settings['key_id']),
                             'apns-topic': settings['topic'], 'apns-push-type': 'alert', 'apns-priority': '10',
                             'apns-expiration': str(int(row['expires'].timestamp()))},
                    json={'aps': {'alert': 'Lumen: Eine Entsperranfrage wartet auf Freigabe.'}, 'lumen_vault_unlock_request': str(identity)},
                )
                if response.status_code == 410 or (response.status_code == 400 and response.json().get('reason') == 'BadDeviceToken'):
                    with connection(user_id) as db:
                        lock_setting(db, recipient['device_id'])
                        db.execute('UPDATE mobile_push_tokens SET token_cipher=NULL,revision=revision+1,updated=clock_timestamp() WHERE device_id=%s AND token_cipher=%s', (recipient['device_id'], recipient['token_cipher']))
                elif response.status_code != 200:
                    logging.getLogger('lumen.mobile').warning('apns.delivery.failed')
    except HTTPException:
        return
    except Exception:
        logging.getLogger('lumen.mobile').warning('apns.delivery.failed')


@asynccontextmanager
async def _hint_connection(user_id=None):
    async with await psycopg.AsyncConnection.connect(
        os.environ['LUMEN_DATABASE_URL'], row_factory=dict_row, connect_timeout=3,
        options='-c statement_timeout=3000',
    ) as db:
        if user_id is not None:
            await db.execute('SET LOCAL ROLE lumen_app')
            await db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(user_id),))
        yield db


async def notify_use(identity):
    """API-only advisory hint, with fresh owner/RLS/version and per-device checks."""
    settings = config()
    if settings is None:
        return
    try:
        # Bound the whole delivery as well as each HTTP request; cancellation closes both clients.
        async with asyncio.timeout(10):
            async with _hint_connection() as db:
                owner = await (await db.execute(
                    'SELECT r.user_id FROM vault_use_requests r JOIN users u ON u.id=r.user_id AND u.active WHERE r.id=%s',
                    (identity,),
                )).fetchone()
            if not owner:
                return
            user_id = owner['user_id']
            async with _hint_connection(user_id) as db:
                recipients = await (await db.execute('SELECT * FROM lumen_mobile_push_recipients() LIMIT 20')).fetchall()
            async with httpx.AsyncClient(http1=False, http2=True, timeout=3, trust_env=False, follow_redirects=False) as client:
                for recipient in recipients:
                    async with _hint_connection(user_id) as db:
                        # RLS checks current shared membership; never send to another member's devices.
                        row = await (await db.execute(
                            """SELECT r.expires FROM vault_use_requests r JOIN vault_catalogues c
                            ON c.user_id=r.user_id AND c.scope=r.scope AND c.version_id=r.version_id
                            WHERE r.id=%s AND r.state='pending' AND r.expires>clock_timestamp()
                            AND EXISTS(SELECT 1 FROM jsonb_array_elements(c.entries) e WHERE e->>'id'=r.entry_id
                              AND e->>'origin'=r.origin AND (e->>'kind'='token' OR (r.action->>'kind'='http' AND e->>'kind'='login')))
                            AND ((r.scope='personal' AND EXISTS(SELECT 1 FROM vault_versions v WHERE v.id=r.version_id AND v.current))
                              OR EXISTS(SELECT 1 FROM shared_vault_versions v WHERE 'shared/'||v.vault_id::text=r.scope
                                AND v.id=r.version_id AND v.current))""", (identity,),
                        )).fetchone()
                        if not row:
                            return
                        if not await (await db.execute(
                            'SELECT 1 FROM lumen_mobile_push_recipients() WHERE device_id=%s AND token_cipher=%s',
                            (recipient['device_id'], recipient['token_cipher']),
                        )).fetchone():
                            continue
                    token = cipher().decrypt(recipient['token_cipher'].encode()).decode()
                    if not re.fullmatch(r'(?:[a-f0-9]{2}){32,100}', token):
                        continue
                    response = await client.post(
                        'https://' + settings['host'] + '/3/device/' + token,
                        headers={'authorization': 'bearer ' + provider_token(settings['pem'], settings['team'], settings['key_id']),
                                 'apns-topic': settings['topic'], 'apns-push-type': 'alert', 'apns-priority': '10',
                                 'apns-expiration': str(int(row['expires'].timestamp()))},
                        json={'aps': {'alert': 'Lumen: Eine Vault-Werkzeuganfrage wartet auf Freigabe.'},
                              'lumen_vault_use_request': str(identity)},
                    )
                    if response.status_code == 410 or (response.status_code == 400 and response.json().get('reason') == 'BadDeviceToken'):
                        async with _hint_connection(user_id) as db:
                            await db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('mobile-push:' + str(recipient['device_id']),))
                            await db.execute('UPDATE mobile_push_tokens SET token_cipher=NULL,revision=revision+1,updated=clock_timestamp() WHERE device_id=%s AND token_cipher=%s', (recipient['device_id'], recipient['token_cipher']))
                    elif response.status_code != 200:
                        logging.getLogger('lumen.mobile').warning('apns.delivery.failed')
    except Exception:
        logging.getLogger('lumen.mobile').warning('apns.delivery.failed')


async def _listen_use_requests(queue, ready):
    while True:
        try:
            async with await psycopg.AsyncConnection.connect(
                os.environ['LUMEN_DATABASE_URL'], autocommit=True, row_factory=dict_row, connect_timeout=3,
                options='-c statement_timeout=3000',
            ) as db:
                leader = await (await db.execute("SELECT pg_try_advisory_lock(hashtextextended('lumen-vault-use-push',0)) AS ok")).fetchone()
                if leader['ok']:
                    await db.execute('LISTEN ' + USE_CHANNEL)
                    ready.set()
                    while True:
                        async for note in db.notifies(timeout=1, stop_after=32):
                            # NOTIFY is a hint, never authority. Malformed/full queues are discarded.
                            try:
                                identity = UUID(note.payload)
                                if str(identity) == note.payload:
                                    queue.put_nowait(identity)
                            except (ValueError, asyncio.QueueFull):
                                pass
        except Exception:
            logging.getLogger('lumen.mobile').warning('apns.listener.reconnecting')
        finally:
            ready.clear()
        await asyncio.sleep(2)


async def _send_use_requests(queue):
    while True:
        identity = await queue.get()
        try:
            await notify_use(identity)
        finally:
            queue.task_done()


def notification_origin():
    from .desktop_app_session import origin
    return origin().rstrip('/').lower()


async def _pending_notification(db, identity):
    delivery=await (await db.execute(
        """SELECT n.id,n.user_id,n.origin,n.state_revision,n.push_mode,n.push_after,n.push_after+interval '24 hours' AS expires FROM notifications n
        LEFT JOIN notification_preferences p ON p.user_id=n.user_id
        WHERE n.id=%s AND (NOT n.proactive OR p.proactive_push) AND n.push_pending AND NOT n.read AND NOT n.archived AND NOT n.resolved
        AND n.visible_after<=clock_timestamp() AND n.push_after<=clock_timestamp() AND n.push_after>clock_timestamp()-interval '24 hours' AND (n.kind='reminder' OR n.visible_after>clock_timestamp()-interval '24 hours')
        AND (n.snoozed_until IS NULL OR n.snoozed_until<=clock_timestamp())
        AND (n.origin->>'kind' IS DISTINCT FROM 'project' OR NOT n.origin ? 'item_id' OR lumen_project_task_reminder_current(n.id))""", (identity,),
    )).fetchone()
    if delivery and delivery.get('origin',{}).get('kind')=='calendar_event':
        from .calendar_reminders import reference,current
        from datetime import datetime,timezone
        ref=reference(delivery['origin'])
        pref=await (await db.execute('SELECT payload FROM inbox_preferences WHERE owner_id=%s',(delivery['user_id'],))).fetchone()
        if not ref or not pref or not pref['payload'].get('notify_calendar'):
            return None
        event=await (await db.execute('SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s',(ref.item_id,ref.id))).fetchone()
        if not await asyncio.to_thread(current,event,ref,{'id':delivery['user_id']},datetime.now(timezone.utc),push=True):
            return None
    return delivery


async def notify_notification(user_id, identity):
    """Send an optional generic hint; the authenticated inbox retains the actual content."""
    settings = config()
    if settings is None:
        return
    try:
        async with asyncio.timeout(10):
            async with _hint_connection(user_id) as db:
                delivery=await _pending_notification(db, identity)
                if not delivery:
                    return
                snapshots=[delivery]
                if delivery['push_mode']=='digest':
                    snapshots=await (await db.execute("SELECT id,state_revision,push_after,push_mode FROM notifications WHERE user_id=%s AND push_pending AND push_mode='digest' AND push_after=%s ORDER BY id LIMIT 500",(user_id,delivery['push_after']))).fetchall()
                recipients = await (await db.execute('SELECT * FROM lumen_mobile_notification_recipients() LIMIT 20')).fetchall()
            if not recipients:
                return
            delivered = True
            async with httpx.AsyncClient(http1=False, http2=True, timeout=3, trust_env=False, follow_redirects=False) as client:
                for recipient in recipients:
                    async with _hint_connection(user_id) as db:
                        row = await _pending_notification(db, identity)
                        if not row or any(row[key]!=delivery[key] for key in ('state_revision','push_after','push_mode')):
                            return
                        if not await (await db.execute(
                            'SELECT 1 FROM lumen_mobile_notification_recipients() WHERE device_id=%s AND token_cipher=%s',
                            (recipient['device_id'], recipient['token_cipher']),
                        )).fetchone():
                            continue
                    token = cipher().decrypt(recipient['token_cipher'].encode()).decode()
                    if not re.fullmatch(r'(?:[a-f0-9]{2}){32,100}', token):
                        continue
                    response = await client.post(
                        'https://' + settings['host'] + '/3/device/' + token,
                        headers={'authorization': 'bearer ' + provider_token(settings['pem'], settings['team'], settings['key_id']),
                                 'apns-topic': settings['topic'], 'apns-push-type': 'alert', 'apns-priority': '10',
                                 'apns-expiration': str(int(row['expires'].timestamp())),
                                 'apns-collapse-id': 'lumen-digest-'+str(int(row['push_after'].timestamp())) if row['push_mode']=='digest' else 'lumen-notification-'+str(identity)},
                        json={'aps': {'alert': 'Lumen: Neue Mitteilungen warten auf dich.'},
                              'lumen_notification_id': str(identity), 'lumen_origin': notification_origin()},
                    )
                    if response.status_code == 410 or (response.status_code == 400 and response.json().get('reason') == 'BadDeviceToken'):
                        async with _hint_connection(user_id) as db:
                            await db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('mobile-push:' + str(recipient['device_id']),))
                            await db.execute('UPDATE mobile_push_tokens SET token_cipher=NULL,revision=revision+1,updated=clock_timestamp() WHERE device_id=%s AND token_cipher=%s', (recipient['device_id'], recipient['token_cipher']))
                    elif response.status_code != 200:
                        delivered = False
                        logging.getLogger('lumen.mobile').warning('apns.notification.failed')
            if delivered:
                async with _hint_connection(user_id) as db:
                    await db.execute("""UPDATE notifications n SET push_pending=false FROM unnest(%s::bigint[],%s::integer[],%s::timestamptz[],%s::text[]) AS sent(id,revision,due,mode)
                        WHERE n.user_id=%s AND n.id=sent.id AND n.state_revision=sent.revision AND n.push_after=sent.due AND n.push_mode=sent.mode""",
                        ([item['id'] for item in snapshots],[item['state_revision'] for item in snapshots],[item['push_after'] for item in snapshots],[item['push_mode'] for item in snapshots],user_id))
    except Exception:
        logging.getLogger('lumen.mobile').warning('apns.notification.failed')


async def _send_notifications(ready):
    after = 0
    while True:
        if ready.is_set():
            try:
                async with _hint_connection() as db:
                    await db.execute("UPDATE notifications SET push_pending=false WHERE push_pending AND (read OR archived OR resolved OR push_after<clock_timestamp()-interval '24 hours')")
                    rows = await (await db.execute(
                        """SELECT id,user_id FROM notifications WHERE push_pending AND id>%s AND visible_after<=clock_timestamp() AND push_after<=clock_timestamp()
                        AND (snoozed_until IS NULL OR snoozed_until<=clock_timestamp()) ORDER BY id LIMIT 20""", (after,),
                    )).fetchall()
                # Rotate retries so an unreachable phone cannot block later users' hints.
                after = rows[-1]['id'] if rows else 0
                for row in rows:
                    if not ready.is_set():
                        break
                    await notify_notification(row['user_id'], row['id'])
            except Exception:
                logging.getLogger('lumen.mobile').warning('apns.notifications.retry')
        await asyncio.sleep(15)


@asynccontextmanager
async def use_request_hints(ready=None):
    """One leader across API processes, bounded advisory backlog, cancellable shutdown."""
    queue = asyncio.Queue(maxsize=32)
    ready = ready or asyncio.Event()
    tasks = [asyncio.create_task(_listen_use_requests(queue, ready)),
             asyncio.create_task(_send_use_requests(queue)), asyncio.create_task(_send_notifications(ready))]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
