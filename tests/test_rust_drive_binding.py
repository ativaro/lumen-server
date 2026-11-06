"""Retained explicit native binding receipts work identically across both runtimes."""
from uuid import uuid4, UUID
import inspect
import pytest
import test_drive_binding_migration as migration
import test_drive_binding_resume as resume_contract
from test_drive_binding_resume import original as original
from starlette.testclient import TestClient

from server.db import connection
from test_drive_binding_migration import setup,plan,preview,apply,ok,BASE
from test_rust_api import rust_server as rust_server


def test_binding_preview_apply_and_cross_runtime_receipt(isolated_database,monkeypatch,tmp_path,request):
    owner,user,native,device,file=setup(monkeypatch,tmp_path)
    body=plan(user,file)
    expected=preview(native,body)
    rust=request.getfixturevalue('rust_server')
    headers={'Authorization':native.headers['Authorization']}
    actual=rust.post(BASE+'/preview',headers=headers,json=body)
    assert actual.status_code==200,actual.text
    assert actual.json()==expected
    identity=str(uuid4())
    response=rust.post(BASE+'/'+identity,headers=headers,json={'plan':body,'fingerprint':expected['fingerprint']})
    result=ok(response)
    assert result==ok(apply(native,body,expected,identity))
    assert rust.get(BASE+'/'+identity,headers=headers).json()==result
    assert rust.delete(BASE+'/'+identity,headers=headers).json()==result
    assert native.get('/bridge/drive/files/'+file['id']+'/content').content==b'original'
    with connection() as db:
        assert db.execute('SELECT data_owner,folder_id FROM files WHERE id=%s',(file['id'],)).fetchone()=={'data_owner':user['data_owner'],'folder_id':UUID(body['folder'])}



@pytest.mark.parametrize('case',[
    migration.test_move_receipt_cancel_rights_and_revisions,
    migration.test_pending_real_rls_late_begin_multipart_and_replay,
    migration.test_pending_upload_completion_and_lost_original_reply,
    migration.test_second_device_adopts_same_ids_and_rebases_only_proven_move,
    migration.test_stale_preview_and_wrong_acl_empty_target,
    migration.test_shared_acl_and_all_versions_keep_original_identity,
    migration.test_started_other_device_upload_blocks_move_and_original_finishes,
    resume_contract.test_existing_transfer_finishes_exact_id_then_moves_without_normal_legacy_transport,
    resume_contract.test_preview_and_concrete_transfer_are_device_and_body_bound,
    resume_contract.test_project_owner_and_changed_grants_never_fall_back_to_personal_root,
    resume_contract.test_revoke_or_metadata_change_after_approval_stops_existing_transfer,
    resume_contract.test_not_started_upload_uses_only_explicit_concrete_migration_destination,
    resume_contract.test_no_resource_or_unknown_legacy_metadata_never_selects_an_owner,
    resume_contract.test_lost_original_finish_reply_keeps_legacy_file_fingerprint,
    resume_contract.test_project_editor_revocation_after_resume_denies_without_touching_stage,
],ids=lambda case:case.__name__)
def test_existing_contract_through_native_binding_routes(case,request,monkeypatch):
    previous=TestClient.request
    calls=[]
    def route(client,method,url,*args,**kwargs):
        if str(url).startswith(BASE):
            rust=request.getfixturevalue('rust_server')
            headers={**dict(client.headers),**dict(kwargs.pop('headers',None) or {})}
            calls.append((method,str(url)))
            return rust.request(method,str(url),headers=headers,json=kwargs.get('json'),params=kwargs.get('params'),timeout=10)
        return previous(client,method,url,*args,**kwargs)
    monkeypatch.setattr(TestClient,'request',route)
    case(**{key:request.getfixturevalue(key) for key in inspect.signature(case).parameters})
    assert calls,'Existing contract did not exercise the native binding routes'


@pytest.mark.parametrize('names',[('Straße','STRASSE'),('ς','Σ'),('ﬀ','FF')])
def test_binding_keeps_full_unicode_name_collision_rule(isolated_database,monkeypatch,tmp_path,request,names):
    owner,user,native,device,file=setup(monkeypatch,tmp_path)
    file=ok(native.post('/bridge/drive/files/'+file['id'],json={'name':names[0],'revision':1}))
    folder=ok(native.post('/bridge/drive/folders',json={'id':str(uuid4()),'name':names[1]}))
    body=plan(user,file)
    body['folders']=[folder['id']]
    expected=native.post(BASE+'/preview',json=body)
    rust=request.getfixturevalue('rust_server')
    actual=rust.post(BASE+'/preview',headers={'Authorization':native.headers['Authorization']},json=body)
    assert actual.status_code==expected.status_code==409,actual.text
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM drive_binding_receipts').fetchone()['n']==0


def test_binding_rechecks_destination_after_actual_lock_wait(isolated_database,monkeypatch,tmp_path,request):
    from concurrent.futures import ThreadPoolExecutor
    from test_desktop_compose_pause import wait_blocked
    owner,user,native,device,file=setup(monkeypatch,tmp_path)
    folder=ok(native.post('/bridge/drive/folders',json={'id':str(uuid4()),'name':'Target'}))
    body=plan(user,file)
    body.update(folder=folder['id'],new_name=None)
    view=preview(native,body)
    rust=request.getfixturevalue('rust_server')
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(str(body['legacy_target']),))
            future=pool.submit(rust.post,BASE+'/'+str(uuid4()),headers={'Authorization':native.headers['Authorization']},json={'plan':body,'fingerprint':view['fingerprint']},timeout=5)
            wait_blocked(blocker.info.backend_pid,future)
            blocker.execute('UPDATE file_folders SET trashed=true,revision=revision+1 WHERE id=%s',(folder['id'],))
        result=future.result(timeout=5)
    assert result.status_code==404,result.text
    with connection() as db:
        assert db.execute('SELECT folder_id FROM files WHERE id=%s',(file['id'],)).fetchone()['folder_id'] is None
        assert db.execute('SELECT count(*) n FROM drive_binding_receipts').fetchone()['n']==0
