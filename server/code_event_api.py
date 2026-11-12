"""Native event selection and explanation; execution stays in the saved v3 runner."""
import json
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .auth import current_user
from .db import connection
from .code_app_access import request
from .code_library import record
from .code_block_v3 import config

router = APIRouter(prefix='/api/code-library')
CATEGORIES = [('file','Datei',['file','folder'],'drive'),('message','Nachricht',['message'],'inbox'),
              ('calendar','Termin',['calendar'],'inbox'),('project','Projekt',['project'],'projects'),
              ('note','Notes',['note'],'notes'),('service','Dienst',['service'],'services'),
              ('clock','Zeitplan',['clock'],'code'),('manual','Manuell',[],'code')]


def permitted(user, area):
    if not user.get('device_id'):return True
    from .devices import require
    try:require(user, area)
    except HTTPException:return False
    return True


def selections(db, category, user):
    area = next(v[3] for v in CATEGORIES if v[0] == category)
    if not permitted(user, area):return []
    if category=='file':
        drive,photos=file_permissions(db,user)
        return db.execute("""SELECT id,name AS title,version AS revision FROM files WHERE purpose='user'
            AND current AND NOT trashed AND CASE WHEN lumen_photo_contains(data_owner,folder_id) THEN %s ELSE %s END
            ORDER BY name,id LIMIT 100""",(photos,drive)).fetchall()
    queries = {
        'file': "SELECT id,name AS title,version AS revision FROM files WHERE purpose='user' AND current AND NOT trashed ORDER BY name,id LIMIT 100",
        'note': "SELECT id,title,revision FROM documents WHERE kind='note' AND NOT deleted AND ai_allowed ORDER BY title,id LIMIT 100",
        'project': "SELECT id,title,revision FROM project_collections WHERE NOT archived ORDER BY title,id LIMIT 100",
        'message': 'SELECT id,title FROM mail_accounts WHERE user_id=%s AND NOT revoked ORDER BY title,id LIMIT 10',
        'calendar': 'SELECT id,title FROM calendar_accounts WHERE user_id=%s AND NOT revoked ORDER BY title,id LIMIT 10',
        'service': 'SELECT id,title,revision FROM service_access WHERE user_id=%s AND NOT revoked ORDER BY title,id LIMIT 100',
    }
    if category not in queries:return []
    return db.execute(queries[category], (user['id'],) if category in ('message','calendar','service') else ()).fetchall()


def file_permissions(db,user):
    from .code_app_access import source_areas
    areas=source_areas(db,user)
    return (areas is None or {'artifacts','drive'}<=areas,areas is None or {'artifacts','photos'}<=areas)


@router.get('/event-catalog')
def catalog(user=Depends(current_user)):
    with connection(user['id']) as db, request(db,user) as principal:
        rows=[]
        for category,title,kinds,area in CATEGORIES:
            sources=selections(db,category,principal)
            if category=='calendar' and permitted(principal,'inbox'):
                from .calendar_external import overview
                sources=[row for row in overview(user=principal) if not row['archived'] and row['role']!='invited']
            if category=='service':
                for source in sources:
                    ready=db.execute('''SELECT 1 FROM code_service_inputs i JOIN code_service_events e
                        ON e.service_id=i.service_id AND e.service_revision=i.service_revision AND e.input_revision=i.revision
                        WHERE i.service_id=%s AND i.service_revision=%s LIMIT 1''',(source['id'],source['revision'])).fetchone()
                    source.update(available=bool(ready),requires_setup=not bool(ready),setup='/api/code-library/service-inputs/'+str(source['id']))
            available=permitted(principal,area) and (bool(sources) or category in ('clock','manual'))
            rows.append(dict(id=category,title=title,trigger_kinds=kinds,available=available,
                             requires_setup=not available,sources=sources,setup=area))
        return dict(version=1,categories=rows)


