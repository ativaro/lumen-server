"""Typed Compose PDF jobs; the queue owns execution and each phase rechecks its actor."""
import hashlib
import io
import json
import os
import time
from pathlib import Path
import tempfile
from contextlib import ExitStack, nullcontext
from typing import Literal
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .db import connection
from .desktop_app_session import origin
from .auth import current_user

MAX_INPUT = 50 * 1024**2
MAX_OUTPUT = 64 * 1024**2
router = APIRouter(prefix='/api/translate/pdf')


class _Snapshot(io.BufferedIOBase):
    def __init__(self, source, resources):
        self.source, self.resources = source, resources

    def read(self, size=-1): return self.source.read(size)
    def readinto(self, buffer): return self.source.readinto(buffer)
    def seek(self, offset, whence=0): return self.source.seek(offset, whence)
    def tell(self): return self.source.tell()
    def readable(self): return True
    def seekable(self): return True
    def close(self):
        self.resources.close()
        super().close()


def verified_snapshot(row):
    """Two PDF readers globally, including slow responses; only external bounded spooling."""
    from .storage import Objects, dedicated, target
    resources = ExitStack()
    try:
        if not 0 < row['size'] <= MAX_OUTPUT:
            raise HTTPException(413, 'Die PDF-Datei überschreitet die Lesegrenze.')
        slot = resources.enter_context(connection())
        if not any(slot.execute('SELECT pg_try_advisory_xact_lock(%s) AS ok', (key,)).fetchone()['ok']
                   for key in (86249067, 86249068)):
            raise HTTPException(503, 'Die PDF-Vorschau ist beschäftigt. Bitte erneut versuchen.')
        temporary = resources.enter_context(tempfile.TemporaryFile(dir=scratch()))
        digest, size, began = hashlib.sha256(), 0, time.monotonic()
        with Objects(dedicated(target(row['storage_target']))).open(row['storage_key'] or str(row['id'])) as stored:
            while chunk := stored.read(128 * 1024):
                size += len(chunk)
                if size > row['size'] or time.monotonic() - began > 120:
                    raise HTTPException(409, 'Die PDF-Datei überschreitet ihre bestätigte Fassung oder das Leselimit.')
                digest.update(chunk)
                temporary.write(chunk)
        if size != row['size'] or digest.hexdigest() != row['sha256']:
            raise HTTPException(409, 'Die PDF-Datei stimmt nicht mit ihrer bestätigten Fassung überein.')
        temporary.seek(0)
        return _Snapshot(temporary, resources.pop_all())
    except BaseException:
        resources.close()
        raise


