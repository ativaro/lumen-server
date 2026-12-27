"""Exact project source reads must survive cache hits without retaining revoked authority."""
from uuid import uuid4

import pytest

from database import connection
from file_fixtures import immutable_file
from test_auth import account
from test_projects import collection
from test_rust_api import auth, rust_server as rust_server
from test_rust_document_read import reader as reader, ready as ready, environment as environment


def link(owner, project, kind, identity):
    root='/api/project-collections/'+project
    revision=owner.get(root).json()['project']['revision']
    owner.post(root+'/links',json={'revision':revision,'kind':kind,'resource_id':str(identity)}).raise_for_status()


def test_source_decoder_uses_separate_scratch_not_persistent_data(reader):
    import os
    from pathlib import Path
    from document_fixtures import pdf
    rust,_,_,context=reader
    owner,user=context['owner'],context['user']
    # The persistent volume cannot host parser jobs; the dedicated scratch is available.
    data=Path(os.environ['LUMEN_DATA']);data.mkdir(parents=True,exist_ok=True)
    (data/'document-jobs').write_text('not a processing directory')
    project=collection(owner)['id']
    source=immutable_file(uuid4(),user['data_owner'],user,'Independent.pdf',pdf('Source evidence 3719'))
    link(owner,project,'file',source['id'])
    result=rust.post('/api/project-collections/'+project+'/source-preview',headers=auth(owner),json={'kind':'file','id':str(source['id']),'revision':1})
    assert result.status_code==200,result.text
    assert '3719' in result.json()['text']
    assert list(context['scratch'].iterdir())==[]


def test_native_project_note_and_file_preview_rechecks_scope(reader):
    rust_server,_,_,context=reader
    owner,user=context['owner'],context['user']
    other,_=account()
    project=collection(owner)['id']
    note=owner.post('/api/documents',json={'title':'Exact note','body':'A scoped source.','ai_allowed':True}).json()
    file=immutable_file(uuid4(),user['data_owner'],user,'source.txt',b'An exact file source.','text/plain')
    outside=owner.post('/api/documents',json={'title':'Outside','body':'Must remain outside.','ai_allowed':True}).json()
    for kind,identity in [('note',note['id']),('file',file['id'])]:
        link(owner,project,kind,identity)
    path='/api/project-collections/'+project+'/source-preview'
    for kind,source in [('note',note),('file',file)]:
        payload={'kind':kind,'id':str(source['id']),'revision':source.get('revision',source.get('version'))}
        expected=owner.post(path,json=payload)
        actual=rust_server.post(path,headers=auth(owner),json=payload)
        assert actual.status_code==expected.status_code==200,actual.text
        assert actual.json()==expected.json()
        cached=rust_server.post(path,headers=auth(owner),json=payload)
        assert cached.json()==actual.json()
        denied=rust_server.post(path,headers=auth(other),json=payload)
        assert denied.status_code==404
    outside_read=rust_server.post(path,headers=auth(owner),json={'kind':'note','id':outside['id'],'revision':outside['revision']})
    assert outside_read.status_code==403
    stale=rust_server.post(path,headers=auth(owner),json={'kind':'note','id':note['id'],'revision':note['revision']+1})
    assert stale.status_code==409
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false,ai_override=false WHERE id=%s',(note['id'],))
        db.execute('UPDATE files SET trashed=true WHERE id=%s',(file['id'],))
    for kind,source in [('note',note),('file',file)]:
        result=rust_server.post(path,headers=auth(owner),json={'kind':kind,'id':str(source['id']),'revision':source.get('revision',source.get('version'))})
        assert result.status_code in (403,404)
        assert 'A scoped source.' not in result.text and 'An exact file source.' not in result.text


def test_native_project_conversation_preview_keeps_provenance(reader):
    rust,_,_,context=reader
    owner,user=context['owner'],context['user']
    project=collection(owner)['id']
    task=uuid4()
    with connection() as db:
        row=db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,result,kind,state,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,'Previous analysis','Question','Answer','assistant','completed',%s,'fixture',%s) RETURNING context_revision",(task,user['data_owner'],user['id'],str(task),task)).fetchone()
    link(owner,project,'conversation',task)
    path='/api/project-collections/'+project+'/source-preview'
    payload={'id':str(task),'kind':'conversation','revision':row['context_revision']}
    actual=rust.post(path,headers=auth(owner),json=payload)
    expected=owner.post(path,json=payload)
    assert actual.status_code==expected.status_code==200,actual.text
    assert actual.json()==expected.json()
    assert actual.json()['provenance']['previous_ai_analysis']


