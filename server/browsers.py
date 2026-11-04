"""Owner-scoped browser sessions; the LLM uses the remote MCP's own tools."""
from typing import Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
import httpx

from .auth import current_user
from .content import personal_owner
from .db import connection
from .code_runtime_client import client
from . import desktop_browser

router=APIRouter(prefix='/api/browsers')
Kind=Literal['conversation','code']
SETUP='/?app=settings&section=code-build'


def authorize(user, kind, identity):
    if user.get('device_id'):
        from .devices import require
        require(user,'services')
        require(user,'code' if kind=='code' else 'tasks')
    if kind=='code':
        from .code_project_access import authorized
        with authorized(identity,user,kinds=('code','app'),lock=False):pass
    else:
        from .desktop_app_tasks import read_result
        with connection(user['id']) as db:
            row=db.execute('SELECT actor_id,data_owner,conversation_id,kind,dismissed FROM tasks WHERE id=%s',(identity,)).fetchone()
            if (not row or str(row['actor_id'])!=str(user['id']) or row['data_owner']!=personal_owner(user)
                    or str(row['conversation_id'])!=str(identity) or row['kind']!='assistant' or row['dismissed']):
                raise HTTPException(404,'Dieses persönliche Gespräch ist nicht verfügbar.')
            read_result(db,identity,user)
    return str(uuid5(UUID(str(user['id'])),'browser:'+kind+':'+str(identity)))


def runtime(user, context, method, suffix='', body=None):
    try:
        values=desktop_browser.grants(user['id'])
        with client() as http:
            desktop_browser.sync(http,user['id'],values)
            response=http.request(method,'/browsers/'+str(user['id'])+'/'+context+suffix,json=body,timeout=70)
        current=desktop_browser.grants(user['id'])
        if current!=values:
            with client() as http:desktop_browser.sync(http,user['id'],current)
            raise HTTPException(409,'Die Desktop-Freigabe wurde geändert. Browserzustand vor weiteren Aktionen prüfen.')
        if not response.is_success:
            raise HTTPException(response.status_code,response.json().get('detail','Browseraktion nicht abgeschlossen.'))
        return response.json()
    except httpx.HTTPError:
        raise HTTPException(503,'Der Browserdienst ist nicht erreichbar. Laufende Aktionen nicht ungeprüft wiederholen.') from None


class Start(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id:UUID
    target:str=Field(min_length=1,max_length=40,pattern=r'^[a-z][a-z0-9-]*$')


class Control(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1,strict=True)
    paused:bool=Field(strict=True)


class Call(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id:UUID
    name:str=Field(min_length=1,max_length=100)
    arguments:dict=Field(default_factory=dict)


@router.get('/{kind}/{context_id}')
def listing(kind:Kind,context_id:UUID,user=Depends(current_user)):
    context=authorize(user,kind,context_id)
    result=runtime(user,context,'GET')
    authorize(user,kind,context_id)
    return dict(result,setup_url=SETUP)


@router.post('/{kind}/{context_id}')
def start(kind:Kind,context_id:UUID,body:Start,user=Depends(current_user)):
    context=authorize(user,kind,context_id)
    result=runtime(user,context,'POST','/'+str(body.id),{'target':body.target})
    try:authorize(user,kind,context_id)
    except BaseException:
        runtime(user,context,'DELETE','/'+str(body.id));raise
    return result


@router.patch('/{kind}/{context_id}/{identity}')
def control(kind:Kind,context_id:UUID,identity:UUID,body:Control,user=Depends(current_user)):
    context=authorize(user,kind,context_id)
    result=runtime(user,context,'PATCH','/'+str(identity),body.model_dump())
    authorize(user,kind,context_id)
    return result


@router.delete('/{kind}/{context_id}/{identity}')
def close(kind:Kind,context_id:UUID,identity:UUID,user=Depends(current_user)):
    # Closing carries no content and remains possible after the context was archived.
    if user.get('device_id'):
        from .devices import require
        require(user,'services')
    context=str(uuid5(UUID(str(user['id'])),'browser:'+kind+':'+str(context_id)))
    return runtime(user,context,'DELETE','/'+str(identity))


@router.post('/{kind}/{context_id}/{identity}/call')
def manual_call(kind:Kind,context_id:UUID,identity:UUID,body:Call,user=Depends(current_user)):
    context=authorize(user,kind,context_id)
    result=runtime(user,context,'POST','/'+str(identity)+'/call',
                   dict(method='tools/call',params={'name':body.name,'arguments':body.arguments},human=True,call_id=str(body.id)))
    authorize(user,kind,context_id)
    return result


@router.get('/{kind}/{context_id}/{identity}/view')
def view(kind:Kind,context_id:UUID,identity:UUID,user=Depends(current_user)):
    context=authorize(user,kind,context_id)
    def read(name,arguments):
        return runtime(user,context,'POST','/'+str(identity)+'/call',
                       dict(method='tools/call',params={'name':name,'arguments':arguments},human=True))
    tabs=read('browser_tabs',{'action':'list'})
    picture=read('browser_take_screenshot',{'type':'jpeg','scale':'css'})
    authorize(user,kind,context_id)
    return dict(tabs=tabs,image=next((p for p in picture.get('content',[]) if p.get('type')=='image'),None))


def task_scope(task):
    from .remote_mcp import authority
    if task.get('routine_id'):
        raise HTTPException(403,'Hintergrundroutinen besitzen keine interaktive Browsersitzung.')
    with connection(task['actor_id']) as db:
        user=authority(db,task)
        code=db.execute('SELECT entry_id FROM code_native_turns WHERE task_id=%s',(task['id'],)).fetchone()
        row=db.execute('SELECT conversation_id FROM tasks WHERE id=%s',(task['id'],)).fetchone()
    kind='code' if code else 'conversation'
    identity=code['entry_id'] if code else row['conversation_id']
    # A running Code task carries a durable task grant, not a browser-cookie grant.
    context=(str(uuid5(UUID(str(user['id'])),'browser:code:'+str(identity)))
             if code else authorize(user,kind,identity))
    return user,kind,identity,context


def model(task,action,identity=None,target=None,name=None,arguments=None,call_id=None):
    user,kind,source,context=task_scope(task)
    if action=='list':
        result=runtime(user,context,'GET')
        task_scope(task)
        return dict(result,setup_url=SETUP)
    if action=='start':
        if not identity or not target:raise ValueError('Browserkennung und freigegebenen Rechner angeben.')
        result=runtime(user,context,'POST','/'+str(identity),{'target':target})
    elif action=='tools':result=runtime(user,context,'POST','/'+str(identity)+'/call',dict(method='tools/list'))
    elif action=='call':result=runtime(user,context,'POST','/'+str(identity)+'/call',
                                    dict(method='tools/call',params={'name':name,'arguments':arguments or {}},call_id=str(call_id)))
    elif action=='close':result=runtime(user,context,'DELETE','/'+str(identity))
    else:raise ValueError('Unbekannte Browseraktion.')
    try:task_scope(task)
    except BaseException:
        if action=='start':
            runtime(user,context,'DELETE','/'+str(identity))
        raise
    return dict(result,panel_url=(f'/?app=code&entry={source}' if kind=='code' else f'/?app=conversations&task={source}')+'&browser='+str(identity))
