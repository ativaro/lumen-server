"""The request receipt of a server task (`tasks.request_hash`) as the original Python owner computed it.

Native admission must keep these hashes so replays of earlier requests stay recognisable; tests
compare the native hash with this independent formula. Moved from the retired server/jobs.py.
"""
import hashlib
import json
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from database import DataOwner
from photo_recipe import Recipe

Choice = Literal["", "guide", "professional", "companion", "challenger", "maker", "kate"]


class ContextRef(BaseModel):
    id: UUID
    kind: Literal["note", "file", "conversation"]
    revision: int = Field(ge=1)
    mode: Literal["reference", "copy"] = "reference"


class TaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=20000)
    kind: Literal[
        "assistant",
        "summary",
        "backup_check",
        "household_check",
        "text_transform",
        "transcription",
        "photo_process",
        "photo_analyze",
        "photo_import",
        "photo_edit",
        "photo_ocr",
        "speech",
        "radio_script",
        "meeting_summary",
    ] = "assistant"
    model: str | None = Field(default=None, max_length=200, pattern=r"^[a-zA-Z0-9_-]{1,80}/[^\s]{1,160}$")
    media_file: UUID | None = None
    photo_import_id: UUID | None = None
    photo_recipe: Recipe | None = None
    speech_language: str = Field(default="auto", pattern=r"^(auto|[a-z]{2,3})$")
    service_ids: list[UUID] = Field(default_factory=list, max_length=5)
    parent_id: UUID | None = None
    persona_choice: Choice | None = None
    attachments: list[ContextRef] = Field(default_factory=list, max_length=20)
    target: str = Field(default="server", max_length=80)
    context_ids: list[UUID] = Field(default_factory=list, max_length=20)
    idempotency_key: str = Field(min_length=1, max_length=128)


class NewTask(TaskRequest):
    # Resolved from an authorized resource, never a public request target.
    data_owner: DataOwner
    photo_background: bool = False


def request_fingerprint(body):
    request = body.model_dump(mode="json", exclude_none=True)
    if not body.photo_background:
        request.pop("photo_background")  # Keep existing interactive idempotency receipts valid.
    if body.photo_recipe:
        request["photo_recipe"] = body.photo_recipe.stored()
    if body.kind not in ("transcription", "speech"):
        request.pop("speech_language")
    if not request["service_ids"]:
        request.pop("service_ids")
    if not request["attachments"]:
        request.pop("attachments")  # Preserve idempotency hashes from before attachments existed.
    return hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()


def submit(body, user, *, transaction=None, **_):
    """Seed a queued server task as its owner (RLS), with the receipt the native admission writes.

    A fixture, not admission: the native route's own checks are covered by test_rust_task_create."""
    from contextlib import nullcontext
    from uuid import uuid4
    from psycopg.types.json import Jsonb
    from database import connection

    if not isinstance(body, NewTask):
        body = NewTask(**body.model_dump(exclude_unset=True), data_owner=DataOwner(user["id"]))
    identity = uuid4()
    with nullcontext(transaction) if transaction is not None else connection(user["id"]) as db:
        conversation = identity
        if body.parent_id:
            parent = db.execute("SELECT conversation_id FROM tasks WHERE id=%s", (body.parent_id,)).fetchone()
            conversation = parent["conversation_id"] if parent else identity
        row = db.execute(
            """INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,context_ids,idempotency_key,request_hash,
            parent_id,conversation_id,attachments,service_refs,media_file,speech_language,model,persona_choice,tools_enabled,
            tool_device_id,photo_import_id,photo_recipe,photo_background)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(actor_id,idempotency_key) DO UPDATE SET updated=tasks.updated RETURNING *""",
            (identity, body.data_owner, user["id"], body.prompt[:100], body.prompt, body.kind, body.target,
             Jsonb([str(x) for x in body.context_ids]), body.idempotency_key, request_fingerprint(body), body.parent_id,
             conversation, Jsonb([ref.model_dump(mode="json") for ref in body.attachments]),
             Jsonb([{"id": str(x)} for x in body.service_ids]), body.media_file, body.speech_language, body.model,
             body.persona_choice or None, body.kind == "assistant" and body.target == "server", user.get("device_id"),
             body.photo_import_id, Jsonb(body.photo_recipe.stored()) if body.photo_recipe else None,
             body.photo_background)).fetchone()
    return {key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")}


def get_task(identity, user, *, transaction=None):
    """The stored task row as its owner reads it."""
    from contextlib import nullcontext
    from database import connection

    with nullcontext(transaction) if transaction is not None else connection(user["id"]) as db:
        row = db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()
    if not row:
        from fastapi import HTTPException
        raise HTTPException(404, "Auftrag nicht gefunden.")
    return {key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")}
