import json
from uuid import uuid4
import pytest
from server.db import connection
from test_code_project_runs import case


def request(entry, repo, **extra):
    return dict(input='Fix the Python example.',revision=entry['revision'],repo_revision=repo['revision'],idempotency_key=uuid4().hex,**extra)


def test_capability_defaults_off_and_does_not_enqueue_or_touch_storage(case,monkeypatch):
    from server import code_project_api as coding
    a,user,_,_,entry,repo=case;monkeypatch.delenv('LUMEN_CODING_ENABLED',raising=False)
    capability=a.get('/api/code-library/coding/capabilities').json()
    assert capability['profile']=='python-v1' and capability['sources_enabled'] is False and capability['execution_available'] is False
    monkeypatch.setattr(coding.snapshots,'store',lambda *a:pytest.fail('Storage must not be touched'))
    assert a.put('/api/code-library/'+entry['id']+'/source',json={'revision':1,'files':{'main.py':'not saved'}}).status_code==503
    assert a.post('/api/code-library/'+entry['id']+'/runs',json=request(entry,repo)).status_code==503
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==0
    # Previously saved source remains readable while execution is disabled.
    assert a.get('/api/code-library/'+entry['id']+'/source?revision=1').json()['files']['main.py']=='value=1\n'


def test_source_initialization_is_private_revision_bound_and_strict(case,monkeypatch):
    a,user,b,_,_,_=case;monkeypatch.setenv('LUMEN_CODING_ENABLED','true')
    entry=a.post('/api/code-library',json=dict(kind='code',title='Own Python files',definition={})).json()
    url='/api/code-library/'+entry['id']+'/source'
    body=dict(revision=entry['revision'],files={'main.py':'value=1\n','tests/test_value.py':'synthetic\n'})
    assert b.put(url,json=body).status_code==404
    for field in ('owner_id','run_id','generation','directory'):
        assert a.put(url,json={**body,field:'forged'}).status_code==422
    assert a.put(url,json={**body,'revision':entry['revision']+1}).status_code==409
    saved=a.put(url,json=body);assert saved.status_code==200,saved.text
    assert saved.json()['repo_revision']==1 and 'storage_target' not in saved.text and 'object_key' not in saved.text
    assert b.get(url+'?revision=1').status_code==404
    assert a.get(url+'?revision=2').status_code==409
    assert a.get(url+'?revision=1&repo_revision=2').status_code==409
    assert a.get(url+'?revision=1').json()['files']==body['files']
    assert a.put(url,json=body).status_code==409
    csrf=a.headers.pop('X-Lumen-CSRF')
    assert a.put(url,json=body).status_code==403
    a.headers['X-Lumen-CSRF']=csrf


