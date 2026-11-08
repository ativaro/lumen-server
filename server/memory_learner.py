"""One native skill/tool learning pass after an opted-in personal conversation."""

from .db import connection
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
    settings = prepared['proof']['settings']
    candidates = prepared['candidates']
    context = prepared['context']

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
        backend(task, 'store', dict(proof=prepared['proof'], items=learning.items))
        state = "completed"
    except Exception as error:
        import logging
        logging.getLogger(__name__).warning("memory.learning.failed: %s", type(error).__name__)
        # No source text/provider output in errors; no automatic retry or chat backlog.
        state = "failed"
    finally:
        backend(task, 'finish', state)
