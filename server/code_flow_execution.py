"""Approved flow plans reuse routine leases, source grants and transactional completion."""
from uuid import UUID,uuid4,uuid5,NAMESPACE_URL
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from .code_flow import parse,prompt


def configure(db,body,user,identity=None):
    from .content import personal_storage
    from .routines import Routine,validate_sources
    from .service_tasks import references
    plan=parse(body.definition['flow'])
    trigger=plan['trigger'];cron=plan['cron']
    if 'clock' in plan:
        trigger='interval' if plan['clock']['kind'] in ('manual','interval') else 'schedule'
        cron='0 9 * * *'
    if plan['trigger']=='directory' or plan['watch']:raise HTTPException(422,'Ordnerauslöser werden in Lumen Desktop eingerichtet.')
    storage=personal_storage(user)
    try:
        value=Routine(name=body.title[:100],kind='assistant',prompt=prompt(plan),trigger=trigger,interval_minutes=plan.get('clock',{}).get('minutes',plan['minutes']),cron=cron,timezone=plan['timezone'],source_ids=plan['source_ids'],service_ids=plan['service_ids'])
    except ValueError:raise HTTPException(422,'Zeitplan oder Quellen ungültig.') from None
    validate_sources(db,value.source_ids,destination=storage)
    refs=references(db,value.service_ids,user,storage)
    if identity:
        row=db.execute('SELECT * FROM routines WHERE id=%s AND user_id=%s AND project_item_id IS NULL AND NOT watch_project FOR UPDATE',(UUID(identity),user['id'])).fetchone()
        if not row:raise HTTPException(409,'Die eigene Routine ist nicht mehr verfügbar.')
        db.execute('''UPDATE routines SET name=%s,prompt=%s,trigger=%s,interval_minutes=%s,cron=%s,timezone=%s,source_ids=%s,service_refs=%s,code_plan=%s,enabled=false,revision=revision+1 WHERE id=%s''',
                   (value.name,value.prompt,value.trigger,value.interval_minutes,value.cron,value.timezone,Jsonb(plan['source_ids']),Jsonb(refs),Jsonb(plan),UUID(identity)))
        return UUID(identity)
    identity=uuid4()
    db.execute('''INSERT INTO routines(id,user_id,workspace_id,name,kind,prompt,trigger,interval_minutes,cron,timezone,source_ids,service_refs,code_plan)
      VALUES(%s,%s,%s,%s,'assistant',%s,%s,%s,%s,%s,%s,%s,%s)''',
      (identity,user['id'],storage,value.name,value.prompt,value.trigger,value.interval_minutes,value.cron,value.timezone,Jsonb(plan['source_ids']),Jsonb(refs),Jsonb(plan)))
    return identity


def finish(db,task,routine,result,changed):
    """Called only after the task CAS and routine revision fence, in the same transaction."""
    plan=routine.get('code_plan')
    if not plan:return None
    plan=parse(__import__('json').dumps(plan))
    # Shared transaction receipts also protect callers retrying completion directly.
    if db.execute('SELECT 1 FROM code_flow_receipts WHERE task_id=%s',(task['id'],)).fetchone():return False
    db.execute('INSERT INTO code_flow_receipts(task_id) VALUES(%s)',(task['id'],))
    if plan['condition']=='changed' and not changed:return False
    for index,action in enumerate(plan['outputs']):
        identity=uuid5(NAMESPACE_URL,'lumen-code-flow:'+str(task['id'])+':'+str(index))
        if action=='notify':
            # The caller inserts the single existing routine notification, respecting quiet hours.
            continue
        if action in ('note','task_draft'):
            from .memory_lifecycle import lock
            lock(db,task['workspace_id'])
            body=('# Aufgabenentwurf\n\n' if action=='task_draft' else '')+result
            row=db.execute('''INSERT INTO documents(id,workspace_id,author_id,kind,title,body,note_path,source_task)
              VALUES(%s,%s,%s,'note',%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id''',
              (identity,task['workspace_id'],task['actor_id'],task['title'][:200],body,'Automationen/'+str(identity)+'.md',task['id'])).fetchone()
            if row:
                from .content import event
                event(db,task['workspace_id'],'document.changed',{'id':str(identity),'kind':'note','revision':1})
    return 'notify' in plan['outputs']
