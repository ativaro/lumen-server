"""Discover reads only current, visible originals in the requested workspace."""

from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from .auth import current_user
from .content import access
from .db import connection
from .photos import ELIGIBLE, original, AlbumEdit, Process
from .photo_categories import CATEGORIES

router = APIRouter(prefix="/api/photos/discover")
ANALYZABLE = ELIGIBLE + " AND f.mime NOT LIKE 'video/%%'"


def lock(db, workspace):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(workspace),))


@router.get("")
def overview(user=Depends(current_user)):
    from .photo_analysis import ready, VERSION
    from .photo_previews import ANALYSIS_HISTORY, ANALYSIS_STATE, producer_paused

    with connection(user["id"]) as db:
        counts = db.execute(
            """SELECT count(*) AS total, count(a.file_id) AS analyzed
            FROM files f LEFT JOIN photo_analysis a ON a.file_id=f.id
            WHERE """
            + ANALYZABLE,
        ).fetchone()
        pending = db.execute(
            """SELECT f.id FROM files f WHERE lumen_role(f.workspace_id) IN ('manager','editor') AND """
            + ANALYZABLE
            + """
            AND NOT EXISTS(SELECT 1 FROM photo_analysis a WHERE a.file_id=f.id)
            AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.media_file=f.id AND t.kind='photo_analyze' AND t.state IN ('queued','running'))
            ORDER BY f.created DESC,f.id DESC LIMIT 10""",
        ).fetchall()
        tasks = db.execute(
            """SELECT t.id,t.state,t.error,t.media_file FROM tasks t JOIN files f ON f.id=t.media_file
            WHERE t.kind='photo_analyze' AND """
            + ELIGIBLE
            + """
            ORDER BY t.created DESC,t.id DESC LIMIT 10""",
        ).fetchall()
        automatic = db.execute("""SELECT count(*) AS total,count(*) FILTER(WHERE auto_analysis) AS enabled
            FROM photo_libraries WHERE enabled AND lumen_photo_contains(workspace_id,folder_id)""").fetchone()
        statuses = db.execute("""SELECT status,count(*) AS count FROM (
            SELECT CASE WHEN NOT coalesce(lumen_role(f.workspace_id) IN ('manager','editor'),false) THEN 'read_only'
              ELSE """ + ANALYSIS_STATE + """ END AS status
            FROM files f JOIN photo_libraries library ON library.workspace_id=f.workspace_id
            """ + ANALYSIS_HISTORY + " WHERE " + ANALYZABLE + """
            AND NOT EXISTS(SELECT 1 FROM photo_analysis a WHERE a.file_id=f.id)
            ) remaining GROUP BY status""").fetchall()
        retry = db.execute("""SELECT analysis_task.id,f.id AS media_file,f.name,analysis_task.state,analysis_task.error,
            coalesce(lumen_role(f.workspace_id) IN ('manager','editor'),false) AS can_write
            FROM files f """ + ANALYSIS_HISTORY + " WHERE " + ANALYZABLE + """
            AND NOT EXISTS(SELECT 1 FROM photo_analysis a WHERE a.file_id=f.id)
            AND analysis_task.state IN ('failed','interrupted','cancelled')
            ORDER BY analysis_task.updated DESC,analysis_task.id DESC LIMIT 10""").fetchall()
        categories = db.execute(
            """SELECT c->>'category' AS key,count(*) AS count,
            (array_agg(f.id ORDER BY f.created DESC,f.id DESC))[1] AS cover_id
            FROM photo_analysis a JOIN files f ON f.id=a.file_id
            CROSS JOIN LATERAL jsonb_array_elements(a.categories) c
            WHERE """
            + ELIGIBLE
            + " GROUP BY c->>'category'",
        ).fetchall()
    by_key = {row["key"]: row for row in categories}
    return {
        **counts,
        "ready": ready(),
        "model": VERSION,
        "pending": [row["id"] for row in pending],
        "tasks": tasks,
        "automatic": {**automatic, "paused": producer_paused()},
        "analysis": {**dict.fromkeys(('pending','queued','running','paused','cancelled','retry_waiting','failed','disabled','read_only'), 0),
                     **{row['status']: row['count'] for row in statuses}},
        "retry": retry,
        "categories": [
            dict(
                key=key,
                label=value[0],
                count=by_key.get(key, {}).get("count", 0),
                cover_id=by_key.get(key, {}).get("cover_id"),
            )
            for key, value in CATEGORIES.items()
        ],
    }


