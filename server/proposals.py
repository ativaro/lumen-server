"""Immutable, bounded note changes. Only a browser session can approve the exact preview."""

from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from .auth import current_user
from .content import access, event
from .db import connection
from .jobs import get_task

router = APIRouter(prefix="/api")


class Proposal(BaseModel):
    document_id: UUID | None = None
    document_revision: int = Field(default=0, ge=0)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=16000)


@router.get("/tasks/{identity}/proposals")
def proposals(identity: UUID, user=Depends(current_user)):
    get_task(identity, user)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT *,expires<=now() AS expired FROM proposals WHERE task_id=%s ORDER BY created", (identity,)
        ).fetchall()


@router.post("/tasks/{identity}/proposals")
def propose(identity: UUID, body: Proposal, user=Depends(current_user)):
    task = get_task(identity, user)
    access(user, task["workspace_id"], True)
    with connection(user["id"]) as db:
        db.execute("SELECT id FROM tasks WHERE id=%s FOR UPDATE", (identity,))
        if (
            db.execute("SELECT count(*) AS n FROM proposals WHERE task_id=%s", (identity,)).fetchone()["n"]
            >= 10
        ):
            raise HTTPException(409, "Maximal zehn Änderungsvorschläge pro Auftrag.")
        before = {}
        if body.document_id:
            row = db.execute(
                "SELECT title,body,revision,kind,source_task,ai_allowed,confirmed FROM documents WHERE id=%s AND workspace_id=%s AND NOT deleted AND kind IN ('note','memory')",
                (body.document_id, task["workspace_id"]),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Freigegebener Eintrag nicht gefunden.")
            if not (row["ai_allowed"] if row["kind"] == "note" else row["confirmed"]):
                raise HTTPException(403, "Dieser Eintrag ist nicht für Lumen freigegeben.")
            if row["revision"] != body.document_revision:
                raise HTTPException(409, "Notiz inzwischen geändert. Aktuelle Fassung laden.")
            before = row
            if before["source_task"]:
                before["source_task"] = str(before["source_task"])
        elif body.document_revision:
            raise HTTPException(400, "Eine neue Erinnerung hat noch keine Revision.")
        row = db.execute(
            """INSERT INTO proposals(id,task_id,workspace_id,author_id,document_id,document_revision,title,body,before)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (
                uuid4(),
                identity,
                task["workspace_id"],
                user["id"],
                body.document_id,
                body.document_revision,
                body.title,
                body.body,
                Jsonb(before),
            ),
        ).fetchone()
        event(db, task["workspace_id"], "proposal.created", {"id": str(row["id"]), "task_id": str(identity)})
    return row


@router.post("/proposals/{identity}/approve")
def approve(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        proposal = db.execute(
            "SELECT *,expires>now() AS valid FROM proposals WHERE id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if not proposal:
            raise HTTPException(404, "Vorschlag nicht gefunden.")
        access(user, proposal["workspace_id"], True)
        if proposal["state"] != "pending" or not proposal["valid"]:
            raise HTTPException(409, "Vorschlag ist abgelaufen oder bereits abgeschlossen.")
        if proposal["document_id"]:
            row = db.execute(
                """UPDATE documents SET title=%s,body=%s,revision=revision+1,updated=now(),
                source_task=CASE WHEN kind='memory' THEN %s ELSE source_task END
                WHERE id=%s AND workspace_id=%s AND revision=%s AND NOT deleted AND kind=%s
                AND ((kind='note' AND ai_allowed) OR (kind='memory' AND confirmed)) RETURNING *""",
                (
                    proposal["title"],
                    proposal["body"],
                    proposal["task_id"],
                    proposal["document_id"],
                    proposal["workspace_id"],
                    proposal["document_revision"],
                    proposal["before"].get("kind", "note"),
                ),
            ).fetchone()
            if not row:
                raise HTTPException(
                    409, "Notiz inzwischen geändert. Dieser Vorschlag kann nicht mehr angewendet werden."
                )
        else:
            row = db.execute(
                """INSERT INTO documents(id,workspace_id,author_id,kind,title,body,confirmed,source_task)
                VALUES(%s,%s,%s,'memory',%s,%s,true,%s) RETURNING *""",
                (
                    uuid4(),
                    proposal["workspace_id"],
                    user["id"],
                    proposal["title"],
                    proposal["body"],
                    proposal["task_id"],
                ),
            ).fetchone()
        db.execute("UPDATE proposals SET state='applied',applied_by=%s WHERE id=%s", (user["id"], identity))
        event(
            db,
            proposal["workspace_id"],
            "document.changed",
            {"id": str(row["id"]), "kind": row["kind"], "revision": row["revision"]},
        )
    return row


@router.delete("/proposals/{identity}")
def revoke(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute(
            "UPDATE proposals SET state='revoked' WHERE id=%s AND state='pending' RETURNING workspace_id",
            (identity,),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Vorschlag bereits abgeschlossen oder nicht freigegeben.")
        event(db, row["workspace_id"], "proposal.revoked", {"id": str(identity)})
    return {"ok": True}
