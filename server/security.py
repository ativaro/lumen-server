import secrets
import time
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
import pyotp
from .auth import current_user, limit
from .db import connection
from .engine import cipher
from .identity import digest, passwords, verify

router = APIRouter(prefix="/api")


class Reauth(BaseModel):
    password: str = Field(min_length=1, max_length=512)


class Activate(Reauth):
    code: str = Field(min_length=6, max_length=6)


class Recovery(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    code: str = Field(min_length=16, max_length=80)
    password: str = Field(min_length=14, max_length=512)


def reauth(db, user, password):
    row = db.execute("SELECT * FROM users WHERE id=%s AND active FOR UPDATE", (user["id"],)).fetchone()
    if not row or not verify(row["password_hash"], password):
        raise HTTPException(403, "Passwort stimmt nicht.")
    return row


def verify_second(db, user, code):
    if not user.get("totp_cipher"):
        return True
    if len(code) == 6 and code.isdigit():
        totp = pyotp.TOTP(cipher().decrypt(user["totp_cipher"].encode()).decode())
        counter = int(time.time()) // 30
        for step in (-1, 0, 1):
            candidate = counter + step
            if candidate > user["totp_counter"] and secrets.compare_digest(totp.at(candidate * 30), code):
                updated = db.execute(
                    "UPDATE users SET totp_counter=%s WHERE id=%s AND totp_counter<%s RETURNING id",
                    (candidate, user["id"], candidate),
                ).fetchone()
                return bool(updated)
    row = db.execute(
        "DELETE FROM recovery_codes WHERE user_id=%s AND code_hash=%s RETURNING user_id",
        (user["id"], digest(code.strip().upper())),
    ).fetchone()
    return bool(row)


@router.get("/security")
def state(user=Depends(current_user)):
    with connection() as db:
        row = db.execute(
            "SELECT totp_cipher IS NOT NULL AS two_factor FROM users WHERE id=%s", (user["id"],)
        ).fetchone()
    return row


@router.post("/security/totp/start")
def begin(body: Reauth, request: Request, user=Depends(current_user)):
    limit(request, "security:" + str(user["id"]))
    secret = pyotp.random_base32()
    with connection() as db:
        row = reauth(db, user, body.password)
        if row["totp_cipher"]:
            raise HTTPException(409, "Zweiter Faktor ist bereits aktiv.")
        db.execute(
            "UPDATE users SET totp_pending=%s WHERE id=%s",
            (cipher().encrypt(secret.encode()).decode(), user["id"]),
        )
    return {
        "secret": secret,
        "uri": pyotp.TOTP(secret).provisioning_uri(name=user["email"], issuer_name="Lumen Server"),
    }


@router.post("/security/totp/activate")
def activate(body: Activate, request: Request, user=Depends(current_user)):
    limit(request, "security:" + str(user["id"]))
    with connection() as db:
        row = reauth(db, user, body.password)
        if not row["totp_pending"] or row["totp_cipher"]:
            raise HTTPException(409, "Einrichtung zuerst starten.")
        secret = cipher().decrypt(row["totp_pending"].encode()).decode()
        if not pyotp.TOTP(secret).verify(body.code, valid_window=1):
            raise HTTPException(400, "Der Code stimmt nicht.")
        db.execute(
            "UPDATE users SET totp_cipher=totp_pending,totp_pending=NULL,totp_counter=%s WHERE id=%s",
            (int(time.time()) // 30, user["id"]),
        )
        codes = [secrets.token_hex(12).upper() for _ in range(8)]
        for code in codes:
            db.execute("INSERT INTO recovery_codes VALUES (%s,%s)", (user["id"], digest(code)))
    return {"recovery_codes": codes}


@router.post("/auth/recover")
def recover(body: Recovery, request: Request):
    limit(request, "recover:" + body.email)
    with connection() as db:
        row = db.execute(
            "SELECT id FROM users WHERE email=%s AND active FOR UPDATE", (body.email.lower(),)
        ).fetchone()
        code = db.execute(
            "DELETE FROM recovery_codes WHERE user_id=%s AND code_hash=%s RETURNING user_id",
            (row["id"] if row else None, digest(body.code.strip().upper())),
        ).fetchone()
        if not code:
            raise HTTPException(403, "Wiederherstellung nicht möglich. Eingaben prüfen.")
        db.execute(
            "UPDATE users SET password_hash=%s,totp_cipher=NULL,totp_pending=NULL,totp_counter=-1 WHERE id=%s",
            (passwords.hash(body.password), row["id"]),
        )
        db.execute("DELETE FROM recovery_codes WHERE user_id=%s", (row["id"],))
        db.execute("DELETE FROM sessions WHERE user_id=%s", (row["id"],))
        db.execute("UPDATE devices SET revoked=true WHERE user_id=%s", (row["id"],))
    return {"ok": True}
