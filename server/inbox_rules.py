"""Inbox is a view of the same mail-triggered Code automations."""
import json
from uuid import UUID
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .db import connection
from .auth import current_user
from .code_library import Entry, create as create_entry, listing, details
from .code_blocks import parse

router = APIRouter(prefix='/api/inbox')


CODE_ROUTES = {
    'GET': {'/api/context/sources','/api/code-library','/api/code-library/capabilities','/api/code-library/{identity}',
            '/api/code-library/{identity}/block-runs','/api/code-library/{identity}/block-trigger',
            '/api/code-library/event-catalog','/api/code-library/event-sources',
            '/api/code-library/content/catalog','/api/code-library/block-proposal/{task_id}',
            '/api/code-library/{identity}/block-proposal/{task_id}'},
    'POST': {'/api/context/capability','/api/code-library/block-proposal','/api/code-library/{identity}/block-proposal',
             '/api/code-library/{identity}/block-preview','/api/code-library/{identity}/block-runs',
             '/api/code-library/{identity}/block-runs/{run_id}','/api/code-library/content/preview',
             '/api/code-library/clock-preview','/api/code-library/{identity}/event-test'},
    'PUT': {'/api/code-library/{identity}'},
    'PATCH': {'/api/code-library/{identity}/block-trigger'},
}


def code_actor(db,user):
    if user.get('desktop_app')=='inbox':
        from .desktop_app_session import lock
        from .code_app_access import device
        lock(db,user,'inbox')
        principal=device(db,user)
        return principal
    if user.get('device_id'):
        from .devices import require
        require(user,'code')
    return user


def code_task(db,identity,user):
    from .code_app_access import read_task
    try:
        with db.transaction():
            principal=code_actor(db,user)
            read_task(db,identity,principal)
            return True
    except HTTPException as error:
        if error.status_code in (403,404):return False
        raise


class Rule(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: UUID
    name: str = Field(min_length=1,max_length=160)
    plan: dict
    policy: Literal['','read','inbox_tasks']=''

    @model_validator(mode='after')
    def checked(self):
        self.plan = parse(self.plan)
        source = json.loads(self.plan['nodes'][0]['config'])
        if self.plan['version'] != 3 or source.get('kind') not in ('message','calendar') or source.get('trigger',{}).get('kind') != source.get('kind'):
            raise ValueError('Eine Inbox-Regel beginnt mit einer Mail oder einem Termin.')
        return self


@router.get('/rules')
def rules(offset: int = Query(0,ge=0), archived: bool = False, user=Depends(current_user)):
    from .db import connection
    with connection(user['id']) as db:
        principal=code_actor(db,user)
        return listing(query='',kind='automation',project_id=None,favorite=False,archived=archived,
                   attention=False,sort='recent',offset=offset,editor='',trigger='message,calendar',user=principal)


@router.get('/rules/{identity}')
def rule(identity: UUID, user=Depends(current_user)):
    from .db import connection
    with connection(user['id']) as db:
        principal=code_actor(db,user)
        item = details(identity,principal)
    try:
        source = json.loads(parse(item['definition']['flow'])['nodes'][0]['config'])
        assert item['kind']=='automation' and source.get('trigger',{}).get('kind') in ('message','calendar')
    except (KeyError,ValueError,AssertionError):
        raise HTTPException(404,'Diese Automation ist keine Inbox-Regel.') from None
    return item


@router.post('/rules')
def create(body: Rule, user=Depends(current_user)):
    from .db import connection
    with connection(user['id']) as db:
        principal=code_actor(db,user)
        return create_entry(Entry(kind='automation',title=body.name,definition={'flow':json.dumps(body.plan),**({'assistant_policy':body.policy} if body.policy else {})}),principal,body.id)


class TaskAutomation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: UUID
    revision: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=160)
    plan: dict
    policy: Literal['','read','inbox_tasks'] = ''

    @model_validator(mode='after')
    def checked(self):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError('Bitte einen Namen für die Automation eingeben.')
        self.plan = parse(self.plan)
        if self.plan['version'] != 3:
            raise ValueError('Bitte die aktuellen Automationsbausteine verwenden.')
        if not json.loads(self.plan['nodes'][0]['config']).get('trigger'):
            raise ValueError('Wähle einen automatischen Auslöser, damit Lumen selbstständig tätig werden kann.')
        return self


@router.post('/tasks/{identity}/automation')
def task_automation(identity: UUID, body: TaskAutomation, user=Depends(current_user)):
    from .inbox import task_lock, task_record
    with connection(user['id']) as db:
        task_lock(db, user)
        task = task_record(db, identity)
        if task['revision'] != body.revision or task['trashed'] or task['state'] != 'ready':
            raise HTTPException(409, 'Aufgabe inzwischen geändert oder nicht mehr verfügbar. Bitte neu laden.')
        principal = code_actor(db, user)
        return create_entry(Entry(kind='automation', title=body.name,
            description=f"Erstellt aus Inbox-Aufgabe „{task['title']}“ (Fassung {task['revision']}).",
            definition={'flow': json.dumps(body.plan),**({'assistant_policy':body.policy} if body.policy else {})}), principal, body.id)


@router.get('/rule-templates')
def templates(identity:str='',mode:Literal['suggest','tasks']='suggest',user=Depends(current_user)):
    from .inbox_automation_templates import CATALOG,template
    with connection(user['id']) as db:code_actor(db,user)
    return template(identity,mode) if identity else CATALOG


@router.get('/task-templates')
def task_templates(identity:str='',user=Depends(current_user)):
    from .inbox_automation_templates import TASK_CATALOG,template
    with connection(user['id']) as db:code_actor(db,user)
    if identity and identity not in {v['id'] for v in TASK_CATALOG}:raise HTTPException(422,'Aufgabenvorlage auswählen.')
    return template(identity) if identity else TASK_CATALOG


@router.post('/task-automations')
def task_plan(body:TaskAutomation,user=Depends(current_user)):
    with connection(user['id']) as db:
        principal=code_actor(db,user)
        return create_entry(Entry(kind='automation',title=body.name,definition={'flow':json.dumps(body.plan),**({'assistant_policy':body.policy} if body.policy else {})}),principal,body.id)
