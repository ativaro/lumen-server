from contextlib import nullcontext
from typing import Annotated, Literal
from pathlib import PurePosixPath
from uuid import UUID, uuid4
from fastapi import Depends, HTTPException, Query
from pydantic import ConfigDict, Field, field_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from .data_ownership import DataOwner
from .sync_migration import ResourceRequest
from . import note_tags


def access(user, owner, write=False, *, transaction=None):
    with nullcontext(transaction) if transaction is not None else connection(user["id"]) as db:
        role = db.execute("SELECT lumen_data_role(%s) AS role", (owner,)).fetchone()["role"]
    if not role or (write and role == "reader"):
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    return role


def personal_owner(user, *, transaction=None):
    owner = DataOwner(UUID(str(user["id"])))
    access(user, owner, True, transaction=transaction)
    return owner


def event(db, owner, kind, payload):
    from .automation_policy import event_payload
    # Serialize allocation per recipient so a later commit cannot skip an earlier transaction.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
    if kind in ('document.changed','document.deleted') and payload.get('kind') in ('memory', 'note'):
        from .memory_retrieval import revoke
        revoke(owner)
    db.execute(
        "INSERT INTO events(data_owner,kind,payload) VALUES (%s,%s,%s)", (owner, kind, Jsonb(event_payload(payload)))
    )


def public_document(row):
    return {key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")}


def document_view(row, user):
    if "can_write" not in row:
        with connection(user["id"]) as db:
            row = {**row, "can_write": db.execute(
                "SELECT lumen_data_role(%s) IN ('manager','editor') AS allowed", (row["data_owner"],)
            ).fetchone()["allowed"] is True}
    return note_tags.annotated(row)


def note_path(value):
    path = PurePosixPath(value)
    if (
        not value
        or len(value) > 512
        or path.is_absolute()
        or path.suffix.lower() != ".md"
        or any(not p or p.startswith(".") or len(p.encode()) > 200 for p in value.split("/"))
        or path.parts[0] == "attachments"
        or any(ord(c) < 32 for c in value)
        or "\\" in value
    ):
        raise ValueError("Ein relativer Markdown-Pfad wird benötigt.")
    return str(path)


class NoteOptions(ResourceRequest):
    collection: str | None = Field(default=None, max_length=512)
    ai_allowed: bool | None = None
    ai_override: bool | None = None

    @field_validator("collection")
    @classmethod
    def collection_name(cls, value):
        if value is None or value == "":
            return value
        if value != value.strip() or any(not p or p != p.strip() for p in value.split("/")):
            raise ValueError("Bitte einen gültigen Sammlungsnamen eingeben.")
        note_path(value + "/note.md")
        return value


class Collection(NoteOptions):
    collection: str = Field(min_length=1, max_length=512)


def assigned_path(db, owner, identity, collection, previous=None):
    if collection is None:
        return previous
    filename = PurePosixPath(previous).name if previous else str(identity) + ".md"
    try:
        path = note_path((collection + "/" if collection else "") + filename)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if db.execute(
        "SELECT 1 FROM documents WHERE data_owner=%s AND kind='note' AND NOT deleted AND note_path=%s AND id!=%s",
        (owner, path, identity),
    ).fetchone():
        raise HTTPException(409, "In dieser Sammlung gibt es bereits eine Notiz mit demselben Dateinamen.")
    return path


class DocumentRequest(NoteOptions):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID | None = None
    memory_kind: Literal["fact", "preference", "decision", "solution"] = "fact"
    kind: Literal["note", "memory", "project"] = "note"
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=200000)
    confirmed: bool = False


class Document(DocumentRequest):
    data_owner: DataOwner


def documents(
    kind: Literal["note", "memory", "project"] = "note",
    q: str = Query("", max_length=200),
    user=Depends(current_user),
    collection: Annotated[str | None, Query(max_length=512)] = None,
    ai_only: bool = False,
    memory_category: Literal["fact", "preference", "decision", "solution", "profile", "correction"] | None = None,
    offset: Annotated[int, Query(ge=0, le=5000)] = 0,
):
    q, selected_tags = note_tags.search_terms(q) if kind == 'note' else (q, [])
    with connection(user["id"]) as db:
        if selected_tags:
            with db.cursor(name='tag_search') as cursor:
                cursor.itersize = 25
                cursor.execute(
                    "SELECT *,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM documents WHERE kind='note' AND NOT deleted AND (title ILIKE %s OR body ILIKE %s) AND (%s::text IS NULL OR collection=%s) AND (NOT %s OR ai_allowed) ORDER BY updated DESC,id",
                    ('%' + q + '%', '%' + q + '%', collection, collection, ai_only),
                )
                return [public_document(row) for row in note_tags.page(cursor, selected_tags, offset)]
        rows = db.execute(
            "SELECT *,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM documents WHERE kind=%s AND NOT deleted AND (title ILIKE %s OR body ILIKE %s) AND (%s::text IS NULL OR collection=%s) AND (NOT %s OR ai_allowed) AND (%s::text IS NULL OR (kind='memory' AND (COALESCE(memory_meta->>'kind','fact')=%s OR (%s='profile' AND COALESCE(memory_meta->>'kind','fact') IN ('fact','preference','decision') AND COALESCE(memory_meta->>'scope','global')='global') OR (%s='correction' AND memory_meta->>'correction'='true')))) ORDER BY updated DESC,id LIMIT 100 OFFSET %s",
            (kind, "%" + q + "%", "%" + q + "%", collection, collection, ai_only, memory_category, memory_category, memory_category, memory_category, offset),
        ).fetchall()
        return [public_document(note_tags.annotated(row)) for row in rows]


