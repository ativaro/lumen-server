"""An authorized photo view of existing immutable Drive originals."""

import os
from datetime import date
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator
from .auth import current_user
from .content import personal_owner
from .db import connection
from .files import _download, _read_file, public_file
from .photo_formats import FORMATS, MIMES, SQL_MIMES

router = APIRouter(prefix="/api/photos")
CATALOG = f"f.purpose='user' AND f.current AND f.mime IN ({SQL_MIMES}) AND lumen_photo_contains(f.data_owner,f.folder_id)"
ELIGIBLE = CATALOG + " AND NOT f.trashed"
CAPTURE_DAY = "CASE WHEN left(p.metadata->>'captured_local',10) ~ '^[0-9]{4}[:-][0-9]{2}[:-][0-9]{2}$' AND pg_input_is_valid(replace(left(p.metadata->>'captured_local',10),':','-'),'date') THEN replace(left(p.metadata->>'captured_local',10),':','-')::date END"
# Pictus quality/tidy.go burstKey: same second, source folder, dimensions and camera.
SERIES = """CASE WHEN p.metadata->>'captured_local' ~ '^[0-9]{4}[:-][0-9]{2}[:-][0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}$'
 AND pg_input_is_valid(replace(left(p.metadata->>'captured_local',10),':','-') || substring(p.metadata->>'captured_local',11),'timestamp')
 THEN md5(jsonb_build_array(f.storage_target,f.folder_id,
 replace(left(p.metadata->>'captured_local',10),':','-') || replace(substring(p.metadata->>'captured_local',11),'T',' '),
 p.width,p.height,coalesce(p.metadata->>'make',''),coalesce(p.metadata->>'model',''))::text) END"""
PLACE = "floor((p.metadata->>'latitude')::numeric * 10)::int::text || ':' || floor((p.metadata->>'longitude')::numeric * 10)::int::text"
PROJECTION = """SELECT f.id,lumen_data_role(f.data_owner) IN ('manager','editor') AS can_write,f.name,f.mime,f.size,f.created,f.version,f.family,f.revision,f.folder_id,f.trashed,
 EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family) AS favorite,
 p.width,p.height,p.metadata,p.processed_at,
 (p.thumbnail_id IS NOT NULL) AS ready, NULL::json AS task
 FROM files f LEFT JOIN photos p ON p.file_id=f.id"""


def with_photo_details(db, rows):
    if not rows:
        return rows
    ids = [row['id'] for row in rows]
    # Read the authorized task set once, rather than rescanning it for each tile.
    status = db.execute("""WITH candidates AS MATERIALIZED (
        SELECT id,media_file,photo_import_id,kind,state,error,created FROM tasks
        WHERE (media_file=ANY(%s::uuid[]) AND kind IN ('photo_process','photo_analyze','photo_ocr'))
        OR (kind='photo_import' AND photo_import_id IN (
          SELECT import_id FROM photo_import_items WHERE file_id=ANY(%s::uuid[])))
      ) SELECT DISTINCT ON (f.id) f.id AS file_id,t.id,t.state,t.error
      FROM unnest(%s::uuid[]) f(id) JOIN candidates t
      ON (t.media_file=f.id AND t.kind IN ('photo_process','photo_analyze','photo_ocr'))
      OR (t.kind='photo_import' AND EXISTS(SELECT 1 FROM photo_import_items i
          WHERE i.file_id=f.id AND i.import_id=t.photo_import_id))
      ORDER BY f.id,(t.state IN ('queued','running','paused','pause_requested')) DESC,t.created DESC,t.id DESC""",
      (ids, ids, ids)).fetchall()
    tasks = {row['file_id']: {key: row[key] for key in ('id', 'state', 'error')} for row in status}
    for row in rows:
        row['task'] = tasks.get(row['id'])
        row["live_video_id"] = None
    stills = [row for row in rows if row["mime"] in ("image/jpeg", "image/heic", "image/heif")]
    if stills:
        # Materialize authorized movies once; a correlated lookup rescans the folder per still.
        pairs = db.execute("""WITH movies AS MATERIALIZED (
          SELECT id,data_owner,folder_id,name,created FROM files
          WHERE folder_id=ANY(%s::uuid[]) AND current AND NOT trashed
          AND purpose='user' AND mime='video/quicktime'
        ) SELECT DISTINCT ON (f.id) f.id,v.id AS video_id FROM files f JOIN movies v
          ON v.data_owner=f.data_owner AND v.folder_id=f.folder_id
          AND lower(v.name)=lower(regexp_replace(f.name,'[.][^.]+$','')) || '.mov'
        WHERE f.id=ANY(%s::uuid[]) AND f.mime IN ('image/jpeg','image/heic','image/heif')
        ORDER BY f.id,v.created DESC,v.id DESC""",
        ([row["folder_id"] for row in stills], [row["id"] for row in stills])).fetchall()
        videos = {pair["id"]: pair["video_id"] for pair in pairs}
        for row in stills:
            row["live_video_id"] = videos.get(row["id"])
    return rows


