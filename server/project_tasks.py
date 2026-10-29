"""User to-dos reuse manual project items; Code remains the execution authority."""
from contextlib import contextmanager, nullcontext
import json
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from uuid import UUID, uuid5
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .auth import current_user
from .db import connection
from . import projects, project_collections as collections, code_library
from .mobile_devices import lock
from .code_block_runs import Advance as CodeAdvance

router=APIRouter(prefix='/api/project-collections/{project_id}/tasks')


class Create(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id:UUID
    title:str=Field(min_length=1,max_length=160,pattern=r'^[^\x00]*$')


class Edit(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1)
    title:str=Field(min_length=1,max_length=160)
    notes:str=Field(default='',max_length=12000)
    done:bool=False
    due:date|None=None
    code_entry_id:UUID|None=None
    code_revision:int|None=Field(default=None,ge=1)

    @model_validator(mode='after')
    def valid(self):
        self.title=self.title.strip()
        if not self.title or '\0' in self.title+self.notes or (self.code_entry_id is None)!=(self.code_revision is None):
            raise ValueError('Bitte gültigen Aufgabentext und eine vollständige Code-Verknüpfung angeben.')
        return self


class Reminder(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1)
    reminder_revision:int=Field(default=0,ge=0)
    due:datetime|None=None
    phone:bool=False

    @model_validator(mode='after')
    def future(self):
        now=datetime.now(timezone.utc)
        if self.due and (not self.due.tzinfo or not now<self.due<=now+timedelta(days=366)):
            raise ValueError('Bitte einen zukünftigen Zeitpunkt mit Zeitzone innerhalb eines Jahres wählen.')
        return self


class Start(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1)
    request_id:UUID


@contextmanager
def access(user,project_id,write=False,*,transaction=None):
    with nullcontext(transaction) if transaction is not None else connection(user['id']) as db:
        lock(db,user,'projects')
        if user.get('desktop_app'):
            from .desktop_app_session import lock as app_lock
            app_lock(db,user,'projects')
        project=collections.project(db,project_id,write=write)
        if project['archived'] and write:raise HTTPException(409,'Projekt zuerst wiederherstellen.')
        if write:db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('project:'+str(project_id),))
        yield db,project
        lock(db,user,'projects')


def item(db,project_id,identity,revision=None,writing=False):
    row=db.execute("SELECT * FROM project_items WHERE project_id=%s AND id=%s AND kind='manual'"+(' FOR UPDATE' if writing else ''),(project_id,identity)).fetchone()
    if not row:raise HTTPException(404,'Projektaufgabe nicht gefunden.')
    if revision is not None:projects.revision(row,revision)
    return row


def code_actor(db,user):
    if user.get('desktop_app') or user.get('device_kind')=='mobile':
        from .code_app_access import device
        if user.get('device_kind')=='mobile':
            lock(db,user,'code');lock(db,user,'tasks')
        return device(db,user)
    if user.get('device_id'):
        from .devices import require
        require(user,'code')
    lock(db,user,'code')
    return user


def code_visible(db,user):
    try:
        with db.transaction():code_actor(db,user)
        return True
    except HTTPException:return False


def action_entry(db,row,user,locking=False):
    if not row['code_entry_id']:raise HTTPException(409,'Bitte zuerst eine Code-Aktion verknüpfen.')
    actor=code_actor(db,user)
    entry=code_library.record(db,row['code_entry_id'],locking)
    if entry['archived'] or entry['kind'] not in ('tool','automation') or entry['revision']!=row['code_revision']:
        raise HTTPException(409,'Die Code-Aktion wurde geändert. Bitte die Verknüpfung prüfen.')
    return entry,actor


def action_input(entry,text):
    flow=entry['definition'].get('flow') if entry['kind']=='automation' else None
    # Typed flows resolve their reviewed, saved start sources. Only legacy flows
    # and tools accept an ad-hoc project-task input.
    return '' if flow and json.loads(flow).get('version')==3 else text


def origins(db,project_id,user):
    try:
        collections.grant(user,'conversation')
    except HTTPException:
        return {}
    return {r['item_id']:dict(id=r['id'],available=r['id'] is not None) for r in db.execute('''
        SELECT e.payload->>'item_id' AS item_id,t.id FROM events e LEFT JOIN tasks t
        ON t.id=(e.payload->>'source_task')::uuid AND t.context_revision=(e.payload->>'source_revision')::int
        AND t.state='completed' AND NOT t.dismissed
        WHERE e.project_id=%s AND e.kind='project.suggestion-task' ORDER BY e.id''',(project_id,)).fetchall()}


