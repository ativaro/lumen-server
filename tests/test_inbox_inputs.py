from contextlib import contextmanager
from io import BytesIO
import pytest
import os
import tempfile
from uuid import uuid4

from test_inbox_tasks import inbox_target as inbox_target
from test_inbox import setup
from test_auth import account
from test_desktop_inbox import connect
from server import files, inbox_messages
from server.db import connection


@pytest.fixture(autouse=True)
def processing_area(inbox_target,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path/'app'))
    with tempfile.TemporaryDirectory(prefix='lumen-inbox-processing-',dir='/dev/shm') as scratch:
        monkeypatch.setenv('LUMEN_COMPOSE_SCRATCH',scratch)
        yield


def drive_file(owner, user, target, name='Offerte.pdf', data=b'%PDF-1.4\nPrivate synthetic proof', folder=None):
    with connection() as db:
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (target,))
    response=owner.post('/api/files', data={'folder':folder} if folder else {}, files={'file':(name,data,'application/octet-stream')})
    assert response.status_code==200,response.text
    return response.json()


def test_recipient_suggestions_merge_contacts_and_senders_privately(inbox_target,monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    contact=dict(id=str(uuid4()),name='Lea Muster',email='lea@example.test',favorite=True)
    assert owner.post('/api/inbox/contacts',json=contact).status_code==200
    with connection(user['id']) as db:
        mail=db.execute('SELECT * FROM mail_accounts WHERE id=%s',(cfg['id'],)).fetchone()
        inbox_messages.remember_result(db,mail,user,{'messages':[
            dict(uid=1,validity='1',sender='Lea S. <LEA@example.test>'),
            dict(uid=2,validity='1',sender='Bruno Baum <bruno@example.test>'),
            dict(uid=3,validity='1',sender='Unknown <broken>'),
            dict(uid=4,validity='1',sender=cfg['address'])]})
    result=owner.get('/api/inbox/recipients?query=Lea').json()
    assert result==[dict(name='Lea Muster',email='lea@example.test',source='contact')]
    assert owner.get('/api/inbox/recipients?query=Bruno').json()==[dict(name='Bruno Baum',email='bruno@example.test',source='mail')]
    assert owner.get('/api/inbox/recipients',params={'query':'%'}).json()==[]
    foreign,_=account()
    assert foreign.get('/api/inbox/recipients?query=Lea').json()==[]
    assert all(set(r)=={'name','email','source'} for r in owner.get('/api/inbox/recipients').json())
    with connection(user['id']) as db:
        db.execute('UPDATE mail_accounts SET revoked=true WHERE id=%s',(cfg['id'],))
    assert owner.get('/api/inbox/recipients?query=Bruno').json()==[]
    assert owner.get('/api/inbox/recipients?query=Lea').json()==result


def test_drive_browse_and_private_attachment_preserve_bytes_origin_and_original(inbox_target,monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    folder=owner.post('/api/file-folders',json={'id':str(uuid4()),'name':'Offerten'}).json()
    source=drive_file(owner,user,inbox_target[0],folder=folder['id'])
    root=drive_file(owner,user,inbox_target[0],name='Root.txt',data=b'root')
    assert [f['id'] for f in owner.get('/api/inbox/drive').json()['items']]==[root['id']]
    assert [f['id'] for f in owner.get('/api/inbox/drive',params={'folder':folder['id']}).json()['items']]==[source['id']]
    assert [f['id'] for f in owner.get('/api/inbox/drive?query=Offerte').json()['items']]==[source['id']]
    assert owner.get('/api/inbox/drive',params={'query':'%'}).json()['items']==[]
    assert len(owner.get('/api/drive/inventory').json()['items'])==2
    draft=owner.post('/api/inbox/drafts',json={'id':str(uuid4()),'account_id':cfg['id']}).json()
    path='/api/inbox/drafts/'+draft['id']+'/drive-attachments/'+source['id']
    body=dict(operation_id=str(uuid4()),revision=1,file_revision=source['revision'])
    assert owner.post(path,json={**body,'file_revision':source['revision']+1}).status_code==409
    response=owner.post(path,json=body)
    assert response.status_code==200,response.text
    updated=response.json()
    attachment=updated['attachments'][0]
    assert attachment['name']==source['name'] and attachment['source']==dict(id=source['id'],revision=source['revision'],version=source['version'])
    assert owner.post(path,json=body).json()['revision']==updated['revision']
    assert len(owner.get('/api/inbox/drafts/'+draft['id']).json()['attachments'])==1
    assert owner.get('/api/inbox/drafts/'+draft['id']+'/attachments/'+attachment['id']).content==b'%PDF-1.4\nPrivate synthetic proof'
    assert owner.get('/api/files/'+source['id']).json()['revision']==source['revision']
    edited=owner.put('/api/inbox/drafts/'+draft['id'],json={'id':draft['id'],'account_id':cfg['id'],'revision':updated['revision'],'subject':'Preserve provenance'})
    assert edited.status_code==200,edited.text
    assert edited.json()['attachments'][0]['source']==attachment['source']
    foreign,other,foreign_cfg=setup(monkeypatch,tmp_path)
    alien=foreign.post('/api/inbox/drafts',json={'id':str(uuid4()),'account_id':foreign_cfg['id']}).json()
    assert foreign.post('/api/inbox/drafts/'+alien['id']+'/drive-attachments/'+source['id'],json=body).status_code==404
    assert foreign.get('/api/inbox/drive').json()['items']==[]


def test_drive_copy_rechecks_integrity_and_device_grants(inbox_target,monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    source=drive_file(owner,user,inbox_target[0],name='proof.txt',data=b'exact')
    draft=owner.post('/api/inbox/drafts',json={'id':str(uuid4()),'account_id':cfg['id']}).json()
    _,denied=connect(owner,user,['inbox'])
    assert denied.get('/api/inbox/drive').status_code==403
    path='/api/inbox/drafts/'+draft['id']+'/drive-attachments/'+source['id']
    payload=dict(operation_id=str(uuid4()),revision=1,file_revision=source['revision'])
    assert denied.post(path,json=payload).status_code==403
    device,client=connect(owner,user,['inbox','drive'])
    assert client.get('/api/inbox/drive').status_code==200
    @contextmanager
    def altered(_):yield BytesIO(b'wrong')
    with monkeypatch.context() as changed:
        changed.setattr(files,'open_content',altered)
        assert client.post(path,json=payload).status_code==409
        assert owner.get('/api/inbox/drafts/'+draft['id']).json()['attachments']==[]
    real_statvfs=os.statvfs
    def small_system_temp(path):
        current=real_statvfs(path)
        if str(path)==tempfile.gettempdir():
            values=list(current)
            values[2]=256*1024**2//current.f_frsize
            values[3]=values[4]=255*1024**2//current.f_frsize
            return os.statvfs_result(values)
        return current
    monkeypatch.setattr(os,'statvfs',small_system_temp)
    assert client.post(path,json=payload).status_code==200
    owner.put('/api/devices/'+device['id']+'/permissions',json={'capabilities':['inbox']})
    assert client.get('/api/inbox/drive').status_code==403


def test_inbox_app_can_restore_and_suggest_without_drive(inbox_target,monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    _,client=connect(owner,user,['inbox'])
    assert client.get('/api/inbox/recipients?query=Lea').status_code==200
    draft=client.post('/api/inbox/drafts',json={'id':str(uuid4()),'account_id':cfg['id']}).json()
    path='/api/inbox/drafts/'+draft['id']
    removed=client.post(path+'/decline',json={'revision':draft['revision']}).json()
    restored=client.post(path+'/restore',json={'revision':removed['revision']})
    assert restored.status_code==200,restored.text
    assert restored.json()['state']=='pending'


def test_selected_suggestions_with_empty_next_slot_can_be_sent(inbox_target,monkeypatch,tmp_path):
    from datetime import datetime,timedelta,timezone
    owner,user,cfg=setup(monkeypatch,tmp_path)
    body=dict(id=str(uuid4()),account_id=cfg['id'],subject='Autocomplete',body='Exact message',
              recipient_text={'to':'"Lea Muster" <lea@example.test>, ', 'cc':'"Bruno Baum" <bruno@example.test>, ', 'bcc':''})
    saved=owner.post('/api/inbox/drafts',json=body)
    assert saved.status_code==200,saved.text
    assert saved.json()['recipients']==['lea@example.test'] and saved.json()['cc']==['bruno@example.test']
    response=owner.post('/api/inbox/drafts/'+body['id']+'/approve',json={'revision':1,'send_at':(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()})
    assert response.status_code==200,response.text
    assert response.json()['state']=='scheduled'
