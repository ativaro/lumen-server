"""Current request and durable task authority for private OpenCode projects."""
from contextlib import contextmanager
from uuid import UUID
from fastapi import HTTPException
from psycopg import sql
from .db import connection
from .code_library import record


def current_reader(db, user, *, result=False):
    """Recheck an authenticated current request on its borrowed actor transaction."""
    from psycopg.errors import InsufficientPrivilege, LockNotAvailable
    from .desktop_app_session import origin

    def denied():
        raise HTTPException(403, 'Die Coding-Lesefreigabe oder Sitzung ist nicht mehr gültig.') from None

    if not isinstance(user, dict):
        denied()
    try:
        actor = UUID(str(user.get('id')))
        device = UUID(str(user['device_id'])) if 'device_id' in user else None
    except (ValueError, TypeError, AttributeError):
        denied()
    csrf = user.get('csrf')
    if device is not None and not isinstance(user.get('capabilities'), list):
        denied()
    cookie = 'csrf' in user
    app = user.get('desktop_app')
    if device is None:
        if not isinstance(csrf, str) or not csrf or any(k in user for k in ('device_kind', 'capabilities', 'desktop_app')):
            denied()
        kind = None
    elif cookie:
        kind = user.get('device_kind')
        if (not isinstance(csrf, str) or not csrf or kind not in ('mobile', 'desktop')
                or (kind == 'mobile' and 'desktop_app' in user)
                or (kind == 'desktop' and app != 'code')):
            denied()
    else:
        if 'device_kind' in user or 'desktop_app' in user:
            denied()
        kind = 'desktop'
    caller = db.execute('SELECT current_role role,lumen_uid()::text actor').fetchone()
    if caller['role'] != 'lumen_app' or caller['actor'] != str(actor):
        denied()
    try:
        with db.transaction():
            db.execute('RESET ROLE')
            if not db.execute('SELECT id FROM users WHERE id=%s AND active FOR SHARE NOWAIT', (actor,)).fetchone():
                denied()
            if device is not None:
                if not db.execute('''SELECT id FROM devices WHERE id=%s AND user_id=%s AND kind=%s
                    AND NOT revoked AND %s::text[] <@ capabilities FOR SHARE NOWAIT''',
                    (device, actor, kind, ['code', 'artifacts'] if result else ['code'])).fetchone():
                    denied()
            session = None
            if cookie:
                sessions = db.execute('''SELECT token_hash,expires FROM sessions
                    WHERE user_id=%s AND csrf=%s AND device_id IS NOT DISTINCT FROM %s
                    LIMIT 2 FOR SHARE NOWAIT''', (actor, csrf, device)).fetchall()
                if len(sessions) != 1:
                    denied()
                session = sessions[0]
            if app == 'code':
                if not db.execute('''SELECT token_hash FROM desktop_app_logins
                    WHERE session_hash=%s AND user_id=%s AND device_id=%s AND app='code'
                    FOR SHARE NOWAIT''', (session['token_hash'], actor, device)).fetchone():
                    denied()
            db.execute('SET LOCAL ROLE lumen_app')
            if app == 'code':
                db.execute('SELECT lumen_lock_desktop_session(%s,%s,%s,%s)', (device, csrf, origin(), 'code'))
            if session and not db.execute('SELECT %s>clock_timestamp() AS live', (session['expires'],)).fetchone()['live']:
                denied()
    except LockNotAvailable:
        raise HTTPException(503, 'Die Coding-Lesefreigabe wird gerade geändert. Bitte erneut versuchen.') from None
    except InsufficientPrivilege:
        denied()



