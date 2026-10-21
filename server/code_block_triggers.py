"""Entry-locked v3 starts and short durable transitions, separate from model tasks."""
import copy
import hashlib
import json
from datetime import datetime,timedelta,timezone
from time import monotonic
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,ConfigDict,Field
from psycopg.types.json import Jsonb
from psycopg.errors import LockNotAvailable
from .auth import current_user
from .db import connection
from .code_blocks import parse
from .code_block_v3 import config
from .code_library import record,locked_entries
from . import code_block_sources as sources
from .code_app_access import request as app_request,device as app_device,REVISION

router=APIRouter(prefix='/api/code-library')
FOLDER_EVENT_PAGE=100


def configure(db,item):
    db.execute('''INSERT INTO code_block_triggers(entry_id,owner_id,entry_revision) VALUES(%s,%s,%s)
      ON CONFLICT(entry_id) DO UPDATE SET entry_revision=excluded.entry_revision,
      revision=code_block_triggers.revision+1,enabled=false,test_run_id=NULL,device_id=NULL,device_revision=NULL,desktop_bound=false,next_run=NULL,observed='{}',error='',updated=now()''',(item['id'],item['owner_id'],item['revision']))
    db.execute("UPDATE code_block_runs SET state='paused',revision=revision+1,updated=now() WHERE entry_id=%s AND state IN ('running','waiting_approval')",(item['id'],))


def trigger(db,item,lock=False):
    if item['kind']!='automation' or not item['definition'].get('flow'):raise HTTPException(422,'Automatische Bausteinstarts benötigen eine neue Automation.')
    if parse(item['definition']['flow']).get('version')!=3:raise HTTPException(422,'Automatische Bausteinstarts benötigen eine neue Automation.')
    row=db.execute('SELECT * FROM code_block_triggers WHERE entry_id=%s'+(' FOR UPDATE' if lock else ''),(item['id'],)).fetchone()
    if not row:raise HTTPException(404,'Auslöser nicht gefunden. Bitte den Ablauf erneut speichern.')
    return row


@router.get('/{identity}/block-trigger')
def status(identity:UUID,user=Depends(current_user)):
    with connection(user['id']) as db:
        item=record(db,identity);row=trigger(db,item)
        tested=db.execute("SELECT id FROM code_block_runs WHERE entry_id=%s AND entry_revision=%s AND testing AND state='completed' ORDER BY created DESC LIMIT 1",(identity,item['revision'])).fetchone()
        return {**row,'test_run_id':tested['id'] if tested else None,'daily_budget':24,'max_parallel':1}


class Enabled(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1)
    trigger_revision:int=Field(ge=1)
    enabled:bool
    pause_runs:bool=False


def next_time(plan,now):
    source=config(plan['nodes'][0]);chosen=source.get('trigger',{})
    if chosen.get('kind')!='clock':return now+timedelta(seconds=15)
    from .code_clock import starts
    dates=starts(chosen['clock'],now.timestamp(),count=1,zone=chosen.get('timezone','Europe/Zurich'))
    return datetime.fromtimestamp(dates[0],timezone.utc) if dates else None


def observation(db,plan,previous=None):
    source=config(plan['nodes'][0]);kind=source['trigger']['kind']
    if kind=='folder':
        folder=sources.folder_binding(db,source)
        # Cursor/run insertion share Drive's event lock; effects use separate writers.
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(str(folder['workspace_id']),))
        folder=sources.folder_binding(db,source)
        high=db.execute('SELECT coalesce(max(id),0) AS id FROM events WHERE workspace_id=%s',(folder['workspace_id'],)).fetchone()['id']
        result=dict(folder_id=str(folder['id']),folder_revision=folder['revision'],event_id=high)
        if previous is None:return result
        page=db.execute('SELECT id,kind,payload FROM events WHERE workspace_id=%s AND id>%s AND id<=%s ORDER BY id LIMIT %s',(folder['workspace_id'],previous['event_id'],high,FOLDER_EVENT_PAGE)).fetchall()
        result['event_id']=page[-1]['id'] if page else high
        candidates=[]
        for event in page:
            if event['kind'] not in ('file.created','file.updated','file.restored') or not isinstance(event['payload'],dict):continue
            try:identity=UUID(event['payload'].get('id',''))
            except (ValueError,TypeError,AttributeError):continue
            candidates.append((event['id'],identity))
        if not candidates:return result
        rows=db.execute("SELECT id,family,version,revision,sha256 FROM files WHERE id=ANY(%s::uuid[]) AND workspace_id=%s AND folder_id=%s AND purpose='user' AND current AND NOT trashed",([identity for _,identity in candidates],folder['workspace_id'],folder['id'])).fetchall()
        current={row['id']:row for row in rows}
        for event_id,identity in candidates:
            if identity not in current:continue
            row=current[identity]
            result.update(event_id=event_id,id=str(row['id']),family=str(row['family']),revision=row['version'],file_revision=row['revision'],sha256=row['sha256'])
            break
        return result
    if kind=='file':
        ref=source['ref'];selected=db.execute('SELECT family FROM files WHERE id=%s AND NOT trashed',(UUID(ref['id']),)).fetchone()
        if not selected:raise HTTPException(404,'Die Kontextdatei ist nicht mehr freigegeben.')
        row=db.execute('SELECT id,family,version,sha256 FROM files WHERE family=%s AND current AND NOT trashed',(selected['family'],)).fetchone()
        if not row:raise HTTPException(404,'Die Kontextdatei ist nicht mehr freigegeben.')
        return dict(id=str(row['id']),family=str(row['family']),revision=row['version'],sha256=row['sha256'])
    if kind=='project':
        from .project_collections import project
        row=project(db,UUID(source['project_id']))
        if row['archived']:raise HTTPException(409,'Das ausgewählte Projekt ist archiviert.')
        return dict(revision=row['revision'],event_id=sources.project_event(db,source['project_id']),metadata_signature=sources.project_state(db,row['id'])['signature'])
    return {}


