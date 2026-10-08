from typing import Annotated, Literal
from pathlib import PurePosixPath
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection

router = APIRouter(prefix="/api")


def access(user, workspace, write=False):
    with connection(user["id"]) as db:
        role = db.execute("SELECT lumen_role(%s) AS role", (workspace,)).fetchone()["role"]
    if not role or (write and role == "reader"):
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    return role


def event(db, workspace, kind, payload):
    # Serialize event allocation per workspace so a later committed ID cannot skip an earlier transaction.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(workspace),))
    if kind in ('document.changed','document.deleted') and payload.get('kind') in ('memory', 'note'):
        from .memory_retrieval import revoke
        revoke(workspace)
    db.execute(
        "INSERT INTO events(workspace_id,kind,payload) VALUES (%s,%s,%s)", (workspace, kind, Jsonb(payload))
    )


class Space(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class Member(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    role: Literal["manager", "editor", "reader"]


@router.post("/workspaces")
def create_space(body: Space, user=Depends(current_user)):
    identity = uuid4()
    with connection() as db:
        db.execute(
            "INSERT INTO workspaces(id,title,owner_id,private) VALUES (%s,%s,%s,false)",
            (identity, body.title, user["id"]),
        )
        db.execute("INSERT INTO memberships VALUES (%s,%s,'manager')", (identity, user["id"]))
    return {"id": identity, "title": body.title, "private": False, "role": "manager"}


@router.get("/workspaces/{workspace}/members")
def members(workspace: UUID, user=Depends(current_user)):
    access(user, workspace)
    with connection() as db:
        return db.execute(
            "SELECT u.id,u.name,u.email,m.role FROM memberships m JOIN users u ON u.id=m.user_id WHERE workspace_id=%s",
            (workspace,),
        ).fetchall()


@router.post("/workspaces/{workspace}/members")
def add_member(workspace: UUID, body: Member, user=Depends(current_user)):
    if access(user, workspace) != "manager":
        raise HTTPException(403, "Nur für die Bereichsverwaltung.")
    with connection() as db:
        space = db.execute("SELECT * FROM workspaces WHERE id=%s FOR UPDATE", (workspace,)).fetchone()
        membership = db.execute(
            "SELECT role FROM memberships WHERE workspace_id=%s AND user_id=%s FOR UPDATE",
            (workspace, user["id"]),
        ).fetchone()
        if not membership or membership["role"] != "manager":
            raise HTTPException(403, "Berechtigung inzwischen entzogen.")
        if space["private"]:
            raise HTTPException(400, "Private Bereiche können nicht geteilt werden.")
        target = db.execute(
            "SELECT id FROM users WHERE email=%s AND active", (body.email.lower(),)
        ).fetchone()
        if not target:
            raise HTTPException(404, "Konto nicht gefunden. Zuerst zur Installation einladen.")
        if target["id"] == space["owner_id"] and body.role != "manager":
            raise HTTPException(400, "Die Bereichsverwaltung bleibt erhalten.")
        db.execute(
            "INSERT INTO memberships VALUES (%s,%s,%s) ON CONFLICT(workspace_id,user_id) DO UPDATE SET role=excluded.role",
            (workspace, target["id"], body.role),
        )
    return {"ok": True}


@router.delete("/workspaces/{workspace}/members/{person}")
def remove_member(workspace: UUID, person: UUID, user=Depends(current_user)):
    if access(user, workspace) != "manager":
        raise HTTPException(403, "Nur für die Bereichsverwaltung.")
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(workspace),))
        space = db.execute("SELECT * FROM workspaces WHERE id=%s FOR UPDATE", (workspace,)).fetchone()
        membership = db.execute(
            "SELECT role FROM memberships WHERE workspace_id=%s AND user_id=%s FOR UPDATE",
            (workspace, user["id"]),
        ).fetchone()
        if not membership or membership["role"] != "manager":
            raise HTTPException(403, "Berechtigung inzwischen entzogen.")
        if person == space["owner_id"]:
            raise HTTPException(400, "Der Eigentümer muss im Bereich bleiben.")
        db.execute("DELETE FROM memberships WHERE workspace_id=%s AND user_id=%s", (workspace, person))
        from .memory_retrieval import revoke
        revoke(workspace, person)
    return {"ok": True}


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


