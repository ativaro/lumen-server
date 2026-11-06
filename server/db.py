"""PostgreSQL transactions. User data always runs under the non-owner RLS role."""

import os
import atexit
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Lock, local
from time import perf_counter
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from .data_ownership import register_owner
from .request_telemetry import queries


class TimedCursor(psycopg.Cursor):
    def execute(self, *args, **kwargs):
        stats = queries.get()
        if stats is None:
            return super().execute(*args, **kwargs)
        started = perf_counter()
        try:
            return super().execute(*args, **kwargs)
        finally:
            stats.add(perf_counter() - started)

_pool = None
_pool_dsn = None
_pool_lock = Lock()
_active = local()


def close_pool():
    global _pool, _pool_dsn
    with _pool_lock:
        if _pool is not None:
            _pool.close()
        _pool = _pool_dsn = None


atexit.register(close_pool)


def _configure(db):
    register_owner(db, required=False)
    db.commit()


def _reset(db):
    db.execute("RESET ROLE")
    db.execute("RESET ALL")
    db.commit()


def _connections():
    global _pool, _pool_dsn
    dsn = os.environ["LUMEN_DATABASE_URL"]
    with _pool_lock:
        if _pool is None or dsn != _pool_dsn:
            if _pool is not None:
                _pool.close()
            _pool = ConnectionPool(dsn, min_size=1, max_size=8, open=True,
                                   kwargs={"row_factory": dict_row, "cursor_factory": TimedCursor},
                                   configure=_configure, reset=_reset)
            _pool_dsn = dsn
        return _pool


@contextmanager
def connection(user_id=None, *, pooled=True):
    # Nested independent transactions must not wait for their own pool slot.
    active = _active.__dict__
    direct = not pooled or active.get("depth", 0) > 0
    with ExitStack() as stack:
        stats = queries.get()
        started = perf_counter()
        try:
            manager = (psycopg.connect(os.environ["LUMEN_DATABASE_URL"], row_factory=dict_row, cursor_factory=TimedCursor)
                       if direct else _connections().connection())
            db = stack.enter_context(manager)
        finally:
            # Acquisition includes pool waiting/checks; failed acquisition is timed too.
            if stats is not None:
                stats.add_acquire(perf_counter() - started, pooled=not direct)
        active["depth"] = active.get("depth", 0) + 1
        try:
            if direct:
                register_owner(db, required=False)
            if user_id is not None:
                db.execute("SET LOCAL ROLE lumen_app")
                db.execute("SELECT set_config('lumen.user_id', %s, true)", (str(user_id),))
            yield db
        finally:
            # Streaming authority may be released on the event-loop thread.
            active["depth"] -= 1


def migrate(*, ownership_cutover=False):
    """An existing-data ownership cut requires a drained, backed-up operator run."""
    with connection(pooled=False) as db:
        db.execute("SELECT pg_advisory_xact_lock(86249001)")
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY)")
        cutover_checked=False
        for path in sorted((Path(__file__).parent / "migrations").glob("*.sql")):
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=%s", (path.name,)).fetchone():
                if path.name in ('158_ownership_cutover.sql','159_remove_workspace_entities.sql') and not cutover_checked:
                    from .ownership_migration import require_cutover
                    require_cutover(db,ownership_cutover)
                    cutover_checked=True
                db.execute(path.read_text())
                if path.name == "157_data_ownership.sql":
                    register_owner(db)
                if path.name == '158_ownership_cutover.sql':
                    from .ownership_migration import migrate_connector_owners
                    migrate_connector_owners(db)
                if path.name == "057_file_purposes.sql":
                    # Note assets have verifiable deterministic identities; names alone are not provenance.
                    from uuid import uuid5
                    import re

                    rows = db.execute(
                        "SELECT workspace_id,note_assets FROM documents WHERE note_assets!='[]'::jsonb"
                    ).fetchall()
                    for row in rows:
                        for asset in row["note_assets"]:
                            checksum = asset.get("sha256", "")
                            if re.fullmatch("[0-9a-f]{64}", checksum):
                                identity = uuid5(row["workspace_id"], "note-asset:" + checksum)
                                db.execute(
                                    """UPDATE files SET purpose='note_asset' WHERE id=%s AND workspace_id=%s AND sha256=%s
                                    AND purpose='user' AND revision=1 AND version=1 AND folder_id IS NULL AND NOT trashed
                                    AND NOT EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=files.family)""",
                                    (identity, row["workspace_id"], checksum),
                                )
                db.execute("INSERT INTO schema_migrations VALUES (%s)", (path.name,))
