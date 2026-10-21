"""Synthetic receipt contracts; these tests do not qualify a model or worker."""
import hashlib
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server.db import connection
from server import code_project_storage as snapshots
from test_code_project_runs import case, start, running, native_run

FILES={'main.py':'value=2\n'}


def receipts(run,files=FILES,exit_code=0):
    after=hashlib.sha256(snapshots.encode(files)).hexdigest()
    def receipt(operation,code):
        output='Synthetic contract receipt: '+operation
        return dict(operation=operation,exit_code=code,output=output,output_sha256=hashlib.sha256(output.encode()).hexdigest(),
                    before_sha256=run['base_snapshot']['sha256'],after_sha256=after,duration_ms=1,profile='coding-offline-single-process/1')
    return receipt('diff',int(after!=run['base_snapshot']['sha256'])),receipt('test_python',exit_code)


def finalize(case,run,files=FILES,exit_code=0,**changes):
    from server.code_project_results import finalize as save
    diff,test=receipts(run,files,exit_code)
    with connection(case[1]['id']) as db:
        return save(db,run['task_id'],run['generation'],files,changes.get('diff',diff),changes.get('test',test))


@pytest.mark.parametrize('exit_code,state,revision',[(0,'completed',2),(1,'failed',1)])
def test_manifest_candidate_task_and_head_are_consistent(case,exit_code,state,revision):
    a,user,b,_,entry,repo=case;run=start(case);running(run)
    saved=finalize(case,run,exit_code=exit_code);artifact=saved['artifact_id']
    assert finalize(case,run,exit_code=exit_code)==saved
    with connection(user['id']) as db:
        task=db.execute('SELECT * FROM tasks WHERE id=%s',(run['task_id'],)).fetchone()
        stored=db.execute('SELECT * FROM code_project_runs WHERE id=%s',(run['id'],)).fetchone()
        head=db.execute('SELECT * FROM code_project_repos WHERE entry_id=%s',(entry['id'],)).fetchone()
        assert task['state']==stored['state']==state and str(task['artifact_id'])==artifact
        assert head['revision']==revision
        assert snapshots.load(stored['result_snapshot'])==FILES
        assert snapshots.load(head['snapshot'])==(FILES if exit_code==0 else {'main.py':'value=1\n'})
        assert db.execute('SELECT count(*) n FROM files WHERE id=%s',(artifact,)).fetchone()['n']==1
    with connection() as db:
        assert db.execute('SELECT header FROM storage_objects WHERE key=%s',(artifact,)).fetchone()['header'] is not None
    path='/api/code-library/'+entry['id']+'/coding-result?revision=1'
    response=a.get(path);assert response.status_code==200,response.text
    assert response.json()['files']==FILES and response.json()['manifest']['state']==state
    assert response.json()['manifest']['result_repo_revision']==revision
    assert 'storage_target' not in response.text and 'object_key' not in response.text
    assert b.get(path).status_code==404 and b.get('/api/files/'+artifact+'/content').status_code==404
    assert a.get('/api/files/'+artifact+'/content').json()==saved['manifest']
    assert a.get(path.replace('revision=1','revision=2')).status_code==409
    with pytest.raises(HTTPException) as error:finalize(case,run,{'main.py':'different'})
    assert error.value.status_code==409


@pytest.mark.parametrize('field,value',[('before_sha256','0'*64),('after_sha256','0'*64),('output_sha256','0'*64),('duration_ms',True),('profile','forged'),('exit_code',0)])
def test_unverified_receipt_never_publishes(case,field,value):
    _,user,_,_,entry,_=case;run=start(case);running(run);diff,test=receipts(run);diff[field]=value
    with pytest.raises(HTTPException) as error:finalize(case,run,diff=diff)
    assert error.value.status_code==409
    with connection(user['id']) as db:
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s',(entry['id'],)).fetchone()['revision']==1
        assert db.execute('SELECT artifact_id FROM tasks WHERE id=%s',(run['task_id'],)).fetchone()['artifact_id'] is None


