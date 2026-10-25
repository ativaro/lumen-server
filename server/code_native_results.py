"""The host confirms Lumen writes after reviewing actual project content."""
from uuid import UUID, uuid5
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from .code_runtime_api import principal
from .code_project_access import authorized
from .code_runtime_client import client, endpoint

router = APIRouter(prefix='/api/code-library')
bridge = APIRouter(prefix='/bridge/code-library')


def area(db, user, name):
    from psycopg.errors import InsufficientPrivilege
    if user.get('device_id'):
        try:
            db.execute('SELECT lumen_lock_code_area(%s,%s)', (user['device_id'], name))
        except InsufficientPrivilege:
            raise HTTPException(403, 'Bitte die Gerätefreigabe für diese Lumen-App erteilen.') from None


class AppResult(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation_id: UUID
    kind: Literal['note', 'task']
    title: str = Field(min_length=1)
    body: str
    project_id: UUID | None = None


class Result(AppResult):
    path: str
    sha256: str = Field(pattern='^[a-f0-9]{64}$')


@router.get('/{identity}/runtime/targets')
@bridge.get('/{identity}/runtime/targets')
def targets(identity: UUID, user=Depends(principal)):
    with authorized(identity, user, kinds=('code','app')) as (db, _):
        area(db, user, 'projects')
        return {'items': db.execute('''SELECT id,title FROM project_collections WHERE NOT archived
            AND lumen_collection_role(id) IN ('manager','editor') ORDER BY lower(title),id''').fetchall()}


@router.post('/{identity}/runtime/result')
def save(identity: UUID, body: Result, user=Depends(principal)):
    from .code_app_access import request
    with authorized(identity, user) as (db, _), request(db, user) as actor:
        area(db, actor, 'notes' if body.kind == 'note' else 'projects')
        project = db.execute('SELECT head FROM code_native_projects WHERE entry_id=%s', (identity,)).fetchone()
        if not project:
            raise HTTPException(409, 'Der Projektordner wurde noch nicht angelegt.')
        with client() as http, http.stream('GET', endpoint(user['id'], identity, 'file'), params={'path': body.path},
                headers={'X-Lumen-Code-Head': project['head']}) as source:
            if source.status_code != 200 or source.headers.get('etag') != body.sha256:
                raise HTTPException(409, 'Die Projektdatei wurde geändert. Bitte den aktuellen Inhalt erneut prüfen.')
        return store(db, actor, identity, body)


@router.post('/{identity}/runtime/app-result')
@bridge.post('/{identity}/runtime/app-result')
def app_result(identity: UUID, body: AppResult, user=Depends(principal)):
    from .code_app_access import request
    with authorized(identity, user, kinds=('code','app')) as (db, _), request(db, user) as actor:
        area(db, actor, 'notes' if body.kind == 'note' else 'projects')
        return store(db, actor, identity, body)


def store(db, actor, identity, body):
    from .content import Document, personal_owner, public_document, store_document
    from . import projects
    operation = uuid5(identity, str(body.operation_id))
    try:
        if body.kind == 'note':
            document = Document(operation_id=operation, data_owner=personal_owner(actor),
                                title=body.title, body=body.body, ai_allowed=False)
            return {'kind': 'note', 'item': public_document(store_document(document, actor, transaction=db))}
        if body.project_id is None:
            raise HTTPException(422, 'Bitte ein Projekt für die Aufgabe auswählen.')
        value = projects.EditItem(revision=1, title=body.title, notes=body.body)
        item = projects.insert_item(db, body.project_id, projects.CreateItem(id=operation,
            parent_id=body.project_id, kind='manual', title=value.title), actor, notes=value.notes)
        return {'kind': 'task', 'item': item}
    except ValidationError:
        raise HTTPException(422, 'Titel oder Inhalt überschreiten die unterstützte Länge der Ziel-App. Der vollständige Inhalt bleibt im Code-Projekt.') from None