@router.get("/note-collections")
def collections(workspace: UUID, user=Depends(current_user)):
    access(user, workspace)
    with connection(user["id"]) as db:
        return db.execute(
            """SELECT name,count(d.id) AS count FROM
            (SELECT name FROM note_collections WHERE workspace_id=%s
             UNION SELECT collection FROM documents WHERE workspace_id=%s AND kind='note' AND NOT deleted) c
            LEFT JOIN documents d ON d.workspace_id=%s AND d.kind='note' AND NOT d.deleted AND d.collection=c.name
            GROUP BY name ORDER BY name""",
            (workspace, workspace, workspace),
        ).fetchall()


@router.post("/note-collections")
def create_collection(body: Collection, workspace: UUID, user=Depends(current_user)):
    access(user, workspace, True)
    with connection(user["id"]) as db:
        from .note_collections_sync import lock

        lock(db, workspace)
        db.execute(
            "INSERT INTO note_collections VALUES(%s,%s) ON CONFLICT DO NOTHING", (workspace, body.collection)
        )
    return {"name": body.collection}


@router.delete("/note-collections")
def delete_collection(body: Collection, workspace: UUID, user=Depends(current_user)):
    access(user, workspace, True)
    with connection(user["id"]) as db:
        from .note_collections_sync import lock

        lock(db, workspace)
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


class Document(NoteOptions):
    workspace_id: UUID
    kind: Literal["note", "memory", "project"] = "note"
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=200000)
    confirmed: bool = False


class Edit(NoteOptions):
    revision: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=200000)
    confirmed: bool = False


@router.get("/documents")
def documents(
    workspace: UUID,
    kind: Literal["note", "memory", "project"] = "note",
    q: str = Query("", max_length=200),
    user=Depends(current_user),
    collection: Annotated[str | None, Query(max_length=512)] = None,
    ai_only: bool = False,
    offset: Annotated[int, Query(ge=0, le=5000)] = 0,
):
    access(user, workspace)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT * FROM documents WHERE workspace_id=%s AND kind=%s AND NOT deleted AND (title ILIKE %s OR body ILIKE %s) AND (%s::text IS NULL OR collection=%s) AND (NOT %s OR ai_allowed) ORDER BY updated DESC,id LIMIT 100 OFFSET %s",
            (workspace, kind, "%" + q + "%", "%" + q + "%", collection, collection, ai_only, offset),
        ).fetchall()


@router.post("/documents")
def create_document(body: Document, user=Depends(current_user)):
    access(user, body.workspace_id, True)
    if body.kind == "memory" and len(body.body) > 16000:
        raise HTTPException(413, "Erinnerungen sind auf 16.000 Zeichen begrenzt.")
    with connection(user["id"]) as db:
        identity = uuid4()
        path = (
            assigned_path(db, body.workspace_id, identity, body.collection or "")
            if body.kind == "note"
            else None
        )
        row = db.execute(
            "INSERT INTO documents(id,workspace_id,author_id,kind,title,body,confirmed,note_path,ai_allowed) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                identity,
                body.workspace_id,
                user["id"],
                body.kind,
                body.title,
                body.body,
                body.confirmed,
                path,
                bool(body.ai_allowed),
            ),
        ).fetchone()
        event(
            db,
            body.workspace_id,
            "document.changed",
            {"id": str(row["id"]), "kind": body.kind, "revision": 1},
        )
    return row


