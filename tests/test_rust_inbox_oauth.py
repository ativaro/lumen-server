"""Persistent native OAuth control works with original flow/token formats."""
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from gateway_app import app
from database import connection
from service_keys import oauth_decrypt, oauth_encrypt
from test_auth import account
from test_inbox_oauth import provider as provider, finish_callback
from test_rust_api import rust_server as rust_server, auth


@pytest.mark.parametrize('name', ['microsoft'])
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
    path = '/api/inbox/oauth/microsoft/start'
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


@pytest.mark.parametrize('name', ['microsoft'])
def test_native_confirmation_reconnect_duplicate_and_secret_binding(request, provider, name):
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    path = prepare_flow(owner,native,provider,name)
    confirm = {'title':'Personal mailbox','store_credentials':True}
    saved = native.post(path+'/confirm',headers=auth(owner),json=confirm)
    assert saved.status_code == 200, saved.text
    row = saved.json()
    assert row['auth_provider'] == name
    # The OAuth fixture has no mailbox. Its token must stay on the test host.
    with connection() as db:
        target = db.execute('SELECT host FROM mail_targets WHERE id=%s', (row['imap_target'],)).fetchone()
        assert target['host'] == '127.0.0.1'
    until = time.monotonic() + 5
    while True:
        check = native.get('/api/inbox/read-checks/mail/' + row['id'], headers=auth(owner)).json()
        if check['state'] != 'checking':
            break
        assert time.monotonic() < until, check
        time.sleep(.05)
    assert check['state'] == 'failed' and 'synthetic-access' not in str(check)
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


# Google's calendars come over a service connection (test_rust_calendar_google), not over a sign-in of Lumen.
@pytest.mark.parametrize('name', ['microsoft'])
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


def test_a_sign_in_begun_for_contacts_never_replaces_the_mail_token(request, provider):
    # Before contacts moved to a service connection such a flow could be waiting for her confirmation.
    from service_keys import oauth_decrypt as decrypt, oauth_encrypt as encrypt
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    path = prepare_flow(owner,native,provider,'microsoft')
    result = native.post(path+'/confirm',headers=auth(owner),json={'title':'Mail','store_credentials':True})
    assert result.status_code == 200, result.text
    identity = result.json()['id']
    waiting = prepare_flow(owner,native,provider,'microsoft',account_id=identity)
    with connection(user['id']) as db:
        flow = waiting.rsplit('/', 1)[1]
        cfg = decrypt(db.execute('SELECT config_cipher FROM inbox_oauth_flows WHERE id=%s',(flow,)).fetchone()['config_cipher'])
        db.execute('UPDATE inbox_oauth_flows SET config_cipher=%s WHERE id=%s',(encrypt(cfg | {'purpose':'contacts'}),flow))
        original = db.execute('SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s',(identity,)).fetchone()['config_cipher']
    refused = native.post(waiting+'/confirm',headers=auth(owner),json={'title':'Contacts','store_credentials':True})
    assert refused.status_code == 409, refused.text
    with connection(user['id']) as db:
        assert db.execute('SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s',(identity,)).fetchone()['config_cipher'] == original


def test_native_confirmation_is_once_only_and_rechecks_account_revision(request, provider):
    from concurrent.futures import ThreadPoolExecutor
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    path = prepare_flow(owner,native,provider,'microsoft')
    payload = {'title':'Single account','store_credentials':True}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _:native.post(path+'/confirm',headers=auth(owner),json=payload),range(2)))
    assert [row.status_code for row in responses] == [200,200]
    assert responses[0].json() == responses[1].json()
    identity = responses[0].json()['id']
    reconnect = prepare_flow(owner,native,provider,'microsoft',account_id=identity)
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
    path = prepare_flow(desktop,native,provider,'microsoft')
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


# Renewing a token about to run out. No provider but the fake one is reached: every renewal here ends without a usable
# token, so the read ends there.
GONE = 'Anbieterzugang abgelaufen oder widerrufen. Konto erneut verbinden.'


