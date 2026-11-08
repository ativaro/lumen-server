"""Synthetic RSA envelopes and isolated sessions; never personal Vault contents."""
import base64
import hashlib
import json
import os
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
import psycopg
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from server.identity import digest
from server.vault_remote_unlock import binding, cleanup
from test_auth import account

PATH = '/api/vault/unlock-requests'
BLOB = bytes.fromhex('03d9a29a67fb4bb501000400') + b'synthetic ciphertext'


@pytest.fixture(scope='module')
def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


def encoded(key, form=serialization.PublicFormat.SubjectPublicKeyInfo):
    return base64.b64encode(key.public_bytes(serialization.Encoding.DER, form)).decode()


def mobile(user):
    client = TestClient(app, headers={'Origin': 'http://testserver'}, client=(uuid4().hex, 50000))
    response = client.post('/api/auth/mobile/password', json={'email': user['email'], 'password': 'a sufficiently long test phrase'})
    assert response.status_code == 200, response.text
    client.headers['X-Lumen-CSRF'] = response.json()['csrf']
    return client


@pytest.fixture
def vault(vault_storage, private_key):
    owner, user = account()
    phone = mobile(user)
    version = str(uuid4())
    assert owner.post('/api/vault/personal/versions/' + version, content=BLOB).status_code == 200
    return owner, user, phone, version, private_key


def make(vault):
    owner, _, _, version, key = vault
    body = {'id': str(uuid4()), 'version_id': version, 'public_key': encoded(key.public_key())}
    response = owner.post(PATH, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def envelope(row, key):
    label = json.dumps(['lumen-vault-remote-v1', row['id'], row['user_id'], row['version_id'], row['public_key'], row['nonce']], separators=(',', ':')).encode()
    cipher = key.public_key().encrypt(b'synthetic client-only key bundle', padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=label))
    return base64.b64encode(cipher).decode(), label


def test_unlock_wakes_native_sender_only_after_commit(vault, monkeypatch):
    from server import vault_remote_unlock
    owner,user,_,version,key=vault
    original=vault_remote_unlock.connection
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL'],autocommit=True) as listener:
        listener.execute('LISTEN lumen_vault_unlock')

        @contextmanager
        def before_commit(user_id=None):
            with original(user_id) as db:
                yield db
                assert list(listener.notifies(timeout=0.05)) == []

        with monkeypatch.context() as patch:
            patch.setattr(vault_remote_unlock,'connection',before_commit)
            row=make(vault)
        assert [note.payload for note in listener.notifies(timeout=0.2,stop_after=1)] == [row['id']]
        body={'id':row['id'],'version_id':version,'public_key':encoded(key.public_key())}
        assert owner.post(PATH,json=body).status_code==409
        assert list(listener.notifies(timeout=0.05)) == []

        @contextmanager
        def rollback(user_id=None):
            with original(user_id) as db:
                yield db
                raise RuntimeError('synthetic rollback')

        body['id']=str(uuid4())
        with monkeypatch.context() as patch:
            patch.setattr(vault_remote_unlock,'connection',rollback)
            response=owner.post(PATH,json=body)
            assert response.status_code==500
            assert 'synthetic rollback' not in response.text
        assert list(listener.notifies(timeout=0.05)) == []
        with connection(user['id']) as db:
            assert db.execute('SELECT id FROM vault_unlock_requests WHERE id=%s',(body['id'],)).fetchone() is None


