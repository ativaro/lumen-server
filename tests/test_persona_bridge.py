from fastapi.testclient import TestClient
from server.app import app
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
    assert paired.put('/bridge/persona',json=second).status_code==405
    owner.put('/api/devices/'+device['id']+'/permissions',json=dict(capabilities=[],protocol=1)).raise_for_status()
    assert paired.get('/bridge/persona').status_code==403
