"""Account-bound Code operations shared by paired MCP and conversation tools."""
import json
from uuid import UUID,uuid5
from fastapi import HTTPException
from .db import connection
from .code_library import Entry,Edit,record,public,insert_entry,edit,listing
from .code_blocks import parse


def principal(user):
    if user.get('device_id'):
        from .devices import require
        require(user,'tasks')
    return user


def entry(user,identity):
    with connection(user['id']) as db:item=record(db,identity)
    if item['archived'] or item['kind']!='automation':raise HTTPException(409,'Bitte eine verfügbare Automation auswählen.')
    return item


def typed_entry(user,identity):
    item=entry(user,identity)
    if json.loads(item['definition'].get('flow','{}')).get('version')!=3:raise HTTPException(422,'Diesen bestehenden Ablauf im Lumen-Editor verwenden. Neue Werkzeuge unterstützen Version drei.')
    return item


def list_entries(user,query='',offset=0):
    principal(user)
    from .code_blocks import capabilities
    return {**listing(query=query,kind='automation',project_id=None,favorite=False,archived=False,attention=False,sort='recent',offset=offset,user=user),'capabilities':capabilities()}


def read(user,identity):
    principal(user);item=entry(user,identity)
    from .rust_tools import code_request
    history=code_request(user,'GET','/api/code-library/'+str(identity)+'/block-runs')
    result={**public(item),'url':'/?app=code&entry='+str(identity),'runs':[dict(id=run['id'],revision=run['revision'],entry_revision=run['entry_revision'],state=run['state'],cursor=run['cursor'],testing=run['testing'],errors=[dict(node_id=node['id'],error=step['error'][:240]) for node,step in zip(run['value']['plan']['nodes'],run['value']['steps']) if step['state']=='failed']) for run in history]}
    if item['definition'].get('flow') and parse(item['definition']['flow']).get('version')==3:
        result['trigger']=code_request(user,'GET','/api/code-library/'+str(identity)+'/block-trigger')
    return result


def prepare(user,title,plan,request_id,identity=None,revision=None):
    principal(user)
    try:value=parse(plan)
    except ValueError:raise HTTPException(422,'Bitte einen gültigen neuen Bausteinplan verwenden.') from None
    if value.get('version')!=3:raise HTTPException(422,'Bitte einen gültigen neuen Bausteinplan verwenden.')
    if identity is None:
        body=Entry(kind='automation',title=title,definition={'flow':plan})
        identity=uuid5(UUID(str(user['id'])),'code-draft:'+str(request_id))
        with connection(user['id']) as db:return public(insert_entry(db,body,user,identity))
    old=typed_entry(user,identity)
    body={key:old[key] for key in ('kind','description','definition','project_id','favorite','archived')}
    result=edit(identity,Edit(**{**body,'title':title,'revision':revision,'definition':{**old['definition'],'flow':plan},'event_settings_version':1}),user)
    return {**result,'previous_revision':revision}


def preview(user,identity,revision):
    principal(user);typed_entry(user,identity)
    from .rust_tools import code_request
    return code_request(user,'POST','/api/code-library/'+str(identity)+'/block-preview',dict(revision=revision))


def start(user,identity,revision,request_id,testing=True):
    principal(user);typed_entry(user,identity)
    from .rust_tools import code_request
    return code_request(user,'POST','/api/code-library/'+str(identity)+'/block-runs',
                        dict(revision=revision,testing=testing,idempotency_key='tool:'+str(request_id)))


def control(user,identity,run_id,revision,action):
    principal(user);typed_entry(user,identity)
    if action not in ('pause','resume','cancel'):raise HTTPException(422,'Bestätigungen werden im angezeigten Durchlauf erteilt.')
    from .rust_tools import code_request
    return code_request(user,'POST','/api/code-library/'+str(identity)+'/block-runs/'+str(run_id),dict(revision=revision,action=action))


def activation(user,identity,revision,trigger_revision,enabled):
    principal(user)
    from .rust_tools import code_request
    return code_request(user,'PATCH','/api/code-library/'+str(identity)+'/block-trigger',
                        dict(revision=revision,trigger_revision=trigger_revision,enabled=enabled))


def receipts(result):
    rows=result.get('items',[]) if 'items' in result else [result]
    return {'code_entry:'+str(row.get('entry_id',row.get('id'))):row.get('entry_revision',row.get('revision')) for row in rows if row.get('entry_id') or row.get('kind')=='automation'}


def check_receipts(db,revisions,task_id=None):
    for key,revision in revisions.items():
        if not key.startswith('code_entry:'):continue
        item=record(db,UUID(key.removeprefix('code_entry:')))
        if item['revision']!=revision and not item['archived'] and task_id:
            # Only this task's recorded CAS writes may succeed its earlier reads.
            own=db.execute("""WITH RECURSIVE accepted(revision) AS (SELECT %s::int UNION
              SELECT (c.result->>'revision')::int FROM assistant_tool_calls c JOIN accepted a
              ON (c.result->>'previous_revision')::int=a.revision
              WHERE c.task_id=%s AND c.actor_id=lumen_uid() AND c.name='lumen_code_prepare'
              AND c.state='completed' AND c.result->>'id'=%s
              AND (c.result->>'revision')::int=a.revision+1)
              SELECT 1 FROM accepted WHERE revision=%s""",(revision,task_id,str(item['id']),item['revision'])).fetchone()
            if own:continue
        if item['archived'] or item['revision']!=revision:raise HTTPException(409,'Die verwendete Automation wurde geändert. Bitte erneut lesen.')
