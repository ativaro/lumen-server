"""Internal coding registry. No routes, worker dispatch, or model-selected identities."""
import hashlib
import json
from uuid import uuid4
from psycopg.types.json import Jsonb
from psycopg import sql
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege, UndefinedFunction, UndefinedTable
from .code_library import record
from .db import connection
from . import code_project_storage as snapshots


def entry(db, identity, user=None):
    item = record(db, identity, True)
    if (item['kind'] != 'code' or item['archived']
            or user is not None and str(item['owner_id']) != str(user['id'])):
        raise HTTPException(409, 'Das Code-Projekt ist nicht zur Bearbeitung verfügbar.')
    if item['project_id']:
        project_access(db, item['project_id'])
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


def initialize(db, identity, user, files, *, entry_revision):
    item = entry(db, identity, user)
    if item['revision'] != entry_revision:
        raise HTTPException(409, 'Code-Projekt inzwischen geändert.')
    if db.execute('SELECT 1 FROM code_project_repos WHERE entry_id=%s', (identity,)).fetchone():
        raise HTTPException(409, 'Das Code-Projekt hat bereits eine gespeicherte Fassung.')
    with snapshots.store(db, identity, files) as snapshot:
        return db.execute('INSERT INTO code_project_repos(entry_id,owner_id,snapshot) VALUES(%s,%s,%s) RETURNING *',
                          (identity, user['id'], Jsonb(snapshot))).fetchone()


