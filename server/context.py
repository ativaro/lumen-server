"""Explicit task context: revision-bound references or user-confirmed snapshots."""

import hashlib
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from .auth import current_user
from .content import access
from .db import connection
from .files import open_content

router = APIRouter(prefix="/api")


class ContextRef(BaseModel):
    id: UUID
    kind: Literal["note", "file"]
    revision: int = Field(ge=1)
    mode: Literal["reference", "copy"] = "reference"


def read(db, ref, workspace, metadata_only=False):
    if ref["kind"] == "note":
        row = db.execute(
            "SELECT id,title,body,revision,ai_allowed FROM documents WHERE id=%s AND workspace_id=%s AND kind='note' AND NOT deleted",
            (ref["id"], workspace),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Die Kontextnotiz ist nicht mehr freigegeben.")
        if not row["ai_allowed"]:
            raise HTTPException(
                403, "Diese Notiz ist für Lumen gesperrt. Bitte zuerst in Lumen Wissen freigeben."
            )
        if row["revision"] != ref["revision"]:
            raise HTTPException(409, "Die Kontextnotiz wurde geändert. Bitte die neue Fassung prüfen.")
        if len(row["body"]) > 60000:
            raise HTTPException(413, "Maximal 60.000 Zeichen pro Kontext.")
        return dict(title=row["title"], text=row["body"])
    row = db.execute("SELECT * FROM files WHERE id=%s AND workspace_id=%s", (ref["id"], workspace)).fetchone()
    if not row:
        raise HTTPException(404, "Die Kontextdatei ist nicht mehr freigegeben.")
    if row["version"] != ref["revision"]:
        raise HTTPException(409, "Die Dateiversion stimmt nicht überein.")
    if (
        row["mime"] not in ("text/plain", "text/markdown", "application/json", "text/csv")
        or row["size"] > 60000
    ):
        raise HTTPException(400, "Als Gesprächskontext sind Text, Markdown, JSON und CSV bis 60 KB möglich.")
    if metadata_only:
        return dict(title=row["name"], text="")
    try:
        with open_content(row["id"]) as source:
            data = source.read(60001)
        if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise HTTPException(409, "Der Dateiinhalt stimmt nicht mit dieser Version überein.")
        return dict(title=row["name"], text=data.decode("utf-8"))
    except (OSError, UnicodeError):
        raise HTTPException(409, "Die Kontextdatei kann nicht gelesen werden.") from None


def sources(db, identities, workspace):
    if not identities:
        return []
    rows = db.execute(
        "SELECT id,title,body,revision,kind,memory_meta FROM documents WHERE workspace_id=%s AND id=ANY(%s::uuid[]) AND NOT deleted AND (kind!='note' OR ai_allowed) AND (kind!='memory' OR confirmed)",
        (workspace, identities),
    ).fetchall()
    if any(r["kind"] == "memory" for r in rows):
        from .memory_preferences import load

        settings = load(db)
        rows = [
            r
            for r in rows
            if r["kind"] != "memory"
            or (settings["enabled"] and (settings["solutions"] or r["memory_meta"].get("kind") != "solution"))
        ]
    if len(rows) != len(set(str(identity) for identity in identities)):
        raise HTTPException(403, "Ein gewählter Kontext ist nicht mehr für Lumen freigegeben.")
    return rows


def prepare(db, refs, workspace):
    result = []
    total = 0
    for ref in refs:
        value = ref.model_dump(mode="json")
        content = read(db, value, workspace)
        total += len(content["text"])
        if total > 60000:
            raise HTTPException(413, "Die gewählten Inhalte überschreiten 60.000 Zeichen.")
        result.append(
            {**value, "title": content["title"], **({"text": content["text"]} if ref.mode == "copy" else {})}
        )
    return result


def validate(db, refs, workspace):
    for ref in refs:
        if ref["mode"] == "reference":
            read(db, ref, workspace, metadata_only=True)


def text(db, refs, workspace):
    return "\n\n".join(
        item["title"] + "\n" + item["text"]
        for item in (read(db, ref, workspace) if ref["mode"] == "reference" else ref for ref in refs)
    )


@router.post("/context/preview")
def preview(body: ContextRef, workspace: UUID, user=Depends(current_user)):
    access(user, workspace)
    with connection(user["id"]) as db:
        return {**body.model_dump(mode="json"), **read(db, body.model_dump(mode="json"), workspace)}
