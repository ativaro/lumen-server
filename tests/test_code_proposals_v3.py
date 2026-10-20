import json
from uuid import uuid4
import pytest
from test_auth import account
from test_code_block_v3 import node,plan
from test_code_runtime_v3 import entry
from server.db import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def candidate():
    ref=dict(id=str(uuid4()),kind='file',revision=1,mode='reference');project=dict(project_id=str(uuid4()),revision=1)
    return plan({'kind':'file','ref':ref},node('read_file',ref),node('ai','Summarize'),node('project_note',project),node('create_task',{'project_id':project['project_id'],'parent_id':str(uuid4())}),node('save_note','Result'))


def test_generated_folder_ids_and_test_file_require_conscious_reselection():
    from server.code_block_proposals import generated
    from server.code_blocks import capabilities
    folder=str(uuid4());file=str(uuid4())
    raw=plan({'kind':'file','ref':{'kind':'file','id':file,'revision':2},'trigger':{'kind':'folder','folder_id':folder,'revision':9}},node('notify'))
    value=generated(json.dumps(raw))
    assert json.loads(value['nodes'][0]['config'])=={'kind':'file','ref':None,'trigger':{'kind':'folder','folder_id':'','revision':0}}
    assert folder not in json.dumps(value) and file not in json.dumps(value)
    from server.code_block_proposals import prompt
    assert json.dumps(capabilities(),ensure_ascii=False,separators=(',',':')) in prompt('My folder workflow')


def test_typed_proposal_returns_only_valid_unbound_draft_and_binds_exact_revision(monkeypatch):
    from server.worker import execute
    from test_code_management import payload
    client,user=account();item=entry(client,plan(None,node('notify')));base='/api/code-library/'+item['id']
    response=client.post(base+'/block-proposal',json={'request':'Read my selected source and prepare a result','idempotency_key':uuid4().hex});assert response.status_code==200,response.text;task=response.json()
    monkeypatch.setattr('server.worker.respond',lambda *args,**kwargs:json.dumps(candidate()))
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
    from server.worker import execute
    client,user=account();item=entry(client,plan(None,node('notify')));base='/api/code-library/'+item['id']
    if invalid=='bad_ref':
        invalid=candidate();invalid['nodes'][0]['config']=json.dumps({'kind':'file','ref':{'kind':'file','id':'/etc/passwd','revision':1}})
    response=client.post(base+'/block-proposal',json={'request':'Prepare an editable flow','idempotency_key':uuid4().hex});assert response.status_code==200,response.text;task=response.json()
    monkeypatch.setattr('server.worker.respond',lambda *args,**kwargs:invalid if isinstance(invalid,str) else json.dumps(invalid));execute(task['id'])
    assert client.get(base+'/block-proposal/'+task['id'],params={'revision':1}).status_code==422
    assert client.get(base).json()['revision']==1


