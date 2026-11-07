"""Bounded, rebuildable Drive search derivatives on the existing database data volume."""

import json
from uuid import UUID
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from procrastinate.exceptions import AlreadyEnqueued
from psycopg.types.json import Jsonb

from .db import connection
from .auth import current_user
from .resource_text import capability

VERSION = 3
FILE_BUDGET = 2 * 1024**2
ACCOUNT_BUDGET = 128 * 1024**2


def matches(db, identities, query):
    rows = db.execute(
        """WITH hits AS (
          SELECT s.*,row_number() OVER(PARTITION BY s.file_id ORDER BY s.offset_start) AS position
          FROM document_sections s JOIN document_preparations p ON p.file_id=s.file_id JOIN files f ON f.id=s.file_id
          WHERE p.reader=3 AND p.resume->'revision'=to_jsonb(f.revision) AND s.file_id=ANY(%s::uuid[])
          AND s.search @@ websearch_to_tsquery('simple',%s)
        ) SELECT s.file_id,s.offset_start,coalesce(b.location,'{}') AS location,
        ts_headline('simple',s.payload->>'text',websearch_to_tsquery('simple',%s),
                    'StartSel="", StopSel="", MaxWords=28, MinWords=10') AS snippet
        FROM hits s LEFT JOIN LATERAL (
          SELECT block->'location' AS location FROM jsonb_array_elements(s.payload->'blocks') block
          WHERE to_tsvector('simple',substring(s.payload->>'text'
                FROM greatest(1,(block->>'start')::int-s.offset_start+1)
                FOR greatest(0,(block->>'end')::int-(block->>'start')::int)))
                @@ websearch_to_tsquery('simple',%s) LIMIT 1
        ) b ON true WHERE s.position<=3 ORDER BY s.file_id,s.offset_start""",
        (identities, query, query, query),
    ).fetchall()
    result = {}
    for row in rows:
        location = row["location"]
        result.setdefault(row["file_id"], []).append(
            dict(
                snippet=row["snippet"],
                location=location,
                offset=row["offset_start"],
                open_url="/?"
                + urlencode(
                    dict(
                        app="reader",
                        file=str(row["file_id"]),
                        offset=row["offset_start"],
                        **({"page": location["page"]} if "page" in location else {}),
                    )
                ),
            )
        )
    return result


def portion(db, row, offset):
    value = db.execute(
        """SELECT s.payload FROM document_sections s
        JOIN document_preparations p ON p.file_id=s.file_id
        WHERE p.resume->>'format'=%s AND s.file_id=%s AND s.offset_start=%s AND p.reader=%s AND p.version=%s
        AND p.sha256 IS NOT DISTINCT FROM %s""",
        (capability(row)["format"], row["id"], offset, VERSION, row["version"], row["sha256"]),
    ).fetchone()
    return value["payload"] if value else None


def enabled(db, user_id):
    row = db.execute("SELECT enabled FROM document_preferences WHERE user_id=%s", (user_id,)).fetchone()
    return row["enabled"] if row else True