def expiring_mailbox(owner, native, provider, name):
    """A connected mailbox whose token is within the renewal margin."""
    provider['subject'] = name
    provider['changes'] = {'email': name + '@example.test', 'preferred_username': name + '@example.test'}
    provider['token_changes'] = {'expires_in': 60}
    path = prepare_flow(owner, native, provider, 'microsoft')
    confirmed = native.post(path + '/confirm', headers=auth(owner), json=dict(title=name, store_credentials=True))
    assert confirmed.status_code == 200, confirmed.text
    box = confirmed.json()['id']
    # The first read renews too; it has to be over before a test counts on what is stored.
    until = time.monotonic() + 5
    while native.get('/api/inbox/read-checks/mail/' + box, headers=auth(owner)).json()['state'] == 'checking':
        assert time.monotonic() < until
        time.sleep(.05)
    return box


class Meanwhile(list):
    """The provider notes a call before it answers: what `do` does happens while a renewal waits."""

    def __init__(self, do):
        super().__init__()
        self.do = do

    def append(self, call):
        if call[1] and call[1].get('grant_type') == 'refresh_token':
            self.do()
        super().append(call)


def test_token_renewals_wait_for_no_place(request, provider):
    native = request.getfixturevalue('rust_server')
    owners = [account()[0] for _ in range(6)]
    boxes = [expiring_mailbox(owner, native, provider, 'box%d' % n) for n, owner in enumerate(owners)]
    provider['token_changes'] = {'token_type': 'revoked'}
    provider['calls'] = Meanwhile(lambda: time.sleep(1.5))
    read = lambda owner, box: native.get('/api/inbox/accounts/' + box + '/folders', headers=auth(owner), timeout=60)
    with ThreadPoolExecutor(max_workers=6) as pool:
        answers = list(pool.map(read, owners, boxes))
    assert [(a.status_code, a.json()['detail']) for a in answers] == [(409, GONE)] * 6


def test_a_renewal_never_replaces_what_was_stored_meanwhile(request, provider):
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    box = expiring_mailbox(owner, native, provider, 'box')
    stored = 'SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s'
    with connection(user['id']) as db:
        cfg = oauth_decrypt(db.execute(stored, (box,)).fetchone()['config_cipher'])
    other = oauth_encrypt({**cfg, 'refresh_token': 'stored-meanwhile'})

    def store():
        with connection(user['id']) as db:
            db.execute('UPDATE inbox_oauth_tokens SET config_cipher=%s WHERE account_id=%s', (other, box))

    provider['token_changes'] = {}
    provider['calls'] = Meanwhile(store)
    answer = native.get('/api/inbox/accounts/' + box + '/folders', headers=auth(owner), timeout=60)
    assert (answer.status_code, answer.json()['detail']) == (409, GONE)
    with connection(user['id']) as db:
        assert db.execute(stored, (box,)).fetchone()['config_cipher'] == other


def test_a_calendar_sign_in_that_no_longer_fits_shows_in_the_account(request, provider):
    from service_keys import oauth_decrypt as decrypt, oauth_encrypt as encrypt
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    path = prepare_flow(owner,native,provider,'microsoft',purpose='calendar')
    result = native.post(path+'/confirm',headers=auth(owner),json={'title':'Calendar','store_credentials':True})
    assert result.status_code == 200, result.text
    identity = result.json()['id']
    read = '/api/inbox/read-checks/calendar/'+identity
    until = time.monotonic() + 5
    while native.get(read,headers=auth(owner)).json()['state'] == 'checking':
        assert time.monotonic() < until
        time.sleep(.05)
    with connection(user['id']) as db:
        cipher = db.execute('SELECT config_cipher FROM calendar_oauth_tokens WHERE account_id=%s',(identity,)).fetchone()['config_cipher']
        db.execute('UPDATE calendar_oauth_tokens SET config_cipher=%s WHERE account_id=%s',
                   (encrypt(decrypt(cipher) | {'client_id':'another'}),identity))
        db.execute("""UPDATE calendar_accounts SET read_check='{"state":"ok","count":1}' WHERE id=%s""",(identity,))
    refused = native.post('/api/calendar/accounts/'+identity+'/sync',headers=auth(owner))
    assert refused.status_code == 424, refused.text
    assert native.get(read,headers=auth(owner)).json()['state'] == 'failed'
