"""Explicit Code automation delegation to its original paired device and grant revision."""
from contextlib import contextmanager
from uuid import UUID

from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege

REVISION = 'desktop_code_revision'


def device(db, user, revision=None):
    try:
        identity = UUID(str(user['device_id']))
        if revision is not None and (type(revision) is not int or revision < 1):
            raise ValueError('Invalid revision')
        proof = db.execute('SELECT lumen_uid() AS actor,lumen_lock_code_workflow_device(%s,%s) AS revision',
                            (identity, revision)).fetchone()
        if proof['actor']!=UUID(str(user['id'])):
            raise ValueError('Wrong actor')
        actual=proof['revision']
    except (KeyError, ValueError, TypeError, InsufficientPrivilege):
        raise HTTPException(403, 'Die ursprüngliche Code-Gerätefreigabe ist nicht mehr gültig.') from None
    return {'id': user['id'], 'device_id': identity, REVISION: actual}


@contextmanager
def request(db, user):
    if user.get('desktop_app') != 'code':
        yield user
        return
    from .desktop_app_session import lock
    lock(db, user, 'code')
    principal = device(db, user)
    yield principal
    # Publication still belongs to this current request; only the saved workflow outlives it.
    lock(db, user, 'code')
    device(db, principal, principal[REVISION])


def run_actor(db, run, user):
    value = run['value']
    if REVISION in value:
        if type(value[REVISION]) is not int or value[REVISION]<1:
            raise HTTPException(403,'Die gespeicherte Code-Gerätefreigabe ist unvollständig.')
        return device(db, {'id': run['owner_id'], 'device_id': value.get('device_id')}, value[REVISION])
    return {**user, **({'device_id': UUID(value['device_id'])} if value.get('device_id') else {})}


def effects(db, user, plan):
    if REVISION not in user:
        return
    device(db, user, user[REVISION])
    from .code_block_sources import references
    from .code_block_v3 import config
    if plan['version']==2:
        import json
        from .code_block_runs import source_ref
        refs=[source_ref(json.loads(node['config'])) for node in plan['nodes'] if node['kind']=='read_file']
    else:
        refs=references(plan)
    areas = {{'note': 'memory', 'file': 'artifacts', 'conversation': 'tasks'}[ref['kind']] for ref in refs}
    for node in plan['nodes']:
        kind = node['kind']
        if kind in ('project_note', 'create_task') or kind == 'manual' and plan['version']==3 and config(node)['kind'] == 'project':
            areas.add('projects')
        elif kind == 'save_note':
            areas.add('notes')
        elif kind == 'save_file':
            areas.add('artifacts')
        elif kind == 'notify':
            areas.add('notifications')
    try:
        for area in sorted(areas):
            db.execute('SELECT lumen_lock_desktop_device(%s,%s)', (user['device_id'], area))
    except InsufficientPrivilege:
        raise HTTPException(403, 'Ein Ziel oder eine Quelle ist für dieses Code-Gerät nicht mehr freigegeben.') from None


def task_guard(db, identity):
    """Hold the saved run/device/source rights inside the actual worker write transaction."""
    if db.execute('SELECT current_role AS role').fetchone()['role']!='lumen_app':
        # Queue coordinators borrow the actor's RLS, never their own service privilege.
        with db.transaction():
            db.execute('SET LOCAL ROLE lumen_app')
            bound=task_guard(db,identity)
            db.execute('RESET ROLE')
            return bound
    if db.execute('SELECT lumen_lock_code_plan_task(%s) AS bound',(identity,)).fetchone()['bound']:
        return True
    task = db.execute('SELECT actor_id,tool_device_id,idempotency_key,rerun_of FROM tasks WHERE id=%s', (identity,)).fetchone()
    if not task or not (task['rerun_of'] or task['idempotency_key'].startswith('block:')):
        return False
    lineage = db.execute('''WITH RECURSIVE lineage AS (
        SELECT id,rerun_of,idempotency_key FROM tasks WHERE id=%s UNION
        SELECT t.id,t.rerun_of,t.idempotency_key FROM tasks t JOIN lineage l ON t.id=l.rerun_of)
        SELECT idempotency_key FROM lineage''', (identity,)).fetchall()
    bound = []
    for ancestor in lineage:
        parts = ancestor['idempotency_key'].split(':')
        if len(parts)<3 or parts[0]!='block':
            continue
        try:
            run_id=UUID(parts[1])
        except ValueError:
            continue
        run=db.execute('SELECT * FROM code_block_runs WHERE id=%s AND value ? %s', (run_id, REVISION)).fetchone()
        if run and run['id'] not in [row['id'] for row in bound]:
            bound.append(run)
    if not bound:
        return False
    if len(bound)!=1 or task['actor_id']!=bound[0]['owner_id'] or str(task['tool_device_id'])!=bound[0]['value'].get('device_id'):
        raise HTTPException(403, 'Der Code-Auftrag gehört nicht zur ursprünglichen Gerätefreigabe.')
    run=bound[0]
    # The foreground editor takes Entry before Run; keep the same order here.
    item=db.execute('SELECT * FROM code_library WHERE id=%s FOR SHARE', (run['entry_id'],)).fetchone()
    current=db.execute('SELECT * FROM code_block_runs WHERE id=%s FOR SHARE', (run['id'],)).fetchone()
    if not item or not current or current['value'].get(REVISION)!=run['value'][REVISION] or current['value'].get('device_id')!=run['value'].get('device_id'):
        raise HTTPException(403, 'Die Code-Auftragsbindung ist nicht mehr gültig.')
    if current['state']=='cancelled':
        raise HTTPException(403, 'Die Code-Automation wurde abgebrochen.')
    if current['value']['plan']['version']==3:
        from .code_block_runtime import fence
        fence(db,item,current,{'id':task['actor_id']})
    else:
        if item['archived'] or item['revision']!=current['entry_revision']:
            raise HTTPException(409,'Die gespeicherte Code-Automation wurde geändert.')
        from .code_block_runs import check_sources
        check_sources(db,current['value']['plan'],run_actor(db,current,{'id':task['actor_id']}))
    return True


def reader(db, user, *, area='tasks'):
    if area not in ('tasks','artifacts'):
        raise HTTPException(403, 'Dieser Code-Ergebnisbereich ist nicht freigegeben.')
    from .code_project_results import current_reader
    current_reader(db,user,result=area=='artifacts')
    device(db,user)


def read_task(db, identity, user, *, area='tasks'):
    reader(db,user,area=area)
    from .code_library import task_entries
    task=db.execute('SELECT actor_id FROM tasks WHERE id=%s', (identity,)).fetchone()
    plan=db.execute('SELECT lumen_code_plan_task_readable(%s) AS valid',(identity,)).fetchone()['valid']
    if plan is False:
        raise HTTPException(403, 'Die gespeicherte Code-Vorschlagsbindung wurde geändert.')
    if not task or task['actor_id']!=user['id'] or plan is None and not task_entries(db,identity):
        raise HTTPException(404, 'Dieser Auftrag gehört nicht zur Code-Sammlung.')
    reader(db,user,area=area)
    return True


def bind_plan(db, task, user):
    if REVISION not in user:
        return task
    try:
        db.execute('SELECT lumen_bind_code_plan_task(%s,%s,%s)',(task['id'],user['device_id'],user[REVISION]))
    except InsufficientPrivilege:
        raise HTTPException(403,'Der Code-Vorschlag kann nicht an diese Gerätefreigabe gebunden werden.') from None
    return task
