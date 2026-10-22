"""Short-lived personal Vault ciphertext relay; decryption and explicit approval stay on clients."""
import base64
import binascii
import hashlib
import json
import secrets
from uuid import UUID

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .auth import current_user
from .db import connection
from .desktop_app_session import origin
from .identity import digest

router = APIRouter(prefix='/api/vault/unlock-requests')
PUBLIC_FIELDS = ('id', 'user_id', 'version_id', 'public_key', 'nonce', 'created', 'expires', 'state', 'requester_label')


class UnlockRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: UUID
    version_id: UUID
    public_key: str = Field(min_length=1, max_length=1024)


class Approval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ciphertext: str = Field(min_length=512, max_length=512)


def decode(value):
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise HTTPException(422, 'Ungültiger verschlüsselter Austausch.') from None
    if base64.b64encode(raw).decode() != value:
        raise HTTPException(422, 'Ungültiger verschlüsselter Austausch.')
    return raw


def validate_key(value):
    raw = decode(value)
    try:
        key = serialization.load_der_public_key(raw)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise HTTPException(422, 'Ein RSA-OAEP-Schlüssel mit 3072 Bit wird benötigt.') from None
    if (not isinstance(key, rsa.RSAPublicKey) or key.key_size != 3072
            or key.public_numbers().e != 65537
            or key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != raw):
        raise HTTPException(422, 'Ein RSA-OAEP-Schlüssel mit 3072 Bit wird benötigt.')


def binding(row):
    return json.dumps(['lumen-vault-remote-v1', str(row['id']), str(row['user_id']),
                       str(row['version_id']), row['public_key'], row['nonce']], separators=(',', ':')).encode()


def public(row):
    result = {key: row[key] for key in PUBLIC_FIELDS}
    result['verification_code'] = f"{int.from_bytes(hashlib.sha256(binding(row)).digest()[:4], 'big') % 1000000:06d}"
    return result


def cleanup(db):
    db.execute("UPDATE vault_unlock_requests SET state='expired',ciphertext=NULL WHERE expires<=clock_timestamp() AND state IN ('pending','approved')")
    db.execute("DELETE FROM vault_unlock_requests WHERE expires<clock_timestamp()-interval '8 minutes'")


def lock(db, user):
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('vault:' + str(user['id']),))
    cleanup(db)


def session(db, proof):
    return db.execute('SELECT * FROM lumen_vault_unlock_session(%s,%s)', (proof, origin())).fetchone()


def actor(db, request, mobile=False):
    proof = digest(request.cookies.get('lumen_session', ''))
    principal = session(db, proof)
    if not principal or (mobile and principal['device_kind'] != 'mobile'):
        raise HTTPException(403, 'Eine aktuelle mobile Vault-Gerätefreigabe wird benötigt.' if mobile else 'Die Vault-Sitzung ist beendet.')
    return proof, principal


def live(db, row):
    if not row or not db.execute(
        'SELECT 1 FROM vault_versions WHERE id=%s AND current FOR SHARE', (row['version_id'],)
    ).fetchone():
        raise HTTPException(410, 'Die Entsperranfrage ist nicht mehr gültig.')
    requester = session(db, row['requester_session'])
    if (not requester or (requester['device_id'], requester['permissions_revision']) !=
            (row['requester_device'], row['requester_revision'])):
        raise HTTPException(410, 'Die anfragende Sitzung ist nicht mehr freigegeben.')
    if row['state'] == 'approved':
        approver = session(db, row['approver_session'])
        if (not approver or approver['device_kind'] != 'mobile'
                or (approver['device_id'], approver['permissions_revision']) !=
                (row['approver_device'], row['approver_revision'])):
            raise HTTPException(410, 'Die mobile Freigabe wurde inzwischen entzogen.')
    if not db.execute('SELECT %s::timestamptz>clock_timestamp() AS valid', (row['expires'],)).fetchone()['valid']:
        raise HTTPException(410, 'Die Entsperranfrage ist abgelaufen.')
    return row


def load(db, identity, proof=None):
    row = db.execute('SELECT * FROM vault_unlock_requests WHERE id=%s FOR UPDATE', (identity,)).fetchone()
    if not row or (proof is not None and row['requester_session'] != proof):
        raise HTTPException(404, 'Entsperranfrage nicht gefunden.')
    return live(db, row)


