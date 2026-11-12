"""Durable, bounded Drive chunks; Files remains responsible for the final version."""

from contextlib import contextmanager, nullcontext
from uuid import UUID, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, Field, ConfigDict

from . import files
from .db import connection
from .devices import require

CHUNK = 4 * 1024**2


def check_device(user):
    if "device_id" in user:
        require(user, "drive")


def principal(user):
    return user["id"] if user.get("device_kind") == "mobile" else user.get("device_id", user["id"])


class Upload(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(min_length=1, max_length=200)
    size: int = Field(ge=0, le=2**63 - 1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    mime: str = Field(default="application/octet-stream", max_length=200, pattern=r"^[\w.+-]+/[\w.+-]+$")
    folder: UUID | None = None
    replaces: UUID | None = None
    revision: int | None = Field(default=None, ge=1)


def identity(user, owner, request_id):
    return uuid5(principal(user), str(owner) + ":" + str(request_id))


def result(row):
    return dict(
        id=row["id"], offset=row["received"], size=row["size"], completed=row["completed"], chunk_size=CHUNK
    )


def legacy_session(row, user):
    metadata = row["metadata"]
    return bool({"workspace", "workspace_id"} & set(metadata)) or row["id"] != identity(
        user, row["data_owner"], UUID(metadata["request_id"]))


def assert_destination(row,user,db=None):
    if legacy_session(row, user):
        from .drive_binding_migration import authorize_resume
        if user.get('device_kind')=='mobile':
            from .mobile_upload_migration import authorize_resume
        if db is None:
            with connection(user["id"]) as visible:
                authorize_resume(visible, row, user)
        else:
            authorize_resume(db, row, user)
        return
    with (connection(user['id']) if db is None else nullcontext(db)) as visible:
        files.staged_upload_access(visible,row,user)


@contextmanager
def session(key, user, *, destination_write=True, hold_mobile_authority=False):
    check_device(user)
    # A chunk fsync cannot roll back; keep its current Mobile approval locked through commit.
    with (connection(user['id']) if hold_mobile_authority and user.get('device_kind')=='mobile' else nullcontext()) as visible, connection() as db:
        if not db.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) locked", (str(key),)
        ).fetchone()["locked"]:
            raise HTTPException(409, "Übertragung wird gerade verarbeitet. Bitte kurz warten.")
        row = db.execute(
            "SELECT * FROM drive_uploads WHERE id=%s AND user_id=%s AND device_id=%s",
            (key, user["id"], principal(user)),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Übertragung nicht gefunden.")
        if destination_write:
            assert_destination(row,user,visible)
        yield db, row
        if visible is not None and legacy_session(row,user):
            assert_destination(row,user,visible)
