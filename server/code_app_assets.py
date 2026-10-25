"""Bounded app history and explicit test examples, on configured application storage."""

import hashlib
import io
import json
from uuid import UUID, uuid5
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .db import connection
from .code_app_drafts import app, Value
from .code_app_checks import cases
from .storage import Objects, target
from .context import ContextRef

router = APIRouter(prefix="/api/code-library")


class AppSource(ContextRef):
    model_config = ConfigDict(extra="forbid")


@router.post("/{identity}/app-source")
def app_source(identity: UUID, body: AppSource, user=Depends(current_user)):
    from .code_block_runs import source
    from .code_app_access import request
    from .code_project_results import current_reader
    from .code_project_runs import source_permissions

    with connection(user["id"]) as db, request(db, user) as actor:
        current_reader(db, user)
        app(db, identity)
        source_permissions(db, actor, [body.model_dump(mode='json')])
        value = source(db, body.model_dump(mode="json"), actor)
        if len(value["text"]) > 20000:
            raise HTTPException(413, "Für ein App-Eingabefeld höchstens 20.000 Zeichen verwenden.")
        current_reader(db, user)
        source_permissions(db, actor, [body.model_dump(mode='json')])
        return dict(title=value["title"], text=value["text"])


def read(row):
    with Objects(target(row["storage_target"])).open(row["object_key"]) as source:
        raw = source.read(row["size"] + 1)
    if len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise HTTPException(409, "Die gespeicherte Fassung konnte nicht verifiziert werden.")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(409, "Die gespeicherte Fassung ist beschädigt.") from None


def write(db, item, kind, revision, value, user):
    raw = json.dumps(value, ensure_ascii=False).encode()
    if len(raw) > 1500000:
        raise HTTPException(413, "Die App-Fassung ist zu groß.")
    destination = target(category="app_data")
    identity = uuid5(
        UUID(str(item["id"])), kind + ":" + str(revision) + ":" + hashlib.sha256(raw).hexdigest()
    )
    key = str(identity)
    Objects(destination).put(key, io.BytesIO(raw))
    db.execute(
        """INSERT INTO code_app_assets(id,entry_id,owner_id,kind,revision,storage_target,object_key,size,sha256)
      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            identity,
            item["id"],
            user["id"],
            kind,
            revision,
            destination["id"],
            key,
            len(raw),
            hashlib.sha256(raw).hexdigest(),
        ),
    )
    keep = 10 if kind == "version" else 1
    removed = db.execute(
        """DELETE FROM code_app_assets WHERE entry_id=%s AND kind=%s AND id NOT IN
      (SELECT id FROM code_app_assets WHERE entry_id=%s AND kind=%s ORDER BY revision DESC LIMIT %s)
      RETURNING storage_target,object_key""",
        (item["id"], kind, item["id"], kind, keep),
    ).fetchall()
    for row in removed:
        db.execute(
            "INSERT INTO storage_gc(target_id,key) VALUES(%s,%s) ON CONFLICT DO NOTHING",
            (row["storage_target"], row["object_key"]),
        )


def remember(db, item, user):
    if not item["definition"].get("html", "").strip():
        return
    if db.execute(
        "SELECT 1 FROM code_app_assets WHERE entry_id=%s AND kind='version' AND revision=%s",
        (item["id"], item["revision"]),
    ).fetchone():
        return
    write(
        db,
        item,
        "version",
        item["revision"],
        dict(title=item["title"], description=item["description"], html=item["definition"]["html"]),
        user,
    )


@router.get("/{identity}/app-versions")
def versions(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        app(db, identity)
        return db.execute(
            "SELECT revision,created FROM code_app_assets WHERE entry_id=%s AND kind='version' ORDER BY revision DESC",
            (identity,),
        ).fetchall()


@router.get("/{identity}/app-versions/{revision}")
def version(identity: UUID, revision: int, user=Depends(current_user)):
    with connection(user["id"]) as db:
        app(db, identity)
        row = db.execute(
            "SELECT * FROM code_app_assets WHERE entry_id=%s AND kind='version' AND revision=%s",
            (identity, revision),
        ).fetchone()
        if not row:
            raise HTTPException(404, "App-Fassung nicht gefunden.")
        try:
            return Value.model_validate(read(row)).model_dump()
        except ValueError:
            raise HTTPException(409, "Die gespeicherte Fassung ist beschädigt.") from None


@router.get("/{identity}/app-tests")
def tests(identity: UUID, user=Depends(current_user)):
    from .code_project_results import current_reader
    with connection(user["id"]) as db:
        current_reader(db, user)
        app(db, identity)
        row = db.execute(
            "SELECT * FROM code_app_assets WHERE entry_id=%s AND kind='tests' ORDER BY revision DESC LIMIT 1",
            (identity,),
        ).fetchone()
        try:
            value = (
                dict(revision=row["revision"], cases=cases(read(row))) if row else dict(revision=0, cases=[])
            )
            current_reader(db, user)
            return value
        except ValueError:
            raise HTTPException(409, "Die gespeicherten Prüfbeispiele sind beschädigt.") from None


class Examples(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    cases: list = Field(max_length=5)


@router.put("/{identity}/app-tests")
def save_tests(identity: UUID, body: Examples, user=Depends(current_user)):
    from .code_app_access import request
    from .code_project_results import current_reader
    try:
        checked = cases(body.cases)
    except ValueError as error:
        raise HTTPException(422, str(error))
    with connection(user["id"]) as db, request(db, user):
        current_reader(db, user)
        item = app(db, identity, True)
        row = db.execute(
            "SELECT revision FROM code_app_assets WHERE entry_id=%s AND kind='tests' ORDER BY revision DESC LIMIT 1",
            (identity,),
        ).fetchone()
        if (row["revision"] if row else 0) != body.revision:
            raise HTTPException(409, "Prüfbeispiele inzwischen geändert. Bitte neu laden.")
        write(db, item, "tests", body.revision + 1, checked, user)
        current_reader(db, user)
        return dict(revision=body.revision + 1, cases=checked)
