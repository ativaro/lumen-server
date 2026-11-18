"""Rust consumes real Python-issued sessions in the existing disposable DB runner."""
import json
import os
import re
from pathlib import Path
import subprocess
from urllib.parse import quote
from uuid import uuid4

import pytest

from psycopg.conninfo import conninfo_to_dict

from database import connection
from test_auth import account
from test_desktop_app_session import connect
from test_mobile_scopes import paired_mobile
from test_project_collections import shared_project


def rust_test_database_url():
    config = conninfo_to_dict(os.environ['LUMEN_DATABASE_URL'])
    if not re.fullmatch(r'lumen_(acceptance_test_[a-f0-9]{12}|case_[a-f0-9]{32})', config['dbname']):
        pytest.skip('Use scripts/test-server.sh; this contract must not modify a shared database.')
    # The database name is the guard: only the test runners create these databases, on any server.
    return 'postgresql://{}:{}@{}:{}/{}'.format(quote(config['user'], safe=''), quote(config['password'], safe=''),
                                              config['host'], config.get('port', '5432'), config['dbname'])


def test_rust_session_and_rls_contract(tmp_path):
    root = Path(__file__).resolve().parents[1]
    url = rust_test_database_url()
    config = conninfo_to_dict(os.environ['LUMEN_DATABASE_URL'])
    a, first = account()
    b, second = account()
    device = a.post('/api/devices', json={'name':'Rust bridge fixture','capabilities':['drive']}).json()
    _, desktop_user, _, _, desktop, _, _ = connect()
    _, mobile_user, mobile, _ = paired_mobile()
    project = shared_project(first, second)
    identities = []
    with connection() as db:
        for user, owner in ((first, first['data_owner']), (second, second['data_owner']), (first, project['data_owner'])):
            identity = uuid4()
            identities.append(str(identity))
            db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note','Rust R04 fixture','synthetic')", (identity, owner, user['id']))
        for user in (first, desktop_user, mobile_user):
            db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))

    def session(client, user):
        return dict(id=str(user['id']), cookie='lumen_session='+client.cookies.get('lumen_session'), csrf=client.headers['X-Lumen-CSRF'])

    fixture = tmp_path / 'rust-access.json'
    fixture.touch(mode=0o600)
    fixture.write_text(json.dumps(dict(url=url, a=session(a, first), b=session(b, second), desktop=session(desktop, desktop_user), mobile=session(mobile, mobile_user), native={'id':device['id'],'token':device['token']}, documents=identities, project=project['id'])))
    env = {**os.environ, 'LUMEN_RUST_TEST_FIXTURE': str(fixture)}
    try:
        result = subprocess.run(['cargo', 'test', '--locked', '--manifest-path', str(root / 'rust/Cargo.toml'), '--lib', 'postgres_contract', '--', '--ignored', '--test-threads=1'],
                                cwd=root, env=env, capture_output=True, text=True, timeout=240)
        output = result.stdout + result.stderr
        for secret in (url, config['password'], device['token'], *[client.cookies.get('lumen_session') for client in (a, b, desktop, mobile)], *[client.headers['X-Lumen-CSRF'] for client in (a, b, desktop, mobile)]):
            assert secret not in output, 'Rust test output exposed a credential.'
        assert result.returncode == 0, output
        assert '1 passed' in output, output
        print(output)
    finally:
        fixture.unlink(missing_ok=True)
