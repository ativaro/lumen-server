"""User-facing addresses must not change the installation used in grants."""
import os
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from database import connection, origin
from test_auth import account
from test_connector import client as desktop
from test_inbox_inputs import drive_file
from test_inbox_tasks import inbox_target as inbox_target
from test_inbox_oauth import provider as provider
from test_rust_api import auth, rust_server as rust_server
from test_rust_code_preview import runner as runner, prepare
from test_rust_mcp_oauth import peer as peer, setup
from test_rust_service_origins import administrator

SECOND = 'https://second.invalid'
MAIN = 'https://main.invalid'


def addresses():
    with connection() as db:
        db.execute("INSERT INTO server_addresses(address,main) VALUES (%s,false),(%s,true)", (SECOND, MAIN))


def test_desktop_pairing_from_link_to_authenticated_request(isolated_database, rust_server, monkeypatch):
    addresses()
    owner, _ = account()
    pending = owner.post('/api/device-pairings', json={'name': 'Desktop'}, headers={'Origin': SECOND, 'Host': 'second.invalid'}).json()
    uri = 'lumen-server://pair?' + urlencode(dict(server=SECOND, id=pending['id'], code=pending['code']))

    def local_request(config, path, body):
        response = rust_server.post(path, headers={'Host': urlsplit(config['server']).netloc}, json=body)
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(desktop, 'request', local_request)
    assert desktop.pairing_request(uri, 'preview')['server'] == SECOND
    paired = desktop.pairing_request(uri, 'approve')
    assert paired['server'] == SECOND
    headers = {'Authorization': 'Bearer ' + paired['token'], 'Host': 'second.invalid'}
    assert rust_server.get('/bridge/me', headers=headers).status_code == 200


def test_desktop_pairing_behind_a_proxy_that_names_an_inner_address(isolated_database, rust_server):
    owner, _ = account()
    pending = owner.post('/api/device-pairings', json={'name': 'Desktop'}).json()
    # Lumen Desktop refuses an answer that names another server than its link did.
    reply = rust_server.post('/bridge/pairings/preview', headers={'Host': '10.0.0.5:8080'}, json=dict(id=pending['id'], code=pending['code']))
    assert reply.status_code == 200 and reply.json()['server'] == origin()


def test_link_inserted_in_mail_uses_the_main_address(inbox_target):
    owner, user = account()
    file = drive_file(owner, user, inbox_target[0])
    addresses()
    path = f"/api/inbox/drive/{file['id']}/link"
    answer = owner.get(path, params={'revision': file['revision']}, headers={'Origin': SECOND})
    assert answer.json()['url'] == MAIN + '/?app=reader&file=' + file['id']


def test_invitation_uses_main_address_even_from_another_sign_in(isolated_database):
    admin, _ = administrator()
    addresses()
    invite = admin.post('/api/people/invitations', headers={'Origin': SECOND}).json()
    assert invite.get('main_address') == MAIN


def test_password_links_use_main_address_in_browser_and_command(isolated_database, rust_server):
    admin, _ = administrator()
    recipient, person = account()
    recipient.put('/api/me/timezone', json={'timezone': 'UTC', 'language': 'en'}).raise_for_status()
    addresses()
    route = f"/api/people/{person['id']}/password-link"
    assert admin.post(route, headers={'Origin': SECOND}).json()['link'].startswith(MAIN + '/#recover=')
    english = {'User-Agent': 'LumenMobile/53 CFNetwork/1600 Darwin/25.0', 'Accept-Language': 'en-GB'}
    notice = recipient.get('/api/notifications/feed', headers=english).json()['items'][0]
    assert notice['title'] == 'Link for a new password created'
    binary = Path(os.environ['CARGO_TARGET_DIR']) / 'debug/lumen-backend'
    result = subprocess.run([binary, 'password-link', person['email']], env=rust_server.rust_env,
                            capture_output=True, text=True, timeout=30, check=True)
    assert any(line.startswith(MAIN + '/#recover=') for line in result.stdout.splitlines())


