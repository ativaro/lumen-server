from typing import Annotated, Literal
from pathlib import PurePosixPath
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from . import note_tags

router = APIRouter(prefix="/api")


def access(user, workspace, write=False):
    with connection(user["id"]) as db:
        role = db.execute("SELECT lumen_role(%s) AS role", (workspace,)).fetchone()["role"]
    if not role or (write and role == "reader"):
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    return role


def personal_storage(user):
    # Legacy storage boundary only; projects never select this account destination.
    with connection(user["id"]) as db:
        rows = db.execute("SELECT id FROM workspaces WHERE owner_id=%s AND private", (user["id"],)).fetchall()
    if len(rows) != 1:
        raise HTTPException(409, "Der persönliche Speicher ist nicht eindeutig zugeordnet.")
    access(user, rows[0]["id"], True)
    return rows[0]["id"]


def event(db, workspace, kind, payload):
    # Serialize event allocation per workspace so a later committed ID cannot skip an earlier transaction.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(workspace),))
    if kind in ('document.changed','document.deleted') and payload.get('kind') in ('memory', 'note'):
        from .memory_retrieval import revoke
        revoke(workspace)
    db.execute(
        "INSERT INTO events(workspace_id,kind,payload) VALUES (%s,%s,%s)", (workspace, kind, Jsonb(payload))
    )


def public_document(row):
    return {key: value for key, value in row.items() if key != "workspace_id"}


def document_view(row, user):
    if "can_write" not in row:
        with connection(user["id"]) as db:
            row = {**row, "can_write": db.execute(
                "SELECT lumen_role(%s) IN ('manager','editor') AS allowed", (row["workspace_id"],)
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


class NoteOptions(BaseModel):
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


def collection_storage(user, name, document_id=None):
    if document_id is not None:
        row = get_document(document_id, user)
        if row["kind"] != "note" or not (row["collection"] == name or row["collection"].startswith(name + "/")):
            raise HTTPException(409, "Diese Notiz gehört nicht zu dieser Sammlung.")
        return row["workspace_id"]
    with connection(user["id"]) as db:
        rows = db.execute("""SELECT workspace_id FROM note_collections WHERE name=%s
            UNION SELECT workspace_id FROM documents WHERE kind='note' AND NOT deleted AND (collection=%s OR starts_with(collection,%s))
            UNION SELECT workspace_id FROM knowledge_permissions WHERE collection=%s AND allowed IS NOT NULL""",
            (name, name, name + "/", name)).fetchall()
    if len(rows) != 1:
        raise HTTPException(409, "Bitte zuerst eine Notiz dieser Sammlung auswählen; die Zuordnung ist nicht eindeutig.")
    return rows[0]["workspace_id"]


@router.get("/note-collections")
def collections(user=Depends(current_user)):
    with connection(user["id"]) as db:
        return db.execute("""WITH c AS (
            SELECT workspace_id,name FROM note_collections
            UNION SELECT workspace_id,collection FROM documents WHERE kind='note' AND NOT deleted
            UNION SELECT workspace_id,collection FROM knowledge_permissions WHERE allowed IS NOT NULL)
            SELECT c.name,count(d.id) AS count,
            count(DISTINCT c.workspace_id)=1 AND bool_and(lumen_role(c.workspace_id) IN ('manager','editor')) AS can_write
            FROM c LEFT JOIN documents d ON d.workspace_id=c.workspace_id AND d.collection=c.name AND d.kind='note' AND NOT d.deleted
            GROUP BY c.name ORDER BY c.name""").fetchall()


@router.post("/note-collections")
def create_collection(body: Collection, user=Depends(current_user)):
    workspace = personal_storage(user)
    access(user, workspace, True)
    with connection(user["id"]) as db:
        from .mobile_devices import lock as lock_device
        lock_device(db, user, 'notes')
        from .note_collections_sync import lock

        lock(db, workspace)
        db.execute(
            "INSERT INTO note_collections VALUES(%s,%s) ON CONFLICT DO NOTHING", (workspace, body.collection)
        )
    return {"name": body.collection}


@router.delete("/note-collections")
def delete_collection(body: Collection, document_id: UUID | None = None, user=Depends(current_user)):
    workspace = collection_storage(user, body.collection, document_id)
    access(user, workspace, True)
    with connection(user["id"]) as db:
        from .mobile_devices import lock as lock_device
        lock_device(db, user, 'notes')
        from .note_collections_sync import lock

        lock(db, workspace)
        if db.execute("SELECT 1 FROM knowledge_permissions WHERE workspace_id=%s AND collection=%s AND allowed IS NOT NULL", (workspace, body.collection)).fetchone():
            raise HTTPException(409, "Vor dem Entfernen die Sammlungsfreigabe aufheben.")
        if db.execute(
            "SELECT 1 FROM documents WHERE workspace_id=%s AND kind='note' AND NOT deleted AND collection=%s",
            (workspace, body.collection),
        ).fetchone():
            raise HTTPException(409, "Bitte die Notizen zuerst in eine andere Sammlung verschieben.")
        db.execute(
            "DELETE FROM note_collections WHERE workspace_id=%s AND name=%s", (workspace, body.collection)
        )
    return {"ok": True}


def assigned_path(db, workspace, identity, collection, previous=None):
    if collection is None:
        return previous
    filename = PurePosixPath(previous).name if previous else str(identity) + ".md"
    try:
        path = note_path((collection + "/" if collection else "") + filename)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if db.execute(
        "SELECT 1 FROM documents WHERE workspace_id=%s AND kind='note' AND NOT deleted AND note_path=%s AND id!=%s",
        (workspace, path, identity),
    ).fetchone():
        raise HTTPException(409, "In dieser Sammlung gibt es bereits eine Notiz mit demselben Dateinamen.")
    return path


class NoteTagDraft(BaseModel):
    body: str = Field(max_length=200000)
    tag: str = Field(default="", max_length=200)
    action: Literal["list", "add", "remove"]


@router.post("/note-drafts/tags")
def transform_note_tags(body: NoteTagDraft, user=Depends(current_user)):
    from . import note_drafts
    if user.get("device_kind") == "mobile":
        from .mobile_devices import area
        area(user, "notes")
    try:
        text = body.body if body.action == "list" else note_drafts.add_tag(body.body, body.tag) if body.action == "add" else note_drafts.rename_tag(body.body, body.tag, "", descendants=False)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if len(text) > 200000:
        raise HTTPException(422, "Die Notiz ist zu groß.")
    return {"body": text, "tags": note_tags.tags(text)}


class DocumentRequest(NoteOptions):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID | None = None
    memory_kind: Literal["fact", "preference", "decision", "solution"] = "fact"
    kind: Literal["note", "memory", "project"] = "note"
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=200000)
    confirmed: bool = False


class Document(DocumentRequest):
    workspace_id: UUID


class Edit(NoteOptions):
    operation_id: UUID | None = None
    memory_kind: Literal["fact", "preference", "decision", "solution"] | None = None
    revision: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=200000)
    confirmed: bool = False


