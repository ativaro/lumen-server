"""Audio Studio delegates bounded media jobs to its original paired device."""
from contextlib import contextmanager

from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege
from .db import connection

KINDS = ('transcription', 'speech', 'radio_script', 'meeting_summary')
REVISION = 'desktop_audio_revision'


def device(db, user, revision=None):
    try:
        return db.execute('SELECT lumen_audio_device(%s,%s) AS revision',
                          (user['device_id'], revision)).fetchone()['revision']
    except InsufficientPrivilege:
        raise HTTPException(403, 'Die ursprüngliche Audio-Gerätefreigabe wurde geändert oder entzogen.') from None


def reader(db, user, *, area='tasks'):
    if area not in ('tasks', 'artifacts'):
        raise HTTPException(403, 'Dieser Audio-Ergebnisbereich ist nicht freigegeben.')
    from .desktop_app_session import lock
    lock(db, user, 'media')
    device(db, user)
    if area == 'artifacts':
        grant(db, user, 'artifacts')


def grant(db, user, area):
    try:
        db.execute('SELECT lumen_lock_desktop_device(%s,%s)', (user['device_id'], area))
    except InsufficientPrivilege:
        raise HTTPException(403, 'Eine gewählte Audio-Quelle ist für dieses Gerät nicht freigegeben.') from None


@contextmanager
def request(db, user, *, native=False):
    if user.get('desktop_app') != 'audio':
        if native and user.get('device_kind') == 'desktop' and not user.get('csrf'):
            revision = device(db, user)
            yield {'id': user['id'], 'device_id': user['device_id'], REVISION: revision}
            device(db, user, revision)
        else:
            yield user
        return
    reader(db, user)
    revision = device(db, user)
    yield {'id': user['id'], 'device_id': user['device_id'], REVISION: revision}
    reader(db, user)
    device(db, user, revision)


def source_access(db, user, identities, refs, media_file=None):
    from .code_app_access import source_access as sources
    sources(db, user, identities, refs)
    if media_file:
        row = db.execute("SELECT *,lumen_photo_contains(workspace_id,folder_id) AS photo FROM files WHERE id=%s AND NOT trashed",
                         (media_file,)).fetchone()
        if not row:
            raise HTTPException(404, 'Die Aufnahme ist nicht mehr verfügbar.')
        from .mobile_devices import file_area
        grant(db, user, file_area(row))


def source_areas(db, user):
    device(db, user, user[REVISION])
    available = {'tasks'}
    for area in ('memory', 'artifacts', 'drive', 'photos'):
        try:
            with db.transaction():
                grant(db, user, area)
                available.add(area)
        except HTTPException as error:
            if error.status_code != 403:
                raise
    return available


def submit(body, user):
    from .jobs import submit as ordinary_submit
    with connection(user['id']) as db, request(db, user, native=True) as actor:
        refs = [ref.model_dump(mode='json') for ref in body.attachments]
        source_access(db, actor, body.context_ids, refs, body.media_file)
        task = ordinary_submit(body, actor, transaction=db)
        if not db.execute('SELECT lumen_audio_task(%s) AS revision', (task['id'],)).fetchone()['revision']:
            try:
                db.execute('SELECT lumen_bind_audio_task(%s,%s,%s)',
                           (task['id'], actor['device_id'], actor[REVISION]))
            except InsufficientPrivilege:
                raise HTTPException(403, 'Dieser Audio-Auftrag gehört nicht zu dieser Gerätefreigabe.') from None
        if task['tool_device_id'] != actor['device_id']:
            raise HTTPException(403, 'Dieser Audio-Auftrag stammt von einem anderen Gerät.')
        task_guard(db, task['id'])
        return task


def _sources(db, task, *, user=None):
    if user:
        source_access(db, user, task['context_ids'], task['attachments'], task['media_file'])
    # Retain the exact live references and their memberships through publication.
    references = [ref for ref in task['attachments'] if ref['mode'] == 'reference']
    stores = set()
    for table, identities in (
        ('documents', list(task['context_ids']) + [ref['id'] for ref in references if ref['kind'] == 'note']),
        ('files', [ref['id'] for ref in references if ref['kind'] == 'file']),
        ('tasks', [ref['id'] for ref in references if ref['kind'] == 'conversation']),
    ):
        if identities:
            rows = db.execute('SELECT workspace_id FROM ' + table + ' WHERE id=ANY(%s::uuid[]) FOR SHARE', (identities,)).fetchall()
            stores.update(row['workspace_id'] for row in rows)
    if stores:
        # Like the shared file consumer: only this concrete actor's membership
        # rows need the service role for row-lock permission; restore RLS first.
        actor = db.execute('SELECT lumen_uid() AS id').fetchone()['id']
        with db.transaction():
            db.execute('RESET ROLE')
            found = db.execute('SELECT workspace_id FROM memberships WHERE workspace_id=ANY(%s::uuid[]) AND user_id=%s FOR SHARE', (list(stores), actor)).fetchall()
            db.execute('SET LOCAL ROLE lumen_app')
            if {row['workspace_id'] for row in found} != stores:
                raise HTTPException(403, 'Eine Audio-Quellfreigabe wurde entzogen.')
    from .context import sources, validate
    sources(db, task['context_ids'], destination=task['workspace_id'])
    validate(db, task['attachments'], destination=task['workspace_id'])


def task_guard(db, identity, *, original_authority=True):
    if db.execute('SELECT current_role AS role').fetchone()['role'] != 'lumen_app':
        with db.transaction():
            db.execute('SET LOCAL ROLE lumen_app')
            bound = task_guard(db, identity, original_authority=original_authority)
            db.execute('RESET ROLE')
            return bound
    try:
        revision = db.execute('SELECT lumen_audio_task(%s,%s) AS revision',
                              (identity, original_authority)).fetchone()['revision']
    except InsufficientPrivilege:
        raise HTTPException(403, 'Die ursprüngliche Audio-Auftragsfreigabe ist nicht mehr gültig.') from None
    if revision is None:
        return None
    task = db.execute('SELECT * FROM tasks WHERE id=%s', (identity,)).fetchone()
    actor = {'id': task['actor_id'], 'device_id': task['tool_device_id']} if original_authority else None
    _sources(db, task, user=actor)
    return task


def read_task(db, identity, user, *, area='tasks'):
    reader(db, user, area=area)
    task = db.execute('SELECT * FROM tasks WHERE id=%s AND actor_id=%s', (identity, user['id'])).fetchone()
    if not task or task['kind'] not in KINDS or task['tools_enabled'] or task['target'] != 'server':
        raise HTTPException(404, 'Dieser Auftrag gehört nicht zu Audio Studio.')
    task_guard(db, identity, original_authority=False)
    _sources(db, task, user=user)
    reader(db, user, area=area)
    # Speech is a WAV artifact; it must never inherit the Markdown byte contract.
    return task['kind'] != 'speech'