def public(db,row,user,can_code=None,entries=None,reminders=None,histories=None,source_origins=None):
    value={k:row[k] for k in ('id','project_id','title','notes','done','due','archived','revision','created','updated','code_entry_id','code_revision')}
    value.update(action=None,last_action=None,reminder=None,reminder_revision=0)
    value['origin']=(source_origins if source_origins is not None else origins(db,row['project_id'],user)).get(str(row['id']))
    if row['code_entry_id']:
        entry=None
        allowed=can_code if can_code is not None else code_visible(db,user)
        if allowed:
            entry=entries.get(row['code_entry_id']) if entries is not None else db.execute('SELECT id,title,kind,revision,archived FROM code_library WHERE id=%s',(row['code_entry_id'],)).fetchone()
        value['action']={**entry,'available':not entry['archived'] and entry['revision']==row['code_revision']} if entry else {'available':False}
    last=histories.get(row['id']) if histories is not None else db.execute('SELECT kind,run_id AS id,entry_id FROM project_task_actions WHERE item_id=%s AND user_id=%s',(row['id'],user['id'])).fetchone()
    if last and last['entry_id']==row['code_entry_id']:value['last_action']={k:v for k,v in last.items() if k!='item_id'}
    reminder=reminders.get(row['id']) if reminders is not None else db.execute('''SELECT r.due,r.phone,n.resolved,n.archived,n.snoozed_until,n.state_revision FROM project_task_reminders r
        JOIN notifications n ON n.id=r.notification_id WHERE r.item_id=%s AND r.user_id=%s''',(row['id'],user['id'])).fetchone()
    if reminder:value['reminder_revision']=reminder['state_revision']
    if reminder and not reminder['resolved'] and not reminder['archived']:
        value['reminder']={'due':reminder['snoozed_until'] or reminder['due'],'phone':reminder['phone'],'revision':reminder['state_revision']}
    return value


@router.get('')
def listing(project_id:UUID,trashed:bool=False,user=Depends(current_user)):
    with access(user,project_id) as (db,_):
        rows=db.execute("SELECT * FROM project_items WHERE project_id=%s AND kind='manual' AND archived=%s ORDER BY created,id LIMIT 1000",(project_id,trashed)).fetchall()
        can_code=code_visible(db,user) if any(r['code_entry_id'] for r in rows) else False
        ids=[r['code_entry_id'] for r in rows if r['code_entry_id']]
        entries={r['id']:r for r in db.execute('SELECT id,title,kind,revision,archived FROM code_library WHERE id=ANY(%s)',(ids,)).fetchall()} if can_code and ids else {}
        reminders={r['item_id']:r for r in db.execute('''SELECT r.item_id,r.due,r.phone,n.resolved,n.archived,n.snoozed_until,n.state_revision
            FROM project_task_reminders r JOIN notifications n ON n.id=r.notification_id WHERE r.project_id=%s AND r.user_id=%s''',(project_id,user['id'])).fetchall()}
        histories={r['item_id']:r for r in db.execute('SELECT item_id,kind,run_id AS id,entry_id FROM project_task_actions WHERE project_id=%s AND user_id=%s',(project_id,user['id'])).fetchall()}
        source_origins=origins(db,project_id,user)
        return {'items':[public(db,row,user,can_code,entries,reminders,histories,source_origins) for row in rows]}


@router.post('')
def create(project_id:UUID,body:Create,user=Depends(current_user)):
    projects.create_item(project_id,projects.CreateItem(id=body.id,parent_id=project_id,kind='manual',title=body.title),user)
    return read(project_id,body.id,user)


@router.get('/actions')
def actions(project_id:UUID,offset:int=Query(0,ge=0,le=5000),user=Depends(current_user)):
    if not 0<=offset<=5000:raise HTTPException(422,'Ungültiger Seitenversatz.')
    with access(user,project_id) as (db,_):
        code_actor(db,user)
        rows=db.execute("SELECT id,title,kind,description,revision FROM code_library WHERE kind IN ('tool','automation') AND NOT archived ORDER BY lower(title),id LIMIT 101 OFFSET %s",(offset,)).fetchall()
        return {'items':rows[:100],'next':offset+100 if len(rows)>100 else None}


@router.get('/{identity}')
def read(project_id:UUID,identity:UUID,user=Depends(current_user)):
    with access(user,project_id) as (db,_):return public(db,item(db,project_id,identity),user)


