"""Internal result commit for a future dispatcher; never accepts model-selected identities."""
import hashlib
import json
from uuid import UUID, uuid5
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from . import code_project_runs as runs, code_project_storage as snapshots
from .code_project_exec import PROFILE, MAX_OUTPUT
from .db import connection
from .mobile_devices import lock

MIME = 'application/vnd.lumen.coding-result+json'
MAX_MANIFEST = 2 * 1024**2
RECEIPT_KEYS = {'operation','exit_code','output','output_sha256','before_sha256','after_sha256','duration_ms','profile'}


def conflict():
    raise HTTPException(409, 'Das Coding-Ergebnis ist nicht vollständig oder gehört zu einer anderen geprüften Fassung.')


def artifact_id(run):
    return uuid5(UUID(str(run['id'])), 'coding-result:'+str(run['generation']))


def manifest(run, files, diff, test):
    digest = hashlib.sha256(snapshots.encode(files)).hexdigest()
    for operation, receipt in (('diff',diff), ('test_python',test)):
        if (not isinstance(receipt,dict) or set(receipt)!=RECEIPT_KEYS
                or receipt['operation']!=operation or receipt['profile']!=PROFILE
                or type(receipt['exit_code']) is not int or not -128<=receipt['exit_code']<=255
                or type(receipt['duration_ms']) is not int or not 0<=receipt['duration_ms']<=15000
                or not isinstance(receipt['output'],str) or len(receipt['output'])>MAX_OUTPUT):
            conflict()
        try: output=receipt['output'].encode('utf-8')
        except UnicodeError: conflict()
        if (len(output)>MAX_OUTPUT or hashlib.sha256(output).hexdigest()!=receipt['output_sha256']
                or receipt['before_sha256']!=run['base_snapshot']['sha256'] or receipt['after_sha256']!=digest):
            conflict()
    if diff['exit_code']!=int(digest!=run['base_snapshot']['sha256']): conflict()
    state='completed' if test['exit_code']==0 else 'failed'
    return dict(version=1,profile='python-v1',run_id=str(run['id']),entry_id=str(run['entry_id']),task_id=str(run['task_id']),
                generation=run['generation'],entry_revision=run['entry_revision'],base_repo_revision=run['repo_revision'],
                result_repo_revision=run['repo_revision']+int(state=='completed'),state=state,source_sha256=digest,
                files={name:hashlib.sha256(text.encode()).hexdigest() for name,text in files.items()},diff=diff,test=test)


def file_access(identity, user):
    # RLS deliberately hides foreign code bindings; this lookup only narrows generic file access.
    with connection() as db:
        bound=db.execute('SELECT r.owner_id FROM code_project_runs r JOIN tasks t ON t.id=r.task_id WHERE t.artifact_id=%s',(identity,)).fetchone()
    if bound:
        if str(bound['owner_id'])!=str(user['id']):raise HTTPException(404,'Datei nicht gefunden.')
        if user.get('device_id'):
            from .devices import require
            require(user,'code');require(user,'artifacts')
        with connection(user['id']) as db:
            lock(db,user,'code');lock(db,user,'artifacts')


def read(db, run, task):
    from .storage import Objects, dedicated, target
    if (run['state'] not in ('completed','failed') or task['state']!=run['state']
            or task['generation']!=run['generation'] or task['artifact_id']!=artifact_id(run) or not run['result_snapshot']):
        conflict()
    row=db.execute('SELECT * FROM files WHERE id=%s AND author_id=%s',(task['artifact_id'],run['owner_id'])).fetchone()
    if (not row or row['purpose']!='task_result' or row['mime']!=MIME or row['name']!='Lumen-Code-'+str(run['id'])+'.json'
            or row['trashed'] or not 0<=row['size']<=MAX_MANIFEST):conflict()
    key=row['storage_key'] or str(row['id'])
    with connection() as objects:
        reserved=objects.execute('SELECT header FROM storage_objects WHERE target_id=%s AND key=%s',(row['storage_target'],key)).fetchone()
    if not reserved or reserved['header'] is None:conflict()
    with Objects(dedicated(target(row['storage_target']))).open(key) as source:raw=source.read(row['size']+1)
    if len(raw)!=row['size'] or hashlib.sha256(raw).hexdigest()!=row['sha256']:conflict()
    try:
        report=json.loads(raw)
        if not isinstance(report,dict):conflict()
        files=snapshots.load(run['result_snapshot'])
        expected=manifest(run,files,report['diff'],report['test'])
    except (ValueError,KeyError,TypeError):conflict()
    if report!=expected or report['state']!=run['state']:conflict()
    return dict(artifact_id=str(row['id']),manifest=report,files=files)


