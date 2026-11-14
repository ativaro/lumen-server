from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account


def test_persona_account_default_is_current_private_and_independent_of_memory(isolated_database):
    owner,_=account();other,_=account()
    device=owner.post('/api/devices',json=dict(name='Persona Desktop',capabilities=['tasks'])).json()
    paired=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    assert paired.get('/bridge/persona').json()['profile']['name']=='Lumen'
    assert not owner.get('/api/memory/preferences').json()['enabled']
    first=owner.put('/api/persona',json=dict(revision=0,profile=dict(name='Synthetic guide',preset='companion'))).json()
    assert paired.get('/bridge/persona').json()==first
    assert other.get('/api/persona').json()['profile']['name']=='Lumen'
    second=owner.put('/api/persona',json=dict(revision=first['revision'],profile=dict(first['profile'],name='Changed guide'))).json()
    assert paired.get('/bridge/persona').json()==second
    # No writer exists for paired devices: the native owner knows the path and refuses the method.
    assert paired.put('/bridge/persona',json=second).status_code==405
    owner.put('/api/devices/'+device['id']+'/permissions',json=dict(capabilities=[],protocol=1)).raise_for_status()
    assert paired.get('/bridge/persona').status_code==403


def test_mobile_persona_uses_account_revision_and_tasks_scope(isolated_database):
    from test_mobile_scopes import paired_mobile
    owner,user,mobile,device_id=paired_mobile()
    profile=owner.get('/api/persona').json()
    response=mobile.get('/api/persona')
    assert response.status_code==200,response.text
    assert response.json()==profile
    changed=mobile.put('/api/persona',json=dict(revision=profile['revision'],profile=dict(profile['profile'],name='Mobile guide')))
    changed.raise_for_status()
    assert owner.get('/api/persona').json()['profile']['name']=='Mobile guide'
    assert mobile.put('/api/persona',json=dict(revision=profile['revision'],profile=profile['profile'])).status_code==409
    owner.put('/api/devices/'+device_id+'/permissions',json=dict(capabilities=['memory'],protocol=1)).raise_for_status()
    assert mobile.get('/api/persona').status_code==403
    assert mobile.put('/api/persona',json=dict(revision=changed.json()['revision'],profile=profile['profile'])).status_code==403
