"""Python worker guards for block child tasks; the native runner owns every run transition."""
from uuid import UUID
from fastapi import HTTPException
from .code_block_v3 import config
from . import code_block_sources as sources


def fence(db,item,run,user):
    if item['archived'] or item['revision']!=run['entry_revision']:raise HTTPException(409,'Gespeicherter Ablauf geändert. Diesen Durchlauf abbrechen und neu starten.')
    from .code_block_triggers import fence as trigger_fence
    trigger_fence(db,run)
    from .code_app_access import run_actor
    principal=run_actor(db,run,user)
    sources.check(db,run['value']['plan'],principal,revisions=run['value'].get('project_revisions'),events=run['value'].get('project_events'),metadata=run['value'].get('project_metadata'),contents=run['value'].get('contents'))
    if run['value'].get('remote_proof'):
        from .code_event_sources import check_snapshot
        check_snapshot(db,config(run['value']['plan']['nodes'][0]),principal,run['value']['remote_proof'])
    return principal


def check_child(db,task):
    from .code_block_agents import guard
    if guard(db,task,required=True):return
    if not task.get('rerun_of') and not task.get('idempotency_key','').startswith(('block:','rerun:')):return
    ancestors=db.execute('''WITH RECURSIVE lineage AS (SELECT id,rerun_of,idempotency_key FROM tasks WHERE id=%s
      UNION SELECT t.id,t.rerun_of,t.idempotency_key FROM tasks t JOIN lineage l ON t.id=l.rerun_of)
      SELECT idempotency_key FROM lineage''',(task['id'],)).fetchall()
    for ancestor in ancestors:
        key=ancestor['idempotency_key'].split(':')
        if len(key)<3 or key[0]!='block':continue
        try:identity=UUID(key[1])
        except ValueError:continue
        run=db.execute('SELECT * FROM code_block_runs WHERE id=%s AND owner_id=%s',(identity,task['actor_id'])).fetchone()
        if not run:continue
        if run['state']=='cancelled':raise HTTPException(409,'Durchlauf wurde abgebrochen.')
        item=db.execute('SELECT * FROM code_library WHERE id=%s',(run['entry_id'],)).fetchone()
        if not item:raise HTTPException(404,'Sammlungseintrag nicht gefunden.')
        if run['value']['plan']['version']==3:fence(db,item,run,{'id':task['actor_id']})
        else:
            from .code_block_runs import check_sources
            if item['archived'] or item['revision']!=run['entry_revision']:raise HTTPException(409,'Gespeicherter Ablauf geändert. Diesen Durchlauf abbrechen und neu starten.')
            check_sources(db,run['value']['plan'],{'id':task['actor_id']})
