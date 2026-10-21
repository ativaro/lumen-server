"""Coding generations keep the original browser/device contract, never fresh grants."""
import pytest
from fastapi import HTTPException

from server.db import connection
from server import code_project_runs as runs
from test_code_project_runs import case, start, running, native_device, grant_native


def test_real_browser_start_records_account_origin_and_cannot_be_rebound(case):
    run = start(case)
    with connection() as db:
        proof = db.execute('SELECT * FROM code_project_origins WHERE run_id=%s', (run['id'],)).fetchone()
    assert proof and proof['owner_id'] == case[1]['id'] and proof['device_id'] is None
    assert proof['permissions_revision'] is None


def test_revoke_then_regrant_same_device_does_not_revive_coding_run(case):
    from server.devices import token_user
    owner, user, other, foreign, entry, repo = case
    device = native_device(owner, ['code', 'tasks', 'artifacts'])
    principal = token_user(device['token'])
    run = start((owner, principal, other, foreign, entry, repo))
    running(run)
    grant_native(owner, device['id'], ['code'])
    grant_native(owner, device['id'], ['code', 'tasks', 'artifacts'])
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:
            runs.guard(db, run['task_id'], run['generation'])
    assert error.value.status_code == 403


def test_missing_or_substituted_original_device_never_becomes_browser(case):
    from server.devices import token_user
    owner, user, other, foreign, entry, repo = case
    device = native_device(owner, ['code', 'tasks', 'artifacts'])
    run = start((owner, token_user(device['token']), other, foreign, entry, repo))
    running(run)
    with connection() as db:
        db.execute('UPDATE tasks SET tool_device_id=NULL WHERE id=%s', (run['task_id'],))
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:
            runs.guard(db, run['task_id'], run['generation'])
    assert error.value.status_code == 403


def test_null_expected_device_revision_is_not_fresh_authority(case):
    from psycopg.errors import InsufficientPrivilege
    run = start(case)
    device = native_device(case[0], ['code', 'tasks', 'artifacts'])
    with pytest.raises(InsufficientPrivilege):
        with connection(case[1]['id']) as db:
            db.execute('SELECT lumen_bind_code_project_origin(%s,%s,NULL,NULL)', (run['id'], device['id']))


def test_old_unbound_run_is_not_adoptable_with_a_new_browser_session(case):
    from psycopg.errors import InsufficientPrivilege
    run = start(case)
    with connection() as db:
        db.execute('DELETE FROM code_project_origins WHERE run_id=%s', (run['id'],))
    with pytest.raises(InsufficientPrivilege):
        with connection(case[1]['id']) as db:
            db.execute('SELECT lumen_bind_code_project_origin(%s,NULL,NULL,%s)',
                       (run['id'], case[0].headers['X-Lumen-CSRF']))


def test_original_device_revocation_blocks_owner_task_and_artifact_readback(case):
    from server.devices import token_user
    from test_code_project_readers import publish
    owner, user, other, foreign, entry, repo = case
    device = native_device(owner, ['code', 'tasks', 'artifacts'])
    local = owner, token_user(device['token']), other, foreign, entry, repo
    _, run, result, _, _, _ = publish(local)
    path = '/api/tasks/' + str(run['task_id'])
    artifact = '/api/files/' + result['artifact_id'] + '/content'
    assert owner.get(path).status_code == 200
    assert owner.get(artifact).status_code == 200
    grant_native(owner, device['id'], ['code'])
    grant_native(owner, device['id'], ['code', 'tasks', 'artifacts'])
    assert owner.get(path).status_code == 403
    assert owner.get(artifact).status_code == 403


def test_missing_private_origin_never_falls_back_to_generic_task_access(case):
    run = start(case)
    with connection() as db:
        db.execute('DELETE FROM code_project_origins WHERE run_id=%s', (run['id'],))
    assert case[0].get('/api/tasks/' + str(run['task_id'])).status_code == 403
    running(run)
    with pytest.raises(HTTPException) as error:
        with connection(case[1]['id']) as db:
            runs.guard(db, run['task_id'], run['generation'])
    assert error.value.status_code == 403


def test_removed_run_preserves_private_task_origin_and_cannot_become_plain_chat(case):
    run = start(case)
    with connection() as db:
        db.execute('DELETE FROM code_project_runs WHERE id=%s', (run['id'],))
        assert db.execute('SELECT 1 FROM code_project_origins WHERE task_id=%s', (run['task_id'],)).fetchone()
    assert case[0].get('/api/tasks/' + str(run['task_id'])).status_code == 403


def test_code_without_tasks_cannot_create_a_run_or_queue_side_effect(case):
    from server.devices import token_user
    owner, user, other, foreign, entry, repo = case
    device = native_device(owner, ['code', 'artifacts'])
    with connection(user['id']) as db:
        before = db.execute('SELECT count(*) n FROM tasks').fetchone()['n']
    with pytest.raises(HTTPException) as error:
        start((owner, token_user(device['token']), other, foreign, entry, repo))
    assert error.value.status_code == 403
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == before
        assert not db.execute('SELECT 1 FROM code_project_runs WHERE entry_id=%s', (entry['id'],)).fetchone()


def test_generic_rerun_cannot_leave_the_coding_file_contract(case):
    from uuid import uuid4
    run=start(case)
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed',error='Synthetic retry' WHERE id=%s",(run['task_id'],))
        before=db.execute('SELECT count(*) n FROM tasks').fetchone()['n']
    response=case[0].post('/api/tasks/'+str(run['task_id'])+'/rerun',json={'request_id':str(uuid4()),'revision':1})
    assert response.status_code==409 and 'Lumen Code' in response.text,response.text
    with connection() as db:assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n']==before