def finalize(db, task_id, generation, files, diff, test):
    """Own transaction/savepoint: a missing mandatory manifest rolls back head and task metadata."""
    from .files import immutable_file
    from .content import event, personal_storage
    with db.transaction():
        run=db.execute('SELECT * FROM code_project_runs WHERE task_id=%s AND generation=%s',(task_id,generation)).fetchone()
        if not run:conflict()
        if str(db.execute('SELECT lumen_uid() AS id').fetchone()['id'])!=str(run['owner_id']):conflict()
        task=db.execute('SELECT * FROM tasks WHERE id=%s',(task_id,)).fetchone()
        origin=runs.execution_origin(db,task,('code','tasks','artifacts'))
        report=manifest(run,files,diff,test)
        if run['state'] in ('completed','failed'):
            run=db.execute('''SELECT r.* FROM code_project_runs r JOIN tasks t ON t.id=r.task_id
                WHERE r.task_id=%s AND r.generation=%s FOR SHARE OF r,t''',(task_id,generation)).fetchone()
            task=db.execute('SELECT * FROM tasks WHERE id=%s',(task_id,)).fetchone()
            if (not run or run['state'] not in ('completed','failed')
                    or (task['actor_id'],task['tool_device_id'],task['generation'])!=origin):conflict()
            report=manifest(run,files,diff,test)
            saved=read(db,run,task)
            if saved['manifest']!=report:conflict()
            return {key:saved[key] for key in ('artifact_id','manifest')}
        run=runs.guard(db,task_id,generation)
        task=db.execute('SELECT * FROM tasks WHERE id=%s',(task_id,)).fetchone()
        if (task['actor_id'],task['tool_device_id'],task['generation'])!=origin:conflict()
        identity=artifact_id(run)
        if task['artifact_id'] or db.execute('SELECT 1 FROM files WHERE id=%s',(identity,)).fetchone():conflict()
        if report['state']=='completed':
            runs.complete(db,task_id,generation,files)
        else:
            snapshot=snapshots.store(run['entry_id'],files)
            runs.guard(db,task_id,generation)
            db.execute("UPDATE code_project_runs SET state='failed',result_snapshot=%s,updated=now() WHERE id=%s",(Jsonb(snapshot),run['id']))
        raw=json.dumps(report,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
        if len(raw)>MAX_MANIFEST:raise HTTPException(413,'Der Coding-Prüfbericht überschreitet die Speichergrenze.')
        user={'id':run['owner_id']}
        row=immutable_file(identity,personal_storage(user),user,'Lumen-Code-'+str(run['id'])+'.json',raw,MIME,
                           purpose='task_result',transaction=db,encrypt=True)
        with connection() as objects:
            encrypted=objects.execute('SELECT header FROM storage_objects WHERE target_id=%s AND key=%s',(row['storage_target'],str(identity))).fetchone()
        if not encrypted or encrypted['header'] is None:conflict()
        summary='Python-Test bestanden. Code-Ergebnis gespeichert.' if report['state']=='completed' else 'Python-Test fehlgeschlagen. Prüffassung gespeichert; Projektdateien unverändert.'
        changed=db.execute('''UPDATE tasks SET state=%s,result=%s,artifact_id=%s,lease_until=NULL,revision=revision+1,updated=now()
            WHERE id=%s AND actor_id=%s AND generation=%s AND state='running' AND lease_until>clock_timestamp()
             AND tool_device_id IS NOT DISTINCT FROM %s
            AND lumen_code_account_active() AND EXISTS(SELECT 1 FROM code_project_runs r WHERE r.task_id=tasks.id AND r.created>clock_timestamp()-interval '10 minutes')
             RETURNING id''',(report['state'],summary,identity,task_id,run['owner_id'],generation,origin[1])).fetchone()
        if not changed:conflict()
        event(db,task['workspace_id'],'task.'+report['state'],{'id':str(task_id)})
        return dict(artifact_id=str(identity),manifest=report)


def latest(db, identity, revision, user):
    lock(db,user,'code');lock(db,user,'artifacts')
    item=runs.entry(db,identity,user)
    if item['revision']!=revision:raise HTTPException(409,'Code-Eintrag inzwischen geändert. Bitte neu laden.')
    run=db.execute('SELECT * FROM code_project_runs WHERE entry_id=%s AND task_id=%s',(identity,item['last_task'])).fetchone()
    if not run:conflict()
    task=db.execute('SELECT * FROM tasks WHERE id=%s',(run['task_id'],)).fetchone()
    return read(db,run,task)
