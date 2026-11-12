"""Normal Lumen assistant steps, bound to the exact saved automation run."""
from uuid import UUID
from fastapi import HTTPException


def run_id(task):
    parts=task.get('idempotency_key','').split(':')
    if len(parts)<3 or parts[0]!='block':return None
    try:return UUID(parts[1])
    except ValueError:return None


def guard(db,task,*,required=False):
    identity=run_id(task)
    if identity is None:return None
    run=db.execute('SELECT * FROM code_block_runs WHERE id=%s AND owner_id=%s',(identity,task['actor_id'])).fetchone()
    if not run:return None
    nodes=run['value']['plan']['nodes']
    positions=[i for i,n in enumerate(nodes) if n['kind'] in ('agent','tool') and run['value']['steps'][i].get('task_id')==str(task['id'])]
    if not positions:
        if required and task['kind']=='assistant':raise HTTPException(409,'Der Lumen-Schritt ist nicht an diesen Ablauf gebunden.')
        return None
    if positions!=[run['cursor']]:raise HTTPException(409,'Der Lumen-Schritt ist nicht mehr aktuell.')
    item=db.execute('SELECT * FROM code_library WHERE id=%s FOR SHARE',(run['entry_id'],)).fetchone()
    run=db.execute('SELECT * FROM code_block_runs WHERE id=%s FOR SHARE',(identity,)).fetchone()
    step=run['value']['steps'][run['cursor']]
    if (run['state']!='running' or step.get('task_id')!=str(task['id'])
        or str(task.get('tool_device_id') or '')!=str(run['value'].get('device_id') or '')):
        raise HTTPException(409,'Der Lumen-Schritt gehört nicht mehr zum laufenden Ablauf.')
    from .code_block_runtime import fence
    fence(db,item,run,{'id':task['actor_id']})
    return run


def policy(db,task):
    if run_id(task) is None:return ''
    run=guard(db,task,required=True)
    if not run:return ''
    item=db.execute('SELECT definition FROM code_library WHERE id=%s',(run['entry_id'],)).fetchone()
    return item['definition'].get('assistant_policy','')

def permit(mode,name,spec):
    if not mode:return
    local=spec['capability'] in ('inbox','projects','drive','artifacts')
    read_tool=name in ('lumen_notes_search','lumen_notes_read','lumen_tool_read','lumen_wait')
    if (not spec['writes'] and (local or read_tool)) or (mode=='inbox_tasks' and name=='lumen_inbox_task_create'):return
    raise HTTPException(403,'Dieser Ablauf darf nur freigegebene Lumen-Inhalte lesen'+(' und persönliche Aufgaben anlegen.' if mode=='inbox_tasks' else '.'))
