"""Persistent native OAuth control works with original flow/token formats."""
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from gateway_app import app
from database import connection
from test_auth import account
from test_inbox_oauth import provider as provider, finish_callback
from test_rust_api import rust_server as rust_server, auth


@pytest.mark.parametrize('name', ['google', 'microsoft'])
def test_native_oauth_control_keeps_original_state_and_session_binding(request, provider, name):
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    other, _ = account()
    providers = native.get('/api/inbox/oauth/providers', headers=auth(owner))
    assert providers.status_code == 200
    assert providers.json() == owner.get('/api/inbox/oauth/providers').json()
    begun = native.post('/api/inbox/oauth/'+name+'/start', headers=auth(owner), json={})
    assert begun.status_code == 200, begun.text
    flow = begun.json()
    path = '/api/inbox/oauth/flows/'+flow['id']
    assert native.get(path, headers=auth(owner)).json() == owner.get(path).json()
    assert native.get(path, headers=auth(other)).status_code == 404
    browser = TestClient(app)
    launched = browser.get(flow['launch_url'], follow_redirects=False)
    assert launched.status_code == 303, launched.text
    params = parse_qs(urlsplit(launched.headers['location']).query)
    assert params['code_challenge_method'] == ['S256']
    provider['nonce'] = params['nonce'][0]
    assert finish_callback(browser, params, name).status_code == 303
    ready = native.get('/api/inbox/oauth/ready', headers=auth(owner))
    assert ready.status_code == 200 and ready.json() == owner.get('/api/inbox/oauth/ready').json()
    assert ready.json()[0]['id'] == flow['id'] and ready.json()[0]['address'] == 'alex@example.test'
    assert native.get('/api/inbox/oauth/ready', headers=auth(other)).json() == []
    assert 'synthetic-access' not in ready.text and 'synthetic-refresh' not in ready.text
    assert native.post(path+'/cancel', headers=auth(owner)).status_code == 200
    assert native.get(path, headers=auth(owner)).json()['state'] == 'cancelled'
    with connection(user['id']) as db:
        assert db.execute('SELECT config_cipher FROM inbox_oauth_flows WHERE id=%s', (flow['id'],)).fetchone()['config_cipher'] == ''


def test_native_oauth_rejects_expired_wrong_purpose_and_changed_registration(request, provider):
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    path = '/api/inbox/oauth/google/start'
    for payload in ({'purpose': 'other'}, {'purpose': 'contacts'}, {'calendar_id': '00000000-0000-0000-0000-000000000001'}, {'unknown': 1}):
        assert native.post(path, headers=auth(owner), json=payload).status_code == 422
    assert native.post(path, headers={**auth(owner), 'X-Lumen-CSRF': 'wrong'}, json={}).status_code == 403
    started = native.post(path, headers=auth(owner), json={})
    assert started.status_code == 200, started.text
    identity = started.json()['id']
    with connection(user['id']) as db:
        db.execute("UPDATE inbox_oauth_flows SET expires=now()-interval '1 second' WHERE id=%s", (identity,))
    assert native.get('/api/inbox/oauth/flows/'+identity, headers=auth(owner)).status_code == 410
    assert native.post('/api/inbox/oauth/flows/'+identity+'/cancel', headers=auth(owner)).status_code == 410


def prepare_flow(owner, native, provider, name, **body):
    response = native.post('/api/inbox/oauth/'+name+'/start', headers=auth(owner), json=body)
    assert response.status_code == 200, response.text
    flow = response.json()
    launched = native.get(urlsplit(flow['launch_url']).path, follow_redirects=False)
    assert launched.status_code == 303, launched.text
    params = parse_qs(urlsplit(launched.headers['location']).query)
    provider['nonce'] = params['nonce'][0]
    assert finish_callback(TestClient(app), params, name).status_code == 303
    return '/api/inbox/oauth/flows/'+flow['id']


@pytest.mark.parametrize('name', ['google', 'microsoft'])
def test_native_confirmation_reconnect_duplicate_and_secret_binding(request, provider, name):
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    path = prepare_flow(owner,native,provider,name)
    confirm = {'title':'Personal mailbox','store_credentials':True}
    saved = native.post(path+'/confirm',headers=auth(owner),json=confirm)
    assert saved.status_code == 200, saved.text
    row = saved.json()
    assert row['auth_provider'] == name
    assert native.post(path+'/confirm',headers=auth(owner),json=confirm).json() == row
    assert 'synthetic-access' not in saved.text and 'synthetic-refresh' not in saved.text
    with connection(user['id']) as db:
        from service_keys import service_config as credentials
        from service_keys import oauth_decrypt as decrypt
        bound = db.execute('SELECT * FROM mail_accounts WHERE id=%s',(row['id'],)).fetchone()
        assert credentials(bound)['username'] == 'alex@example.test'
        token = db.execute('SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s',(row['id'],)).fetchone()
        assert decrypt(token['config_cipher'])['refresh_token'] == 'synthetic-refresh'
    edited = native.patch('/api/inbox/accounts/'+row['id']+'/settings',headers=auth(owner),json={'revision':1,'title':'Kept name','preferences':{'signature':'Kept signature'}})
    assert edited.status_code == 200, edited.text
    duplicate = prepare_flow(owner,native,provider,name)
    assert native.post(duplicate+'/confirm',headers=auth(owner),json=confirm).status_code == 409
    reconnect = prepare_flow(owner,native,provider,name,account_id=row['id'])
    renewed = native.post(reconnect+'/confirm',headers=auth(owner),json=confirm)
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()['revision'] == 3 and renewed.json()['title'] == 'Kept name'
    assert renewed.json()['preferences']['signature'] == 'Kept signature'
    other, _ = account()
    assert native.post(reconnect+'/confirm',headers=auth(other),json=confirm).status_code == 404