def test_typed_prompt_fits_existing_task_budget_at_max_description_length():
    from pydantic import ValidationError
    from server.jobs import TaskRequest
    from server.code_block_proposals import prompt
    from server.code_blocks import capabilities
    request='x'*12000
    compiled=prompt(request)
    assert compiled.endswith(request)
    assert json.dumps(capabilities(),ensure_ascii=False,separators=(',',':')) in compiled
    assert len(TaskRequest(prompt='x'*20000,kind='text_transform',idempotency_key='budget-boundary').prompt)==20000
    with pytest.raises(ValidationError) as failure:TaskRequest(prompt='x'*20001,kind='text_transform',idempotency_key='budget-boundary')
    assert [(e['loc'],e['type']) for e in failure.value.errors()]==[(('prompt',),'string_too_long')]
    client,user=account();item=entry(client,plan(None,node('notify')));url='/api/code-library/'+item['id']+'/block-proposal'
    body={'request':request,'idempotency_key':uuid4().hex}
    response=client.post(url,json=body);assert response.status_code==200,response.text
    task=response.json();assert task['title']==request[:100]
    assert client.post(url,json=body).json()['id']==task['id']
    assert client.post(url,json={**body,'request':'other description'}).status_code==409
    with connection(user['id']) as db:
        stored=db.execute('SELECT prompt,tools_enabled FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert stored['prompt']==compiled and not stored['tools_enabled']
        assert db.execute('SELECT count(*) AS n FROM code_block_runs').fetchone()['n']==0
    assert client.get('/api/code-library/'+item['id']).json()['revision']==item['revision']


@pytest.mark.parametrize('version,transport',[(2,'raw'),(3,'raw'),(3,'digest')])
def test_existing_proposal_replay_preserves_transport_hash_and_prompt_after_catalogue_change(monkeypatch,version,transport):
    import hashlib
    from server.code_blocks import CATALOG,LEGACY_KINDS,capabilities
    from server.code_block_proposals import prompt
    from server.jobs import TaskRequest,submit
    from test_code_blocks import make
    description='Original description\nBeschreibung:\nNested user text'
    client,user=account()
    item=entry(client,plan(None,node('notify'))) if version==3 else make(client,[('manual',''),('notify','')])
    key=uuid4().hex
    if version==3:
        contract=capabilities()
        # Historical v3 used this partial catalogue and the raw public transport.
        old_contract={k:contract[k] for k in ('kinds','source_config_examples','condition_fields_by_source','fields','config_examples','triggers','limits')}
        compiled=prompt(description).replace(json.dumps(contract,ensure_ascii=False,separators=(',',':')),json.dumps(old_contract,ensure_ascii=False,separators=(',',':')))
        task_key='block-proposal:'+item['id']+':'+str(item['revision'])+':'+hashlib.sha256(key.encode()).hexdigest()
    else:
        compiled='Erstelle einen manuellen Lumen-Ablauf aus zwei bis vierzehn Bausteinen. Antworte nur als JSON {"nodes":[{"kind":"manual","title":"Start","config":""},...]}. Erster und einziger Start manual. Nur folgende Arten: '+json.dumps({kind:CATALOG[kind] for kind in sorted(LEGACY_KINDS)},ensure_ascii=False)+'. config darf nur bei ai die Arbeitsanweisung enthalten; alle anderen config leer. if_pdf benötigt vorher read_file und später notify. Keine unbekannten Fähigkeiten erfinden. Beschreibung:\n'+description
        task_key='block-proposal:'+item['id']+':'+key
    sent=compiled if transport=='raw' else 'Lumen Ablaufvorschlag '+hashlib.sha256(compiled.encode()).hexdigest()
    with connection(user['id']) as db:
        task=submit(TaskRequest(kind='text_transform',prompt=sent,idempotency_key=task_key),user,transaction=db)
        if transport=='digest':db.execute('UPDATE tasks SET prompt=%s WHERE id=%s',(compiled,task['id']))
        before=db.execute('SELECT id,prompt,request_hash,title,state FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        outbox=db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']
    if version==3:monkeypatch.setattr('server.code_block_proposals.capabilities',lambda:{**contract,'future_capability':'Future catalogue revision'})
    else:monkeypatch.setitem(CATALOG,'save_file',(*CATALOG['save_file'][:2],'A later metadata revision'))
    url='/api/code-library/'+item['id']+'/block-proposal'
    for _ in range(2):
        replay=client.post(url,json={'request':description,'idempotency_key':key})
        assert replay.status_code==200,replay.text
        assert replay.json()['id']==str(task['id'])
    assert client.post(url,json={'request':description+' changed','idempotency_key':key}).status_code==409
    with connection(user['id']) as db:
        assert db.execute('SELECT id,prompt,request_hash,title,state FROM tasks WHERE id=%s',(task['id'],)).fetchone()==before
        assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']==1
        assert db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']==outbox
        assert db.execute('SELECT count(*) AS n FROM code_block_runs').fetchone()['n']==0
    assert client.get('/api/code-library/'+item['id']).json()['revision']==item['revision']


@pytest.mark.parametrize('transport',['raw','digest'])
def test_proposal_key_cannot_replay_a_different_task_kind(transport):
    import hashlib
    from server.jobs import submit,TaskRequest
    from server.code_block_proposals import prompt
    client,user=account();item=entry(client,plan(None,node('notify')));key=uuid4().hex;description='Same description'
    compiled=prompt(description);task_key='block-proposal:'+item['id']+':1:'+hashlib.sha256(key.encode()).hexdigest()
    sent=compiled if transport=='raw' else 'Lumen Ablaufvorschlag '+hashlib.sha256(compiled.encode()).hexdigest()
    with connection(user['id']) as db:
        task=submit(TaskRequest(kind='summary',prompt=sent,idempotency_key=task_key),user,transaction=db)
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