@router.get("/documents/{identity}")
def get_document(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM documents WHERE id=%s AND NOT deleted", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Eintrag nicht gefunden.")
    return row


@router.patch("/documents/{identity}")
def edit_document(identity: UUID, body: Edit, user=Depends(current_user)):
    old = get_document(identity, user)
    access(user, old["workspace_id"], True)
    if old["kind"] == "memory" and len(body.body) > 16000:
        raise HTTPException(413, "Erinnerungen sind auf 16.000 Zeichen begrenzt.")
    with connection(user["id"]) as db:
        if old["kind"]=="memory":
            from .memory_lifecycle import lock
            lock(db,old["workspace_id"])
        path = (
            assigned_path(db, old["workspace_id"], identity, body.collection, old["note_path"])
            if old["kind"] == "note"
            else old["note_path"]
        )
        row = db.execute(
            "UPDATE documents SET title=%s,body=%s,confirmed=%s,note_path=%s,ai_allowed=COALESCE(%s,ai_allowed),memory_meta=CASE WHEN kind='memory' THEN memory_meta || '{\"automatic\":false,\"verification\":\"\"}'::jsonb ELSE memory_meta END,revision=revision+1,updated=now() WHERE id=%s AND revision=%s AND NOT deleted RETURNING *",
            (body.title, body.body, body.confirmed, path, body.ai_allowed, identity, body.revision),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Inzwischen geändert. Bitte den aktuellen Stand laden.")
        event(
            db,
            row["workspace_id"],
            "document.changed",
            {"id": str(identity), "kind": row["kind"], "revision": row["revision"]},
        )
    return row


@router.delete("/documents/{identity}")
def delete_document(identity: UUID, revision: int, user=Depends(current_user)):
    old = get_document(identity, user)
    access(user, old["workspace_id"], True)
    with connection(user["id"]) as db:
        if old["kind"]=="memory":
            from .memory_lifecycle import lock,forget
            lock(db,old["workspace_id"])
        row = db.execute(
            "UPDATE documents SET deleted=true,body='',title='',memory_meta=CASE WHEN kind='memory' THEN '{}'::jsonb ELSE memory_meta END,revision=revision+1,updated=now() WHERE id=%s AND revision=%s RETURNING *",
            (identity, revision),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Inzwischen geändert.")
        if old["kind"]=="memory":forget(db,old["workspace_id"],old)
        event(
            db,
            row["workspace_id"],
            "document.deleted",
            {"id": str(identity), "kind": row["kind"], "revision": row["revision"]},
        )
    return {"ok": True}


@router.get("/events")
def events(workspace: UUID, after: int = Query(0, ge=0), user=Depends(current_user)):
    access(user, workspace)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT * FROM events WHERE workspace_id=%s AND id>%s ORDER BY id LIMIT 200", (workspace, after)
        ).fetchall()


@router.get("/search")
def search(workspace: UUID, q: str = Query(min_length=2, max_length=200), user=Depends(current_user)):
    access(user, workspace)
    with connection(user["id"]) as db:
        return db.execute(
            """SELECT id,title,kind FROM documents WHERE workspace_id=%s AND NOT deleted AND (title ILIKE %s OR body ILIKE %s)
          UNION ALL SELECT id,name AS title,'file' AS kind FROM files WHERE workspace_id=%s AND purpose='user' AND current AND NOT trashed AND name ILIKE %s LIMIT 8""",
            (workspace, "%" + q + "%", "%" + q + "%", workspace, "%" + q + "%"),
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
def rename_collection(body: RenameCollection, workspace: UUID, user=Depends(current_user)):
    access(user, workspace, True)
    source, target = body.collection, body.target
    if source == target:
        return {"name": target}
    if target.startswith(source + "/"):
        raise HTTPException(422, "Eine Sammlung kann nicht in sich selbst verschoben werden.")
    from .note_collections_sync import lock

    with connection(user["id"]) as db:
        lock(db, workspace)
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