@router.get('/event-sources')
def event_sources(category:Literal['file','note','project','message','calendar','service'],
                  account_id:UUID|None=None,folder_id:UUID|None=None,project_id:UUID|None=None,
                  calendar_id:UUID|None=None,unified:bool=False,
                  mailbox:str=Query('',max_length=2000),calendar:str=Query('',max_length=2000),
                  user=Depends(current_user)):
    with connection(user['id']) as db, request(db,user) as principal:
        allowed=selections(db,category,principal)
        if not permitted(principal,next(v[3] for v in CATEGORIES if v[0]==category)):
            raise HTTPException(403,'Dieser Ereignisbereich ist für das Gerät nicht freigegeben.')
        if category=='calendar' and (unified or calendar_id):
            from .calendar_external import overview
            from .code_event_sources import calendar_rows
            choices=[row for row in overview(user=principal) if not row['archived'] and row['role']!='invited']
            if not calendar_id:return dict(step='calendar',items=[dict(id=row['id'],title=row['title']) for row in choices])
            if not any(row['id']==calendar_id for row in choices):raise HTTPException(404,'Kalender nicht verfügbar.')
            values=calendar_rows({'calendar_id':str(calendar_id)},principal,datetime.now(timezone.utc))
            return dict(step='sample',items=[dict(id=v['uid']+':'+v['start'],title=v['title'],config=dict(kind='calendar',text='',trigger=dict(kind='calendar',calendar_id=str(calendar_id),timezone='UTC',event='upcoming',minutes=30,sample=dict(uid=v['uid'],start=v['start'])))) for v in values])
        if category in ('file','note','project'):
            items=[];folders=[]
            if category=='file':
                drive,photos=file_permissions(db,principal)
                folders=db.execute('''SELECT id,name AS title,revision FROM file_folders WHERE NOT trashed
                    AND CASE WHEN lumen_photo_contains(data_owner,id) THEN %s ELSE %s END ORDER BY name,id LIMIT 100''',(photos,drive)).fetchall()
                if folder_id:
                    folder=next((f for f in folders if f['id']==folder_id),None)
                    if not folder:raise HTTPException(404,'Drive-Ordner nicht verfügbar.')
                    allowed=db.execute("""SELECT id,name AS title,version AS revision FROM files WHERE folder_id=%s
                        AND purpose='user' AND current AND NOT trashed AND CASE WHEN lumen_photo_contains(data_owner,folder_id)
                        THEN %s ELSE %s END ORDER BY name,id LIMIT 100""",(folder_id,photos,drive)).fetchall()
            for row in allowed:
                if category=='project':value=dict(kind='project',project_id=str(row['id']),revision=row['revision'],trigger=dict(kind='project',event='any'))
                else:
                    ref=dict(kind='note' if category=='note' else 'file',id=str(row['id']),revision=row['revision'],mode='reference')
                    trigger=dict(kind='note',event='changed') if category=='note' else dict(kind='file')
                    if category=='note' and project_id:
                        from .project_collections import project,question_source_belongs
                        from .context import ContextRef
                        project(db,project_id)
                        if not question_source_belongs(db,project_id,ContextRef(**ref)):continue
                        trigger.update(project_id=str(project_id))
                    if category=='file' and folder_id:trigger=dict(kind='folder',folder_id=str(folder_id),revision=folder['revision'],event='any',recursive=False)
                    value=dict(kind='file',ref=ref,trigger=trigger)
                items.append(dict(id=row['id'],title=row['title'],config=value))
            return dict(step='sample',items=items,folders=folders)
        if not account_id:return dict(step='connection',items=allowed)
        if not any(v['id']==account_id for v in allowed):raise HTTPException(404,'Verbindung nicht verfügbar.')
        if category=='message':
            from .inbox import folders,read_mail
            if not mailbox:
                values=folders(account_id,principal)
                return dict(step='mailbox',items=[dict(id=v['id'],title=v['name']) for v in values['folders']],truncated=values['truncated'])
            values=read_mail(account_id,principal,folder=mailbox)
            return dict(step='sample',items=[dict(id=str(v['uid']),title=v['subject'] or '(Ohne Betreff)',config=dict(kind='message',text='',trigger=dict(kind='message',account_id=str(account_id),mailbox=mailbox,sender='',sample=dict(uid=v['uid'],validity=v['validity'])))) for v in values['messages']])
        if category=='calendar':
            from .calendar import calendars,events
            if not calendar:
                return dict(step='calendar',items=[dict(id=v['path'],title=v.get('title') or v.get('name') or v['path']) for v in calendars(account_id,principal)])
            now=datetime.now(timezone.utc).date()
            values=events(account_id,now-timedelta(days=1),now+timedelta(days=89),calendar,principal)
            return dict(step='sample',items=[dict(id=v['uid']+':'+v['start'],title=v['title'],config=dict(kind='calendar',text='',trigger=dict(kind='calendar',account_id=str(account_id),calendar=calendar,event='upcoming',minutes=30,sample=dict(uid=v['uid'],start=v['start'])))) for v in values])
        service=next(v for v in allowed if v['id']==account_id)
        values=db.execute('''SELECT e.id,e.event FROM code_service_events e JOIN code_service_inputs i ON i.service_id=e.service_id
            WHERE e.service_id=%s AND e.service_revision=%s AND e.input_revision=i.revision
            AND i.service_revision=e.service_revision ORDER BY e.sequence DESC LIMIT 100''',(account_id,service['revision'])).fetchall()
        return dict(step='sample' if values else 'setup',setup='/api/code-library/service-inputs/'+str(account_id),items=[dict(id=v['id'],title=v['event'] or 'Dienstmeldung',config=dict(kind='text',text='',trigger=dict(kind='service',service_id=str(account_id),revision=service['revision'],event=v['event'],sample_id=str(v['id'])))) for v in values])


