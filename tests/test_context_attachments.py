"""Attachments reuse the current source catalogue and encrypted Drive upload contract."""
from hashlib import sha256
from uuid import uuid4

from server.db import connection
from test_desktop_code_delegation import environment
from test_auth import account


def upload(client, data, name):
    body=dict(name=name,size=len(data),sha256=sha256(data).hexdigest(),mime='text/plain')
    begun=client.post('/api/drive/uploads/'+str(uuid4()),json=body)
    assert begun.status_code==200,begun.text
    path='/api/drive/uploads/'+begun.json()['id']
    chunk=client.put(path+'?offset=0',content=data,headers={'Content-Type':'application/octet-stream'})
    assert chunk.status_code==200,chunk.text
    return path


def test_code_app_upload_and_reference_recheck_grants(isolated_database,tmp_path,monkeypatch):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,device,_,code,_=environment(('code','tasks','drive','artifacts'))
    path=upload(code,b'Clipboard text','Clipboard.txt')
    saved=code.post(path+'/finish',json={})
    assert saved.status_code==200,saved.text
    row=saved.json();ref=dict(id=row['id'],kind='file',revision=row['version'],mode='reference')
    assert code.post('/api/context/capability',json=ref).status_code==200
    assert code.post('/api/context/preview',json=ref).json()['text']=='Clipboard text'
    assert row['id'] in {v['id'] for v in code.get('/api/context/sources?kind=file&query=Clipboard').json()['items']}
    from server import code_native_turns, code_runtime_api, code_runtime_client, engine
    monkeypatch.setattr(engine,'load_config',lambda *args:dict(provider='synthetic',model='synthetic/test'))
    monkeypatch.setattr(engine,'models',lambda **kwargs:[dict(id='synthetic/test',name='Test')])
    monkeypatch.setattr(code_runtime_api,'runtime',lambda *args,**kwargs:{'head':'a'*40})
    monkeypatch.setattr(code_native_turns,'runtime',lambda *args,**kwargs:{'id':'ses_attachment'})
    monkeypatch.setattr(code_runtime_client,'request',lambda *args,**kwargs:{'id':'ses_attachment'})
    entry=code.post('/api/code-library',json={'kind':'code','title':'Attachment check'}).json()
    base='/api/code-library/'+entry['id']+'/runtime'
    assert code.post(base+'/create',json={'entry_revision':1}).status_code==200
    turn=code.post(base+'/turns',json=dict(entry_revision=1,prompt='Read the attachment',mode='plan',
        session_id='ses_attachment',attachments=[ref],idempotency_key=str(uuid4())))
    assert turn.status_code==200,turn.text
    with connection(user['id']) as db:
        refs=db.execute('SELECT attachments FROM tasks WHERE id=%s',(turn.json()['id'],)).fetchone()['attachments']
        assert refs[0]['id']==row['id'] and refs[0]['revision']==row['version']
    pending=upload(code,b'Cannot publish after revocation','Pending.txt')
    access='/api/devices/'+device['id']+'/data-access'
    revision=owner.get(access).json()['revision']
    assert owner.put(access,json={'areas':['code','tasks'],'revision':revision}).status_code==200
    assert code.post(pending+'/finish',json={}).status_code==403
    assert code.post('/api/context/capability',json=ref).status_code==403
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM files WHERE id=%s',(pending.rsplit('/',1)[1],)).fetchone()


def test_search_filters_kind_title_and_preserves_owner_boundary(isolated_database,tmp_path,monkeypatch):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,_=account();stranger,_=account()
    for title in ('Budget 100%.txt','Budget 1000.txt'):
        path=upload(owner,b'synthetic',title)
        assert owner.post(path+'/finish',json={}).status_code==200
    owner.post('/api/documents',json={'title':'Budget note','body':'synthetic','kind':'note'})
    rows=owner.get('/api/context/sources',params={'kind':'file','query':'100%'}).json()['items']
    assert [r['title'] for r in rows]==['Budget 100%.txt']
    assert not stranger.get('/api/context/sources?kind=file&query=Budget').json()['items']
    assert owner.get('/api/context/sources?kind=invalid').status_code==422
