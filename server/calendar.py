"""Private CalDAV accounts; immutable proposals require browser confirmation."""

import hashlib
import json
from datetime import date, datetime
from typing import Literal
from uuid import UUID
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, SecretStr, model_validator, field_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .content import personal_owner
from .db import connection
from .data_ownership import DataOwner
from .inbox import scoped, target
from .service_access import service_cipher
from . import calendar_dav as dav

router = APIRouter(prefix="/api/calendar")


class Account(BaseModel):
    id: UUID
    title: str = Field(min_length=1, max_length=100)
    target_id: UUID
    path: str = Field(min_length=1, max_length=2000)
    username: str = Field(min_length=1, max_length=300)
    password: SecretStr = Field(min_length=1, max_length=4000)
    store_credentials: Literal[True]

    @model_validator(mode="after")
    def valid(self):
        if ":" in self.username or any(
            c in self.username + self.password.get_secret_value() for c in "\r\n\0"
        ):
            raise ValueError("Invalid login")
        return self


def owned(db, identity, user):
    scoped(user, db)
    row = db.execute(
        "SELECT * FROM calendar_accounts WHERE id=%s AND user_id=%s AND NOT revoked FOR SHARE",
        (identity, user["id"]),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Kalenderkonto nicht gefunden.")
    return row


def public(row):
    return {
        k: row[k] for k in ("id", "title", "target_id", "path", "revision", "checked_at", "connection_error")
    } | {'provider':row.get('provider',''),'address':row.get('address','')}


def credentials(row):
    try:
        cfg = json.loads(service_cipher().decrypt(row["config_cipher"].encode()))
    except InvalidToken:
        raise HTTPException(
            423, "Der Dienstschlüssel fehlt. Bitte die vollständige Serversicherung wiederherstellen."
        ) from None
    if any(str(cfg[k]) != str(row[k]) for k in ("id", "user_id", "data_owner", "target_id", "path")):
        raise HTTPException(409, "Die Zuordnung dieses Kalenderkontos ist ungültig.")
    if row.get('provider') and (cfg.get('provider')!=row['provider'] or cfg.get('subject')!=row['oauth_subject']):
        raise HTTPException(409,'Die Kalender-Anbieteridentität stimmt nicht überein.')
    return cfg


@router.post("/accounts")
def create(body: Account, user=Depends(current_user)):
    scoped(user)
    owner = personal_owner(user)
    destination = target(body.target_id, "caldav")
    try:
        path = dav.safe_path(body.path, destination)
    except ValueError:
        raise HTTPException(400, "Ungültiger Kalenderpfad.") from None
    cfg = {
        **body.model_dump(mode="json", exclude={"password", "store_credentials"}),
        "path": path,
        "user_id": str(user["id"]),
        "data_owner": str(owner),
        "password": body.password.get_secret_value(),
    }
    with connection(user["id"]) as db:
        scoped(user, db)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("calendar:" + str(user["id"]),))
        if owner != DataOwner(UUID(str(user['id']))):
            raise HTTPException(403, "Kalenderkonten gehören in deinen privaten Bereich.")
        db.execute('SELECT lumen_lock_data_owner(%s,true)', (owner,))
        existing = db.execute("SELECT * FROM calendar_accounts WHERE id=%s", (body.id,)).fetchone()
        if existing:
            if existing["revoked"] or credentials(existing) != cfg:
                raise HTTPException(409, "Diese Konto-ID wurde bereits anders verwendet.")
            return public(existing)
        if (
            db.execute(
                "SELECT count(*) n FROM calendar_accounts WHERE user_id=%s AND NOT revoked", (user["id"],)
            ).fetchone()["n"]
            >= 10
        ):
            raise HTTPException(409, "Maximal zehn Kalenderkonten.")
        row = db.execute(
            "INSERT INTO calendar_accounts(id,user_id,data_owner,title,target_id,path,config_cipher) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                body.id,
                user["id"],
                owner,
                body.title,
                body.target_id,
                path,
                service_cipher().encrypt(json.dumps(cfg).encode()).decode(),
            ),
        ).fetchone()
        return public(row)


@router.get("/accounts")
def accounts(user=Depends(current_user)):
    with connection(user["id"]) as db:
        scoped(user, db)
        return [
            public(row)
            for row in db.execute(
                "SELECT * FROM calendar_accounts WHERE user_id=%s AND NOT revoked ORDER BY created",
                (user["id"],),
            ).fetchall()
        ]


