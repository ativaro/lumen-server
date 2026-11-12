import json
from uuid import UUID,uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
from test_code_block_v3 import node,plan
from server.db import connection
from rust_tool_fixture import drive_tools as drive_tools

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_code_draft_retry_cas_and_paired_grants():
    from server import code_automation_tools as tools
    client,user=account();device=client.post('/api/devices',json={'name':'Restricted Code','capabilities':['tasks']}).json()
    paired={**user,'device_id':UUID(device['id'])};value=json.dumps(plan({'kind':'text','text':'Private input'},node('save_note','From tools')));request=uuid4()
    item=tools.prepare(paired,'Requested',value,request)
    assert tools.prepare(paired,'Requested',value,request)['id']==item['id']
    with pytest.raises(HTTPException) as mismatch:tools.prepare(paired,'Changed retry',value,request)
    assert mismatch.value.status_code==409
    with pytest.raises(HTTPException) as denied:tools.start(paired,item['id'],item['revision'],uuid4(),True)
    assert denied.value.status_code==403
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM code_library').fetchone()['n']==1
        assert db.execute('SELECT count(*) AS n FROM code_block_runs').fetchone()['n']==0
    with connection() as db:db.execute("UPDATE devices SET capabilities=ARRAY['tasks','notes'] WHERE id=%s",(device['id'],))
    run=tools.start(paired,item['id'],item['revision'],uuid4(),False)
    assert run['value']['device_id']==device['id']
    with connection() as db:db.execute("UPDATE devices SET capabilities=ARRAY['tasks'] WHERE id=%s",(device['id'],))
    from server.code_block_triggers import tick
    tick();assert client.get('/api/code-library/'+str(item['id'])+'/block-runs').json()[0]['state']=='failed'
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='From tools'").fetchone()


def test_native_code_tools_use_real_receipts_and_never_wait_on_child(drive_tools):
    from server import native_tools
    from test_native_tools import running,rpc
    from server.code_automation_tools import prepare
    client,user=account();value=json.dumps(plan({'kind':'text','text':'Explicit'},node('ai','Summarize'),node('notify')))
    item=prepare(user,'Native code',value,uuid4());task=running(client,user)
    with native_tools.binding(task,lambda:None) as native:
        names={t['name'] for t in rpc(native,'tools/list').json()['result']['tools']}
        assert {'lumen_code_list','lumen_code_read','lumen_code_prepare','lumen_code_start','lumen_code_control','lumen_code_activation'}<=names
        args=dict(entry_id=str(item['id']),revision=item['revision'],testing=True)
        result=rpc(native,'tools/call',dict(name='lumen_code_start',arguments=args),2).json()['result'];assert not result.get('isError'),result
        run=json.loads(result['content'][0]['text'])
        repeated=rpc(native,'tools/call',dict(name='lumen_code_start',arguments=args),2).json()['result']
        assert json.loads(repeated['content'][0]['text'])['id']==run['id']
        assert run['state']=='running' and run['cursor']==0
        from server.code_block_triggers import tick
        tick();tick()
        with connection(user['id']) as db:
            rows=db.execute("SELECT id,state FROM tasks WHERE id!=%s",(task['id'],)).fetchall()
            assert len(rows)==1 and rows[0]['state']=='queued'
            assert db.execute('SELECT state FROM tasks WHERE id=%s',(task['id'],)).fetchone()['state']=='running'


def test_code_tools_are_private_and_recheck_cached_entry_revision():
    from server import assistant_tools as tools
    from server.code_automation_tools import prepare
    from test_assistant_tools import task_for
    from test_native_tools import running
    client,user=account();other,reader=account();item=prepare(user,'Code',json.dumps(plan(None,node('notify'))),uuid4())
    with pytest.raises(HTTPException):tools.invoke(task_for(reader),'lumen_code_read',{'entry_id':str(item['id'])},uuid4())
    job=running(client,user)
    result=tools.execute(job,'lumen_code_read',{'entry_id':str(item['id'])},uuid4(),lambda:None)
    assert result['id']==str(item['id'])
    with connection(user['id']) as db:db.execute('UPDATE code_library SET revision=revision+1 WHERE id=%s',(item['id'],))
    with pytest.raises(HTTPException) as stale:tools.history(job)
    assert stale.value.status_code==409


def test_own_cas_draft_update_preserves_auditable_history_but_not_external_edits():
    from server import assistant_tools as tools
    from server.code_automation_tools import prepare
    from test_native_tools import running
    client,user=account();value=json.dumps(plan(None,node('notify')));item=prepare(user,'Before',value,uuid4());job=running(client,user)
    tools.execute(job,'lumen_code_read',{'entry_id':str(item['id'])},uuid4(),lambda:None)
    updated=tools.execute(job,'lumen_code_prepare',{'entry_id':str(item['id']),'revision':item['revision'],'title':'After','plan':value},uuid4(),lambda:None)
    assert updated['revision']==item['revision']+1
    assert len(tools.history(job))==2
    with connection(user['id']) as db:db.execute('UPDATE code_library SET revision=revision+1 WHERE id=%s',(item['id'],))
    with pytest.raises(HTTPException):tools.history(job)


def test_empty_tool_collection_discovers_shared_typed_capabilities():
    from server.code_automation_tools import list_entries
    from server.code_block_v3 import KINDS
    _,user=account();response=list_entries(user);assert response['items']==[]
    value=response['capabilities']
    assert set(value['kinds'])==KINDS
    assert set(value['source_kinds'])=={'text','file','message','calendar','project'}
    assert value['limits']['executions']==1000 and value['limits']['loop_items']==20
    assert value['fields']['matched']['type']=='boolean'
    assert set(value['context_ref']['properties']['kind']['enum'])=={'note','file','conversation'}
    assert json.loads(value['config_examples']['manual'])=={'kind':'text','text':''}
    assert 'cases' in json.loads(value['config_examples']['choose'])
    from server.code_block_v3 import source
    for example in value['source_config_examples'].values():assert source(example)==example
    assert value['condition_fields_by_source']['file']==['extension','filename','size','text']