@pytest.mark.parametrize('status',[503,507])
def test_manifest_failure_rolls_back_prepared_head_and_task_even_if_caught(case,monkeypatch,status):
    from server import files
    from server.code_project_results import artifact_id, finalize as save
    _,user,_,_,entry,_=case;run=start(case);running(run);diff,test=receipts(run)
    original=files.Objects.put
    def put(self,key,source,**kwargs):
        if key==str(artifact_id(run)):
            raise HTTPException(status,'Synthetic manifest storage failure')
        return original(self,key,source,**kwargs)
    monkeypatch.setattr(files.Objects,'put',put)
    with connection(user['id']) as db:
        with pytest.raises(HTTPException) as error:save(db,run['task_id'],run['generation'],FILES,diff,test)
        assert error.value.status_code==status
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s',(entry['id'],)).fetchone()['revision']==1
        assert db.execute('SELECT state,artifact_id FROM tasks WHERE id=%s',(run['task_id'],)).fetchone()==dict(state='running',artifact_id=None)
        assert db.execute('SELECT state,result_snapshot FROM code_project_runs WHERE id=%s',(run['id'],)).fetchone()==dict(state='queued',result_snapshot=None)
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==0


@pytest.mark.parametrize('change',["state='cancelled'","generation=generation+1","lease_until=now()-interval '1 second'"])
def test_revoked_generation_or_lease_cannot_publish(case,change):
    run=start(case);running(run)
    with connection() as db:db.execute('UPDATE tasks SET '+change+' WHERE id=%s',(run['task_id'],))
    with pytest.raises(HTTPException):finalize(case,run)
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==0
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s',(case[4]['id'],)).fetchone()['revision']==1


def test_caller_rollback_does_not_publish_and_retry_is_exact(case):
    from server.code_project_results import finalize as save
    run=start(case);running(run);diff,test=receipts(run)
    with pytest.raises(RuntimeError):
        with connection(case[1]['id']) as db:
            save(db,run['task_id'],run['generation'],FILES,diff,test)
            raise RuntimeError('Synthetic caller rollback')
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==0
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(run['task_id'],)).fetchone()['state']=='running'
    assert finalize(case,run)['manifest']['state']=='completed'


def test_mobile_result_and_bound_file_require_code_and_artifacts_only(case):
    from test_mobile_scopes import paired_mobile
    a,user,mobile,device=paired_mobile()
    entry=a.post('/api/code-library',json=dict(kind='code',title='Mobile result',definition={})).json()
    from server import code_project_runs as runs
    with connection(user['id']) as db:repo=runs.initialize(db,entry['id'],user,{'main.py':'value=1\n'},entry_revision=1)
    local=(a,user,None,None,entry,repo);run=start(local);running(run);saved=finalize(local,run)
    result='/api/code-library/'+entry['id']+'/coding-result?revision=1';file='/api/files/'+saved['artifact_id']+'/content'
    access='/api/devices/'+device+'/data-access'
    def grant(areas):
        r=a.put(access,json={'areas':areas,'revision':a.get(access).json()['revision']});assert r.status_code==200,r.text
    for areas in (['code'],['artifacts'],['tasks','artifacts']):
        grant(areas)
        assert mobile.get(result).status_code==403
        assert mobile.get(file).status_code==403
    grant(['code','artifacts'])
    assert mobile.get(result).status_code==200 and mobile.get(file).status_code==200
    grant(['artifacts'])
    assert mobile.get(file).status_code==403


def test_manifest_binding_checks_private_owner_even_with_legacy_membership(case):
    a,user,b,foreign,entry,_=case;run=start(case);running(run);saved=finalize(case,run)
    with connection() as db:
        db.execute("INSERT INTO memberships(workspace_id,user_id,role) VALUES(%s,%s,'reader')",(user['workspace_id'],foreign['id']))
    assert b.get('/api/files/'+saved['artifact_id']).status_code==404
    assert b.get('/api/files/'+saved['artifact_id']+'/content').status_code==404


def test_test_receipt_must_match_final_files_and_cannot_smuggle_identity(case):
    run=start(case);running(run);diff,test=receipts(run)
    test['after_sha256']='0'*64
    with pytest.raises(HTTPException):finalize(case,run,test=test)
    diff,test=receipts(run);test['owner_id']=str(uuid4())
    with pytest.raises(HTTPException):finalize(case,run,test=test)


