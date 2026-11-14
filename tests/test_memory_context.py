"""Paired recall shares native account consent, identity, correction and revocation."""
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account


def test_live_account_context_never_requires_replication_and_rejects_old_versions(isolated_database):
    owner, _ = account()
    stranger, _ = account()
    device=owner.post('/api/devices',json=dict(name='Recall',capabilities=['memory'])).json()
    paired=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    path='/bridge/memories/context'
    assert 'memory_context_v1' in paired.get('/bridge/me').json()['sync_features']
    doc=owner.post('/api/documents',json=dict(kind='memory',title='Antworten',body='Kurze Antworten',confirmed=True)).json()
    stranger.post('/api/documents',json=dict(kind='memory',title='Antworten',body='PRIVATE',confirmed=True)).raise_for_status()
    owner.post('/api/documents',json=dict(kind='memory',title='Pending',body='NOT CONFIRMED',confirmed=False)).raise_for_status()
    first=paired.get(path,params={'q':'Antworten'}).json()
    assert first['items']==[dict(id=doc['id'],revision=doc['revision'],title=doc['title'],text=doc['body'])]
    assert paired.post(path+'/validate',json={'stamp':first['stamp']}).json()['valid']
    updated=owner.patch('/api/documents/'+doc['id'],json=dict(revision=doc['revision'],title=doc['title'],body='Ausführliche Antworten')).json()
    assert not paired.post(path+'/validate',json={'stamp':first['stamp']}).json()['valid']
    assert paired.get(path,params={'q':'Antworten'}).json()['items']==[]
    owner.post('/api/memory/permissions',json=dict(confirmed=True,items=[dict(id=doc['id'],revision=updated['revision'])])).raise_for_status()
    updated=owner.get('/api/documents/'+doc['id']).json()
    next=paired.get(path,params={'q':'Antworten'}).json()
    assert next['items'][0]['id']==doc['id'] and next['items'][0]['revision']>doc['revision']
    assert next['items'][0]['text']=='Ausführliche Antworten'
    settings=owner.get('/api/memory/preferences').json()
    owner.put('/api/memory/preferences',json=dict(settings,enabled=False)).raise_for_status()
    assert not paired.post(path+'/validate',json={'stamp':next['stamp']}).json()['valid']
    assert paired.get(path).json()['items']==[]
    settings=owner.get('/api/memory/preferences').json()
    owner.put('/api/memory/preferences',json=dict(settings,enabled=True)).raise_for_status()
    current=paired.get(path).json()
    assert len(current['items'])==1
    owner.delete('/api/documents/'+doc['id'],params={'revision':updated['revision']}).raise_for_status()
    assert not paired.post(path+'/validate',json={'stamp':current['stamp']}).json()['valid']
    assert paired.get(path).json()['items']==[]
    owner.put('/api/devices/'+device['id']+'/permissions',json=dict(capabilities=[],protocol=1)).raise_for_status()
    assert paired.get(path).status_code==403
    assert paired.post(path+'/validate',json={'stamp':first['stamp']}).status_code==403


def test_memory_context_does_not_accept_bad_versions_or_notes_only_devices(isolated_database):
    owner, _=account()
    device=owner.post('/api/devices',json=dict(name='Notes only',capabilities=['notes'])).json()
    client=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    assert client.get('/bridge/memories/context').status_code==403
    assert client.post('/bridge/memories/context/validate',json={'stamp':'x'}).status_code==422


def test_real_desktop_adapter_reads_the_same_web_and_mobile_memory(isolated_database,tmp_path,monkeypatch):
    import os,sys
    from pathlib import Path
    from urllib.error import HTTPError
    import pytest
    source=Path(os.environ.get('LUMEN_TEST_DESKTOP_FILES',str(Path(__file__).resolve().parents[2]/'desktop/files')))
    if not source.is_dir():pytest.skip('Desktop adapter source required')
    monkeypatch.syspath_prepend(str(source))
    from lumen_memory import Memory
    from lumen_store import Store
    import lumen_connect as connector
    from test_mobile_scopes import paired_mobile
    owner,user,mobile,_=paired_mobile()
    device=owner.post('/api/devices',json=dict(name='Desktop memory',capabilities=['memory'])).json()
    config=dict(server='https://memory.example.test',device_id=device['id'],token=device['token'])
    paired=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    def request(config,path,body=None,**kwargs):
        r=paired.get(path) if body is None else paired.post(path,json=body)
        if r.is_error:raise HTTPError(config['server'],r.status_code,'Synthetic API rejection',None,None)
        return r.json()
    monkeypatch.setattr(connector,'read_config',lambda:config)
    monkeypatch.setattr(connector,'request',request)
    memory=Memory(Store(tmp_path/'desktop'));memory.configure(True,False)
    local=memory.remember('Local','PRIVATE LOCAL DATA')
    doc=owner.post('/api/documents',json=dict(kind='memory',title='Antworten',body='Kurz antworten',confirmed=True)).json()
    before=memory.prepare('Antworten','')
    assert before['notes'][0]['id']=='server:'+doc['id']
    assert 'Kurz antworten' in before['context'] and 'PRIVATE LOCAL' not in before['context']
    assert mobile.get('/api/documents/'+doc['id']).json()['body']=='Kurz antworten'
    changed=mobile.patch('/api/documents/'+doc['id'],json=dict(revision=doc['revision'],title=doc['title'],body='Mit Beispielen antworten',confirmed=True)).json()
    assert not memory.valid_prepared(before)
    after=memory.prepare('Antworten','')
    assert after['notes'][0]['revision']==changed['revision']
    assert 'Mit Beispielen' in after['context'] and 'Kurz antworten' not in after['context']
    assert owner.get('/api/documents/'+doc['id']).json()['revision']==changed['revision']
    assert memory.book.read(local['path'])['hash']==local['hash'] and len(memory.scan()['notes'])==1
