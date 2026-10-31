"""Operator-only management; project/device grants cannot register execution hosts."""
from contextlib import contextmanager
import json
import logging
import httpx
import re
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from .auth import admin_user
from .code_runtime_client import client
from .db import connection
from .identity import digest

router=APIRouter(prefix='/api/code-build-targets')


@contextmanager
def authority(request,user):
    with connection() as db:
        row=db.execute('''SELECT u.id FROM users u JOIN sessions s ON s.user_id=u.id
            WHERE u.id=%s AND u.admin AND u.active AND s.token_hash=%s
            AND s.device_id IS NULL AND s.expires>now() FOR SHARE OF u,s''',
            (user['id'],digest(request.cookies.get('lumen_session','')))).fetchone()
        if not row:raise HTTPException(403,'Nur für die angemeldete Serververwaltung.')
        yield db


def runtime(method,path,value=None):
    try:
        with client() as http:
            response=http.request(method,'/ssh-targets'+path,json=value,timeout=25)
            if not response.is_success:
                raise HTTPException(response.status_code,response.json().get('detail','Der Buildrechner konnte nicht verwaltet werden.'))
            return response.json()
    except httpx.HTTPError:
        raise HTTPException(503,'Die Code-Laufzeit ist nicht erreichbar.') from None


@router.get('')
def listing(request:Request,user=Depends(admin_user)):
    with authority(request,user) as db:
        result=runtime('GET','')
        result['owners']=db.execute('SELECT id,name,email FROM users WHERE active ORDER BY name,id LIMIT 1000').fetchall()
        return result


@router.api_route('',methods=['POST'])
@router.api_route('/{identity}',methods=['DELETE'])
@router.api_route('/{identity}/{operation}',methods=['POST'])
async def change(request:Request,identity:str='',operation:str='',user=Depends(admin_user)):
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>16384:raise HTTPException(413,'Die Einrichtungsdaten sind zu groß.')
    try:
        value=json.loads(raw)
        if not isinstance(value,dict):raise ValueError()
        if identity:
            if not re.fullmatch('build-[a-f0-9]{24}',identity) or operation not in ('','check','activate','browser'):raise ValueError()
            if set(value)!=({'revision','program'} if operation=='browser' else {'revision'}) or type(value['revision']) is not int or value['revision']<1:raise ValueError()
            if operation=='browser' and value['program'] is not None:
                from .code_ssh import validate_program
                validate_program(value['program'])
        elif set(value)!={'title','owner','hostname','port','user','root','host_key'}:
            raise ValueError()
        else:
            if not isinstance(value['owner'],str):raise ValueError()
            value['owner']=str(UUID(value['owner']))
    except (ValueError,TypeError,KeyError):
        raise HTTPException(422,'Ungültige Einrichtungsdaten. Keine privaten Schlüssel oder Passwörter eintragen.') from None
    def apply():
        with authority(request,user) as db:
            if not identity and not db.execute('SELECT id FROM users WHERE id=%s AND active FOR SHARE',(value['owner'],)).fetchone():
                raise HTTPException(422,'Dieses Lumen-Konto ist nicht aktiv.')
            if operation=='activate':
                target=next((row for row in runtime('GET','')['items'] if row['id']==identity),None)
                if not target or not db.execute('SELECT id FROM users WHERE id=%s AND active FOR SHARE',(target['owner'],)).fetchone():
                    raise HTTPException(422,'Das zugeordnete Lumen-Konto ist nicht aktiv.')
            result=runtime(request.method,('/'+identity+('/'+operation if operation else '')) if identity else '',value)
            logging.getLogger('lumen.code.targets').info('Build target %s %s by %s',request.method,identity or result['id'],user['id'])
            return result
    return await run_in_threadpool(apply)
