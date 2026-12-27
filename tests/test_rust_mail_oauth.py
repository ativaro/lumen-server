"""Read original provider envelopes using the existing native PostgreSQL test pattern."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from database import connection
from test_auth import account
from test_inbox_oauth import provider as provider, begin, finish_callback, without_server_setting, APP, ENTERED
from test_rust_access import rust_test_database_url
from test_rust_service_origins import administrator


@pytest.mark.parametrize('name,registered', [('microsoft', 'server'), ('microsoft', 'settings')])
def test_original_oauth_envelope_and_target_binding(provider, monkeypatch, tmp_path, name, registered):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE', str(tmp_path / 'key'))
    if registered == 'settings':  # entered by the administration: the renewal below uses it too
        without_server_setting(monkeypatch)
        assert administrator()[0].put(APP, json=ENTERED).status_code == 200
    owner, _ = account()
    other, _ = account()
    flow, browser, params = begin(owner, provider, name)
    assert finish_callback(browser, params, name).status_code == 303
    response = owner.post('/api/inbox/oauth/flows/' + flow['id'] + '/confirm', json={'title': 'Native OAuth fixture', 'store_credentials': True})
    assert response.status_code == 200, response.text
    account_id = response.json()['id']
    with connection() as db:
        row = db.execute('SELECT imap_target FROM mail_accounts WHERE id=%s', (account_id,)).fetchone()
        target = db.execute('SELECT host,port,tls,protocol,revoked FROM mail_targets WHERE id=%s', (row['imap_target'],)).fetchone()
    url = rust_test_database_url()
    cookie = 'lumen_session=' + owner.cookies.get('lumen_session')
    other_cookie = 'lumen_session=' + other.cookies.get('lumen_session')
    fixture = tmp_path / 'native-token-contract.json'
    fixture.touch(mode=0o600)
    fixture.write_text(json.dumps({'url': url, 'cookie': cookie, 'other_cookie': other_cookie, 'account': account_id, 'provider': name, 'target': target}))
    provider['token_changes'] = {'access_token': 'native-refreshed', 'refresh_token': 'native-rotated'}  # its renewal
    try:
        result = subprocess.run(['cargo', 'test', '--locked', '--manifest-path', 'rust/Cargo.toml', '--lib', 'mail_oauth::tests::existing_token_contract', '--', '--ignored', '--exact'], env={**os.environ, 'LUMEN_RUST_TEST_FIXTURE': str(fixture)}, cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=180)
        output = result.stdout + result.stderr
        for secret in (url, cookie, other_cookie, 'synthetic-access', 'synthetic-refresh', 'synthetic-client-secret'):
            assert secret not in output
        assert result.returncode == 0, output
        assert '1 passed' in output and '0 ignored' in output
        from service_keys import oauth_decrypt as decrypt
        with connection() as db:
            cipher = db.execute('SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s', (account_id,)).fetchone()['config_cipher']
        assert 'native-refreshed' not in cipher and 'native-rotated' not in cipher
        value = decrypt(cipher)
        assert value['access_token'] == 'native-refreshed' and value['refresh_token'] == 'native-rotated'
        assert value['account_id'] == account_id and value['provider'] == name
    finally:
        fixture.unlink(missing_ok=True)
