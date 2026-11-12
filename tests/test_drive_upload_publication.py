"""A staged replacement authorizes its exact new receipt at the final publication fence."""
import hashlib
from uuid import UUID,uuid4,uuid5
import pytest
from psycopg.types.json import Jsonb
from server import drive_uploads,files
from server.data_ownership import DataOwner
from server.db import connection
from test_mobile_drive_uploads import upload_mobile
from test_mobile_scopes import mobile_storage
from test_mobile_upload_migration import old_upload,preview as legacy_mobile_preview,approve as legacy_mobile_approve
from test_project_sync import paired


def ok(response):
    assert response.status_code==200,response.text
    return response.json()


@pytest.fixture(params=['desktop','mobile','legacy-desktop','legacy-mobile'])
def replacement(request,upload_mobile):
    owner,user,mobile,mobile_device=upload_mobile
    desktop,device=paired(owner,['drive'])
    source=ok(desktop.post('/bridge/drive/upload',files={'file':('version.txt',b'original','text/plain')},
        data={'request_id':str(uuid4()),'sha256':hashlib.sha256(b'original').hexdigest()}))
    kind=request.param.removeprefix('whitespace:')
    legacy=kind.startswith('legacy-');is_mobile=kind.endswith('mobile')
    client=mobile if is_mobile else desktop
    base='/api/drive/uploads/' if is_mobile else '/bridge/drive/uploads/'
    device_id=mobile_device if is_mobile else UUID(device['id'])
    principal=user['id'] if is_mobile else device_id
    intent=uuid4();payload=b'exact replacement bytes'
    body=dict(name=source['name'],size=len(payload),sha256=hashlib.sha256(payload).hexdigest(),
              mime='text/plain',folder=None,replaces=source['id'],revision=source['revision'])
    if request.param.startswith('whitespace:'):body['name']=' '+body['name']+' '
    if legacy:
        provenance=uuid4();body['workspace']=str(provenance)
        key=uuid5(principal,str(provenance)+':'+str(intent))
        metadata={**body,'request_id':str(intent)}
        with connection() as db:
            db.execute('''INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,received,metadata)
                VALUES(%s,%s,%s,%s,%s,0,%s)''',(key,user['id'],principal,DataOwner(user['id']),len(payload),Jsonb(metadata)))
        drive_uploads.stage(key).write_bytes(b'')
        if is_mobile:
            expected={k:body[k] for k in ('name','size','sha256','mime')}
            view=ok(client.post(base+str(intent)+'/review',json=expected))
            ok(client.post(base+str(intent)+'/adopt',json=dict(expected=expected,fingerprint=view['fingerprint'])))
            client.headers['X-Lumen-Upload-Approval']=view['fingerprint']
        else:
            plan=dict(binding_fingerprint='a'*64,legacy_target=str(provenance),folder=str(uuid4()),new_name='Converted',
                      files=[source['id']],folders=[],uploads=[dict(request_id=str(intent),transfer_id=str(key),body=body)])
            view=ok(client.post('/bridge/drive/migrations/preview',json=plan))
            ok(client.post('/bridge/drive/migrations/uploads/'+str(key)+'/resume',json=dict(plan=plan,fingerprint=view['fingerprint'])))
    else:
        key=UUID(ok(client.post(base+str(intent),json=body))['id'])
    with connection() as db:
        original=db.execute('SELECT * FROM drive_uploads WHERE id=%s',(key,)).fetchone()
        approvals=db.execute('SELECT * FROM drive_binding_receipts WHERE user_id=%s ORDER BY id',(user['id'],)).fetchall()
    return dict(client=client,path=base+str(key),start=base+str(intent),body=body,key=key,user=user,device=device_id,
                legacy=legacy,mobile=is_mobile,source=source,payload=payload,original=original,approvals=approvals)


def append(c):
    ok(c['client'].put(c['path'],params={'offset':0},content=c['payload']))