def test_enabled_flag_cannot_queue_to_unwired_worker(case,monkeypatch):
    a,user,_,_,entry,repo=case;monkeypatch.setenv('LUMEN_CODING_ENABLED','true')
    response=a.post('/api/code-library/'+entry['id']+'/runs',json=request(entry,repo))
    assert response.status_code==503 and 'angebunden' in response.text
    with connection() as db:
        assert db.execute('SELECT 1 FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone() is None
        assert db.execute('SELECT 1 FROM outbox o JOIN tasks t ON t.id=o.task_id WHERE t.actor_id=%s',(user['id'],)).fetchone() is None


def test_run_does_not_lock_entry_before_device_grants(case,monkeypatch):
    from server import code_project_api as coding
    a,user,_,_,entry,repo=case;original=coding.start
    def start(db,identity,body,user):
        # A concurrent grant check must not wait behind an Entry lock from the route.
        with connection(user['id']) as other:
            other.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE NOWAIT',(identity,)).fetchone()
        return original(db,identity,body,user)
    monkeypatch.setattr(coding,'start',start)
    assert a.post('/api/code-library/'+entry['id']+'/runs',json=request(entry,repo)).status_code==503


@pytest.mark.parametrize('status',[503,507])
def test_source_storage_failure_never_falls_back_or_creates_a_job(case,monkeypatch,status):
    from server import code_project_api as coding
    from fastapi import HTTPException
    a,user,_,_,_,_=case;monkeypatch.setenv('LUMEN_CODING_ENABLED','true')
    item=a.post('/api/code-library',json=dict(kind='code',title='Unavailable source',definition={})).json()
    def unavailable(*args):raise HTTPException(status,'Synthetic unavailable storage')
    monkeypatch.setattr(coding.snapshots,'store',unavailable)
    r=a.put('/api/code-library/'+item['id']+'/source',json={'revision':1,'files':{'main.py':'synthetic'}})
    assert r.status_code==status
    with connection() as db:
        assert db.execute('SELECT 1 FROM code_project_repos WHERE entry_id=%s',(item['id'],)).fetchone() is None
        assert db.execute('SELECT 1 FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone() is None


def test_source_transport_is_bounded_before_json_decode(case):
    from server.code_project_storage import MAX_TOTAL
    a,_,_,_,entry,_=case
    response=a.put('/api/code-library/'+entry['id']+'/source',content=b' '*(MAX_TOTAL+4097),headers={'Content-Type':'application/json'})
    assert response.status_code==413


def test_prepared_run_contract_only_queues_with_injected_test_gate(case,monkeypatch):
    from server import code_project_api as coding
    a,user,b,_,entry,repo=case;monkeypatch.setenv('LUMEN_CODING_ENABLED','true')
    # An isolated API contract test, not an execution/runtime qualification.
    monkeypatch.setattr(coding,'require_execution',lambda:None)
    url='/api/code-library/'+entry['id']+'/runs';body=request(entry,repo)
    assert b.post(url,json=body).status_code==404
    for field in ('owner_id','run_id','generation'):
        assert a.post(url,json={**body,field:'forged'}).status_code==422
    for extra in ({'target':'not-server'},{'parent_id':str(uuid4())},{'service_ids':[str(uuid4())]},{'context_ids':[str(uuid4())]}):
        assert a.post(url,json={**body,**extra}).status_code==422
    first=a.post(url,json=body);assert first.status_code==200,first.text
    assert a.post(url,json=body).json()['id']==first.json()['id']
    assert a.post(url,json={**body,'input':'Different intent'}).status_code==409
    with connection() as db:
        task=db.execute('SELECT * FROM tasks WHERE id=%s',(first.json()['id'],)).fetchone()
        assert task['tools_enabled'] is False
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s',(task['id'],)).fetchone()['n']==1
        assert db.execute('SELECT * FROM code_project_runs WHERE task_id=%s',(task['id'],)).fetchone()['owner_id']==user['id']
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
    assert a.post('/api/tasks/'+first.json()['id']+'/rerun',json={'revision':1,'request_id':str(uuid4())}).status_code==409
    assert a.post('/api/tasks/'+first.json()['id']+'/handoff',json={'revision':1,'target':str(uuid4()),'checkpoint':'Synthetic checkpoint','idempotency_key':uuid4().hex}).status_code==409


def test_mobile_sources_require_code_and_run_requires_tasks(case,monkeypatch):
    from test_mobile_scopes import paired_mobile
    from server import code_project_api as coding
    owner,user,mobile,device=paired_mobile();monkeypatch.setenv('LUMEN_CODING_ENABLED','true')
    entry=owner.post('/api/code-library',json=dict(kind='code',title='Mobile own files',definition={})).json()
    url='/api/code-library/'+entry['id'];source=dict(revision=1,files={'main.py':'value=1\n'})
    path='/api/devices/'+device+'/data-access'
    def grant(areas):
        r=owner.put(path,json={'areas':areas,'revision':owner.get(path).json()['revision']});assert r.status_code==200,r.text
    grant(['tasks']);assert mobile.put(url+'/source',json=source).status_code==403
    grant(['code']);saved=mobile.put(url+'/source',json=source);assert saved.status_code==200,saved.text
    assert mobile.get(url+'/source?revision=1').status_code==200
    monkeypatch.setattr(coding,'require_execution',lambda:None)
    assert mobile.post(url+'/runs',json=request(entry,{'revision':1})).status_code==403
    grant(['code','tasks']);r=mobile.post(url+'/runs',json=request(entry,{'revision':1}));assert r.status_code==200,r.text
    from server.code_project_runs import guard
    with connection() as db:db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s",(r.json()['id'],))
    grant(['tasks'])
    from fastapi import HTTPException
    with connection(user['id']) as db:
        with pytest.raises(HTTPException):guard(db,r.json()['id'],1)
    assert mobile.get(url+'/source?revision=1').status_code==403