@router.delete("/accounts/{identity}")
def revoke(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("calendar-account-edit:" + str(identity),),
        )
        owned(db, identity, user)
        db.execute("UPDATE calendar_accounts SET revoked=true,config_cipher='' WHERE id=%s", (identity,))
        db.execute('DELETE FROM calendar_oauth_tokens WHERE account_id=%s',(identity,))
        db.execute('UPDATE calendar_external_collections SET active=false WHERE account_id=%s',(identity,))
        db.execute(
            "UPDATE calendar_proposals SET state='declined' WHERE account_id=%s AND state='pending'",
            (identity,),
        )
    return {"ok": True}


def read(identity, user, operation, *args):
    with connection(user["id"]) as db:
        row = owned(db, identity, user)
        cfg = credentials(row)
    try:
        with connection() as limit:
            if not limit.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) ok",
                ("calendar-read:" + str(user["id"]),),
            ).fetchone()["ok"]:
                raise HTTPException(429, "Eine Kalenderanfrage läuft bereits.")
            if row.get('provider'):
                from . import calendar_provider_api as adapter
                destination=row
            else:
                adapter=dav
                destination=target(row['target_id'],'caldav')
            if operation not in ('collections','events','prepare'):
                raise ValueError('Unknown calendar operation')
            value=getattr(adapter,operation)(destination,cfg,*args)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            502, "Der Kalender konnte nicht gelesen werden. Prüfe Anmeldedaten, TLS und Erreichbarkeit."
        ) from None
    with connection(user["id"]) as db:
        current=owned(db,identity,user)
        if current['revision']!=row['revision']:
            raise HTTPException(409,'Kalenderkonto inzwischen geändert. Erneut laden.')
        if not row.get('provider'):
            target(row['target_id'],'caldav')
    return value


@router.get("/accounts/{identity}/calendars")
def calendars(identity: UUID, user=Depends(current_user)):
    return read(identity,user,"collections")


@router.get("/accounts/{identity}/events")
def events(
    identity: UUID, start: date, end: date, calendar: str = Query(max_length=2000), user=Depends(current_user)
):
    if not 0 < (end - start).days <= 90:
        raise HTTPException(400, "Bitte einen Zeitraum von höchstens 90 Tagen wählen.")
    return read(identity,user,"events",calendar,start,end)


class Proposal(BaseModel):
    id: UUID
    account_id: UUID
    source_id:UUID|None=None
    calendar: str = Field(min_length=1, max_length=2000)
    path: str = Field(default="", max_length=2000)
    etag: str = Field(default="", max_length=500)
    title: str = Field(min_length=1, max_length=500)
    start: datetime | date
    end: datetime | date
    description: str = Field(default="", max_length=12000)
    location: str = Field(default="", max_length=500)

    @field_validator("start", "end", mode="before")
    @classmethod
    def parse_date(cls, value):
        if isinstance(value, str) and len(value) == 10:
            return date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def valid(self):
        if type(self.start) is not type(self.end):
            raise ValueError("Invalid event dates")
        if isinstance(self.start, datetime) and (self.start.tzinfo is None or self.end.tzinfo is None):
            raise ValueError("Timezone required")
        if self.end <= self.start:
            raise ValueError("Invalid event dates")
        if self.path and (
            not (self.etag.startswith('"') or self.etag.startswith('W/"'))
            or not self.etag.endswith('"')
            or any(ord(c) < 32 or ord(c) == 127 for c in self.etag)
        ):
            raise ValueError("Strong revision required")
        if any("\0" in v for v in (self.title, self.description, self.location)):
            raise ValueError("Invalid text")
        return self


def public_proposal(row):
    return {
        **{
            k: row[k]
            for k in ("id", "account_id", "native_calendar_id", "state", "created", "expires", "detail")
        },
        **{k: row["payload"][k] for k in ("before", "after")},
    } | {'source_id':row['payload'].get('source_id') or row['payload']['after'].get('source_id')}


