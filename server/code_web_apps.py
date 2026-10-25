"""Source-pinned browser previews of private OpenCode project files."""
from uuid import UUID, uuid5
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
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
