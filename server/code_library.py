"""Private reusable definitions; execution stays in the existing task engine."""
from typing import Literal
import json
from uuid import UUID,uuid4,uuid5
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from .code_library_contract import definition, export_template, import_template
from .context import ContextRef
from .jobs import TaskRequest, submit, get_task, public_task
from .project_collections import project
from .mobile_devices import lock

router = APIRouter(prefix='/api/code-library')


class Entry(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['app', 'tool', 'automation', 'code']
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(default='', max_length=2000)
    definition: dict[str, str] = Field(default_factory=dict, max_length=9)
    project_id: UUID | None = None

    @model_validator(mode='after')
    def checked(self):
        value = definition(self.kind, self.title, self.description, self.definition)
        self.title = value['title']; self.description = value['description']; self.definition=value['definition']
        if any(self.definition.get(key) for key in ('workflow_id',)):
            raise ValueError('Lokale Ordner und Abläufe werden in Lumen Desktop ausgewählt.')
        if self.definition.get('flow') and __import__('json').loads(self.definition['flow']).get('version') in (2,3) and self.definition.get('routine_id'):raise ValueError('Manuelle Bausteine haben keine verknüpfte Routine.')
        for key in ('routine_id', 'source_task'):
            if self.definition.get(key): UUID(self.definition[key])
        return self


class Adoption(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id: UUID
    revision: int=Field(ge=1)


class Edit(Entry):
    revision: int = Field(ge=1)
    favorite: bool = False
    archived: bool = False
    adopt: list[Adoption] = Field(default_factory=list,max_length=100)
    event_settings_version: Literal[1] | None = None


ROUTINE = """e.kind='automation' AND (coalesce(e.definition->>'editor','')='routine' OR
 (coalesce(nullif(e.definition->>'flow','')::jsonb->>'version','') NOT IN ('2','3') AND
 (nullif(e.definition->>'flow','') IS NOT NULL OR nullif(e.definition->>'routine_id','') IS NOT NULL)))"""

SELECT = f'''SELECT e.*,CASE WHEN {ROUTINE} THEN 'routine' ELSE NULL END AS editor,
 t.state AS task_state,r.enabled AS routine_enabled,
 coalesce((nullif(e.definition->>'flow','')::jsonb)->>'version','') IN ('2','3') AS manual_blocks,
 (SELECT b.state FROM code_block_runs b WHERE b.entry_id=e.id ORDER BY b.created DESC LIMIT 1) AS block_state,
 CASE WHEN (nullif(e.definition->>'flow','')::jsonb)->>'version'='3' THEN
   CASE WHEN ((e.definition->>'flow')::jsonb->'nodes'->0->>'config')::jsonb ? 'trigger'
   THEN bt.enabled ELSE NULL END ELSE NULL END AS block_trigger_enabled,
 (coalesce(e.definition->>'runtime'='native',false) OR
  (e.kind='code' AND EXISTS(SELECT 1 FROM code_native_projects np WHERE np.entry_id=e.id)) OR
  (length(coalesce(e.definition->>'prompt',''))+length(coalesce(e.definition->>'flow','')))>0) AS has_content
 FROM code_library e LEFT JOIN tasks t ON t.id=e.last_task
 LEFT JOIN routines r ON r.id::text=e.definition->>'routine_id' AND r.user_id=e.owner_id
 LEFT JOIN code_block_triggers bt ON bt.entry_id=e.id'''


def public(row, detail=True):
    item = {key: value for key, value in row.items() if key != 'owner_id'}
    if not detail: item['definition'] = {}
    return item


def lock_routines(db, identities):
    # The scheduler takes Routine then Entry; every Code writer uses that order.
    if identities:db.execute('SELECT id FROM routines WHERE id::text=ANY(%s) AND user_id=lumen_uid() AND project_item_id IS NULL AND NOT watch_project ORDER BY id FOR UPDATE',(sorted(identities),)).fetchall()


def locked_entries(db, identities, bound,skip_locked=False):
    rows=db.execute('SELECT * FROM code_library WHERE id=ANY(%s) ORDER BY id FOR UPDATE'+(' SKIP LOCKED' if skip_locked else ''),(list(identities),)).fetchall()
    if any(r['definition'].get('routine_id') and r['definition']['routine_id'] not in bound for r in rows):
        raise HTTPException(409,'Routine inzwischen geändert. Bitte neu laden.')
    return rows


def lock_entries(db, identities, routine_ids=()):
    snapshots=db.execute('SELECT * FROM code_library WHERE id=ANY(%s) ORDER BY id',(list(identities),)).fetchall()
    bound=set(routine_ids)|{r['definition']['routine_id'] for r in snapshots if r['definition'].get('routine_id')}
    lock_routines(db,bound)
    return locked_entries(db,identities,bound)


def record(db, identity, lock=False, routine_ids=()):
    if lock:
        rows=lock_entries(db,[identity],routine_ids);row=rows[0] if rows else None
    else:
        row = db.execute(SELECT + ' WHERE e.id=%s', (identity,)).fetchone()
    if not row: raise HTTPException(404, 'Sammlungseintrag nicht gefunden.')
    return row


def bindings(db, body, user, old=None):
    if body.project_id and (old is None or body.project_id != old['project_id']):
        project(db, body.project_id)
    if body.definition.get('routine_id') and (old is None or body.definition.get('routine_id') != old['definition'].get('routine_id')):
        routine(db, body.definition['routine_id'], user)
    if body.definition.get('source_task') and (old is None or body.definition.get('source_task') != old['definition'].get('source_task')):
        get_task(UUID(body.definition['source_task']), user)


def routine(db, identity, user):
    row = db.execute('SELECT * FROM routines WHERE id=%s AND user_id=%s AND project_item_id IS NULL AND NOT watch_project FOR UPDATE', (identity, user['id'])).fetchone()
    if not row: raise HTTPException(404, 'Die eigene Routine ist nicht mehr verfügbar.')
    return row


def check_archive(db, item, proposed, user):
    bound=sorted({d.get('routine_id') for d in (item['definition'],proposed) if d.get('routine_id')})
    active=db.execute("""WITH RECURSIVE referenced(id) AS (SELECT id FROM tasks WHERE
        (id=%s OR (actor_id=%s AND (idempotency_key LIKE ANY(%s) OR EXISTS(
         SELECT 1 FROM code_block_runs b WHERE b.entry_id=%s AND tasks.idempotency_key LIKE 'block:'||b.id||':%%'))) OR routine_id::text=ANY(%s) OR
         id::text IN (SELECT s->>'task_id' FROM code_block_runs b,
             LATERAL jsonb_array_elements(b.value->'steps') s WHERE b.entry_id=%s))
        UNION SELECT t.id FROM tasks t JOIN referenced r ON t.rerun_of=r.id)
        SELECT 1 FROM tasks t JOIN referenced r ON r.id=t.id
        WHERE t.state IN ('queued','running','waiting_approval','waiting_device','device_running','pause_requested') LIMIT 1""",
        (item['last_task'],user['id'],[prefix+':'+str(item['id'])+':%' for prefix in ('code','code-native','tool-test','block-proposal')],item['id'],bound,item['id'])).fetchone()
    active=active or db.execute("SELECT 1 FROM code_block_runs WHERE entry_id=%s AND state IN ('running','waiting_approval') LIMIT 1",(item['id'],)).fetchone()
    if active:raise HTTPException(409,'Bitte den laufenden Vorgang zuerst beenden. Der Eintrag bleibt in der Sammlung.')


TASK_LINEAGE='''WITH RECURSIVE lineage AS (SELECT id,rerun_of,routine_id,idempotency_key,actor_id FROM tasks WHERE id=%s
    UNION SELECT t.id,t.rerun_of,t.routine_id,t.idempotency_key,t.actor_id FROM tasks t JOIN lineage l ON t.id=l.rerun_of)'''


def task_entries(db, identity):
    return db.execute(TASK_LINEAGE+"""
        SELECT e.id,e.definition
        FROM code_library e WHERE EXISTS (SELECT 1 FROM lineage l WHERE
          l.id=e.last_task OR l.routine_id::text=e.definition->>'routine_id' OR
          (l.actor_id=e.owner_id AND l.idempotency_key LIKE ANY(ARRAY['code:'||e.id||':%%','code-native:'||e.id||':%%','tool-test:'||e.id||':%%','block-proposal:'||e.id||':%%'])) OR
          (l.actor_id=e.owner_id AND EXISTS(SELECT 1 FROM code_block_runs b WHERE b.entry_id=e.id AND l.idempotency_key LIKE 'block:'||b.id||':%%')) OR
          l.id::text IN (SELECT s->>'task_id' FROM code_block_runs b,LATERAL jsonb_array_elements(b.value->'steps') s WHERE b.entry_id=e.id))""",(identity,)).fetchall()


def check_task_entry(db, identity):
    rows=task_entries(db,identity)
    bound={r['definition']['routine_id'] for r in rows if r['definition'].get('routine_id')}
    bound.update(r['routine_id'] for r in db.execute(TASK_LINEAGE+' SELECT DISTINCT routine_id::text FROM lineage WHERE routine_id IS NOT NULL',(identity,)).fetchall())
    lock_routines(db,bound)
    # A standalone routine may have gained its first Code binding while we waited.
    rows=task_entries(db,identity)
    if any(r['archived'] for r in locked_entries(db,[r['id'] for r in rows],bound)):
        raise HTTPException(409,'Der Code-Eintrag liegt im Papierkorb. Zuerst wiederherstellen.')


@router.get('')
def listing(query: str = Query(default='', max_length=200), kind: str = '', project_id: str | None = None,
            favorite: bool = False, archived: bool = False, attention: bool = False,
            sort: Literal['recent', 'name', 'kind'] = 'recent', offset: int = Query(default=0, ge=0),
            editor: Literal['', 'routine', 'automation'] = '', trigger: str = '',
            user=Depends(current_user)):
    if kind and kind not in ('app', 'tool', 'automation', 'code'): raise HTTPException(422, 'Unbekannte Eintragsart.')
    conditions = ['e.archived=%s']; args = [archived]
    if kind: conditions.append('e.kind=%s'); args.append(kind)
    if trigger:
        if len(trigger)>150:raise HTTPException(422,'Zu viele Auslöserfilter.')
        chosen=trigger.split(',')
        if len(set(chosen))!=len(chosen) or any(k not in ('message','calendar','note','file','folder','project','clock','service') for k in chosen):raise HTTPException(422,'Unbekannter Auslöser.')
        conditions.append("e.kind='automation' AND CASE WHEN (nullif(e.definition->>'flow','')::jsonb)->>'version'='3' THEN (((e.definition->>'flow')::jsonb->'nodes'->0->>'config')::jsonb)->'trigger'->>'kind'=ANY(%s) ELSE false END"); args.append(chosen)
    if editor:
        if kind not in ('', 'automation'):raise HTTPException(422, 'Dieser Editor gehört zu Abläufen.')
        conditions.append('('+ROUTINE+')' if editor=='routine' else "(e.kind='automation' AND NOT ("+ROUTINE+'))')
    if project_id == '': conditions.append('e.project_id IS NULL')
    elif project_id is not None:
        try: identity = UUID(project_id)
        except ValueError: raise HTTPException(422, 'Ungültige Projektzuordnung.')
        conditions.append('e.project_id=%s'); args.append(identity)
    if favorite: conditions.append('e.favorite')
    if attention: conditions.append("(t.state IN ('failed','waiting_approval','interrupted','waiting_device'))")
    # Substring search, not user-supplied SQL wildcard patterns.
    if query.strip(): conditions.append("position(lower(%s) in lower(e.title||' '||e.description))>0"); args.append(query.strip())
    order = {'recent': 'e.last_used DESC NULLS LAST,e.updated DESC,e.id', 'name': 'lower(e.title),e.id', 'kind': 'e.kind,lower(e.title),e.id'}[sort]
    with connection(user['id']) as db:
        summary = SELECT.replace('e.*', "e.id,e.kind,e.title,e.description,e.project_id,e.favorite,e.archived,e.revision,e.created,e.updated,e.last_used,e.last_task,'{}'::jsonb AS definition")
        rows = db.execute(summary+' WHERE '+' AND '.join(conditions)+' ORDER BY '+order+' LIMIT 101 OFFSET %s', [*args, offset]).fetchall()
    return {'items': [public(row, False) for row in rows[:100]], 'next': offset+100 if len(rows)>100 else None}


@router.post('')
def create(body: Entry, user=Depends(current_user), operation_id: UUID | None = None):
    with connection(user['id']) as db:
        lock(db,user,'code')
        if operation_id is not None:bindings(db,body,user)
        row=insert_entry(db,body,user,uuid5(user['id'],'code-create:'+str(operation_id)) if operation_id is not None else None)
        result=public(row)
        lock(db,user,'code')
        return result


def insert_entry(db,body,user,identity=None,*,allow_app=False):
    if identity is not None:
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('code-draft:'+str(identity),))
        old=db.execute('SELECT * FROM code_library WHERE id=%s',(identity,)).fetchone()
        if old:
            for key,value in body.model_dump().items():
                before=old[key]
                if key=='definition':
                    before,value=dict(before),dict(value)
                    for definition in (before,value):
                        if definition.get('flow'):
                            try:definition['flow']=json.loads(definition['flow'])
                            except (TypeError,ValueError):raise HTTPException(409,'Die gespeicherte Ablaufdefinition ist nicht lesbar.') from None
                if before!=value:raise HTTPException(409,'Entwurf-ID wurde bereits anders verwendet.')
            return old
    if body.kind=='app' and not allow_app:
        raise HTTPException(422,'Apps werden aus einer geprüften vollständigen Code-Projektfassung gespeichert.')
    bindings(db,body,user)
    if body.definition.get('flow') and __import__('json').loads(body.definition['flow']).get('version') not in (2,3):
        from .code_flow_execution import configure
        body.definition['routine_id']=str(configure(db,body,user))
    row=db.execute('INSERT INTO code_library(id,owner_id,kind,title,description,definition,project_id) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *',(identity or uuid4(),user['id'],body.kind,body.title,body.description,Jsonb(body.definition),body.project_id)).fetchone()
    if body.definition.get('flow') and __import__('json').loads(body.definition['flow']).get('version')==3:
        from .code_block_triggers import configure
        configure(db,row)
    return row


@router.post('/import')
def import_entry(body: dict, user=Depends(current_user)):
    try: item = import_template(body)
    except ValueError as error: raise HTTPException(422, str(error))
    entry=Entry(**item)
    return create(entry, user)


@router.post('/from-task/{identity}')
def from_task(identity: UUID, user=Depends(current_user)):
    task = get_task(identity, user)
    return create(Entry(kind='tool', title=task['title'][:160], definition={'prompt': task['prompt'], 'source_task': str(identity)}), user)


@router.get('/capabilities')
def capabilities(user=Depends(current_user)):
    from .code_blocks import capabilities as catalog
    return catalog()


@router.get('/content/catalog')
def content_catalog(kind: Literal['projects','tasks','inbox_tasks','conversations','sources'], project_id: UUID | None = None,
                    offset: int = Query(0,ge=0,le=5000), user=Depends(current_user)):
    from .code_app_access import request
    from .code_content import catalog
    with connection(user['id']) as db, request(db,user) as principal:
        lock(db,principal,'code')
        return catalog(db,principal,kind,project_id,offset)


class ContentPreview(BaseModel):
    model_config=ConfigDict(extra='forbid')
    blocks: list[dict] = Field(min_length=1,max_length=6)
    entry_id: UUID | None = None
    revision: int | None = Field(default=None,ge=1)
    timezone: str = Field(default='Europe/Zurich',min_length=1,max_length=80)

    @model_validator(mode='after')
    def checked(self):
        from .code_content import validate
        from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
        validate(self.blocks)
        try:ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError,ValueError):raise ValueError('Ungültige Zeitzone.') from None
        return self