def start(db, identity, user, *, prompt, entry_revision, repo_revision, idempotency_key, files=None, mode='build', seed_run_id=None, attachments=None):
    from .jobs import TaskRequest, submit
    from .context import ContextRef
    if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20000
            or not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 80):
        raise HTTPException(422, 'Ungültiger Coding-Auftrag.')
    request_parts = [prompt, entry_revision, repo_revision]
    refs = [ContextRef.model_validate(ref) for ref in (attachments or [])]
    if refs:
        request_parts.append({'attachments': [ref.model_dump(mode='json') for ref in refs]})
    if mode not in ('plan', 'build') or mode == 'plan' and files is not None:
        raise HTTPException(422, 'Planen erlaubt keine Dateiänderungen.')
    if mode != 'build':
        request_parts.append(mode)
    if seed_run_id is not None:
        if files is not None:
            raise HTTPException(422, 'Eine manuelle Prüffassung hat keinen Fortsetzungsauftrag.')
    if files is not None:
        request_parts.append(hashlib.sha256(snapshots.encode(files)).hexdigest())
    request_hash = hashlib.sha256(json.dumps(request_parts, separators=(',', ':')).encode()).hexdigest()
    from .code_project_results import current_reader
    current_reader(db, user, result=True)
    revision = None
    if user.get('device_id'):
        from .code_app_access import device, REVISION
        revision = device(db, user)[REVISION]
    item = entry(db, identity, user)
    if item['definition'].get('verification', 'text') not in ('text', 'python'):
        raise HTTPException(422, 'Bitte eine verfügbare Code-Prüfung auswählen.')
    repo = db.execute('SELECT * FROM code_project_repos WHERE entry_id=%s FOR UPDATE', (identity,)).fetchone()
    if not repo:
        raise HTTPException(409, 'Bitte zuerst Code-Projektdateien bereitstellen.')
    if seed_run_id is not None:
        seed_ref = db.execute('SELECT result_snapshot FROM code_project_runs WHERE id=%s AND entry_id=%s AND owner_id=%s',
                              (seed_run_id, identity, user['id'])).fetchone()
        if not seed_ref or not seed_ref['result_snapshot']:
            raise HTTPException(404, 'Die Ausgangs-Prüffassung ist nicht verfügbar.')
        request_parts.append({'seed_run_id': str(seed_run_id), 'sha256': seed_ref['result_snapshot']['sha256']})
        request_hash = hashlib.sha256(json.dumps(request_parts, separators=(',', ':')).encode()).hexdigest()
    previous = db.execute('SELECT * FROM code_project_runs WHERE entry_id=%s AND idempotency_key=%s', (identity, idempotency_key)).fetchone()
    if previous:
        if previous['request_hash'] != request_hash:
            raise HTTPException(409, 'Auftrags-ID wurde bereits anders verwendet.')
        origin(db, previous['id'])
        current_reader(db, user, result=True)
        return previous
    if item['revision'] != entry_revision or repo['revision'] != repo_revision:
        raise HTTPException(409, 'Code-Projekt oder Dateien inzwischen geändert.')
    seed = None
    if seed_run_id is not None:
        from .code_project_results import candidate
        value = candidate(db, identity, seed_run_id, entry_revision, user)
        seed = db.execute('SELECT * FROM code_project_runs WHERE id=%s AND entry_id=%s AND owner_id=%s',
                          (seed_run_id, identity, user['id'])).fetchone()
        if (not seed or value['manifest']['state'] != 'completed' or seed['mode'] != 'build'
                or seed['applied_revision'] is not None or seed['base_snapshot'] != repo['snapshot']
                or seed['repo_revision'] != repo_revision):
            raise HTTPException(409, 'Diese Prüffassung kann nicht auf dem aktuellen Dateistand fortgesetzt werden.')
    # An interrupted/cancelled task cannot retain the project's active-run slot.
    db.execute("""UPDATE code_project_runs r SET state=CASE WHEN r.generation<>t.generation THEN 'interrupted' WHEN t.state IN ('completed','cancelled','failed','interrupted') THEN t.state ELSE 'interrupted' END,updated=now() FROM tasks t
        WHERE r.entry_id=%s AND r.task_id=t.id AND r.state IN ('queued','running')
        AND (t.state IN ('completed','cancelled','failed','interrupted') OR r.created<now()-interval '10 minutes' OR r.generation<>t.generation)""", (identity,))
    if db.execute("SELECT 1 FROM code_project_runs WHERE entry_id=%s AND state IN ('queued','running')", (identity,)).fetchone():
        raise HTTPException(409, 'Für dieses Code-Projekt läuft bereits ein Auftrag.')
    # A public /tasks caller cannot pre-seed the private run's random task key.
    run_id = uuid4()
    # The actual request was checked above. Only this captured actor crosses the
    # generic queue producer; the private origin is bound in the same transaction.
    delegated = {'id': user['id'], **({'device_id': user['device_id']} if user.get('device_id') else {})}
    if refs and user.get('device_id'):
        source_permissions(db, delegated, [ref.model_dump(mode='json') for ref in refs])
    task = submit(TaskRequest(prompt=prompt, kind='assistant', attachments=refs,
                              idempotency_key='coding:'+str(run_id)), delegated, transaction=db)
    db.execute('UPDATE tasks SET tools_enabled=true WHERE id=%s', (task['id'],))
    def insert(manual=None):
        return db.execute('''INSERT INTO code_project_runs(id,entry_id,owner_id,task_id,generation,entry_revision,repo_revision,idempotency_key,request_hash,base_snapshot,manual_snapshot,mode,seed_run_id)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *''',
            (run_id, identity, user['id'], task['id'], task['generation'], entry_revision, repo_revision, idempotency_key, request_hash, Jsonb(repo['snapshot']), Jsonb(manual) if manual is not None else None, mode, seed_run_id)).fetchone()
    if seed is not None:
        run=insert(seed['result_snapshot'])
    elif files is None:
        run=insert()
    else:
        with snapshots.store(db,identity,files) as manual:
            run=insert(manual)
    try:
        db.execute('SELECT lumen_bind_code_project_origin(%s,%s,%s,%s)',
                   (run['id'], user.get('device_id'), revision, user.get('csrf')))
    except InsufficientPrivilege:
        raise HTTPException(403, 'Der Coding-Auftrag benötigt seine ursprüngliche Konto- oder Gerätefreigabe.') from None
    except (UndefinedFunction, UndefinedTable):
        raise HTTPException(503, 'Die Coding-Freigabeverwaltung ist noch nicht verfügbar.') from None
    db.execute('UPDATE code_library SET last_task=%s,last_used=now() WHERE id=%s', (task['id'], identity))
    current_reader(db, user, result=True)
    return run


