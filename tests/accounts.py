"""Test-only accounts and sessions in the stored format; the native API owns sign-in and setup."""
import secrets
import uuid

from argon2 import PasswordHasher
from database import DataOwner
from database import connection
from database import digest


def create_user(email, name, password, *, admin=False, db=None):
    if db is None:
        with connection() as current:
            return create_user(email, name, password, admin=admin, db=current)
    identity = uuid.uuid4()
    db.execute(
        "INSERT INTO users(id,email,name,password_hash,admin) VALUES (%s,%s,%s,%s,%s)",
        (identity, email.lower().strip(), name.strip(), PasswordHasher().hash(password), admin),
    )
    return dict(id=identity, data_owner=DataOwner(identity), email=email, name=name, admin=admin)


def new_session(db, user_id):
    token, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO sessions(token_hash,user_id,csrf,expires) VALUES (%s,%s,%s,now()+interval '7 days')",
        (digest(token), user_id, csrf),
    )
    return token, csrf


def principal(client):
    """The signed-in caller of a test client's session, with its device and Lumen-app binding."""
    from database import origin
    token = client.cookies.get('lumen_session') or ''
    with connection() as db:
        row = db.execute(
            """SELECT u.id,u.name,u.email,u.admin,s.csrf,s.device_id,d.kind AS device_kind,d.capabilities,
            (SELECT a.app FROM desktop_app_logins a WHERE a.session_hash=s.token_hash AND a.user_id=u.id
             AND a.device_id=s.device_id AND a.consumed AND a.origin=%s) AS desktop_app
            FROM sessions s JOIN users u ON u.id=s.user_id LEFT JOIN devices d ON d.id=s.device_id
            WHERE s.token_hash=%s AND s.expires>now() AND u.active AND (s.device_id IS NULL OR NOT d.revoked)""",
            (origin(), digest(token))).fetchone()
    if not row:
        from fastapi import HTTPException
        raise HTTPException(401, "Bitte anmelden.")
    if not row['device_id']:
        for key in ('device_id', 'device_kind', 'capabilities', 'desktop_app'):
            row.pop(key)
    elif row['desktop_app'] is None:
        row.pop('desktop_app')
    else:
        row['admin'] = False
    return row



def quiet_time(person, start=0, end=0, zone=None):
    """The one quiet time of this account (Lumen Notification), set as the person would; equal
    hours mean none. `person` is a user dict or a signed-in client."""
    from psycopg.types.json import Jsonb

    identity = person["id"] if isinstance(person, dict) else person.get("/api/me").json()["user"]["id"]
    value = dict(quiet_from=start, quiet_until=end) | (dict(timezone=zone) if zone else {})
    with connection() as db:
        db.execute("INSERT INTO notification_preferences(user_id,delivery) VALUES(%s,%s) ON CONFLICT(user_id) DO UPDATE "
                   "SET delivery=notification_preferences.delivery||excluded.delivery", (identity, Jsonb(value)))


def no_quiet(person):
    """No quiet time for this account: its routines, observations and notices run at any hour the
    test happens to run."""
    quiet_time(person)
