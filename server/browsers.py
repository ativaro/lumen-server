"""Model browser tools; the native browser owner serves sessions, grants and the private runtime."""
from fastapi import HTTPException
from .db import connection


def task_scope(task):
    from .remote_mcp import authority
    if task.get('routine_id'):
        raise HTTPException(403,'Hintergrundroutinen besitzen keine interaktive Browsersitzung.')
    with connection(task['actor_id']) as db:
        user=authority(db,task)
        code=db.execute('SELECT entry_id FROM code_native_turns WHERE task_id=%s',(task['id'],)).fetchone()
        row=db.execute('SELECT conversation_id FROM tasks WHERE id=%s',(task['id'],)).fetchone()
    # A running Code task carries a durable task grant; the native owner rechecks conversations.
    return (user,'code',code['entry_id']) if code else (user,'conversation',row['conversation_id'])


def model(task,action,identity=None,target=None,name=None,arguments=None,call_id=None):
    from .rust_tools import browser_request
    user,kind,source=task_scope(task)
    def runtime(method,suffix='',body=None):
        return browser_request(user['id'],kind,source,method,suffix,body)
    if action=='list':
        result=runtime('GET')
        task_scope(task)
        return result
    if action=='start':
        if not identity or not target:raise ValueError('Browserkennung und freigegebenen Rechner angeben.')
        result=runtime('POST','/'+str(identity),{'target':target})
    elif action=='tools':result=runtime('POST','/'+str(identity)+'/call',dict(method='tools/list'))
    elif action=='call':result=runtime('POST','/'+str(identity)+'/call',
                                    dict(method='tools/call',params={'name':name,'arguments':arguments or {}},call_id=str(call_id)))
    elif action=='close':result=runtime('DELETE','/'+str(identity))
    else:raise ValueError('Unbekannte Browseraktion.')
    try:task_scope(task)
    except BaseException:
        if action=='start':
            runtime('DELETE','/'+str(identity))
        raise
    return dict(result,panel_url=(f'/?app=code&entry={source}' if kind=='code' else f'/?app=conversations&task={source}')+'&browser='+str(identity))
