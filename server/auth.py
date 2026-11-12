"""Session verification for routes still served here; the native API creates and revokes sessions."""
import secrets
from fastapi import Depends, HTTPException, Request
from .db import connection
from .identity import digest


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


def limit(request, email):
    # Same login_limits keys and budgets as the native lifecycle routes.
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
