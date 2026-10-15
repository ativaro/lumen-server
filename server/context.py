"""Explicit task context: revision-bound references or user-confirmed snapshots."""

import hashlib
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from .auth import current_user
from .db import connection
from .files import open_content

router = APIRouter(prefix="/api")


class ContextRef(BaseModel):
    id: UUID
    kind: Literal["note", "file"]
    revision: int = Field(ge=1)
    mode: Literal["reference", "copy"] = "reference"


def audience_storages(db, destination):
    """Limit implicit search candidates before ranking; explicit reads still reject."""
    if destination is None:
        return None
    if not db.execute("SELECT lumen_role(%s) AS role", (destination,)).fetchone()["role"]:
        raise HTTPException(403, "Dieses Gespräch ist nicht mehr freigegeben.")
    return [row["id"] for row in db.execute(
        """SELECT source.id FROM workspaces source WHERE NOT EXISTS (
          SELECT 1 FROM memberships recipient WHERE recipient.workspace_id=%s
          AND NOT EXISTS (SELECT 1 FROM memberships allowed
            WHERE allowed.workspace_id=source.id AND allowed.user_id=recipient.user_id))""",
        (destination,),
    ).fetchall()]


def ensure_audience(db, storage_ids, destination):
    """Reading a source never grants a shared result's recipients access to it."""
    if destination is None or not storage_ids:
        return
    denied = db.execute(
        """SELECT 1 WHERE lumen_role(%s) IS NULL OR EXISTS (
          SELECT 1 FROM unnest(%s::uuid[]) source(id)
          WHERE lumen_role(source.id) IS NULL OR EXISTS (
          SELECT 1 FROM memberships recipient WHERE recipient.workspace_id=%s
          AND NOT EXISTS (SELECT 1 FROM memberships allowed
            WHERE allowed.workspace_id=source.id AND allowed.user_id=recipient.user_id)))""",
        (destination, list(set(storage_ids)), destination),
    ).fetchone()
    if denied:
        raise HTTPException(403, "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.")


def read(db, ref, *, metadata_only=False, destination=None):
    if ref["kind"] == "note":
        row = db.execute(
            "SELECT id,workspace_id,title,body,revision,ai_allowed FROM documents WHERE id=%s AND kind='note' AND NOT deleted",
            (ref["id"],),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Die Kontextnotiz ist nicht mehr freigegeben.")
        if not row["ai_allowed"]:
            raise HTTPException(
                403, "Diese Notiz ist für Lumen gesperrt. Bitte zuerst in Lumen Notes freigeben."
            )
        ensure_audience(db, [row["workspace_id"]], destination)
        if row["revision"] != ref["revision"]:
            raise HTTPException(409, "Die Kontextnotiz wurde geändert. Bitte die neue Fassung prüfen.")
        if len(row["body"]) > 60000:
            raise HTTPException(413, "Maximal 60.000 Zeichen pro Kontext.")
        return dict(title=row["title"], text=row["body"])
    row = db.execute("SELECT * FROM files WHERE id=%s AND NOT trashed", (ref["id"],)).fetchone()
    if not row:
        raise HTTPException(404, "Die Kontextdatei ist nicht mehr freigegeben.")
    ensure_audience(db, [row["workspace_id"]], destination)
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


def sources(db, identities, *, destination=None):
    if not identities:
        return []
    rows = db.execute(
        "SELECT id,workspace_id,title,body,revision,kind,memory_meta FROM documents WHERE id=ANY(%s::uuid[]) AND NOT deleted AND (kind!='note' OR ai_allowed) AND (kind!='memory' OR confirmed)",
        (identities,),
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
    ensure_audience(db, [row["workspace_id"] for row in rows], destination)
    return [{key: value for key, value in row.items() if key != "workspace_id"} for row in rows]


def prepare(db, refs, *, destination=None):
    result = []
    total = 0
    for ref in refs:
        value = ref.model_dump(mode="json")
        content = read(db, value, destination=destination)
        total += len(content["text"])
        if total > 60000:
            raise HTTPException(413, "Die gewählten Inhalte überschreiten 60.000 Zeichen.")
        result.append(
            {**value, "title": content["title"], **({"text": content["text"]} if ref.mode == "copy" else {})}
        )
    return result


def validate(db, refs, *, destination=None):
    for ref in refs:
        if ref["mode"] == "reference":
            read(db, ref, metadata_only=True, destination=destination)


def text(db, refs, *, destination=None):
    return "\n\n".join(
        item["title"] + "\n" + item["text"]
        for item in (read(db, ref, destination=destination) if ref["mode"] == "reference" else ref for ref in refs)
    )


@router.post("/context/preview")
def preview(body: ContextRef, user=Depends(current_user)):
    with connection(user["id"]) as db:
        return {**body.model_dump(mode="json"), **read(db, body.model_dump(mode="json"))}
