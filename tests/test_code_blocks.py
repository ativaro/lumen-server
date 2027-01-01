import json
from uuid import uuid4
import pytest
from test_auth import account
from database import connection

pytestmark=pytest.mark.usefixtures('isolated_database')

def make(client,kinds):
    nodes=[dict(id=uuid4().hex,kind=k,title=k,config=c) for k,c in kinds]
    r=client.post('/api/code-library',json=dict(kind='automation',title='Bausteine',definition={'flow':json.dumps(dict(version=2,nodes=nodes))}))
    assert r.status_code==200,r.text
    return r.json()

def test_checkpoint_confirmation_pause_resume_no_duplicate_actions():
    a,user=account();b,_=account();entry=make(a,[('manual',''),('approval',''),('save_note','Ergebnis'),('notify','')]);url='/api/code-library/'+entry['id']+'/block-runs'
    body=dict(revision=1,testing=False,input='Privates Ergebnis',idempotency_key=uuid4().hex)
    r=a.post(url,json=body);assert r.status_code==200,r.text;run=r.json();assert a.post(url,json=body).json()['id']==run['id']
    def step(action='next'):
        nonlocal run
        response=a.post(url+'/'+run['id'],json=dict(revision=run['revision'],action=action));assert response.status_code==200,response.text;run=response.json();return run
    assert b.get(url).status_code==404
    assert b.post(url+'/'+run['id'],json=dict(revision=1,action='next')).status_code==404
    step();assert step()['state']=='waiting_approval'
    assert step('pause')['state']=='paused';assert step('resume')['state']=='running'
    assert step()['state']=='waiting_approval';step('approve');old=run.copy();step()
    assert a.post(url+'/'+run['id'],json=dict(revision=old['revision'],action='next')).status_code==409
    assert step()['state']=='completed'
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Ergebnis'").fetchone()['n']==1
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE source_key LIKE 'code-notify:%%'").fetchone()['n']==1
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE kind='decision' AND NOT resolved").fetchone()['n']==0
    test=a.post(url,json={**body,'testing':True,'idempotency_key':uuid4().hex}).json();run=test
    step();step();step('approve');step();step()
    with connection(user['id']) as db:assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Ergebnis'").fetchone()['n']==1








@pytest.mark.parametrize('ref',[[],None,1,True,'note'])
def test_non_object_source_config_returns_422_without_writes(ref):
    client,user=account();item=make(client,[('manual',''),('read_file',json.dumps(ref)),('notify','')]);base='/api/code-library/'+item['id']
    assert client.post(base+'/block-preview',json={'revision':1}).status_code==422
    assert client.post(base+'/block-runs',json={'revision':1,'idempotency_key':uuid4().hex}).status_code==422
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM code_block_runs').fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM documents').fetchone()['n']==0


def test_pdf_source_real_output_and_shared_project_fence(monkeypatch,tmp_path):
    import io
    from pypdf import PdfWriter
    from pypdf.generic import NameObject,DictionaryObject,DecodedStreamObject
    from test_projects import collection,create
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    a,user=account();b,reader=account()
    with connection() as db:db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    writer=PdfWriter();page=writer.add_blank_page(width=300,height=300);font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')});page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})});stream=DecodedStreamObject();stream.set_data(b'BT /F1 12 Tf 30 150 Td (Invoice 42) Tj ET');page[NameObject('/Contents')]=writer._add_object(stream);out=io.BytesIO();writer.write(out)
    r=a.post('/api/files',files={'file':('invoice.pdf',out.getvalue(),'application/pdf')});assert r.status_code==200,r.text;f=r.json();ref=dict(kind='file',id=f['id'],revision=f['version'],mode='reference')
    project=collection(a)['id'];initiative=create(a,project,project,'Ziel')
    entry=make(a,[('manual',''),('read_file',json.dumps(ref)),('if_pdf',''),('save_file','result.txt'),('create_task',json.dumps(dict(project_id=project,parent_id=initiative['id']))),('notify','')]);url='/api/code-library/'+entry['id']+'/block-runs'
    r=a.post(url,json=dict(revision=1,testing=False,idempotency_key=uuid4().hex));assert r.status_code==200,r.text;run=r.json()
    def step():
        nonlocal run
        r=a.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='next'));assert r.status_code==200,r.text;run=r.json();return run
    step();step();assert 'Invoice 42' in run['value']['text'];step();step()
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,reader['id']))
    assert step()['state']=='failed';assert 'Projektmitglieder' in run['value']['steps'][4]['error']
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) AS n FROM files WHERE name='result.txt'").fetchone()['n']==1
        assert db.execute("SELECT count(*) AS n FROM project_items WHERE kind='manual'").fetchone()['n']==0
    with connection() as db:db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(project,reader['id']))
    response=a.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='resume'));assert response.status_code==200;run=response.json();step();step();assert run['state']=='completed'
    with connection(user['id']) as db:assert db.execute("SELECT notes FROM project_items WHERE kind='manual'").fetchone()['notes'].strip()=='Invoice 42'
    # Revisions and revoked source rights stop new processing, even with a stored config.
    with connection() as db:db.execute('UPDATE files SET version=version+1 WHERE id=%s',(f['id'],))
    assert a.post(url,json=dict(revision=1,idempotency_key=uuid4().hex)).status_code==409


def test_a_model_step_that_waits_says_why_in_the_run():
    client,user=account();entry=make(client,[('manual',''),('ai','Fasse zusammen'),('notify','')]);url='/api/code-library/'+entry['id']+'/block-runs'
    run=client.post(url,json=dict(revision=1,testing=False,input='Text',idempotency_key=uuid4().hex)).json()
    def step():
        nonlocal run
        response=client.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='next'));assert response.status_code==200,response.text;run=response.json();return run
    step();assert step()['state']=='running' and 'step_task' not in run
    child=run['value']['steps'][1]['task_id'];note=dict(state='waiting',until='2026-12-26T12:00:00Z',quote='Overloaded')
    with connection() as db:db.execute("UPDATE tasks SET state='running',engine_trace=%s WHERE id=%s",(json.dumps(dict(provider=note)),child))
    assert step()['step_task']==dict(state='running',engine_trace=dict(provider=note))
    assert client.get(url).json()[0]['step_task']['engine_trace']['provider']==note

def test_no_caller_chooses_the_key_of_a_project_tasks_run():
    a,_=account();entry=make(a,[('manual',''),('save_note','Ergebnis')]);url='/api/code-library/'+entry['id']+'/block-runs'
    assert a.post(url,json=dict(revision=1,testing=False,idempotency_key=f'pt:{uuid4()}:{uuid4()}')).status_code==422
    assert a.post(url,json=dict(revision=1,testing=False,idempotency_key=uuid4().hex)).status_code==200