def assert_receipt_retry(c,lost_reply):
    append(c)
    saved=ok(c['client'].post(c['path']+'/finish'))
    assert saved['id']==str(c['key']) and saved['family']==c['source']['family'] and saved['version']==2
    if lost_reply:
        with connection() as db:db.execute('UPDATE drive_uploads SET completed=false WHERE id=%s',(c['key'],))
    if not c['legacy']:
        assert ok(c['client'].post(c['start'],json=c['body']))['id']==str(c['key'])
    else:
        assert c['client'].post(c['start'],json=c['body']).status_code==422
    assert ok(c['client'].post(c['path']+'/finish'))['id']==str(c['key'])
    assert ok(c['client'].get(c['path']))['completed']
    content=('/api/files/' if c['mobile'] else '/bridge/drive/files/')+str(c['key'])+'/content'
    assert c['client'].get(content).content==c['payload']
    with connection() as db:
        stage=db.execute('SELECT * FROM drive_uploads WHERE id=%s',(c['key'],)).fetchone()
        assert stage['metadata']==c['original']['metadata'] and stage['data_owner']==c['original']['data_owner']
        assert db.execute('SELECT * FROM drive_binding_receipts WHERE user_id=%s ORDER BY id',(c['user']['id'],)).fetchall()==c['approvals']
        rows=db.execute('SELECT * FROM files WHERE family=%s ORDER BY version',(saved['family'],)).fetchall()
        assert len(rows)==2 and [r['current'] for r in rows]==[False,True]
        assert rows[0]['sha256']==c['source']['sha256'] and rows[0]['revision']==c['source']['revision']
        assert rows[1]['upload_fingerprint']==saved['upload_fingerprint']


@pytest.mark.parametrize('lost_reply',[False,True])
def test_replacement_and_exact_receipt_retry_keep_one_current_version(replacement,lost_reply):
    assert_receipt_retry(replacement,lost_reply)


@pytest.mark.parametrize('replacement',['whitespace:desktop','whitespace:mobile','whitespace:legacy-desktop','whitespace:legacy-mobile'],indirect=True)
def test_original_whitespace_body_uses_same_normalized_receipt_in_every_path(replacement):
    assert_receipt_retry(replacement,True)


def test_revocation_after_file_created_rolls_back_replacement(replacement,monkeypatch):
    c=replacement;append(c);actual=files.event;changed=[]
    def revoke(db,*args,**kwargs):
        actual(db,*args,**kwargs)
        db.execute('RESET ROLE')
        db.execute('UPDATE devices SET revoked=true WHERE id=%s',(c['device'],))
        db.execute('SET LOCAL ROLE lumen_app');changed.append(True)
    monkeypatch.setattr(files,'event',revoke)
    response=c['client'].post(c['path']+'/finish')
    assert changed and response.status_code in (403,409),response.text
    with connection() as db:
        assert db.execute('SELECT id,current,revision FROM files').fetchall()==[
            dict(id=UUID(c['source']['id']),current=True,revision=c['source']['revision'])]
        assert not db.execute('SELECT completed FROM drive_uploads WHERE id=%s',(c['key'],)).fetchone()['completed']
    assert drive_uploads.stage(c['key']).read_bytes()==c['payload']


@pytest.mark.parametrize('replacement',['desktop','legacy-desktop'],indirect=True)
def test_native_revoke_waits_for_observed_authority_lock_then_blocks_next_request(replacement,monkeypatch):
    from psycopg.errors import LockNotAvailable
    c=replacement;append(c);actual=files.event;blocked=[]
    def try_revoke(db,*args,**kwargs):
        actual(db,*args,**kwargs)
        with pytest.raises(LockNotAvailable),connection() as concurrent:
            concurrent.execute("SET LOCAL lock_timeout='75ms'")
            concurrent.execute('UPDATE devices SET revoked=true WHERE id=%s',(c['device'],))
        blocked.append(True)
    monkeypatch.setattr(files,'event',try_revoke)
    assert ok(c['client'].post(c['path']+'/finish'))['id']==str(c['key'])
    assert blocked
    with connection() as db:db.execute('UPDATE devices SET revoked=true WHERE id=%s',(c['device'],))
    assert c['client'].get(c['path']).status_code==401


