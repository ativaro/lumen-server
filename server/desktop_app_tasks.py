"""Persistent Compose task fences; callers keep their actor transaction through publish."""
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege


def _proof(user):
    if 'desktop_app' in user or (user.get('device_kind') == 'desktop' and 'csrf' in user):
        if (user.get('device_kind') != 'desktop' or user.get('desktop_app') != 'compose'
                or not user.get('csrf') or not user.get('device_id')):
            raise HTTPException(403, 'Dieser Auftrag ist nicht für diese App-Sitzung freigegeben.')
        return user['device_id'], user['csrf']
    return None, None


def _guard(db, identity, request_access, device=None, csrf=None):
    from .desktop_app_session import origin
    try:
        return db.execute('SELECT lumen_lock_desktop_task(%s,%s,%s,%s,%s) AS bound',
                          (identity, origin(), request_access, device, csrf)).fetchone()['bound']
    except InsufficientPrivilege:
        raise HTTPException(403, 'Die App-Sitzung oder Auftragsfreigabe wurde entzogen.') from None


def access(db, identity, user):
    """Request/replay: a bound task requires its exact originating app cookie."""
    device, csrf = _proof(user)
    return _guard(db, identity, True, device, csrf)


def lock(db, identity):
    """Async execution/publication: recheck the stored session under connection(actor_id)."""
    return _guard(db, identity, False)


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
