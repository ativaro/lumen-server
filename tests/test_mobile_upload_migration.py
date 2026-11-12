"""A current Mobile confirmation resumes one existing stage without redirecting it."""
import hashlib
import json
from uuid import UUID,uuid4,uuid5
from pathlib import Path
import pytest
from psycopg.types.json import Jsonb
from server import drive_uploads
from server.data_ownership import DataOwner
from server.db import close_pool, connection, migrate as migrate_current
from test_mobile_drive_uploads import upload_mobile
from test_mobile_panorama import grants
from test_mobile_scopes import mobile_storage
from test_ownership_migrations import legacy_database


@pytest.fixture
def old_upload(upload_mobile):
    owner,user,mobile,device=upload_mobile
    request,legacy=uuid4(),uuid4();key=uuid5(user['id'],str(legacy)+':'+str(request))
    payload=b'unchanged mobile original'
    expected=dict(name='original.txt',size=len(payload),sha256=hashlib.sha256(payload).hexdigest(),mime='text/plain')
    metadata={**expected,'folder':None,'replaces':None,'revision':None,'workspace':str(legacy),'request_id':str(request)}
    with connection() as db:
        db.execute('''INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,received,metadata)
            VALUES(%s,%s,%s,%s,%s,4,%s)''',(key,user['id'],user['id'],DataOwner(user['id']),len(payload),Jsonb(metadata)))
    drive_uploads.stage(key).write_bytes(payload[:4])
    return dict(owner=owner,user=user,mobile=mobile,device=device,request=request,key=key,payload=payload,expected=expected,metadata=metadata)


def route(c,action):return '/api/drive/uploads/'+str(c['request'])+'/'+action

def preview(c):
    r=c['mobile'].post(route(c,'review'),json=c['expected']);assert r.status_code==200,r.text
    return r.json()

def approve(c,view):
    response=c['mobile'].post(route(c,'adopt'),json={'expected':c['expected'],'fingerprint':view['fingerprint']})
    if response.status_code==200:c['mobile'].headers['X-Lumen-Upload-Approval']=view['fingerprint']
    return response


def test_mobile_resumes_existing_offset_and_exact_file_id_after_confirmation(old_upload):
    c=old_upload;client=c['mobile'];key='/api/drive/uploads/'+str(c['key'])
    assert client.post('/api/drive/uploads/'+str(c['request']),json=c['expected']).status_code==409
    view=preview(c)
    assert view['upload']['id']==str(c['key']) and view['upload']['offset']==4
    assert view['original_metadata']==c['metadata']
    assert client.get(key).status_code in (403,409)
    confirmed=approve(c,view);assert confirmed.status_code==200,confirmed.text
    assert confirmed.json()['upload']['id']==str(c['key'])
    r=client.put(key,params={'offset':4},content=c['payload'][4:]);assert r.status_code==200,r.text
    done=client.post(key+'/finish');assert done.status_code==200,done.text
    assert done.json()['id']==done.json()['family']==str(c['key'])
    assert client.post(key+'/finish').json()['id']==str(c['key'])
    assert client.get('/api/files/'+str(c['key'])+'/content').content==c['payload']
    with connection() as db:
        assert db.execute('SELECT metadata FROM drive_uploads WHERE id=%s',(c['key'],)).fetchone()['metadata']==c['metadata']
        assert db.execute('SELECT count(*) n FROM files WHERE sha256=%s',(c['expected']['sha256'],)).fetchone()['n']==1


@pytest.mark.parametrize('change',['offset','metadata','grant','session'])
def test_preview_confirmation_is_bound_to_stage_metadata_device_and_session(old_upload,change):
    c=old_upload;view=preview(c)
    with connection() as db:
        if change=='offset':db.execute('UPDATE drive_uploads SET received=received+1 WHERE id=%s',(c['key'],))
        elif change=='metadata':db.execute("UPDATE drive_uploads SET metadata=jsonb_set(metadata,'{name}','\"changed.txt\"') WHERE id=%s",(c['key'],))
        elif change=='grant':db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(c['device'],))
        else:db.execute("UPDATE sessions SET expires=now()-interval '1 hour' WHERE csrf=%s",(c['mobile'].headers['X-Lumen-CSRF'],))
    assert approve(c,view).status_code in (401,403,409)
    assert drive_uploads.stage(c['key']).read_bytes()==c['payload'][:4]