@pytest.mark.parametrize('replacement',['desktop'],indirect=True)
@pytest.mark.parametrize('change',['actor','device','stage','revoked','inactive','capability','mobile_kind'])
def test_native_authority_rpc_is_exact_under_real_app_role(replacement,change):
    c=replacement
    with connection(c['user']['id']) as db:
        row=db.execute('SELECT * FROM lumen_drive_migration_upload(%s,%s)',(c['key'],c['device'])).fetchone()
        assert row['data_owner']==c['original']['data_owner'] and row['metadata']==c['original']['metadata']
    actor=c['user']['id'];device=c['device'];key=c['key']
    if change=='actor':
        from test_auth import account
        actor=account()[1]['id']
    elif change=='device':device=uuid4()
    elif change=='stage':key=uuid4()
    else:
        with connection() as db:
            if change=='revoked':db.execute('UPDATE devices SET revoked=true WHERE id=%s',(device,))
            elif change=='inactive':db.execute('UPDATE users SET active=false WHERE id=%s',(actor,))
            elif change=='capability':db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s",(device,))
            else:db.execute("UPDATE devices SET kind='mobile' WHERE id=%s",(device,))
    with connection(actor) as db:
        assert db.execute('SELECT current_user role').fetchone()['role']=='lumen_app'
        assert db.execute('SELECT * FROM lumen_drive_migration_upload(%s,%s)',(key,device)).fetchone() is None


@pytest.mark.parametrize('lost_reply',[False,True])
def test_legacy_mobile_photo_receipt_uses_existing_mime_normalization(old_upload,lost_reply):
    from test_photos import configure,png
    from test_mobile_panorama import grants
    c=old_upload;folder=configure(c['owner'],DataOwner(c['user']['id']))
    grants(c['owner'],c['device'],['drive','photos'])
    c['payload']=png();c['expected']=dict(name='photo.png',mime='application/octet-stream',size=len(c['payload']),sha256=hashlib.sha256(c['payload']).hexdigest())
    c['metadata']={**c['metadata'],**c['expected'],'folder':folder}
    with connection() as db:db.execute('UPDATE drive_uploads SET size=%s,metadata=%s WHERE id=%s',(len(c['payload']),Jsonb(c['metadata']),c['key']))
    drive_uploads.stage(c['key']).write_bytes(c['payload'][:4])
    ok(legacy_mobile_approve(c,legacy_mobile_preview(c)))
    path='/api/drive/uploads/'+str(c['key'])
    ok(c['mobile'].put(path,params={'offset':4},content=c['payload'][4:]))
    saved=ok(c['mobile'].post(path+'/finish'))
    assert saved['name']=='photo.png' and saved['mime']=='image/png' and saved['id']==str(c['key'])
    if lost_reply:
        with connection() as db:db.execute('UPDATE drive_uploads SET completed=false WHERE id=%s',(c['key'],))
    assert ok(c['mobile'].post(path+'/finish'))['id']==str(c['key'])
    with connection() as db:
        assert db.execute('SELECT metadata FROM drive_uploads WHERE id=%s',(c['key'],)).fetchone()['metadata']==c['metadata']
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==1


@pytest.mark.parametrize('mobile',[False,True])
def test_existing_optional_revision_receipt_keeps_hash_while_normal_begin_stays_rejected(upload_mobile,mobile):
    owner,user,phone,device=upload_mobile
    desktop,native_device=paired(owner,['drive']);client=phone if mobile else desktop
    base='/api/drive/uploads/' if mobile else '/bridge/drive/uploads/'
    route='/api/files' if mobile else '/bridge/drive/upload'
    source=ok(client.post(route,files={'file':('optional.txt',b'original','text/plain')},
        data={'request_id':str(uuid4()),'sha256':hashlib.sha256(b'original').hexdigest()}))
    request=uuid4();payload=b'optional revision receipt'
    body=dict(name='optional.txt',size=len(payload),sha256=hashlib.sha256(payload).hexdigest(),mime='text/plain',
              folder=None,replaces=source['id'],revision=None)
    assert client.post(base+str(request),json=body).status_code==422
    response=client.post(route,files={'file':('optional.txt',payload,'text/plain')},
        data={'request_id':str(request),'replaces':source['id'],'sha256':body['sha256']})
    if not mobile:
        assert response.status_code==422
        with connection() as db:assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==1
        return
    # The existing Mobile /api/files producer legitimately omits its optional revision.
    saved=ok(response)
    # Only the existing-receipt primitive is exercised; no legacy normal Begin is emulated.
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM drive_uploads').fetchone()['n']==0
        db.execute('''INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,received,completed,metadata)
            VALUES(%s,%s,%s,%s,%s,%s,true,%s)''',(saved['id'],user['id'],user['id'] if mobile else native_device['id'],
            DataOwner(user['id']),len(payload),len(payload),Jsonb({**body,'request_id':str(request)})))
    path=base+saved['id']
    assert ok(client.post(path+'/finish'))['id']==saved['id']
    with connection() as db:
        assert db.execute('SELECT upload_fingerprint FROM files WHERE id=%s',(saved['id'],)).fetchone()['upload_fingerprint']==saved['upload_fingerprint']
        db.execute('UPDATE files SET upload_fingerprint=%s WHERE id=%s',('f'*64,saved['id']))
    assert client.post(path+'/finish').status_code==409


