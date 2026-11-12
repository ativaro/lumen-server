"""Run admission still used by the Python scheduler, event test and worker guards; HTTP is native."""
import json
import os
from uuid import UUID,uuid4
from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field
from psycopg.types.json import Jsonb
from .code_library import record
from .code_blocks import parse
from .code_app_access import run_actor,effects,REVISION

TERMINAL=('completed','cancelled')


def source_ref(value):
    from .context import ContextRef
    if not isinstance(value,dict):raise ValueError('Ungültige Quellenreferenz.')
    if value.get('kind') not in ('note','file'):
        raise HTTPException(422,'Diese Funktion unterstützt derzeit nur Notizen und Dateien. Bitte eine dieser Quellen auswählen.')
    return ContextRef(**value).model_dump(mode='json')


def configured(plan):
    for n in plan['nodes']:
        if n['kind']=='read_file':
            source_ref(json.loads(n['config']))
        elif n['kind']=='ai' and not n['config'].strip():raise ValueError('Bitte den KI-Auftrag beschreiben.')
        elif n['kind']=='save_file':
            from .files import FolderName
            FolderName(name=n['config'])
            if not n['config'].lower().endswith('.txt'):raise ValueError('Ergebnisdatei: bitte einen Namen mit .txt wählen.')
        elif n['kind']=='create_task':
            value=json.loads(n['config'])
            if set(value)!={'project_id','parent_id'}:raise ValueError('Bitte ein Vorhaben im Zielprojekt auswählen.')
            UUID(value['project_id']);UUID(value['parent_id'])
    return plan


def check_sources(db,plan,user,destination=None):
    effects(db,user,plan)
    for n in plan['nodes']:
        if n['kind']=='read_file':source(db,json.loads(n['config']),user,destination,metadata_only=True)
        elif n['kind']=='create_task':
            from .project_collections import project
            project(db,UUID(json.loads(n['config'])['project_id']),write=True)


def source(db,ref,user,destination=None,metadata_only=False):
    from .context import read
    from .files import file_record
    ref=source_ref(ref)
    pdf=False
    if ref['kind']=='file':
        row=file_record(UUID(ref['id']),user)
        pdf=row['mime']=='application/pdf'
    result=read(db,ref,metadata_only=metadata_only,destination=destination)
    if result.get('next_offset') is not None:
        raise HTTPException(413,'Dieser Textbaustein kann die Quelle nicht vollständig übernehmen. Für vollständiges Lesen die paginierten Lumen-Dateiwerkzeuge verwenden.')
    if pdf and not metadata_only:
        # Existing text actions consume plain content; the shared reader keeps page evidence separately.
        parts=[]
        for block in result.get('blocks',[]):
            if page:=block['location'].get('page'):
                parts.append(result['text'][block['start']:block['end']].removeprefix(f'Page {page}\n'))
        if parts:
            result={**result,'text':''.join(parts)}
            result.pop('blocks',None)
    if '\0' in result['text']:raise HTTPException(422,'Die Datei enthält nicht unterstützte Steuerzeichen.')
    return {**result,'pdf':pdf}


class Start(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1)
    testing:bool=True
    input:str=Field(default='',max_length=60000,pattern=r'^[^\x00]*$')
    idempotency_key:str=Field(min_length=1,max_length=80)


def reader_sources(db,run,user):
    from .code_block_sources import references
    from .code_event_sources import checked
    from .context import read
    plan=run['value']['plan']
    refs=references(plan) if plan['version']==3 else [json.loads(n['config']) for n in plan['nodes'] if n['kind']=='read_file']
    if REVISION in user:
        from .code_app_access import source_access
        source_access(db,user,[],refs)
    for ref in refs:read(db,ref,metadata_only=True)
    if plan['version']==3:
        from .code_block_v3 import config
        source=config(plan['nodes'][0]);checked(db,source,user)
        if source['kind']=='project' and user.get('device_id'):
            from .devices import require
            require(user,'projects')


def public_run(db,run,user):
    try:
        with db.transaction():
            origin=run_actor(db,run,user)
            reader_sources(db,run,user);reader_sources(db,run,origin)
            if run['value']['plan']['version']==3:
                from .code_block_v3 import config
                source=config(run['value']['plan']['nodes'][0])
                if run['value'].get('remote_proof'):
                    from .code_event_sources import check_snapshot
                    check_snapshot(db,source,origin,run['value']['remote_proof'])
    except HTTPException:
        return {**run,'value':dict(redacted=True,text='',initial='',steps=[],plan=dict(version=3,nodes=[]))}
    if run['value'].get('contents'):
        from .code_content import authorize_snapshot
        from psycopg.errors import InsufficientPrivilege
        try:
            with db.transaction():
                authorize_snapshot(db,run['value']['contents'],user)
                origin=run_actor(db,run,user)
                authorize_snapshot(db,run['value']['contents'],origin)
                from .code_block_sources import references
                from .code_app_access import source_access
                from .context import read
                refs=references(run['value']['plan'])
                for principal in (user,origin):
                    if REVISION in principal:source_access(db,principal,[],refs)
                    for ref in refs:read(db,ref,metadata_only=True)
        except (HTTPException,InsufficientPrivilege):
            return {**run,'value':dict(redacted=True,text='',initial='',steps=[],plan=dict(version=3,nodes=[]))}
    return run



def start_entry(db, identity, body, user):
    if os.getenv('LUMEN_CODE_EVENTS','true')!='true':raise HTTPException(503,'Automationen werden gerade gewartet. Bitte später erneut versuchen.')
    item=record(db,identity,True)
    replay=db.execute('SELECT * FROM code_block_runs WHERE entry_id=%s AND idempotency_key=%s',(identity,body.idempotency_key)).fetchone()
    if replay:
        if replay['testing']!=body.testing or replay['value']['initial']!=body.input or replay['entry_revision']!=body.revision:raise HTTPException(409,'Durchlauf-ID wurde bereits anders verwendet.')
        return public_run(db,replay,user)
    if item['kind']!='automation' or item['archived'] or item['revision']!=body.revision:raise HTTPException(409,'Ablauf inzwischen geändert oder nicht verfügbar.')
    if json.loads(item['definition'].get('flow','{}')).get('version')==3:
        from .code_block_runtime import start as start_v3
        return start_v3(db,item,body,user)
    try:plan=configured(parse(item['definition'].get('flow','')))
    except (ValueError,TypeError,KeyError):raise HTTPException(422,'Bitte alle Bausteine und Ziele einrichten.') from None
    check_sources(db,plan,user)
    if db.execute("SELECT count(*) AS n FROM code_block_runs WHERE state NOT IN ('completed','cancelled')").fetchone()['n']>=10:raise HTTPException(409,'Bitte zuerst offene Durchläufe abschließen oder abbrechen.')
    value=dict(plan=plan,initial=body.input,text=body.input,pdf=False,steps=[dict(state='pending',input='',output='',error='',task_id=None,attempt=0) for _ in plan['nodes']])
    if REVISION in user:value.update(device_id=str(user['device_id']),**{REVISION:user[REVISION]})
    return db.execute('INSERT INTO code_block_runs(id,owner_id,entry_id,entry_revision,idempotency_key,testing,value) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *',(uuid4(),user['id'],identity,body.revision,body.idempotency_key,body.testing,Jsonb(value))).fetchone()


def save(db,run):
    from .code_approval_notices import update
    update(db,run)
    return db.execute('UPDATE code_block_runs SET state=%s,cursor=%s,value=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *',(run['state'],run['cursor'],Jsonb(run['value']),run['id'])).fetchone()