def test_current_grant_revocation_after_approval_blocks_chunk_and_finish(old_upload):
    c=old_upload;assert approve(c,preview(c)).status_code==200
    grants(c['owner'],c['device'],['notes'])
    key='/api/drive/uploads/'+str(c['key'])
    assert c['mobile'].put(key,params={'offset':4},content=c['payload'][4:]).status_code==403
    assert c['mobile'].post(key+'/finish').status_code==403
    assert drive_uploads.stage(c['key']).read_bytes()==c['payload'][:4]


def complete(c):
    client=c['mobile'];key='/api/drive/uploads/'+str(c['key'])
    assert approve(c,preview(c)).status_code==200
    assert client.put(key,params={'offset':4},content=c['payload'][4:]).status_code==200
    result=client.post(key+'/finish');assert result.status_code==200,result.text
    # Reproduce an original completed publication whose final stage update/reply was lost.
    old=hashlib.sha256(json.dumps([c['metadata']['workspace'],c['expected']['name'],str(None),str(None),None,c['expected']['sha256']]).encode()).hexdigest()
    with connection() as db:
        db.execute('UPDATE files SET upload_fingerprint=%s WHERE id=%s',(old,c['key']))
        db.execute('UPDATE drive_uploads SET completed=false WHERE id=%s',(c['key'],))
        db.execute('DELETE FROM drive_binding_receipts WHERE user_id=%s',(c['user']['id'],))
    return old


def test_uncertain_old_completed_reply_returns_exact_original_file_without_rewriting_hash(old_upload):
    c=old_upload;original_hash=complete(c)
    view=preview(c)
    assert view['file']['id']==str(c['key'])
    assert approve(c,view).status_code==200
    key='/api/drive/uploads/'+str(c['key'])
    result=c['mobile'].post(key+'/finish');assert result.status_code==200,result.text
    assert result.json()['id']==str(c['key'])
    assert c['mobile'].get('/api/files/'+str(c['key'])+'/content').content==c['payload']
    with connection() as db:
        assert db.execute('SELECT upload_fingerprint FROM files WHERE id=%s',(c['key'],)).fetchone()['upload_fingerprint']==original_hash
        assert db.execute('SELECT count(*) n FROM files WHERE sha256=%s',(c['expected']['sha256'],)).fetchone()['n']==1


@pytest.mark.parametrize('change',['metadata','bytes'])
def test_original_completed_file_or_bytes_change_invalidates_confirmation(old_upload,change):
    import os
    from pathlib import Path
    c=old_upload;complete(c);view=preview(c)
    if change=='metadata':
        with connection() as db:db.execute("UPDATE files SET name='changed.txt' WHERE id=%s",(c['key'],))
    else:
        path=Path(os.environ['LUMEN_DATA'])/'files'/str(c['key'])
        with path.open('r+b') as stream:
            byte=stream.read(1);stream.seek(0);stream.write(bytes([byte[0]^1]))
    assert approve(c,view).status_code in (409,503)
    with connection() as db:assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==1


@pytest.mark.parametrize('change',['revision','session','receipt'])
def test_late_publication_fence_blocks_changed_authority_or_receipt(old_upload,monkeypatch,change):
    from server import files
    c=old_upload;assert approve(c,preview(c)).status_code==200
    key='/api/drive/uploads/'+str(c['key'])
    assert c['mobile'].put(key,params={'offset':4},content=c['payload'][4:]).status_code==200
    actual=files.event;changed=[]
    def revoke(db,*args,**kwargs):
        actual(db,*args,**kwargs)
        db.execute('RESET ROLE')
        if change=='revision':db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(c['device'],))
        elif change=='session':db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",(c['mobile'].headers['X-Lumen-CSRF'],))
        else:db.execute("UPDATE drive_binding_receipts SET result='{}' WHERE user_id=%s",(c['user']['id'],))
        db.execute('SET LOCAL ROLE lumen_app');changed.append(True)
    monkeypatch.setattr(files,'event',revoke)
    result=c['mobile'].post(key+'/finish')
    assert changed and result.status_code in (403,409),result.text
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==0
        assert not db.execute('SELECT completed FROM drive_uploads WHERE id=%s',(c['key'],)).fetchone()['completed']
    assert drive_uploads.stage(c['key']).read_bytes()==c['payload']


