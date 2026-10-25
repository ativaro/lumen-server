"""Explicit local photo text extraction and a separately confirmed Wissen copy."""

from pathlib import Path
import os
from uuid import UUID, uuid5
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from .auth import current_user
from .content import NoteOptions, assigned_path, event, personal_owner, public_document
from .db import connection
from .photos import ELIGIBLE, original

router = APIRouter(prefix="/api/photos")


def binary():
    return os.getenv("LUMEN_PHOTO_OCR_BIN", "/usr/bin/tesseract")


def ready():
    return Path(binary()).is_file()


@router.get("/text-recognition")
def capabilities(user=Depends(current_user)):
    return {"ready": ready(), "languages": ["deu", "eng"]}


class Request(BaseModel):
    request_id: UUID


@router.get("/{identity}/text")
def latest(identity: UUID, user=Depends(current_user)):
    from .jobs import public_task
    photo = original(identity, user)
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT * FROM tasks WHERE media_file=%s AND data_owner=%s AND kind='photo_ocr' ORDER BY created DESC LIMIT 1",
            (identity, photo["data_owner"]),
        ).fetchone()
    return public_task(row) if row else None


@router.post("/{identity}/text")
def extract(identity: UUID, body: Request, user=Depends(current_user)):
    from .jobs import NewTask, submit, get_task, public_task
    from .desktop_app_tasks import check_reader, read_result

    with connection(user['id']) as db:
        check_reader(db, user)
        photo = original(identity, user)
        task = submit(
            NewTask(
                data_owner=photo["data_owner"],
                kind="photo_ocr",
                media_file=identity,
                prompt="Text aus Foto erkennen: " + photo["name"],
                idempotency_key="photo-ocr:" + str(body.request_id),
            ),
            user, transaction=db,
        )
        result = public_task(get_task(task['id'], user, transaction=db))
        read_result(db, task['id'], user)
        return result


class SaveText(NoteOptions):
    request_id: UUID
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=160000)


@router.post("/text/{task_id}/note")
def save_note(task_id: UUID, body: SaveText, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task = db.execute(
            "SELECT * FROM tasks WHERE id=%s AND kind='photo_ocr' AND state='completed'", (task_id,)
        ).fetchone()
        if not task:
            raise HTTPException(404, "Abgeschlossene Texterkennung nicht gefunden.")
        from .memory_lifecycle import lock

        lock(db, task["data_owner"])
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(task["data_owner"]),))
        identity = uuid5(task_id, str(body.request_id))
        source = db.execute(
            "SELECT * FROM files f WHERE id=%s AND data_owner=%s AND " + ELIGIBLE,
            (task["media_file"], task["data_owner"]),
        ).fetchone()
        if not source:
            raise HTTPException(409, "Die erkannte Fotoversion wurde inzwischen ersetzt oder entfernt.")
        content = (
            body.text.rstrip() + "\n\n---\n\nQuelle: [Foto in Lumen Fotos öffnen]"
            f"(?app=photos&photo={source['id']}) · Dateiversion {source['version']}\n\n"
            f"Lokal erkannt am: {task['updated'].isoformat()} · Tesseract (Deutsch/Englisch). Text vor Übernahme bearbeitbar.\n"
        )
        previous = db.execute("SELECT *,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM documents WHERE id=%s", (identity,)).fetchone()
        if previous:
            # Historical receipts retain their exact saved text and original target.
            import re
            legacy_pattern = re.escape(content).replace(
                re.escape(f"(?app=photos&photo={source['id']})"),
                re.escape('(?app=photos&workspace=') + r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
                + re.escape(f"&photo={source['id']})"),
            )
            if (
                (previous["body"] != content and not re.fullmatch(legacy_pattern, previous['body']))
                or previous["title"] != body.title
                or previous["collection"] != (body.collection or "")
                or previous["deleted"]
            ):
                raise HTTPException(409, "Diese Übernahme wurde bereits mit anderen Daten gespeichert.")
            return public_document(previous)
        destination = personal_owner(user)
        path = assigned_path(db, destination, identity, body.collection or "")
        row = db.execute(
            "INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path,ai_override) VALUES(%s,%s,%s,'note',%s,%s,%s,false) RETURNING *",
            (identity, destination, user["id"], body.title, content, path),
        ).fetchone()
        event(
            db, destination, "document.changed", {"id": str(identity), "kind": "note", "revision": 1}
        )
        return public_document({**row,"can_write":True})
