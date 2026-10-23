"""Mobile small apps use private CAS drafts and the existing isolated document/worker."""
from uuid import UUID, uuid4
import pytest
from psycopg.errors import LockNotAvailable

from server import worker
from server.db import connection
from test_code_project_runs import case, grant_native
from test_code_project_readers import credential


def create(client):
    body={'operation_id':str(uuid4()),'value':{'title':'Lumen Zähler','description':'Ein lokaler Zähler','html':'<button id="counter" onclick="this.textContent=Number(this.textContent)+1">0</button>'}}
    response=client.post('/api/code-library/app-drafts',json=body)
    assert response.status_code==200,response.text
    return response.json(),body


def test_private_mobile_app_draft_preview_and_commit_are_separate(case):
    phone,_,_=credential(case,'mobile',['code','tasks'])
    app,body=create(phone);path='/api/code-library/'+app['id']
    assert phone.post('/api/code-library/app-drafts',json=body).json()['id']==app['id']
    assert phone.get(path).json()['definition']=={}
    draft=phone.get(path+'/app-draft').json()
    preview=phone.get(path+'/document?draft=true')
    assert preview.status_code==200,preview.text
    assert 'sandbox="allow-scripts allow-forms"' in preview.text
    assert 'allow-same-origin' not in preview.text
    assert "connect-src 'none'" in preview.headers['content-security-policy']
    assert 'counter' in preview.text
    assert case[2].get(path+'/app-draft').status_code==404
    assert case[2].get(path+'/document?draft=true').status_code==404
    published=phone.post(path+'/app-commit',json={'revision':1,'draft_revision':draft['revision']})
    assert published.status_code==200,published.text
    assert published.json()['revision']==2
    assert published.json()['definition']['html']==body['value']['html']
    assert phone.post('/api/code-library/app-drafts',json=body).status_code==409
    assert [v['revision'] for v in phone.get(path+'/versions').json()['items']]==[2,1]


def test_mobile_app_draft_keeps_newer_editor_content_and_checks_capability(case):
    phone,user,_=credential(case,'mobile',['code','tasks'])
    app,body=create(phone);path='/api/code-library/'+app['id']
    original=phone.get(path+'/app-draft').json()
    changed={**original,'value':{**original['value'],'html':'<p>Neu</p>'}}
    saved=phone.put(path+'/app-draft',json=changed)
    assert saved.status_code==200,saved.text
    assert phone.put(path+'/app-draft',json=original).status_code==409
    assert phone.post(path+'/app-commit',json={'revision':1,'draft_revision':1}).status_code==409
    assert phone.post('/api/code-library/app-drafts',json=body).status_code==409
    assert phone.get(path+'/app-draft').json()['value']['html']=='<p>Neu</p>'
    grant_native(case[0],user['device_id'],['tasks'])
    assert phone.get(path+'/app-draft').status_code==403
    assert phone.post('/api/code-library/app-drafts',json={**body,'operation_id':str(uuid4())}).status_code==403


def test_mobile_app_change_uses_exact_source_under_code_proof_without_translate(case,monkeypatch):
    phone,user,_=credential(case,'mobile',['code','tasks'])
    app,_=create(phone);path='/api/code-library/'+app['id']
    body={'source':'<p>Nur diese Eingabe</p>','request':'Ergänze einen Knopf','idempotency_key':str(uuid4())}
    response=phone.post(path+'/app-change',json=body)
    assert response.status_code==200,response.text
    assert phone.post(path+'/app-change',json=body).json()['id']==response.json()['id']
    def respond(job,context,check,*args):
        assert context=='' and 'Nur diese Eingabe' in job['prompt'] and not job['tools_enabled']
        check()
        return '{"html":"<p>Geprüfter Vorschlag</p>","changes":["Knopf ergänzt"]}'
    monkeypatch.setattr(worker,'respond',respond)
    worker.execute(UUID(response.json()['id']))
    result=phone.get('/api/tasks/'+response.json()['id'])
    assert result.status_code==200,result.text
    assert result.json()['state']=='completed',result.json().get('error')
    assert phone.get(path).json()['definition']=={}
    with connection() as db:
        assert db.execute('SELECT kind FROM devices WHERE id=%s',(user['device_id'],)).fetchone()['kind']=='mobile'