@router.patch('/{identity}/block-trigger')
def enable(identity:UUID,body:Enabled,user=Depends(current_user)):
    if body.enabled and body.pause_runs:raise HTTPException(422,'Durchläufe pausieren und Aktivieren bleiben getrennte Aktionen.')
    with connection(user['id']) as db,app_request(db,user) as user:
        item=record(db,identity,True);row=trigger(db,item,True)
        if item['revision']!=body.revision or row['revision']!=body.trigger_revision:raise HTTPException(409,'Auslöser inzwischen geändert. Bitte neu laden.')
        if item['archived']:raise HTTPException(409,'Der Code-Eintrag liegt im Papierkorb. Zuerst wiederherstellen.')
        now=datetime.now(timezone.utc);plan=parse(item['definition']['flow']);date=None;observed={};tested=None
        if body.enabled:
            try:sources.configured(plan)
            except (ValueError,TypeError,KeyError):raise HTTPException(422,'Bitte alle Bausteine und Ziele einrichten.') from None
            if not config(plan['nodes'][0]).get('trigger'):raise HTTPException(422,'Bitte zuerst einen automatischen Auslöser auswählen.')
            sources.check(db,plan,user)
            tested=db.execute("SELECT id FROM code_block_runs WHERE entry_id=%s AND entry_revision=%s AND testing AND state='completed' AND value->'plan'=%s ORDER BY created DESC LIMIT 1",(identity,item['revision'],Jsonb(plan))).fetchone()
            if not tested:raise HTTPException(409,'Diese gespeicherte Fassung zuerst erfolgreich testen.')
            if db.execute("SELECT 1 FROM code_block_runs WHERE entry_id=%s AND state NOT IN ('completed','cancelled')",(identity,)).fetchone():raise HTTPException(409,'Bitte zuerst offene Durchläufe abschließen oder abbrechen.')
            date=next_time(plan,now)
            if date is None:raise HTTPException(422,'Bitte eine zukünftige Startzeit wählen.')
            observed=observation(db,plan)
        else:
            db.execute("UPDATE code_block_runs SET state='paused',revision=revision+1,updated=now() WHERE entry_id=%s AND state IN ('running','waiting_approval') AND (%s OR value->'event'->>'background'='true')",(identity,body.pause_runs))
        return db.execute('UPDATE code_block_triggers SET enabled=%s,revision=revision+1,test_run_id=%s,device_id=%s,device_revision=%s,desktop_bound=%s,next_run=%s,observed=%s,error=\'\',updated=now() WHERE entry_id=%s RETURNING *',(body.enabled,tested['id'] if tested else row['test_run_id'],user.get('device_id') if body.enabled else row['device_id'],user.get(REVISION) if body.enabled else row['device_revision'],REVISION in user if body.enabled else row['desktop_bound'],date,Jsonb(observed),identity)).fetchone()


