"""Source-pinned browser previews of private OpenCode project files."""
from uuid import UUID, uuid5
from contextlib import contextmanager
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .code_app_preview import document
from .code_library_contract import APP_CSP
from .code_project_api import source_files, changed
from .code_project_results import candidate, current_reader
from .db import connection

router = APIRouter(prefix='/api/code-library')


def html_source(files):
    source = files.get('index.html')
    if not source:
        raise HTTPException(409, 'Für die App-Vorschau eine eigenständige index.html mit eingebettetem CSS und JavaScript erstellen.')
    if len(source) > 262144:
        raise HTTPException(413, 'Die App-Vorschau unterstützt höchstens 262.144 Zeichen.')
    return source


def preview(files, channel):
    try:
        html = document(html_source(files), channel)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    return HTMLResponse(html, headers={
        'Cache-Control': 'no-store',
        'Content-Security-Policy': APP_CSP + "; frame-src about:; sandbox allow-scripts allow-forms; frame-ancestors 'self'",
        'X-Frame-Options': 'SAMEORIGIN',
        'Permissions-Policy': 'camera=(), microphone=(), geolocation=(), display-capture=(), payment=()',
    })


@router.get('/{identity}/code-document')
def code_document(identity: UUID, request: Request, entry_revision: int = Query(ge=1),
                  repo_revision: int = Query(ge=1), sha256: str = Query(pattern='^[a-f0-9]{64}$'),
                  channel: str = Query(pattern='^[a-f0-9]{32}$'), run_id: UUID | None = None,
                  render: UUID | None = None, user=Depends(current_user)):
    if set(request.query_params) - {'entry_revision', 'repo_revision', 'sha256', 'channel', 'run_id', 'render'}:
        raise HTTPException(422, 'Unbekannte App-Vorschau.')
    if run_id is None:
        with source_files(identity, entry_revision, user) as value:
            if value.repo_revision != repo_revision or value.sha256 != sha256:
                changed()
            return preview(value.files, channel)
    with connection(user['id']) as db:
        value = candidate(db, identity, run_id, entry_revision, user)
        if value['manifest']['base_repo_revision'] != repo_revision or value['manifest']['source_sha256'] != sha256:
            changed()
        response = preview(value['files'], channel)
        current_reader(db, user, result=True)
        return response


class Publish(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    entry_revision: int = Field(ge=1)
    repo_revision: int = Field(ge=1)
    sha256: str = Field(pattern='^[a-f0-9]{64}$')
    app_revision: int = Field(ge=0)


@router.post('/{identity}/publish-app')
def publish_app(identity: UUID, body: Publish, request: Request, user=Depends(current_user)):
    from .code_app_access import request as app_request
    from .code_library import Entry, insert_entry, public, record
    from .code_app_assets import remember
    if request.query_params:
        raise HTTPException(422, 'Unbekannte App-Bereitstellung.')
    app_id = uuid5(identity, 'lumen-web-app')
    with source_files(identity, body.entry_revision, user) as value:
        if value.repo_revision != body.repo_revision or value.sha256 != body.sha256:
            changed()
        source = html_source(value.files)
        with connection(user['id']) as db, app_request(db, user):
            current_reader(db, user, result=True)
            code = record(db, identity)
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('code-draft:'+str(app_id),))
            old = db.execute('SELECT * FROM code_library WHERE id=%s FOR UPDATE', (app_id,)).fetchone()
            definition = dict(html=source, code_entry=str(identity), code_revision=str(value.repo_revision), code_sha256=value.sha256)
            if old:
                if old['owner_id'] != user['id'] or old['kind'] != 'app' or old['archived'] or old['definition'].get('code_entry') != str(identity):
                    raise HTTPException(409, 'Die bereitgestellte App ist nicht verfügbar. Bitte in Meine Apps prüfen.')
                if old['definition'] != definition:
                    if old['revision'] != body.app_revision:
                        raise HTTPException(409, 'Die App wurde inzwischen geändert. Bitte neu laden.')
                    remember(db, old, user)
                    db.execute('UPDATE code_library SET definition=%s,revision=revision+1,updated=now() WHERE id=%s', (Jsonb(definition), app_id))
                item = record(db, app_id)
            else:
                if body.app_revision != 0:
                    raise HTTPException(409, 'Die App wurde nicht gefunden. Bitte neu laden.')
                item = insert_entry(db, Entry(kind='app', title=code['title'], description=code['description'],
                                             definition=definition, project_id=code['project_id']), user, app_id, allow_app=True)
            result = public(item)
            current_reader(db, user, result=True)
        return result


