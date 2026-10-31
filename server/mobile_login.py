"""Short-lived browser-approved login; QR possession alone cannot create a session."""
import secrets
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from .auth import current_user, limit, session_response, Login, login
from .db import connection
from .identity import digest

router = APIRouter(prefix="/api/auth/mobile")


@router.post('/password')
def password_login(body: Login, request: Request, response: Response):
    from .mobile_devices import bind
    result = login(body, request, response)
    try:
        with connection() as db:
            row = db.execute('SELECT user_id FROM sessions WHERE csrf=%s', (result['csrf'],)).fetchone()
            result['revoke_token'] = bind(db, row['user_id'], result['csrf'])
    except HTTPException:
        with connection() as db:
            db.execute('DELETE FROM sessions WHERE csrf=%s', (result['csrf'],))
        raise
    return result


class Claim(BaseModel):
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    verifier: str = Field(pattern=r"^[a-f0-9]{64}$")


class Revocation(BaseModel):
    token: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')


class MobilePairing(BaseModel):
    target_device_id: UUID | None = None


@router.post('/revocation')
def revocation(user=Depends(current_user)):
    if user.get('device_kind') != 'mobile':
        raise HTTPException(403, 'Eine mobile Geräteverbindung wird benötigt.')
    token = secrets.token_urlsafe(32)
    with connection() as db:
        db.execute('UPDATE sessions SET revoke_hash=%s WHERE user_id=%s AND csrf=%s AND device_id=%s', (digest(token),user['id'],user['csrf'],user['device_id']))
    return {'revoke_token':token}


@router.post('/revoke')
def revoke_receipt(body: Revocation, request: Request):
    limit(request, 'mobile-revoke')
    with connection() as db:
        row = db.execute('SELECT device_id,user_id FROM sessions WHERE revoke_hash=%s', (digest(body.token),)).fetchone()
        if row:
            db.execute('SELECT id FROM users WHERE id=%s FOR UPDATE', (row['user_id'],))
            db.execute('UPDATE devices SET revoked=true,permissions_revision=permissions_revision+1,disconnected_at=coalesce(disconnected_at,now()) WHERE id=%s', (row['device_id'],))
            db.execute('DELETE FROM sessions WHERE device_id=%s', (row['device_id'],))
    return {'ok':True}


@router.post('/enrol')
def enrol(user=Depends(current_user)):
    from .mobile_devices import bind
    with connection() as db:
        row = db.execute('SELECT device_id FROM sessions WHERE csrf=%s AND user_id=%s FOR UPDATE', (user['csrf'],user['id'])).fetchone()
        if not row or row['device_id']:
            raise HTTPException(409, 'Diese Anmeldung ist bereits einem Gerät zugeordnet.')
        return {'revoke_token':bind(db, user['id'], user['csrf'])}


@router.post("")
def create(request: Request, body: MobilePairing | None = None, user=Depends(current_user)):
    limit(request, "mobile:" + str(user["id"]))
    identity, token = uuid4(), secrets.token_urlsafe(32)
    with connection() as db:
        target = None
        if body and body.target_device_id:
            from .device_lifecycle import reconnect_target
            target = reconnect_target(db, body.target_device_id, user['id'], 'mobile')
            db.execute('DELETE FROM mobile_logins WHERE target_device_id=%s AND NOT consumed', (target['id'],))
        db.execute("DELETE FROM mobile_logins WHERE expires<now() OR parent_hash=%s",
                   (digest(request.cookies["lumen_session"]),))
        row = db.execute(
            """INSERT INTO mobile_logins(id,user_id,parent_hash,token_hash,check_code,expires,target_device_id,target_revision)
            VALUES(%s,%s,%s,%s,%s,now()+interval '2 minutes',%s,%s) RETURNING expires""",
            (identity, user["id"], digest(request.cookies["lumen_session"]), digest(token),
             f"{secrets.randbelow(1000000):06d}", target['id'] if target else None,
             target['permissions_revision'] if target else None),
        ).fetchone()
    return {"id": identity, "token": token, "expires": row["expires"]}


def pending(db, token_hash):
    db.execute('SELECT id FROM users WHERE id=(SELECT user_id FROM mobile_logins WHERE token_hash=%s) FOR UPDATE', (token_hash,))
    row = db.execute(
        """SELECT m.* FROM mobile_logins m JOIN sessions s ON s.token_hash=m.parent_hash
        JOIN users u ON u.id=m.user_id WHERE m.token_hash=%s AND m.expires>now()
        AND s.expires>now() AND u.active AND NOT m.consumed FOR UPDATE OF m,s,u""",
        (token_hash,),
    ).fetchone()
    if not row:
        raise HTTPException(410, "QR-Anmeldung abgelaufen. Bitte einen neuen Code erstellen.")
    return row