def test_real_rsa_roundtrip_status_has_no_ciphertext_and_consumes_once(vault):
    owner, _, phone, _, key = vault
    row = make(vault)
    assert row['state'] == 'pending' and len(row['verification_code']) == 6
    ciphertext, label = envelope(row, key)
    assert binding(row) == label
    assert row['verification_code'] == f"{int.from_bytes(hashlib.sha256(label).digest()[:4], 'big') % 1000000:06d}"
    assert phone.get(PATH).json() == [row]
    assert owner.get(PATH).status_code == 403
    assert owner.post(PATH + '/' + row['id'] + '/approve', json={'ciphertext': ciphertext}).status_code == 403
    assert phone.post(PATH + '/' + row['id'] + '/approve', json={'ciphertext': ciphertext}).status_code == 200
    status = owner.get(PATH + '/' + row['id'])
    assert status.status_code == 200 and status.json()['state'] == 'approved'
    assert 'ciphertext' not in status.text and 'session' not in status.text
    assert status.headers['cache-control'] == 'no-store'
    assert phone.get(PATH).json() == []
    assert phone.post(PATH + '/' + row['id'] + '/consume').status_code == 403
    response = owner.post(PATH + '/' + row['id'] + '/consume')
    assert response.status_code == 200 and response.json() == {'ciphertext': ciphertext}
    cipher = base64.b64decode(response.json()['ciphertext'])
    assert key.decrypt(cipher, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=label)) == b'synthetic client-only key bundle'
    with pytest.raises(ValueError):
        key.decrypt(cipher, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=label + b'changed'))
    assert owner.post(PATH + '/' + row['id'] + '/consume').status_code == 409
    assert phone.post(PATH + '/' + row['id'] + '/approve', json={'ciphertext': ciphertext}).status_code == 409
    with connection() as db:
        assert db.execute('SELECT ciphertext FROM vault_unlock_requests WHERE id=%s', (row['id'],)).fetchone()['ciphertext'] is None


def test_user_exact_requester_session_csrf_and_pairing_boundaries(vault):
    owner, user, phone, _, key = vault
    row = make(vault)
    ciphertext, _ = envelope(row, key)
    stranger, stranger_user = account()
    stranger_phone = mobile(stranger_user)
    second_session = mobile(user)
    # Another ordinary browser session from the same account is not the requester.
    peer = TestClient(app, headers={'Origin': 'http://testserver'})
    login = peer.post('/api/auth/login', json={'email': user['email'], 'password': 'a sufficiently long test phrase'}).json()
    peer.headers['X-Lumen-CSRF'] = login['csrf']
    for client in (peer, stranger):
        assert client.get(PATH + '/' + row['id']).status_code == 404
        assert client.post(PATH + '/' + row['id'] + '/consume').status_code == 404
        assert client.post(PATH + '/' + row['id'] + '/cancel').status_code == 404
    assert stranger_phone.get(PATH).json() == []
    assert stranger_phone.post(PATH + '/' + row['id'] + '/approve', json={'ciphertext': ciphertext}).status_code == 404
    assert phone.post(PATH + '/' + row['id'] + '/approve', json={'ciphertext': ciphertext}, headers={'X-Lumen-CSRF': 'wrong'}).status_code == 403
    assert second_session.post(PATH + '/' + row['id'] + '/decline').status_code == 200
    assert owner.post(PATH + '/' + row['id'] + '/consume').status_code == 409


