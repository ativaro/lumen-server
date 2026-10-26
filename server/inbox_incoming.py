"""Selected MIME parts are copied through the canonical Drive/draft stores."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import PurePosixPath
import tempfile
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .content import personal_owner
from .db import connection
from .desktop_app_session import origin
from .inbox import read_mail, owned, credentials, target
from .inbox_messages import reference
from .inbox_handoffs import grant
from . import storage, mail_transport

router = APIRouter(prefix="/api/inbox")


class Copy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    target: Literal["reader", "drive", "project"]
    project_id: UUID | None = None
    project_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def valid(self):
        if self.target == "project" and (not self.project_id or not self.project_revision):
            raise ValueError("Projekt und Version auswählen.")
        if self.target != "project" and self.project_id:
            raise ValueError("Dieses Ziel benötigt kein Projekt.")
        return self


class ForwardPart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    source_id: UUID
    revision: int = Field(ge=1)


@contextmanager
def incoming(identity, part, user, category):
    if not 0 <= part < 1000:
        raise HTTPException(404, "Anhang nicht gefunden.")
    with connection(user["id"]) as db:
        source = reference(db, identity, user)
        account = owned(db, source["account_id"], user)
        cfg = credentials(account)
    spec = read_mail(
        source["account_id"],
        user,
        uid=source["uid"],
        validity=source["validity"],
        folder=source["folder"],
        attachment=part,
    )
    with storage.storage_errors():
        destination = storage.target(category=category)
        status = storage.capacity(destination)
        if status["used"] + spec["size"] > destination["budget_bytes"] or (
            status["free"] is not None and status["free"] - spec["size"] < status["reserve"]
        ):
            raise HTTPException(507, "Der Zielspeicher hat nicht genügend freien Platz für diese Kopie.")

    def check():
        with connection(user["id"]) as db:
            current = reference(db, identity, user)
            if any(current[key] != source[key] for key in ("account_id", "folder", "uid", "validity")):
                raise HTTPException(409, "Die Mail wurde inzwischen verschoben. Bitte neu laden.")
            target(account["imap_target"], "imap")

    with storage.upload_slot(), tempfile.TemporaryFile() as output:
        stats = os.statvfs(tempfile.gettempdir())
        if stats.f_bavail * stats.f_frsize - spec["size"] < 136 * 1024**2:
            raise HTTPException(507, "Die temporäre Speicherreserve reicht für diesen Anhang nicht aus.")
        stream = mail_transport.stream_attachment(
            target(account["imap_target"], "imap"),
            cfg,
            source["uid"],
            source["validity"],
            source["folder"],
            spec,
            check,
        )
        size = 0
        try:
            for chunk in stream:
                size += len(chunk)
                stats = os.statvfs(tempfile.gettempdir())
                if size > spec["size"] or stats.f_bavail * stats.f_frsize - len(chunk) < 136 * 1024**2:
                    raise HTTPException(507, "Die Übertragung wurde an der Speicherreserve angehalten.")
                output.write(chunk)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                502, "Der Anhang konnte nicht vollständig vom Mailanbieter geladen werden."
            ) from None
        finally:
            stream.close()
        check()
        output.seek(0)
        yield output, spec, check


@router.post("/messages/{identity}/attachments/{part}/copy")
def copy(identity: UUID, part: int, body: Copy, user=Depends(current_user)):
    from .files import immutable_file, _consumer_file, upload_name
    from . import project_collections

    fingerprint = hashlib.sha256(
        ("attachment:" + str(part) + ":" + body.model_dump_json(exclude={"operation_id"})).encode()
    ).hexdigest()
    file_id = uuid5(identity, str(body.operation_id))
    with connection(user["id"]) as db:
        grant(db, user, "drive")
        reference(db, identity, user)
        if body.project_id:
            grant(db, user, "projects")
            project_collections.project(db, body.project_id, True)
        previous = db.execute(
            "SELECT * FROM inbox_handoff_receipts WHERE operation_id=%s", (body.operation_id,)
        ).fetchone()
        if previous:
            if previous["message_id"] != identity or previous["fingerprint"] != fingerprint:
                raise HTTPException(409, "Diese Übergabekennung wurde bereits anders verwendet.")
            _consumer_file(db, file_id, {"id": user["id"]})
            return previous["result"]
    with incoming(identity, part, user, "data") as (stream, spec, check):
        name = PurePosixPath(upload_name(spec["name"] or "attachment"))
        name = name.stem[:140] + " · " + str(file_id)[:8] + name.suffix[:20]
        with connection(user["id"]) as db:
            actor = grant(db, user, "drive")
            reference(db, identity, user)
            db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                ("inbox-attachment:" + str(user["id"]) + ":" + str(body.operation_id),),
            )
            previous = db.execute(
                "SELECT * FROM inbox_handoff_receipts WHERE operation_id=%s", (body.operation_id,)
            ).fetchone()
            if previous:
                if previous["message_id"] != identity or previous["fingerprint"] != fingerprint:
                    raise HTTPException(409, "Diese Übergabekennung wurde bereits anders verwendet.")
                _consumer_file(db, file_id, actor)
                return previous["result"]
            check()
            if body.project_id:
                grant(db, user, "projects")
                project_collections.project(db, body.project_id, True, body.project_revision)
            file = immutable_file(
                file_id, personal_owner(actor), actor, name, stream, spec["mime"], transaction=db
            )
            if body.project_id:
                project_collections.store_link(
                    db,
                    body.project_id,
                    project_collections.Link(
                        revision=body.project_revision, kind="file", resource_id=file_id
                    ),
                    actor,
                )
            page = "reader" if body.target == "reader" else "files"
            result = dict(
                id=str(file["id"]),
                mode="copy",
                source_id=str(identity),
                url=origin() + "/?" + urlencode({"app": page, "file": str(file_id)}),
            )
            db.execute(
                "INSERT INTO inbox_handoff_receipts(owner_id,operation_id,message_id,fingerprint,result) VALUES(%s,%s,%s,%s,%s)",
                (user["id"], body.operation_id, identity, fingerprint, Jsonb(result)),
            )
            return result


@router.post("/drafts/{identity}/source-attachments/{part}")
def forward_part(identity: UUID, part: int, body: ForwardPart, user=Depends(current_user)):
    from .inbox_attachments import save_upload
    from .inbox_drafts import record, public

    attachment_id = uuid5(identity, str(body.operation_id) + ":" + str(body.source_id) + ":" + str(part))
    with connection(user["id"]) as db:
        grant(db, user, "inbox")
        draft = record(db, identity)
        if draft["details"].get("source_id") != str(body.source_id):
            raise HTTPException(409, "Der Anhang gehört nicht zur Originalmail dieses Entwurfs.")
        reference(db, body.source_id, user)
        old = db.execute(
            "SELECT * FROM inbox_draft_attachments WHERE id=%s AND ready AND NOT removed", (attachment_id,)
        ).fetchone()
        if draft["state"] != "pending":
            raise HTTPException(409, "Der Entwurf ist nicht mehr offen.")
        if old:
            return public(draft)
        if draft["revision"] != body.revision:
            raise HTTPException(409, "Entwurf inzwischen geändert. Bitte neu laden.")
    with incoming(body.source_id, part, user, "app_data") as (stream, spec, check):
        check()
        return save_upload(identity, attachment_id, spec["name"] or "attachment", stream, body.revision, user)


def reader_access(request, user, path):
    allowed = {
        "GET": {
            "/api/files/{identity}",
            "/api/files/{identity}/content",
            "/api/files/{identity}/marks",
            "/api/drive/documents/{identity}/content",
        },
        "POST": {"/api/files/{identity}/marks"},
        "DELETE": {"/api/files/{identity}/marks/{mark}"},
    }
    if path not in allowed.get(request.method, set()):
        return False
    identity = UUID(request.path_params["identity"])
    with connection(user["id"]) as db:
        grant(db, user, "drive")
        row = db.execute(
            "SELECT 1 FROM inbox_handoff_receipts WHERE result->>'id'=%s AND result->>'source_id'=message_id::text",
            (str(identity),),
        ).fetchone()
        if not row:
            raise HTTPException(403, "Diese Datei gehört nicht zu einer bestätigten Inbox-Kopie.")
    return True