def test_command_uses_the_same_preview_boundary_as_the_browser(isolated_database, rust_server):
    _, person = account()
    addresses()
    binary = Path(os.environ['CARGO_TARGET_DIR']) / 'debug/lumen-backend'
    for zone, expected in [('preview.main.invalid', MAIN), ('main.invalid', origin())]:
        env = {**rust_server.rust_env, 'LUMEN_CODE_PREVIEW_ORIGIN': 'https://' + zone}
        result = subprocess.run([binary, 'password-link', person['email']], env=env,
                                capture_output=True, text=True, timeout=30, check=True)
        assert any(line.startswith(expected + '/#recover=') for line in result.stdout.splitlines())


def test_microsoft_uses_one_address(provider, rust_server):
    owner, _ = account()
    addresses()
    path = '/api/inbox/oauth/microsoft/start'
    reply = owner.post(path, json={})
    assert reply.json().get('main_address') == MAIN
    assert owner.get('/api/inbox/oauth/providers').json()[0]['redirect_uri'] == MAIN + '/api/inbox/oauth/callback/microsoft'
    # A proxy may name the port as well.
    start = owner.post(path, headers={'Origin': MAIN, 'Host': 'main.invalid:443'}, json={}).json()
    assert start['launch_url'].startswith(MAIN + '/api/inbox/oauth/launch/')
    launch = urlsplit(start['launch_url']).path
    assert rust_server.get(launch, headers={'Host': 'second.invalid'}).status_code == 409
    response = rust_server.get(launch, headers={'Host': 'main.invalid'})
    params = parse_qs(urlsplit(response.headers['location']).query)
    assert params['redirect_uri'] == [MAIN + '/api/inbox/oauth/callback/microsoft']
    with connection() as db:
        db.execute("UPDATE server_addresses SET main=false")
    response = rust_server.get('/api/inbox/oauth/callback/microsoft', headers={'Host': 'main.invalid'},
                               params={'state': params['state'][0], 'code': 'synthetic'})
    assert not provider['calls'] and response.status_code != 303


def test_microsoft_wrong_host_does_not_consume_the_callback(provider, rust_server):
    owner, _ = account()
    addresses()
    headers = {**auth(owner), 'Origin': MAIN, 'Host': 'main.invalid'}
    start = rust_server.post('/api/inbox/oauth/microsoft/start', headers=headers, json={}).json()
    launch = rust_server.get(urlsplit(start['launch_url']).path, headers={'Host': 'main.invalid'})
    params = parse_qs(urlsplit(launch.headers['location']).query)
    provider['nonce'] = params['nonce'][0]
    query = {'state': params['state'][0], 'code': 'synthetic-code'}
    callback = '/api/inbox/oauth/callback/microsoft'

    def saved():
        with connection() as db:
            return db.execute('SELECT state,config_cipher FROM inbox_oauth_flows WHERE id=%s',
                              (start['id'],)).fetchone()

    before = saved()
    assert before['state'] == 'launched'
    wrong = rust_server.get(callback, params=query, headers={'Host': 'second.invalid'})
    assert wrong.status_code != 303 and not provider['calls']
    assert saved() == before
    right = rust_server.get(callback, params=query, headers={'Host': 'main.invalid'})
    assert right.status_code == 303 and saved()['state'] == 'ready'
    assert provider['calls'][0][1]['redirect_uri'] == MAIN + callback


def test_service_sign_in_must_start_on_main(isolated_database, peer, rust_server):
    owner, _, identity = setup(peer)
    addresses()
    route = '/api/services/mcp/' + identity + '/oauth'
    assert rust_server.post(route, headers=auth(owner)).json().get('main_address') == MAIN
    assert rust_server.get(route, headers=auth(owner)).json()['status'] == 'idle'
    assert owner.get('/api/services/directory').json()['redirect'] == MAIN + '/api/services/mcp/oauth/callback'


def test_preview_keeps_the_opening_address(isolated_database, runner, rust_server):
    addresses()
    _, _, _, _, browser, cookie = prepare(rust_server, opener=SECOND)
    page = browser.get('/', headers={'Cookie': '__Host-lumen_preview=' + cookie, 'Accept': 'text/html'})
    assert SECOND in page.text and origin() not in page.text
