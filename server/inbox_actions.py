"""Exact, once-claimed mail operations with durable per-batch receipts."""

import hashlib
import json
from collections import defaultdict
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .inbox import credentials, owned, target, task_lock
from .inbox_messages import reference, metadata
from . import mail_transport

router = APIRouter(prefix="/api/inbox")


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: int = Field(ge=1)


class MailAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    messages: list[Selection] = Field(min_length=1, max_length=200)
    action: Literal["read", "unread", "star", "unstar", "move"]
    destination: str | None = Field(default=None, max_length=1400)

    @model_validator(mode="after")
    def valid(self):
        if len({item.id for item in self.messages}) != len(self.messages):
            raise ValueError("Nachrichten doppelt ausgewählt.")
        if self.action == "move":
            mail_transport.folder_name(self.destination)
        elif self.destination is not None:
            raise ValueError("Zielordner nur beim Verschieben verwenden.")
        return self


def receipt(row):
    return {k: row[k] for k in ("id", "state", "results", "detail")}


@router.get("/message-actions/{identity}")
def operation(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = db.execute("SELECT * FROM inbox_mail_operations WHERE id=%s", (identity,)).fetchone()
        if not row:
            raise HTTPException(404, "Nachrichtenaktion nicht gefunden.")
        if row["state"] == "sending":
            row = (
                db.execute(
                    """UPDATE inbox_mail_operations SET state='uncertain',
                   detail='Ausführung unklar. Bitte das Postfach neu laden.',updated=now()
                   WHERE id=%s AND updated<now()-interval '2 minutes' RETURNING *""",
                    (identity,),
                ).fetchone()
                or row
            )
        return receipt(row)


@router.post("/messages/actions")
def perform(body: MailAction, user=Depends(current_user)):
    request = body.model_dump(mode="json", exclude={"operation_id"})
    request["messages"].sort(key=lambda item: item["id"])
    fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    groups = defaultdict(list)
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail-action:" + str(body.operation_id),)
        )
        existing = db.execute(
            "SELECT * FROM inbox_mail_operations WHERE id=%s", (body.operation_id,)
        ).fetchone()
        if existing:
            if existing["request_hash"] != fingerprint:
                raise HTTPException(409, "Diese Aktionskennung wurde bereits anders verwendet.")
            return receipt(existing)
        # Check the complete selection before any external effect.
        for selection in body.messages:
            row = reference(db, selection.id, user)
            if row["revision"] != selection.revision:
                raise HTTPException(409, "Nachricht inzwischen geändert. Bitte neu laden.")
            if body.action == "move" and row["folder"] == body.destination:
                raise HTTPException(400, "Quell- und Zielordner sind gleich.")
            groups[(row["account_id"], row["folder"], row["validity"])].append(row)
        row = db.execute(
            """INSERT INTO inbox_mail_operations(id,owner_id,request_hash,state)
               VALUES(%s,%s,%s,'sending') ON CONFLICT DO NOTHING RETURNING *""",
            (body.operation_id, user["id"], fingerprint),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Diese Aktionskennung wurde bereits verwendet.")
    results = []
    state, detail = "accepted", ""
    try:
        for (account_id, folder, validity), selected in groups.items():
            with connection(user["id"]) as db:
                task_lock(db, user)
                account = owned(db, account_id, user)
                # Keep current device/account permission fences across this bounded mail request.
                current = [reference(db, item["id"], user) for item in selected]
                if any(row["revision"] != old["revision"] for row, old in zip(current, selected)):
                    raise HTTPException(409, "Nachricht inzwischen geändert. Bitte neu laden.")
                result = mail_transport.change(
                    target(account["imap_target"], "imap"),
                    credentials(account),
                    folder,
                    validity,
                    [r["uid"] for r in selected],
                    body.action,
                    body.destination,
                )
                for item in selected:
                    headers = dict(item["metadata"])
                    if body.action in ("read", "unread"):
                        headers["unread"] = body.action == "unread"
                    favorite = (
                        body.action == "star" if body.action in ("star", "unstar") else item["favorite"]
                    )
                    changed = db.execute(
                        """UPDATE inbox_message_states SET folder=%s,validity=%s,uid=%s,metadata=%s,
                           favorite=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *""",
                        (
                            result["folder"],
                            result["validity"],
                            result["uids"][item["uid"]],
                            Jsonb(headers),
                            favorite,
                            item["id"],
                        ),
                    ).fetchone()
                    results.append(metadata(changed))
                db.execute(
                    "UPDATE inbox_mail_operations SET results=%s,updated=now() WHERE id=%s",
                    (Jsonb(json.loads(json.dumps(results, default=str))), body.operation_id),
                )
    except HTTPException as failure:
        state = "uncertain" if results else "rejected"
        detail = failure.detail
    except Exception:
        # A possibly executed network operation is never automatically retried.
        state, detail = (
            "uncertain",
            "Ausführung unklar. Bitte das Postfach neu laden; die Aktion wird nicht automatisch wiederholt.",
        )
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = db.execute(
            "UPDATE inbox_mail_operations SET state=%s,detail=%s,updated=now() WHERE id=%s RETURNING *",
            (state, detail, body.operation_id),
        ).fetchone()
        return receipt(row)