@router.post("/claim")
def claim(body: Claim, request: Request):
    limit(request, "mobile-claim")
    with connection() as db:
        row = pending(db, digest(body.token))
        verifier = digest(body.verifier)
        if row["verifier_hash"] and not secrets.compare_digest(row["verifier_hash"], verifier):
            raise HTTPException(409, "Dieser Code wurde bereits gescannt. Bitte einen neuen erstellen.")
        db.execute("UPDATE mobile_logins SET verifier_hash=%s WHERE id=%s", (verifier, row["id"]))
    return {"check_code": row["check_code"]}


@router.post("/exchange")
def exchange(body: Claim, response: Response):
    with connection() as db:
        row = pending(db, digest(body.token))
        if not row["verifier_hash"] or not secrets.compare_digest(row["verifier_hash"], digest(body.verifier)):
            raise HTTPException(403, "Ungültige Gerätebestätigung.")
        if not row["approved"]:
            response.status_code = 202
            return {"pending": True}
        result = session_response(db, row["user_id"], response)
        from .mobile_devices import bind
        result['revoke_token'] = bind(db, row['user_id'], result['csrf'], row['id'], row['target_device_id'], row['target_revision'])
        db.execute("UPDATE mobile_logins SET consumed=true WHERE id=%s", (row["id"],))
        return result


def owned(db, identity, request, user):
    row = db.execute(
        """SELECT * FROM mobile_logins WHERE id=%s AND user_id=%s AND parent_hash=%s
        AND expires>now() FOR UPDATE""",
        (identity, user["id"], digest(request.cookies["lumen_session"])),
    ).fetchone()
    if not row:
        raise HTTPException(410, "QR-Anmeldung abgelaufen. Bitte einen neuen Code erstellen.")
    return row


@router.get("/sessions")
def sessions(user=Depends(current_user)):
    with connection() as db:
        return db.execute("SELECT device_id AS id,created,expires FROM sessions WHERE user_id=%s AND mobile_id IS NOT NULL AND expires>now() ORDER BY expires DESC", (user["id"],)).fetchall()


@router.delete("/sessions/{identity}")
def revoke(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true,permissions_revision=permissions_revision+1,disconnected_at=coalesce(disconnected_at,now()) WHERE id=%s AND user_id=%s AND kind='mobile'", (identity, user['id']))
        db.execute("DELETE FROM sessions WHERE user_id=%s AND device_id=%s", (user['id'], identity))
        db.execute("DELETE FROM mobile_push_tokens WHERE user_id=%s AND device_id=%s", (user['id'], identity))
    return {'ok': True}


@router.get("/{identity}")
def status(identity: UUID, request: Request, user=Depends(current_user)):
    with connection() as db:
        row = owned(db, identity, request, user)
    return {"state": "connected" if row["consumed"] else "approved" if row["approved"] else "claimed" if row["verifier_hash"] else "waiting",
            "check_code": row["check_code"] if row["verifier_hash"] else None}


@router.post("/{identity}/approve")
def approve(identity: UUID, request: Request, user=Depends(current_user)):
    with connection() as db:
        row = owned(db, identity, request, user)
        if not row["verifier_hash"] or row["consumed"]:
            raise HTTPException(409, "Bitte zuerst mit dem iPhone scannen.")
        db.execute("UPDATE mobile_logins SET approved=true WHERE id=%s", (identity,))
    return {"ok": True}


@router.delete("/{identity}")
def cancel(identity: UUID, request: Request, user=Depends(current_user)):
    with connection() as db:
        db.execute('SELECT id FROM users WHERE id=%s FOR UPDATE', (user['id'],))
        row = db.execute("DELETE FROM mobile_logins WHERE id=%s AND user_id=%s AND parent_hash=%s RETURNING id",
                         (identity, user["id"], digest(request.cookies["lumen_session"]))).fetchone()
        if row:
            sessions = db.execute("DELETE FROM sessions WHERE mobile_id=%s AND user_id=%s RETURNING device_id", (identity, user['id'])).fetchall()
            for session in sessions:
                db.execute("UPDATE devices SET revoked=true,permissions_revision=permissions_revision+1,disconnected_at=coalesce(disconnected_at,now()) WHERE id=%s AND user_id=%s AND kind='mobile'", (session['device_id'], user['id']))
    return {"ok": True}