def test_preseeded_file_id_cannot_impersonate_a_result(case):
    from server.files import immutable_file
    from server.code_project_results import artifact_id
    _,user,_,_,entry,_=case;run=start(case);running(run)
    immutable_file(artifact_id(run),user['workspace_id'],user,'Not a manifest',b'Synthetic body',purpose='context')
    with pytest.raises(HTTPException):finalize(case,run)
    with connection() as db:
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s',(entry['id'],)).fetchone()['revision']==1


@pytest.mark.parametrize('change',['lease','account'])
def test_final_fence_after_manifest_storage_rolls_back_publication(case,monkeypatch,change):
    from server import files
    original=files.immutable_file;run=start(case);running(run)
    def store(*args,**kwargs):
        row=original(*args,**kwargs)
        if change=='lease':kwargs['transaction'].execute("UPDATE tasks SET lease_until=clock_timestamp()-interval '1 second' WHERE id=%s",(run['task_id'],))
        else:
            with connection() as db:db.execute('UPDATE users SET active=false WHERE id=%s',(case[1]['id'],))
        return row
    monkeypatch.setattr(files,'immutable_file',store)
    with pytest.raises(HTTPException):finalize(case,run)
    with connection() as db:
        assert db.execute('SELECT state,artifact_id FROM tasks WHERE id=%s',(run['task_id'],)).fetchone()==dict(state='running',artifact_id=None)
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s',(case[4]['id'],)).fetchone()['revision']==1
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==0


def test_originating_mobile_grants_are_checked_on_finalize_and_replay(case):
    from test_mobile_scopes import paired_mobile
    from server import code_project_runs as runs
    a,user,_,device=paired_mobile()
    entry=a.post('/api/code-library',json=dict(kind='code',title='Bound mobile run',definition={})).json()
    with connection(user['id']) as db:repo=runs.initialize(db,entry['id'],user,{'main.py':'value=1\n'},entry_revision=1)
    mobile_user={**user,'device_id':device,'device_kind':'mobile'}
    local=(a,mobile_user,None,None,entry,repo);run=start(local);running(run)
    path='/api/devices/'+device+'/data-access'
    def grant(areas):
        r=a.put(path,json={'areas':areas,'revision':a.get(path).json()['revision']});assert r.status_code==200,r.text
    grant(['code','tasks'])
    with pytest.raises(HTTPException) as error:finalize(local,run)
    assert error.value.status_code==403
    grant(['code','tasks','artifacts']);saved=finalize(local,run)
    grant(['code','tasks'])
    with pytest.raises(HTTPException) as error:finalize(local,run)
    assert error.value.status_code==403
    assert a.get('/api/files/'+saved['artifact_id']+'/content').status_code==200


@pytest.mark.parametrize('change',["purpose='user'","mime='application/json'","sha256=repeat('0',64)"])
def test_result_readback_verifies_manifest_metadata(case,change):
    a,_,_,_,entry,_=case;run=start(case);running(run);saved=finalize(case,run)
    with connection() as db:db.execute('UPDATE files SET '+change+' WHERE id=%s',(saved['artifact_id'],))
    assert a.get('/api/code-library/'+entry['id']+'/coding-result?revision=1').status_code==409


def test_result_readback_keeps_pinned_revision_after_entry_edit(case):
    a,_,_,_,entry,_=case;run=start(case);running(run);finalize(case,run)
    body={key:entry[key] for key in ('kind','title','description','definition','project_id','revision')}
    edited=a.put('/api/code-library/'+entry['id'],json={**body,'title':'Renamed entry'})
    assert edited.status_code==200,edited.text
    response=a.get('/api/code-library/'+entry['id']+'/coding-result?revision='+str(edited.json()['revision']))
    assert response.status_code==200 and response.json()['manifest']['entry_revision']==run['entry_revision']


