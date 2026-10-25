"""Private source heads and explicit candidate publication; execution remains gated."""
import json
from contextlib import contextmanager
from uuid import UUID
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from psycopg.errors import UndefinedFunction, UndefinedTable
from .auth import current_user
from .code_library import record
from .code_project_results import current_reader
from .code_project_storage import load
from .db import connection
from .devices import device_user
from .project_collections import project
from .context import ContextRef

router = APIRouter(prefix='/api/code-library')
bridge = APIRouter(prefix='/bridge/code-library')


class Sources(BaseModel):
    model_config = ConfigDict(extra='forbid')
    entry_id: UUID
    entry_revision: int
    repo_revision: int
    sha256: str
    files: dict[str, str]


def changed():
    raise HTTPException(409, 'Code-Projekt oder Quellen inzwischen geändert. Bitte neu laden.')


def _entry(db, identity, revision, user):
    item = record(db, identity)
    if str(item['owner_id']) != str(user['id']):
        raise HTTPException(404, 'Code-Projekt nicht gefunden.')
    if item['kind'] != 'code' or item['archived'] or item['revision'] != revision:
        changed()
    return item


def _identity(item, repo):
    if not isinstance(repo['snapshot'], dict):
        raise HTTPException(409, 'Ungültige Code-Speicherreferenz.')
    return (item['id'], item['owner_id'], item['revision'], item['project_id'],
            repo['owner_id'], repo['revision'], json.dumps(repo['snapshot'], sort_keys=True))


def _project(db, identity, user):
    if identity is None:
        return
    project(db, identity)
    # Pin only the RLS-visible association; readers need no project edit permission.
    with db.transaction():
        db.execute('RESET ROLE')
        row = db.execute('SELECT id,owner_id FROM project_collections WHERE id=%s FOR SHARE', (identity,)).fetchone()
        member = row and (str(row['owner_id']) == str(user['id']) or db.execute(
            'SELECT user_id FROM project_collection_members WHERE project_id=%s AND user_id=%s FOR SHARE',
            (identity, user['id'])).fetchone())
        db.execute('SET LOCAL ROLE lumen_app')
        if not member:
            raise HTTPException(404, 'Projekt nicht mehr freigegeben.')
        project(db, identity)
        current_reader(db, user)


def _head(db, identity, revision, user, *, expected=None):
    # This normal savepoint releases partial authority/scope pins on any failed read.
    with db.transaction():
        current_reader(db, user)
        item = _entry(db, identity, revision, user)
        repo = db.execute('SELECT * FROM code_project_repos WHERE entry_id=%s', (identity,)).fetchone()
        if not repo:
            raise HTTPException(409, 'Bitte zuerst Code-Projektdateien bereitstellen.')
        proof = _identity(item, repo)
        if expected is not None and proof != expected:
            changed()
        _project(db, item['project_id'], user)
        # Code source reads do not enter routine/scheduler locking through collection writers.
        if not db.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE', (identity,)).fetchone():
            raise HTTPException(404, 'Code-Projekt nicht gefunden.')
        item = _entry(db, identity, revision, user)
        if (item['id'], item['owner_id'], item['revision'], item['project_id']) != proof[:4]:
            changed()
        current_reader(db, user)
        repo = db.execute('SELECT * FROM code_project_repos WHERE entry_id=%s FOR SHARE', (identity,)).fetchone()
        if not repo or _identity(item, repo) != proof:
            changed()
        if item['project_id'] is not None:
            project(db, item['project_id'])
        current_reader(db, user)
        return repo['snapshot'], proof


@contextmanager
def source_files(identity, revision, user):
    """Keep source authority pinned through serialization, including preview rendering."""
    try:
        with connection(user['id']) as db:
            snapshot, proof = _head(db, identity, revision, user)
        files = load(snapshot)
        with connection(user['id']) as db:
            _head(db, identity, revision, user, expected=proof)
            yield Sources(entry_id=identity, entry_revision=revision, repo_revision=proof[5],
                          sha256=snapshot['sha256'], files=files)
            _head(db, identity, revision, user, expected=proof)
    except (UndefinedFunction, UndefinedTable):
        raise HTTPException(503, 'Die Coding-Quellenvoraussetzung ist nicht verfügbar.') from None


