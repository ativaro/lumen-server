"""Bounded, rebuildable Drive search derivatives on the existing database data volume."""

from urllib.parse import urlencode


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


def prepare(identity, offset=0):
    from .rust_tools import _run

    return _run("document_index", dict(operation=dict(kind="prepare", file_id=str(identity), offset=offset)), mode="document-index")


def enqueue():
    from .rust_tools import _run

    return _run("document_index", dict(operation=dict(kind="enqueue")), mode="document-index")


def mobile_lock(db, user):
    if user.get("device_kind") == "mobile":
        from .mobile_devices import lock

        lock(db, user, "drive")