def fence(db,run):
    if not run['value'].get('event',{}).get('background'):return
    row=db.execute('SELECT enabled,entry_revision,revision,device_id,device_revision,desktop_bound FROM code_block_triggers WHERE entry_id=%s'+(' FOR SHARE' if REVISION in run['value'] else ''),(run['entry_id'],)).fetchone()
    if not row or not row['enabled'] or row['entry_revision']!=run['entry_revision']:raise HTTPException(409,'Auslöser pausiert oder geändert. Keine weiteren Aktionen ausführen.')
    if REVISION in run['value'] and (not row['desktop_bound'] or type(row['device_revision']) is not int or row['device_revision']<1 or row['device_revision']!=run['value'][REVISION] or str(row['device_id'])!=run['value'].get('device_id') or row['revision']!=run['value']['event']['trigger_revision']):
        raise HTTPException(409,'Die ursprüngliche automatische Code-Freigabe wurde geändert.')
    if run['value']['event']['kind']=='folder':
        source=config(run['value']['plan']['nodes'][0]);folder=sources.folder_binding(db,source)
        observed=run['value']['event']['observed'];current=sources.folder_file(db,folder,source['ref'])
        if observed['folder_id']!=str(folder['id']) or any(observed[key]!=value for key,value in current.items()):
            raise HTTPException(409,'Die ausgelöste Datei wurde geändert. Keine weiteren Aktionen ausführen.')


def ignore_own_project_change(db,run,identity,revision):
    source=config(run['value']['plan']['nodes'][0])
    if source['kind']=='project' and source.get('trigger',{}).get('kind')=='project' and source['project_id']==str(identity):
        observed=dict(revision=revision,event_id=sources.project_event(db,identity),metadata_signature=run['value']['project_metadata'][str(identity)])
        db.execute('UPDATE code_block_triggers SET observed=%s WHERE entry_id=%s AND entry_revision=%s AND enabled',(Jsonb(observed),run['entry_id'],run['entry_revision']))


def completed(db,run):
    source=config(run['value']['plan']['nodes'][0]);chosen=source.get('trigger',{})
    if run['value'].get('event',{}).get('background') and chosen.get('kind')=='clock' and chosen['clock']['kind']=='once':
        db.execute('UPDATE code_block_triggers SET enabled=false,next_run=NULL,revision=revision+1,updated=now() WHERE entry_id=%s AND entry_revision=%s',(run['entry_id'],run['entry_revision']))


def dispatch(db,item,row,user,now):
    from .code_block_runtime import start
    from .code_block_runs import Start
    plan=parse(item['definition']['flow']);source=config(plan['nodes'][0]);kind=source['trigger']['kind']
    if row.get('device_id'):user={**user,'device_id':row['device_id']}
    if row.get('desktop_bound') and (type(row.get('device_revision')) is not int or row['device_revision']<1):
        raise HTTPException(403,'Die gespeicherte automatische Code-Gerätefreigabe ist unvollständig.')
    if row.get('desktop_bound') or row.get('device_revision') is not None:user=app_device(db,user,row['device_revision'])
    sources.device_grants(user,plan)
    if item['archived'] or item['revision']!=row['entry_revision']:raise HTTPException(409,'Gespeicherter Ablauf geändert. Bitte erneut testen und aktivieren.')
    if kind=='folder':sources.folder_binding(db,source)
    if db.execute("SELECT 1 FROM code_block_runs WHERE entry_id=%s AND state NOT IN ('completed','cancelled')",(item['id'],)).fetchone():return
    if db.execute("SELECT count(*) AS n FROM code_block_runs WHERE owner_id=%s AND created>now()-interval '24 hours' AND value->'event'->>'background'='true'",(user['id'],)).fetchone()['n']>=24:return
    observed=observation(db,plan,row['observed'] if kind=='folder' else None);revisions={}
    if kind!='clock':
        db.execute('UPDATE code_block_triggers SET next_run=%s WHERE entry_id=%s',(now+timedelta(seconds=15),item['id']))
        if kind=='folder' and 'id' not in observed:
            db.execute('UPDATE code_block_triggers SET observed=%s WHERE entry_id=%s',(Jsonb(observed),item['id']))
            return
        if observed==row['observed']:return
        if kind=='folder':source['ref']=dict(id=observed['id'],kind='file',revision=observed['revision'],mode='reference')
        elif kind=='file':
            if observed['family']!=row['observed']['family']:raise HTTPException(409,'Die ausgewählte Dateifolge wurde geändert. Bitte erneut auswählen.')
            source['ref'].update(id=observed['id'],revision=observed['revision'])
        else:source['revision']=observed['revision'];revisions[source['project_id']]=observed['revision']
        plan=copy.deepcopy(plan);plan['nodes'][0]['config']=json.dumps(source,ensure_ascii=False,separators=(',',':'))
        # A later event for the same current head must not duplicate its run.
        stamp=json.dumps({key:value for key,value in observed.items() if kind!='folder' or key!='event_id'},sort_keys=True)
    else:
        stamp=row['next_run'].astimezone(timezone.utc).isoformat()
    key='trigger:'+str(item['revision'])+':'+hashlib.sha256(stamp.encode()).hexdigest()[:32]
    if not db.execute('SELECT 1 FROM code_block_runs WHERE entry_id=%s AND idempotency_key=%s',(item['id'],key)).fetchone():
        event=dict(background=True,kind=kind,observed=observed,trigger_revision=row['revision'])
        start(db,item,Start(revision=item['revision'],testing=False,idempotency_key=key),user,plan=plan,event=event,revisions=revisions)
    db.execute('UPDATE code_block_triggers SET next_run=%s,observed=%s WHERE entry_id=%s',(next_time(plan,now),Jsonb(observed),item['id']))