def test_missing_or_foreign_stage_cannot_start_a_replacement_or_select_old_owner(old_upload):
    from test_mobile_scopes import paired_mobile
    c=old_upload
    other,_,client,device=paired_mobile();grants(other,device,['drive'])
    assert client.post(route(c,'review'),json=c['expected']).status_code==409
    assert c['mobile'].post(route(c,'review'),json={**c['expected'],'workspace':str(uuid4())}).status_code==422
    with connection() as db:db.execute('DELETE FROM drive_uploads WHERE id=%s',(c['key'],))
    assert c['mobile'].post(route(c,'review'),json=c['expected']).status_code==409
    assert drive_uploads.stage(c['key']).read_bytes()==c['payload'][:4]
    with connection() as db:assert db.execute('SELECT count(*) n FROM drive_uploads').fetchone()['n']==0


@pytest.mark.parametrize('change',['actor','device','csrf','revision'])
def test_narrow_sql_lock_cannot_impersonate_or_ignore_current_session(old_upload,change):
    from psycopg.errors import InsufficientPrivilege
    from test_auth import account
    c=old_upload
    _,other=account()
    actor=other['id'] if change=='actor' else c['user']['id']
    device=uuid4() if change=='device' else c['device']
    csrf='unrelated' if change=='csrf' else c['mobile'].headers['X-Lumen-CSRF']
    with connection() as db:revision=db.execute('SELECT permissions_revision FROM devices WHERE id=%s',(c['device'],)).fetchone()['permissions_revision']
    with pytest.raises(InsufficientPrivilege),connection(actor) as db:
        db.execute('SELECT lumen_lock_mobile_upload(%s,%s,%s)',(device,csrf,revision+1 if change=='revision' else revision))


def test_real_project_and_current_membership_are_preserved_without_root_fallback(old_upload):
    from test_auth import account
    c=old_upload;_,other=account();project=uuid4();owner=DataOwner(other['id'],project)
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Concrete Project')",(project,other['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')",(project,c['user']['id']))
        db.execute('UPDATE drive_uploads SET data_owner=%s WHERE id=%s',(owner,c['key']))
    view=preview(c);assert view['destination']=='Concrete Project'
    assert approve(c,view).status_code==200
    key='/api/drive/uploads/'+str(c['key'])
    assert c['mobile'].put(key,params={'offset':4},content=c['payload'][4:]).status_code==200
    with connection() as db:db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(project,c['user']['id']))
    assert c['mobile'].post(key+'/finish').status_code in (403,404,409)
    with connection() as db:
        assert not db.execute('SELECT 1 FROM files WHERE id=%s',(c['key'],)).fetchone()
        assert db.execute('SELECT data_owner FROM drive_uploads WHERE id=%s',(c['key'],)).fetchone()['data_owner']==owner


def test_original_shared_folder_grant_can_resume_and_revocation_blocks_finish(old_upload):
    from test_auth import account
    c=old_upload;owner,other=account()
    folder=owner.post('/api/file-folders',json={'name':'Original Shared'}).json()
    url='/api/drive/shares/folder/'+folder['id']
    grant=owner.post(url,json={'email':c['user']['email'],'revision':folder['revision'],'role':'editor'})
    assert grant.status_code==200,grant.text
    with connection() as db:
        db.execute("UPDATE drive_uploads SET data_owner=%s,metadata=jsonb_set(metadata,'{folder}',%s) WHERE id=%s",(DataOwner(other['id']),Jsonb(folder['id']),c['key']))
    view=preview(c);assert view['destination'].endswith('/ Original Shared')
    assert approve(c,view).status_code==200
    key='/api/drive/uploads/'+str(c['key'])
    assert c['mobile'].put(key,params={'offset':4},content=c['payload'][4:]).status_code==200
    revoked=owner.delete(url+'/'+grant.json()['id'],params={'revision':folder['revision']});assert revoked.status_code==200,revoked.text
    assert c['mobile'].post(key+'/finish').status_code in (403,404)
    with connection() as db:assert not db.execute('SELECT 1 FROM files WHERE id=%s',(c['key'],)).fetchone()


def test_ordinary_old_mobile_stage_without_transport_workspace_key_resumes_same_id(old_upload):
    c=old_upload
    with connection() as db:db.execute("UPDATE drive_uploads SET metadata=metadata-'workspace' WHERE id=%s",(c['key'],))
    view=preview(c);assert 'workspace' not in view['original_metadata']
    assert approve(c,view).status_code==200
    key='/api/drive/uploads/'+str(c['key'])
    assert c['mobile'].put(key,params={'offset':4},content=c['payload'][4:]).status_code==200
    result=c['mobile'].post(key+'/finish');assert result.status_code==200,result.text
    assert result.json()['id']==str(c['key'])


