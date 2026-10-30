"""Persistent Compose task fences; callers keep their actor transaction through publish."""

from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege, LockNotAvailable


class Denied(HTTPException):
    def __init__(self):
        super().__init__(403, 'Die App-Sitzung oder Auftragsfreigabe wurde entzogen.')


def _proof(user):
    if 'desktop_app' in user or (user.get('device_kind') == 'desktop' and 'csrf' in user):
        if (user.get('device_kind') != 'desktop' or user.get('desktop_app') != 'compose'
                or not user.get('csrf') or not user.get('device_id')):
            raise HTTPException(403, 'Dieser Auftrag ist nicht für diese App-Sitzung freigegeben.')
        return user['device_id'], user['csrf']
    return None, None


def _guard(db, identity, request_access, device=None, csrf=None, *, user=None, executing=True):
    from .desktop_app_session import origin

    try:
        from .inbox_chat import guard as chat_guard
        if chat_guard(db, identity, user=user if request_access else None, executing=executing):
            return True
        from .inbox_analysis import guard as inbox_guard

        try:
            inbox_bound = inbox_guard(
                db, identity, user=user if request_access else None, executing=executing
            )
        except HTTPException as error:
            if error.status_code in (403, 404, 409):
                raise Denied() from None
            raise
        if inbox_bound is not None:
            return True
        from .code_project_access import task_origin

        try:
            native = task_origin(db, identity, executing=executing)
        except HTTPException as error:
            if error.status_code in (403, 404, 409):
                raise Denied() from None
            raise
        if native:
            if request_access:
                check_reader(db, user)
            return True
        from .compose_pdf_jobs import lock as pdf_lock

        if pdf_lock(db, identity, user if request_access else None) is not None:
            return True
        from .audio_app_access import task_guard as audio_guard

        if audio_guard(db, identity) is not None:
            return True
        bound = db.execute(
            "SELECT lumen_lock_desktop_task(%s,%s,%s,%s,%s) AS bound",
            (identity, origin(), request_access, device, csrf),
        ).fetchone()["bound"]
        if not bound:
            from .code_app_access import task_guard

            try:
                bound = task_guard(db, identity)
            except HTTPException as error:
                if error.status_code == 403:
                    raise Denied() from None
                raise
        if not bound:
            from .project_app_access import task_guard as project_guard

            try:
                bound = project_guard(db, identity)
            except HTTPException as error:
                if error.status_code == 403:
                    raise Denied() from None
                raise
        return bound
    except InsufficientPrivilege:
        raise Denied() from None


def access(db, identity, user):
    """Request/replay: a bound task requires its exact originating app cookie."""
    if user.get("desktop_app") == "inbox":
        from .inbox_rules import code_task
        if code_task(db,identity,user):return True
        from .inbox_chat import guard as chat_guard
        if chat_guard(db, identity, user=user, executing=False):
            return True
        from .inbox_analysis import guard

        if guard(db, identity, user=user, executing=False) is None:
            raise Denied()
        return True
    if user.get("desktop_app") == "projects":
        from .project_app_access import read_task

        return read_task(db, identity, user)
    if user.get("desktop_app") == "code":
        from .code_app_access import read_task

        read_task(db, identity, user)
        return _guard(db, identity, False, executing=False)
    if user.get("desktop_app") == "audio":
        from .audio_app_access import read_task, task_guard

        read_task(db, identity, user)
        task = task_guard(db, identity)
        if task is not None and task["tool_device_id"] != user["device_id"]:
            raise Denied()
        return task is not None
    device, csrf = _proof(user)
    return _guard(db, identity, True, device, csrf, user=user, executing=False)


def lock(db, identity, *, executing=True):
    """Async execution/publication: recheck the stored session under connection(actor_id)."""
    # Serialize SHARE-to-UPDATE upgrades before taking any session/task row locks.
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('desktop-task:' + str(identity),))
    return _guard(db, identity, False, executing=executing)


def worker_lock(db, identity):
    """Trusted queue/claim transaction; retain locks, restore its previous actor."""
    previous = db.execute("SELECT current_setting('lumen.user_id',true) AS actor").fetchone()['actor']
    with db.transaction():
        row = db.execute('SELECT actor_id FROM tasks WHERE id=%s', (identity,)).fetchone()
        if not row:
            return False
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(row['actor_id']),))
        guarded = lock(db, identity)
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (previous or '',))
    return guarded


