"""Database adapter for the shared, bounded memory ranking contract."""

import os
from pathlib import Path
from uuid import UUID
from fastapi import HTTPException
from .memory_core import Entry, search
from .memory_local import availability, invalidate
from .memory_service import BUNDLED_HOME, retrieve


def home():
    if os.environ.get('LUMEN_MEMORY_HOME'):
        return Path(os.environ['LUMEN_MEMORY_HOME']).resolve()
    legacy = (Path(os.getenv('LUMEN_DATA', '.runtime/data')) / 'memory-search').resolve()
    if availability(legacy):
        return legacy
    from .memory_install import supported
    return BUNDLED_HOME if supported() and availability(BUNDLED_HOME) else legacy


def cache(user):
    return (
        Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "memory-index" / "accounts" / str(user)
    )


def revoke(owner, user=None):
    root = cache("")
    if user is not None:
        invalidate(cache(user))
        invalidate(root.parent / str(owner) / str(user))
    else:
        # Existing ACL events invalidate account caches as well as legacy per-scope caches.
        for directory in [*root.glob("*"), *(root.parent / str(owner)).glob("*")]:
            if directory.is_dir():
                invalidate(directory)


def memories(db, query, *, limit=30, offset=0, browse=False, destination=None, category=None, diagnostics=None):
    return documents(db, query, kind='memory', limit=limit, offset=offset, browse=browse,
                     destination=destination, category=category, diagnostics=diagnostics)


def notes(db, query, *, limit=50, offset=0, browse=False, destination=None):
    return documents(db, query, kind='note', limit=limit, offset=offset, browse=browse, destination=destination)


def documents(db, query, *, kind, limit, offset=0, browse=False, destination=None, category=None, diagnostics=None):
    if kind not in ('memory', 'note'):
        raise ValueError('Invalid retrieval kind')
    from .memory_preferences import load

    settings = load(db)
    if kind == "memory" and not settings["enabled"]:
        if diagnostics is not None:
            diagnostics['mode'] = 'disabled'
        return []
    user = db.execute("SELECT current_setting('lumen.user_id',true) AS id").fetchone()["id"]
    if not user:
        raise HTTPException(403, "Die Suche benötigt ein angemeldetes Konto.")
    # Match ACL event locks so a revoked snapshot cannot refill an account cache.
    for row in db.execute("SELECT data_owner FROM (SELECT lumen_data_destinations() AS data_owner) d ORDER BY lumen_data_key(data_owner)").fetchall():
        db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(row["data_owner"]),))
    permission = 'confirmed' if kind == 'memory' else 'ai_allowed'
    from .context import audience_storages
    allowed = audience_storages(db, destination)
    rows = db.execute(
        'SELECT id,data_owner,title,body,revision,updated,memory_meta,collection FROM documents '
        f'WHERE kind=%s AND {permission} AND NOT deleted '
        'AND (%s::lumen_data_owner[] IS NULL OR data_owner=ANY(%s::lumen_data_owner[])) ORDER BY id LIMIT 5001',
        (kind, allowed, allowed),
    ).fetchall()
    if len(rows) > 5000:
        raise HTTPException(413, "Gedächtnissuche ist auf 5000 aktive Erinnerungen begrenzt.")
    if kind == "memory" and not settings["solutions"]:
        rows = [r for r in rows if r["memory_meta"].get("kind") != "solution"]
    boundary = str(user)
    entries = [
        Entry(
            str(row["id"]),
            row["title"],
            row["body"][:20000],
            str(row["revision"]),
            boundary,
            allowed=True,
            kind="note" if kind == "note" else row["memory_meta"].get("kind", "fact"),
            updated=row["updated"].timestamp(),
        )
        for row in rows
    ]
    semantic = None
    snippets = {}
    if query.strip():
        result = retrieve(entries, query, boundary=boundary, home=home(), cache=cache(user), project=kind)
        semantic = result["scores"] or None
        snippets = result.get("excerpts", {})
        if diagnostics is not None:
            diagnostics['mode'] = result.get('reason') or result.get('mode') or ('hybrid' if semantic else 'text')
    matches = search(entries, query, boundary=boundary, limit=5000, browse=browse, semantic=semantic)
    if category:
        metadata = {str(row['id']): row['memory_meta'] for row in rows}
        matches = [entry for entry in matches if memory_category_matches(metadata[entry.id], category)]
    # Recheck current RLS, confirmation and revision after the model worker returns.
    fresh = db.execute(
        'SELECT id,data_owner,title,body,kind,revision,collection,updated FROM documents WHERE kind=%s '
        f'AND {permission} AND NOT deleted AND id=ANY(%s)',
        (kind, [UUID(e.id) for e in matches[offset : offset + limit]]),
    ).fetchall()
    if kind == "memory" and load(db) != settings:
        return []
    if destination is not None:
        from .context import ensure_audience
        ensure_audience(db, [row["data_owner"] for row in fresh], destination)
    fresh = [{key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")} for row in fresh]
    sources = {str(row["id"]): row for row in fresh}
    result = []
    for entry in matches[offset : offset + limit]:
        row = sources.get(entry.id)
        if not row or str(row["revision"]) != entry.revision:
            continue
        snippet = snippets.get((entry.id, entry.revision))
        if snippet and query.strip().casefold() not in row["body"].casefold():
            row = dict(row, excerpt=snippet)
        result.append(row)
    return result


def memory_category_matches(metadata, category):
    kind = metadata.get('kind', 'fact')
    if category == 'profile':
        return kind in ('fact', 'preference', 'decision') and metadata.get('scope', 'global') == 'global'
    if category == 'correction':
        return metadata.get('correction') is True
    return kind == category