def test_source_revoked_during_decode_is_not_published(ready,monkeypatch,request,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic,sleep
    from native_tool import reader_launcher
    owner,user=ready['owner'],ready['user']
    project=collection(owner)['id']
    file=immutable_file(uuid4(),user['data_owner'],user,'delayed.txt',b'Never publish after revoke.','text/plain')
    link(owner,project,'file',file['id'])
    entered,release=tmp_path/'entered',tmp_path/'release'
    barrier=reader_launcher(tmp_path/'barrier.py',before='import time\nfrom pathlib import Path\n'
        'assert not any(k.startswith("LUMEN_") for k in os.environ)\n'
        +f'Path({str(entered)!r}).write_text("ready")\n'
        +f'while not Path({str(release)!r}).exists():time.sleep(.01)')
    monkeypatch.setenv('LUMEN_READER_SANDBOX',str(barrier))
    rust=request.getfixturevalue('rust_server')
    owner.get('/api/me').raise_for_status()  # Apply the new launcher to the already-started owner.
    path='/api/project-collections/'+project+'/source-preview'
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(rust.post,path,headers=auth(owner),json={'kind':'file','id':str(file['id']),'revision':file['version']},timeout=20)
        try:
            deadline=monotonic()+5
            while not entered.exists() and monotonic()<deadline:
                sleep(.01)
            assert entered.exists(),'Decoder not started'
            with connection() as db:
                db.execute("DELETE FROM project_collection_links WHERE project_id=%s AND kind='file'",(project,))
        finally:
            release.touch()
        result=pending.result(timeout=10)
    assert result.status_code==403,result.text
    assert 'Never publish after revoke.' not in result.text


@pytest.mark.parametrize('kind',['pdf','docx','xlsx'])
def test_project_actual_document_formats_use_the_common_reader(reader,kind):
    from test_reader_office import documents
    from document_fixtures import pdf
    rust,_,_,context=reader
    owner,user=context['owner'],context['user']
    project=collection(owner)['id']
    raw=pdf() if kind=='pdf' else documents()[kind]
    file=immutable_file(uuid4(),user['data_owner'],user,'Source.'+kind,raw)
    link(owner,project,'file',file['id'])
    path='/api/project-collections/'+project+'/source-preview'
    body={'kind':'file','id':str(file['id']),'revision':1}
    expected=owner.post(path,json=body)
    actual=rust.post(path,headers=auth(owner),json=body,timeout=30)
    assert actual.status_code==expected.status_code==200,actual.text
    assert actual.json()==expected.json()
    assert actual.json()['provenance']['sha256']==file['sha256']
    assert owner.get('/api/files/'+str(file['id'])+'/content').content==raw


def test_project_encrypted_pdf_reports_reader_error_without_source_data(reader):
    from document_fixtures import pdf
    rust,_,_,context=reader
    owner,user=context['owner'],context['user']
    project=collection(owner)['id']
    file=immutable_file(uuid4(),user['data_owner'],user,'Locked.pdf',pdf(password='test-only-password'))
    link(owner,project,'file',file['id'])
    actual=rust.post('/api/project-collections/'+project+'/source-preview',headers=auth(owner),json={'kind':'file','id':str(file['id']),'revision':1},timeout=30)
    assert actual.status_code==422,actual.text
    assert actual.headers['x-lumen-document-error']=='password_required'
    assert 'test-only-password' not in actual.text


def test_native_item_file_copy_preserves_evidence_and_failed_root_edit_is_atomic(reader):
    from test_projects import create as planned
    rust,_,_,context=reader
    owner,user=context['owner'],context['user']
    project=collection(owner)['id']
    section=planned(owner,project,project,'Files')
    item=planned(owner,project,section['id'],'Step','manual')
    source=immutable_file(uuid4(),user['data_owner'],user,'Material.txt',b'Explicit file contents','text/plain')
    ref={'kind':'file','id':str(source['id']),'revision':source['version'],'mode':'copy'}
    path='/api/projects/'+project+'/items/'+item['id']
    expected=owner.put(path,json={**item,'attachments':[ref]})
    assert expected.status_code==200,expected.text
    current=expected.json()
    # Resetting then reattaching exercises native preparation, independently of the reference path.
    cleared=owner.put(path,json={**current,'attachments':[]}).json()
    actual=rust.put(path,headers=auth(owner),json={**cleared,'attachments':[ref]})
    assert actual.status_code==200,actual.text
    assert actual.json()['attachments']==expected.json()['attachments']
    assert actual.json()['attachments'][0]['evidence']['sha256']==source['sha256']
    assert 'Explicit file contents' not in actual.text
    empty=collection(owner)['id']
    root=owner.get('/api/projects/'+empty).json()['project']
    # More than a request to the server takes; a length of its own the copy has not.
    long=immutable_file(uuid4(),user['data_owner'],user,'Long.txt',b'x'*(9*1024*1024),'text/plain')
    ref={'kind':'file','id':str(long['id']),'revision':long['version'],'mode':'copy'}
    rejected=rust.put('/api/projects/'+empty+'/items/'+empty,headers=auth(owner),json={**root,'attachments':[ref]})
    assert rejected.status_code==413,rejected.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM project_items WHERE project_id=%s',(empty,)).fetchone()['n']==0
    assert owner.get('/api/projects/'+empty).json()['project']==root