def prepare(identity, offset=0):
    """Process one portion, recheck source/consent, then atomically publish derivatives."""
    from .context import file_portion

    identity = UUID(str(identity))
    with connection() as db:
        row = db.execute(
            """SELECT f.*,u.active FROM files f JOIN users u ON u.id=(f.data_owner).user_id
            WHERE f.id=%s AND f.current AND NOT f.trashed AND f.purpose='user'
            AND NOT lumen_photo_contains(f.data_owner,f.folder_id)""",
            (identity,),
        ).fetchone()
        if not row or not row["active"] or not enabled(db, row["data_owner"].user_id):
            return
        supported = capability(row)
        old = db.execute("SELECT * FROM document_preparations WHERE file_id=%s", (identity,)).fetchone()
        if old and ((old["version"], old["sha256"], old["reader"]) != (row["version"], row["sha256"], VERSION)
                    or (old["resume"] or {}).get("format") != supported["format"]):
            db.execute("DELETE FROM document_preparations WHERE file_id=%s", (identity,))
            old = None
        if old and old["resume"].get("revision") != row["revision"]:
            old["resume"]["revision"] = row["revision"]
            db.execute("UPDATE document_preparations SET resume=%s WHERE file_id=%s", (Jsonb(old["resume"]), identity))
        if old and (old["state"] not in ("queued", "partial") or old["next_offset"] != offset):
            return
        if not old and offset:
            return
        db.execute(
            """INSERT INTO document_preparations(file_id,version,sha256,reader,state,resume)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (
                identity,
                row["version"],
                row["sha256"],
                VERSION,
                "queued" if supported["supported"] else "unsupported",
                Jsonb(dict(format=supported["format"], revision=row["revision"], bookmark=None)),
            ),
        )
        if not supported["supported"]:
            return
        resume = old["resume"].get("bookmark") if old else None
    try:
        value = file_portion(row, supported["format"], offset, resume=resume)
    except (HTTPException, OSError, ValueError) as error:
        if isinstance(error, HTTPException) and error.status_code == 503:
            # Admission pressure is transient; leave the portion available for the next batch.
            with connection() as db:
                db.execute(
                    "UPDATE document_preparations SET updated=now() WHERE file_id=%s AND next_offset=%s",
                    (identity, offset),
                )
            return
        code = (getattr(error, "headers", None) or {}).get("X-Lumen-Document-Error") or (
            "storage_unavailable" if isinstance(error, OSError) else "parse_failed"
        )
        with connection() as db:
            db.execute(
                """UPDATE document_preparations SET state='failed',error_code=%s,updated=now()
                WHERE file_id=%s AND version=%s AND sha256 IS NOT DISTINCT FROM %s AND next_offset=%s""",
                (code, identity, row["version"], row["sha256"], offset),
            )
        return
    bookmark = value.pop("_resume", None)
    size = len(json.dumps(value, ensure_ascii=False).encode())
    with connection() as db:
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("document-index:" + str(row["data_owner"].user_id),),
        )
        current = db.execute(
            """SELECT * FROM files WHERE id=%s AND current AND NOT trashed AND purpose='user'
            AND NOT lumen_photo_contains(data_owner,folder_id)""",
            (identity,),
        ).fetchone()
        state = db.execute(
            "SELECT * FROM document_preparations WHERE file_id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if (
            not current
            or not state
            or not enabled(db, row["data_owner"].user_id)
            or any(current[k] != row[k] for k in ("version", "sha256", "data_owner"))
            or capability(current)["format"] != supported["format"]
            or state["next_offset"] != offset
            or state["reader"] != VERSION
        ):
            return
        used = db.execute(
            """SELECT coalesce(sum(p.bytes),0) AS n FROM document_preparations p
            JOIN files f ON f.id=p.file_id WHERE (f.data_owner).user_id=%s""",
            (row["data_owner"].user_id,),
        ).fetchone()["n"]
        if used + size > ACCOUNT_BUDGET or state["bytes"] + size > FILE_BUDGET:
            db.execute(
                "UPDATE document_preparations SET state='budget',error_code='index_budget',updated=now() WHERE file_id=%s",
                (identity,),
            )
            return
        inserted = db.execute(
            """INSERT INTO document_sections(file_id,offset_start,payload)
            VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING file_id""",
            (identity, offset, Jsonb(value)),
        ).fetchone()
        if inserted:
            db.execute(
                """UPDATE document_preparations SET state=%s,next_offset=%s,resume=%s,
                bytes=bytes+%s,error_code=NULL,updated=now() WHERE file_id=%s""",
                (
                    "complete" if value["next_offset"] is None else "partial",
                    value["next_offset"] or offset,
                    Jsonb(dict(format=supported["format"], revision=current["revision"], bookmark=bookmark)),
                    size,
                    identity,
                ),
            )


def cleanup(db):
    db.execute("""DELETE FROM document_preparations p WHERE NOT EXISTS(
        SELECT 1 FROM files f WHERE f.id=p.file_id AND f.current AND NOT f.trashed AND f.purpose='user'
        AND f.version=p.version AND f.sha256 IS NOT DISTINCT FROM p.sha256
        AND NOT lumen_photo_contains(f.data_owner,f.folder_id))
        OR EXISTS(SELECT 1 FROM files f JOIN document_preferences c ON c.user_id=(f.data_owner).user_id
                  WHERE f.id=p.file_id AND NOT c.enabled)""")


def enqueue(db, queue):
    """Small producer batches; ordinary queue locking deduplicates pending portions."""
    cleanup(db)
    fresh = db.execute(
        """SELECT f.* FROM files f JOIN users u ON u.id=(f.data_owner).user_id
        LEFT JOIN document_preparations p ON p.file_id=f.id
        LEFT JOIN document_preferences c ON c.user_id=u.id
        WHERE f.current AND NOT f.trashed AND f.purpose='user' AND u.active
        AND NOT lumen_photo_contains(f.data_owner,f.folder_id) AND coalesce(c.enabled,true)
        AND (p.file_id IS NULL OR p.reader!=%s OR p.resume->'revision' IS DISTINCT FROM to_jsonb(f.revision)) ORDER BY f.created,f.id LIMIT 20""",
        (VERSION,),
    ).fetchall()
    for row in fresh:
        old = db.execute("SELECT * FROM document_preparations WHERE file_id=%s FOR UPDATE", (row["id"],)).fetchone()
        supported = capability(row)
        if old and (old["reader"], old["version"], old["sha256"], (old["resume"] or {}).get("format")) == (VERSION, row["version"], row["sha256"], supported["format"]):
            old["resume"]["revision"] = row["revision"]
            db.execute("UPDATE document_preparations SET resume=%s WHERE file_id=%s", (Jsonb(old["resume"]), row["id"]))
            continue
        if old:
            db.execute("DELETE FROM document_preparations WHERE file_id=%s", (row["id"],))
        db.execute(
            """INSERT INTO document_preparations(file_id,version,sha256,reader,state,resume)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (
                row["id"],
                row["version"],
                row["sha256"],
                VERSION,
                "queued" if capability(row)["supported"] else "unsupported",
                Jsonb(dict(format=capability(row)["format"], revision=row["revision"], bookmark=None)),
            ),
        )
    pending = db.execute(
        """SELECT p.file_id,p.next_offset FROM document_preparations p
        JOIN files f ON f.id=p.file_id JOIN users u ON u.id=(f.data_owner).user_id
        LEFT JOIN document_preferences c ON c.user_id=u.id
        WHERE p.state IN ('queued','partial') AND p.reader=%s AND u.active AND coalesce(c.enabled,true)
        ORDER BY p.updated,p.file_id FOR UPDATE OF p SKIP LOCKED LIMIT 20""",
        (VERSION,),
    ).fetchall()
    for row in pending:
        try:
            with db.transaction():
                queue.configure_task(
                    "lumen.document.prepare",
                    connection=db,
                    queue="document-previews",
                    queueing_lock=f"document:{row['file_id']}:{VERSION}:{row['next_offset']}",
                ).defer(file_id=str(row["file_id"]), offset=row["next_offset"])
        except AlreadyEnqueued:
            pass


