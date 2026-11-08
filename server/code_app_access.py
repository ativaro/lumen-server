"""Explicit Code automation delegation to its original paired device and grant revision."""
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege

# Persisted key retained for existing runs; the locked device row decides Mobile/Desktop.
REVISION = 'desktop_code_revision'
_source_checks = ContextVar('code_source_checks', default=frozenset())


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
    if user.get('device_kind') == 'mobile':
        from .mobile_devices import lock
        lock(db,user,'code')
        lock(db,user,'tasks')
        principal=device(db,user)
        yield principal
        lock(db,user,'code')
        lock(db,user,'tasks')
        device(db,principal,principal[REVISION])
        return
    if user.get('desktop_app')=='inbox' and user.get('inbox_code'):
        from .inbox_rules import code_actor
        principal=code_actor(db,user)
        yield principal
        code_actor(db,user)
        return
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
    source_access(db,user,[],refs)
    areas=set()
    for node in plan['nodes']:
        kind = node['kind']
        if kind=='manual' and plan['version']==3 and any(b['kind'] in ('tasks','changes') or b.get('project_id') for b in config(node).get('blocks',[])):
            areas.add('projects')
        if kind=='manual' and plan['version']==3 and any(b['kind']=='inbox_tasks' for b in config(node).get('blocks',[])):
            areas.add('inbox')
        if kind in ('project_note', 'create_task') or kind == 'manual' and plan['version']==3 and config(node)['kind'] == 'project':
            areas.add('projects')
        elif kind == 'save_note':
            areas.add('notes')
        elif kind == 'save_file':
            areas.add('artifacts')
        elif kind == 'notify':
            areas.add('notifications')
        elif kind == 'mail_action':
            areas.add('inbox')
            if config(node)['action']=='attachments':
                areas.add('drive')
            if config(node)['action']=='project':
                areas.add('projects')
    try:
        for area in sorted(areas):
            db.execute('SELECT lumen_lock_code_area(%s,%s)', (user['device_id'], area))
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
    from .code_routine_runs import guard as routine_guard
    routine_task=db.execute('SELECT * FROM tasks WHERE id=%s', (identity,)).fetchone()
    if routine_task and routine_guard(db,routine_task):
        return True
    if tool_guard(db,identity):
        return True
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


def cancel_block_child(db,run,identity,user):
    """Stop this exact AI step under its saved Code proof, without reading its result.

    Foreground callers retain the current app/session locks on this transaction.
    A browser-origin run keeps the ordinary task control/reader boundary.
    """
    from .jobs import cancel_in_transaction,cancel_task_effect
    if REVISION not in run['value']:
        return cancel_in_transaction(db,identity,user)
    run_actor(db,run,user)
    if not task_guard(db,identity):
        raise HTTPException(403,'Dieser Auftrag gehört nicht zum Code-Durchlauf.')
    task=db.execute('SELECT * FROM tasks WHERE id=%s FOR UPDATE',(identity,)).fetchone()
    step=run['value']['steps'][run['cursor']]
    if (not task or str(task['actor_id'])!=str(run['owner_id']) or str(user['id'])!=str(run['owner_id'])
            or str(task['tool_device_id'])!=run['value'].get('device_id')
            or str(identity)!=step.get('task_id')
            or not task['idempotency_key'].startswith('block:'+str(run['id'])+':')
            or (run['value']['plan']['nodes'][run['cursor']]['kind'] not in ('agent','tool') and (task['kind']!='text_transform' or task['tools_enabled']))):
        raise HTTPException(403,'Dieser Auftrag gehört nicht zum aktuellen Code-Schritt.')
    cancel_task_effect(db,task)
    task_guard(db,identity)


def reader(db, user, *, area='tasks'):
    if area not in ('tasks','artifacts'):
        raise HTTPException(403, 'Dieser Code-Ergebnisbereich ist nicht freigegeben.')
    from .code_project_access import current_reader
    current_reader(db,user,result=area=='artifacts')
    device(db,user)


def read_task(db, identity, user, *, area='tasks'):
    reader(db,user,area=area)
    from .code_project_access import task_origin
    if task_origin(db, identity, executing=False):
        return True
    tool_bound=tool_guard(db,identity)
    from .code_library import task_entries
    task=db.execute('SELECT actor_id FROM tasks WHERE id=%s', (identity,)).fetchone()
    plan=db.execute('SELECT lumen_code_plan_task_readable(%s) AS valid',(identity,)).fetchone()['valid']
    if plan is False:
        raise HTTPException(403, 'Die gespeicherte Code-Vorschlagsbindung wurde geändert.')
    if not task or task['actor_id']!=user['id'] or not tool_bound and plan is None and not task_entries(db,identity):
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


