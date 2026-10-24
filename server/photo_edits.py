"""Immutable photo variants; originals and saved recipes are never overwritten."""

import hashlib
import io
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from .auth import current_user
from .content import event
from .db import connection
from .files import check_folder, check_quota
from .photo_recipe import Recipe
from .photos import ELIGIBLE, original
from .storage import Objects, target

router = APIRouter(prefix="/api/photos")


@router.get("/editing")
def capabilities(user=Depends(current_user)):
    from .photo_edit_models import ready
    from .photo_formats import MIMES

    return {"models_ready": ready(), "input_megapixels": 8, "output_megapixels": 40,
            "working_megapixels": 8, "output_mime": "image/png",
            "advanced_adjustments": ["flip_horizontal", "warmth", "straighten"],
            "supported_mimes": sorted(mime for mime in MIMES if mime.startswith("image/"))}


class Edit(BaseModel):
    request_id: UUID
    recipe: Recipe


@router.post("/{identity}/variants")
def create(identity: UUID, body: Edit, user=Depends(current_user)):
    from .jobs import NewTask, submit, get_task, public_task
    from .desktop_app_tasks import check_reader, read_result

    with connection(user['id']) as db:
        check_reader(db, user)
        photo = original(identity, user)
        task = submit(
            NewTask(
                workspace_id=photo["workspace_id"],
                kind="photo_edit",
                media_file=identity,
                photo_recipe=body.recipe,
                prompt="Bildvariante erstellen: " + photo["name"],
                idempotency_key="photo-edit:" + str(body.request_id),
            ),
            user, transaction=db,
        )
        result = public_task(get_task(task['id'], user, transaction=db))
        read_result(db, task['id'], user)
        return result


@router.get("/{identity}/variants")
def listing(identity: UUID, user=Depends(current_user)):
    photo = original(identity, user)
    with connection(user["id"]) as db:
        return db.execute(
            """WITH RECURSIVE descendants(id,depth) AS (
            SELECT %s::uuid,0 UNION ALL
            SELECT v.file_id,d.depth+1 FROM photo_variants v JOIN descendants d ON v.source_id=d.id
            WHERE v.workspace_id=%s AND d.depth<16)
            SELECT v.file_id,v.source_id,v.task_id,v.recipe,v.created,f.name,f.current,f.trashed FROM photo_variants v
            JOIN descendants d ON d.id=v.file_id
            JOIN files f ON f.id=v.file_id WHERE v.workspace_id=%s
            AND """
            + ELIGIBLE
            + " ORDER BY v.created DESC LIMIT 100",
            (identity, photo["workspace_id"], photo["workspace_id"]),
        ).fetchall()


def output_id(task):
    return uuid5(UUID(str(task["id"])), f"photo-variant:{task['generation']}")


def publish(db, task, processed):
    from .photo_jobs import publish as publish_preview

    content = processed["variant"]
    check_quota(db, task["workspace_id"], len(content))
    source = db.execute(
        "SELECT * FROM files f WHERE f.id=%s AND f.workspace_id=%s AND " + ELIGIBLE + " FOR UPDATE",
        (task["media_file"], task["workspace_id"]),
    ).fetchone()
    if not source:
        raise RuntimeError("Das Ausgangsfoto wurde inzwischen entfernt oder ersetzt.")
    check_folder(db, task["workspace_id"], source["folder_id"])
    identity = output_id(task)
    destination = target(category="photos")
    Objects(destination).put(str(identity), io.BytesIO(content))
    stem = source["name"].rsplit(".", 1)[0][:120] + " – bearbeitet"
    name = stem + ".png"
    for number in range(2, 1002):
        if not db.execute(
            "SELECT 1 FROM files WHERE workspace_id=%s AND folder_id IS NOT DISTINCT FROM %s AND name=%s AND current AND NOT trashed",
            (task["workspace_id"], source["folder_id"], name),
        ).fetchone():
            break
        name = f"{stem} {number}.png"
    else:
        raise RuntimeError("Zu viele gleichnamige Varianten. Bitte vorhandene Varianten umbenennen.")
    db.execute(
        """INSERT INTO files(id,workspace_id,author_id,name,mime,size,sha256,family,
        storage_target,purpose,saved_from,folder_id) VALUES(%s,%s,%s,%s,'image/png',%s,%s,%s,%s,'user',%s,%s)""",
        (
            identity,
            task["workspace_id"],
            task["actor_id"],
            name,
            len(content),
            hashlib.sha256(content).hexdigest(),
            identity,
            destination["id"],
            source["id"],
            source["folder_id"],
        ),
    )
    db.execute(
        "INSERT INTO photo_variants(file_id,workspace_id,source_id,task_id,recipe) VALUES(%s,%s,%s,%s,%s)",
        (
            identity,
            task["workspace_id"],
            source["id"],
            task["id"],
            Jsonb(
                {
                    **task["photo_recipe"],
                    **({"models": processed["models"]} if processed.get("models") else {}),
                }
            ),
        ),
    )
    publish_preview(db, {**task, "media_file": identity}, processed)
    event(db, task["workspace_id"], "file.created", {"id": str(identity)})


def cleanup(identity):
    from .photo_jobs import cleanup as previews

    previews(identity)
    with connection() as db:
        task = db.execute("SELECT id,generation FROM tasks WHERE id=%s", (identity,)).fetchone()
        if task:
            db.execute(
                """INSERT INTO storage_gc(target_id,key) SELECT target_id,key FROM storage_objects o
                WHERE key=%s AND NOT EXISTS(SELECT 1 FROM files f WHERE f.storage_target=o.target_id AND coalesce(f.storage_key,f.id::text)=o.key)
                ON CONFLICT DO NOTHING""",
                (str(output_id(task)),),
            )
