"""A saved tool uses normal server tools under its original Code/device contract."""
import json
from uuid import UUID, uuid4

import pytest
from psycopg import sql

from server.db import connection
from test_desktop_code_delegation import environment
from test_desktop_code_tools import tool


def run(code,item,**changes):
    return code.post('/api/code-library/'+item['id']+'/runs',json={
        'input':'Lumen Eingabe','revision':item['revision'],'target':'server',
        'idempotency_key':str(uuid4()),**changes})


def note(owner):
    response=owner.post('/api/documents',json={'kind':'note','title':'Lumen Beleg',
                         'body':'Der Prüfcode lautet LUMEN-TOOL-572.','ai_allowed':True})
    assert response.status_code==200,response.text
    return response.json()


def test_saved_tool_runs_normal_note_tool_and_readback_once_after_ui_expiry(monkeypatch):
    # This fixture scripts worker.respond; keep its test on that worker loop.
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    from server.task_execution import execute
    from test_desktop_app_scopes import app_client
    owner,user,device,native,code,actor=environment(('code','tasks','memory','notes'))
    item=tool(code);source=note(owner);key=str(uuid4())
    response=run(code,item,idempotency_key=key)
    assert response.status_code==200,response.text
    task=response.json()
    assert run(code,item,idempotency_key=key).json()['id']==task['id']
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",(actor['csrf'],))
    decisions=iter([{'action':'tool','tool':'lumen_notes_read','arguments':{'id':source['id']}},
                    {'action':'answer','text':'LUMEN-TOOL-572'}]);contexts=[]
    def respond(job,context,check,*args):
        contexts.append(context)
        assert job['tools_enabled'] and job['_service_schema']['anyOf']
        return json.dumps(next(decisions))
    monkeypatch.setattr('server.task_execution.respond',respond)
    execute(UUID(task['id']));execute(UUID(task['id']))
    fresh=app_client(native,user,device,'code');result=fresh.get('/api/tasks/'+task['id'])
    assert result.status_code==200 and result.json()['state']=='completed',result.text
    assert result.json()['result']=='LUMEN-TOOL-572' and 'LUMEN-TOOL-572' in contexts[-1]
    with connection(user['id']) as db:
        calls=db.execute('SELECT name,state FROM assistant_tool_calls WHERE task_id=%s',(task['id'],)).fetchall()
        assert len(calls)==1 and calls[0]['name']=='lumen_notes_read' and calls[0]['state']=='completed'
        assert db.execute('SELECT last_task FROM code_library WHERE id=%s',(item['id'],)).fetchone()['last_task']==UUID(task['id'])
    assert fresh.post('/api/tasks',json={'prompt':'No generic task grant','idempotency_key':str(uuid4())}).status_code==403


def test_explicit_note_attachment_needs_its_concrete_device_grant():
    owner,user,device,native,code,actor=environment()
    item=tool(code);source=note(owner)
    assert run(code,item,attachments=[{'id':source['id'],'kind':'note','revision':source['revision'],'mode':'reference'}]).status_code==403


def test_saved_tool_revision_and_kind_are_not_a_generic_coding_or_app_executor():
    owner,user,device,native,code,actor=environment()
    item=tool(code)
    assert run(code,item,revision=item['revision']+1).status_code==409
    for changes in [{'target':device['id']},{'parent_id':str(uuid4())},{'service_ids':[str(uuid4())]}]:
        assert run(code,item,**changes).status_code in (403,422)
    other=code.post('/api/code-library',json={'kind':'code','title':'Lumen Code Entwurf','definition':{'prompt':'Test'}}).json()
    with connection(user['id']) as db:
        before=db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']
    response=run(code,other)
    assert response.status_code==422 and 'native Projektlaufzeit' in response.json()['detail']
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']==before