@pytest.mark.parametrize('change',['revision','session','receipt'])
def test_chunk_holds_current_mobile_authority_through_fsync_and_stage_commit(old_upload,monkeypatch,change):
    from psycopg.errors import LockNotAvailable
    c=old_upload;assert approve(c,preview(c)).status_code==200
    original=drive_uploads.check_staging;held=[]
    def mutate(db):
        if change=='revision':db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(c['device'],))
        elif change=='session':db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",(c['mobile'].headers['X-Lumen-CSRF'],))
        else:db.execute("UPDATE drive_binding_receipts SET result='{}' WHERE user_id=%s",(c['user']['id'],))
    def check(db,*args):
        with pytest.raises(LockNotAvailable),connection() as contender:
            contender.execute("SET LOCAL lock_timeout='50ms'")
            mutate(contender)
        held.append(True);return original(db,*args)
    monkeypatch.setattr(drive_uploads,'check_staging',check)
    key='/api/drive/uploads/'+str(c['key'])
    response=c['mobile'].put(key,params={'offset':4},content=c['payload'][4:])
    assert held and response.status_code==200,response.text
    assert drive_uploads.stage(c['key']).read_bytes()==c['payload']
    with connection() as db:mutate(db)
    assert c['mobile'].post(key+'/finish').status_code in (401,403,409)
    with connection() as db:assert not db.execute('SELECT 1 FROM files WHERE id=%s',(c['key'],)).fetchone()


def test_resume_requires_exact_confirmed_fingerprint_and_current_completed_snapshot(old_upload):
    c=old_upload;complete(c)
    view=preview(c);assert approve(c,view).status_code==200
    key='/api/drive/uploads/'+str(c['key'])
    c['mobile'].headers.pop('X-Lumen-Upload-Approval')
    assert c['mobile'].get(key).status_code==409
    c['mobile'].headers['X-Lumen-Upload-Approval']='a'*64
    assert c['mobile'].get(key).status_code==409
    c['mobile'].headers['X-Lumen-Upload-Approval']=view['fingerprint']
    with connection() as db:db.execute('UPDATE files SET revision=revision+1 WHERE id=%s',(c['key'],))
    assert c['mobile'].post(key+'/finish').status_code==409
    with connection() as db:assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==1


