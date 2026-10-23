from uuid import uuid4
import pytest
from test_auth import account
from test_code_library import make
from server.db import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


@pytest.fixture(autouse=True)
def app_history_storage(isolated_database,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    with connection() as db:db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")


def test_drafts_are_private_separate_durable_and_revision_checked():
    a,_=account();b,_=account();entry=make(a,'app',definition={'html':'<p>Saved</p>'});url='/api/code-library/'+entry['id']
    draft=a.get(url+'/app-draft').json()
    assert draft['revision']==0 and draft['base_revision']==1
    draft['value'].update(title='',html='<p>Draft</p>');draft['request']='Noch unfertig'
    response=a.put(url+'/app-draft',json=draft);assert response.status_code==200,response.text
    stored=response.json();assert a.get(url+'/app-draft').json()==stored
    assert a.get(url).json()['definition']['html']=='<p>Saved</p>'
    preview=url+'/document?draft=true&channel='+uuid4().hex
    response=a.get(preview);assert response.status_code==200
    assert 'allow-same-origin' not in response.text and 'Lumen App' in response.text
    assert b.get(preview).status_code==404
    assert a.get(url+'/document?draft=true&channel=invalid').status_code==422
    assert b.get(url+'/app-draft').status_code==404
    assert b.put(url+'/app-draft',json=stored).status_code==404
    # A lost-response retry of the exact payload acknowledges the saved draft.
    assert a.put(url+'/app-draft',json=draft).json()==stored
    assert a.post(url+'/app-commit',json={'revision':1,'draft_revision':stored['revision']}).status_code==422
    stored['value']['title']='New app';stored=a.put(url+'/app-draft',json=stored).json()
    saved=a.post(url+'/app-commit',json={'revision':1,'draft_revision':stored['revision']});assert saved.status_code==200,saved.text
    assert saved.json()['revision']==2 and saved.json()['definition']['html']=='<p>Draft</p>'
    assert a.get(url+'/app-draft').json()['revision']==0
    stored=a.get(url+'/app-draft').json();stored['request']='Another draft';stored=a.put(url+'/app-draft',json=stored).json()
    updated=a.put(url,json={k:saved.json()[k] for k in ('kind','title','description','definition','project_id','revision')}).json()
    assert a.post(url+'/app-commit',json={'revision':2,'draft_revision':stored['revision']}).status_code==409
    assert a.get(url+'/app-draft').json()==stored
    assert a.request('DELETE',url+'/app-draft',json={'revision':stored['revision']-1}).status_code==409
    assert a.request('DELETE',url+'/app-draft',json={'revision':stored['revision']}).status_code==200
    assert a.get(url+'/app-draft').json()['value']['html']=='<p>Draft</p>'


def test_ai_change_is_bounded_private_idempotent_and_has_no_tools():
    a,user=account();b,_=account();e=make(a,'app');url='/api/code-library/'+e['id']
    request={'source':'<p>Example source</p>','request':'Füge eine Überschrift hinzu','idempotency_key':uuid4().hex}
    response=a.post(url+'/app-change',json=request);assert response.status_code==200,response.text
    task=response.json()
    assert a.post(url+'/app-change',json=request).json()['id']==task['id']
    assert a.post(url+'/app-change',json={**request,'source':'Other'}).status_code==409
    assert b.post(url+'/app-change',json=request).status_code==404
    assert a.post(url+'/app-change',json={**request,'source':'x'*262145}).status_code==422
    with connection() as db:
        row=db.execute('SELECT * FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert row['kind']=='text_transform'
        assert not row['tools_enabled'] and not row['service_refs'] and not row['attachments']
        assert '<p>Example source</p>' in row['prompt'] and 'Füge eine Überschrift hinzu' in row['prompt']
    assert a.get(url).json()['revision']==1
    assert a.get(url).json()['last_task']==task['id']


def test_app_change_worker_uses_only_the_explicit_source(monkeypatch):
    from server import worker,memory_retrieval
    a,_=account();entry=make(a,'app');url='/api/code-library/'+entry['id']
    task=a.post(url+'/app-change',json={'source':'<p>Explicit app</p>','request':'Behalte den Text','idempotency_key':uuid4().hex}).json()
    def forbidden(*args,**kwargs):raise AssertionError('Implicit memory retrieval must not run')
    monkeypatch.setattr(memory_retrieval,'memories',forbidden);monkeypatch.setattr(memory_retrieval,'notes',forbidden)
    def respond(job,context,check,*_):
        assert context=='' and '<p>Explicit app</p>' in job['prompt'];check()
        return '{"html":"<p>Explicit app</p>","changes":["Text erhalten"]}'
    with connection() as db:db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    monkeypatch.setattr(worker,'respond',respond);worker.execute(task['id'])
    result=a.get('/api/tasks/'+task['id']).json();assert result['state']=='completed',result.get('error')
    assert 'Explicit app' in result['result']
