from test_auth import account
from database import connection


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


def test_device_language_is_only_a_hint_until_the_person_chooses():
    client, _ = account()
    path = '/api/sync-preferences'
    initial = client.get(path).json()
    assert initial['revision'] == 0 and 'language' not in initial['profile']

    def daily(day):
        return client.post('/api/notes/daily', json={'day': day}).json()['body']

    assert '## Heute wichtig' in daily('2026-12-20')
    client.put('/api/me/timezone', json=dict(timezone='UTC', language='en')).raise_for_status()
    assert client.get(path).json() == initial
    assert '## Important today' in daily('2026-12-21')
    initial['profile']['language'] = 'de'
    client.put(path, json=initial).raise_for_status()
    assert '## Heute wichtig' in daily('2026-12-22')


def test_an_appearance_change_neither_chooses_nor_resets_the_language():
    client, _ = account()
    path = '/api/sync-preferences'
    body = dict(revision=0, enabled=True, profile=dict(appearance='atelier'))
    initial = client.put(path, json=body)
    initial.raise_for_status()
    assert 'language' not in initial.json()['profile']
    for language in ('de', 'en'):
        saved = client.put(path, json=dict(body, revision=client.get(path).json()['revision'],
                                          profile=dict(language=language, appearance='glass')))
        saved.raise_for_status()
        changed = client.put(path, json=dict(body, revision=saved.json()['revision']))
        changed.raise_for_status()
        assert changed.json()['profile'] == dict(language=language, appearance='atelier')


def test_lumen_desktop_always_gets_a_language_and_nothing_is_stored_by_it():
    client, _ = account()
    path = '/api/sync-preferences'
    device = client.post('/api/devices', json=dict(name='Desktop', capabilities=['preferences_sync'])).json()
    auth = {'Authorization': 'Bearer ' + device['token']}

    def desktop():
        return client.get('/bridge/sync-preferences', headers=auth).json()

    # Up to 1.2.0-278 it takes a profile only with both.
    assert desktop() == dict(revision=0, enabled=False, profile=dict(language='de', appearance='glass'))
    client.put('/api/me/timezone', json=dict(timezone='UTC', language='en')).raise_for_status()
    assert desktop()['profile']['language'] == 'en'
    client.put(path, json=dict(revision=0, enabled=True, profile=dict(appearance='atelier'))).raise_for_status()
    assert desktop() == dict(revision=1, enabled=True, profile=dict(language='en', appearance='atelier'))
    assert client.get(path).json()['profile'] == dict(appearance='atelier')