def source_permissions(db, user, refs):
    if not refs or not user.get('device_id'):
        return
    # Device metadata is registry-private; all source authority stays on the borrowed actor transaction.
    with connection() as registry:
        kind = registry.execute('SELECT kind FROM devices WHERE id=%s AND user_id=%s', (user['device_id'], user['id'])).fetchone()
    if kind and kind['kind'] == 'mobile':
        from .context import mobile_source_access
        for ref in refs:
            mobile_source_access(db, {**user, 'device_kind': 'mobile'}, ref)
    else:
        from .code_app_access import source_access
        source_access(db, user, [], refs)


def origin(db, identity):
    try:
        with db.transaction():
            for _ in range(32):
                if not db.execute('SELECT lumen_lock_code_project_origin(%s) AS valid', (identity,)).fetchone()['valid']:
                    raise InsufficientPrivilege()
                task = db.execute('SELECT t.* FROM tasks t JOIN code_project_runs r ON r.task_id=t.id WHERE r.id=%s', (identity,)).fetchone()
                if task:
                    from .context import validate
                    source_permissions(db, {'id': task['actor_id'], 'device_id': task['tool_device_id']}, task['attachments'])
                    validate(db, task['attachments'], destination=task['data_owner'])
                run = db.execute('SELECT seed_run_id,entry_id,owner_id,manual_snapshot FROM code_project_runs WHERE id=%s', (identity,)).fetchone()
                if not run or run['seed_run_id'] is None:
                    return
                seed = db.execute('SELECT entry_id,owner_id,result_snapshot FROM code_project_runs WHERE id=%s', (run['seed_run_id'],)).fetchone()
                if (not seed or (seed['entry_id'], seed['owner_id'], seed['result_snapshot']) !=
                        (run['entry_id'], run['owner_id'], run['manual_snapshot'])):
                    raise InsufficientPrivilege()
                identity = run['seed_run_id']
            raise HTTPException(409, 'Bitte diese Prüffassung übernehmen, bevor du weitere Änderungen darauf aufbaust.')
    except InsufficientPrivilege:
        raise HTTPException(403, 'Die ursprüngliche Coding-Freigabe ist nicht mehr gültig.') from None
    except (UndefinedFunction, UndefinedTable):
        raise HTTPException(503, 'Die Coding-Freigabeverwaltung ist noch nicht verfügbar.') from None


def task_origin(db, identity):
    role = db.execute('SELECT current_role AS role').fetchone()['role']
    if role != 'lumen_app':
        with db.transaction():
            db.execute('SET LOCAL ROLE lumen_app')
            valid = task_origin(db, identity)
            db.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(role)))
            return valid
    try:
        with db.transaction():
            if not db.execute('SELECT lumen_lock_code_project_task_origin(%s) AS valid', (identity,)).fetchone()['valid']:
                return False
    except InsufficientPrivilege:
        raise HTTPException(403, 'Die ursprüngliche Coding-Freigabe ist nicht mehr gültig.') from None
    except (UndefinedFunction, UndefinedTable):
        raise HTTPException(503, 'Die Coding-Freigabeverwaltung ist noch nicht verfügbar.') from None
    task = db.execute('SELECT * FROM tasks WHERE id=%s', (identity,)).fetchone()
    ref = db.execute('SELECT id,entry_id FROM code_project_runs WHERE task_id=%s', (identity,)).fetchone()
    if not ref:
        raise HTTPException(403, 'Die ursprüngliche Code-Zuordnung fehlt.')
    entry(db, ref['entry_id'])
    origin(db, ref['id'])
    from .assistant_tools import validate_reads
    validate_reads(db, {**task, '_coding_scope': True}, [str(identity)])
    return True


