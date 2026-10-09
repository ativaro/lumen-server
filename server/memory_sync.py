"""Opt-in, private-account memory replication; synchronization grants no AI consent."""

import hashlib
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb

from .content import event
from .db import connection
from .devices import device_user, require

router = APIRouter(prefix="/bridge/memories")
FIELDS = "id,title,body,revision,deleted,confirmed,memory_meta,updated"


class Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["fact", "preference", "decision", "solution"] = "fact"
    scope: Literal["global"] = "global"
    source: str = Field(default="", max_length=2000)
    evidence: str = Field(default="", max_length=500)
    automatic: bool = False
    correction: bool = False
    verification: Literal["", "user"] = ""


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    revision: int = Field(ge=0)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=16000)
    deleted: bool = False
    metadata: Metadata = Field(default_factory=Metadata)


def current(db, user, identity):
    return db.execute(
        "SELECT " + FIELDS + " FROM documents WHERE id=%s AND workspace_id=%s AND kind='memory'",
        (identity, user["workspace_id"]),
    ).fetchone()


@router.get("")
def listing(after: int = Query(0, ge=0), user=Depends(device_user)):
    require(user, "memory_sync")
    with connection(user["id"]) as db:
        db.execute(
            "SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(user["workspace_id"]),)
        )
        latest = db.execute(
            "SELECT coalesce(max(id),0) n FROM events WHERE workspace_id=%s AND payload->>'kind'='memory'",
            (user["workspace_id"],),
        ).fetchone()["n"]
        if after > latest:
            raise HTTPException(
                409, "Der Serverstand liegt vor dem Abgleich-Cursor. Vollständigen Abgleich prüfen."
            )
        rows = db.execute(
            """SELECT d.id,d.title,d.body,d.revision,d.deleted,d.confirmed,d.memory_meta,d.updated,e.cursor
          FROM (SELECT (payload->>'id')::uuid id,max(id) cursor FROM events
           WHERE workspace_id=%s AND payload->>'kind'='memory' AND id>%s GROUP BY payload->>'id') e
          JOIN documents d ON d.id=e.id AND d.workspace_id=%s AND d.kind='memory'
          ORDER BY e.cursor LIMIT 101""",
            (user["workspace_id"], after, user["workspace_id"]),
        ).fetchall()
    return dict(
        protocol=1,
        user_id=str(user["id"]),
        workspace_id=str(user["workspace_id"]),
        items=rows[:100],
        cursor=rows[99]["cursor"] if len(rows) > 100 else latest,
        more=len(rows) > 100,
    )


@router.get("/{identity}")
def read(identity: UUID, user=Depends(device_user)):
    require(user, "memory_sync")
    with connection(user["id"]) as db:
        row = current(db, user, identity)
    if not row:
        raise HTTPException(404, "Erinnerung nicht gefunden.")
    return row


@router.post("/{identity}")
def change(identity: UUID, body: Change, user=Depends(device_user)):
    require(user, "memory_sync")
    checksum = hashlib.sha256((str(identity) + body.model_dump_json()).encode()).hexdigest()
    with connection(user["id"]) as db:
        # serialize <=5000 personal entries; finer locks only if measured contention warrants them.
        # Match existing row -> event ordering, not the workspace event lock itself.
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("memory-sync:" + str(user["workspace_id"]),),
        )
        claimed = db.execute(
            "INSERT INTO memory_operations(user_id,operation_id,document_id,request_hash) "
            "VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING operation_id",
            (user["id"], body.operation_id, identity, checksum),
        ).fetchone()
        if not claimed:
            previous = db.execute(
                "SELECT * FROM memory_operations WHERE user_id=%s AND operation_id=%s",
                (user["id"], body.operation_id),
            ).fetchone()
            if previous["request_hash"] != checksum:
                raise HTTPException(409, "Operationskennung wurde mit anderem Inhalt wiederverwendet.")
            return dict(
                applied=previous["applied"],
                replayed=True,
                revision=previous["revision"],
                memory=current(db, user, identity),
            )
        if (
            db.execute("SELECT count(*) n FROM memory_operations WHERE user_id=%s", (user["id"],)).fetchone()[
                "n"
            ]
            > 100000
        ):
            raise HTTPException(413, "Grenze der gespeicherten Abgleich-Operationen erreicht.")
        row = db.execute(
            "SELECT "
            + FIELDS
            + " FROM documents WHERE id=%s AND workspace_id=%s AND kind='memory' FOR UPDATE",
            (identity, user["workspace_id"]),
        ).fetchone()
        before = row
        applied = False
        if row and row["deleted"]:
            # Tombstones never become active again through an old backup or offline writer.
            applied = body.deleted
        elif row and row["revision"] == body.revision:
            row = db.execute(
                "UPDATE documents SET title=%s,body=%s,deleted=%s,confirmed=false,memory_meta=%s,"
                "revision=revision+1,updated=now() WHERE id=%s RETURNING " + FIELDS,
                (
                    "" if body.deleted else body.title,
                    "" if body.deleted else body.body,
                    body.deleted,
                    Jsonb({} if body.deleted else body.metadata.model_dump()),
                    identity,
                ),
            ).fetchone()
            applied = True
        elif not row and body.revision == 0:
            if (
                db.execute(
                    "SELECT count(*) n FROM documents WHERE workspace_id=%s AND kind='memory'",
                    (user["workspace_id"],),
                ).fetchone()["n"]
                >= 5000
            ):
                raise HTTPException(413, "Maximal 5000 Erinnerungskennungen pro Konto.")
            row = db.execute(
                "INSERT INTO documents(id,workspace_id,author_id,kind,title,body,deleted,confirmed,memory_meta) "
                "VALUES(%s,%s,%s,'memory',%s,%s,%s,false,%s) ON CONFLICT(id) DO NOTHING RETURNING " + FIELDS,
                (
                    identity,
                    user["workspace_id"],
                    user["id"],
                    "" if body.deleted else body.title,
                    "" if body.deleted else body.body,
                    body.deleted,
                    Jsonb({} if body.deleted else body.metadata.model_dump()),
                ),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Erinnerungskennung ist nicht verfügbar.")
            applied = True
        elif not row:
            raise HTTPException(409, "Erinnerung fehlt. Vollständigen Abgleich prüfen.")
        if applied:
            if before and row["deleted"]:
                from .memory_lifecycle import forget

                forget(db, user["workspace_id"], before)
            event(
                db,
                user["workspace_id"],
                "document.deleted" if row["deleted"] else "document.changed",
                dict(id=str(identity), kind="memory", revision=row["revision"]),
            )
        db.execute(
            "UPDATE memory_operations SET applied=%s,revision=%s WHERE user_id=%s AND operation_id=%s",
            (applied, row["revision"], user["id"], body.operation_id),
        )
        return dict(applied=applied, replayed=False, revision=row["revision"], memory=row)
