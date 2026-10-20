import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server.db import connection
from server import code_project_runs as runs
from server import code_project_storage as snapshots
from test_auth import account


@pytest.fixture
def case(isolated_database, monkeypatch, tmp_path):
    from server import storage
    from server.engine import cipher
    a, user = account(); b, foreign = account()
    root = tmp_path / 'objects'; root.mkdir(); (root / '.lumen-storage').write_text('coding-fixture')
    monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps({'coding-fixture': {'path': str(root), 'marker': 'coding-fixture'}}))
    monkeypatch.setattr(storage, 'dedicated', lambda row: row)
    destination = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES(%s,'Coding fixture','filesystem',%s,now(),0,0)", (destination, cipher().encrypt(json.dumps({'root': 'coding-fixture'}).encode()).decode()))
        db.execute("INSERT INTO storage_classes VALUES('app_data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (destination,))
    entry = a.post('/api/code-library', json=dict(kind='code', title='Synthetic coding', definition={'prompt': 'Fix the synthetic test.'})).json()
    with connection(user['id']) as db:
        repo = runs.initialize(db, entry['id'], user, {'main.py': 'value=1\n'}, entry_revision=entry['revision'])
    return a, user, b, foreign, entry, repo


def start(case, key=None, prompt='Set value to 2.'):
    _, user, _, _, entry, repo = case
    with connection(user['id']) as db:
        return runs.start(db, entry['id'], user, prompt=prompt, entry_revision=entry['revision'], repo_revision=repo['revision'], idempotency_key=key or uuid4().hex)


def running(run):
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s", (run['task_id'],))


def test_registry_creates_one_outbox_task_and_rejects_changed_retry(case):
    key = uuid4().hex; first = start(case, key); assert start(case, key)['id'] == first['id']
    with pytest.raises(HTTPException) as error: start(case, key, 'Different intent')
    assert error.value.status_code == 409
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s', (first['task_id'],)).fetchone()['n'] == 1
        assert db.execute('SELECT tools_enabled FROM tasks WHERE id=%s', (first['task_id'],)).fetchone()['tools_enabled'] is False
    with pytest.raises(HTTPException): start(case)


def test_scope_is_rls_private_and_fenced_by_generation_revision_and_cancel(case):
    a, user, _, other, entry, _ = case; run = start(case); running(run)
    with connection(other['id']) as db:
        assert db.execute('SELECT * FROM code_project_runs').fetchall() == []
        assert db.execute('SELECT * FROM code_project_repos').fetchall() == []
        with pytest.raises(HTTPException): runs.guard(db, run['task_id'], run['generation'])
    with connection(user['id']) as db:
        assert str(runs.guard(db, run['task_id'], run['generation'])['entry_id']) == entry['id']
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.guard(db, run['task_id'], run['generation'] + 1)
    assert a.post('/api/tasks/'+str(run['task_id'])+'/cancel').status_code == 200
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.guard(db, run['task_id'], run['generation'])
    assert start(case)['id'] != run['id']


def test_complete_persists_real_files_and_rejects_stale_completion(case):
    _, user, _, _, entry, _ = case; run = start(case); running(run)
    with connection(user['id']) as db:
        result = runs.complete(db, run['task_id'], run['generation'], {'main.py': 'value=2\n', 'tests/test_value.py': 'assert 2 == 2\n'})
    assert snapshots.load(result['snapshot'])['main.py'] == 'value=2\n'
    with connection(user['id']) as db:
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s', (entry['id'],)).fetchone()['revision'] == 2
        with pytest.raises(HTTPException): runs.complete(db, run['task_id'], run['generation'], {'main.py': 'stale'})
    with connection() as db:
        row = db.execute('SELECT header FROM storage_objects WHERE key=%s', (result['snapshot']['object_key'],)).fetchone()
        assert row['header'] is not None


def test_entry_change_or_revoked_owner_prevents_writes(case):
    _, user, _, _, entry, _ = case; run = start(case); running(run)
    with connection() as db: db.execute('UPDATE code_library SET revision=revision+1 WHERE id=%s', (entry['id'],))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.complete(db, run['task_id'], run['generation'], {'main.py': 'not published'})
    with connection() as db: db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
    with connection(user['id']) as db:
        assert db.execute('SELECT * FROM code_project_runs').fetchall() == []


@pytest.mark.parametrize('change', ["generation=generation+1", "lease_until=now()-interval '1 second'"])
def test_expired_or_replaced_worker_cannot_publish(case, change):
    _, user, _, _, _, _ = case; run = start(case); running(run)
    with connection() as db: db.execute('UPDATE tasks SET '+change+' WHERE id=%s', (run['task_id'],))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.complete(db, run['task_id'], run['generation'], {'main.py': 'not published'})


def test_rls_and_column_grants_reject_forged_binding(case):
    import psycopg
    _, user, _, other, entry, repo = case; run = start(case)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection(other['id']) as db:
            db.execute('INSERT INTO code_project_repos(entry_id,owner_id,snapshot) VALUES(%s,%s,%s)', (entry['id'],other['id'],json.dumps(repo['snapshot'])))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute('UPDATE code_project_runs SET generation=generation+1 WHERE id=%s', (run['id'],))