class EventTest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1)
    mode:Literal['explain','run']='explain'
    event:dict|None=None
    idempotency_key:str|None=Field(default=None,min_length=1,max_length=80)


@router.post('/{identity}/event-test')
def event_test(identity:UUID,body:EventTest,user=Depends(current_user)):
    from .code_blocks import parse
    from .code_block_sources import check,input_value,configured
    from .code_conditions import evaluate
    with connection(user['id']) as db, request(db,user) as principal:
        item=record(db,identity,True)
        if item['archived'] or item['revision']!=body.revision:raise HTTPException(409,'Ablauf inzwischen geändert. Neu laden.')
        plan=parse(item['definition'].get('flow',''))
        if plan['version']!=3:raise HTTPException(422,'Ereignisse verwenden den v3-Ablauf.')
        if body.mode=='run':
            if body.event is not None:raise HTTPException(422,'Für den vollständigen Test nur die tatsächlich gewählte Quelle verwenden.')
            if not body.idempotency_key:raise HTTPException(422,'Eine eindeutige Testkennung ist erforderlich.')
    if body.mode=='run':
        # The native runner admits the test run after this request released the entry lock.
        from .rust_tools import code_request
        run=code_request(user,'POST','/api/code-library/'+str(identity)+'/block-runs',dict(revision=body.revision,testing=True,idempotency_key=body.idempotency_key))
        return dict(mode='run',qualified=False,writes=False,entry_revision=item['revision'],run=run)
    with connection(user['id']) as db, request(db,user) as principal:
        if len(json.dumps(body.event or {}))>16000:raise HTTPException(413,'Das Beispielereignis ist zu groß.')
        try:configured(plan)
        except (ValueError,TypeError,KeyError):raise HTTPException(422,'Bitte die Quelle und alle Aktionen einrichten.') from None
        check(db,plan,principal)
        data=input_value(db,plan['nodes'][0],principal);data.update(body.event or {})
        source=config(plan['nodes'][0]);chosen=source.get('trigger',{})
        trace=[dict(stage='source',title='Quelle',matched=True,reason='Die ausgewählte Quelle ist aktuell lesbar.')]
        duplicate=bool(data.get('duplicate'));own=bool(data.get('own_change'))
        match=not duplicate and not own
        trace += [dict(stage='dedupe',title='Doppelte Ereignisse',matched=not duplicate,reason='Bereits verarbeitete Ereigniskennung.' if duplicate else 'Keine doppelte Ereigniskennung im Beispiel.'),dict(stage='own_change',title='Eigene Änderungen',matched=not own,reason='Eigene Ergebnisaktion wird übersprungen.' if own else 'Kein eigener Ergebnisvorgang im Beispiel.')]
        sender=chosen.get('sender','')
        filtered=not sender or sender.casefold() in str(data.get('sender','')).casefold()
        reason='Auslöserfilter trifft zu.' if filtered else 'Der ausgewählte Absender trifft nicht zu.'
        event=chosen.get('event','any')
        if chosen.get('kind') in ('folder','note','project','calendar','service') and event not in ('','any'):
            if data.get('event') is None:
                filtered=None;reason='Ohne Ereignisart im Beispiel ist dieser Filter erst bei einem tatsächlichen Ereignis entscheidbar.'
            else:
                filtered=data['event']==event;reason='Die Ereignisart trifft zu.' if filtered else 'Die Ereignisart trifft nicht zu.'
        trace.append(dict(stage='trigger',title='Auslöserfilter',matched=filtered,pending=filtered is None,reason=reason))
        if filtered is not None:match=match and filtered
        deferred=filtered is None
        for node in plan['nodes'][1:]:
            if node['kind']=='condition':
                if deferred:
                    trace.append(dict(stage='condition',title=node['title'],matched=None,pending=True,reason='Erst der vollständige Test kann diese Bedingung nach dem vorherigen Schritt prüfen.'))
                else:
                    result=evaluate(config(node),data);match=match and result
                    trace.append(dict(stage='condition',title=node['title'],matched=result,reason='UND/ODER-Bedingung trifft zu.' if result else 'Die Bedingung trifft nicht zu; folgende Aktionen werden übersprungen.'))
            elif node['kind'] not in ('approval','notify','save_note','save_file','create_task','project_note'):
                deferred=True
        return dict(mode='explain',qualified=False,writes=False,entry_revision=item['revision'],matched=None if match and deferred else match,requires_full_test=deferred,trace=trace)