@router.put('/{identity}')
def edit(project_id:UUID,identity:UUID,body:Edit,user=Depends(current_user)):
    with access(user,project_id,True) as (db,_):
        row=item(db,project_id,identity,body.revision,True)
        if row['archived']:raise HTTPException(409,'Aufgabe zuerst wiederherstellen.')
        if body.code_entry_id and (row['code_entry_id'],row['code_revision'])!=(body.code_entry_id,body.code_revision):
            action_entry(db,{**row,'code_entry_id':body.code_entry_id,'code_revision':body.code_revision},user)
        row=db.execute('''UPDATE project_items SET title=%s,notes=%s,done=%s,due=%s,code_entry_id=%s,code_revision=%s,
            revision=revision+1,updated=now() WHERE id=%s RETURNING *''',
            (body.title,body.notes,body.done,body.due,body.code_entry_id,body.code_revision,identity)).fetchone()
        collections.changed(db,project_id,{'id':str(identity)})
        return public(db,row,user)


def patch_task(project_id,identity,revision,changes,user):
    allowed={'title','notes','done','due','code_entry_id','code_revision'}
    if not changes or not set(changes)<=allowed:raise HTTPException(422,'Unbekannte Aufgabenänderung.')
    current=read(project_id,identity,user)
    fields={key:current[key] for key in allowed}
    return edit(project_id,identity,Edit(revision=revision,**{**fields,**changes}),user)


@router.patch('/{identity}/archive')
def archive(project_id:UUID,identity:UUID,body:projects.ArchiveItem,user=Depends(current_user)):
    with access(user,project_id) as (db,_):item(db,project_id,identity)
    projects.archive_item(project_id,identity,body,user)
    return read(project_id,identity,user)


@router.put('/{identity}/reminder')
def remind(project_id:UUID,identity:UUID,body:Reminder,user=Depends(current_user)):
    with access(user,project_id) as (db,project):
        return set_reminder(db, project_id, identity, body, user, project)


def set_reminder(db, project_id, identity, body, user, project):
    from .notifications import publish
    from .notification_delivery import settings,schedule
    from .content import personal_owner
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('project:'+str(project_id),))
    row=item(db,project_id,identity,body.revision)
    if row['done'] or row['archived'] or project['archived']:raise HTTPException(409,'Nur offene Aufgaben können erinnern.')
    # Delivery settings precede notification locks everywhere, including cancellation.
    prefs=settings(db,user)
    old=db.execute('''SELECT r.*,n.state_revision FROM project_task_reminders r JOIN notifications n ON n.id=r.notification_id
        WHERE r.item_id=%s AND r.user_id=%s FOR UPDATE OF r,n''',(identity,user['id'])).fetchone()
    if body.reminder_revision!=(old['state_revision'] if old else 0):raise HTTPException(409,'Erinnerung inzwischen geändert. Bitte neu laden.')
    if body.due is None:
        if old:
            db.execute('UPDATE notifications SET resolved=true,push_pending=false,updated=clock_timestamp() WHERE id=%s',(old['notification_id'],))
            db.execute('DELETE FROM project_task_reminders WHERE item_id=%s AND user_id=%s',(identity,user['id']))
    else:
        reference={'kind':'project','id':str(project_id),'item_id':str(identity)}
        notice=publish(db,user['id'],personal_owner(user),row['title'],project['title'],kind='reminder',
            key='project-task:'+str(identity),origin=reference,visible_after=body.due,delivery=prefs)
        db.execute('''UPDATE notifications SET visible_after=%s,resolved=false,archived=false,read=false,
            snoozed_until=NULL,state_revision=state_revision+1,updated=clock_timestamp() WHERE id=%s''',(body.due,notice))
        db.execute('''INSERT INTO project_task_reminders(item_id,project_id,user_id,due,phone,notification_id)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(item_id,user_id) DO UPDATE SET due=excluded.due,phone=excluded.phone,notification_id=excluded.notification_id''',
            (identity,project_id,user['id'],body.due,body.phone,notice))
        schedule(db,user['id'],notice,'reminder',body.due,prefs.model_copy(update={'modes':{**prefs.modes,'reminder':'immediate' if body.phone else 'inbox'}}))
    return public(db,row,user)

