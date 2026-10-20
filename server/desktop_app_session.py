"""Paired-device proof exchange and scoped Notes access; no job or other app access."""
import hashlib
import os
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from .db import connection
from .devices import device_user
from .identity import digest, new_session

bridge = APIRouter(prefix='/bridge/apps')
router = APIRouter(prefix='/api/auth/desktop')


class Ticket(BaseModel):
    model_config = ConfigDict(extra='forbid')
    challenge: str = Field(pattern=r'^[a-f0-9]{64}$')


class Exchange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ticket: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')
    verifier: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')
    user_id: UUID
    device_id: UUID


def origin():
    return os.environ.get('LUMEN_ORIGIN', 'https://localhost:18443')


def live_device(db, user_id, device_id):
    row = db.execute(
        """SELECT d.permissions_revision FROM devices d JOIN users u ON u.id=d.user_id
        WHERE d.id=%s AND d.user_id=%s AND d.kind='desktop' AND NOT d.revoked
        AND u.active AND 'notes'=ANY(d.capabilities) FOR UPDATE OF d FOR SHARE OF u""",
        (device_id, user_id),
    ).fetchone()
    if not row:
        raise HTTPException(403, 'Die Notes-Gerätefreigabe ist nicht verfügbar.')
    return row['permissions_revision']


@bridge.post('/session-ticket')
def issue(body: Ticket, response: Response, user=Depends(device_user)):
    token = secrets.token_urlsafe(32)
    with connection() as db:
        revision = live_device(db, user['id'], user['device_id'])
        db.execute('DELETE FROM desktop_app_logins WHERE device_id=%s AND expires<now() AND session_hash IS NULL', (user['device_id'],))
        db.execute('DELETE FROM desktop_app_logins WHERE device_id=%s AND NOT consumed', (user['device_id'],))
        row = db.execute(
            """INSERT INTO desktop_app_logins(token_hash,user_id,device_id,challenge,origin,permissions_revision)
            VALUES(%s,%s,%s,%s,%s,%s) RETURNING expires""",
            (digest(token), user['id'], user['device_id'], body.challenge, origin(), revision),
        ).fetchone()
    response.headers['Cache-Control'] = 'no-store'
    return {'ticket': token, 'expires': row['expires']}


@router.post('/exchange')
def exchange(body: Exchange, request: Request, response: Response):
    if request.headers.get('Origin') != origin():
        raise HTTPException(403, 'Ungültiger Ursprung.')
    if request.cookies.get('lumen_session'):
        raise HTTPException(409, 'Eine getrennte Lumen-App-Sitzung wird benötigt.')
    with connection() as db:
        revision = live_device(db, body.user_id, body.device_id)
        row = db.execute(
            'SELECT * FROM desktop_app_logins WHERE token_hash=%s AND expires>now() AND NOT consumed FOR UPDATE',
            (digest(body.ticket),),
        ).fetchone()
        if not row:
            raise HTTPException(410, 'Die App-Anmeldung ist abgelaufen oder bereits verwendet.')
        if (row['user_id'], row['device_id'], row['origin'], row['permissions_revision']) != (
            body.user_id, body.device_id, origin(), revision
        ) or not secrets.compare_digest(row['challenge'], hashlib.sha256(body.verifier.encode()).hexdigest()):
            raise HTTPException(403, 'Die App-Anmeldung gehört nicht zu dieser Geräteverbindung.')
        # A renewal replaces this device's app cookie, never a normal browser login.
        db.execute(
            'DELETE FROM sessions WHERE token_hash IN (SELECT session_hash FROM desktop_app_logins WHERE device_id=%s)',
            (body.device_id,),
        )
        token, csrf = new_session(db, body.user_id)
        session = db.execute(
            "UPDATE sessions SET device_id=%s,expires=now()+interval '15 minutes' WHERE token_hash=%s RETURNING expires",
            (body.device_id, digest(token)),
        ).fetchone()
        db.execute('UPDATE desktop_app_logins SET consumed=true,session_hash=%s WHERE token_hash=%s',
                   (digest(token), digest(body.ticket)))
    response.set_cookie('lumen_session', token, httponly=True, samesite='strict',
                        secure=os.getenv('LUMEN_COOKIE_SECURE', 'true') == 'true', max_age=900, path='/')
    response.headers['Cache-Control'] = 'no-store'
    return {'csrf': csrf, 'user_id': body.user_id, 'device_id': body.device_id,
            'app': 'notes', 'access': 'read_write', 'expires': session['expires']}


def authorize(request, user):
    with connection() as db:
        row = db.execute(
            """SELECT 1 FROM desktop_app_logins a JOIN devices d ON d.id=a.device_id
            JOIN sessions s ON s.token_hash=a.session_hash JOIN users u ON u.id=a.user_id
            WHERE a.session_hash=%s AND a.user_id=%s AND a.device_id=%s AND a.consumed
            AND a.origin=%s AND a.permissions_revision=d.permissions_revision
            AND d.user_id=a.user_id AND d.kind='desktop' AND NOT d.revoked AND u.active
            AND 'notes'=ANY(d.capabilities) AND s.user_id=a.user_id AND s.device_id=d.id AND s.expires>now()""",
            (digest(request.cookies.get('lumen_session', '')), user['id'], user['device_id'], origin()),
        ).fetchone()
    if not row:
        raise HTTPException(403, 'Die App-Sitzung ist nicht mehr freigegeben.')
    user['capabilities'] = ['notes']
    path = getattr(request.scope.get('route'), 'path', '')
    if (request.method, path) == ('POST', '/api/auth/logout'):
        return
    if path == '/api/documents' and request.method == 'POST':
        return  # The document's actual area is checked and locked by the writer.
    if path == '/api/note-collections' and request.method in ('POST', 'PATCH', 'DELETE'):
        return
    if request.method == 'POST' and path in ('/api/note-drafts/tags', '/api/note-drafts/template', '/api/notes/daily'):
        return
    if request.method == 'GET':
        if path in ('/api/me', '/api/note-collections', '/api/note-templates'):
            return
        if path == '/api/documents' and request.query_params.get('kind', 'note') == 'note':
            return
    if (path == '/api/documents/{identity}' and request.method in ('GET', 'PATCH', 'DELETE')) or (
        path == '/api/documents/{identity}/export' and request.method == 'GET'
    ):
        try:
            identity = UUID(request.path_params['identity'])
        except (ValueError, KeyError):
            raise HTTPException(404, 'Notiz nicht gefunden.') from None
        with connection(user['id']) as db:
            note = db.execute("SELECT 1 FROM documents WHERE id=%s AND kind='note' AND NOT deleted", (identity,)).fetchone()
        if note:
            return
        raise HTTPException(404, 'Notiz nicht gefunden.')
    raise HTTPException(403, 'Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.')


def lock(db, user, area):
    from psycopg.errors import InsufficientPrivilege
    try:
        db.execute('SELECT lumen_lock_desktop_session(%s,%s,%s,%s)',
                   (user['device_id'], user['csrf'], origin(), area))
    except InsufficientPrivilege:
        raise HTTPException(403, 'Die App-Sitzung oder Gerätefreigabe wurde entzogen.') from None