def entry_for_tick(db,identity):
    record(db,identity)
    rows=locked_entries(db,[identity],(),skip_locked=True)
    return rows[0] if rows else None


def stop_trigger(db,row,error):
    reason=str(error.detail if isinstance(error,HTTPException) else error)[:2000]
    db.execute('UPDATE code_block_triggers SET enabled=false,error=%s,revision=revision+1,next_run=NULL,updated=now() WHERE entry_id=%s AND owner_id=%s AND revision=%s AND entry_revision=%s AND enabled',(reason,row['entry_id'],row['owner_id'],row['revision'],row['entry_revision']))


def fail_run(db,row,error):
    db.execute("UPDATE code_block_runs SET state='failed',revision=revision+1,updated=now(),value=jsonb_set(jsonb_set(value,ARRAY['steps',cursor::text,'error'],to_jsonb(%s::text)),ARRAY['steps',cursor::text,'state'],'\"failed\"') WHERE id=%s AND owner_id=%s AND revision=%s AND state='running'",(str(error.detail)[:2000],row['id'],row['owner_id'],row['revision']))


def tick(now=None):
    now=now or datetime.now(timezone.utc);deadline=monotonic()+10
    with connection() as coordinator:
        if not coordinator.execute('SELECT pg_try_advisory_xact_lock(86249008) AS ok').fetchone()['ok']:return
        rows=coordinator.execute('SELECT t.entry_id,t.owner_id,t.revision,t.entry_revision FROM code_block_triggers t JOIN users u ON u.id=t.owner_id WHERE t.enabled AND u.active AND t.next_run<=%s ORDER BY t.updated LIMIT 20',(now,)).fetchall()
        for row in rows:
            if monotonic()>deadline:break
            try:
                with connection(row['owner_id']) as db:
                    db.execute("SET LOCAL lock_timeout='250ms'")
                    item=entry_for_tick(db,row['entry_id'])
                    if item is None:continue
                    current=trigger(db,item,True)
                    if not current['enabled'] or not current['next_run'] or current['next_run']>now:continue
                    try:
                        with db.transaction():dispatch(db,item,current,{'id':row['owner_id']},now)
                    except (HTTPException,ValueError) as error:stop_trigger(db,current,error)
                    db.execute('UPDATE code_block_triggers SET updated=now() WHERE entry_id=%s',(item['id'],))
            except LockNotAvailable:continue
            except (HTTPException,ValueError) as error:
                # The account may have lost RLS access between candidate selection and locking.
                stop_trigger(coordinator,row,error)
        runs=coordinator.execute("SELECT b.id,b.entry_id,b.owner_id,b.revision FROM code_block_runs b JOIN users u ON u.id=b.owner_id WHERE u.active AND b.state='running' AND b.value->'plan'->>'version'='3' ORDER BY b.updated LIMIT 20").fetchall()
        for row in runs:
            if monotonic()>deadline:break
            try:
                with connection(row['owner_id']) as db:
                    db.execute("SET LOCAL lock_timeout='250ms'")
                    item=entry_for_tick(db,row['entry_id'])
                    if item is None:continue
                    run=db.execute("SELECT * FROM code_block_runs WHERE id=%s AND state='running' FOR UPDATE SKIP LOCKED",(row['id'],)).fetchone()
                    if not run:continue
                    from .code_block_runtime import advance
                    try:
                        with db.transaction():updated=advance(db,item,run,'next',{'id':row['owner_id']},now)
                    except HTTPException as error:
                        fail_run(db,run,error);continue
                    if updated['revision']==run['revision']:db.execute('UPDATE code_block_runs SET updated=now() WHERE id=%s',(row['id'],))
            except LockNotAvailable:continue
            except HTTPException as error:fail_run(coordinator,row,error)