@router.get("/documents")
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
                    "SELECT *,lumen_role(workspace_id) IN ('manager','editor') AS can_write FROM documents WHERE kind='note' AND NOT deleted AND (title ILIKE %s OR body ILIKE %s) AND (%s::text IS NULL OR collection=%s) AND (NOT %s OR ai_allowed) ORDER BY updated DESC,id",
                    ('%' + q + '%', '%' + q + '%', collection, collection, ai_only),
                )
                return [public_document(row) for row in note_tags.page(cursor, selected_tags, offset)]
        rows = db.execute(
            "SELECT *,lumen_role(workspace_id) IN ('manager','editor') AS can_write FROM documents WHERE kind=%s AND NOT deleted AND (title ILIKE %s OR body ILIKE %s) AND (%s::text IS NULL OR collection=%s) AND (NOT %s OR ai_allowed) AND (%s::text IS NULL OR (kind='memory' AND (COALESCE(memory_meta->>'kind','fact')=%s OR (%s='profile' AND COALESCE(memory_meta->>'kind','fact') IN ('fact','preference','decision') AND COALESCE(memory_meta->>'scope','global')='global') OR (%s='correction' AND memory_meta->>'correction'='true')))) ORDER BY updated DESC,id LIMIT 100 OFFSET %s",
            (kind, "%" + q + "%", "%" + q + "%", collection, collection, ai_only, memory_category, memory_category, memory_category, memory_category, offset),
        ).fetchall()
        return [public_document(note_tags.annotated(row)) for row in rows]


@router.post("/documents")
def create_document(body: DocumentRequest, user=Depends(current_user)):
    internal = Document(**body.model_dump(exclude_unset=True), workspace_id=personal_storage(user))
    return public_document(store_document(internal, user))


def store_document(body: Document, user):
    if user.get('device_kind') == 'mobile':
        from .mobile_devices import area
        area(user, {'note':'notes', 'memory':'memory_sync', 'project':'projects'}[body.kind])
    access(user, body.workspace_id, True)
    if body.kind == "memory" and len(body.body) > 16000:
        raise HTTPException(413, "Erinnerungen sind auf 16.000 Zeichen begrenzt.")
    with connection(user["id"]) as db:
        from .mobile_devices import lock as lock_mobile
        lock_mobile(db, user, {'note':'notes','memory':'memory_sync','project':'projects'}[body.kind])
        from .note_receipts import begin, finish
        replay = begin(db, user, body)
        if replay is not None:
            return document_view(replay, user)
        from .memory_lifecycle import lock
        lock(db, body.workspace_id)
        identity = uuid4()
        path = (
            assigned_path(db, body.workspace_id, identity, body.collection or "")
            if body.kind == "note"
            else None
        )
        row = db.execute(
            "INSERT INTO documents(id,workspace_id,author_id,kind,title,body,confirmed,note_path,ai_override,memory_meta) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                identity,
                body.workspace_id,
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
            body.workspace_id,
            "document.changed",
            {"id": str(row["id"]), "kind": body.kind, "revision": 1},
        )
        finish(db, user, body, row)
    return document_view(row, user)


