"""Revocable device pairing, separate from the short-lived access session."""
import json
import secrets
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .auth import current_user, limit, session_cookie
from .db import connection
from .engine import cipher
from .identity import digest, new_session

router = APIRouter(prefix='/api/auth/mobile')


class Registration(BaseModel):
    token: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')


class Renewal(Registration):
    device_id: UUID
    next_token: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')
    operation_id: UUID


def reject():
    raise HTTPException(401, 'Die Geräteverbindung wurde beendet. Bitte erneut anmelden.')


def lock_device(db, user_id, device_id):
    # Use the same user -> device order as pairing and permission changes.
    user = db.execute('SELECT active FROM users WHERE id=%s FOR UPDATE', (user_id,)).fetchone()
    device = db.execute("SELECT revoked,kind FROM devices WHERE id=%s AND user_id=%s FOR UPDATE", (device_id, user_id)).fetchone()
    if not user or not user['active'] or not device or device['revoked'] or device['kind'] != 'mobile':
        reject()


@router.put('/renewal')
def register(body: Registration, request: Request, user=Depends(current_user)):
    if user.get('device_kind') != 'mobile':
        raise HTTPException(403, 'Eine mobile Geräteverbindung wird benötigt.')
    with connection() as db:
        lock_device(db, user['id'], user['device_id'])
        session = db.execute('''SELECT token_hash FROM sessions WHERE token_hash=%s AND device_id=%s
            AND user_id=%s AND mobile_id IS NOT NULL AND expires>clock_timestamp() FOR UPDATE''',
            (digest(request.cookies['lumen_session']), user['device_id'], user['id'])).fetchone()
        if not session:
            reject()
        db.execute('''INSERT INTO mobile_renewals(device_id,user_id,session_hash,token_hash) VALUES(%s,%s,%s,%s)
            ON CONFLICT(device_id) DO UPDATE SET session_hash=excluded.session_hash,token_hash=excluded.token_hash,
            previous_hash=NULL,operation_id=NULL,reply_cipher=NULL,updated=clock_timestamp()''',
            (user['device_id'], user['id'], session['token_hash'], digest(body.token)))
    return {'ok': True}


@router.post('/renew')
def renew(body: Renewal, request: Request, response: Response):
    limit(request, 'mobile-renew:' + str(body.device_id))
    proof, following = digest(body.token), digest(body.next_token)
    if secrets.compare_digest(proof, following):
        raise HTTPException(422, 'Die neue Gerätebestätigung muss erneuert werden.')
    with connection() as db:
        owner = db.execute('''SELECT user_id FROM mobile_renewals WHERE device_id=%s
            AND (token_hash=%s OR previous_hash=%s)''', (body.device_id, proof, proof)).fetchone()
        if not owner:
            reject()
        lock_device(db, owner['user_id'], body.device_id)
        row = db.execute('''SELECT r.*,s.revoke_hash,s.mobile_id,s.csrf,s.expires FROM mobile_renewals r
            JOIN sessions s ON s.token_hash=r.session_hash AND s.device_id=r.device_id AND s.user_id=r.user_id
            WHERE r.device_id=%s AND s.mobile_id IS NOT NULL FOR UPDATE OF r,s''', (body.device_id,)).fetchone()
        if not row:
            reject()
        if row['previous_hash'] == proof:
            if row['operation_id'] != body.operation_id or row['token_hash'] != following:
                reject()
            # Lost acknowledgement: return the same access token, never rotate twice.
            if row['expires'] > datetime.now(timezone.utc):
                receipt = json.loads(cipher().decrypt(row['reply_cipher'].encode()))
                session_cookie(response, receipt['token'])
                return {'csrf': receipt['csrf']}
        elif row['token_hash'] != proof:
            reject()
        token, _ = new_session(db, row['user_id'])
        # A live embedded editor keeps its CSRF nonce while the access cookie rotates.
        csrf = row['csrf']
        current = digest(token)
        db.execute('UPDATE sessions SET mobile_id=NULL,revoke_hash=NULL WHERE token_hash=%s', (row['session_hash'],))
        db.execute('UPDATE sessions SET device_id=%s,mobile_id=%s,revoke_hash=%s,csrf=%s WHERE token_hash=%s',
                   (body.device_id, row['mobile_id'], row['revoke_hash'], csrf, current))
        receipt = cipher().encrypt(json.dumps({'token': token, 'csrf': csrf}).encode()).decode()
        db.execute('''UPDATE mobile_renewals SET session_hash=%s,token_hash=%s,previous_hash=%s,
            operation_id=%s,reply_cipher=%s,updated=clock_timestamp() WHERE device_id=%s''',
            (current, following, proof, body.operation_id, receipt, body.device_id))
        db.execute('''UPDATE mobile_push_tokens p SET session_hash=%s FROM devices d
            WHERE p.device_id=%s AND d.id=p.device_id AND p.session_hash=%s
            AND p.permissions_revision=d.permissions_revision''', (current, body.device_id, row['session_hash']))
        db.execute('DELETE FROM sessions WHERE token_hash=%s', (row['session_hash'],))
        session_cookie(response, token)
    return {'csrf': csrf}