def create_document(body: DocumentRequest, user=Depends(current_user)):
    internal = Document(**body.model_dump(exclude_unset=True), data_owner=personal_owner(user))
    return public_document(store_document(internal, user))


def store_document(body: Document, user, *, transaction=None):
    if user.get('device_kind') == 'mobile':
        from .mobile_devices import area
        area(user, {'note':'notes', 'memory':'memory_sync', 'project':'projects'}[body.kind])
    access(user, body.data_owner, True)
    if body.kind == "memory" and len(body.body) > 16000:
        raise HTTPException(413, "Erinnerungen sind auf 16.000 Zeichen begrenzt.")
    with nullcontext(transaction) if transaction is not None else connection(user["id"]) as db:
        from .mobile_devices import lock as lock_mobile
        lock_mobile(db, user, {'note':'notes','memory':'memory_sync','project':'projects'}[body.kind])
        from .note_receipts import begin, finish
        replay = begin(db, user, body)
        if replay is not None:
            return document_view(replay, user)
        from .memory_lifecycle import lock
        lock(db, body.data_owner)
        identity = uuid4()
        path = (
            assigned_path(db, body.data_owner, identity, body.collection or "")
            if body.kind == "note"
            else None
        )
        row = db.execute(
            "INSERT INTO documents(id,data_owner,author_id,kind,title,body,confirmed,note_path,ai_override,memory_meta) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                identity,
                body.data_owner,
                user["id"],
                body.kind,
                body.title,
                body.body,
                body.confirmed,
                path,
                body.ai_override if "ai_override" in body.model_fields_set else body.ai_allowed,
                Jsonb({"kind":body.memory_kind} if body.kind == "memory" else {}),
            ),
        ).fetchone()
        event(
            db,
            body.data_owner,
            "document.changed",
            {"id": str(row["id"]), "kind": body.kind, "revision": 1},
        )
        finish(db, user, body, row)
    return document_view(row, user)


def get_document(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute("SELECT *,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM documents WHERE id=%s AND NOT deleted", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Eintrag nicht gefunden.")
    return document_view(row, user)


def delete_document(identity: UUID, revision: int, user=Depends(current_user)):
    old = get_document(identity, user)
    access(user, old["data_owner"], True)
    with connection(user["id"]) as db:
        from .mobile_devices import lock as lock_mobile
        lock_mobile(db, user, {'note':'notes','memory':'memory_sync','project':'projects'}[old['kind']])
        if old["kind"]=="memory":
            from .memory_lifecycle import lock,forget
            lock(db,old["data_owner"])
        row = db.execute(
            "UPDATE documents SET deleted=true,body=CASE WHEN kind='note' THEN body ELSE '' END,title=CASE WHEN kind='note' THEN title ELSE '' END,memory_meta=CASE WHEN kind='memory' THEN '{}'::jsonb ELSE memory_meta END,revision=revision+1,updated=now() WHERE id=%s AND revision=%s RETURNING *",
            (identity, revision),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Inzwischen geändert.")
        if old["kind"] == "memory":
            forget(db, old["data_owner"], old)
        event(
            db,
            row["data_owner"],
            "document.deleted",
            {"id": str(identity), "kind": row["kind"], "revision": row["revision"]},
        )
    return {"ok": True}


def events(after: int = Query(0, ge=0), user=Depends(current_user)):
    with connection(user["id"]) as db:
        # All authorized writers finish before the account cursor advances.
        for row in db.execute("SELECT data_owner FROM (SELECT lumen_data_destinations() AS data_owner) d ORDER BY lumen_data_key(data_owner)").fetchall():
            db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(row["data_owner"]),))
        rows = db.execute("SELECT * FROM events WHERE id>%s ORDER BY id LIMIT 200", (after,)).fetchall()
    return [{key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")} for row in rows]
