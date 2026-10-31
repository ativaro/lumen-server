import os
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from psycopg.errors import UniqueViolation
from .db import connection
from .identity import create_user, digest, new_session, passwords, verify
from .data_ownership import DataOwner

router = APIRouter(prefix="/api")
DUMMY = passwords.hash("a non-user password for timing protection")


class Login(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password: str = Field(min_length=1, max_length=512)
    code: str = Field(default="", max_length=80)


class Register(Login):
    name: str = Field(min_length=1, max_length=80)
    token: str = Field(min_length=1, max_length=256)


def current_user(request: Request):
    token = request.cookies.get("lumen_session", "")
    with connection() as db:
        row = db.execute(
            """SELECT u.id,u.name,u.email,u.admin,s.csrf,s.device_id,d.kind AS device_kind,d.capabilities FROM sessions s
            JOIN users u ON u.id=s.user_id LEFT JOIN devices d ON d.id=s.device_id
            WHERE s.token_hash=%s AND s.expires>now() AND u.active
            AND (s.device_id IS NULL OR NOT d.revoked)""",
            (digest(token),),
        ).fetchone()
    if not row:
        raise HTTPException(401, "Bitte anmelden.")
    if request.method not in ("GET", "HEAD", "OPTIONS") and not secrets.compare_digest(
        request.headers.get("X-Lumen-CSRF", ""), row["csrf"]
    ):
        raise HTTPException(403, "Ungültige Sitzungsbestätigung. Bitte neu laden.")
    if row['device_id']:
        if row['device_kind'] == 'desktop':
            from .desktop_app_session import authorize
        else:
            from .mobile_devices import authorize
        row['admin'] = False
        authorize(request, row)
    else:
        for key in ('device_id', 'device_kind', 'capabilities'):
            row.pop(key)
    return row


def admin_user(user=Depends(current_user)):
    if not user["admin"]:
        raise HTTPException(403, "Nur für die Serververwaltung.")
    return user


def session_response(db, user_id, response):
    token, csrf = new_session(db, user_id)
    session_cookie(response, token)
    return {"csrf": csrf}


def session_cookie(response, token):
    response.set_cookie(
        "lumen_session",
        token,
        httponly=True,
        samesite="strict",
        secure=os.getenv("LUMEN_COOKIE_SECURE", "true") == "true",
        max_age=604800,
        path="/",
    )


def limit(request, email):
    ip = request.client.host if request.client else "unknown"
    attempts = []
    with connection() as db:
        db.execute("DELETE FROM login_limits WHERE until<now()-interval '1 day'")
        for value, budget in (("ip:" + ip, 100), ("account:" + ip + ":" + email.lower(), 10)):
            row = db.execute(
                """INSERT INTO login_limits VALUES (%s,1,now()+interval '10 minutes')
                ON CONFLICT(key) DO UPDATE SET attempts=CASE WHEN login_limits.until<now() THEN 1 ELSE login_limits.attempts+1 END,
                until=CASE WHEN login_limits.until<now() THEN now()+interval '10 minutes' ELSE login_limits.until END RETURNING attempts""",
                (digest(value),),
            ).fetchone()
            attempts.append(row["attempts"] > budget)
    if any(attempts):
        raise HTTPException(429, "Zu viele Versuche. Bitte in zehn Minuten erneut versuchen.")


@router.get("/status")
def status():
    with connection() as db:
        ready = db.execute("SELECT EXISTS(SELECT FROM users WHERE admin) AS ready").fetchone()["ready"]
    return {"ready": ready, "version": "0.1.0", "service": "Lumen Server"}


@router.post("/auth/setup")
def setup(body: Register, request: Request, response: Response):
    limit(request, "setup")
    expected = os.environ.get("LUMEN_SETUP_TOKEN", "")
    if not expected or not secrets.compare_digest(body.token, expected):
        raise HTTPException(403, "Der Einrichtungscode stimmt nicht.")
    try:
        with connection() as db:
            db.execute("SELECT pg_advisory_xact_lock(86249002)")
            if db.execute("SELECT 1 FROM users WHERE admin").fetchone():
                raise HTTPException(409, "Die Einrichtung ist bereits abgeschlossen.")
            user = create_user(body.email, body.name, body.password, admin=True, db=db)
            if os.getenv("LUMEN_GUIDED_SETUP") == "1":
                db.execute("INSERT INTO installation_setup(user_id) VALUES(%s)", (user["id"],))
            return session_response(db, user["id"], response)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response):
    limit(request, body.email)
    with connection() as db:
        user = db.execute("SELECT * FROM users WHERE email=%s", (body.email.lower(),)).fetchone()
        valid = verify(user["password_hash"] if user else DUMMY, body.password)
        if not valid or not user or not user["active"]:
            raise HTTPException(401, "Anmeldung fehlgeschlagen.")
        from .security import verify_second

        if not verify_second(db, user, body.code):
            raise HTTPException(401, "Zweiten Faktor oder Wiederherstellungscode prüfen.")
        return session_response(db, user["id"], response)