class Options(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['translate', 'rewrite', 'correct'] = 'translate'
    language: str = Field(default='', max_length=100)
    style: str = Field(default='', max_length=100)

    @model_validator(mode='after')
    def language_required(self):
        if self.mode == 'translate' and not self.language.strip():
            raise ValueError('Bitte die Zielsprache angeben.')
        return self


def lock(db, identity, user=None):
    """None denotes an ordinary task; a PDF without a valid proof is never ordinary."""
    try:
        return db.execute('SELECT lumen_lock_compose_pdf_task(%s,%s,%s,%s) AS proof',
                          (identity, origin(), user is not None, user.get('csrf') if user else None)).fetchone()['proof']
    except InsufficientPrivilege:
        from .desktop_app_tasks import Denied
        raise Denied() from None


def read(db, identity, user, *, area='tasks'):
    from .desktop_app_tasks import _reader, Denied
    try:
        return db.execute('SELECT lumen_read_compose_pdf_task(%s,%s,%s,%s,%s,%s) AS proof',
                          (identity, origin(), *_reader(user), area)).fetchone()['proof']
    except InsufficientPrivilege:
        raise Denied() from None


def file_access(db, identity, user):
    task = db.execute('SELECT lumen_compose_pdf_file_task(%s) AS id', (identity,)).fetchone()['id']
    if task is None:
        return None
    proof = read(db, task, user, area='artifacts')
    return proof['source'] if str(identity) == proof['input_id'] else proof['output']


def _request_reader(db, user):
    from .desktop_app_tasks import check_reader
    if 'desktop_app' in user and user['desktop_app'] != 'compose':
        raise HTTPException(403, 'Dieser PDF-Auftrag gehört zu Lumen Compose.')
    if not user.get('csrf') or user.get('device_kind') == 'mobile':
        raise HTTPException(403, 'PDF-Aufträge benötigen eine aktuelle Compose- oder Browsersitzung.')
    check_reader(db, user)


def submit(data, options, idempotency_key, user):
    """One explicit uploaded PDF; no extra Drive grant or model-selected source IDs."""
    from .content import personal_storage, event
    from .files import immutable_file
    from .jobs import check_limits, public_task
    from .storage import target, dedicated
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_INPUT or not data.startswith(b'%PDF-'):
        raise HTTPException(422, 'Bitte eine PDF-Datei bis 50 MiB wählen.')
    if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 128:
        raise HTTPException(422, 'Ungültige Auftrags-ID.')
    options = Options.model_validate(options).model_dump()
    fingerprint = hashlib.sha256(json.dumps(dict(source=hashlib.sha256(data).hexdigest(),
        size=len(data), options=options), sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    workspace = personal_storage(user)
    with connection(user['id']) as db:
        _request_reader(db, user)
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('task-user:' + str(user['id']),))
        previous = db.execute('SELECT * FROM tasks WHERE actor_id=%s AND idempotency_key=%s',
                              (user['id'], idempotency_key)).fetchone()
        if previous:
            if previous['kind'] != 'compose_pdf' or previous['request_hash'] != fingerprint:
                raise HTTPException(409, 'Auftrags-ID wurde bereits anders verwendet.')
            lock(db, previous['id'], user)
            return public_task(previous)
        check_limits(db, user['id'], workspace)
        dedicated(target(category='app_data'))
        identity = uuid4()
        input_id = uuid5(identity, 'compose-pdf-input')
        immutable_file(input_id, workspace, user, 'Lumen-Compose-Original-' + str(identity) + '.pdf',
                       data, 'application/pdf', purpose='context', transaction=db, require_dedicated=True)
        task = db.execute('''INSERT INTO tasks(id,workspace_id,actor_id,title,prompt,kind,target,
            idempotency_key,request_hash,conversation_id,tools_enabled,tool_device_id)
            VALUES(%s,%s,%s,'Lumen Compose PDF','PDF layout transformation','compose_pdf','server',
            %s,%s,%s,false,%s) RETURNING *''', (identity, workspace, user['id'], idempotency_key,
            fingerprint, identity, user.get('device_id'))).fetchone()
        db.execute('SELECT lumen_bind_compose_pdf_task(%s,%s,%s,%s,%s)',
                   (identity, input_id, Jsonb(options), origin(), user['csrf']))
        db.execute('INSERT INTO outbox(task_id) VALUES(%s)', (identity,))
        event(db, workspace, 'task.created', {'id': str(identity)})
        lock(db, identity, user)
        return public_task(task)


def scratch():
    """An explicitly mounted processing volume is required, never a system-disk fallback."""
    configured = os.getenv('LUMEN_COMPOSE_SCRATCH', '')
    path = Path(configured)
    data = Path(os.getenv('LUMEN_DATA', '.runtime/data')).resolve()
    if (not configured or not path.is_absolute() or path.is_symlink() or not path.is_dir()
            or path.resolve() != path or any(p.is_symlink() for p in path.parents)):
        raise RuntimeError('Für PDF-Aufträge fehlt ein separates Verarbeitungsvolume.')
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_dev == data.stat().st_dev:
        raise RuntimeError('Das PDF-Verarbeitungsvolume darf nicht auf der System-Datenpartition liegen.')
    stat = os.statvfs(path)
    if stat.f_bavail * stat.f_frsize < 256 * 1024**2:
        raise RuntimeError('Auf dem PDF-Verarbeitungsvolume fehlt die freie Reserve von 256 MiB.')
    return path


def _original(proof):
    from .storage import Objects, target, dedicated
    source = proof['source']
    with Objects(dedicated(target(source['storage_target']))).open(source['storage_key'] or source['id']) as stored:
        raw = stored.read(MAX_INPUT + 1)
    if len(raw) != source['size'] or hashlib.sha256(raw).hexdigest() != source['sha256']:
        raise RuntimeError('Die PDF-Quelle stimmt nicht mit ihrer gespeicherten Fassung überein.')
    return raw


def process(task, check, progress, respond):
    from . import compose_pdf_process as pdf
    from .compose_pdf_protocol import batches, prompt, schema, parse_result
    from .content import event
    from .files import immutable_file
    from .storage import dedicated, target
    # A process-wide filesystem/Qt concurrency ceiling also spans separate worker processes.
    with connection() as slot:
        if not slot.execute("SELECT pg_try_advisory_lock(hashtextextended('compose-pdf-worker',0)) AS ok").fetchone()['ok']:
            raise RuntimeError('Ein PDF-Auftrag läuft bereits. Bitte später erneut versuchen.')
        check()
        with connection(task['actor_id']) as db:
            proof = lock(db, task['id'])
            raw = _original(proof)
            lock(db, task['id'])
        progress('PDF wird geprüft …')
        with tempfile.TemporaryDirectory(prefix='lumen-pdf-job-', dir=scratch()) as directory:
            source = Path(directory) / 'source.pdf'
            source.write_bytes(raw)
            del raw
            manifest = pdf.run('inspect', source, directory, check)
            translations = {}
            chunks = batches(manifest['segments'])
            for index, batch in enumerate(chunks):
                check()
                progress('PDF: Textabschnitt ' + str(index + 1) + ' von ' + str(len(chunks)) + ' …')
                model_task = {**task, 'prompt': prompt(batch, **proof['options']), '_ephemeral': True,
                              '_structured_schema': schema(batch)}
                answer = respond(model_task, '', check)
                translations.update(parse_result(answer, batch))
            check()
            progress('PDF-Layout wird erstellt und geprüft …')
            output = pdf.run('write', source, directory, check, manifest=manifest, translations=translations)
        check()
        content, report = output['pdf'], output['report']
        if not 0 < len(content) <= MAX_OUTPUT:
            raise RuntimeError('Das PDF-Ergebnis überschreitet die Ausgabegrenze.')
        with connection(task['actor_id']) as db:
            lock(db, task['id'])
            current = db.execute('SELECT state,generation,lease_until>clock_timestamp() AS live FROM tasks WHERE id=%s FOR UPDATE',
                                 (task['id'],)).fetchone()
            if not current or current['state'] != 'running' or current['generation'] != task['generation'] or not current['live']:
                raise RuntimeError('Der PDF-Auftrag ist nicht mehr aktuell.')
            dedicated(target(category='app_data'))
            identity = uuid5(UUID(str(task['id'])), 'compose-pdf-result:' + str(task['generation']))
            immutable_file(identity, task['workspace_id'], {'id': task['actor_id']},
                           'Lumen-Compose-' + str(task['id']) + '.pdf', content, 'application/pdf',
                           purpose='task_result', saved_from=UUID(proof['input_id']), transaction=db)
            db.execute('SELECT lumen_finish_compose_pdf_task(%s,%s,%s,%s,%s)',
                       (task['id'], origin(), task['generation'], identity, Jsonb(report)))
            event(db, task['workspace_id'], 'task.completed', {'id': str(task['id'])})
            lock(db, task['id'])


def result(identity, user, *, transaction=None):
    from .jobs import public_task
    with nullcontext(transaction) if transaction is not None else connection(user['id']) as db:
        _request_reader(db, user)
        task = db.execute("SELECT * FROM tasks WHERE id=%s AND kind='compose_pdf'", (identity,)).fetchone()
        if not task:
            raise HTTPException(404, 'PDF-Auftrag nicht gefunden.')
        proof = read(db, identity, user)
        response = {**public_task(task), 'layout': proof['report'],
            'original_url': '/api/translate/pdf/' + str(identity) + '/original',
            'result_url': '/api/translate/pdf/' + str(identity) + '/result' if proof['output_id'] else None}
        read(db, identity, user)
        return response


@router.post('')
async def create_pdf(request: Request, mode: Literal['translate', 'rewrite', 'correct'] = Query('translate'),
                     language: str = Query('', max_length=100), style: str = Query('', max_length=100),
                     x_lumen_operation: str = Header(min_length=1, max_length=128), user=Depends(current_user)):
    # Raw streaming avoids UploadFile's unbounded accumulation of system-disk spool files.
    if request.headers.get('Content-Type', '').split(';')[0] != 'application/pdf':
        raise HTTPException(415, 'Bitte eine PDF-Datei senden.')
    try:
        options = Options(mode=mode, language=language, style=style)
    except ValueError:
        raise HTTPException(422, 'Bitte eine gültige Zielsprache und Bearbeitung angeben.') from None
    with connection(user['id']) as db:
        _request_reader(db, user)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_INPUT:
            raise HTTPException(413, 'PDF-Dateien dürfen höchstens 50 MiB groß sein.')
        raw.extend(chunk)
    return await run_in_threadpool(submit, bytes(raw), options.model_dump(), x_lumen_operation, user)


@router.get('')
def pdf_history(user=Depends(current_user)):
    with connection(user['id']) as db:
        _request_reader(db, user)
        rows = db.execute("SELECT id FROM tasks WHERE actor_id=%s AND kind='compose_pdf' AND NOT dismissed ORDER BY created DESC,id DESC LIMIT 20",
                          (user['id'],)).fetchall()
        items = []
        for row in rows:
            try:
                with db.transaction():
                    items.append(result(row['id'], user, transaction=db))
            except HTTPException as error:
                if error.status_code not in (403, 404):
                    raise
        _request_reader(db, user)
        return items


@router.get('/{identity}')
def pdf_details(identity: UUID, user=Depends(current_user)):
    return result(identity, user)


@router.get('/{identity}/{part}')
def pdf_content(identity: UUID, part: Literal['original', 'result'], request: Request, user=Depends(current_user)):
    from .file_ranges import response
    source = None
    with connection(user['id']) as db:
        _request_reader(db, user)
        proof = read(db, identity, user, area='artifacts')
        if proof is None:
            raise HTTPException(404, 'PDF-Auftrag nicht gefunden.')
        row = proof['source' if part == 'original' else 'output']
        if row is None:
            raise HTTPException(409, 'Das PDF-Ergebnis ist noch nicht bereit.')
        source = verified_snapshot(row)
        try:
            read(db, identity, user, area='artifacts')
        except BaseException:
            source.close()
            raise

    def validate():
        with connection(user['id']) as db:
            current = read(db, identity, user, area='artifacts')
            if not current or current['source' if part == 'original' else 'output'] != row:
                raise HTTPException(409, 'Die PDF-Dateifreigabe wurde geändert.')
    return response(source, row['size'], row['sha256'], request, media_type='application/pdf', lifetime=180,
                    validate=validate, headers={'Content-Security-Policy': "default-src 'none'; sandbox",
                     'Content-Disposition': 'inline; filename="Lumen-Compose-' + part + '.pdf"'})


@router.post('/{identity}/cancel')
def cancel_pdf(identity: UUID, user=Depends(current_user)):
    from .content import event
    with connection(user['id']) as db:
        _request_reader(db, user)
        if read(db, identity, user) is None:
            raise HTTPException(404, 'PDF-Auftrag nicht gefunden.')
        changed = db.execute("UPDATE tasks SET state='cancelled',revision=revision+1,updated=now(),lease_until=NULL WHERE id=%s AND kind='compose_pdf' AND state IN ('queued','running') RETURNING workspace_id",
                             (identity,)).fetchone()
        if changed:
            event(db, changed['workspace_id'], 'task.changed', {'id': str(identity), 'state': 'cancelled'})
        read(db, identity, user)
    return result(identity, user)
