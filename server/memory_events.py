"""Authorized new Desktop statements enter the existing skill-based account learner."""
import hashlib
import json
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,ConfigDict,Field
from .db import connection
from .devices import device_user,require
from .content import personal_owner
from .memory_preferences import load

router=APIRouter(prefix='/bridge/memory-learning')


class Answer(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    id:str=Field(min_length=1,max_length=200)
    answer:str=Field(min_length=1,max_length=8000)


class Event(BaseModel):
    model_config=ConfigDict(extra='forbid')
    event_id:UUID
    text:str=Field(min_length=1,max_length=6000)
    preferences_revision:int=Field(ge=0,strict=True)
    previous_answer:Answer|None=None


def status(db,row):
    counts=db.execute("SELECT count(*) FILTER(WHERE state='applied') AS saved,count(*) FILTER(WHERE state='pending' AND expires>now()) AS pending FROM proposals WHERE task_id=%s AND memory_meta->>'automatic'='true'",(row['id'],)).fetchone()
    state=row['memory_learning'] or ('queued' if row['state'] in ('queued','completed') else 'skipped')
    return dict(task_id=str(row['id']),state=state,**counts)


@router.post('')
def submit(body:Event,user=Depends(device_user)):
    require(user,'memory');require(user,'tasks')
    if not body.text.strip():raise HTTPException(422,'Leere Aussage wird nicht übertragen.')
    key='memory-event:'+str(user['device_id'])+':'+str(body.event_id)
    checksum=hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    with connection(user['id']) as db:
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(key,))
        row=db.execute("SELECT id,state,request_hash,memory_learning FROM tasks WHERE actor_id=%s AND idempotency_key=%s AND tool_device_id=%s AND kind='memory_learning'",(user['id'],key,user['device_id'])).fetchone()
        if row:
            if row['request_hash']!=checksum:raise HTTPException(409,'Lernereignis mit anderem Inhalt wiederverwendet.')
            return status(db,row)
        from .memory_learner import device_revision
        try:device_version=device_revision(db,dict(actor_id=user['id'],tool_device_id=user['device_id']))
        except RuntimeError:raise HTTPException(403,'Gerätefreigabe geändert.') from None
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('memory-preferences:'+str(user['id']),))
        settings=load(db)
        if not settings['enabled'] or not settings['learn'] or settings['revision']!=body.preferences_revision:
            raise HTTPException(409,'Lernfreigabe geändert oder ausgeschaltet. Nichts übertragen.')
        from .jobs import check_limits
        owner=personal_owner(user);check_limits(db,user['id'],owner)
        identity=uuid4()
        checkpoint=dict(memory_preferences_revision=settings['revision'],memory_device_revision=device_version,
                        previous_answer=body.previous_answer.model_dump() if body.previous_answer else {})
        row=db.execute("""INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,conversation_id,idempotency_key,request_hash,tool_device_id,tools_enabled,checkpoint)
            VALUES(%s,%s,%s,'Lumen Gedächtnis · Desktop',%s,'memory_learning','server',%s,%s,%s,%s,false,%s) RETURNING id,state,memory_learning""",
            (identity,owner,user['id'],body.text,identity,key,checksum,user['device_id'],json.dumps(checkpoint))).fetchone()
        db.execute('INSERT INTO outbox(task_id) VALUES(%s)',(identity,))
        return status(db,row)


@router.get('/{identity}')
def read(identity:UUID,user=Depends(device_user)):
    require(user,'memory');require(user,'tasks')
    with connection(user['id']) as db:
        row=db.execute("SELECT id,state,memory_learning FROM tasks WHERE id=%s AND actor_id=%s AND tool_device_id=%s AND kind='memory_learning'",(identity,user['id'],user['device_id'])).fetchone()
        if not row:raise HTTPException(404,'Lernereignis nicht gefunden.')
        return status(db,row)
