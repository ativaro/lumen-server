"""Bounded, rebuildable Drive search derivatives on the existing database data volume."""

from uuid import UUID
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict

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
    from .rust_tools import _run

    return _run("document_index", dict(operation=dict(kind="prepare", file_id=str(identity), offset=offset)), mode="document-index")


def enqueue():
    from .rust_tools import _run

    return _run("document_index", dict(operation=dict(kind="enqueue")), mode="document-index")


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
