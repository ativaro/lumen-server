"""Test-only accounts and sessions in the stored format; the native API owns sign-in and setup.

Live check scripts embed this file into the API container, so it imports only server modules.
"""
import secrets
import uuid

from argon2 import PasswordHasher
from server.data_ownership import DataOwner
from server.db import connection
from server.identity import digest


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
