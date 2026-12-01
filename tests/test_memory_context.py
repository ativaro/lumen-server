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