def entry(db, identity, user=None, *, lock=True, kinds=('code',)):
    item = record(db, identity, lock)
    if (item['kind'] not in kinds or item['archived']
            or user is not None and str(item['owner_id']) != str(user['id'])):
        raise HTTPException(409, 'Das Code-Projekt ist nicht zur Bearbeitung verfügbar.')
    if item['project_id']:
        project_access(db, item['project_id'])
    if item['kind'] == 'app' and not db.execute('SELECT 1 FROM code_native_apps WHERE entry_id=%s', (identity,)).fetchone():
        raise HTTPException(409, 'Diese App verwendet keine native Projektlaufzeit.')
    return item


def project_access(db, identity):
    """Retain the visible project association through the actual Code transaction."""
    from .project_collections import project
    project(db, identity)
    actor = db.execute('SELECT lumen_uid() AS id,current_role AS role').fetchone()
    with db.transaction():
        db.execute('RESET ROLE')
        row = db.execute('SELECT owner_id FROM project_collections WHERE id=%s FOR SHARE', (identity,)).fetchone()
        member = row and (row['owner_id'] == actor['id'] or db.execute(
            'SELECT user_id FROM project_collection_members WHERE project_id=%s AND user_id=%s FOR SHARE',
            (identity, actor['id'])).fetchone())
        db.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(actor['role'])))
        if not member:
            raise HTTPException(404, 'Projekt nicht mehr freigegeben.')
        project(db, identity)



@contextmanager
def authorized(identity, user, *, revision=None, kinds=('code',), lock=True):
    with connection(user['id']) as db:
        current_reader(db, user, result=True)
        item = entry(db, identity, user, kinds=kinds, lock=lock)
        if revision is not None and item['revision'] != revision:
            raise HTTPException(409, 'Code-Projekt inzwischen geändert. Bitte neu laden.')
        yield db, item
        current_reader(db, user, result=True)


def task_origin(db, identity, *, executing=True):
    from psycopg.errors import InsufficientPrivilege
    role = db.execute('SELECT current_role AS role').fetchone()['role']
    if role != 'lumen_app':
        with db.transaction():
            db.execute('SET LOCAL ROLE lumen_app')
            valid = task_origin(db, identity, executing=executing)
            db.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(role)))
            return valid
    try:
        value = db.execute('SELECT lumen_lock_code_native_turn(%s,%s) AS valid', (identity, executing)).fetchone()['valid']
    except InsufficientPrivilege:
        raise HTTPException(403, 'Die Code-Auftragsfreigabe wurde geändert oder entzogen.') from None
    if value:
        row = db.execute('SELECT entry_id FROM code_native_turns WHERE task_id=%s', (identity,)).fetchone()
        item = entry(db, row['entry_id'], lock=False)
        if item['project_id']:
            project_access(db, item['project_id'])
    return value


def materials(db, identity, user=None, *, session=None, lineage=None):
    """A replay rechecks the sources in its native session and parent sessions."""
    from .context import validate
    from .code_app_access import source_access, device
    from .code_runtime_client import request
    if lineage is None:
        owner = user['id'] if user else db.execute('SELECT lumen_uid() AS id').fetchone()['id']
        lineage = []
        while session:
            if session in lineage:
                raise HTTPException(409, 'Die Gesprächszuordnung ist widersprüchlich.')
            lineage.append(session)
            session = request(owner, identity, 'GET', 'engine/session/' + session).get('parentID')
    for session in lineage:
        rows = db.execute('''SELECT n.task_id,t.attachments,t.data_owner FROM code_native_turns n
            JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=%s AND n.session_id=%s''',
            (identity, session)).fetchall()
        for row in rows:
            if not db.execute('SELECT lumen_lock_code_native_turn(%s,false) AS valid', (row['task_id'],)).fetchone()['valid']:
                raise HTTPException(403, 'Die ursprüngliche Code-Materialfreigabe ist nicht mehr gültig.')
            validate(db, row['attachments'], destination=row['data_owner'])
            if user and user.get('device_id'):
                references = [ref for ref in row['attachments'] if ref['mode'] == 'reference']
                source_access(db, device(db, user), [], references)
    return lineage