@router.post("/proposals")
def propose(body: Proposal, user=Depends(current_user)):
    digest = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    with connection(user["id"]) as db:
        account = owned(db, body.account_id, user)
        if body.source_id:
            from .inbox_messages import reference
            reference(db,body.source_id,user)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("calendar:" + str(user["id"]),))
        old = db.execute("SELECT * FROM calendar_proposals WHERE id=%s", (body.id,)).fetchone()
        if old:
            if old["request_hash"] != digest:
                raise HTTPException(409, "Diese Vorschlags-ID wurde bereits anders verwendet.")
            return public_proposal(old)
        if (
            db.execute(
                "SELECT count(*) n FROM calendar_proposals WHERE user_id=%s AND created>now()-interval '1 day'",
                (user["id"],),
            ).fetchone()["n"]
            >= 100
        ):
            raise HTTPException(429, "Maximal 100 Terminvorschläge pro Tag.")
        payload = read(body.account_id,user,"prepare",body.model_dump())
        if body.source_id:
            payload['source_id']=str(body.source_id)
        row = db.execute(
            "INSERT INTO calendar_proposals(id,user_id,data_owner,account_id,request_hash,payload) VALUES(%s,%s,%s,%s,%s,%s) RETURNING *",
            (body.id, user["id"], account["data_owner"], body.account_id, digest, Jsonb(payload)),
        ).fetchone()
        return public_proposal(row)


@router.get("/proposals")
def proposals(user=Depends(current_user)):
    with connection(user["id"]) as db:
        scoped(user, db)
        db.execute(
            "UPDATE calendar_proposals SET state='uncertain' WHERE user_id=%s AND state='sending' AND started<now()-interval '2 minutes'",
            (user["id"],),
        )
        return [
            public_proposal(row)
            for row in db.execute(
                "SELECT * FROM calendar_proposals WHERE user_id=%s ORDER BY created DESC LIMIT 100",
                (user["id"],),
            ).fetchall()
        ]


@router.post("/proposals/{identity}/decline")
def decline(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        scoped(user, db)
        if not db.execute(
            "UPDATE calendar_proposals SET state='declined' WHERE id=%s AND user_id=%s AND state='pending' RETURNING id",
            (identity, user["id"]),
        ).fetchone():
            raise HTTPException(409, "Dieser Vorschlag ist nicht mehr offen.")
    return {"ok": True}


@router.post("/proposals/{identity}/approve")
def approve(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        scoped(user, db)
        item = db.execute(
            "SELECT * FROM calendar_proposals WHERE id=%s AND user_id=%s AND state='pending' AND expires>now() FOR UPDATE",
            (identity, user["id"]),
        ).fetchone()
        if not item:
            raise HTTPException(409, "Dieser Vorschlag ist nicht mehr offen.")
        if user.get("task_id"):
            raise HTTPException(403, "Terminänderung persönlich in Inbox bestätigen.")
        if item['payload'].get('source_id'):
            from .inbox_messages import reference
            reference(db,UUID(item['payload']['source_id']),user)
        if item["native_calendar_id"]:
            from .calendar_shared import EventBody, save_event

            save_event(
                db,
                item["native_calendar_id"],
                EventBody(id=item["payload"].get("target_id",identity),revision=item["payload"].get("expected_revision",1), **item["payload"]["after"]),
                user,
                bool(item["payload"].get("target_id")),
            )
            db.execute("UPDATE calendar_proposals SET state='accepted' WHERE id=%s", (identity,))
            return {"id": identity, "state": "accepted"}
        row = owned(db, item["account_id"], user)
        cfg = credentials(row)
        if not row.get("provider"):
            target(row["target_id"], "caldav")
        db.execute("UPDATE calendar_proposals SET state='sending',started=now() WHERE id=%s", (identity,))
    state = "uncertain"
    try:
        with connection(user["id"]) as db:
            current=owned(db,item['account_id'],user)
            payload=item['payload']
            if current['revision']!=row['revision']:
                status=412
            elif row.get('provider'):
                from .calendar_provider_api import apply
                status=apply(row,cfg,payload)
            else:
                destination=target(row['target_id'],'caldav')
                headers={'Content-Type':'text/calendar; charset=utf-8'}
                headers.update({'If-Match':payload['etag']} if payload['etag'] else {'If-None-Match':'*'})
                status,_,_=dav.request(destination,cfg,'PUT',payload['path'],payload['ics'].encode(),headers)
        state = "accepted" if status in (200, 201, 204) else "conflict" if status in (403,404,409,412) else "uncertain"
    except HTTPException as error:
        if error.status_code in (403,404,409,412):
            state='conflict'
    except Exception:
        pass  # A timeout may follow a successful write. Never replay automatically or echo remote content.
    with connection(user["id"]) as db:
        db.execute("UPDATE calendar_proposals SET state=%s WHERE id=%s", (state, identity))
    return {"id": identity, "state": state}