@router.post('/content/preview')
def content_preview(body: ContentPreview,user=Depends(current_user)):
    from .code_app_access import request
    from .code_content import baseline,resolve
    with connection(user['id']) as db, request(db,user) as principal:
        lock(db,principal,'code');since=None
        if body.entry_id:
            row=record(db,body.entry_id)
            if row['revision']!=body.revision:raise HTTPException(409,'Ablauf inzwischen geändert. Bitte neu laden.')
            since=baseline(db,row['id'],row['revision'])
        value=resolve(db,body.blocks,principal,since=since,metadata_only=True,zone=body.timezone)
        return dict(groups=value['groups'],projects=value['projects'],since=value['since'],until=value['until'],writes=False)


@router.get('/{identity}')
def details(identity: UUID, user=Depends(current_user)):
    with connection(user['id']) as db: return public(record(db, identity))


@router.put('/{identity}')
def edit(identity: UUID, body: Edit, user=Depends(current_user)):
    with connection(user['id']) as db:
        lock(db,user,'code')
        entries=lock_entries(db,[identity,*[a.id for a in body.adopt]],[body.definition['routine_id']] if body.definition.get('routine_id') else [])
        old=next((row for row in entries if row['id']==identity),None)
        if old is None:raise HTTPException(404,'Sammlungseintrag nicht gefunden.')
        if old['revision'] != body.revision: raise HTTPException(409, 'Eintrag inzwischen geändert. Bitte neu laden.')
        if old['kind'] != body.kind: raise HTTPException(422, 'Die Eintragsart bleibt erhalten.')
        if old['kind']=='app' and old['definition']!=body.definition:
            raise HTTPException(422,'Die ausführbare App-Fassung wird aus ihrem geprüften Code-Projekt veröffentlicht.')
        if old['kind']=='automation' and old['definition'].get('flow') and body.definition.get('flow'):
            from .code_event_sources import guard_legacy_edit
            guard_legacy_edit(old['definition']['flow'],body.definition['flow'],body.event_settings_version)
        if (body.archived and not old['archived']) or old['definition'].get('routine_id')!=body.definition.get('routine_id'):check_archive(db,old,body.definition,user)
        if old['definition'].get('flow') and (not body.definition.get('flow') or old['definition'].get('routine_id')!=body.definition.get('routine_id')):
            raise HTTPException(422,'Die verknüpfte Routine eines Ablaufs bleibt erhalten.')
        if old['definition'].get('flow') and body.definition.get('flow') and __import__('json').loads(old['definition']['flow']).get('version')!=__import__('json').loads(body.definition['flow']).get('version'):raise HTTPException(409,'Routinen und manuelle Bausteine bleiben getrennte Abläufe.')
        bindings(db, body, user, old)
        if body.adopt:
            if body.kind!='tool' or body.archived:raise HTTPException(422,'Nur verfügbare Werkzeuge können übernommen werden.')
            from .code_flow import parse,encode
            from .code_flow_execution import configure
            if len({a.id for a in body.adopt})!=len(body.adopt):raise HTTPException(422,'Routine doppelt ausgewählt.')
            for adoption in sorted(body.adopt,key=lambda a:str(a.id)):
                identity_to_adopt=adoption.id
                target=record(db,identity_to_adopt,True)
                if target['revision']!=adoption.revision:raise HTTPException(409,'Routine inzwischen geändert. Bitte neu laden.')
                if target['kind']!='automation' or target['archived']:raise HTTPException(409,'Routine nicht verfügbar.')
                plan=parse(target['definition'].get('flow',''))
                steps=[s for s in plan.get('steps',[]) if s.get('tool_id')==str(identity)]
                if not steps:raise HTTPException(409,'Die Routine verwendet diese Werkzeugfassung nicht.')
                for step in steps:step.update(title=body.title,prompt=body.definition.get('prompt',''),tool_revision=body.revision+1)
                value={**target['definition'],'flow':encode(plan)}
                adopted=Entry(kind='automation',title=target['title'],description=target['description'],definition=value,project_id=target['project_id'])
                configure(db,adopted,user,value.get('routine_id'))
                db.execute('UPDATE code_library SET definition=%s,revision=revision+1,updated=now() WHERE id=%s',(Jsonb(value),identity_to_adopt))
        if body.definition.get('flow') and __import__('json').loads(body.definition['flow']).get('version') not in (2,3) and (body.definition.get('flow')!=old['definition'].get('flow') or body.title!=old['title']):
            from .code_flow_execution import configure
            body.definition['routine_id']=str(configure(db,body,user,old['definition'].get('routine_id')))
        if body.archived or old['archived']:
            for bound in {old['definition'].get('routine_id'), body.definition.get('routine_id')} - {None, ''}:
                db.execute('UPDATE routines SET enabled=false,revision=revision+1 WHERE id=%s AND user_id=%s AND project_item_id IS NULL AND NOT watch_project AND enabled', (UUID(bound), user['id']))
        db.execute('''UPDATE code_library SET title=%s,description=%s,definition=%s,project_id=%s,favorite=%s,archived=%s,revision=revision+1,updated=now() WHERE id=%s''',
                   (body.title, body.description, Jsonb(body.definition), body.project_id, body.favorite, body.archived, identity))
        if body.definition.get('flow') and __import__('json').loads(body.definition['flow']).get('version')==3:
            from .code_block_triggers import configure
            configure(db,record(db,identity))
        result=public(record(db, identity))
        lock(db,user,'code')
        return result