router = APIRouter(prefix="/api/drive/documents")


def mobile_lock(db, user):
    if user.get("device_kind") == "mobile":
        from .mobile_devices import lock

        lock(db, user, "drive")


@router.get("/status")
def status(user=Depends(current_user)):
    with connection(user["id"]) as db:
        mobile_lock(db, user)
        counts = db.execute("""SELECT CASE WHEN p.reader=3 AND p.resume->'revision'=to_jsonb(f.revision) THEN p.state ELSE 'queued' END AS state,count(*) AS count,
            coalesce(sum(p.bytes),0) AS bytes FROM files f
            LEFT JOIN document_preparations p ON p.file_id=f.id
            WHERE f.current AND NOT f.trashed AND f.purpose='user'
            AND NOT lumen_photo_contains(f.data_owner,f.folder_id)
            GROUP BY CASE WHEN p.reader=3 AND p.resume->'revision'=to_jsonb(f.revision) THEN p.state ELSE 'queued' END""").fetchall()
        return dict(
            enabled=enabled(db, user["id"]),
            states=counts,
            account_budget=ACCOUNT_BUDGET,
            file_budget=FILE_BUDGET,
        )


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@router.put("/settings")
def settings(body: Preferences, user=Depends(current_user)):
    with connection(user["id"]) as db:
        mobile_lock(db, user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("document-index:" + str(user["id"]),)
        )
        db.execute(
            """INSERT INTO document_preferences(user_id,enabled) VALUES(%s,%s)
            ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled,
            revision=document_preferences.revision+1""",
            (user["id"], body.enabled),
        )
        if not body.enabled:
            with db.transaction():
                db.execute("RESET ROLE")
                db.execute(
                    """DELETE FROM document_preparations p USING files f
                    WHERE p.file_id=f.id AND (f.data_owner).user_id=%s""",
                    (user["id"],),
                )
    return dict(enabled=body.enabled)


@router.post("/retry")
def retry(user=Depends(current_user)):
    with connection(user["id"]) as db:
        mobile_lock(db, user)
        with db.transaction():
            db.execute("RESET ROLE")
            db.execute(
                """UPDATE document_preparations p SET state='partial',error_code=NULL,updated=now()
                FROM files f WHERE p.file_id=f.id AND (f.data_owner).user_id=%s
                AND p.state IN ('failed','budget')""",
                (user["id"],),
            )
    return dict(queued=True)


@router.get("/search")
def search(
    query: str = Query(min_length=1, max_length=200),
    offset: int = Query(0, ge=0, le=5000),
    folder: UUID | None = None,
    user=Depends(current_user),
):
    from .files import search as find

    with connection(user["id"]) as db:
        mobile_lock(db, user)
        return find(user, query, offset, folder=folder)


@router.get("/{identity}/content")
def content(
    identity: UUID, revision: int = Query(ge=1), offset: int = Query(0, ge=0), page: int | None = Query(None, ge=1, le=2000), user=Depends(current_user)
):
    from .files import file_record, user_file
    from .context import read, mobile_source_access

    if page is not None and offset:
        raise HTTPException(422, "Eine Bildansicht beginnt am Seitenanfang.")
    row = file_record(identity, user)
    user_file(row)
    if not row["current"] or row["trashed"]:
        raise HTTPException(404, "Diese Dateifassung ist nicht mehr verfügbar.")
    reading = capability(row)
    with connection(user["id"]) as db:
        mobile_lock(db, user)
        ref = dict(kind="file", id=str(identity), revision=revision, mode="reference")
        mobile_source_access(db, user, ref)
        value = read(db, dict(kind="file", id=identity, revision=revision, mode="reference"), offset=offset, page=page)
        mobile_source_access(db, user, ref)
        mobile_lock(db, user)
        if value.get("content_status") == "metadata_only":
            raise HTTPException(422, reading["reason"])
        value["reading"] = reading
        return value
