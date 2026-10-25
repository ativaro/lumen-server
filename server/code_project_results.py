"""Internal result commit for a future dispatcher; never accepts model-selected identities."""
import difflib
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
TEXT_PROFILE = 'coding-text-diff/1'
RECEIPT_KEYS = {'operation','exit_code','output','output_sha256','before_sha256','after_sha256','duration_ms','profile'}


def conflict():
    raise HTTPException(409, 'Das Coding-Ergebnis ist nicht vollständig oder gehört zu einer anderen geprüften Fassung.')


def artifact_id(run):
    return uuid5(UUID(str(run['id'])), 'coding-result:'+str(run['generation']))


def text_receipts(run, files, *, reason):
    """A bounded real text diff, expressly not an execution or test receipt."""
    if reason not in ('isolation_unavailable', 'not_requested'):
        raise HTTPException(422, 'Ungültiger Status für nicht ausgeführte Tests.')
    digest = hashlib.sha256(snapshots.encode(files)).hexdigest()
    before = snapshots.load(run['base_snapshot'])
    chunks = []; size = 0; lines = 0
    for name in sorted(set(before) | set(files)):
        old, new = before.get(name), files.get(name)
        if old == new:
            continue
        a = old.splitlines(keepends=True) if old is not None else []
        b = new.splitlines(keepends=True) if new is not None else []
        lines += len(a) + len(b)
        if lines > 20000:
            raise HTTPException(413, 'Der Text-Diff ist zu groß. Bitte kleinere Änderungen vorbereiten.')
        for chunk in difflib.unified_diff(a, b, fromfile='a/'+name if old is not None else '/dev/null',
                                         tofile='b/'+name if new is not None else '/dev/null'):
            if not chunk.endswith('\n'):
                chunk += '\n\\ No newline at end of file\n'
            size += len(chunk.encode())
            if size > MAX_OUTPUT:
                raise HTTPException(413, 'Der Text-Diff überschreitet die Vorschaugrenze.')
            chunks.append(chunk)
    output = ''.join(chunks)
    diff = dict(operation='diff', exit_code=int(digest != run['base_snapshot']['sha256']), output=output,
                output_sha256=hashlib.sha256(output.encode()).hexdigest(), before_sha256=run['base_snapshot']['sha256'],
                after_sha256=digest, duration_ms=0, profile=TEXT_PROFILE)
    return diff, dict(operation='not_run', reason=reason, profile=TEXT_PROFILE)


def manifest(run, files, diff, test):
    digest = hashlib.sha256(snapshots.encode(files)).hexdigest()
    unverified = isinstance(test, dict) and test.get('operation') == 'not_run'
    if unverified:
        if set(test) != {'operation', 'reason', 'profile'}:
            conflict()
        expected_diff, expected_test = text_receipts(run, files, reason=test['reason'])
        if diff != expected_diff or test != expected_test:
            conflict()
    else:
        for operation, receipt in (('diff', diff), ('test_python', test)):
            if (not isinstance(receipt, dict) or set(receipt) != RECEIPT_KEYS
                    or receipt['operation'] != operation or receipt['profile'] != PROFILE
                    or type(receipt['exit_code']) is not int or not -128 <= receipt['exit_code'] <= 255
                    or type(receipt['duration_ms']) is not int or not 0 <= receipt['duration_ms'] <= 15000
                    or not isinstance(receipt['output'], str) or len(receipt['output']) > MAX_OUTPUT):
                conflict()
            try:
                output = receipt['output'].encode('utf-8')
            except UnicodeError:
                conflict()
            if (len(output) > MAX_OUTPUT or hashlib.sha256(output).hexdigest() != receipt['output_sha256']
                    or receipt['before_sha256'] != run['base_snapshot']['sha256'] or receipt['after_sha256'] != digest):
                conflict()
        if diff['exit_code'] != int(digest != run['base_snapshot']['sha256']):
            conflict()
    state = 'completed' if unverified or test['exit_code'] == 0 else 'failed'
    publication = 'prepared_unverified' if unverified else 'prepared' if state == 'completed' else 'rejected'
    return dict(version=2, profile='text-v1' if unverified else 'python-v1', run_id=str(run['id']),
                entry_id=str(run['entry_id']), task_id=str(run['task_id']), generation=run['generation'],
                entry_revision=run['entry_revision'], base_repo_revision=run['repo_revision'],
                proposed_repo_revision=run['repo_revision']+1, publication=publication, state=state, source_sha256=digest,
                files={name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()}, diff=diff, test=test)


