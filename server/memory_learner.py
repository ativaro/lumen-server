"""One native skill/tool learning pass after an opted-in personal conversation."""

from .db import connection
from .memory_preferences import load
from .memory_agent import PROMPT
from .native_learning import LearningSession


def device_revision(db, task, expected=None):
    if not task.get('tool_device_id'):
        return None
    from psycopg.errors import InsufficientPrivilege
    # Existing capability locks keep revocation atomic with the RLS-protected save.
    with connection() as authority:
        row = authority.execute('SELECT kind FROM devices WHERE id=%s AND user_id=%s',
                                (task['tool_device_id'], task['actor_id'])).fetchone()
        if not row:
            raise RuntimeError('Memory device unavailable')
        try:
            for area in ('tasks', 'memory'):
                function = 'lumen_lock_mobile' if row['kind'] == 'mobile' else 'lumen_lock_desktop_device'
                db.execute('SELECT '+function+'(%s,%s)', (task['tool_device_id'], area))
        except InsufficientPrivilege:
            raise RuntimeError('Memory device consent changed') from None
        row = authority.execute('SELECT permissions_revision FROM devices WHERE id=%s AND user_id=%s',
                                (task['tool_device_id'], task['actor_id'])).fetchone()
    if expected is not None and expected != row['permissions_revision']:
        raise RuntimeError('Memory device consent changed')
    return row['permissions_revision']


def learn(task):
    from .native_learning import backend

    if task["kind"] not in ("assistant", "memory_learning") or task.get("routine_id") or task.get("_ephemeral") or task.get("_memory_learning"):
        return
    prepared = backend(task, 'prepare', {})
    if prepared is None:
        return
    user = dict(id=task['actor_id'])
    settings = prepared['proof']['settings']
    rows = prepared['rows']
    candidates = prepared['candidates']
    context = prepared['context']
    device_version = prepared['proof']['device_revision']

    def check():
        backend(task, 'check', prepared['proof'])

    state = "failed"
    try:
        from .engine import respond

        check()
        request = dict(
            task,
            kind='assistant',
            prompt=PROMPT,
            _memory_learning=True,
            tools_enabled=False,
            service_refs=[],
            routine_id=None,
        )
        from .native_tools import binding
        from .engine import finish_native
        learning = LearningSession(task["prompt"], candidates, context, solutions=settings["solutions"])
        with binding(request, check, learning=learning) as native:
            try:
                respond({**request, "_native": native}, "", native["check"])
            finally:
                finish_native(request, native["id"])
        check()
        if learning.items is None:
            raise ValueError("Learning tool was not called")
        items = learning.accepted
        from .proposals import Proposal, propose, apply
        from .memory_sync import Metadata

        for item in items:
            if item["scope"] != "global":
                continue  # Project mapping must be explicitly configured first.
            old = next((r for r in rows if str(r["id"]) == item["path"]), None)
            if item["path"] and (not old or not old["memory_meta"].get("automatic")):
                continue
            # Manual entries cannot be silently replaced or duplicated.
            if not item["path"] and any(
                r["title"] == item["title"] or r["body"] == item["text"] for r in rows
            ):
                continue
            check()
            with connection(user["id"]) as db:
                device_revision(db, task, device_version)
                db.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                    ("memory-preferences:" + str(user["id"]),),
                )
                if load(db) != settings:
                    raise RuntimeError("Memory consent changed")
                from .memory_lifecycle import fingerprint

                if db.execute(
                    "SELECT 1 FROM memory_forgotten WHERE digest=ANY(%s)",
                    ([fingerprint(item[k]) for k in ("title", "text", "evidence")],),
                ).fetchone():
                    continue
                preview = propose(
                    task["id"],
                    Proposal(
                        title=item["title"],
                        body=item["text"],
                        document_id=old["id"] if old else None,
                        document_revision=old["revision"] if old else 0,
                        memory_meta=Metadata(
                            kind=item["kind"],
                            evidence=item["evidence"],
                            automatic=True,
                            correction=item["correction"],
                            verification=item["verification"],
                            source="Lumen conversation " + str(task["id"]),
                        ),
                    ),
                    user,
                )
                if settings["automatic"]:
                    saved = apply(preview["id"], user, generation=task["generation"])
                    if saved is None:
                        continue
                    if old:
                        old.update(
                            body=saved["body"],
                            title=saved["title"],
                            revision=saved["revision"],
                            memory_meta=saved["memory_meta"],
                        )
                    else:
                        rows.append(saved)
        state = "completed"
    except Exception as error:
        import logging
        logging.getLogger(__name__).warning("memory.learning.failed: %s", type(error).__name__)
        # No source text/provider output in errors; no automatic retry or chat backlog.
        state = "failed"
    finally:
        backend(task, 'finish', state)