def test_revoked_mobile_app_change_never_reaches_model(case,monkeypatch):
    phone,user,_=credential(case,'mobile',['code','tasks'])
    app,_=create(phone)
    response=phone.post('/api/code-library/'+app['id']+'/app-change',json={'source':'<p>Exact</p>','request':'Change','idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text
    grant_native(case[0],user['device_id'],['tasks'])
    grant_native(case[0],user['device_id'],['code','tasks'])
    monkeypatch.setattr(worker,'respond',lambda *args:(_ for _ in ()).throw(AssertionError('Revoked grant must not run')))
    worker.execute(UUID(response.json()['id']))
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()['state']=='cancelled'


def test_lost_draft_and_commit_responses_can_be_retried_exactly(case):
    phone,_,_=credential(case,'mobile',['code'])
    app,_=create(phone);path='/api/code-library/'+app['id']
    body=phone.get(path+'/app-draft').json()
    body['value']['html']='<p>Gesicherter Entwurf</p>'
    body['value']['title']='  Lumen Zähler  '
    first=phone.put(path+'/app-draft',json=body)
    assert first.status_code==200,first.text
    assert phone.put(path+'/app-draft',json=body).json()==first.json()
    changed={**body,'value':{**body['value'],'html':'<p>Andere Fassung</p>'}}
    assert phone.put(path+'/app-draft',json=changed).status_code==409
    commit={'revision':body['base_revision'],'draft_revision':first.json()['revision'],'expected_value':body['value']}
    saved=phone.post(path+'/app-commit',json=commit)
    assert saved.status_code==200,saved.text
    replay=phone.post(path+'/app-commit',json=commit)
    assert replay.status_code==200,replay.text
    assert replay.json()['revision']==saved.json()['revision']
    assert phone.post(path+'/app-commit',json={**commit,'expected_value':changed['value']}).status_code==409


@pytest.mark.parametrize('operation',['write','discard','commit'])
def test_app_mutation_holds_device_revision_through_entire_write(case,monkeypatch,operation):
    from server import code_app_drafts
    phone,user,_=credential(case,'mobile',['code'])
    app,_=create(phone);path='/api/code-library/'+app['id'];body=phone.get(path+'/app-draft').json()
    original=code_app_drafts.app
    def guarded(db,*args,**kwargs):
        result=original(db,*args,**kwargs)
        # A concurrent revocation must serialize after this exact operation.
        with pytest.raises(LockNotAvailable),connection() as editor:
            editor.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE NOWAIT',(user['device_id'],))
        return result
    monkeypatch.setattr(code_app_drafts,'app',guarded)
    response=phone.put(path+'/app-draft',json=body) if operation=='write' else phone.request('DELETE',path+'/app-draft',json={'revision':body['revision']}) if operation=='discard' else phone.post(path+'/app-commit',json={'revision':body['base_revision'],'draft_revision':body['revision'],'expected_value':body['value']})
    assert response.status_code==200,response.text


def test_interrupted_creation_is_recovered_without_losing_later_local_text(case):
    phone,user,_=credential(case,'mobile',['code'])
    app,original=create(phone)
    recovery='/api/code-library/app-drafts/'+original['operation_id']
    found=phone.get(recovery)
    assert found.status_code==200 and found.json()['id']==app['id']
    assert case[2].get(recovery).status_code==404
    later={**original,'value':{**original['value'],'html':'<p>Später lokal geschrieben</p>'}}
    assert phone.post('/api/code-library/app-drafts',json=later).status_code==409
    path='/api/code-library/'+found.json()['id']
    remote=phone.get(path+'/app-draft').json()
    edited={**remote,'value':later['value'],'request':'Diese Anweisung bleibt erhalten'}
    written=phone.put(path+'/app-draft',json=edited)
    assert written.status_code==200,written.text
    assert phone.get(path+'/app-draft').json()['request']==edited['request']
    assert phone.get(path+'/app-draft').json()['value']==later['value']
    grant_native(case[0],user['device_id'],['tasks'])
    assert phone.get(recovery).status_code==403


def test_draft_preview_holds_current_code_authority(case,monkeypatch):
    from server import code_library
    phone,user,_=credential(case,'mobile',['code'])
    app,_=create(phone);original=code_library.record
    def guarded(db,*args,**kwargs):
        result=original(db,*args,**kwargs)
        with pytest.raises(LockNotAvailable),connection() as editor:
            editor.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE NOWAIT',(user['device_id'],))
        return result
    monkeypatch.setattr(code_library,'record',guarded)
    response=phone.get('/api/code-library/'+app['id']+'/document?draft=true')
    assert response.status_code==200,response.text