@router.get('/{identity}/template')
def template(identity: UUID, user=Depends(current_user)):
    with connection(user['id']) as db:
        try:return export_template(record(db,identity))
        except ValueError as error:raise HTTPException(422,str(error)) from None


class Run(BaseModel):
    parent_id: UUID | None = None
    revision: int | None = Field(default=None,ge=1)
    model_config = ConfigDict(extra='forbid')
    input: str = Field(default='', max_length=20000)
    target: str = Field(default='server', max_length=80)
    service_ids: list[UUID] = Field(default_factory=list, max_length=5)
    context_ids: list[UUID] = Field(default_factory=list, max_length=20)
    attachments: list[ContextRef] = Field(default_factory=list, max_length=20)
    idempotency_key: str = Field(min_length=1, max_length=80)


@router.post('/{identity}/runs')
def run(identity: UUID, body: Run, user=Depends(current_user)):
    from .code_app_access import request as app_request
    with connection(user['id']) as db, app_request(db,user) as user:
        return run_entry(db, identity, body, user)


def run_entry(db, identity, body, user):
    from .code_app_access import REVISION, source_access, bind_tool
    item = record(db, identity, True)
    if item['archived']: raise HTTPException(409, 'Archivierte Einträge können nicht ausgeführt werden.')
    if item['kind'] in ('code','app'):raise HTTPException(422,'Code-Projekte und Apps verwenden die native Projektlaufzeit.')
    if REVISION in user:
        if item['kind']!='tool':
            raise HTTPException(403,'Diese Code-Ausführung ist noch nicht für die Desktop-App freigegeben.')
        if body.target!='server' or body.parent_id or body.service_ids:
            raise HTTPException(403,'Werkzeuge verwenden hier Serveraufträge und einzeln freigegebene Lumen-Fähigkeiten.')
        if body.revision!=item['revision']:
            raise HTTPException(409,'Das gespeicherte Werkzeug wurde inzwischen geändert. Bitte neu laden.')
        source_access(db,user,body.context_ids,[ref.model_dump(mode='json') for ref in body.attachments])
    if item['project_id']: project(db, item['project_id'])
    if body.parent_id:raise HTTPException(422,'Werkzeuge und Automationen beginnen einen eigenen Auftrag.')
    prompt = item['definition'].get('prompt', '')
    kind = 'assistant'; services = body.service_ids; sources = body.context_ids
    if item['kind'] == 'automation':
        if item['definition'].get('flow') and __import__('json').loads(item['definition']['flow']).get('version') in (2,3):raise HTTPException(422,'Bausteine im Ablaufeditor starten.')
        r = routine(db, item['definition'].get('routine_id'), user)
        prompt = r['prompt'] or r['name']; kind = r['kind']
        if body.service_ids or body.context_ids or body.attachments or body.target != 'server':
            raise HTTPException(422, 'Quellen einer Automation werden in ihrer Routine verwaltet.')
        services = [UUID(ref['id']) for ref in r['service_refs']]; sources = [UUID(value) for value in r['source_ids']]
    if not prompt.strip(): raise HTTPException(422, 'Bitte zuerst einen Auftrag hinterlegen.')
    if body.input.strip(): prompt += '\n\nEingabe für diesen Durchlauf:\n' + body.input
    if len(prompt)>20000: raise HTTPException(422, 'Auftrag und Eingabe dürfen zusammen höchstens 20.000 Zeichen enthalten.')
    task = submit(TaskRequest(prompt=prompt, kind=kind, parent_id=body.parent_id,target=body.target, service_ids=services, context_ids=sources, attachments=body.attachments,
                              idempotency_key='code:'+str(identity)+':'+body.idempotency_key), user, transaction=db)
    if REVISION in user:
        task=bind_tool(db,task,user,item)
    if item['kind'] == 'automation' and task['routine_id'] is not None and (task['routine_id'] != r['id'] or task['routine_revision'] != r['revision']):
        raise HTTPException(409, 'Routine inzwischen geändert. Starte einen neuen Durchlauf.')
    if item['kind'] == 'automation' and task['routine_id'] is None:
        task = db.execute('UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true,tools_enabled=false WHERE id=%s RETURNING *', (r['id'], r['revision'], task['id'])).fetchone()
    db.execute('UPDATE code_library SET last_used=now(),last_task=%s WHERE id=%s', (task['id'], identity))
    return public_task(task)


@router.get('/{identity}/versions')
def versions(identity: UUID, offset: int = Query(0,ge=0), user=Depends(current_user)):
    with connection(user['id']) as db:
        lock(db,user,'code');record(db,identity)
        rows=db.execute('''SELECT revision,value->>'title' AS title,saved_at,recorded_at
            FROM code_library_versions WHERE entry_id=%s ORDER BY revision DESC LIMIT 101 OFFSET %s''',(identity,offset)).fetchall()
        lock(db,user,'code')
        return dict(items=rows[:100],next=offset+100 if len(rows)>100 else None)


@router.get('/{identity}/versions/{version}')
def version(identity: UUID, version: int, user=Depends(current_user)):
    with connection(user['id']) as db:
        lock(db,user,'code');record(db,identity)
        row=db.execute('SELECT * FROM code_library_versions WHERE entry_id=%s AND revision=%s',(identity,version)).fetchone()
        if not row:raise HTTPException(404,'Diese gespeicherte Fassung ist nicht vorhanden.')
        lock(db,user,'code')
        return dict(**row['value'],id=str(identity),revision=version,saved_at=row['saved_at'],recorded_at=row['recorded_at'])
