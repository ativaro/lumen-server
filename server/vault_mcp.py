"""Session-only MCP delegation. Durable rows contain references, never credentials."""
from datetime import datetime, timedelta, timezone
import json
import asyncio
import os
import threading
import time
from typing import Literal
from uuid import UUID, uuid4
from urllib.parse import unquote, urlsplit

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response, StreamingResponse
from starlette.background import BackgroundTask
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from . import remote_mcp, service_access as broker, vault_catalogue as vault

router = APIRouter()
_grants = {}
_lock = threading.RLock()
_reaper = None
LIFETIME = 3600

class Action(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['mcp'] = 'mcp'
    title: str = Field(min_length=1, max_length=100)
    path: str = Field(default='', max_length=1000)
    connection_id: UUID
    revision: StrictInt = Field(ge=0)

    @model_validator(mode='after')
    def relative_path(self):
        value = unquote(self.path)
        if self.path and (not self.path.startswith('/') or self.path.startswith('//') or '#' in value
                         or '\\' in value or any(ord(c) <= 32 or ord(c) >= 127 for c in value)
                         or any(p in ('.', '..') for p in value.split('/'))):
            raise ValueError('Use an origin-relative MCP path without credentials or traversal')
        return self


def discard(identity, expected=None, through_revision=None):
    with _lock:
        current = _grants.get(str(identity))
        if (current and (expected is None or current['nonce'] == expected)
                and (through_revision is None or current['revision'] <= through_revision)):
            del _grants[str(identity)]
            from .vault_mcp_transport import forget
            forget(current['nonce'])


def prune():
    with _lock:
        for identity, grant in list(_grants.items()):
            if grant['deadline'] <= time.monotonic():
                discard(identity, grant['nonce'])


def reap():
    while True:
        time.sleep(1)
        prune()


def propose(user, identity, entry_id, title, path, reason, connection_id=None):
    revision = 0
    if connection_id:
        with connection(user['id']) as db:
            row = owned(db, connection_id, user)
            cfg = broker.config(row)
            if cfg['vault_ref']['entry_id'] != entry_id:
                raise HTTPException(409, 'Die Verbindung verweist auf einen anderen Tresoreintrag.')
            revision = row['revision']
            title, path = row['title'], cfg['path']
    action = Action(title=title, path=path, connection_id=connection_id or identity, revision=revision)
    return vault.propose(user, identity, 'personal', entry_id, action, reason)


def owned(db, identity, user):
    row = db.execute('SELECT * FROM service_access WHERE id=%s AND user_id=%s AND NOT revoked FOR UPDATE',
                     (identity, user['id'])).fetchone()
    if not row or not broker.config(row).get('vault_ref'):
        raise HTTPException(404, 'Diese Vault-Verbindung wurde nicht gefunden.')
    return row


def valid_entry(db, row):
    published = db.execute('SELECT * FROM vault_catalogues WHERE scope=%s FOR SHARE', (row['scope'],)).fetchone()
    if (row['scope'] != 'personal' or not published or published['version_id'] != row['version_id']
            or vault.current_version(db, row['scope']) != row['version_id']
            or not any(e['id'] == row['entry_id'] and e['kind'] == 'token' and e['origin'] == row['origin']
                       for e in published['entries'])):
        raise HTTPException(409, 'Der Tresoreintrag wurde geändert oder ausgeblendet. Erneut freigeben.')


def envelope(value, row, action):
    if (not isinstance(value, dict) or set(value) != {'origin', 'url', 'token_secret'}
            or any(not isinstance(v, str) or not 1 <= len(v) <= 4096
                   or any(ord(c) < 32 or ord(c) > 126 for c in v) for v in value.values())
            or value['origin'] != row['origin']):
        raise HTTPException(422, 'Ungültige MCP-Freigabe.')
    target, _ = remote_mcp.endpoint(value['url'], False)
    parsed = urlsplit(value['url'])
    if target != row['origin'] or (action.path and (parsed.path + ('?' + parsed.query if parsed.query else '')) != action.path):
        raise HTTPException(422, 'Die MCP-Adresse entspricht nicht der bestätigten Anfrage.')
    return value


def approve(identity, value, user):
    global _reaper
    grant = None
    try:
        with connection(user['id']) as db:
            vault.lock(db, user, 'vault_sync')
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (str(user['id']),))
            row = db.execute("SELECT *,expires>now() valid FROM vault_use_requests WHERE id=%s FOR UPDATE", (identity,)).fetchone()
            if not row or row['state'] != 'pending' or not row['valid'] or row['action'].get('kind') != 'mcp':
                raise HTTPException(409, 'Diese MCP-Anfrage ist nicht mehr verfügbar.')
            action = Action.model_validate(row['action'])
            valid_entry(db, row)
            secret = envelope(value, row, action)
            old = db.execute('SELECT * FROM service_access WHERE id=%s FOR UPDATE', (action.connection_id,)).fetchone()
            previous = broker.config(old) if old else {}
            if old:
                if (old['revoked'] or old['revision'] != action.revision or not previous.get('vault_ref')
                        or previous['vault_ref']['entry_id'] != row['entry_id'] or old['origin'] != row['origin']):
                    raise HTTPException(409, 'Diese Verbindung wurde inzwischen geändert.')
            elif action.revision:
                raise HTTPException(409, 'Diese Verbindung wurde inzwischen entfernt.')
            rows = db.execute('SELECT * FROM service_access WHERE user_id=%s AND NOT revoked AND id!=%s',
                              (user['id'], action.connection_id)).fetchall()
            remote = [r for r in rows if broker.config(r).get('kind') == 'remote_mcp']
            if (len(rows) >= 50 or sum(bool(broker.config(r).get('enabled')) for r in remote) >= remote_mcp.LIMIT
                    or any(remote_mcp.alias(r['id']) == remote_mcp.alias(action.connection_id) for r in remote)):
                raise HTTPException(429, 'Maximal 16 aktive Remote-MCP-Verbindungen und 50 Dienstzugänge.')
            cfg = dict(kind='remote_mcp', id=str(action.connection_id), user_id=str(user['id']),
                       data_owner=str(remote_mcp.personal_owner(user)), revision=action.revision+1,
                       origin=row['origin'], enabled=True, allow_tools=True, allow_plaintext=False,
                       headers={}, url='', path=action.path,
                       **{key:previous.get(key,[]) for key in ('project_ids','code_ids','routine_ids')},
                       vault_ref=dict(scope=row['scope'], entry_id=row['entry_id'], version_id=str(row['version_id'])))
            saved = db.execute('''INSERT INTO service_access(id,user_id,data_owner,title,origin,config_cipher,revision)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET title=excluded.title,
                config_cipher=excluded.config_cipher,revision=excluded.revision RETURNING *''',
                (action.connection_id, user['id'], remote_mcp.personal_owner(user), action.title, row['origin'],
                 broker.service_cipher().encrypt(json.dumps(cfg).encode()).decode(), cfg['revision'])).fetchone()
            # Bind to the existing authentication session; never persist a reusable session secret here.
            with connection() as auth:
                session = auth.execute('SELECT token_hash FROM sessions WHERE user_id=%s AND csrf=%s AND expires>now()',
                                       (user['id'], user.get('csrf', ''))).fetchone()
            if not session:
                raise HTTPException(401, 'Die freigebende Anmeldung wurde beendet.')
            grant = dict(user_id=user['id'], revision=saved['revision'], session_hash=session['token_hash'],
                         deadline=time.monotonic()+LIFETIME,
                         expires=(datetime.now(timezone.utc)+timedelta(seconds=LIFETIME)).isoformat(),
                         url=secret['url'], token_secret=secret['token_secret'], nonce=str(uuid4()))
            db.execute("UPDATE vault_use_requests SET state='completed',started=now(),result=%s WHERE id=%s",
                       (Jsonb(dict(connection_id=str(saved['id']), credential_source='vault')), identity))
        # A crash between commit and RAM installation leaves an inactive reference, never a token copy.
        with _lock:
            prune()
            if len(_grants) >= 512 and str(saved['id']) not in _grants:
                raise HTTPException(429, 'Zu viele aktive Sitzungsfreigaben. Bitte später erneut versuchen.')
            previous = _grants.get(str(saved['id']))
            if previous and previous['revision'] > saved['revision']:
                raise HTTPException(409, 'Eine neuere Freigabe wurde bereits bestätigt.')
            discard(saved['id'])
            _grants[str(saved['id'])] = grant
            if _reaper is None:
                _reaper = threading.Thread(target=reap, name='lumen-vault-grant-expiry', daemon=True)
                _reaper.start()
        live(saved, cfg)
        return dict(state='completed', result=dict(connection_id=str(saved['id']), credential_source='vault'))
    finally:
        if isinstance(value, dict):
            value.clear()