@pytest.mark.parametrize('name', ['google', 'microsoft'])
def test_native_calendar_confirmation_keeps_separate_envelope(request, provider, name):
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    path = prepare_flow(owner,native,provider,name,purpose='calendar')
    result = native.post(path+'/confirm',headers=auth(owner),json={'title':'Calendar fixture','store_credentials':True})
    assert result.status_code == 200, result.text
    assert native.post(path+'/confirm',headers=auth(owner),json={'title':'Ignored','store_credentials':True}).json() == result.json()
    with connection(user['id']) as db:
        from service_keys import oauth_decrypt as decrypt
        assert db.execute('SELECT count(*) n FROM mail_accounts').fetchone()['n'] == 0
        row = db.execute('SELECT config_cipher FROM calendar_oauth_tokens WHERE account_id=%s',(result.json()['id'],)).fetchone()
        cfg = decrypt(row['config_cipher'])
        assert cfg['purpose'] == 'calendar' and cfg['revision'] == 1
    reconnect = prepare_flow(owner,native,provider,name,purpose='calendar',calendar_id=result.json()['id'])
    renewed = native.post(reconnect+'/confirm',headers=auth(owner),json={'title':'Calendar renamed','store_credentials':True})
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()['revision'] == 2 and renewed.json()['title'] == 'Calendar renamed'


def test_native_contact_confirmation_never_replaces_mail_token(request, provider):
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    path = prepare_flow(owner,native,provider,'google')
    result = native.post(path+'/confirm',headers=auth(owner),json={'title':'Mail','store_credentials':True})
    assert result.status_code == 200, result.text
    identity = result.json()['id']
    with connection(user['id']) as db:
        original = db.execute('SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s',(identity,)).fetchone()['config_cipher']
    contact = prepare_flow(owner,native,provider,'google',purpose='contacts',account_id=identity)
    saved = native.post(contact+'/confirm',headers=auth(owner),json={'title':'Contacts','store_credentials':True})
    assert saved.status_code == 200, saved.text
    with connection(user['id']) as db:
        from service_keys import oauth_decrypt as decrypt
        assert db.execute('SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s',(identity,)).fetchone()['config_cipher'] == original
        row = db.execute('SELECT config_cipher FROM inbox_contact_sources WHERE account_id=%s',(identity,)).fetchone()
        assert decrypt(row['config_cipher'])['purpose'] == 'contacts'


def test_native_confirmation_is_once_only_and_rechecks_account_revision(request, provider):
    from concurrent.futures import ThreadPoolExecutor
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    path = prepare_flow(owner,native,provider,'google')
    payload = {'title':'Single account','store_credentials':True}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _:native.post(path+'/confirm',headers=auth(owner),json=payload),range(2)))
    assert [row.status_code for row in responses] == [200,200]
    assert responses[0].json() == responses[1].json()
    identity = responses[0].json()['id']
    reconnect = prepare_flow(owner,native,provider,'google',account_id=identity)
    with connection(user['id']) as db:
        cipher = db.execute('SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s',(identity,)).fetchone()['config_cipher']
    edit = native.patch('/api/inbox/accounts/'+identity+'/settings',headers=auth(owner),json={'title':'Changed','revision':1})
    assert edit.status_code == 200, edit.text
    assert native.post(reconnect+'/confirm',headers=auth(owner),json=payload).status_code == 409
    with connection(user['id']) as db:
        assert db.execute('SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s',(identity,)).fetchone()['config_cipher'] == cipher
        assert db.execute('SELECT count(*) n FROM mail_accounts').fetchone()['n'] == 1


def test_native_oauth_return_is_bound_to_the_original_desktop_session(request, provider):
    from test_desktop_inbox import connect
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    device, desktop = connect(owner,user,['inbox'])
    path = prepare_flow(desktop,native,provider,'google')
    assert native.get('/api/inbox/oauth/ready',headers=auth(owner)).json() == []
    ready = native.get('/api/inbox/oauth/ready',headers=auth(desktop))
    assert ready.status_code == 200 and ready.json()[0]['id'] == path.rsplit('/',1)[-1]
    second = TestClient(app)
    login = second.post('/api/auth/login',json={'email':user['email'],'password':'a sufficiently long test phrase'},headers={'Origin':'http://testserver'})
    login.raise_for_status()
    second.headers['X-Lumen-CSRF'] = login.json()['csrf']
    assert native.get(path,headers=auth(second)).status_code == 404
    assert native.get('/api/inbox/oauth/ready',headers=auth(second)).json() == []
    owner.put('/api/devices/'+device['id']+'/permissions',json={'capabilities':[]}).raise_for_status()
    assert native.post(path+'/confirm',headers=auth(desktop),json={'title':'No longer allowed','store_credentials':True}).status_code == 403