def test_native_device_without_code_grant_cannot_read_bound_manifest_but_can_read_ordinary_file(case):
    from server.files import file_record,immutable_file
    a,user,_,_,_,_=case;run=start(case);running(run);saved=finalize(case,run)
    device=a.post('/api/devices',json={'name':'Synthetic limited device','capabilities':['artifacts','tasks']}).json()
    limited={'id':user['id'],'device_id':device['id']}
    ordinary=immutable_file(uuid4(),user['workspace_id'],user,'Ordinary context',b'Synthetic ordinary body',purpose='context')
    assert file_record(ordinary['id'],limited)['id']==ordinary['id']
    with pytest.raises(HTTPException) as error:file_record(saved['artifact_id'],limited)
    assert error.value.status_code==403


@pytest.mark.parametrize('loss', ['code', 'tasks', 'artifacts', 'revoked'])
@pytest.mark.parametrize('replay', [False, True])
def test_native_original_publication_and_exact_replay_keep_all_three_grants(native_run, loss, replay):
    from test_code_project_runs import grant_native

    local, device, run = native_run
    if replay:
        saved = finalize(local, run)
        assert finalize(local, run) == saved
    if loss == 'revoked':
        with connection() as db:
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    else:
        grant_native(local[0], device['id'], [area for area in ['code', 'tasks', 'artifacts'] if area != loss])
    with pytest.raises(HTTPException) as denied:
        finalize(local, run)
    assert denied.value.status_code == 403


def test_native_code_tasks_guard_is_not_artifact_publication_authority(native_run):
    from server import code_project_runs as runs
    from test_code_project_runs import grant_native

    local, device, run = native_run
    grant_native(local[0], device['id'], ['code', 'tasks'])
    with connection(local[1]['id']) as db:
        assert runs.guard(db, run['task_id'], run['generation'])['id'] == run['id']
    with pytest.raises(HTTPException) as denied:
        finalize(local, run)
    assert denied.value.status_code == 403
    grant_native(local[0], device['id'], ['code', 'tasks', 'artifacts'])
    saved = finalize(local, run)
    assert finalize(local, run) == saved


@pytest.mark.parametrize('replay', [False, True])
def test_native_publication_origin_tuple_cannot_change_during_task_wait(native_run, replay):
    from concurrent.futures import ThreadPoolExecutor
    from test_code_project_runs import wait_origin_lock

    local, device, run = native_run
    if replay:
        finalize(local, run)

    def attempt():
        try:
            finalize(local, run)
            return 200
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (run['task_id'],))
            pending = pool.submit(attempt)
            wait_origin_lock(blocker.info.backend_pid, pending)
            blocker.execute('UPDATE tasks SET tool_device_id=NULL WHERE id=%s', (run['task_id'],))
        assert pending.result(timeout=8) == 409


def test_native_exact_replay_holds_publication_locks_and_current_reader_stays_separate(native_run):
    from concurrent.futures import ThreadPoolExecutor
    from server.code_project_results import finalize as save
    from test_code_project_runs import grant_native, wait_origin_lock
    from test_mobile_login import phone, start as mobile_start

    local, device, run = native_run
    saved = finalize(local, run)
    diff, test = receipts(run)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(local[1]['id']) as db:
            assert save(db, run['task_id'], run['generation'], FILES, diff, test) == saved
            removal = pool.submit(grant_native, local[0], device['id'], ['code', 'artifacts'])
            wait_origin_lock(db.info.backend_pid, removal)
            assert not removal.done()
        removal.result(timeout=5)
    with pytest.raises(HTTPException) as denied:
        finalize(local, run)
    assert denied.value.status_code == 403
    owner = local[0]
    ticket, login = mobile_start(owner)
    mobile = phone()
    mobile.post('/api/auth/mobile/claim', json=login).raise_for_status()
    owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={}).raise_for_status()
    exchanged = mobile.post('/api/auth/mobile/exchange', json=login)
    exchanged.raise_for_status()
    mobile.headers['X-Lumen-CSRF'] = exchanged.json()['csrf']
    current_device = mobile.get('/api/me').json()['user']['device_id']
    grant_native(owner, current_device, ['code', 'artifacts'])
    result = '/api/code-library/' + local[4]['id'] + '/coding-result?revision=1'
    assert mobile.get(result).status_code == 200
    assert mobile.get('/api/files/' + saved['artifact_id'] + '/content').status_code == 200

