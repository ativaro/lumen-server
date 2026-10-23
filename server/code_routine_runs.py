"""Explicit mobile routine runs reuse the scheduler's task and revision contract."""
from uuid import UUID, uuid4
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege
from .db import connection


def guard(db, task):
    key = task['idempotency_key'] or ''
    if not key.startswith('cr:'):
        return False
    try:
        _, device, version, token = key.split(':')
        device = UUID(hex=device); UUID(hex=token); version = int(version)
        if version < 1 or task['tool_device_id'] != device:
            raise ValueError()
        db.execute('SELECT lumen_lock_code_workflow_device(%s,%s)', (device, version))
    except (ValueError, TypeError, InsufficientPrivilege):
        raise HTTPException(403, 'Die ursprüngliche Routine-Gerätefreigabe wurde geändert.') from None
    row = db.execute('SELECT * FROM routines WHERE id=%s AND user_id=%s FOR SHARE', (task['routine_id'], task['actor_id'])).fetchone()
    if (not row or row['revision'] != task['routine_revision'] or not task['manual_run']
            or row['project_item_id'] is not None or row['watch_project'] or row.get('code_plan')
            or task['kind'] != row['kind'] or task['prompt'] != (row['prompt'] or row['name'])
            or task['context_ids'] != row['source_ids'] or task['service_refs'] != row['service_refs']
            or task['target'] != 'server' or task['tools_enabled'] or task['parent_id'] is not None
            or task['attachments'] or task['media_file'] or task['photo_import_id']):
        raise HTTPException(403, 'Die gespeicherte Routine-Ausführung wurde geändert.')
    for area in ({'services'} if row['service_refs'] else set()) | ({'backup'} if row['kind']=='backup_check' else {'household'} if row['kind']=='household_check' else set()):
        try:db.execute('SELECT lumen_lock_code_area(%s,%s)',(device,area))
        except InsufficientPrivilege:raise HTTPException(403,'Diese Routinequelle ist für das Gerät nicht mehr freigegeben.') from None
    return True


def start(identity, body, user):
    from .code_app_access import request, device, REVISION
    from .routines import validate_sources
    from .jobs import submit, TaskRequest, public_task
    from .content import access
    from .service_tasks import references
    with connection(user['id']) as db, request(db, user) as principal:
        row = db.execute('SELECT * FROM routines WHERE id=%s AND user_id=%s FOR UPDATE', (identity, user['id'])).fetchone()
        if not row:raise HTTPException(404, 'Routine nicht gefunden.')
        if row['revision'] != body.revision:raise HTTPException(409, 'Routine inzwischen geändert. Bitte neu laden.')
        if row['project_item_id'] or row['watch_project'] or row.get('code_plan'):
            raise HTTPException(409, 'Diesen Ablauf direkt in Code öffnen.')
        access(user, row['workspace_id'], True)
        validate_sources(db, row['source_ids'], destination=row['workspace_id'])
        if references(db, [UUID(r['id']) for r in row['service_refs']], user, row['workspace_id']) != row['service_refs']:
            raise HTTPException(409, 'Dienstfreigaben wurden geändert.')
        proof = device(db, principal)
        for area in ({'services'} if row['service_refs'] else set()) | ({'backup'} if row['kind']=='backup_check' else {'household'} if row['kind']=='household_check' else set()):
            try:db.execute('SELECT lumen_lock_code_area(%s,%s)',(proof['device_id'],area))
            except InsufficientPrivilege:raise HTTPException(403,'Diese Routinequelle ist für das Gerät nicht freigegeben.') from None
        key = 'cr:' + UUID(str(proof['device_id'])).hex + ':' + str(proof[REVISION]) + ':' + body.idempotency_key.hex
        previous = db.execute('SELECT * FROM tasks WHERE actor_id=%s AND idempotency_key=%s', (user['id'], key)).fetchone()
        if previous:
            if previous['routine_id'] != identity or previous['routine_revision'] != row['revision']:
                raise HTTPException(409, 'Durchlauf-ID wurde bereits anders verwendet.')
            guard(db, previous)
            return public_task(previous)
        task = submit(TaskRequest(prompt=row['prompt'] or row['name'], kind=row['kind'], target='server',
            context_ids=[UUID(x) for x in row['source_ids']], service_ids=[UUID(x['id']) for x in row['service_refs']],
            idempotency_key='rnew:'+uuid4().hex), {'id': user['id'], 'device_id': proof['device_id']}, transaction=db)
        task = db.execute('''UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true,tools_enabled=false,idempotency_key=%s
            WHERE id=%s RETURNING *''', (identity,row['revision'],key,task['id'])).fetchone()
        guard(db, task)
        return public_task(task)
