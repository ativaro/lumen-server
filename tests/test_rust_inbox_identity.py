"""Actual RSA-signed provider claims, altered signatures and wrong OIDC bindings."""
import json
import os
from pathlib import Path
import subprocess

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa


def test_native_provider_identity_signature_and_claims(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())) | {'kid': 'test-key'}
    base = dict(iss='https://accounts.google.com', aud='synthetic-client', sub='subject', nonce='synthetic-nonce', exp=3000, iat=1000, email='alex@example.test', email_verified=True)
    cases = []

    def case(claims, valid, provider='google', tenant='common', keys=None):
        token = jwt.encode(claims, key, algorithm='RS256', headers={'kid': 'test-key'})
        cases.append(dict(provider=provider, tenant=tenant, token=token, keys={'keys': [jwk]} if keys is None else keys, valid=valid))

    case(base, True)
    for change in ({'nonce': 'wrong'}, {'aud': 'other'}, {'azp': 'other'}, {'exp': 1999}, {'iat': 2001}, {'nbf': 2001}, {'iss': 'https://wrong.invalid'}, {'email_verified': False}, {'sub': ''}, {'email': 'A <alex@example.test>'}):
        case(base | change, False)
    case(base, False, keys={'keys': [jwk,jwk]})
    altered = dict(cases[0])
    pieces = altered['token'].split('.')
    pieces[1] = jwt.utils.base64url_encode(json.dumps(base | {'email': 'other@example.test'}).encode()).decode()
    altered.update(token='.'.join(pieces), valid=False)
    cases.append(altered)
    tid = '00000000-1111-2222-3333-444444444444'
    microsoft = base | {'iss': f'https://login.microsoftonline.com/{tid}/v2.0', 'tid': tid, 'preferred_username': 'alex@example.test'}
    case(microsoft, True, 'microsoft')
    case({k: v for k, v in microsoft.items() if k != 'email'}, True, 'microsoft')
    case(microsoft | {'sub': 's'*480}, False, 'microsoft')
    case(microsoft, True, 'microsoft', 'organizations')
    case(microsoft, False, 'microsoft', 'consumers')
    case(microsoft, False, 'microsoft', '00000000-0000-0000-0000-000000000001')
    fixture = tmp_path/'provider-identities.json'
    fixture.write_text(json.dumps(cases))
    fixture.chmod(0o600)
    result = subprocess.run(['cargo','test','--locked','--manifest-path','rust/Cargo.toml','--lib','inbox_identity::tests::signed_provider_identities','--','--ignored','--exact'], cwd=Path(__file__).resolve().parents[1], env={**os.environ,'LUMEN_RUST_TEST_FIXTURE':str(fixture)}, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout+result.stderr
    assert '1 passed' in result.stdout and '0 ignored' in result.stdout
    assert all(row['token'] not in result.stdout+result.stderr for row in cases)
