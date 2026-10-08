"""Database adapter for the shared, bounded memory ranking contract."""

import os
import json
from pathlib import Path
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from .auth import current_user, admin_user
from .content import access
from .memory_core import Entry, search
from .memory_local import availability, invalidate, retrieve, RAM_MIB, MODEL_BYTES

router = APIRouter(prefix="/api")


def home():
    return Path(
        os.environ.get("LUMEN_MEMORY_HOME")
        or Path(os.getenv("LUMEN_DATA", ".runtime/data")) / "memory-search"
    ).resolve()


def cache(workspace, user):
    return (
        Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "memory-index" / str(workspace) / str(user)
    )


def revoke(workspace, user=None):
    if user is not None:
        invalidate(cache(workspace, user))
    else:
        for directory in cache(workspace, "").glob("*"):
            if directory.is_dir():
                invalidate(directory)


@router.get("/memory/search-status")
def search_status(workspace: UUID, user=Depends(current_user)):
    access(user, workspace)
    import sqlite3
    from contextlib import closing

    mode = "ready" if availability(home()) else "not_installed"
    ready = total = 0
    if mode == "ready":
        try:
            for path in cache(workspace, user["id"]).glob("*.sqlite3"):
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
                    done, count = db.execute(
                        "SELECT coalesce(sum(complete),0),count(*) FROM records"
                    ).fetchone()
                ready += done
                total += count
            if total:
                mode = "hybrid" if ready == total else "indexing"
            status_file = cache(workspace, user["id"]) / "status.json"
            if status_file.is_file():
                reason = json.loads(status_file.read_text()).get("reason")
                if reason in ("unavailable", "capacity", "busy"):
                    mode = reason
        except (OSError, ValueError, sqlite3.Error):
            mode = "unavailable"
    from .memory_install import supported
    return dict(mode=mode, ready=ready, total=total, ram_mib=RAM_MIB, model_bytes=MODEL_BYTES,
                can_install=bool(user.get('admin')) and supported())


@router.post('/memory/search-setup')
def search_setup(user=Depends(admin_user)):
    import subprocess
    from .memory_install import install
    from .speech import install_model, admin_user_check

    def run(command):
        try:
            subprocess.run(command, check=True, timeout=600, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL,
                           env=dict(os.environ, OPENBLAS_NUM_THREADS='1', TOKENIZERS_PARALLELISM='false'))
        except (subprocess.SubprocessError, OSError):
            raise HTTPException(502, 'Die Suchumgebung konnte nicht eingerichtet werden. Textsuche bleibt verfügbar.') from None
    try:
        install(home(), run=run, report=lambda _: None, check=lambda: admin_user_check(user),
                download=lambda url, path, digest, size:
                    install_model(path, url, size, digest, lambda: admin_user_check(user)))
    except (ValueError, OSError) as error:
        raise HTTPException(409, str(error) if isinstance(error, ValueError) else
                            'Die Suchumgebung konnte nicht eingerichtet werden. Textsuche bleibt verfügbar.') from None
    return dict(ready=availability(home()))


def memories(db, workspace, query, *, limit=30, offset=0, browse=False):
    return documents(db, workspace, query, kind='memory', limit=limit, offset=offset, browse=browse)


def notes(db, workspace, query, *, limit=50, offset=0, browse=False):
    return documents(db, workspace, query, kind='note', limit=limit, offset=offset, browse=browse)


def documents(db, workspace, query, *, kind, limit, offset=0, browse=False):
    if kind not in ('memory', 'note'):
        raise ValueError('Invalid retrieval kind')
    from .memory_preferences import load

    settings = load(db)
    if kind == "memory" and not settings["enabled"]:
        return []
    # Reuse the workspace event lock so an old snapshot cannot refill a revoked cache.
    db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(workspace),))
    # RLS and workspace filtering happen before text enters the shared ranker.
    permission = 'confirmed' if kind == 'memory' else 'ai_allowed'
    rows = db.execute(
        'SELECT id,title,body,revision,updated,memory_meta,collection FROM documents WHERE workspace_id=%s '
        f'AND kind=%s AND {permission} AND NOT deleted ORDER BY id LIMIT 5001',
        (workspace, kind),
    ).fetchall()
    if len(rows) > 5000:
        raise HTTPException(413, "Gedächtnissuche ist auf 5000 aktive Erinnerungen begrenzt.")
    if kind == "memory" and not settings["solutions"]:
        rows = [r for r in rows if r["memory_meta"].get("kind") != "solution"]
    boundary = str(workspace)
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
        user = db.execute("SELECT current_setting('lumen.user_id',true) AS id").fetchone()["id"]
        if user:
            result = retrieve(entries, query, boundary=boundary, home=home(), cache=cache(workspace, user), project=kind)
            semantic = result["scores"] or None
            snippets = result.get("excerpts", {})
    matches = search(entries, query, boundary=boundary, limit=5000, browse=browse, semantic=semantic)
    # Recheck current RLS, confirmation and revision after the model worker returns.
    fresh = db.execute(
        'SELECT id,title,body,revision,collection,updated FROM documents WHERE workspace_id=%s AND kind=%s '
        f'AND {permission} AND NOT deleted AND id=ANY(%s)',
        (workspace, kind, [UUID(e.id) for e in matches[offset : offset + limit]]),
    ).fetchall()
    if kind == "memory" and load(db) != settings:
        return []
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
