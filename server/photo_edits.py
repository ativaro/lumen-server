"""Immutable photo variants; originals and saved recipes are never overwritten."""

from uuid import UUID, uuid5

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from .auth import current_user
from .db import connection
from .photo_recipe import Recipe
from .photos import ELIGIBLE, original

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
                data_owner=photo["data_owner"],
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
            WHERE v.data_owner=%s AND d.depth<16)
            SELECT v.file_id,v.source_id,v.task_id,v.recipe,v.created,f.name,f.current,f.trashed FROM photo_variants v
            JOIN descendants d ON d.id=v.file_id
            JOIN files f ON f.id=v.file_id WHERE v.data_owner=%s
            AND """
            + ELIGIBLE
            + " ORDER BY v.created DESC LIMIT 100",
            (identity, photo["data_owner"], photo["data_owner"]),
        ).fetchall()


def output_id(task):
    return uuid5(UUID(str(task["id"])), f"photo-variant:{task['generation']}")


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