@router.post('/{identity}/action')
def start(project_id:UUID,identity:UUID,body:Start,user=Depends(current_user)):
    from .code_block_runs import Start as FlowStart,start_entry
    with access(user,project_id) as (db,_):
        snapshot=item(db,project_id,identity)
        entry,actor=action_entry(db,snapshot,user,True)
        # Code locks precede project/source locks, as in the existing Code scheduler.
        db.execute('SELECT id FROM project_collections WHERE id=%s FOR SHARE',(project_id,))
        project=collections.project(db,project_id)
        if project['archived'] or project['role']=='reader':raise HTTPException(403,'Dieses Projekt darf keine Aktion starten.')
        row=item(db,project_id,identity,body.revision,True)
        if row['archived'] or (row['code_entry_id'],row['code_revision'])!=(entry['id'],entry['revision']):raise HTTPException(409,'Aufgabe oder Verknüpfung inzwischen geändert.')
        key='pt:'+str(identity)+':'+str(body.request_id)
        text=f"Projekt: {project['title']} ({project_id})\nAufgabe: {row['title']}\n\n{row['notes']}"
        if entry['kind']=='automation' and entry['definition'].get('flow'):
            run=start_entry(db,entry['id'],FlowStart(revision=entry['revision'],testing=False,input=action_input(entry,text),idempotency_key=key),actor)
            kind='flow'
        else:
            run=code_library.run_entry(db,entry['id'],code_library.Run(revision=entry['revision'],input=text,idempotency_key=str(uuid5(identity,str(body.request_id)))),actor)
            kind='task'
        db.execute('''INSERT INTO project_task_actions(item_id,project_id,user_id,entry_id,kind,run_id)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(item_id,user_id) DO UPDATE SET entry_id=excluded.entry_id,kind=excluded.kind,run_id=excluded.run_id''',
            (identity,project_id,user['id'],entry['id'],kind,run['id']))
        return {'kind':kind,'run':run}


@router.get('/{identity}/action')
def result(project_id:UUID,identity:UUID,user=Depends(current_user)):
    with access(user,project_id) as (db,_):
        row=item(db,project_id,identity)
        _,actor=action_entry(db,row,user)
        ref=db.execute('SELECT kind,run_id AS id,entry_id FROM project_task_actions WHERE item_id=%s AND user_id=%s',(identity,user['id'])).fetchone()
        if not ref or ref['entry_id']!=row['code_entry_id']:raise HTTPException(404,'Kein eigener Durchlauf zugeordnet.')
        if ref['kind']=='flow':
            from .code_block_runs import public_run
            run=db.execute('SELECT * FROM code_block_runs WHERE id=%s AND entry_id=%s',(ref['id'],row['code_entry_id'])).fetchone()
            if not run:raise HTTPException(404,'Durchlauf nicht gefunden.')
            run=public_run(db,run,actor)
        else:
            from .jobs import get_task
            # The saved Code proof is an execution principal, not a mobile cookie.
            reader=user if user.get('device_kind')=='mobile' else actor
            run=get_task(ref['id'],reader,transaction=db)
        return {'kind':ref['kind'],'run':run}


@router.get('/{identity}/action/preview')
def preview(project_id:UUID,identity:UUID,user=Depends(current_user)):
    with access(user,project_id) as (db,_):
        row=item(db,project_id,identity)
        entry,actor=action_entry(db,row,user)
        if entry['kind']=='automation' and entry['definition'].get('flow'):
            from .code_block_runs import preview as code_preview,PreviewPlan
            labels=code_preview(entry['id'],PreviewPlan(revision=entry['revision']),actor)['labels']
        else:labels=[entry['definition'].get('prompt') or entry['description'] or entry['title']]
        return {'title':entry['title'],'kind':entry['kind'],'labels':labels,'input':action_input(entry,row['title']+'\n\n'+row['notes'])}


@router.post('/{identity}/action/advance')
def advance(project_id:UUID,identity:UUID,body:CodeAdvance,user=Depends(current_user)):
    from .code_block_runs import Advance,advance_entry
    command=body
    with access(user,project_id) as (db,_):
        row=item(db,project_id,identity)
        entry,actor=action_entry(db,row,user,True)
        ref=db.execute('SELECT kind,run_id AS id,entry_id FROM project_task_actions WHERE item_id=%s AND user_id=%s',(identity,user['id'])).fetchone()
        if not ref or ref['kind']!='flow' or ref['entry_id']!=entry['id']:raise HTTPException(404,'Kein eigener Ablauf zugeordnet.')
        db.execute('SELECT id FROM project_collections WHERE id=%s FOR SHARE',(project_id,))
        project=collections.project(db,project_id)
        if command.action!='cancel' and (project['archived'] or project['role']=='reader' or row['archived']):raise HTTPException(403,'Diese Projektaufgabe darf keinen Ablauf fortsetzen.')
        return {'kind':'flow','run':advance_entry(db,entry['id'],ref['id'],command,actor,request_user=user)}