def finalize_text(db, task_id, generation, files, *, reason):
    run = runs.guard(db, task_id, generation)
    diff, test = text_receipts(run, files, reason=reason)
    return finalize(db, task_id, generation, files, diff, test)


def file_access(db, identity, user, *, expected=None):
    from .files import _artifact_tasks

    actor=db.execute('SELECT current_role role,lumen_uid()::text actor').fetchone()
    if actor['role']!='lumen_app' or actor['actor']!=str(user['id']):
        raise HTTPException(403,'Die Dateitransaktion gehört nicht zu diesem Benutzer.')
    tasks=tuple(sorted((row['id'] for row in _artifact_tasks(db,identity)),key=str))
    if len(tasks)>1:
        raise HTTPException(404,'Ergebnisdatei ist keinem eindeutigen Auftrag zugeordnet.')
    bindings=()
    if tasks:
        # Only classification rolls back privilege changes; positive authority stays outside.
        with db.transaction(force_rollback=True):
            db.execute('RESET ROLE')
            db.execute("SELECT set_config('lumen.user_id','',true)")
            rows=db.execute('''SELECT id,task_id,owner_id FROM code_project_runs
                WHERE task_id=ANY(%s::uuid[]) ORDER BY id''',(list(tasks),)).fetchall()
            bindings=tuple((row['id'],row['task_id'],row['owner_id']) for row in rows)
    if any(str(owner)!=str(user['id']) for _,_,owner in bindings):
        raise HTTPException(404,'Datei nicht gefunden.')
    proof=(tasks,bindings)
    if expected is not None and proof!=expected:
        raise HTTPException(409,'Die Coding-Dateizuordnung wurde während des Lesens geändert.')
    if bindings:
        current_reader(db,user,result=True)
    try:
        for task in tasks:
            runs.task_origin(db, task)
    except HTTPException:
        # Detect a changed classification before adopting or reporting its new
        # authority. Failed origin probes release their savepoint first.
        with db.transaction(force_rollback=True):
            db.execute('RESET ROLE')
            current=db.execute('SELECT id,task_id,owner_id FROM code_project_runs WHERE task_id=ANY(%s::uuid[]) ORDER BY id',
                               (list(tasks),)).fetchall()
            current=tuple((row['id'],row['task_id'],row['owner_id']) for row in current)
        if current != bindings:
            raise HTTPException(409,'Die Coding-Dateizuordnung wurde während des Lesens geändert.') from None
        raise
    return proof


def read(db, run, task):
    from .storage import Objects, dedicated, target
    runs.origin(db, run['id'])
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
    runs.origin(db, run['id'])
    return dict(artifact_id=str(row['id']),manifest=report,files=files)


