"""The first automation proposal uses the existing typed service before any entry exists."""
import json
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from test_auth import account
from test_code_block_v3 import node,plan
from test_code_runtime_v3 import entry
from server.app import app
from server.db import connection
from code_proposal_oracle import prompt

pytestmark=pytest.mark.usefixtures('isolated_database')
BASE='/api/code-library/block-proposal'


def candidate():
    return plan({'kind':'file','ref':{'kind':'file','id':str(uuid4()),'revision':1},'trigger':{'kind':'folder','folder_id':str(uuid4()),'revision':1}},node('filter_text','Decision'),node('save_note','Decisions'))


def test_first_draft_uses_shared_service_without_dummy_entry_and_saves_only_after_review(monkeypatch):
    from server.task_execution import execute
    client,user=account();body={'request':'請檢查新檔案並保存筆記','idempotency_key':uuid4().hex}
    response=client.post(BASE,json=body);assert response.status_code==200,response.text;task=response.json()
    assert task['prompt']==prompt(body['request']) and task['title']==body['request']
    assert not task['tools_enabled'] and not task['attachments'] and not task['service_refs'] and not task['context_ids']
    assert client.post(BASE,json=body).json()['id']==task['id']
    assert client.post(BASE,json={**body,'request':'A different goal'}).status_code==409
    assert client.get(BASE+'/'+task['id']).status_code==409
    assert client.get('/api/code-library').json()['items']==[]
    monkeypatch.setattr('server.task_execution.respond',lambda *args,**kwargs:json.dumps(candidate()))
    execute(task['id'])
    response=client.get(BASE+'/'+task['id']);assert response.status_code==200,response.text;flow=response.json()
    assert json.loads(flow['nodes'][0]['config'])=={'kind':'file','ref':None,'trigger':{'kind':'folder','folder_id':'','revision':0}}
    assert [n['kind'] for n in flow['nodes']]==['manual','filter_text','save_note']
    assert client.get('/api/code-library').json()['items']==[]
    created=client.post('/api/code-library',json={'kind':'automation','title':'Reviewed first draft','definition':{'flow':json.dumps(flow)}});assert created.status_code==200,created.text
    item=created.json();assert json.loads(item['definition']['flow'])==flow
    schedule=client.get('/api/code-library/'+item['id']+'/block-trigger');assert schedule.status_code==200,schedule.text
    assert not schedule.json()['enabled']
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM code_block_runs').fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM documents').fetchone()['n']==0


@pytest.mark.parametrize('result',['not JSON',{'version':3,'nodes':[]},plan({'kind':'file','ref':None,'folder_id':'','revision':0},node('notify'))])
def test_invalid_first_proposal_stays_rejected_without_silent_repair_or_writes(result):
    client,user=account();response=client.post(BASE,json={'request':'Prepare a flow','idempotency_key':uuid4().hex});assert response.status_code==200,response.text
    task=response.json()
    with connection(user['id']) as db:db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s",(result if isinstance(result,str) else json.dumps(result),task['id']))
    assert client.get(BASE+'/'+task['id']).status_code==422
    assert client.get('/api/code-library').json()['items']==[]
    with connection(user['id']) as db:assert db.execute('SELECT count(*) AS n FROM code_block_runs').fetchone()['n']==0


def test_first_proposal_has_private_scope_and_cannot_read_entry_bound_proposals():
    a,user=account();b,_=account();body={'request':'Read chosen files','idempotency_key':uuid4().hex}
    response=a.post(BASE,json=body);assert response.status_code==200,response.text;task=response.json()
    assert b.get(BASE+'/'+task['id']).status_code==404
    item=entry(a,plan(None,node('notify')));bound=a.post('/api/code-library/'+item['id']+'/block-proposal',json=body);assert bound.status_code==200,bound.text
    assert a.get(BASE+'/'+bound.json()['id']).status_code==409
    assert a.get('/api/code-library/'+item['id']+'/block-proposal/'+task['id'],params={'revision':item['revision']}).status_code==409
    csrf=a.headers.pop('X-Lumen-CSRF');assert a.post(BASE,json=body).status_code==403;a.headers['X-Lumen-CSRF']=csrf
    assert TestClient(app).post(BASE,json=body,headers={'Origin':'http://testserver'}).status_code==401
    assert a.post(BASE,json={**body,'source_id':str(uuid4())}).status_code==422
    assert a.post(BASE,json={**body,'request':'x'*12001}).status_code==422


def test_first_proposal_accepts_full_12000_description_with_existing_public_task_cap():
    client,user=account();description='x'*12000
    response=client.post(BASE,json={'request':description,'idempotency_key':uuid4().hex});assert response.status_code==200,response.text
    assert response.json()['prompt']==prompt(description) and response.json()['title']=='x'*100
    assert client.get('/api/code-library').json()['items']==[]


def test_explicit_creation_retry_reuses_existing_insert_contract_and_is_account_scoped():
    a,user=account();b,_=account();operation=uuid4();url='/api/code-library?operation_id='+str(operation)
    body={'kind':'automation','title':'My checked title','definition':{'flow':json.dumps(plan(None,node('save_note','Result')))}}
    first=a.post(url,json=body);assert first.status_code==200,first.text
    replay=a.post(url,json=body);assert replay.status_code==200,replay.text
    assert replay.json()['id']==first.json()['id']
    assert a.post(url,json={**body,'title':'Changed intent'}).status_code==409
    assert len(a.get('/api/code-library').json()['items'])==1
    assert a.get('/api/code-library/'+first.json()['id']).json()['title']==body['title']
    foreign=b.post(url,json=body);assert foreign.status_code==200,foreign.text
    assert foreign.json()['id']!=first.json()['id']
    assert b.get('/api/code-library/'+first.json()['id']).status_code==404


def test_revoked_account_cannot_retry_or_read_a_first_proposal():
    client,user=account();body={'request':'Prepare a draft','idempotency_key':uuid4().hex}
    response=client.post(BASE,json=body);assert response.status_code==200,response.text
    with connection() as db:db.execute('UPDATE users SET active=false WHERE id=%s',(user['id'],))
    assert client.post(BASE,json=body).status_code==401
    assert client.get(BASE+'/'+response.json()['id']).status_code==401


def test_creation_retry_rechecks_current_project_access():
    from test_project_collections import create
    owner,_=account();client,user=account();project=create(owner);operation=uuid4()
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project['id'],user['id']))
    body={'kind':'automation','title':'Project draft','project_id':project['id'],'definition':{'flow':json.dumps(plan(None,node('notify')))}}
    url='/api/code-library?operation_id='+str(operation)
    first=client.post(url,json=body);assert first.status_code==200,first.text
    with connection() as db:db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(project['id'],user['id']))
    assert client.post(url,json=body).status_code==404
    assert client.get('/api/code-library/'+first.json()['id']).json()['title']=='Project draft'
    assert len(client.get('/api/code-library').json()['items'])==1


def test_creation_without_operation_id_keeps_existing_independent_create_behavior():
    client,_=account();body={'kind':'automation','title':'Independent draft','definition':{'flow':json.dumps(plan(None,node('notify')))}}
    first=client.post('/api/code-library',json=body);second=client.post('/api/code-library',json=body)
    assert first.status_code==second.status_code==200
    assert first.json()['id']!=second.json()['id']
