"""Optional generic APNs hints; fresh authenticated Vault requests remain the authority."""
import importlib.util
import logging
import os
import re
import stat
import time
import threading
from pathlib import Path

import httpx
import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .db import connection
from .engine import cipher
from .mobile_devices import lock as lock_mobile
from .vault_remote_unlock import actor, live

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
    proof, who = actor(db, request, mobile=True)
    lock_mobile(db, {'device_kind': 'mobile', 'device_id': who['device_id']}, 'notifications')
    return proof, who


def enabled(db, proof, who):
    return bool(db.execute(
        'SELECT 1 FROM mobile_push_tokens WHERE device_id=%s AND session_hash=%s AND permissions_revision=%s',
        (who['device_id'], proof, who['permissions_revision']),
    ).fetchone())


@router.get('')
def status(request: Request, user=Depends(current_user)):
    with connection(user['id']) as db:
        proof, who = principal(db, request)
        return {'available': config() is not None, 'enabled': enabled(db, proof, who)}


@router.put('')
def register(body: Registration, request: Request, user=Depends(current_user)):
    with connection(user['id']) as db:
        proof, who = principal(db, request)
        if config() is None:
            raise HTTPException(409, 'Push ist auf diesem Server noch nicht eingerichtet.')
        db.execute(
            """INSERT INTO mobile_push_tokens(device_id,user_id,session_hash,permissions_revision,token_cipher)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(device_id) DO UPDATE SET session_hash=excluded.session_hash,
            permissions_revision=excluded.permissions_revision,token_cipher=excluded.token_cipher,updated=clock_timestamp()""",
            (who['device_id'], user['id'], proof, who['permissions_revision'], cipher().encrypt(body.token.lower().encode()).decode()),
        )
    return {'available': True, 'enabled': True}


@router.delete('')
def unregister(request: Request, user=Depends(current_user)):
    with connection(user['id']) as db:
        _, who = principal(db, request)
        db.execute('DELETE FROM mobile_push_tokens WHERE device_id=%s', (who['device_id'],))
    return {'available': config() is not None, 'enabled': False}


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
                        db.execute('DELETE FROM mobile_push_tokens WHERE device_id=%s AND token_cipher=%s', (recipient['device_id'], recipient['token_cipher']))
                elif response.status_code != 200:
                    logging.getLogger('lumen.mobile').warning('apns.delivery.failed')
    except HTTPException:
        return
    except Exception:
        logging.getLogger('lumen.mobile').warning('apns.delivery.failed')