@pytest.mark.parametrize('completed',[False,True])
def test_real_schema157_scope_free_mobile_receipt_survives_cutover(legacy_database,monkeypatch,tmp_path,completed):
    """Run frozen1d19 begin/append/finish on157, then the real ownership cut SQL."""
    import asyncio
    import subprocess
    import sys
    import types
    from server.auth import digest as token_digest
    from starlette.requests import Request
    from test_mobile_login import phone
    db=legacy_database
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_BYTES','0')
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_PERCENT','0')
    old=types.ModuleType('server._mobile_upload_origin_1d19');old.__package__='server'
    monkeypatch.setitem(sys.modules,old.__name__,old)
    source=subprocess.check_output(['git','show','1d19a5b6169e6671fee9c43ae64160bbfefbb96e:server/drive_uploads.py'],text=True)
    exec(compile(source,'frozen1d19/drive_uploads.py','exec'),old.__dict__)
    old_content=types.ModuleType('server._mobile_content_origin_1d19');old_content.__package__='server'
    monkeypatch.setitem(sys.modules,old_content.__name__,old_content)
    content_source=subprocess.check_output(['git','show','1d19a5b6169e6671fee9c43ae64160bbfefbb96e:server/content.py'],text=True)
    exec(compile(content_source,'frozen1d19/content.py','exec'),old_content.__dict__)
    old_files=types.ModuleType('server._mobile_files_origin_1d19');old_files.__package__='server'
    monkeypatch.setitem(sys.modules,old_files.__name__,old_files)
    files_source=subprocess.check_output(['git','show','1d19a5b6169e6671fee9c43ae64160bbfefbb96e:server/files.py'],text=True)
    with monkeypatch.context() as imports:
        imports.setitem(sys.modules,'server.content',old_content)
        exec(compile(files_source,'frozen1d19/files.py','exec'),old_files.__dict__)
    old.files=old_files
    owner,legacy,device,request=uuid4(),uuid4(),uuid4(),uuid4()
    token,csrf=uuid4().hex,uuid4().hex
    user=dict(id=owner,device_kind='mobile',device_id=device,capabilities=['drive'])
    payload=b'actual pre-cut Mobile bytes'
    expected=dict(name='old-mobile.txt',size=len(payload),mime='text/plain',sha256=hashlib.sha256(payload).hexdigest())
    metadata=dict(old.Upload(**expected).model_dump(mode='json'),request_id=str(request))
    assert not ({'workspace','workspace_id'}&metadata.keys())
    key=old.identity(user,legacy,request)
    assert key==uuid5(owner,str(legacy)+':'+str(request))
    db.execute("INSERT INTO users(id,email,name,password_hash) VALUES(%s,%s,'Old Mobile','unused')",(owner,str(owner)+'@example.invalid'))
    db.execute("INSERT INTO workspaces VALUES(%s,'Old private',true,%s,now())",(legacy,owner))
    db.execute("INSERT INTO memberships VALUES(%s,%s,'manager')",(legacy,owner))
    db.execute("INSERT INTO devices(id,user_id,name,token_hash,kind,capabilities) VALUES(%s,%s,'Mobile before cut',%s,'mobile',ARRAY['drive'])",(device,owner,uuid4().hex))
    db.execute("INSERT INTO sessions(token_hash,user_id,csrf,device_id,expires) VALUES(%s,%s,%s,%s,now()+interval '1 day')",(token_digest(token),owner,csrf,device))
    db.execute("UPDATE storage_targets SET budget_bytes=1048576,reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    # Replay the frozen reader with its original dependencies, not removed live modules.
    with monkeypatch.context() as origin_imports:
        import server
        origin_imports.setitem(sys.modules, 'server.files', old_files)
        origin_imports.setattr(server, 'files', old_files)
        for name in ('code_project_exec', 'code_project_storage', 'code_project_runs', 'code_project_results', 'sync_migration'):
            module = types.ModuleType('server.' + name)
            module.__package__ = 'server'
            origin_imports.setitem(sys.modules, module.__name__, module)
            origin_imports.setattr(server, name, module, raising=False)
            frozen = subprocess.check_output(['git', 'show', '1d19a5b6169e6671fee9c43ae64160bbfefbb96e:server/' + name + '.py'], text=True)
            exec(compile(frozen, 'frozen1d19/' + name + '.py', 'exec'), module.__dict__)
        begun=old.begin(request,old.Upload(**expected),user)
        assert begun['id']==key and begun['offset']==0
        async def receive():return {'type':'http.request','body':payload if completed else payload[:4],'more_body':False}
        transport=Request({'type':'http','method':'PUT','path':'/api/drive/uploads/'+str(key),'headers':[]},receive)
        progressed=asyncio.run(old.append(key,transport,0,user))
        assert progressed['offset']==(len(payload) if completed else 4)
        old_hash=hashlib.sha256(json.dumps([str(legacy),expected['name'],str(None),str(None),None,expected['sha256']]).encode()).hexdigest()
        if completed:
            saved=asyncio.run(old.finish(key,user))
            assert saved['id']==key
            assert db.execute('SELECT upload_fingerprint FROM files WHERE id=%s',(key,)).fetchone()[0]==old_hash
            db.execute('UPDATE drive_uploads SET completed=false WHERE id=%s',(key,))
    db.close()
    close_pool()
    migrate_current(ownership_cutover=True)
    client=phone();client.cookies.set('lumen_session',token);client.headers['X-Lumen-CSRF']=csrf
    c=dict(mobile=client,user={'id':owner},device=device,request=request,key=key,expected=expected)
    # The new client's clean DTO still hits the old UUID5 identity after cutover.
    normal=client.post('/api/drive/uploads/'+str(request),json=expected)
    assert normal.status_code==409,normal.text
    view=preview(c);assert view['upload']['id']==str(key) and view['original_metadata']==metadata
    assert approve(c,view).status_code==200
    path='/api/drive/uploads/'+str(key)
    if not completed:assert client.put(path,params={'offset':4},content=payload[4:]).status_code==200
    done=client.post(path+'/finish');assert done.status_code==200,done.text
    assert done.json()['id']==str(key)
    assert client.get('/api/files/'+str(key)+'/content').content==payload
    with connection() as current:
        row=current.execute('SELECT data_owner,metadata FROM drive_uploads WHERE id=%s',(key,)).fetchone()
        assert row['data_owner']==DataOwner(owner) and row['metadata']==metadata
        assert current.execute('SELECT count(*) n FROM files').fetchone()['n']==1
        if completed:assert current.execute('SELECT upload_fingerprint FROM files WHERE id=%s',(key,)).fetchone()['upload_fingerprint']==old_hash
