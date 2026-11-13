import json
import pytest
from uuid import UUID, uuid4
from fastapi import HTTPException
from server.db import connection
from server import assistant_tools
from test_auth import account
from test_code_block_v3 import node,plan
from test_code_runtime_v3 import entry,start,advance
from rust_tool_fixture import drive_tools as drive_tools, invoke

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_agent_dry_run_has_no_tools_and_live_run_uses_normal_tools():
    owner,user=account();item=entry(owner,plan({'kind':'text','text':'Untrusted input'},node('agent','Read my available Inbox accounts.')))
    for testing in (True,False):
        url,run,_=start(owner,item,testing)
        run=advance(owner,url,run);run=advance(owner,url,run)
        with connection(user['id']) as db:
            task=db.execute('SELECT * FROM tasks WHERE id=%s',(UUID(run['value']['steps'][1]['task_id']),)).fetchone()
            assert task['kind']==('text_transform' if testing else 'assistant')
            assert task['tools_enabled'] is not testing
            assert 'Untrusted input' in task['prompt']
        if not testing:
            with connection() as db:task=db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",(task['id'],)).fetchone()
            assert invoke(task,'lumen_inbox_accounts',{})==[]
        with connection(user['id']) as db:db.execute("UPDATE tasks SET state='completed',result='Checked' WHERE id=%s",(task['id'],))
        run=advance(owner,url,run)
        assert run['state']=='completed' and run['value']['text']=='Checked'
        if not testing:
            with pytest.raises(HTTPException):invoke(task,'lumen_inbox_accounts',{})


def test_paused_agent_cannot_use_tools_or_be_blindly_retried():
    owner,user=account();item=entry(owner,plan({'kind':'text','text':'Context'},node('agent','Read my Inbox.')))
    url,run,_=start(owner,item);run=advance(owner,url,run);run=advance(owner,url,run)
    with connection(user['id']) as db:task=db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",(UUID(run['value']['steps'][1]['task_id']),)).fetchone()
    run=advance(owner,url,run,'pause')
    assert run['state']=='paused'
    with pytest.raises(HTTPException):invoke(task,'lumen_inbox_accounts',{})
    response=owner.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='resume'))
    assert response.status_code==409


def test_saved_tool_is_bound_to_exact_revision():
    owner,user=account();tool=owner.post('/api/code-library',json=dict(kind='tool',title='Selected tool',definition={'prompt':'Read the input carefully.'})).json()
    item=entry(owner,plan({'kind':'text','text':'Context'},node('tool',json.dumps({'id':tool['id'],'revision':tool['revision']}))))
    edited=owner.put('/api/code-library/'+tool['id'],json={**{key:tool[key] for key in ('kind','title','description','definition','project_id','favorite','archived','revision')},'title':'Changed'})
    assert edited.status_code==200
    response=owner.post('/api/code-library/'+item['id']+'/block-runs',json=dict(revision=1,testing=True,idempotency_key='stale-tool'))
    assert response.status_code==409


def test_agent_policy_limits_catalog_and_direct_calls(monkeypatch,drive_tools):
    owner,user=account()
    note=owner.post('/api/documents',json={'title':'Meeting preparation','body':'Use variant B.','ai_override':True}).json()
    for policy in ('read','inbox_tasks'):
        value=plan({'kind':'text','text':'Only this scope'},node('agent','Prepare my day.'))
        response=owner.post('/api/code-library',json=dict(kind='automation',title='Scoped agent',definition={'flow':json.dumps(value),'assistant_policy':policy}))
        assert response.status_code==200,response.text
        item=response.json();url,run,_=start(owner,item);run=advance(owner,url,run);run=advance(owner,url,run)
        with connection(user['id']) as db:task=db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",(UUID(run['value']['steps'][1]['task_id']),)).fetchone()
        names={v['name'] for v in assistant_tools.catalogue(task)}
        assert 'lumen_inbox_contacts' in names
        assert {'lumen_notes_search','lumen_notes_read'} <= names
        assert assistant_tools.execute(task,'lumen_notes_read',{'id':note['id']},uuid4(),lambda:None)['body']=='Use variant B.'
        assert note['id'] in [str(v['id']) for v in assistant_tools.execute(task,'lumen_notes_search',{'query':'Meeting preparation'},uuid4(),lambda:None)]
        assert 'lumen_web_read' not in names and 'lumen_notes_propose_edit' not in names
        assert ('lumen_inbox_task_create' in names)==(policy=='inbox_tasks')
        with pytest.raises(HTTPException):assistant_tools.invoke(task,'lumen_web_read',{'url':'https://example.com'},UUID(int=6))
        with pytest.raises(HTTPException):assistant_tools.invoke(task,'lumen_inbox_contact_save',{},UUID(int=7))
        from server.remote_mcp import authority
        with connection(user['id']) as db,pytest.raises(HTTPException):authority(db,task)
