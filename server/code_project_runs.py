"""Internal coding registry. No routes, worker dispatch, or model-selected identities."""
import hashlib
import json
from uuid import uuid4
from psycopg.types.json import Jsonb
from fastapi import HTTPException
from .code_library import record
from . import code_project_storage as snapshots


def entry(db, identity, user=None):
    item = record(db, identity, True)
    if (item['kind'] != 'code' or item['archived']
            or user is not None and str(item['owner_id']) != str(user['id'])):
        raise HTTPException(409, 'Das Code-Projekt ist nicht zur Bearbeitung verfügbar.')
    if item['project_id']:
        from .project_collections import project
        project(db, item['project_id'])
    return item


def initialize(db, identity, user, files, *, entry_revision):
    item = entry(db, identity, user)
    if item['revision'] != entry_revision:
        raise HTTPException(409, 'Code-Projekt inzwischen geändert.')
    if db.execute('SELECT 1 FROM code_project_repos WHERE entry_id=%s', (identity,)).fetchone():
        raise HTTPException(409, 'Das Code-Projekt hat bereits eine gespeicherte Fassung.')
    with snapshots.store(db, identity, files) as snapshot:
        return db.execute('INSERT INTO code_project_repos(entry_id,owner_id,snapshot) VALUES(%s,%s,%s) RETURNING *',
                          (identity, user['id'], Jsonb(snapshot))).fetchone()


def start(db, identity, user, *, prompt, entry_revision, repo_revision, idempotency_key):
    from .jobs import TaskRequest, submit
    if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20000
            or not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 80):
        raise HTTPException(422, 'Ungültiger Coding-Auftrag.')
    request_hash = hashlib.sha256(json.dumps([prompt, entry_revision, repo_revision], separators=(',', ':')).encode()).hexdigest()
    item = entry(db, identity, user)
    repo = db.execute('SELECT * FROM code_project_repos WHERE entry_id=%s FOR UPDATE', (identity,)).fetchone()
    if not repo:
        raise HTTPException(409, 'Bitte zuerst Code-Projektdateien bereitstellen.')
    previous = db.execute('SELECT * FROM code_project_runs WHERE entry_id=%s AND idempotency_key=%s', (identity, idempotency_key)).fetchone()
    if previous:
        if previous['request_hash'] != request_hash:
            raise HTTPException(409, 'Auftrags-ID wurde bereits anders verwendet.')
        return previous
    if item['revision'] != entry_revision or repo['revision'] != repo_revision:
        raise HTTPException(409, 'Code-Projekt oder Dateien inzwischen geändert.')
    # An interrupted/cancelled task cannot retain the project's active-run slot.
    db.execute("""UPDATE code_project_runs r SET state=CASE WHEN r.generation<>t.generation THEN 'interrupted' WHEN t.state IN ('completed','cancelled','failed','interrupted') THEN t.state ELSE 'interrupted' END,updated=now() FROM tasks t
        WHERE r.entry_id=%s AND r.task_id=t.id AND r.state IN ('queued','running')
        AND (t.state IN ('completed','cancelled','failed','interrupted') OR r.created<now()-interval '10 minutes' OR r.generation<>t.generation)""", (identity,))
    if db.execute("SELECT 1 FROM code_project_runs WHERE entry_id=%s AND state IN ('queued','running')", (identity,)).fetchone():
        raise HTTPException(409, 'Für dieses Code-Projekt läuft bereits ein Auftrag.')
    # A public /tasks caller cannot pre-seed the private run's random task key.
    run_id = uuid4()
    task = submit(TaskRequest(prompt=prompt, kind='assistant', idempotency_key='coding:'+str(run_id)), user, transaction=db)
    db.execute('UPDATE tasks SET tools_enabled=false WHERE id=%s', (task['id'],))
    run = db.execute('''INSERT INTO code_project_runs(id,entry_id,owner_id,task_id,generation,entry_revision,repo_revision,idempotency_key,request_hash,base_snapshot)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *''',
        (run_id, identity, user['id'], task['id'], task['generation'], entry_revision, repo_revision, idempotency_key, request_hash, Jsonb(repo['snapshot']))).fetchone()
    db.execute('UPDATE code_library SET last_task=%s,last_used=now() WHERE id=%s', (task['id'], identity))
    return run


def execution_origin(db, task, areas=('code', 'tasks')):
    from psycopg.errors import InsufficientPrivilege, UndefinedFunction
    from .mobile_devices import task_scope, lock

    if not task or task['actor_id'] != db.execute('SELECT lumen_uid() AS id').fetchone()['id']:
        raise HTTPException(403, 'Die Coding-Ausführung gehört nicht zu diesem Konto.')
    try:
        scopes = task_scope(dict(task))
    except RuntimeError:
        raise HTTPException(403, 'Die Coding-Gerätefreigabe wurde entzogen.') from None
    if scopes is not None:
        if not set(areas) <= scopes:
            raise HTTPException(403, 'Die Coding-Gerätefreigabe wurde entzogen.')
        user = dict(id=task['actor_id'], device_id=task['tool_device_id'], device_kind='mobile')
        for area in areas:
            lock(db, user, area)
    elif task['tool_device_id'] is not None:
        try:
            for area in areas:
                db.execute('SELECT lumen_lock_desktop_device(%s,%s)', (task['tool_device_id'], area))
        except InsufficientPrivilege:
            raise HTTPException(403, 'Die Coding-Gerätefreigabe wurde entzogen.') from None
        except UndefinedFunction:
            raise HTTPException(503, 'Die Native-Coding-Voraussetzung ist nicht verfügbar.') from None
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


def complete(db, task_id, generation, files):
    run = guard(db, task_id, generation)
    with snapshots.store(db, run['entry_id'], files) as snapshot:
        guard(db, task_id, generation)
        changed = db.execute('''UPDATE code_project_repos SET snapshot=%s,revision=revision+1,updated=now()
            WHERE entry_id=%s AND revision=%s RETURNING entry_id''',
            (Jsonb(snapshot), run['entry_id'], run['repo_revision'])).fetchone()
        if not changed:
            raise HTTPException(409, 'Projektdateien inzwischen geändert; Ergebnis nicht übernommen.')
        db.execute("UPDATE code_project_runs SET state='completed',result_snapshot=%s,updated=now() WHERE id=%s", (Jsonb(snapshot), run['id']))
        return dict(id=run['id'], snapshot=snapshot, revision=run['repo_revision']+1)
