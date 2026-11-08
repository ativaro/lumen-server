"""Native callback consumes one signed provider response and retains original review semantics."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from server import inbox_oauth
from server.db import connection
from test_auth import account
from test_inbox_oauth import provider as provider, begin
from test_rust_access import rust_test_database_url


@pytest.mark.parametrize('name', ['google', 'microsoft'])
@pytest.mark.parametrize('variant', ['valid', 'app', 'wrong_nonce', 'missing_scope'])
def test_native_callback_signature_single_use_and_return(provider, monkeypatch, tmp_path, name, variant):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'key'))
    owner, user = account()
    flow, _, params = begin(owner, provider, name)
    if variant == 'wrong_nonce':
        provider['changes']['nonce'] = 'wrong'
    if variant == 'missing_scope':
        provider['token_changes'] = {'scope': 'openid email'}
    tokens = inbox_oauth.provider_json('https://oauth2.googleapis.com/token' if name=='google' else 'https://login.microsoftonline.com/common/oauth2/v2.0/token', {'grant_type': 'authorization_code'})
    keys = inbox_oauth.provider_json('https://synthetic.invalid/keys')
    if variant == 'app':
        with connection(user['id']) as db:
            row = db.execute('SELECT config_cipher FROM inbox_oauth_flows WHERE id=%s',(flow['id'],)).fetchone()
            cfg = inbox_oauth.decrypt(row['config_cipher'])
            db.execute('UPDATE inbox_oauth_flows SET config_cipher=%s WHERE id=%s',(inbox_oauth.encrypt(cfg | {'app_return':True}),flow['id']))
    fixture = tmp_path/'callback-contract.json'
    fixture.write_text(json.dumps(dict(url=rust_test_database_url(), provider=name, state=params['state'][0], tokens=tokens, keys=keys, valid=variant in ('valid','app'), app_return=variant=='app')))
    fixture.chmod(0o600)
    try:
        result = subprocess.run(['cargo','test','--locked','--manifest-path','rust/Cargo.toml','--lib','inbox_oauth::tests::native_callback_contract','--','--ignored','--exact'], cwd=Path(__file__).resolve().parents[1], env={**os.environ,'LUMEN_RUST_TEST_FIXTURE':str(fixture)}, capture_output=True, text=True, timeout=180)
        assert result.returncode == 0, result.stdout+result.stderr
        assert '1 passed' in result.stdout and '0 ignored' in result.stdout
        assert tokens['id_token'] not in result.stdout+result.stderr
        status = owner.get('/api/inbox/oauth/flows/'+flow['id']).json()
        assert status['state'] == ('ready' if variant in ('valid','app') else 'failed')
        if status['state'] == 'ready':
            saved = owner.post('/api/inbox/oauth/flows/'+flow['id']+'/confirm', json={'title':'Callback fixture','store_credentials':True})
            assert saved.status_code == 200, saved.text
            assert saved.json()['address'] == 'alex@example.test'
        else:
            with connection(user['id']) as db:
                assert db.execute('SELECT config_cipher FROM inbox_oauth_flows WHERE id=%s',(flow['id'],)).fetchone()['config_cipher'] == ''
    finally:
        fixture.unlink(missing_ok=True)