def live(row, cfg):
    identity = str(row['id'])
    prune()
    with _lock:
        grant = _grants.get(identity)
    if not grant or grant['revision'] != row['revision'] or row['revoked'] or not cfg['enabled']:
        raise HTTPException(409, 'Die Vault-Sitzungsfreigabe ist beendet. Im Tresor erneut freigeben.')
    try:
        with connection() as auth:
            session = auth.execute('''SELECT s.user_id AS id,s.csrf,s.device_id,d.kind AS device_kind,d.capabilities
                FROM sessions s JOIN users u ON u.id=s.user_id LEFT JOIN devices d ON d.id=s.device_id
                WHERE s.token_hash=%s AND s.user_id=%s AND s.expires>clock_timestamp() AND u.active
                AND (s.device_id IS NULL OR NOT d.revoked)''', (grant['session_hash'], row['user_id'])).fetchone()
        if not session:
            raise HTTPException(409, 'Die freigebende Anmeldung wurde beendet.')
        if session.get('device_kind') == 'desktop':
            session['desktop_app'] = 'vault'
        with connection(row['user_id']) as db:
            vault.lock(db, session, 'vault_sync')
            actual = db.execute('SELECT * FROM service_access WHERE id=%s AND NOT revoked', (row['id'],)).fetchone()
            if not actual or actual['revision'] != grant['revision']:
                raise HTTPException(409, 'Die Verbindung wurde geändert oder widerrufen.')
            valid_entry(db, {**cfg['vault_ref'], 'version_id':UUID(cfg['vault_ref']['version_id']), 'origin':row['origin']})
        broker.origin(row['origin'])
    except HTTPException:
        discard(identity, grant["nonce"])
        raise
    with _lock:
        # Authority checks do IO; expiry or renewal can end this lease meanwhile.
        if _grants.get(identity) is not grant or grant['deadline'] <= time.monotonic():
            discard(identity, grant['nonce'])
            raise HTTPException(409, 'Die Vault-Sitzungsfreigabe ist beendet oder wurde ersetzt.')
    return grant