@router.get("/documents/{identity}")
def document_details(identity: UUID, user=Depends(current_user)):
    return public_document(get_document(identity, user))


def get_document(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute("SELECT *,lumen_role(workspace_id) IN ('manager','editor') AS can_write FROM documents WHERE id=%s AND NOT deleted", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Eintrag nicht gefunden.")
    return document_view(row, user)


@router.patch("/documents/{identity}")
def edit_document(identity: UUID, body: Edit, user=Depends(current_user)):
    old = get_document(identity, user)
    access(user, old["workspace_id"], True)
    if old["kind"] == "memory" and len(body.body) > 16000:
        raise HTTPException(413, "Erinnerungen sind auf 16.000 Zeichen begrenzt.")
    with connection(user["id"]) as db:
        from .mobile_devices import lock as lock_mobile
        lock_mobile(db, user, {'note':'notes','memory':'memory_sync','project':'projects'}[old['kind']])
        from .note_receipts import begin, finish
        replay = begin(db, user, body, identity)
        if replay is not None:
            return public_document(document_view(replay, user))
        from .memory_lifecycle import lock
        lock(db, old["workspace_id"])
        path = (
            assigned_path(db, old["workspace_id"], identity, body.collection, old["note_path"])
            if old["kind"] == "note"
            else old["note_path"]
        )
        override = body.ai_override if "ai_override" in body.model_fields_set else body.ai_allowed
        # Older clients submit the full document plus their changed ai_allowed value.
        if body.ai_allowed is not None and body.ai_allowed != old["ai_allowed"]:
            override = body.ai_allowed
        memory_meta = {"kind": body.memory_kind} if body.memory_kind else {}
        if (body.title, body.body) != (old["title"], old["body"]) or (
            body.memory_kind and body.memory_kind != old["memory_meta"].get("kind", "fact")
        ):
            memory_meta.update(automatic=False, verification="")
        row = db.execute(
            "UPDATE documents SET title=%s,body=%s,confirmed=%s,note_path=%s,ai_override=CASE WHEN %s THEN %s ELSE ai_override END,memory_meta=CASE WHEN kind='memory' THEN memory_meta || %s::jsonb ELSE memory_meta END,revision=revision+1,updated=now() WHERE id=%s AND revision=%s AND NOT deleted RETURNING *",
            (body.title, body.body, body.confirmed, path, bool({"ai_override", "ai_allowed"} & body.model_fields_set), override, Jsonb(memory_meta), identity, body.revision),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Inzwischen geändert. Bitte den aktuellen Stand laden.")
        event(
            db,
            row["workspace_id"],
            "document.changed",
            {"id": str(identity), "kind": row["kind"], "revision": row["revision"]},
        )
        finish(db, user, body, row, identity)
    return public_document(document_view(row, user))


@router.delete("/documents/{identity}")
def delete_document(identity: UUID, revision: int, user=Depends(current_user)):
    old = get_document(identity, user)
    access(user, old["workspace_id"], True)
    with connection(user["id"]) as db:
        from .mobile_devices import lock as lock_mobile
        lock_mobile(db, user, {'note':'notes','memory':'memory_sync','project':'projects'}[old['kind']])
        if old["kind"]=="memory":
            from .memory_lifecycle import lock,forget
            lock(db,old["workspace_id"])
        row = db.execute(
            "UPDATE documents SET deleted=true,body=CASE WHEN kind='note' THEN body ELSE '' END,title=CASE WHEN kind='note' THEN title ELSE '' END,memory_meta=CASE WHEN kind='memory' THEN '{}'::jsonb ELSE memory_meta END,revision=revision+1,updated=now() WHERE id=%s AND revision=%s RETURNING *",
            (identity, revision),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Inzwischen geändert.")
        if old["kind"] == "memory":
            forget(db, old["workspace_id"], old)
        event(
            db,
            row["workspace_id"],
            "document.deleted",
            {"id": str(identity), "kind": row["kind"], "revision": row["revision"]},
        )
    return {"ok": True}


@router.get("/events")
def events(after: int = Query(0, ge=0), user=Depends(current_user)):
    with connection(user["id"]) as db:
        # Busy writers must finish before the cursor advances; release partial fences on retry.
        keys = [str(row["id"]) for row in db.execute("SELECT id FROM workspaces ORDER BY id").fetchall()]
        keys += ["project:" + str(row["id"]) for row in db.execute("SELECT id FROM project_collections ORDER BY id").fetchall()]
        for key in keys:
            if not db.execute("SELECT pg_try_advisory_xact_lock_shared(hashtextextended(%s,0)) AS acquired", (key,)).fetchone()["acquired"]:
                raise HTTPException(503, "Ereignisse werden gerade aktualisiert. Bitte erneut versuchen.", headers={"Retry-After": "1"})
        rows = db.execute("SELECT * FROM events WHERE id>%s ORDER BY id LIMIT 200", (after,)).fetchall()
    return [{key: value for key, value in row.items() if key != "workspace_id"} for row in rows]


@router.get("/search")
def search(q: str = Query(min_length=2, max_length=200), user=Depends(current_user)):
    with connection(user["id"]) as db:
        return db.execute(
            """SELECT id,title,kind FROM documents WHERE NOT deleted AND (title ILIKE %s OR body ILIKE %s)
          UNION ALL SELECT id,name AS title,'file' AS kind FROM files WHERE purpose='user' AND current AND NOT trashed AND name ILIKE %s LIMIT 8""",
            ("%" + q + "%", "%" + q + "%", "%" + q + "%"),
        ).fetchall()


@router.get("/documents/{identity}/export")
def export_document(identity: UUID, user=Depends(current_user)):
    from fastapi.responses import Response

    row = get_document(identity, user)
    if row["deleted"]:
        raise HTTPException(404, "Dokument nicht gefunden.")
    name = "Lumen-" + ("Erinnerung-" if row["kind"] == "memory" else "Notiz-") + str(identity) + ".md"
    return Response(
        ("# " + row["title"] + "\n\n" + row["body"] + "\n").encode(),
        media_type="text/markdown",
        headers={
            "Content-Disposition": 'attachment; filename="' + name + '"',
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


class RenameCollection(Collection):
    target: str = Field(min_length=1, max_length=512)

    @field_validator("target")
    @classmethod
    def valid_target(cls, value):
        return Collection(collection=value).collection


@router.patch("/note-collections")
def rename_collection(body: RenameCollection, document_id: UUID | None = None, user=Depends(current_user)):
    workspace = collection_storage(user, body.collection, document_id)
    access(user, workspace, True)
    source, target = body.collection, body.target
    if source == target:
        return {"name": target}
    if target.startswith(source + "/"):
        raise HTTPException(422, "Eine Sammlung kann nicht in sich selbst verschoben werden.")
    from .note_collections_sync import lock

    with connection(user["id"]) as db:
        from .mobile_devices import lock as lock_device
        lock_device(db, user, 'notes')
        from .memory_lifecycle import lock as permission_lock
        permission_lock(db, workspace)
        lock(db, workspace)
        if db.execute("SELECT 1 FROM knowledge_permissions WHERE workspace_id=%s AND allowed IS NOT NULL AND (collection=%s OR starts_with(collection,%s))", (workspace, source, source + "/")).fetchone():
            raise HTTPException(409, "Vor dem Umbenennen die Sammlungsfreigabe entfernen.")
        known = {
            r["name"]
            for r in db.execute(
                "SELECT name FROM note_collections WHERE workspace_id=%s UNION SELECT collection AS name FROM documents WHERE workspace_id=%s AND kind='note' AND NOT deleted",
                (workspace, workspace),
            ).fetchall()
        }
        moved = {name for name in known if name == source or name.startswith(source + "/")}
        if not moved:
            raise HTTPException(409, "Die Sammlung wurde inzwischen geändert. Bitte neu laden.")
        if any(name == target or name.startswith(target + "/") for name in known - moved):
            raise HTTPException(409, "Die Zielsammlung existiert bereits.")
        rows = db.execute(
            "SELECT id,note_path FROM documents WHERE workspace_id=%s AND kind='note' AND NOT deleted AND (collection=%s OR starts_with(collection,%s)) FOR UPDATE",
            (workspace, source, source + "/"),
        ).fetchall()
        for row in rows:
            path = note_path(target + row["note_path"][len(source) :])
            db.execute(
                "UPDATE documents SET note_path=%s,revision=revision+1,updated=now() WHERE id=%s",
                (path, row["id"]),
            )
        for name in moved:
            renamed = Collection(collection=target + name[len(source) :]).collection
            db.execute("DELETE FROM note_collections WHERE workspace_id=%s AND name=%s", (workspace, name))
            db.execute(
                "INSERT INTO note_collections VALUES(%s,%s) ON CONFLICT DO NOTHING", (workspace, renamed)
            )
        event(db, workspace, "collection.renamed", {"from": source, "to": target})
    return {"name": target}


from .note_capture import register as register_note_capture  # noqa: E402 - requires the document types above
register_note_capture(router)
