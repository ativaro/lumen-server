"""Immutable photo variants; originals and saved recipes are never overwritten."""

from uuid import UUID, uuid5


from .db import connection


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