def binary():
    return os.getenv("LUMEN_PHOTO_BIN", "/usr/local/bin/lumen-media")


def ready():
    return Path(binary()).is_file() and os.access(binary(), os.X_OK)


@router.get("/formats")
def formats(user=Depends(current_user)):
    return {"accept": ",".join(FORMATS), "formats": [
        {"extension": ext, "mime": mime, "kind": "video" if mime.startswith("video/") else "image"}
        for ext, mime in FORMATS.items()
    ]}


def original(identity, user, owner=None):
    with connection(user["id"]) as db:
        return _original(db, identity, user, owner)


def _original(db, identity, user, owner=None):
    row = _read_file(db, identity, user)[0]
    if (
        row["purpose"] != "user"
        or not row["current"]
        or row["trashed"]
        or row["mime"] not in MIMES
        or (owner is not None and row["data_owner"] != owner)
    ):
        raise HTTPException(404, "Dieses Foto ist nicht mehr in Lumen Drive verfügbar.")
    if not db.execute("SELECT lumen_photo_contains(%s,%s) AS allowed", (row["data_owner"], row["folder_id"])).fetchone()["allowed"]:
        raise HTTPException(404, "Dieses Bild liegt außerhalb der Fotobibliothek. Bitte in Lumen Reader öffnen.")
    return row


@router.get("")
def library(
    q: str = Query(default="", max_length=200),
    after: UUID | None = None,
    limit: int = Query(default=60, ge=1, le=100),
    year: int | None = Query(default=None, ge=1, le=9999),
    anniversary: date | None = None,
    undated: bool = False,
    digest: str | None = Query(default=None, pattern=r"^[a-f0-9]{64}$"),
    series: str | None = Query(default=None, pattern=r"^[a-f0-9]{32}$"),
    favorites: bool = False,
    trash: bool = False,
    album: UUID | None = None,
    person: UUID | None = None,
    category: str | None = Query(default=None, max_length=30),
    place: str | None = Query(default=None, pattern=r"^-?\d{1,4}:-?\d{1,4}$"),
    user=Depends(current_user),
):
    owner = None
    from .photo_categories import CATEGORIES
    if category is not None and category not in CATEGORIES:
        raise HTTPException(422, "Unbekanntes Motiv.")
    with connection(user["id"]) as db:
        if album:
            get_album(db, album, owner)
        anchor = None
        if after:
            anchor = db.execute(
                "SELECT created,id FROM files WHERE id=%s AND (%s::lumen_data_owner IS NULL OR data_owner=%s)", (after, owner, owner)
            ).fetchone()
            if not anchor:
                raise HTTPException(404, "Die Fotoauswahl ist nicht mehr verfügbar. Bitte neu laden.")
        cursor = " AND (f.created,f.id)<(%s,%s)" if anchor else ""
        args = [owner, owner, "%" + q + "%"]
        if anchor:
            args.extend([anchor["created"], anchor["id"]])
        filters = " AND f.trashed=%s"
        args.append(trash)
        if year:
            filters += " AND extract(year FROM (" + CAPTURE_DAY + "))=%s"
            args.append(year)
        if anniversary:
            filters += " AND to_char(("+CAPTURE_DAY+"),'MM-DD')=to_char(%s::date,'MM-DD') AND extract(year FROM ("+CAPTURE_DAY+"))<%s"
            args.extend([anniversary, anniversary.year])
        if undated:
            filters += " AND ("+CAPTURE_DAY+") IS NULL"
        if digest:
            filters += " AND f.sha256=%s"
            args.append(digest)
        if series:
            filters += " AND (" + SERIES + ")=%s"
            args.append(series)
        if favorites:
            filters += " AND EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family)"
        if album:
            filters += " AND EXISTS(SELECT 1 FROM photo_album_items a WHERE a.album_id=%s AND a.family=f.family AND a.data_owner=f.data_owner)"
            args.append(album)
        if person:
            filters += " AND EXISTS(SELECT 1 FROM photo_faces x WHERE x.file_id=f.id AND x.person_id=%s AND NOT x.hidden AND x.data_owner=f.data_owner)"
            args.append(person)
        if category:
            filters += " AND EXISTS(SELECT 1 FROM photo_analysis a CROSS JOIN LATERAL jsonb_array_elements(a.categories) c WHERE a.file_id=f.id AND c->>'category'=%s)"
            args.append(category)
        if place:
            filters += " AND (" + PLACE + ")=%s"
            args.append(place)
        rows = db.execute(
            PROJECTION
            + " WHERE (%s::lumen_data_owner IS NULL OR f.data_owner=%s) AND (f.name || ' ' || coalesce((SELECT l.caption FROM photo_labels l WHERE l.family=f.family),'')) ILIKE %s AND "
            + CATALOG
            + cursor
            + filters
            + " ORDER BY f.created DESC,f.id DESC LIMIT %s",
            (*args, limit + 1),
        ).fetchall()
        with_photo_details(db, rows[:limit])
    return {
        "items": rows[:limit],
        "next_cursor": str(rows[limit - 1]["id"]) if len(rows) > limit else None,
        "processor_ready": ready(),
    }