def expires(row, cfg):
    try:
        return live(row, cfg)['expires']
    except HTTPException:
        return None


def request_expiry(request, user):
    if request['state'] != 'completed':
        return None
    with connection(user['id']) as db:
        row = db.execute('SELECT * FROM service_access WHERE id=%s AND NOT revoked',
                         (request['action']['connection_id'],)).fetchone()
    if not row or row['revision'] != request['action']['revision']+1:
        return None
    return expires(row, broker.config(row))


@router.delete('/api/services/mcp/{identity}/grant')
def revoke(identity: UUID, user=Depends(current_user)):
    remote_mcp.device_access(user)
    with connection(user['id']) as db:
        row = owned(db, identity, user)
        cfg = broker.config(row)
        cfg['revision'] += 1
        db.execute('UPDATE service_access SET revision=%s,config_cipher=%s WHERE id=%s',
                   (cfg['revision'], broker.service_cipher().encrypt(json.dumps(cfg).encode()).decode(), identity))
    discard(identity, through_revision=row['revision'])
    return {'ok':True}


@router.post('/api/services/mcp/{identity}/renew')
def renew(identity: UUID, user=Depends(current_user)):
    remote_mcp.device_access(user)
    with connection(user['id']) as db:
        row = owned(db, identity, user)
        cfg = broker.config(row)
    return propose(user, uuid4(), cfg['vault_ref']['entry_id'], row['title'], cfg['path'],
                   'Die bestehende MCP-Verbindung für diese Anmeldung erneut freigeben.', identity)


def ticket(task, ref):
    value = dict(purpose='vault-mcp', user_id=str(task['actor_id']), task_id=str(task['id']),
                 generation=task['generation'], connection_id=ref['id'], revision=ref['revision'])
    return broker.service_cipher().encrypt(json.dumps(value).encode()).decode()


def authorized(identity, token):
    try:
        value = json.loads(broker.service_cipher().decrypt(token.encode(), ttl=LIFETIME))
        if (set(value) != {'purpose','user_id','task_id','generation','connection_id','revision'}
                or value['purpose'] != 'vault-mcp' or value['connection_id'] != str(identity)
                or type(value['revision']) is not int or type(value['generation']) is not int):
            raise ValueError()
        owner, task_id = UUID(value['user_id']), UUID(value['task_id'])
    except (ValueError, KeyError, TypeError, InvalidToken, UnicodeError, AttributeError):
        raise HTTPException(403, 'Ungültige Connector-Freigabe.') from None
    with connection(owner) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=%s', (task_id,)).fetchone()
        if not task or task['generation'] != value['generation']:
            raise HTTPException(409, 'Dieser Auftrag ist beendet oder wurde ersetzt.')
        user = remote_mcp.authority(db, task)
        row = db.execute('SELECT * FROM service_access WHERE id=%s AND user_id=%s', (identity, owner)).fetchone()
        if not row or row['revision'] != value['revision'] or row['data_owner'] != task['data_owner']:
            raise HTTPException(409, 'Diese Verbindung wurde geändert oder widerrufen.')
        cfg = broker.config(row)
        if (cfg.get('kind') != 'remote_mcp' or not cfg.get('vault_ref') or cfg['allow_tools'] is not True
                or not remote_mcp.context_allowed(cfg, user)):
            raise HTTPException(403, 'Keine Vault-MCP-Freigabe.')
    grant = live(row, cfg)
    from .vault_mcp_transport import task_keys, forget_tasks
    candidates = task_keys(grant['nonce'])
    if candidates:
        with connection(owner) as db:
            active = db.execute("""SELECT id,generation FROM tasks WHERE actor_id=%s AND state='running'
                AND lease_until>clock_timestamp() AND (id::text||':'||generation::text)=ANY(%s)""",
                (owner, list(candidates))).fetchall()
        forget_tasks(grant['nonce'], candidates-{str(t['id'])+':'+str(t['generation']) for t in active})
    from .remote_mcp_receipts import start
    ref = dict(id=str(identity), revision=row['revision'], origin=row['origin'])
    return {**grant, 'headers':{'Authorization':'Bearer '+grant['token_secret']},
            'secrets':[grant['token_secret'],grant['url']], 'grant_id':grant['nonce'],
            'task_key':str(task_id)+':'+str(value['generation']), 'allow_plaintext':False,
            'receipt':lambda payload: start(task, ref, payload)}