@router.get('/{identity}/published-app')
def published_app(identity: UUID, entry_revision: int = Query(ge=1), user=Depends(current_user)):
    from .code_library import public
    with source_files(identity, entry_revision, user):
        with connection(user['id']) as db:
            current_reader(db, user, result=True)
            row = db.execute('SELECT * FROM code_library WHERE id=%s AND kind=\'app\' AND NOT archived', (uuid5(identity, 'lumen-web-app'),)).fetchone()
            result = public(row) if row else None
            current_reader(db, user, result=True)
            return result


@contextmanager
def app_action(identity, revision, user, areas):
    from .code_app_access import request
    from .code_app_drafts import app
    from psycopg.errors import InsufficientPrivilege
    with connection(user['id']) as db, request(db, user) as actor:
        current_reader(db, user)
        item = app(db, identity, True)
        if item['revision'] != revision:
            raise HTTPException(409, 'Die App wurde geändert. Bitte vor dem Speichern neu laden.')
        if actor.get('device_id'):
            try:
                for area in areas:
                    db.execute('SELECT lumen_lock_code_area(%s,%s)', (actor['device_id'], area))
            except InsufficientPrivilege:
                raise HTTPException(403, 'Dieser Lumen-Zugriff ist für dein Code-Gerät nicht freigegeben.') from None
        yield db, actor
        current_reader(db, user)


class AppNote(BaseModel):
    model_config = ConfigDict(extra='forbid')
    app_revision: int = Field(ge=1)
    operation_id: UUID
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=30000)


@router.post('/{identity}/app-note')
def app_note(identity: UUID, body: AppNote, user=Depends(current_user)):
    from .content import store_document, Document, personal_owner, public_document
    with app_action(identity, body.app_revision, user, ('notes',)) as (db, actor):
        return public_document(store_document(Document(operation_id=uuid5(identity, str(body.operation_id)),
            data_owner=personal_owner(actor), title=body.title, body=body.body, ai_allowed=False), actor, transaction=db))


class AppReminder(BaseModel):
    model_config = ConfigDict(extra='forbid')
    app_revision: int = Field(ge=1)
    operation_id: UUID
    project_id: UUID
    title: str = Field(min_length=1, max_length=160)
    due: datetime

    @model_validator(mode='after')
    def future(self):
        from .project_tasks import Reminder
        Reminder(revision=1, due=self.due)
        return self


@router.post('/{identity}/app-reminder')
def app_reminder(identity: UUID, body: AppReminder, user=Depends(current_user)):
    from . import projects, project_tasks
    from .project_tasks import Reminder
    checked = Reminder(revision=1, due=body.due)
    task_id = uuid5(identity, str(body.operation_id))
    with app_action(identity, body.app_revision, user, ('projects', 'notifications')) as (db, actor), \
            project_tasks.access(actor, body.project_id, True, transaction=db) as (_, project):
        projects.insert_item(db, body.project_id, projects.CreateItem(id=task_id, parent_id=body.project_id, kind='manual', title=body.title), actor)
        row = project_tasks.item(db, body.project_id, task_id)
        existing = project_tasks.public(db, row, actor)
        if existing['reminder']:
            if existing['reminder']['due'] == checked.due:
                return existing
            raise HTTPException(409, 'Diese Erinnerungs-ID wurde bereits für einen anderen Zeitpunkt verwendet.')
        return project_tasks.set_reminder(db, body.project_id, task_id, Reminder(revision=row['revision'],
                      reminder_revision=existing['reminder_revision'], due=checked.due), actor, project)