@pytest.mark.parametrize('mode', ['requester_logout', 'requester_expiry', 'requester_device_revoked', 'requester_revision', 'mobile_revoke', 'mobile_revision', 'new_version', 'expiry', 'disabled'])
def test_stale_authorities_and_vault_versions_cannot_release(vault, mode):
    owner, user, phone, version, key = vault
    # Enrol requester as a Desktop Vault session for real revision/revocation coverage.
    if mode in ('requester_device_revoked', 'requester_revision'):
        from test_desktop_app_session import paired
        from test_desktop_vault import connect
        owner, user, device, native = paired()
        requester = connect(owner, user, device, native)
        phone = mobile(user)
        version = str(uuid4())
        requester.post('/api/vault/personal/versions/' + version, content=BLOB).raise_for_status()
        vault = requester, user, phone, version, key
    else:
        requester = owner
    row = make(vault)
    ciphertext, _ = envelope(row, key)
    assert phone.post(PATH + '/' + row['id'] + '/approve', json={'ciphertext': ciphertext}).status_code == 200
    if mode == 'requester_logout':
        requester.post('/api/auth/logout').raise_for_status()
    elif mode == 'new_version':
        requester.post('/api/vault/personal/versions/' + str(uuid4()) + '?expected=' + version, content=BLOB + b'2').raise_for_status()
    else:
        with connection() as db:
            if mode == 'requester_expiry':
                db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=%s", (digest(requester.cookies['lumen_session']),))
            elif mode == 'requester_device_revoked':
                db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
            elif mode == 'requester_revision':
                db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device['id'],))
            elif mode == 'mobile_revoke':
                db.execute('UPDATE devices SET revoked=true WHERE id=(SELECT device_id FROM sessions WHERE token_hash=%s)', (digest(phone.cookies['lumen_session']),))
            elif mode == 'mobile_revision':
                db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=(SELECT device_id FROM sessions WHERE token_hash=%s)', (digest(phone.cookies['lumen_session']),))
            elif mode == 'disabled':
                db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
            else:
                db.execute("UPDATE vault_unlock_requests SET expires=now()-interval '1 second' WHERE id=%s", (row['id'],))
    assert requester.post(PATH + '/' + row['id'] + '/consume').status_code in (401, 403, 410)
    if mode.startswith('requester_') or mode in ('new_version', 'expiry'):
        assert phone.get(PATH).json() == []
        assert phone.post(PATH + '/' + row['id'] + '/approve', json={'ciphertext': ciphertext}).status_code == 410
    if mode == 'expiry':
        with connection() as db:
            cleanup(db)
            stored = db.execute('SELECT ciphertext,state FROM vault_unlock_requests WHERE id=%s', (row['id'],)).fetchone()
            assert stored == {'ciphertext': None, 'state': 'expired'}


def test_strict_spki_ciphertext_and_uuid_validation(vault):
    owner, _, phone, version, key = vault
    invalid_keys = [encoded(rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()),
                    encoded(ec.generate_private_key(ec.SECP256R1()).public_key()),
                    encoded(key.public_key(), serialization.PublicFormat.PKCS1),
                    encoded(key.public_key()) + '\n', base64.b64encode(b'not DER').decode()]
    for value in invalid_keys:
        response = owner.post(PATH, json={'id': str(uuid4()), 'version_id': version, 'public_key': value})
        assert response.status_code == 422, response.text
        assert value not in response.text
    row = make(vault)
    for value in ['private-invalid', base64.b64encode(b'a' * 383).decode(), '!' * 512]:
        response = phone.post(PATH + '/' + row['id'] + '/approve', json={'ciphertext': value})
        assert response.status_code == 422 and value not in response.text
    assert owner.post(PATH, json={'id': row['id'], 'version_id': version, 'public_key': row['public_key']}).status_code == 409
    assert owner.post(PATH, json={'id': str(uuid4()), 'version_id': str(uuid4()), 'public_key': row['public_key']}).status_code == 409
    assert phone.get(PATH + '/' + row['id']).status_code == 403
    assert owner.get(PATH + '/not-a-uuid').status_code == 422


def test_concurrent_consumers_rate_limit_and_cleanup(vault):
    owner, _, phone, _, key = vault
    row = make(vault)
    ciphertext, _ = envelope(row, key)
    phone.post(PATH + '/' + row['id'] + '/approve', json={'ciphertext': ciphertext}).raise_for_status()
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: owner.post(PATH + '/' + row['id'] + '/consume').status_code, range(2)))
    assert sorted(statuses) == [200, 409]
    for _ in range(3):
        make(vault)
    payload = {'id': str(uuid4()), 'version_id': row['version_id'], 'public_key': row['public_key']}
    assert owner.post(PATH, json=payload).status_code == 429
    for request in phone.get(PATH).json():
        owner.post(PATH + '/' + request['id'] + '/cancel').raise_for_status()
    for _ in range(6):
        request = make(vault)
        owner.post(PATH + '/' + request['id'] + '/cancel').raise_for_status()
    assert owner.post(PATH, json=payload).status_code == 429
    with connection() as db:
        db.execute("UPDATE vault_unlock_requests SET expires=now()-interval '9 minutes' WHERE user_id=%s", (row['user_id'],))
        cleanup(db)
        assert not db.execute('SELECT 1 FROM vault_unlock_requests WHERE user_id=%s', (row['user_id'],)).fetchone()