@router.api_route('/api/internal/vault-mcp/{identity}', methods=['HEAD','GET','POST','DELETE'])
async def proxy(identity: UUID, request: Request):
    header = request.headers.get('authorization','')
    if not header.startswith('Bearer ') or len(header)>8192:
        raise HTTPException(403, 'Connector-Freigabe erforderlich.')
    token = header[7:]
    credential = await run_in_threadpool(authorized, identity, token)
    if request.method == 'HEAD':
        return Response(status_code=204, headers={"X-Lumen-Grant-Expires": credential["expires"]})
    async def check():
        fresh = await run_in_threadpool(authorized, identity, token)
        if fresh['nonce'] != credential['nonce']:
            raise HTTPException(409, 'Die Sitzungsfreigabe wurde ersetzt.')
    credential['check'] = check
    from .vault_mcp_transport import relay
    return await relay(request, credential)


def connector_url(identity):
    # Compose has separate API/worker containers; the Kubernetes cohort shares loopback.
    base = os.getenv('LUMEN_VAULT_CONNECTOR_URL','http://127.0.0.1:8000').rstrip('/')
    parsed = urlsplit(base)
    if (parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment):
        raise RuntimeError('Ungültige interne Connector-Adresse.')
    return base+'/api/internal/vault-mcp/'+str(identity)


def grant_status(task, ref):
    import httpx
    try:
        response = httpx.head(connector_url(ref['id']), headers={'Authorization':'Bearer '+ticket(task,ref)},
                              timeout=3, trust_env=False, follow_redirects=False)
        return response.headers.get("X-Lumen-Grant-Expires") if response.status_code == 204 else None
    except httpx.HTTPError:
        return None


def ready(task, ref):
    return bool(grant_status(task, ref))


async def forward(request, task, ref, validate):
    """Host-side relay; only this task's existing native port is visible to OpenCode."""
    import httpx
    await run_in_threadpool(validate)
    raw = bytearray()
    try:
        async with asyncio.timeout(10):
            async for part in request.stream():
                raw.extend(part)
                if len(raw)>1048576:
                    raise HTTPException(413, 'MCP-Anfrage zu groß.')
    except TimeoutError:
        raise HTTPException(408, 'MCP-Anfrage nicht rechtzeitig empfangen.') from None
    headers = {k:v for k,v in request.headers.items() if k.lower() in (
        'content-type','accept','mcp-session-id','mcp-protocol-version','last-event-id')}
    headers['Authorization'] = 'Bearer '+ticket(task,ref)
    headers['Origin'] = os.getenv('LUMEN_ORIGIN','https://localhost:18443')
    client = httpx.AsyncClient(timeout=httpx.Timeout(125,connect=3), trust_env=False, follow_redirects=False)
    try:
        response = await client.send(client.build_request(request.method, connector_url(ref['id']),
                                                         headers=headers, content=bytes(raw)), stream=True)
    except httpx.HTTPError:
        await client.aclose()
        return Response('Die Vault-Verbindung ist nicht erreichbar.',status_code=502)
    async def stream():
        try:
            async for chunk in response.aiter_bytes():
                await run_in_threadpool(validate)
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()
    safe = {k:v for k,v in response.headers.items() if k.lower() in (
        'content-type','mcp-session-id','mcp-protocol-version')}
    async def close():
        await response.aclose()
        await client.aclose()
    return StreamingResponse(stream(),status_code=response.status_code,headers=safe,background=BackgroundTask(close))