@router.post('')
def create(body: UnlockRequest, request: Request, background: BackgroundTasks, user=Depends(current_user)):
    validate_key(body.public_key)
    with connection(user['id']) as db:
        lock(db, user)
        proof, principal = actor(db, request)
        if principal['device_kind'] == 'mobile':
            raise HTTPException(403, 'Diese Anfrage wird im zu entsperrenden Browser erstellt.')
        head = db.execute('SELECT id FROM vault_versions WHERE current FOR SHARE').fetchone()
        if not head or head['id'] != body.version_id:
            raise HTTPException(409, 'Die aktuelle Tresorfassung hat sich geändert.')
        counts = db.execute(
            """SELECT count(*) AS recent,count(*) FILTER(WHERE state IN ('pending','approved')) AS pending
            FROM vault_unlock_requests WHERE created>clock_timestamp()-interval '10 minutes'"""
        ).fetchone()
        if counts['recent'] >= 10 or counts['pending'] >= 3:
            raise HTTPException(429, 'Zu viele Entsperranfragen. Bitte kurz warten.')
        row = db.execute(
            """INSERT INTO vault_unlock_requests(id,user_id,version_id,requester_session,requester_device,
            requester_revision,requester_label,public_key,nonce) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(id) DO NOTHING RETURNING *""",
            (body.id, user['id'], body.version_id, proof, principal['device_id'],
             principal['permissions_revision'], principal['label'], body.public_key, secrets.token_urlsafe(32)),
        ).fetchone()
        if not row:
            raise HTTPException(409, 'Diese Entsperrkennung wurde bereits verwendet.')
        result = public(row)
    from .mobile_push import notify

    background.add_task(notify, user['id'], body.id)
    return result


@router.get('')
def pending(request: Request, user=Depends(current_user)):
    with connection(user['id']) as db:
        lock(db, user)
        proof, _ = actor(db, request, mobile=True)
        rows = db.execute("SELECT * FROM vault_unlock_requests WHERE state='pending' AND requester_session<>%s ORDER BY created LIMIT 3 FOR UPDATE", (proof,)).fetchall()
        result = []
        for row in rows:
            try:
                live(db, row)
            except HTTPException:
                continue
            result.append(public(row))
        return result


@router.get('/{identity}')
def status(identity: UUID, request: Request, user=Depends(current_user)):
    with connection(user['id']) as db:
        lock(db, user)
        proof, _ = actor(db, request)
        return public(load(db, identity, proof))


@router.post('/{identity}/approve')
def approve(identity: UUID, body: Approval, request: Request, user=Depends(current_user)):
    ciphertext = decode(body.ciphertext)
    if len(ciphertext) != 384:
        raise HTTPException(422, 'Ungültiger verschlüsselter Austausch.')
    with connection(user['id']) as db:
        lock(db, user)
        proof, principal = actor(db, request, mobile=True)
        row = load(db, identity)
        if row['requester_session'] == proof or row['state'] != 'pending':
            raise HTTPException(409, 'Diese Entsperranfrage wurde bereits beantwortet.')
        actor(db, request, mobile=True)
        changed = db.execute("""UPDATE vault_unlock_requests SET state='approved',ciphertext=%s,
                   approver_session=%s,approver_device=%s,approver_revision=%s WHERE id=%s
                   AND expires>clock_timestamp() RETURNING id""",
                   (ciphertext, proof, principal['device_id'], principal['permissions_revision'], identity)).fetchone()
        if not changed:
            raise HTTPException(410, 'Die Entsperranfrage ist abgelaufen.')
    return {'ok': True}


@router.post('/{identity}/consume')
def consume(identity: UUID, request: Request, user=Depends(current_user)):
    with connection(user['id']) as db:
        lock(db, user)
        proof, _ = actor(db, request)
        row = load(db, identity, proof)
        if row['state'] != 'approved':
            raise HTTPException(409, 'Keine freigegebene Antwort vorhanden.')
        actor(db, request)
        changed = db.execute("UPDATE vault_unlock_requests SET state='consumed',ciphertext=NULL WHERE id=%s AND expires>clock_timestamp() RETURNING id", (identity,)).fetchone()
        if not changed:
            raise HTTPException(410, 'Die Entsperranfrage ist abgelaufen.')
        return {'ciphertext': base64.b64encode(bytes(row['ciphertext'])).decode()}


def finish(identity, request, user, state):
    with connection(user['id']) as db:
        lock(db, user)
        proof, principal = actor(db, request)
        row = load(db, identity)
        if row['requester_session'] != proof and (state != 'declined' or principal['device_kind'] != 'mobile'):
            raise HTTPException(404, 'Entsperranfrage nicht gefunden.')
        if row['state'] not in ('pending', 'approved'):
            raise HTTPException(409, 'Diese Entsperranfrage wurde bereits beantwortet.')
        db.execute('UPDATE vault_unlock_requests SET state=%s,ciphertext=NULL WHERE id=%s', (state, identity))
    return {'ok': True}


@router.post('/{identity}/decline')
def decline(identity: UUID, request: Request, user=Depends(current_user)):
    return finish(identity, request, user, 'declined')


@router.post('/{identity}/cancel')
def cancel(identity: UUID, request: Request, user=Depends(current_user)):
    return finish(identity, request, user, 'cancelled')