def execution_origin(db, task, areas=('code', 'tasks')):
    if not task or not set(areas) <= {'code', 'tasks', 'artifacts'}:
        raise HTTPException(403, 'Die Coding-Ausführung gehört nicht zu diesem Konto.')
    run = db.execute('SELECT id FROM code_project_runs WHERE task_id=%s', (task['id'],)).fetchone()
    if not run:
        raise HTTPException(403, 'Der Coding-Auftrag hat keine ursprüngliche Freigabe.')
    origin(db, run['id'])
    current = db.execute('SELECT actor_id,tool_device_id,generation FROM tasks WHERE id=%s', (task['id'],)).fetchone()
    if not current or any(task[key] != current[key] for key in ('actor_id','tool_device_id','generation')):
        raise HTTPException(403, 'Die ursprüngliche Coding-Freigabe wurde geändert.')
    return task['actor_id'], task['tool_device_id'], task['generation']


def guard(db, task_id, generation):
    ref = db.execute('SELECT entry_id FROM code_project_runs WHERE task_id=%s', (task_id,)).fetchone()
    if not ref:
        raise HTTPException(404, 'Coding-Auftrag nicht gefunden.')
    task = db.execute('SELECT * FROM tasks WHERE id=%s', (task_id,)).fetchone()
    origin = execution_origin(db, task)
    item = entry(db, ref['entry_id'])
    # Keep the same Entry -> repository -> run lock order as start and completion.
    db.execute('SELECT entry_id FROM code_project_repos WHERE entry_id=%s FOR UPDATE', (ref['entry_id'],)).fetchone()
    run = db.execute('''SELECT r.* FROM code_project_runs r JOIN tasks t ON t.id=r.task_id
        JOIN code_project_repos p ON p.entry_id=r.entry_id
        WHERE r.task_id=%s AND r.generation=%s AND t.generation=r.generation
        AND t.actor_id=r.owner_id AND t.state='running'
        AND r.state IN ('queued','running') AND r.entry_revision=%s AND r.repo_revision=p.revision
        FOR UPDATE OF r,t''', (task_id, generation, item['revision'])).fetchone()
    # WHERE may run before the last row-lock wait; check time after all locks are held.
    current = run and db.execute('''SELECT 1 FROM code_project_runs r JOIN tasks t ON t.id=r.task_id
        WHERE r.id=%s AND t.lease_until>clock_timestamp()
        AND r.created>clock_timestamp()-interval '10 minutes'
        AND t.actor_id=%s AND t.tool_device_id IS NOT DISTINCT FROM %s AND t.generation=%s''',
        (run['id'], *origin)).fetchone()
    if not current:
        raise HTTPException(409, 'Coding-Auftrag beendet, veraltet oder nicht mehr freigegeben.')
    return run


def prepare(db, task_id, generation, files, *, state='completed'):
    """Persist a candidate only; the project head changes solely on explicit Apply."""
    if state not in ('completed', 'failed'):
        raise HTTPException(422, 'Ungültiger Coding-Prüfstatus.')
    run = guard(db, task_id, generation)
    if run['mode'] == 'plan':
        raise HTTPException(403, 'Ein Plan-Lauf darf keine Prüffassung speichern.')
    with snapshots.store(db, run['entry_id'], files) as snapshot:
        guard(db, task_id, generation)
        db.execute('UPDATE code_project_runs SET state=%s,result_snapshot=%s,updated=now() WHERE id=%s',
                   (state, Jsonb(snapshot), run['id']))
        return dict(id=run['id'], snapshot=snapshot, revision=run['repo_revision'])