def _sources(identity, revision, user, request):
    if set(request.query_params) - {'entry_revision'}:
        raise HTTPException(422, 'Unbekannte Quellenauswahl.')
    with source_files(identity, revision, user) as value:
        return JSONResponse(value.model_dump(mode='json'), headers={'Cache-Control': 'no-store'})


@router.get('/{identity}/sources')
def sources(identity: UUID, request: Request, entry_revision: int = Query(ge=1), user=Depends(current_user)):
    return _sources(identity, entry_revision, user, request)


@bridge.get('/{identity}/sources')
def paired_sources(identity: UUID, request: Request, entry_revision: int = Query(ge=1), user=Depends(device_user)):
    return _sources(identity, entry_revision, user, request)


class InitialSources(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    entry_revision: int = Field(ge=1)
    files: dict[str, str]


class ApplyCandidate(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    entry_revision: int = Field(ge=1)
    repo_revision: int = Field(ge=1)
    sha256: str = Field(pattern='^[a-f0-9]{64}$')
    confirm_unverified: bool = False


def _initialize(identity, body, user, request):
    from .code_app_access import request as app_request
    from .code_project_runs import initialize
    if request.query_params:
        raise HTTPException(422, 'Unbekannte Quellenauswahl.')
    with connection(user['id']) as db:
        with app_request(db, user):
            current_reader(db, user, result=True)
            _entry(db, identity, body.entry_revision, user)
            repo = initialize(db, identity, user, body.files, entry_revision=body.entry_revision)
            current_reader(db, user, result=True)
            response = JSONResponse(Sources(entry_id=identity, entry_revision=body.entry_revision,
                repo_revision=repo['revision'], sha256=repo['snapshot']['sha256'], files=body.files).model_dump(mode='json'),
                headers={'Cache-Control': 'no-store'})
            current_reader(db, user, result=True)
            return response


def _candidate(identity, run_id, revision, user, request):
    from .code_project_results import candidate
    if set(request.query_params) - {'entry_revision'}:
        raise HTTPException(422, 'Unbekannte Prüffassung.')
    with connection(user['id']) as db:
        value = candidate(db, identity, run_id, revision, user)
        response = JSONResponse(value, headers={'Cache-Control': 'no-store'})
        current_reader(db, user, result=True)
        return response


def _apply(identity, run_id, body, user, request):
    from .code_app_access import request as app_request
    from .code_project_results import apply
    if request.query_params:
        raise HTTPException(422, 'Unbekannte Prüffassung.')
    with connection(user['id']) as db:
        with app_request(db, user):
            value = apply(db, identity, run_id, user, **body.model_dump())
            response = JSONResponse(value, headers={'Cache-Control': 'no-store'})
            current_reader(db, user, result=True)
            return response


@router.post('/{identity}/sources')
def initialize_sources(identity: UUID, body: InitialSources, request: Request, user=Depends(current_user)):
    return _initialize(identity, body, user, request)


@bridge.post('/{identity}/sources')
def paired_initialize_sources(identity: UUID, body: InitialSources, request: Request, user=Depends(device_user)):
    return _initialize(identity, body, user, request)


@router.get('/{identity}/coding-runs/{run_id}')
def coding_candidate(identity: UUID, run_id: UUID, request: Request, entry_revision: int = Query(ge=1), user=Depends(current_user)):
    return _candidate(identity, run_id, entry_revision, user, request)


@bridge.get('/{identity}/coding-runs/{run_id}')
def paired_coding_candidate(identity: UUID, run_id: UUID, request: Request, entry_revision: int = Query(ge=1), user=Depends(device_user)):
    return _candidate(identity, run_id, entry_revision, user, request)


@router.post('/{identity}/coding-runs/{run_id}/apply')
def apply_candidate(identity: UUID, run_id: UUID, body: ApplyCandidate, request: Request, user=Depends(current_user)):
    return _apply(identity, run_id, body, user, request)


@bridge.post('/{identity}/coding-runs/{run_id}/apply')
def paired_apply_candidate(identity: UUID, run_id: UUID, body: ApplyCandidate, request: Request, user=Depends(device_user)):
    return _apply(identity, run_id, body, user, request)


class CodingStart(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    entry_revision: int = Field(ge=1)
    repo_revision: int = Field(ge=1)
    prompt: str = Field(min_length=1, max_length=20000)
    idempotency_key: str = Field(min_length=1, max_length=80)
    mode: Literal['plan', 'build'] = 'build'
    seed_run_id: Annotated[UUID, Field(strict=False)] | None = None
    attachments: list[ContextRef] = Field(default_factory=list, max_length=20)


def _start(identity, body, user, request):
    from .code_app_access import request as app_request
    from .code_project_runs import start
    if request.query_params:
        raise HTTPException(422, 'Unbekannter Coding-Auftrag.')
    with connection(user['id']) as db:
        with app_request(db, user):
            run = start(db, identity, user, **body.model_dump())
            return JSONResponse(dict(run_id=str(run['id']), task_id=str(run['task_id']), state=run['state'],
                mode=run['mode'], seed_run_id=str(run['seed_run_id']) if run['seed_run_id'] else None,
                entry_revision=run['entry_revision'], repo_revision=run['repo_revision']), headers={'Cache-Control': 'no-store'})


def _runs(identity, revision, user, request):
    from .code_project_runs import origin
    from .desktop_app_tasks import check_reader
    if set(request.query_params) - {'entry_revision'}:
        raise HTTPException(422, 'Unbekannter Coding-Auftrag.')
    with connection(user['id']) as db:
        current_reader(db, user, result=True)
        check_reader(db, user)
        _entry(db, identity, revision, user)
        rows = db.execute('SELECT r.*,t.state AS task_state FROM code_project_runs r JOIN tasks t ON t.id=r.task_id WHERE r.entry_id=%s ORDER BY r.created DESC,r.id DESC LIMIT 20', (identity,)).fetchall()
        items = []
        for row in rows:
            try:
                with db.transaction():
                    origin(db, row['id'])
            except HTTPException as error:
                if error.status_code == 403:
                    continue
                raise
            items.append(dict(run_id=str(row['id']), task_id=str(row['task_id']), state=row['task_state'],
                mode=row['mode'],
                seed_run_id=str(row['seed_run_id']) if row['seed_run_id'] else None,
                entry_revision=row['entry_revision'], repo_revision=row['repo_revision'],
                has_result=row['result_snapshot'] is not None, applied_revision=row['applied_revision'], created=row['created']))
        current_reader(db, user, result=True)
        return JSONResponse(jsonable_encoder({'items': items}), headers={'Cache-Control': 'no-store'})


@router.post('/{identity}/coding-runs')
def start_coding(identity: UUID, body: CodingStart, request: Request, user=Depends(current_user)):
    return _start(identity, body, user, request)


@bridge.post('/{identity}/coding-runs')
def paired_start_coding(identity: UUID, body: CodingStart, request: Request, user=Depends(device_user)):
    return _start(identity, body, user, request)


@router.get('/{identity}/coding-runs')
def list_coding(identity: UUID, request: Request, entry_revision: int = Query(ge=1), user=Depends(current_user)):
    return _runs(identity, entry_revision, user, request)


@bridge.get('/{identity}/coding-runs')
def paired_list_coding(identity: UUID, request: Request, entry_revision: int = Query(ge=1), user=Depends(device_user)):
    return _runs(identity, entry_revision, user, request)


class ManualDraft(CodingStart):
    files: dict[str, str]


@router.post('/{identity}/source-drafts')
def manual_draft(identity: UUID, body: ManualDraft, request: Request, user=Depends(current_user)):
    """Queue exactly the user-edited files through the existing diff/test/apply path."""
    from .code_app_access import request as app_request
    from .code_project_runs import start
    if request.query_params:raise HTTPException(422,'Unbekannte Prüffassung.')
    with connection(user['id']) as db, app_request(db,user):
        run=start(db,identity,user,**body.model_dump())
        return JSONResponse(dict(run_id=str(run['id']),task_id=str(run['task_id']),state=run['state'],mode=run['mode'],
            seed_run_id=str(run['seed_run_id']) if run['seed_run_id'] else None,
            entry_revision=run['entry_revision'],repo_revision=run['repo_revision']),headers={'Cache-Control':'no-store'})
