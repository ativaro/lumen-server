import hashlib
import secrets
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import BoundedSemaphore
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from fastapi import HTTPException
from .db import connection

_password_slots = BoundedSemaphore(2)


@contextmanager
def _password_work():
    if not _password_slots.acquire(blocking=False):
        raise HTTPException(429, "Passwortverarbeitung ausgelastet. Bitte kurz erneut versuchen.",
                            headers={"Retry-After": "1"})
    try:
        yield
    finally:
        _password_slots.release()


class _BoundedPasswordHasher(PasswordHasher):
    # Recovery and DUMMY creation also use passwords.hash directly.
    def hash(self, *args, **kwargs):
        with _password_work():
            return super().hash(*args, **kwargs)

    def verify(self, *args, **kwargs):
        with _password_work():
            return super().verify(*args, **kwargs)


passwords = _BoundedPasswordHasher()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def verify(encoded, password):
    try:
        return passwords.verify(encoded, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def create_user(email, name, password, *, admin=False, db=None):
    if len(password) < 14 or len(password) > 512:
        raise ValueError("Bitte eine Passphrase mit mindestens 14 Zeichen verwenden.")
    if db is None:
        with connection() as current:
            return create_user(email, name, password, admin=admin, db=current)
    identity, workspace = uuid.uuid4(), uuid.uuid4()
    db.execute(
        "INSERT INTO users(id,email,name,password_hash,admin) VALUES (%s,%s,%s,%s,%s)",
        (identity, email.lower().strip(), name.strip(), passwords.hash(password), admin),
    )
    db.execute("INSERT INTO workspaces(id,title,owner_id) VALUES (%s,%s,%s)", (workspace, "Privat", identity))
    db.execute("INSERT INTO memberships VALUES (%s,%s,%s)", (workspace, identity, "manager"))
    return dict(id=identity, workspace_id=workspace, email=email, name=name, admin=admin)


def new_session(db, user_id):
    token, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO sessions(token_hash,user_id,csrf,expires) VALUES (%s,%s,%s,%s)",
        (digest(token), user_id, csrf, datetime.now(timezone.utc) + timedelta(days=7)),
    )
    return token, csrf
