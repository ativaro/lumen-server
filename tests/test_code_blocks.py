import json
from uuid import uuid4
import pytest
from test_auth import account
from server.db import connection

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


def test_real_ai_task_retry_input_and_saved_plan_fence(monkeypatch):
    from server.worker import execute
    a,user=account();entry=make(a,[('manual',''),('ai','Fasse zusammen.'),('notify','')]);url='/api/code-library/'+entry['id']+'/block-runs'
    run=a.post(url,json=dict(revision=1,input='Nur diese Eingabe',idempotency_key=uuid4().hex)).json()
    def step(action='next'):
        nonlocal run
        r=a.post(url+'/'+run['id'],json=dict(revision=run['revision'],action=action));assert r.status_code==200,r.text;run=r.json();return run
    step();step();task=run['value']['steps'][1]['task_id'];assert task
    assert step('pause')['state']=='paused'
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
        t=db.execute('SELECT * FROM tasks WHERE id=%s',(task,)).fetchone();assert t['kind']=='text_transform' and not t['tools_enabled'] and not t['context_ids'] and not t['attachments']
    monkeypatch.setattr('server.worker.respond',lambda *args:'Zusammengefasst')
    monkeypatch.setattr('server.memory_retrieval.notes',lambda *args,**kw:(_ for _ in ()).throw(AssertionError('implicit notes')))
    execute(task);step('resume');step();assert run['value']['text']=='Zusammengefasst';step();assert run['state']=='completed'
    run=a.post(url,json=dict(revision=1,idempotency_key=uuid4().hex)).json()
    payload={k:entry[k] for k in ('kind','title','description','definition','project_id','revision')};payload['title']='Geändert';assert a.put('/api/code-library/'+entry['id'],json=payload).status_code==200
    assert a.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='next')).status_code==409
    step('cancel');assert run['state']=='cancelled'


def test_pdf_limits_and_text_layer():
    import io
    from pypdf import PdfWriter
    from server.resource_text import extract as document_extract
    from fastapi import HTTPException
    writer=PdfWriter();writer.add_blank_page(width=100,height=100);out=io.BytesIO();writer.write(out)
    with pytest.raises(HTTPException):document_extract(out.getvalue(),'pdf')
    with pytest.raises(HTTPException):document_extract(b'not pdf','pdf')


def test_new_common_source_kind_has_explicit_legacy_capability_error():
    from fastapi import HTTPException
    from server.code_block_runs import configured,source
    ref=dict(kind='conversation',id=str(uuid4()),revision=1,mode='reference')
    for operation in (lambda:source(None,ref,None),lambda:configured({'nodes':[{'kind':'read_file','config':json.dumps(ref)}]})):
        with pytest.raises(HTTPException) as failure:operation()
        assert failure.value.status_code==422
        assert 'nur Notizen und Dateien' in failure.value.detail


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