def source_access(db,user,identities,attachments):
    """Lock concrete source capabilities before reading or snapshotting any content."""
    areas={{'note':'memory','memory':'memory_sync','project':'projects'}[row['kind']] for row in db.execute(
        'SELECT DISTINCT kind FROM documents WHERE id=ANY(%s::uuid[])',(identities,)).fetchall()}
    areas|={{'note':'memory','file':'artifacts','conversation':'tasks'}[ref['kind']] for ref in attachments}
    files=[ref['id'] for ref in attachments if ref['kind']=='file']
    if files:
        from .mobile_devices import file_area
        areas|={file_area(row) for row in db.execute(
            'SELECT purpose,lumen_photo_contains(data_owner,folder_id) AS photo FROM files WHERE id=ANY(%s::uuid[])',
            (files,)).fetchall()}
    try:
        for area in sorted(areas):
            db.execute('SELECT lumen_lock_code_area(%s,%s)',(user['device_id'],area))
    except InsufficientPrivilege:
        raise HTTPException(403,'Eine gewählte Quelle ist für dieses Code-Gerät nicht freigegeben.') from None


def source_areas(db,user):
    """Only classify picker candidates; never return the device's full capability set."""
    if REVISION not in user:
        return None
    device(db,user,user[REVISION])
    available={'tasks'}  # The Code request already holds both Code and Tasks.
    for area in ('memory','artifacts','drive','photos'):
        try:
            with db.transaction():
                db.execute('SELECT lumen_lock_code_area(%s,%s)',(user['device_id'],area))
                available.add(area)
        except InsufficientPrivilege:
            pass
    return available


def _tool_task(db,identity,*,hold_task=True):
    try:
        if not db.execute('SELECT lumen_lock_code_tool_task(%s,%s) AS bound',(identity,hold_task)).fetchone()['bound']:
            from .code_block_agents import guard
            candidate=db.execute('SELECT * FROM tasks WHERE id=%s',(identity,)).fetchone()
            run=guard(db,candidate) if candidate and candidate.get('tool_device_id') else None
            if not run or run['testing'] or candidate['kind']!='assistant':
                return None
            device(db,{'id':run['owner_id'],'device_id':run['value']['device_id']},run['value'][REVISION])
    except InsufficientPrivilege:
        raise HTTPException(403,'Die ursprüngliche Werkzeug- oder Gerätefreigabe ist nicht mehr gültig.') from None
    task=db.execute('SELECT * FROM tasks WHERE id=%s',(identity,)).fetchone()
    return task


def _tool_sources(db,task):
    # Nested conversation readers re-enter this exact proof; its outer check owns the source walk.
    key = (id(db), str(task['id']), task['generation'])
    active = _source_checks.get()
    if key in active:
        return
    token = _source_checks.set(active | {key})
    try:
        _check_tool_sources(db, task)
    finally:
        _source_checks.reset(token)


def _check_tool_sources(db,task):
    source_access(db,{'device_id':task['tool_device_id']},task['context_ids'],task['attachments'])
    from .context import sources,validate
    sources(db,task['context_ids'],destination=task['data_owner'])
    from .proposals import source_reference
    refs=[source_reference(db,task['id'],ref,task['data_owner']) for ref in task['attachments']]
    validate(db,refs,destination=task['data_owner'])
    # A bound assistant uses normal live tools. It must not inherit the pure-plan
    # worker shortcut which has no dynamic reads to validate.
    from .assistant_tools import validate_reads
    validate_reads(db,task,[str(task['id'])])


def tool_guard(db,identity,*,hold_task=True):
    task=_tool_task(db,identity,hold_task=hold_task)
    if task is None:
        return False
    _tool_sources(db,task)
    return True


def proposal_task(db,identity,*,recovery=False):
    """Only a saved assistant tool may author proposals; pure app jobs may not.

    Human undo uses the immutable proposal's own CAS, not the old read
    receipt: applying that exact proposal has intentionally advanced its source.
    The original device, entry revision and task contract still remain locked.
    """
    task=_tool_task(db,identity)
    if task is None:
        return None
    if not recovery:
        _tool_sources(db,task)
    return task['tool_device_id']


def bind_tool(db,task,user,item):
    try:
        db.execute('SELECT lumen_bind_code_tool_task(%s,%s,%s,%s,%s)',
                   (task['id'],user['device_id'],user[REVISION],item['id'],item['revision']))
    except InsufficientPrivilege:
        raise HTTPException(403,'Dieses Werkzeug kann nicht an die ursprüngliche Gerätefreigabe gebunden werden.') from None
    tool_guard(db,task['id'])
    return task


@contextmanager
def invocation(task):
    """Retain original device/entry authority through the unchanged target tool."""
    if not task.get('id'):
        # The existing read-only MCP catalogue can invoke without a queued task.
        yield {}
        return
    from .db import connection
    with connection(task['actor_id']) as db:
        # Target tools may change their own task (e.g. to wait for approval), so
        # this boundary holds device/entry rights, not a cross-connection task lock.
        from .code_block_agents import guard
        guard(db,task,required=True)
        bound=tool_guard(db,task['id'],hold_task=False)
        # Existing Code tools can create durable automations. Carry the same
        # revision into those typed producers while its device row stays locked.
        delegated=device(db,{'id':task['actor_id'],'device_id':task['tool_device_id']}) if bound else {}
        yield delegated
        if bound:
            tool_guard(db,task['id'],hold_task=False)