@pytest.mark.parametrize('field,value',[('prompt','Changed contract'),('tool_device_id',None),('tools_enabled',False)])
def test_tampered_tool_task_never_reaches_model_or_catalogue_fallback(monkeypatch,field,value):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment()
    item=tool(code);response=run(code,item)
    assert response.status_code==200,response.text
    task=response.json()
    with connection(user['id']) as db:
        db.execute(sql.SQL('UPDATE tasks SET {}=%s WHERE id=%s').format(sql.Identifier(field)),(value,task['id']))
    monkeypatch.setattr('server.task_execution.respond',lambda *args:pytest.fail('No model for changed tool contract'))
    execute(UUID(task['id']))
    assert code.get('/api/tasks/'+task['id']).status_code==403


def test_revoked_regranted_device_and_changed_tool_do_not_revive_queued_work(monkeypatch):
    from server.task_execution import execute
    for mutation in ('device','entry'):
        owner,user,device,native,code,actor=environment()
        item=tool(code);response=run(code,item)
        assert response.status_code==200,response.text
        task=response.json()
        if mutation=='device':
            path='/api/devices/'+device['id']+'/data-access';before=owner.get(path).json()
            removed=owner.put(path,json={'areas':['notes'],'revision':before['revision']}).json()
            assert owner.put(path,json={'areas':['code','tasks','notes'],'revision':removed['revision']}).status_code==200
        else:
            with connection(user['id']) as db:db.execute('UPDATE code_library SET revision=revision+1 WHERE id=%s',(item['id'],))
        monkeypatch.setattr('server.task_execution.respond',lambda *args:pytest.fail('No model after original authority changed'))
        execute(UUID(task['id']))
        with connection(user['id']) as db:
            current=db.execute('SELECT state,result FROM tasks WHERE id=%s',(task['id'],)).fetchone()
            assert current['state']=='cancelled' and not current['result']