@router.post("/analyze/{identity}")
def analyze(identity: UUID, body: Process, user=Depends(current_user)):
    from .jobs import get_task, public_task
    from .photo_previews import analysis_task
    from .photos import processing_original
    from .desktop_app_tasks import check_reader, read_result

    with connection(user['id']) as db:
        check_reader(db, user)
        photo = processing_original(db, identity, user)
        task = analysis_task(db, photo, user, key="photo-analyze:" + str(body.request_id))
        result = public_task(get_task(task['id'], user, transaction=db))
        read_result(db, task['id'], user)
        return result


@router.get("/people")
def people(after: UUID | None = None, merge_from: UUID | None = None, user=Depends(current_user)):
    with connection(user["id"]) as db:
        origin = person(db, merge_from) if merge_from else None
        rows = db.execute(
            """SELECT p.id,p.name,p.revision,lumen_role(p.workspace_id) IN ('manager','editor') AS can_write,count(DISTINCT f.id) AS count,
            (array_agg(f.id ORDER BY f.created DESC,f.id DESC,x.id))[1] AS cover_id,
            (array_agg(to_jsonb(x.box) ORDER BY f.created DESC,f.id DESC,x.id))[1] AS box
            FROM photo_people p JOIN photo_faces x ON x.person_id=p.id
            JOIN files f ON f.id=x.file_id WHERE NOT x.hidden AND """
            + ELIGIBLE
            + (" AND p.workspace_id=%s" if origin else "")
            + (" AND p.id>%s" if after else "")
            + " GROUP BY p.id ORDER BY p.id LIMIT 61",
            ([origin["workspace_id"]] if origin else []) + ([after] if after else []),
        ).fetchall()
    return {"items": rows[:60], "next_cursor": rows[59]["id"] if len(rows) > 60 else None}


