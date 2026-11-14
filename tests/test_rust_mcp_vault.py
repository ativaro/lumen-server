"""Real native consent, existing encrypted service format, and live login/catalogue revocation."""
import json
import socket
from uuid import uuid4

import pytest
import service_keys

import service_keys as service_access
from database import connection
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from rust_tool_fixture import drive_tools as drive_tools
from test_rust_vault_use import BLOB, setup, tool, SECRET

pytestmark = pytest.mark.usefixtures('vault_storage', 'drive_tools')


@pytest.fixture
def vault(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE', str(tmp_path / 'service-key'))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(('192.0.2.1', 9))
        host = probe.getsockname()[0]
    client, user, body, entry = setup(monkeypatch, 'https://' + host)
    service_access.service_cipher()  # Isolated test key; production code must only read it.
    return client, user, body, entry


def proposal(vault):
    client, user, _, entry = vault
    return tool(client, user, 'lumen_vault_mcp_propose', dict(entry_id=entry['id'], title='Native consent', path='/mcp',
                                                              reason='Synthetic native consent'))


def approve(rust, vault, proposed, changes=None, headers=None):
    client, _, _, entry = vault
    return rust.post('/api/services/mcp/requests/' + str(proposed['id']) + '/approve',
                     headers=auth(client) if headers is None else headers,
                     json={**dict(origin=entry['origin'], url=entry['origin']+'/mcp', token_secret=SECRET), **(changes or {})})


def status(rust, client, proposed):
    return rust.get('/api/vault/assistant/requests/' + str(proposed['id']), headers=auth(client))


def test_native_consent_stores_no_secret_and_replay_cannot_renew(vault, rust_server):
    p = proposal(vault)
    client, user, _, entry = vault
    result = approve(rust_server, vault, p)
    assert result.status_code == 200, result.text
    assert result.json()['state'] == 'completed'
    identity = result.json()['result']['connection_id']
    found = status(rust_server, client, p)
    assert found.status_code == 200, found.text
    assert found.json()['grant_expires'] and not found.json()['target_approval_required']
    assert SECRET not in result.text + found.text
    with connection(user['id']) as db:
        row = db.execute('SELECT * FROM service_access WHERE id=%s', (identity,)).fetchone()
        cfg = service_keys.service_config(row)
        saved = db.execute('SELECT action,result FROM vault_use_requests WHERE id=%s', (p['id'],)).fetchone()
    assert cfg['vault_ref']['entry_id'] == entry['id']
    assert cfg['url'] == '' and cfg['headers'] == {} and cfg['revision'] == 1
    assert SECRET not in json.dumps([cfg, saved], default=str)
    assert approve(rust_server, vault, p).status_code == 409
    assert rust_server.delete('/api/services/mcp/'+identity+'/grant', headers=auth(client)).status_code == 200
    assert status(rust_server, client, p).json()['grant_expires'] is None
    renewed = rust_server.post('/api/services/mcp/'+identity+'/renew', headers=auth(client), json={})
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()['action']['connection_id'] == identity
    assert approve(rust_server, vault, renewed.json()).status_code == 200
    assert status(rust_server, client, renewed.json()).json()['grant_expires']


@pytest.mark.parametrize('change', [
    {'origin': 'https://wrong.invalid'}, {'url': 'http://127.0.0.1/mcp'},
    {'url': 'https://127.0.0.1/mcp'}, {'token_secret': SECRET+'\r\nInjected: yes'},
    {'password': SECRET}, {'url': 'https://wrong.invalid/mcp#fragment'},
])
def test_bad_envelope_has_no_effect_or_secret_echo(vault, rust_server, change):
    p = proposal(vault)
    response = approve(rust_server, vault, p, change)
    assert response.status_code in (400, 403, 422), response.text
    assert SECRET not in response.text
    with connection(vault[1]['id']) as db:
        assert db.execute('SELECT count(*) n FROM service_access').fetchone()['n'] == 0
        assert db.execute('SELECT state FROM vault_use_requests WHERE id=%s', (p['id'],)).fetchone()['state'] == 'pending'


def test_native_consent_checks_csrf_foreign_owner_and_logout(vault, rust_server):
    p = proposal(vault)
    other, _ = account()
    assert approve(rust_server, vault, p, headers=auth(other)).status_code in (404, 409)
    invalid = {**auth(vault[0]), 'X-Lumen-CSRF': 'invalid'}
    assert approve(rust_server, vault, p, headers=invalid).status_code == 403
    assert approve(rust_server, vault, p).status_code == 200
    assert status(rust_server, other, p).status_code == 404
    before = auth(vault[0])
    vault[0].post('/api/auth/logout').raise_for_status()
    assert rust_server.get('/api/vault/assistant/requests/'+str(p['id']), headers=before).status_code == 401


def test_hiding_catalogue_is_permanent_revocation_not_temporary_pause(vault, rust_server):
    p = proposal(vault)
    assert approve(rust_server, vault, p).status_code == 200
    client, _, body, _ = vault
    assert status(rust_server, client, p).json()['grant_expires']
    rust_server.put('/api/vault/assistant/catalogue', headers=auth(client), json={**body, 'entries': []}).raise_for_status()
    assert status(rust_server, client, p).status_code == 404
    rust_server.put('/api/vault/assistant/catalogue', headers=auth(client), json=body).raise_for_status()
    assert status(rust_server, client, p).json()['grant_expires'] is None


def test_api_restart_drops_only_transient_grant(vault, rust_server):
    p = proposal(vault)
    assert approve(rust_server, vault, p).status_code == 200
    assert status(rust_server, vault[0], p).json()['grant_expires']
    rust_server.rust_restart()
    row = status(rust_server, vault[0], p).json()
    assert row['state'] == 'completed' and row['grant_expires'] is None
    with connection(vault[1]['id']) as db:
        assert db.execute('SELECT count(*) n FROM service_access WHERE NOT revoked').fetchone()['n'] == 1



def test_connection_list_uses_native_grants_and_never_exposes_credentials(vault, rust_server):
    client, _, _, _ = vault
    p = proposal(vault)
    response = approve(rust_server, vault, p)
    response.raise_for_status()
    identity = response.json()['result']['connection_id']
    expected = client.get('/api/services/mcp').json()[0]
    current = rust_server.get('/api/services/mcp', headers=auth(client))
    assert current.status_code == 200, current.text
    value = current.json()[0]
    assert value['id'] == identity and value['grant_expires']
    assert {k:v for k,v in value.items() if k!='grant_expires'} == {k:v for k,v in expected.items() if k!='grant_expires'}
    assert SECRET not in current.text and 'config_cipher' not in current.text
    other, _ = account()
    assert rust_server.get('/api/services/mcp',headers=auth(other)).json() == []
    rust_server.delete('/api/services/mcp/'+identity+'/grant',headers=auth(client)).raise_for_status()
    assert rust_server.get('/api/services/mcp',headers=auth(client)).json()[0]['grant_expires'] is None
    assert rust_server.get('/api/services/mcp').status_code == 401


def test_renew_on_stale_catalogue_reports_ended_vault_session(vault, rust_server):
    client, _, body, _ = vault
    response = approve(rust_server, vault, proposal(vault))
    response.raise_for_status()
    identity = response.json()['result']['connection_id']
    client.post('/api/vault/personal/versions/' + str(uuid4()), params=dict(expected=body['version_id']),
                content=BLOB + b'new').raise_for_status()
    renewed = rust_server.post('/api/services/mcp/'+identity+'/renew', headers=auth(client), json={})
    assert renewed.status_code == 409, renewed.text
    assert renewed.json()['detail'] == 'Die Vault-Sitzungsfreigabe ist beendet. Im Tresor erneut freigeben.'