def get_album(db, identity, owner=None, write=False):
    row = db.execute("SELECT * FROM photo_albums WHERE id=%s", (identity,)).fetchone()
    if not row or (owner is not None and row["data_owner"] != owner):
        raise HTTPException(404, "Album nicht gefunden.")
    if write and db.execute("SELECT lumen_data_role(%s) AS role", (row["data_owner"],)).fetchone()["role"] not in ("manager", "editor"):
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    if write:
        row = db.execute("SELECT * FROM photo_albums WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if not row:
            raise HTTPException(404, "Album nicht gefunden.")
    return row


@router.get("/collections")
def collections(user=Depends(current_user)):
    with connection(user["id"]) as db:
        return db.execute("""SELECT count(*) FILTER(WHERE NOT f.trashed) AS library,
          count(*) FILTER(WHERE f.trashed) AS trash,
          count(*) FILTER(WHERE NOT f.trashed AND EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family)) AS favorites
          FROM files f WHERE """ + CATALOG).fetchone()


ALBUM_SUMMARY = """SELECT a.*,lumen_data_role(a.data_owner) IN ('manager','editor') AS can_write,
 (SELECT count(*) FROM photo_album_items m JOIN files f ON f.family=m.family AND f.data_owner=m.data_owner
  WHERE m.album_id=a.id AND """ + ELIGIBLE + """) AS count,
 ARRAY(SELECT f.id FROM photo_album_items m JOIN files f ON f.family=m.family AND f.data_owner=m.data_owner
  JOIN photos p ON p.file_id=f.id WHERE m.album_id=a.id AND """ + ELIGIBLE + """
  ORDER BY f.created DESC,f.id DESC LIMIT 4) AS covers FROM photo_albums a"""


@router.get("/albums")
def albums(after: UUID | None = None, user=Depends(current_user)):
    owner = None
    with connection(user["id"]) as db:
        anchor = get_album(db, after, owner) if after else None
        rows = db.execute(ALBUM_SUMMARY + " WHERE (%s::lumen_data_owner IS NULL OR a.data_owner=%s)" +
            (" AND (a.created,a.id)<(%s,%s)" if anchor else "") + " ORDER BY a.created DESC,a.id DESC LIMIT 61",
            (owner, owner, anchor["created"], anchor["id"]) if anchor else (owner, owner)).fetchall()
    return {"items": [public_file(row) for row in rows[:60]], "next_cursor": str(rows[59]["id"]) if len(rows)>60 else None}


class AlbumName(BaseModel):
    title: str = Field(min_length=1, max_length=200)

    @field_validator("title")
    @classmethod
    def valid_title(cls, value):
        value = value.strip()
        if not value or any(ord(c)<32 for c in value):
            raise ValueError("Ungültiger Name")
        return value


class AlbumEdit(AlbumName):
    revision: int = Field(ge=1)


@router.post("/albums")
def new_album(body: AlbumName, user=Depends(current_user)):
    owner = personal_owner(user)
    with connection(user["id"]) as db:
        return public_file({**db.execute("INSERT INTO photo_albums(id,data_owner,title) VALUES(%s,%s,%s) RETURNING *", (uuid4(), owner, body.title)).fetchone(), "can_write": True})


@router.get("/albums/{identity}")
def album_detail(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        get_album(db, identity)
        return public_file(db.execute(ALBUM_SUMMARY + " WHERE a.id=%s", (identity,)).fetchone())


@router.patch("/albums/{identity}")
def rename_album(identity: UUID, body: AlbumEdit, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = get_album(db, identity, write=True)
        if row["revision"] != body.revision:
            raise HTTPException(409, "Das Album wurde inzwischen geändert. Bitte neu laden.")
        return public_file({**db.execute("UPDATE photo_albums SET title=%s,revision=revision+1 WHERE id=%s RETURNING *", (body.title, identity)).fetchone(), "can_write": True})


@router.delete("/albums/{identity}")
def delete_album(identity: UUID, revision: int = Query(ge=1), user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = get_album(db, identity, write=True)
        if row["revision"] != revision:
            raise HTTPException(409, "Das Album wurde inzwischen geändert. Bitte neu laden.")
        db.execute("DELETE FROM photo_albums WHERE id=%s", (identity,))
    return {"deleted": True}


class AlbumItems(BaseModel):
    files: list[UUID] = Field(min_length=1, max_length=200)
    remove: bool = False


@router.put("/albums/{identity}/items")
def album_items(identity: UUID, body: AlbumItems, user=Depends(current_user)):
    with connection(user["id"]) as db:
        get_album(db, identity, write=True)
        rows = db.execute("SELECT f.id,f.family,f.data_owner FROM files f WHERE f.id=ANY(%s) AND " + ELIGIBLE,
            (body.files,)).fetchall()
        if len(rows) != len(set(body.files)):
            raise HTTPException(404, "Ein Foto ist nicht mehr verfügbar.")
        changed = 0
        for row in rows:
            if body.remove:
                changed += db.execute("DELETE FROM photo_album_items WHERE album_id=%s AND family=%s", (identity, row["family"])).rowcount
            else:
                changed += db.execute("INSERT INTO photo_album_items(album_id,data_owner,family,source_id) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (identity, row["data_owner"], row["family"], row["id"])).rowcount
        if changed:
            db.execute("UPDATE photo_albums SET revision=revision+1 WHERE id=%s", (identity,))
    return {"updated": True}


@router.get("/places")
def places(after: str | None = Query(default=None, max_length=20), user=Depends(current_user)):
    with connection(user["id"]) as db:
        rows = db.execute("""WITH located AS (SELECT f.id, p.metadata, """ + PLACE + """ AS place
            FROM files f JOIN photos p ON p.file_id=f.id WHERE """ + ELIGIBLE + """
            AND jsonb_typeof(p.metadata->'latitude')='number' AND jsonb_typeof(p.metadata->'longitude')='number'
            AND (p.metadata->>'latitude')::numeric BETWEEN -90 AND 90
            AND (p.metadata->>'longitude')::numeric BETWEEN -180 AND 180)
            SELECT place AS id,count(*) AS count,avg((metadata->>'latitude')::float) AS latitude,
            avg((metadata->>'longitude')::float) AS longitude,(array_agg(id ORDER BY id))[1] AS cover_id
            FROM located WHERE (%s::text IS NULL OR place>%s) GROUP BY place ORDER BY place LIMIT 101""",
            (after, after)).fetchall()
    from .photo_places import nearby

    return {"items": [{**row, "locality": nearby(row["latitude"], row["longitude"])} for row in rows[:100]], "next_cursor": rows[99]["id"] if len(rows)>100 else None}


@router.get('/thumbnails')
def thumbnails(request: Request, ids: list[UUID] = Query(min_length=1, max_length=32), user=Depends(current_user)):
    if len(set(ids)) != len(ids):
        raise HTTPException(422, 'Bitte jedes Foto nur einmal auswählen.')
    from .photo_batches import response
    return response(ids, request, user)


@router.get("/{identity}")
def detail(identity: UUID, user=Depends(current_user)):
    original(identity, user)
    with connection(user["id"]) as db:
        row = db.execute(PROJECTION + " WHERE f.id=%s AND " + ELIGIBLE, (identity,)).fetchone()
        if row:
            with_photo_details(db, [row])
    if not row:
        raise HTTPException(404, "Dieses Foto ist nicht mehr in Lumen Drive verfügbar.")
    return {**row, "processor_ready": ready()}


class Process(BaseModel):
    request_id: UUID


class Prepare(BaseModel):
    revision: int = Field(ge=1)


def processing_original(db, identity, user, revision=None):
    photo = original(identity, user)
    if not photo["can_write"]:
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-user:" + str(user["id"]),))
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-space:" + str(photo["data_owner"]),))
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-owner:" + str(photo["data_owner"]),))
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(photo["data_owner"]),))
    photo = db.execute(
        "SELECT f.*,lumen_data_role(f.data_owner) IN ('manager','editor') AS can_write FROM files f WHERE f.id=%s AND f.data_owner=%s AND " + ELIGIBLE + " FOR SHARE OF f",
        (identity, photo["data_owner"]),
    ).fetchone()
    if not photo:
        raise HTTPException(404, "Dieses Foto ist nicht mehr in Lumen Drive verfügbar.")
    if not photo["can_write"]:
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    if revision is not None and photo["revision"] != revision:
        raise HTTPException(409, "Das Foto wurde inzwischen geändert. Bitte neu laden.")
    return photo


def preview_task(db, identity, *, active_only=False):
    return db.execute(
        """SELECT t.* FROM tasks t WHERE
          ((t.media_file=%s AND t.kind IN ('photo_process','photo_analyze','photo_ocr'))
           OR (t.kind='photo_import' AND EXISTS(SELECT 1 FROM photo_import_items i
             WHERE i.file_id=%s AND i.import_id=t.photo_import_id)))"""
        + (" AND t.state IN ('queued','running','paused','pause_requested')" if active_only else "")
        + " ORDER BY (t.state IN ('queued','running','paused','pause_requested')) DESC,t.created DESC,t.id DESC LIMIT 1",
        (identity, identity),
    ).fetchone()


def submit_preview(db, photo, user, *, key, background=False, active_only=False, reuse=True):
    from .jobs import NewTask, submit

    task = preview_task(db, photo["id"], active_only=active_only) if reuse else None
    return task or submit(NewTask(
        data_owner=photo["data_owner"], kind="photo_process",
        prompt="Fotovorschau erstellen: " + photo["name"], media_file=photo["id"],
        idempotency_key=key, photo_background=background,
    ), user, transaction=db)


@router.post("/{identity}/prepare")
def prepare(identity: UUID, body: Prepare, user=Depends(current_user)):
    with connection(user["id"]) as db:
        photo = processing_original(db, identity, user, body.revision)
        if db.execute("SELECT 1 FROM photos WHERE file_id=%s", (identity,)).fetchone():
            return {"ready": True, "task": None}
        task = submit_preview(db, photo, user, key="photo-prepare-v1:" + str(identity))
        return {"ready": False, "task": {key: task[key] for key in ("id", "state", "error")}}


@router.post("/{identity}/process")
def start(identity: UUID, body: Process, user=Depends(current_user)):
    from .jobs import get_task, public_task
    from .desktop_app_tasks import check_reader, read_result

    with connection(user["id"]) as db:
        check_reader(db, user)
        photo = processing_original(db, identity, user)
        replay = db.execute(
            "SELECT 1 FROM tasks WHERE actor_id=%s AND idempotency_key=%s",
            (user["id"], "photo:" + str(body.request_id)),
        ).fetchone()
        task = submit_preview(db, photo, user, key="photo:" + str(body.request_id), active_only=True, reuse=not replay)
        result = public_task(get_task(task['id'], user, transaction=db))
        read_result(db, task['id'], user)
        return result


@router.get("/{identity}/{kind}")
def preview(identity: UUID, kind: Literal["thumbnail", "preview", "playback"], request: Request, user=Depends(current_user)):
    with connection(user["id"]) as db:
        _original(db, identity, user)
        row = db.execute(
            "SELECT thumbnail_id,preview_id,metadata FROM photos WHERE file_id=%s", (identity,)
        ).fetchone()
        variant_id = (row['metadata'].get('playback_id') if kind == 'playback' else row[kind + '_id']) if row else None
        if not variant_id:
            raise HTTPException(404, "Für dieses Foto wurde noch keine Vorschau erstellt.")
        # Authenticate both original and current variant before acknowledging a cached private image.
        variant = _read_file(db, variant_id, user)[0]
    if variant['saved_from'] != identity or variant['purpose'] != 'photo_preview':
        raise HTTPException(404, 'Diese Vorschau gehört nicht zur aktuellen Datei.')
    headers = {"ETag": '"' + variant["sha256"] + '"',
               "Cache-Control": "private, no-cache" if user.get("device_kind") == "mobile" else "private, no-store",
               "Vary": "Cookie"}
    if request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    def authorize(db):
        _original(db, identity, user)
        current = _read_file(db, variant_id, user)[0]
        if current['saved_from'] != identity or current['purpose'] != 'photo_preview':
            raise HTTPException(404, 'Diese Vorschau gehört nicht zur aktuellen Datei.')
        return current
    response = _download(variant_id, True, user, request, authorize=authorize)
    response.headers.update(headers)
    return response