@router.post("/auth/logout")
def logout(request: Request, response: Response, user=Depends(current_user)):
    with connection() as db:
        if user.get('device_kind') == 'mobile':
            db.execute('UPDATE devices SET revoked=true,disconnected_at=coalesce(disconnected_at,now()) WHERE id=%s AND user_id=%s', (user['device_id'], user['id']))
        db.execute(
            "DELETE FROM sessions WHERE token_hash=%s", (digest(request.cookies.get("lumen_session", "")),)
        )
    response.delete_cookie("lumen_session", path="/")
    return {"ok": True}


@router.get("/me")
def me(user=Depends(current_user)):
    with connection(user["id"]) as db:
        role = db.execute("SELECT lumen_data_role(%s) AS role", (DataOwner(UUID(str(user['id']))),)).fetchone()['role']
        pending = db.execute("SELECT 1 FROM installation_setup WHERE user_id=%s AND NOT completed", (user["id"],)).fetchone() if user.get("admin", False) else None
    return {"user": {k:v for k,v in user.items() if k != 'data_owner'}, "can_create": role in ("manager", "editor"), "installation_pending": bool(pending)}


@router.get("/people")
def people(user=Depends(admin_user)):
    with connection() as db:
        return db.execute(
            "SELECT id,name,email,admin,active,created FROM users ORDER BY created LIMIT 200"
        ).fetchall()


@router.post("/people/invitations")
def invite(user=Depends(admin_user)):
    token = secrets.token_urlsafe(32)
    with connection() as db:
        db.execute(
            "INSERT INTO invitations VALUES (%s,%s,%s,false)",
            (digest(token), user["id"], datetime.now(timezone.utc) + timedelta(days=2)),
        )
    return {"token": token, "expires_hours": 48}


@router.post("/auth/accept")
def accept(body: Register, request: Request, response: Response):
    limit(request, "invite")
    try:
        with connection() as db:
            row = db.execute(
                "SELECT i.* FROM invitations i JOIN users u ON u.id=i.created_by WHERE i.token_hash=%s AND NOT i.used AND i.expires>now() AND u.active AND u.admin FOR UPDATE OF i",
                (digest(body.token),),
            ).fetchone()
            if not row:
                raise HTTPException(400, "Einladung ungültig oder abgelaufen.")
            user = create_user(body.email, body.name, body.password, db=db)
            db.execute("UPDATE invitations SET used=true WHERE token_hash=%s", (digest(body.token),))
            return session_response(db, user["id"], response)
    except (ValueError, UniqueViolation):
        raise HTTPException(
            400, "Konto konnte nicht angelegt werden. Passphrase und E-Mail prüfen."
        ) from None


@router.post("/people/{person}/disable")
def disable(person: UUID, user=Depends(admin_user)):
    if person == user["id"]:
        raise HTTPException(400, "Das eigene Verwaltungskonto kann hier nicht gesperrt werden.")
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249002)")
        if not db.execute("SELECT 1 FROM users WHERE id=%s AND admin AND active", (user["id"],)).fetchone():
            raise HTTPException(403, "Verwaltungszugriff inzwischen entzogen.")
        db.execute("UPDATE users SET active=false WHERE id=%s", (person,))
        db.execute("DELETE FROM sessions WHERE user_id=%s", (person,))
    return {"ok": True}


@router.get("/health")
def health(user=Depends(current_user)):
    with connection() as db:
        row = db.execute(
            "SELECT seen>now()-interval '30 seconds' AS healthy FROM service_health WHERE name='worker'"
        ).fetchone()
    return {"worker": bool(row and row["healthy"])}