def bind(db, identity, user):
    """Bind only the freshly submitted task in the same producer transaction."""
    device, csrf = _proof(user)
    if device is None:
        return access(db, identity, user)
    from .desktop_app_session import origin
    try:
        return db.execute('SELECT lumen_bind_desktop_task(%s,%s,%s,%s) AS bound',
                          (identity, device, csrf, origin())).fetchone()['bound']
    except InsufficientPrivilege:
        raise HTTPException(403, 'Der Auftrag kann nicht an diese App-Sitzung gebunden werden.') from None


def _reader(user):
    device, csrf = user.get('device_id'), user.get('csrf')
    kind = user.get('device_kind')
    if 'desktop_app' in user:
        if user['desktop_app'] == 'compose' and kind == 'desktop' and device and csrf:
            return 'compose', device, csrf
    elif 'csrf' in user:
        if csrf and device and kind == 'mobile':
            return 'mobile', device, csrf
        if csrf and not device and 'device_kind' not in user and 'device_id' not in user:
            return 'browser', None, csrf
    elif device:
        if 'device_kind' not in user or kind == 'desktop':
            return 'native', device, None
    elif 'device_kind' not in user and 'device_id' not in user:
        return 'legacy', None, None
    raise Denied()


def check_reader(db, user, *, area='tasks'):
    """Validate a list reader even when no task rows are visible."""
    if user.get('desktop_app') == 'inbox':
        if area != 'tasks':
            raise Denied()
        from .inbox_chat import reader
        return reader(db, user)
    if user.get('desktop_app')=='projects':
        from .project_app_access import reader
        return reader(db,user,area=area)
    if user.get('desktop_app') == 'audio':
        from .audio_app_access import reader
        return reader(db, user, area=area)
    if user.get('desktop_app')=='code':
        from .code_app_access import reader
        return reader(db,user,area=area)
    from .desktop_app_session import origin
    try:
        with db.transaction():
            db.execute('SELECT lumen_lock_task_result_reader(%s,%s,%s,%s,%s)',
                       (origin(), *_reader(user), area))
    except LockNotAvailable:
        raise HTTPException(503, 'Die Lesefreigabe ist gerade beschäftigt. Bitte erneut versuchen.',
                            headers={'Retry-After': '1'}) from None
    except InsufficientPrivilege:
        raise Denied() from None


def read_result(db, identity, user, *, area='tasks'):
    """Current read rights; never binds, replays or authorizes task mutation."""
    from .inbox_chat import guard as inbox_chat_guard
    if inbox_chat_guard(db, identity, user=user, executing=False):
        check_reader(db, user, area=area)
        return False
    if user.get('desktop_app') == 'inbox':
        from .inbox_rules import code_task
        if area=='tasks' and code_task(db,identity,user):return True
        if area != 'tasks':
            raise Denied()
        from .inbox_chat import guard
        if not guard(db, identity, user=user, executing=False):
            raise Denied()
        return True
    if user.get('desktop_app')=='projects':
        from .project_app_access import read_task
        return read_task(db,identity,user,area=area)
    from .audio_app_access import read_task as audio_read, task_guard as audio_guard
    if user.get('desktop_app') == 'audio':
        return audio_read(db, identity, user, area=area)
    from .code_project_access import task_origin
    if task_origin(db, identity, executing=False):
        if user.get('desktop_app') not in (None,'code'):raise Denied()
        check_reader(db, user, area=area)
        # Project files use the separately authorized binary transport.
        return area != 'artifacts'
    if user.get('desktop_app')=='code':
        if db.execute("SELECT 1 FROM tasks WHERE id=%s AND kind='compose_pdf'", (identity,)).fetchone():
            raise Denied()
        from .code_app_access import read_task
        return read_task(db,identity,user,area=area)
    audio = audio_guard(db, identity, original_authority=False)
    if audio is not None:
        if user.get('desktop_app') not in (None,'audio'):raise Denied()
        check_reader(db, user, area=area)
        return audio['kind'] != 'speech'
    from .compose_pdf_jobs import read as pdf_read
    if pdf_read(db, identity, user, area=area) is not None:
        check_reader(db, user, area=area)
        return True
    from .desktop_app_session import origin
    try:
        with db.transaction():
            return db.execute('SELECT lumen_lock_desktop_task_result(%s,%s,%s,%s,%s,%s) AS bound',
                              (identity, origin(), *_reader(user), area)).fetchone()['bound']
    except LockNotAvailable:
        raise HTTPException(503, 'Die Lesefreigabe ist gerade beschäftigt. Bitte erneut versuchen.',
                            headers={'Retry-After': '1'}) from None
    except InsufficientPrivilege:
        raise Denied() from None
