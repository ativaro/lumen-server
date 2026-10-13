from test_auth import account
from server.db import connection
from server.devices import issue_device


def test_preferences_are_private_opt_in_validated_and_revision_checked():
    client,user=account();other,stranger=account()
    initial=client.get('/api/sync-preferences').json()
    assert initial['revision']==0 and not initial['enabled']
    body=dict(initial,enabled=True,profile=dict(language='en',appearance='graphite'))
    saved=client.put('/api/sync-preferences',json=body)
    assert saved.status_code==200
    assert client.put('/api/sync-preferences',json=body).status_code==409
    assert not other.get('/api/sync-preferences').json()['enabled']
    assert client.put('/api/sync-preferences',json=dict(body,profile=dict(body['profile'],token='no'))).status_code==422
    with connection(stranger['id']) as db:
        assert not db.execute('SELECT * FROM sync_preferences WHERE user_id=%s',(user['id'],)).fetchone()
    device=client.post('/api/devices',json=dict(name='Preferences test',capabilities=[])).json()
    auth={'Authorization':'Bearer '+device['token']}
    assert client.get('/bridge/sync-preferences',headers=auth).status_code==403
    allowed=client.post('/api/devices',json=dict(name='Preferences allowed',capabilities=['preferences_sync'])).json()
    auth={'Authorization':'Bearer '+allowed['token']}
    assert client.get('/bridge/sync-preferences',headers=auth).json()['profile']['language']=='en'
    updated=saved.json();updated['enabled']=False
    assert client.post('/bridge/sync-preferences',headers=auth,json=updated).status_code==200