def test_normal_tool_reads_remain_live_even_when_worker_has_a_code_binding(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment(('code','tasks','memory','notes'))
    item=tool(code);source=note(owner);response=run(code,item)
    assert response.status_code==200,response.text
    task=response.json();decisions=iter([{'action':'tool','tool':'lumen_notes_read','arguments':{'id':source['id']}},
                                         {'action':'answer','text':'Must not publish stale source'}]);count=[]
    def respond(job,context,check,*args):
        count.append(1)
        if len(count)==2:
            with connection(user['id']) as db:db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s',(source['id'],))
        return json.dumps(next(decisions))
    monkeypatch.setattr('server.task_execution.respond',respond)
    execute(UUID(task['id']))
    with connection(user['id']) as db:
        current=db.execute('SELECT state,result FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert current['state']!='completed' and not current['result']


def test_real_notification_write_and_derived_automation_keep_original_authority(monkeypatch):
    # Native OpenCode transport has separate tests; never call a live provider here.
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    from datetime import datetime,timedelta,timezone
    from server.task_execution import execute
    from server.code_app_access import REVISION
    from test_desktop_code_delegation import stored
    from test_code_block_v3 import plan,node
    owner,user,device,native,code,actor=environment()
    automation=stored(owner,user,plan({'kind':'text','text':'Lumen Folgeauftrag'},node('save_note','Lumen Folge-Notiz')))
    item=tool(code);response=run(code,item);assert response.status_code==200,response.text
    due=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
    decisions=iter([{'action':'tool','tool':'lumen_notification_remind','arguments':{'title':'Lumen echtes Werkzeug','due':due}},
                    {'action':'tool','tool':'lumen_code_start','arguments':{'entry_id':str(automation['id']),'revision':automation['revision'],'testing':True}},
                    {'action':'answer','text':'Lumen echte Werkzeuge ausgeführt'}])
    monkeypatch.setattr('server.task_execution.respond',lambda *args:json.dumps(next(decisions)))
    execute(UUID(response.json()['id']))
    with connection(user['id']) as db:
        result=db.execute('SELECT state,result,error FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()
        if result['state']!='completed':print(json.dumps([result,db.execute('SELECT name,state,error,result FROM assistant_tool_calls WHERE task_id=%s',(response.json()['id'],)).fetchall()],default=str))
        assert result['state']=='completed',result
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE user_id=%s AND title='Lumen echtes Werkzeug'",(user['id'],)).fetchone()['n']==1
        follow=db.execute('SELECT * FROM code_block_runs WHERE entry_id=%s',(automation['id'],)).fetchone()
        assert follow and type(follow['value'][REVISION]) is int and follow['value'][REVISION]>0 and follow['value']['device_id']==device['id']
    with connection() as db:
        revision=db.execute('SELECT permissions_revision FROM devices WHERE id=%s',(device['id'],)).fetchone()['permissions_revision']
    assert follow['value'][REVISION]==revision


def test_actual_invocation_holds_original_device_and_tool_revision_until_boundary_returns():
    from server.code_app_access import invocation
    from psycopg.errors import LockNotAvailable
    owner,user,device,native,code,actor=environment()
    item=tool(code);response=run(code,item);assert response.status_code==200,response.text
    with connection(user['id']) as db:task=db.execute('SELECT * FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()
    with invocation(task) as delegated:
        assert delegated['device_id']==UUID(device['id'])
        for statement,args in [('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(device['id'],)),
                               ('UPDATE code_library SET revision=revision+1 WHERE id=%s',(item['id'],))]:
            with pytest.raises(LockNotAvailable):
                with connection() as other:
                    other.execute("SET LOCAL lock_timeout='100ms'")
                    other.execute(statement,args)
    with connection() as db:db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(device['id'],))
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        with invocation(task):pytest.fail('An advanced device revision must not cross the tool boundary')


def test_tool_origin_cannot_be_adopted_from_old_native_task_or_lost_when_entry_is_removed(monkeypatch):
    from server.task_execution import execute
    from psycopg.errors import InsufficientPrivilege
    owner,user,device,native,code,actor=environment()
    item=tool(code)
    # Native/browser-created work has no same-transaction desktop insert receipt.
    response=native.post('/bridge/tasks',json={'prompt':'Lumen fremder Vertrag',
             'idempotency_key':'code:'+item['id']+':'+str(uuid4())})
    assert response.status_code==200,response.text
    native_task=response.json()
    with connection() as db:
        revision=db.execute('SELECT permissions_revision FROM devices WHERE id=%s',(device['id'],)).fetchone()['permissions_revision']
        assert db.execute('SELECT 1 FROM desktop_app_task_inserts WHERE task_id=%s',(native_task['id'],)).fetchone()
    with pytest.raises(InsufficientPrivilege,match='created atomically'):
        with connection(user['id']) as db:
            db.execute('SELECT lumen_bind_code_tool_task(%s,%s,%s,%s,%s)',
                       (native_task['id'],device['id'],revision,item['id'],item['revision']))
    response=run(code,item);assert response.status_code==200,response.text
    with connection() as db:db.execute('DELETE FROM code_library WHERE id=%s',(item['id'],))
    monkeypatch.setattr('server.task_execution.respond',lambda *args:pytest.fail('Deleted entry must retain invalid private origin'))
    execute(UUID(response.json()['id']))
    with connection(user['id']) as db:
        task=db.execute('SELECT state,result FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()
        assert task['state']=='cancelled' and not task['result']


def test_tool_binding_never_treats_a_missing_original_revision_as_fresh_authority():
    from psycopg.errors import InsufficientPrivilege
    owner,user,device,native,code,actor=environment()
    item=tool(code);response=run(code,item);assert response.status_code==200,response.text
    with pytest.raises(InsufficientPrivilege,match='requires original revision'):
        with connection(user['id']) as db:
            db.execute('SELECT lumen_bind_code_tool_task(%s,%s,%s,%s,%s)',
                       (response.json()['id'],device['id'],None,item['id'],item['revision']))
