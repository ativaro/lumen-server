"""Use the existing paired-device credential for a disposable local browser."""
import hashlib
import json
import httpx
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from .db import connection
from .devices import device_user, require
from .code_runtime_client import client

router=APIRouter(prefix='/bridge/browser')


def grants(owner):
    with connection() as db:
        rows=db.execute("""SELECT d.id,d.name,d.permissions_revision,d.token_hash FROM devices d
            JOIN users u ON u.id=d.user_id WHERE d.user_id=%s AND d.kind='desktop'
            AND NOT d.revoked AND u.active AND ARRAY['desktop','browser']::text[] <@ d.capabilities""",(owner,)).fetchall()
    return {str(row['id']):dict(title=row['name'],grant=hashlib.sha256(
        json.dumps([row['permissions_revision'],row['token_hash']],default=str).encode()).hexdigest()) for row in rows}


def sync(http,owner,values):
    response=http.post('/browser-desktops/'+str(owner),json={'grants':{key:value['grant'] for key,value in values.items()}})
    response.raise_for_status()


class Access(BaseModel):
    model_config=ConfigDict(extra='forbid')
    enabled:bool


@router.post('/access')
def access(body:Access,user=Depends(device_user)):
    require(user,'desktop')
    with connection() as db:
        row=db.execute("SELECT capabilities FROM devices WHERE id=%s AND user_id=%s AND kind='desktop' AND NOT revoked FOR UPDATE",(user['device_id'],user['id'])).fetchone()
        if not row:raise HTTPException(403,'Kein verbundener Desktop.')
        rights=[value for value in row['capabilities'] if value!='browser']
        if body.enabled:rights.append('browser')
        db.execute('UPDATE devices SET capabilities=%s,permissions_revision=permissions_revision+1 WHERE id=%s',(rights,user['device_id']))
    with client() as http:sync(http,user['id'],grants(user['id']))
    return {'enabled':body.enabled}


class Poll(BaseModel):
    model_config=ConfigDict(extra='forbid')
    instance:UUID


class Reply(Poll):
    id:UUID
    result:dict


def forward(user,body,operation):
    require(user,'desktop');require(user,'browser')
    values=grants(user['id']);device=str(user['device_id'])
    if device not in values:raise HTTPException(403,'Browserfreigabe beendet.')
    payload=body.model_dump(mode='json')
    if operation=='poll':payload.update(values[device])
    try:
        with client() as http:
            sync(http,user['id'],values)
            response=http.post('/browser-desktops/'+str(user['id'])+'/'+device+'/'+operation,json=payload,timeout=20)
            require(user,'browser')
    except httpx.HTTPError:
        raise HTTPException(503,'Die Browserverbindung ist unterbrochen.') from None
    if not response.is_success:raise HTTPException(response.status_code,'Die Browserverbindung wurde beendet.')
    return response.json()


@router.post('/poll')
def poll(body:Poll,user=Depends(device_user)):
    return forward(user,body,'poll')


@router.post('/reply')
def reply(body:Reply,user=Depends(device_user)):
    if len(json.dumps(body.result).encode())>4*1024*1024:raise HTTPException(413,'Browserantwort zu groß.')
    return forward(user,body,'reply')