def finalize(db, task_id, generation, files, diff, test):
    """Own transaction/savepoint: a missing mandatory manifest rolls back candidate and task metadata."""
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
        runs.prepare(db,task_id,generation,files,state=report['state'])
        raw=json.dumps(report,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
        if len(raw)>MAX_MANIFEST:raise HTTPException(413,'Der Coding-Prüfbericht überschreitet die Speichergrenze.')
        user={'id':run['owner_id']}
        row=immutable_file(identity,personal_storage(user),user,'Lumen-Code-'+str(run['id'])+'.json',raw,MIME,
                           purpose='task_result',transaction=db,encrypt=True)
        with connection() as objects:
            encrypted=objects.execute('SELECT header FROM storage_objects WHERE target_id=%s AND key=%s',(row['storage_target'],str(identity))).fetchone()
        if not encrypted or encrypted['header'] is None:conflict()
        summary=('Prüffassung bereit. Tests nicht ausgeführt; Projektdateien bis zum Übernehmen unverändert.'
                 if report['profile']=='text-v1' else 'Python-Test bestanden. Prüffassung bereit; Projektdateien bleiben bis zum Übernehmen unverändert.'
                 if report['state']=='completed' else 'Python-Test fehlgeschlagen. Prüffassung gespeichert; Projektdateien unverändert.')
        changed=db.execute('''UPDATE tasks SET state=%s,result=%s,artifact_id=%s,lease_until=NULL,revision=revision+1,updated=now()
            WHERE id=%s AND actor_id=%s AND generation=%s AND state='running' AND lease_until>clock_timestamp()
             AND tool_device_id IS NOT DISTINCT FROM %s
            AND lumen_code_account_active() AND EXISTS(SELECT 1 FROM code_project_runs r WHERE r.task_id=tasks.id AND r.created>clock_timestamp()-interval '10 minutes')
             RETURNING id''',(report['state'],summary,identity,task_id,run['owner_id'],generation,origin[1])).fetchone()
        if not changed:conflict()
        event(db,task['workspace_id'],'task.'+report['state'],{'id':str(task_id)})
        return dict(artifact_id=str(identity),manifest=report)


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


def latest(db, identity, revision, user):
    current_reader(db,user,result=True)
    item=runs.entry(db,identity,user)
    if item['revision']!=revision:raise HTTPException(409,'Code-Eintrag inzwischen geändert. Bitte neu laden.')
    run=db.execute('SELECT * FROM code_project_runs WHERE entry_id=%s AND task_id=%s',(identity,item['last_task'])).fetchone()
    if not run:conflict()
    task=db.execute('SELECT * FROM tasks WHERE id=%s',(run['task_id'],)).fetchone()
    value=read(db,run,task)
    current_reader(db,user,result=True)
    return value


def selected(db, identity, run_id, revision, user):
    """The selected run keeps its original authority and its current request."""
    current_reader(db, user, result=True)
    from .desktop_app_tasks import check_reader
    check_reader(db, user)
    item = runs.entry(db, identity, user)
    if item['revision'] != revision:
        raise HTTPException(409, 'Code-Eintrag inzwischen geändert. Bitte neu laden.')
    run = db.execute('SELECT * FROM code_project_runs WHERE id=%s AND entry_id=%s', (run_id, identity)).fetchone()
    if not run:
        raise HTTPException(404, 'Coding-Auftrag nicht gefunden.')
    runs.origin(db, run_id)
    # Entry -> repository -> run matches the producer and worker lock order.
    db.execute('SELECT entry_id FROM code_project_repos WHERE entry_id=%s FOR UPDATE', (identity,)).fetchone()
    run = db.execute('SELECT * FROM code_project_runs WHERE id=%s AND entry_id=%s FOR UPDATE', (run_id, identity)).fetchone()
    if not run:
        conflict()
    task = db.execute('SELECT * FROM tasks WHERE id=%s', (run['task_id'],)).fetchone()
    return run, task


def candidate(db, identity, run_id, revision, user):
    run, task = selected(db, identity, run_id, revision, user)
    value = read(db, run, task)
    current_reader(db, user, result=True)
    return dict(**value, run_id=str(run_id), publication='applied' if run['applied_revision'] else value['manifest']['publication'],
                applied_revision=run['applied_revision'])


def apply(db, identity, run_id, user, *, entry_revision, repo_revision, sha256, confirm_unverified=False):
    """Apply exactly the reviewed candidate, never an automatic worker publication."""
    from .content import event
    run, task = selected(db, identity, run_id, entry_revision, user)
    if run['mode'] == 'plan':
        raise HTTPException(403, 'Ein Plan-Lauf kann keine Dateiänderungen übernehmen.')
    repo = db.execute('SELECT * FROM code_project_repos WHERE entry_id=%s FOR UPDATE', (identity,)).fetchone()
    value = read(db, run, task)
    unverified = value['manifest']['test']['operation'] == 'not_run'
    if unverified and confirm_unverified is not True:
        raise HTTPException(409, 'Tests wurden nicht ausgeführt. Bestätige im Review ausdrücklich das Übernehmen dieser ungeprüften Dateien.')
    if (value['manifest']['state'] != 'completed' or not unverified and value['manifest']['test']['exit_code'] != 0
            or value['manifest']['source_sha256'] != sha256 or run['repo_revision'] != repo_revision
            or not repo or run['generation'] != task['generation']):
        conflict()
    if run['applied_revision'] is not None:
        if repo['revision'] != run['applied_revision'] or repo['snapshot'] != run['result_snapshot']:
            conflict()
    else:
        if repo['revision'] != repo_revision or repo['snapshot'] != run['base_snapshot']:
            raise HTTPException(409, 'Projektdateien inzwischen geändert; Prüffassung nicht übernommen.')
        changed = db.execute('''UPDATE code_project_repos SET snapshot=%s,revision=revision+1,updated=now()
            WHERE entry_id=%s AND revision=%s RETURNING revision''',
            (Jsonb(run['result_snapshot']), identity, repo_revision)).fetchone()
        if not changed:
            conflict()
        run = db.execute('''UPDATE code_project_runs SET applied_revision=%s,applied_at=now(),updated=now()
            WHERE id=%s AND applied_revision IS NULL RETURNING *''', (changed['revision'], run_id)).fetchone()
        if not run:
            conflict()
        event(db, task['workspace_id'], 'code.applied', {'id': str(identity), 'run_id': str(run_id)})
    runs.origin(db, run_id)
    current_reader(db, user, result=True)
    return dict(run_id=str(run_id), publication='applied', applied_revision=run['applied_revision'], sha256=sha256)
