"""Current read authority does not adopt the original Compose execution."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
import task_oracle as jobs
from database import connection
from paired_mcp import token_user
from test_auth import account
from test_desktop_app_tasks import environment as environment, queued
from test_desktop_app_scopes import app_client
from test_desktop_compose_pause import principal, wait_blocked, expose_corrupt_bound_row
from test_account_sync import share


@pytest.fixture
def result(environment):
    task, _ = queued(environment)
    with connection() as db:
        return db.execute("UPDATE tasks SET state='completed',result='Existing result 世界' WHERE id=%s RETURNING *",
                          (task['id'],)).fetchone()


@pytest.mark.parametrize('reader', ['browser', 'compose'])
def test_actual_getter_rejects_a_deleted_current_reader_session(environment, result, reader):
    owner, user, device, native, *_ = environment
    client = owner if reader == 'browser' else app_client(native, user, device, 'compose')
    actor = principal(client)
    with connection() as db:
        db.execute('DELETE FROM sessions WHERE csrf=%s', (actor['csrf'],))
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403


def test_foreign_editor_cannot_read_private_bound_compose_result(environment, result):
    stranger, person = account()
    assert environment[0].get('/api/tasks/' + str(result['id'])).status_code == 200
    expose_corrupt_bound_row(result, environment[1], person)
    response = stranger.get('/api/tasks/' + str(result['id']))
    assert response.status_code == 403, response.text


def test_id_only_internal_actor_is_not_a_current_browser_credential(environment, result):
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], dict(id=environment[1]['id']))
    assert error.value.status_code == 403








def snapshot():
    with connection() as db:
        return {table: db.execute('SELECT to_jsonb(r) row FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts', 'events')}


def grant(environment, areas, *, device=None):
    owner = environment[0]
    path = '/api/devices/' + (device or environment[2])['id'] + '/data-access'
    owner.put(path, json=dict(areas=areas, revision=owner.get(path).json()['revision'])).raise_for_status()










def mobile_reader(environment):
    from test_mobile_login import phone, start

    owner = environment[0]
    ticket, body = start(owner)
    mobile = phone()
    mobile.post('/api/auth/mobile/claim', json=body).raise_for_status()
    owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={}).raise_for_status()
    response = mobile.post('/api/auth/mobile/exchange', json=body)
    response.raise_for_status()
    mobile.headers['X-Lumen-CSRF'] = response.json()['csrf']
    return mobile, principal(mobile)




def test_mobile_exact_session_must_survive_even_if_another_session_is_live(environment, result):
    from accounts import new_session

    _, actor = mobile_reader(environment)
    with connection() as db:
        _, csrf = new_session(db, actor['id'])
        db.execute('UPDATE sessions SET device_id=%s WHERE csrf=%s', (actor['device_id'], csrf))
        db.execute('DELETE FROM sessions WHERE csrf=%s', (actor['csrf'],))
        assert db.execute('SELECT 1 FROM sessions WHERE device_id=%s AND expires>clock_timestamp()', (actor['device_id'],)).fetchone()
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403


@pytest.mark.parametrize('changes', [dict(csrf=None), dict(desktop_app=None), dict(device_kind='unknown'),
                                   dict(device_kind='mobile'), dict(device_kind='desktop', csrf=''),
                                   dict(desktop_app='compose', csrf='partial', device_kind='desktop')])
def test_incomplete_cookie_or_wrong_native_kind_never_falls_back(environment, result, changes):
    grant(environment, ['tasks'])
    actor = dict(token_user(environment[2]['token']), **changes)
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403




@pytest.mark.parametrize('change', ['revision', 'expiry', 'revoked'])
def test_current_compose_authority_is_rechecked_from_database(environment, result, change):
    actor = principal(environment[4])
    with connection() as db:
        if change == 'revision':
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (actor['device_id'],))
        elif change == 'expiry':
            db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (actor['csrf'],))
        else:
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (actor['device_id'],))
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403


def test_native_shape_cannot_override_actual_mobile_device_kind(environment, result):
    grant(environment, ['tasks'])
    actor = token_user(environment[2]['token'])
    with connection() as db:
        db.execute("UPDATE devices SET kind='mobile' WHERE id=%s", (actor['device_id'],))
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403


def test_current_reader_role_is_sufficient_without_execution_rights(environment, result):
    _, manager = account()
    scope = share(manager, environment[1], 'editor')
    actor = principal(environment[0])
    task = jobs.submit(jobs.NewTask(data_owner=scope, prompt='Actual shared project result', idempotency_key=str(uuid4())), actor)
    with connection() as db:
        db.execute('UPDATE tasks SET state=\'completed\',result=%s WHERE id=%s', (result['result'], task['id']))
        db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s", (scope.project_id, environment[1]['id']))
    row = jobs.get_task(task['id'], actor)
    assert row['result'] == result['result'] and row['can_write'] is False and row['can_control'] is False


@pytest.mark.parametrize('mutation', ['prompt', 'sources', 'proof_origin', 'proof_user'])
def test_changed_known_provenance_is_denied_and_never_legacy(environment, result, mutation):
    with connection() as db:
        if mutation == 'prompt':
            db.execute("UPDATE tasks SET prompt='Changed contract' WHERE id=%s", (result['id'],))
        elif mutation == 'sources':
            db.execute('UPDATE tasks SET attachments=%s WHERE id=%s', (Jsonb([dict(text='Must not be disclosed')]), result['id']))
        elif mutation == 'proof_origin':
            db.execute("UPDATE desktop_app_tasks SET origin='https://other.invalid' WHERE task_id=%s", (result['id'],))
        else:
            db.execute('UPDATE desktop_app_tasks SET user_id=%s WHERE task_id=%s', (uuid4(), result['id']))
    actor = principal(environment[0])
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403 and snapshot() == before












@pytest.mark.parametrize('reader', ['browser', 'compose', 'mobile'])
def test_expiry_after_real_task_share_wait_is_denied(environment, result, reader):
    actor = mobile_reader(environment)[1] if reader == 'mobile' else principal(environment[4] if reader == 'compose' else environment[0])
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    before = snapshot()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (result['id'],))
            attempt = pool.submit(jobs.get_task, result['id'], actor)
            wait_blocked(blocker.info.backend_pid, attempt)
            Event().wait(1.05)
        with pytest.raises(HTTPException) as error:
            attempt.result(timeout=5)
    assert error.value.status_code == 403 and snapshot() == before


def test_current_native_revocation_while_waiting_is_rechecked(environment, result):
    grant(environment, ['tasks'])
    actor = token_user(environment[2]['token'])
    before = snapshot()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE', (actor['device_id'],))
            attempt = pool.submit(jobs.get_task, result['id'], actor)
            # Authority conflicts now fail Busy before the real revocation commits.
            with pytest.raises(HTTPException) as busy:
                attempt.result(timeout=2)
            assert busy.value.status_code == 503 and snapshot() == before
            blocker.execute('UPDATE devices SET revoked=true WHERE id=%s', (actor['device_id'],))
        with pytest.raises(HTTPException) as error:
            jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403






@pytest.mark.parametrize('foreign_editor', [False, True])
def test_conversation_routes_reject_corrupt_known_bound_provenance(environment, result, foreign_editor):
    client = environment[0]
    if foreign_editor:
        client, person = account()
        expose_corrupt_bound_row(result, environment[1], person)
    with connection() as db:
        db.execute("UPDATE tasks SET kind='assistant',conversation_id=id WHERE id=%s", (result['id'],))
    before = snapshot()
    assert client.get('/api/tasks/' + str(result['id'])).status_code == 403
    response = client.get('/api/conversations/' + str(result['id']))
    assert response.status_code == 403, response.text
    listing = client.get('/api/conversations')
    listing.raise_for_status()
    assert str(result['id']) not in {r['id'] for r in listing.json()['items']}
    assert snapshot() == before






def test_history_parent_change_while_ancestor_waits_cannot_add_unchecked_bound_result(environment, result):
    stranger, person = account()
    actor = principal(stranger)
    values = [jobs.submit(jobs.TaskRequest(prompt='Legacy chain', idempotency_key=str(uuid4())), actor) for _ in range(3)]
    middle, tail, root = sorted(values, key=lambda row: row['id'])
    expose_corrupt_bound_row(result, environment[1], person)
    with connection() as db:
        db.execute('UPDATE tasks SET parent_id=%s WHERE id=%s', (middle['id'], root['id']))
        db.execute('UPDATE tasks SET parent_id=%s WHERE id=%s', (tail['id'], middle['id']))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (middle['id'],))
            attempt = pool.submit(stranger.get, '/api/tasks/' + str(root['id']) + '/history')
            wait_blocked(blocker.info.backend_pid, attempt)
            blocker.execute('UPDATE tasks SET parent_id=%s WHERE id=%s', (result['id'], middle['id']))
        response = attempt.result(timeout=5)
    assert response.status_code == 409, response.text
    assert result['result'] not in response.text


def test_normal_assistant_conversation_pagination_and_response_survive(environment):
    owner = environment[0]
    actor = principal(owner)
    tasks = [jobs.submit(jobs.TaskRequest(prompt='Assistant ' + str(i), idempotency_key=str(uuid4())), actor) for i in range(7)]
    first = owner.get('/api/conversations').json()
    assert len(first['items']) == 5 and first['next'] == first['items'][-1]['id']
    second = owner.get('/api/conversations', params=dict(before=first['next'])).json()
    assert len(second['items']) == 2 and second['next'] is None
    assert {r['id'] for r in first['items'] + second['items']} == {str(row['id']) for row in tasks}
    response = owner.get('/api/conversations/' + str(tasks[-1]['id']))
    assert response.status_code == 200 and response.json()['id'] == str(tasks[-1]['id'])


@pytest.mark.parametrize('foreign_editor', [False, True])
@pytest.mark.parametrize('channel', ['detail', 'list', 'conversation', 'conversations'])
def test_joined_root_title_is_a_fenced_payload_contributor(environment, result, foreign_editor, channel):
    client = environment[0]
    scope = result['data_owner']
    if foreign_editor:
        client, person = account()
        scope = expose_corrupt_bound_row(result, environment[1], person)
    actor = principal(client)
    child = jobs.submit(jobs.NewTask(data_owner=scope, prompt='Legacy child', idempotency_key=str(uuid4())), actor)
    marker = 'ROOT-TITLE-MUST-STAY-PRIVATE'
    with connection() as db:
        db.execute('UPDATE tasks SET title=%s WHERE id=%s', (marker, result['id']))
        if not foreign_editor:
            db.execute("UPDATE tasks SET kind='assistant' WHERE id=%s", (result['id'],))
        db.execute('UPDATE tasks SET conversation_id=%s WHERE id=%s', (result['id'], child['id']))
    assert client.get('/api/tasks/' + str(result['id'])).status_code == 403
    paths = dict(detail='/api/tasks/' + str(child['id']), list='/api/tasks',
                 conversation='/api/conversations/' + str(result['id']), conversations='/api/conversations')
    before = snapshot()
    response = client.get(paths[channel])
    if channel in ('detail', 'conversation'):
        assert response.status_code == 403, response.text
    else:
        response.raise_for_status()
        values = response.json()['items'] if channel == 'conversations' else response.json()
        assert str(child['id']) not in {row['id'] for row in values}
    assert marker not in response.text and snapshot() == before


def test_root_outside_actual_owner_join_keeps_null_metadata_fallback(environment, result):
    stranger, _ = account()
    actor = principal(stranger)
    child = jobs.submit(jobs.TaskRequest(prompt='Own legacy child', idempotency_key=str(uuid4())), actor)
    with connection() as db:
        db.execute('UPDATE tasks SET conversation_id=%s WHERE id=%s', (result['id'], child['id']))
    assert stranger.get('/api/tasks/' + str(result['id'])).status_code == 404
    row = stranger.get('/api/tasks/' + str(child['id']))
    assert row.status_code == 200 and row.json()['conversation_title'] is None




