import json
from uuid import uuid4
import pytest
from test_auth import account
from code_plans import node,plan
from test_code_runtime_v3 import entry
from database import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def candidate():
    ref=dict(id=str(uuid4()),kind='file',revision=1,mode='reference');project=dict(project_id=str(uuid4()),revision=1)
    return plan({'kind':'file','ref':ref},node('read_file',ref),node('ai','Summarize'),node('project_note',project),node('create_task',{'project_id':project['project_id'],'parent_id':str(uuid4())}),node('save_note','Result'))




def test_typed_proposal_returns_only_valid_unbound_draft_and_binds_exact_revision(monkeypatch):
    from native_worker import execute
    from test_code_management import payload
    client,user=account();item=entry(client,plan(None,node('notify')));base='/api/code-library/'+item['id']
    response=client.post(base+'/block-proposal',json={'request':'Read my selected source and prepare a result','idempotency_key':uuid4().hex});assert response.status_code==200,response.text;task=response.json()
    monkeypatch.setattr('native_worker.respond',lambda *args,**kwargs:json.dumps(candidate()))
    execute(task['id'])
    response=client.get(base+'/block-proposal/'+task['id'],params={'revision':item['revision']});assert response.status_code==200,response.text
    value=response.json();assert set(value)=={'version','nodes'} and value['version']==3
    assert json.loads(value['nodes'][0]['config'])=={'kind':'file','ref':None}
    for planned in value['nodes']:
        if planned['kind'] in ('read_file','project_note','create_task'):assert planned['config']==''
    assert client.get(base).json()['definition']==item['definition']
    other,_=account();assert other.get(base+'/block-proposal/'+task['id'],params={'revision':1}).status_code==404
    changed=client.put(base,json=payload(item,title='New revision'));assert changed.status_code==200,changed.text
    assert client.get(base+'/block-proposal/'+task['id'],params={'revision':item['revision']}).status_code==409
    assert client.get(base+'/block-proposal/'+task['id'],params={'revision':changed.json()['revision']}).status_code==409
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM code_block_runs').fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM documents').fetchone()['n']==0


def test_legacy_suggestion_catalog_does_not_offer_typed_kinds():
    from test_code_blocks import make
    client,user=account();item=make(client,[('manual',''),('notify','')]);base='/api/code-library/'+item['id']
    response=client.post(base+'/block-proposal',json={'request':'Summarize then inform me','idempotency_key':uuid4().hex});assert response.status_code==200,response.text
    prompt=response.json()['prompt']
    assert 'for_each' not in prompt and 'choose' not in prompt and 'ai_check' not in prompt


@pytest.mark.parametrize('invalid',['not json',{'version':3,'nodes':[]},'bad_ref'])
def test_malformed_model_plan_is_not_silently_repaired_or_saved(monkeypatch,invalid):
    from native_worker import execute
    client,user=account();item=entry(client,plan(None,node('notify')));base='/api/code-library/'+item['id']
    if invalid=='bad_ref':
        invalid=candidate();invalid['nodes'][0]['config']=json.dumps({'kind':'file','ref':{'kind':'file','id':'/etc/passwd','revision':1}})
    response=client.post(base+'/block-proposal',json={'request':'Prepare an editable flow','idempotency_key':uuid4().hex});assert response.status_code==200,response.text;task=response.json()
    monkeypatch.setattr('native_worker.respond',lambda *args,**kwargs:invalid if isinstance(invalid,str) else json.dumps(invalid));execute(task['id'])
    assert client.get(base+'/block-proposal/'+task['id'],params={'revision':1}).status_code==422
    assert client.get(base).json()['revision']==1






@pytest.mark.parametrize('transport',['raw','digest'])
def test_proposal_key_cannot_replay_a_different_task_kind(transport):
    import hashlib
    from task_oracle import submit
    from task_oracle import TaskRequest
    from code_proposal_oracle import prompt
    client,user=account();item=entry(client,plan(None,node('notify')));key=uuid4().hex;description='Same description'
    compiled=prompt(description);task_key='block-proposal:'+item['id']+':1:'+hashlib.sha256(key.encode()).hexdigest()
    sent=compiled if transport=='raw' else 'Lumen Ablaufvorschlag '+hashlib.sha256(compiled.encode()).hexdigest()
    with connection(user['id']) as db:
        task=submit(TaskRequest(kind='assistant',prompt=sent,idempotency_key=task_key),user,transaction=db)
        if transport=='digest':db.execute('UPDATE tasks SET prompt=%s WHERE id=%s',(compiled,task['id']))
    assert client.post('/api/code-library/'+item['id']+'/block-proposal',json={'request':description,'idempotency_key':key}).status_code==409
    with connection(user['id']) as db:assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']==1


def test_new_proposal_title_uses_description_and_replay_keeps_custom_title():
    client,user=account();item=entry(client,plan(None,node('notify')));url='/api/code-library/'+item['id']+'/block-proposal'
    body={'request':'  Neue Dateien prüfen und als Notiz speichern  ','idempotency_key':uuid4().hex}
    response=client.post(url,json=body);assert response.status_code==200,response.text;task=response.json()
    assert task['title']==body['request'].strip()
    with connection(user['id']) as db:db.execute('UPDATE tasks SET title=%s WHERE id=%s',('Eigener Titel',task['id']))
    replay=client.post(url,json=body);assert replay.status_code==200,replay.text
    assert replay.json()['id']==task['id'] and replay.json()['title']=='Eigener Titel'
