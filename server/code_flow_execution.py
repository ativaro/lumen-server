"""Approved flow plans complete transactionally; their routines are configured natively."""
from uuid import uuid5,NAMESPACE_URL
from .code_flow import parse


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
            lock(db,task['data_owner'])
            body=('# Aufgabenentwurf\n\n' if action=='task_draft' else '')+result
            row=db.execute('''INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path,source_task)
              VALUES(%s,%s,%s,'note',%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id''',
              (identity,task['data_owner'],task['actor_id'],task['title'][:200],body,'Automationen/'+str(identity)+'.md',task['id'])).fetchone()
            if row:
                from .content import event
                event(db,task['data_owner'],'document.changed',{'id':str(identity),'kind':'note','revision':1})
    return 'notify' in plan['outputs']
