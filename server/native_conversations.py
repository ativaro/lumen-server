"""Native conversation adapters, reusing file quota and task access rules."""

from uuid import UUID, uuid5
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .devices import device_user, require
from .db import connection
from .files import immutable_file
from .context import ContextRef, source_metadata

router = APIRouter(prefix="/bridge")


class FileSource(ContextRef):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["file"]
    mode: Literal["reference"] = "reference"


@router.post("/context/capability")
def source_capability(body: FileSource, user=Depends(device_user)):
    for grant in ("tasks", "artifacts", "drive"):
        require(user, grant)
    with connection(user["id"]) as db:
        # Files selects the current Drive version, never an internal/historical asset.
        if not db.execute("SELECT 1 FROM files WHERE id=%s AND purpose='user' AND current AND NOT trashed", (body.id,)).fetchone():
            raise HTTPException(404, "Die gewählte Drive-Datei ist nicht mehr verfügbar.")
        result = source_metadata(db, body.model_dump(mode="json"))
        # A bounded read fence preserves reader access; row locks invoke write RLS.
        if not db.execute("SELECT 1 FROM files WHERE id=%s AND version=%s AND purpose='user' AND current AND NOT trashed", (body.id,body.revision)).fetchone():
            raise HTTPException(409, "Die gewählte Drive-Version wurde inzwischen geändert oder entzogen.")
        return result


class TextFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=180, pattern=r"^[^/\\\x00-\x1f]+$")
    text: str = Field(max_length=60000)


@router.post("/context-files/{identity}")
def context_file(identity: UUID, body: TextFile, user=Depends(device_user)):
    require(user, "tasks")
    require(user, "artifacts")
    content = body.text.encode("utf-8")
    if len(content) > 60000:
        raise HTTPException(413, "Kontextdateien dürfen höchstens 60 KB groß sein.")
    identity = uuid5(user["workspace_id"], str(identity))
    return immutable_file(
        identity,
        user["workspace_id"],
        user,
        body.name[:140] + " · " + str(identity) + ".txt",
        content,
        "text/plain",
        purpose="context",
    )


@router.get("/models")
def models(user=Depends(device_user)):
    from .engine import models as catalogue, load_config

    require(user, "tasks")
    cfg = load_config(user["id"])
    return {"selected": cfg.get("model", ""), "items": catalogue(user=user)}


@router.get("/tasks/{identity}/approvals")
def approvals(identity: UUID, user=Depends(device_user)):
    from .devices import task

    task(identity, user)
    if "approvals" not in user["capabilities"]:
        return []
    require(user, "approvals")
    with connection(user["id"]) as db:
        proposals = db.execute(
            "SELECT id,title,body,before FROM proposals WHERE task_id=%s AND state='pending' AND expires>now()",
            (identity,),
        ).fetchall()
        calls = db.execute(
            "SELECT c.id,c.operation,c.body,s.title,s.origin FROM service_calls c JOIN service_access s ON s.id=c.service_id WHERE c.task_id=%s AND c.user_id=%s AND c.state='pending' AND c.expires>now() AND NOT s.revoked",
            (identity, user["id"]),
        ).fetchall()
    return [dict(kind="proposal", **r) for r in proposals] + [dict(kind="call", **r) for r in calls]


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow: bool


@router.post("/tasks/{task_id}/approvals/{kind}/{identity}")
def reply(task_id: UUID, kind: str, identity: UUID, body: Approval, user=Depends(device_user)):
    from .devices import task
    from . import proposals, service_access

    require(user, "approvals")
    task(task_id, user)
    if kind not in ("proposal", "call"):
        raise HTTPException(404, "Freigabe nicht gefunden.")
    table = "proposals" if kind == "proposal" else "service_calls"
    with connection(user["id"]) as db:
        if not db.execute(
            "SELECT 1 FROM " + table + " WHERE id=%s AND task_id=%s", (identity, task_id)
        ).fetchone():
            raise HTTPException(404, "Freigabe nicht gefunden.")
    if kind == "proposal":
        return proposals.approve(identity, user) if body.allow else proposals.revoke(identity, user)
    require(user, "services")
    return service_access.approve(identity, user) if body.allow else service_access.decline(identity, user)