@pytest.mark.parametrize('mobile',[False,True])
def test_normalized_name_keeps_original_body_for_new_upload_and_replacement(upload_mobile,mobile):
    owner,user,phone,device=upload_mobile
    client=phone if mobile else paired(owner,['drive'])[0]
    base='/api/drive/uploads/' if mobile else '/bridge/drive/uploads/'
    previous=None
    for payload in (b'new bytes',b'replacement bytes'):
        body=dict(name=' version.txt ',size=len(payload),sha256=hashlib.sha256(payload).hexdigest(),mime='text/plain')
        if previous:body.update(replaces=previous['id'],revision=previous['revision'])
        start=base+str(uuid4());key=ok(client.post(start,json=body))['id'];path=base+key
        ok(client.put(path,params={'offset':0},content=payload))
        saved=ok(client.post(path+'/finish'))
        assert saved['id']==key and saved['name']=='version.txt'
        with connection() as db:
            assert db.execute('SELECT metadata FROM drive_uploads WHERE id=%s',(key,)).fetchone()['metadata']['name']==body['name']
            db.execute('UPDATE drive_uploads SET completed=false WHERE id=%s',(key,))
        assert ok(client.post(start,json=body))['id']==key
        assert ok(client.post(path+'/finish'))['id']==key
        previous=saved
    with connection() as db:assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==2


@pytest.mark.parametrize('change',['author','owner','name','mime','sha','folder','fingerprint','family','version','parent_revision','parent_current'])
def test_existing_receipt_cannot_hide_changed_metadata_or_replacement_lineage(replacement,change):
    c=replacement;append(c);ok(c['client'].post(c['path']+'/finish'))
    with connection() as db:
        if change=='parent_revision':db.execute('UPDATE files SET revision=revision+1 WHERE id=%s',(c['source']['id'],))
        elif change=='parent_current':
            db.execute('UPDATE files SET current=false WHERE id=%s',(c['key'],))
            db.execute('UPDATE files SET current=true WHERE id=%s',(c['source']['id'],))
        elif change=='owner':
            project=uuid4()
            db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Changed')",(project,c['user']['id']))
            db.execute('UPDATE files SET data_owner=%s WHERE id=%s',(DataOwner(c['user']['id'],project),c['key']))
        elif change=='folder':
            folder=uuid4()
            db.execute("INSERT INTO file_folders(id,data_owner,name) VALUES(%s,%s,'Changed')",(folder,DataOwner(c['user']['id'])))
            db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(folder,c['key']))
        else:
            column,value={'author':('author_id',None),'name':('name','changed.txt'),'mime':('mime','text/html'),
                'sha':('sha256','f'*64),'fingerprint':('upload_fingerprint','f'*64),
                'family':('family',uuid4()),'version':('version',3)}[change]
            if change=='author':
                from test_auth import account
                value=account()[1]['id']
            from psycopg import sql
            db.execute(sql.SQL('UPDATE files SET {}=%s WHERE id=%s').format(sql.Identifier(column)),(value,c['key']))
        before=db.execute('SELECT * FROM files ORDER BY id').fetchall()
    response=c['client'].post(c['path']+'/finish')
    assert response.status_code in (403,404,409),response.text
    with connection() as db:assert db.execute('SELECT * FROM files ORDER BY id').fetchall()==before