def person(db, identity):
    row = db.execute("SELECT * FROM photo_people WHERE id=%s", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Person nicht gefunden.")
    role = db.execute("SELECT lumen_role(%s) AS role", (row["workspace_id"],)).fetchone()["role"]
    if role not in ("manager", "editor"):
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    lock(db, row["workspace_id"])
    row = db.execute("SELECT * FROM photo_people WHERE id=%s FOR UPDATE", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Person nicht gefunden.")
    return row


@router.patch("/people/{identity}")
def rename(identity: UUID, body: AlbumEdit, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = person(db, identity)
        if row["revision"] != body.revision:
            raise HTTPException(409, "Die Person wurde inzwischen geändert. Bitte neu laden.")
        return db.execute(
            "UPDATE photo_people SET name=%s,revision=revision+1 WHERE id=%s RETURNING id,name,revision",
            (body.title, identity),
        ).fetchone()


class Merge(BaseModel):
    target: UUID
    revision: int = Field(ge=1)
    target_revision: int = Field(ge=1)


@router.post("/people/{identity}/merge")
def merge(identity: UUID, body: Merge, user=Depends(current_user)):
    with connection(user["id"]) as db:
        source = person(db, identity)
        target = db.execute(
            "SELECT * FROM photo_people WHERE id=%s AND workspace_id=%s FOR UPDATE",
            (body.target, source["workspace_id"]),
        ).fetchone()
        if not target or body.target == identity:
            raise HTTPException(404, "Zielperson nicht gefunden.")
        if source["revision"] != body.revision or target["revision"] != body.target_revision:
            raise HTTPException(409, "Die Person wurde inzwischen geändert. Bitte neu laden.")
        db.execute("UPDATE photo_faces SET person_id=%s WHERE person_id=%s", (body.target, identity))
        db.execute("DELETE FROM photo_people WHERE id=%s", (identity,))
        db.execute("UPDATE photo_people SET revision=revision+1 WHERE id=%s", (body.target,))
    return {"merged": True}


@router.get("/photo/{identity}")
def annotations(identity: UUID, user=Depends(current_user)):
    original(identity, user)
    with connection(user["id"]) as db:
        analysis = db.execute(
            "SELECT model,categories,analyzed_at,revision FROM photo_analysis WHERE file_id=%s", (identity,)
        ).fetchone()
        faces = db.execute(
            """SELECT x.id,x.person_id,x.box,x.hidden,p.name,p.revision FROM photo_faces x
            JOIN photo_people p ON p.id=x.person_id WHERE x.file_id=%s ORDER BY x.id""",
            (identity,),
        ).fetchall()
    return {"analysis": analysis, "faces": faces}


class Reassign(BaseModel):
    person_id: UUID | None = None
    previous_person: UUID
    revision: int = Field(ge=1)


@router.patch("/faces/{identity}")
def reassign(identity: UUID, body: Reassign, user=Depends(current_user)):
    with connection(user["id"]) as db:
        source = person(db, body.previous_person)
        face = db.execute(
            "SELECT * FROM photo_faces WHERE id=%s AND person_id=%s FOR UPDATE", (identity, source["id"])
        ).fetchone()
        if not face:
            raise HTTPException(409, "Die Zuordnung wurde inzwischen geändert. Bitte neu laden.")
        original(face["file_id"], user, source["workspace_id"])
        if source["revision"] != body.revision:
            raise HTTPException(409, "Die Person wurde inzwischen geändert. Bitte neu laden.")
        target = body.person_id
        if target:
            if not db.execute(
                "SELECT id FROM photo_people WHERE id=%s AND workspace_id=%s",
                (target, source["workspace_id"]),
            ).fetchone():
                raise HTTPException(404, "Zielperson nicht gefunden.")
        else:
            target = uuid4()
            db.execute(
                "INSERT INTO photo_people(id,workspace_id) VALUES(%s,%s)", (target, source["workspace_id"])
            )
        db.execute("UPDATE photo_faces SET person_id=%s WHERE id=%s", (target, identity))
        db.execute("UPDATE photo_people SET revision=revision+1 WHERE id=ANY(%s)", ([target, source["id"]],))
    return {"person_id": target}


class Categories(BaseModel):
    categories: list[str] = Field(max_length=10)
    revision: int = Field(ge=1)


@router.put("/photo/{identity}/categories")
def set_categories(identity: UUID, body: Categories, user=Depends(current_user)):
    photo = original(identity, user)
    access(user, photo["workspace_id"], True)
    if len(set(body.categories)) != len(body.categories) or any(
        key not in CATEGORIES for key in body.categories
    ):
        raise HTTPException(422, "Unbekanntes oder doppeltes Motiv.")
    with connection(user["id"]) as db:
        lock(db, photo["workspace_id"])
        row = db.execute(
            """UPDATE photo_analysis SET categories=%s,revision=revision+1 WHERE file_id=%s AND revision=%s RETURNING revision""",
            (Jsonb([{"category": key, "manual": True} for key in body.categories]), identity, body.revision),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Die Motive wurden inzwischen geändert. Bitte neu laden.")
    return row


class FaceVisibility(BaseModel):
    previous_person: UUID
    revision: int = Field(ge=1)
    hidden: bool


@router.put("/faces/{identity}/visibility")
def face_visibility(identity: UUID, body: FaceVisibility, user=Depends(current_user)):
    with connection(user["id"]) as db:
        source = person(db, body.previous_person)
        face = db.execute(
            "SELECT * FROM photo_faces WHERE id=%s AND person_id=%s FOR UPDATE", (identity, source["id"])
        ).fetchone()
        if not face or source["revision"] != body.revision:
            raise HTTPException(409, "Die Zuordnung wurde inzwischen geändert. Bitte neu laden.")
        original(face["file_id"], user, source["workspace_id"])
        db.execute("UPDATE photo_faces SET hidden=%s WHERE id=%s", (body.hidden, identity))
        db.execute("UPDATE photo_people SET revision=revision+1 WHERE id=%s", (source["id"],))
    return {"hidden": body.hidden}
