"""Inactive Python-v1 API: private text sources, never a host-directory selector."""
import hashlib
import os
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from .auth import current_user
from .db import connection
from . import code_project_runs as runs, code_project_storage as snapshots
from .mobile_devices import lock

router = APIRouter(prefix='/api/code-library')


def require_enabled():
    if os.getenv('LUMEN_CODING_ENABLED') != 'true':
        raise HTTPException(503, 'Python-Coding ist noch nicht freigegeben.')


def require_execution():
    require_enabled()
    # This source slice has no worker dispatcher. An environment flag cannot replace it.
    raise HTTPException(503, 'Python-Coding-Ausführung ist noch nicht angebunden.')


@router.get('/coding/capabilities')
def capabilities(user=Depends(current_user)):
    enabled = os.getenv('LUMEN_CODING_ENABLED') == 'true'
    return dict(profile='python-v1', sources_enabled=enabled, execution_available=False,
                reason='Python-Coding-Ausführung ist noch nicht angebunden.' if enabled else 'Python-Coding ist noch nicht freigegeben.')


class Source(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1, strict=True)
    files: dict[str, str] = Field(max_length=snapshots.MAX_FILES)


def source(db, identity, revision, user, repo_revision=None):
    lock(db, user, 'code')
    item = runs.entry(db, identity, user)
    if item['revision'] != revision:
        raise HTTPException(409, 'Code-Eintrag inzwischen geändert. Bitte neu laden.')
    repo = db.execute('SELECT * FROM code_project_repos WHERE entry_id=%s', (identity,)).fetchone()
    if not repo:
        raise HTTPException(409, 'Bitte zuerst eigene Code-Projektdateien bereitstellen.')
    if repo_revision is not None and repo['revision'] != repo_revision:
        raise HTTPException(409, 'Projektdateien inzwischen geändert. Bitte neu laden.')
    files = snapshots.load(repo['snapshot'])
    return dict(profile='python-v1', revision=item['revision'], repo_revision=repo['revision'], files=files,
                sha256={name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()})


@router.get('/{identity}/source')
def get_source(identity: UUID, revision: int = Query(ge=1), repo_revision: int | None = Query(default=None, ge=1), user=Depends(current_user)):
    with connection(user['id']) as db:
        return source(db, identity, revision, user, repo_revision)


@router.get('/{identity}/coding-result')
def get_result(identity: UUID, revision: int = Query(ge=1), user=Depends(current_user)):
    from .code_project_results import latest
    with connection(user['id']) as db:
        return latest(db,identity,revision,user)


def initialize(identity, body, user):
    with connection(user['id']) as db:
        lock(db, user, 'code')
        runs.entry(db, identity, user)
        require_enabled()
        runs.initialize(db, identity, user, body.files, entry_revision=body.revision)
        return source(db, identity, body.revision, user)


@router.put('/{identity}/source')
async def put_source(identity: UUID, request: Request, user=Depends(current_user)):
    # Bound the raw JSON before decoding, including chunked requests and duplicate keys.
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > snapshots.MAX_TOTAL + 4096:
            raise HTTPException(413, 'Die Quelldateien überschreiten das Übertragungslimit.')
        raw.extend(chunk)
    try: body = Source.model_validate_json(raw)
    except ValidationError: raise HTTPException(422, 'Ungültige Code-Projektdateien oder Revisionsangabe.') from None
    return await run_in_threadpool(initialize, identity, body, user)


def start(db, identity, body, user):
    lock(db, user, 'code'); lock(db, user, 'tasks')
    item = runs.entry(db, identity, user)
    require_enabled()
    if (body.target != 'server' or body.parent_id or body.service_ids or body.context_ids or body.attachments
            or body.revision is None or body.repo_revision is None):
        raise HTTPException(422, 'Python-Coding benötigt eigene Dateien und beide Revisionen; keine Geräte- oder Kontextübergabe.')
    require_execution()
    prompt = '\n\n'.join(part for part in (item['definition'].get('prompt', ''), body.input.strip()) if part)
    run = runs.start(db, identity, user, prompt=prompt, entry_revision=body.revision,
                     repo_revision=body.repo_revision, idempotency_key=body.idempotency_key)
    from .jobs import public_task
    # The row is not committed yet; read it from this same transaction.
    task = db.execute('SELECT * FROM tasks WHERE id=%s', (run['task_id'],)).fetchone()
    return public_task(task)
