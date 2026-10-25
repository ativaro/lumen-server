"""Current read authority does not adopt the original Compose execution."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from server import desktop_app_tasks as bound, jobs
from server.db import connection
from server.devices import token_user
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


def test_actual_list_rejects_a_deleted_browser_session_even_when_empty(environment):
    actor = principal(environment[0])
    with connection() as db:
        db.execute('DELETE FROM sessions WHERE csrf=%s', (actor['csrf'],))
    with pytest.raises(HTTPException) as error:
        jobs.tasks(actor)
    assert error.value.status_code == 403


def test_empty_compose_list_still_requires_a_current_exact_session(environment):
    actor = principal(environment[4])
    with connection() as db:
        assert not db.execute('SELECT 1 FROM tasks').fetchone()
        db.execute('DELETE FROM sessions WHERE csrf=%s', (actor['csrf'],))
    with pytest.raises(HTTPException) as error:
        jobs.tasks(actor)
    assert error.value.status_code == 403


def test_history_rechecks_the_exact_current_reader_session(environment, result):
    actor = principal(environment[0])
    with connection() as db:
        db.execute('DELETE FROM sessions WHERE csrf=%s', (actor['csrf'],))
    with pytest.raises(HTTPException) as error:
        jobs.task_history(result['id'], actor)
    assert error.value.status_code == 403


def snapshot():
    with connection() as db:
        return {table: db.execute('SELECT to_jsonb(r) row FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts', 'events')}


def grant(environment, areas, *, device=None):
    owner = environment[0]
    path = '/api/devices/' + (device or environment[2])['id'] + '/data-access'
    owner.put(path, json=dict(areas=areas, revision=owner.get(path).json()['revision'])).raise_for_status()


def read(identity, actor, area='tasks'):
    with connection(actor['id']) as db:
        return bound.read_result(db, identity, actor, area=area)


@pytest.mark.parametrize('old_authority', ['logout', 'delete_login', 'expiry', 'revoke_device'])
def test_owner_browser_reopens_same_result_without_old_execution_authority(environment, result, old_authority):
    owner, user, device, native, client, _ = environment
    original = principal(client)
    with connection() as db:
        if old_authority == 'logout':
            db.execute('DELETE FROM sessions WHERE csrf=%s', (original['csrf'],))
        elif old_authority == 'delete_login':
            db.execute('DELETE FROM desktop_app_logins WHERE device_id=%s', (device['id'],))
        elif old_authority == 'expiry':
            db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (original['csrf'],))
        else:
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    before = snapshot()
    actor = principal(owner)
    assert read(result['id'], actor) is True
    row = owner.get('/api/tasks/' + str(result['id'])).json()
    assert row['id'] == str(result['id']) and row['result'] == result['result'] and row['can_control'] is False
    assert jobs.task_history(result['id'], actor)[0]['result'] == result['result']
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:
            bound.access(db, result['id'], original)
    assert error.value.status_code == 403 and snapshot() == before


@pytest.mark.parametrize('another_device', [False, True])
def test_fresh_current_compose_session_reads_without_rebinding(environment, result, another_device):
    from fastapi.testclient import TestClient
    from server.app import app

    owner, user, device, native, *_ = environment
    if another_device:
        device = owner.post('/api/devices', json=dict(name='Lumen current result reader')).json()
        grant(environment, ['translate'], device=device)
        native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    client = app_client(native, user, device, 'compose')
    actor = principal(client)
    before = snapshot()
    assert read(result['id'], actor) is True
    assert jobs.get_task(result['id'], actor)['result'] == result['result']
    assert jobs.tasks(actor, limit=1)[0]['id'] == result['id']
    assert jobs.task_history(result['id'], actor)[0]['id'] == result['id']
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:
            bound.access(db, result['id'], actor)
    assert error.value.status_code == 403 and snapshot() == before
    response = client.get('/api/tasks/' + str(result['id']))
    assert response.status_code == 200, response.text
    assert response.json()['id'] == str(result['id']) and response.json()['result'] == result['result']
    assert snapshot() == before


@pytest.mark.parametrize('shape', ['token', 'tool'])
def test_actual_native_principals_use_current_sql122_not_copied_capabilities(environment, result, shape):
    from server.assistant_tools import principal as tool_principal

    grant(environment, ['tasks'])
    actor = token_user(environment[2]['token']) if shape == 'token' else tool_principal(dict(actor_id=result['actor_id'], tool_device_id=environment[2]['id']))
    assert ('device_kind' in actor) == (shape == 'tool')
    actor['capabilities'] = []
    before = snapshot()
    assert jobs.get_task(result['id'], actor)['result'] == result['result']
    assert read(result['id'], actor) is True and snapshot() == before
    grant(environment, ['translate'])
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403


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


def test_mobile_current_tasks_channel_keeps_metadata_list_shape(environment, result):
    mobile, actor = mobile_reader(environment)
    grant(environment, ['tasks'], device=dict(id=str(actor['device_id'])))
    actor = principal(mobile)
    before = snapshot()
    assert jobs.get_task(result['id'], actor)['result'] == result['result']
    rows = jobs.tasks(actor)
    assert rows[0]['id'] == result['id'] and not {'prompt', 'result'} & rows[0].keys()
    with pytest.raises(HTTPException) as error:
        read(result['id'], actor, 'artifacts')
    assert error.value.status_code == 403 and snapshot() == before


def test_mobile_exact_session_must_survive_even_if_another_session_is_live(environment, result):
    from server.identity import new_session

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


def test_other_app_and_wrong_configured_origin_are_denied(environment, result, monkeypatch):
    grant(environment, ['translate', 'notes'])
    actor = principal(app_client(environment[3], environment[1], environment[2], 'notes'))
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        jobs.tasks(actor)
    assert error.value.status_code == 403
    monkeypatch.setenv('LUMEN_ORIGIN', 'https://other.invalid')
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], principal(environment[0]))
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


def test_known_bound_hidden_from_rls_denies_direct_fence_but_public_id_stays404(environment, result):
    stranger, _ = account()
    actor = principal(stranger)
    with pytest.raises(HTTPException) as error:
        read(result['id'], actor)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 404
    with pytest.raises(HTTPException) as error:
        read(uuid4(), principal(environment[0]))
    assert error.value.status_code == 403


def test_real_native_text_insert_receipt_without_binding_stays_legacy(environment):
    grant(environment, ['tasks', 'translate'])
    actor = token_user(environment[2]['token'])
    task = jobs.submit(jobs.TaskRequest(prompt='Genuine unbound native text', kind='text_transform', idempotency_key=str(uuid4())), actor)
    with connection() as db:
        assert db.execute('SELECT 1 FROM desktop_app_task_inserts WHERE task_id=%s', (task['id'],)).fetchone()
        assert not db.execute('SELECT 1 FROM desktop_app_tasks WHERE task_id=%s', (task['id'],)).fetchone()
    before = snapshot()
    assert read(task['id'], actor) is False
    assert jobs.get_task(task['id'], actor)['id'] == task['id']
    assert jobs.get_task(task['id'], dict(id=actor['id']))['id'] == task['id']
    assert snapshot() == before


def test_compose_list_scope_and_limit_count_only_permitted_rows(environment, result):
    actor = principal(environment[4])
    for _ in range(4):
        task, _ = queued(environment)
        with connection() as db:
            db.execute("UPDATE tasks SET prompt='Invalid bound row' WHERE id=%s", (task['id'],))
    browser = principal(environment[0])
    unrelated = jobs.submit(jobs.TaskRequest(prompt='Unrelated task', idempotency_key=str(uuid4())), browser)
    before = snapshot()
    rows = jobs.tasks(actor, limit=1)
    assert [r['id'] for r in rows] == [result['id']] and unrelated['id'] not in {r['id'] for r in rows}
    assert snapshot() == before
    with pytest.raises(HTTPException) as error:
        jobs.get_task(unrelated['id'], actor)
    assert error.value.status_code == 403


def test_public_history_fences_every_actual_ancestor(environment, result):
    stranger, person = account()
    actor = principal(stranger)
    child = jobs.submit(jobs.TaskRequest(prompt='Own child', idempotency_key=str(uuid4())), actor)
    expose_corrupt_bound_row(result, environment[1], person, 'reader')
    with connection() as db:
        db.execute('UPDATE tasks SET parent_id=%s WHERE id=%s', (result['id'], child['id']))
    assert jobs.get_task(child['id'], actor)['id'] == child['id']
    with pytest.raises(HTTPException) as error:
        jobs.task_history(child['id'], actor)
    assert error.value.status_code == 403


@pytest.mark.parametrize('operation', ['details', 'list', 'history'])
def test_expiry_after_real_payload_construction_prevents_release(environment, result, monkeypatch, operation):
    actor = principal(environment[0])
    name = 'history' if operation == 'history' else 'public_task'
    original = getattr(jobs, name)
    built = []

    def slow_payload(*args):
        value = original(*args)
        built.append(True)
        Event().wait(1.05)
        return value

    monkeypatch.setattr(jobs, name, slow_payload)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    with pytest.raises(HTTPException) as error:
        if operation == 'details':
            jobs.task_details(result['id'], actor)
        elif operation == 'list':
            jobs.tasks(actor)
        else:
            jobs.task_history(result['id'], actor)
    assert error.value.status_code == 403 and built == [True]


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


def test_authorized_reader_holds_logout_until_short_read_commit(environment, result):
    owner = environment[0]
    actor = principal(owner)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(actor['id']) as db:
            row = jobs.get_task(result['id'], actor, transaction=db)
            removal = pool.submit(owner.post, '/api/auth/logout')
            wait_blocked(db.info.backend_pid, removal)
            assert jobs.public_task(row)['result'] == result['result'] and not removal.done()
        assert removal.result(timeout=5).status_code == 200
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403


def test_initial_absence_cannot_become_legacy_after_concurrent_fresh_binding(environment):
    owner, user, _, _, _, original = environment
    actor = principal(owner)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT token_hash FROM sessions WHERE csrf=%s FOR UPDATE', (actor['csrf'],))
            with connection(user['id']) as producer:
                task = jobs.submit(jobs.TaskRequest(prompt='Fresh atomic binding', kind='text_transform', idempotency_key=str(uuid4())), original, transaction=producer)
                attempt = pool.submit(read, task['id'], actor)
                # NOWAIT no longer exercises the old authority-wait classification schedule.
                with pytest.raises(HTTPException) as busy:
                    attempt.result(timeout=2)
                assert busy.value.status_code == 503
    assert read(task['id'], actor) is True
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        read(task['id'], {'id': user['id']})
    assert error.value.status_code == 403 and snapshot() == before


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


@pytest.mark.parametrize('source_mode', ['context', 'attachment'])
@pytest.mark.parametrize('channel', ['detail', 'history', 'list', 'fence'])
def test_compose_rejects_real_unbound_source_tasks_after_source_revocation(environment, source_mode, channel):
    owner, user, device, native, *_ = environment
    note = owner.post('/api/documents', json=dict(title='Source', body='Synthetic private source', ai_allowed=True)).json()
    values = dict(context_ids=[note['id']]) if source_mode == 'context' else dict(attachments=[dict(id=note['id'], kind='note', revision=note['revision'], mode='copy')])
    response = owner.post('/api/tasks', json=dict(prompt='Source-bearing transform', kind='text_transform', idempotency_key=str(uuid4()), **values))
    response.raise_for_status()
    task = response.json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Derived source result' WHERE id=%s", (task['id'],))
    owner.patch('/api/documents/' + note['id'], json=dict(title=note['title'], body=note['body'], revision=note['revision'], ai_allowed=False)).raise_for_status()
    actor = principal(environment[4])
    before = snapshot()
    if channel == 'list':
        assert task['id'] not in {str(row['id']) for row in jobs.tasks(actor)}
    else:
        with pytest.raises(HTTPException) as error:
            if channel == 'detail':
                jobs.get_task(task['id'], actor)
            elif channel == 'history':
                jobs.task_history(task['id'], actor)
            else:
                read(task['id'], actor)
        assert error.value.status_code == 403
    assert snapshot() == before
    # This series restricts the Compose pilot, not existing normal object readers.
    assert owner.get('/api/tasks/' + task['id']).json()['result'] == 'Derived source result'
    grant(environment, ['tasks'])
    assert jobs.get_task(task['id'], token_user(device['token']))['result'] == 'Derived source result'


def test_old_browser_plaintext_and_native_plaintext_replay_remain_readable(environment):
    from server.task_control import Rerun, rerun

    owner, user, device, native, *_ = environment
    browser = jobs.submit(jobs.TaskRequest(prompt='Browser plaintext', kind='text_transform', idempotency_key=str(uuid4())), principal(owner))
    assert browser['tool_device_id'] is None
    grant(environment, ['tasks', 'translate'])
    actor = token_user(device['token'])
    original = jobs.submit(jobs.TaskRequest(prompt='Native plaintext', kind='text_transform', idempotency_key=str(uuid4())), actor)
    with connection() as db:
        original = db.execute("UPDATE tasks SET state='completed' WHERE id=%s RETURNING *", (original['id'],)).fetchone()
    replay = rerun(original['id'], Rerun(revision=original['revision'], request_id=uuid4()), actor)
    current = principal(app_client(native, user, device, 'compose'))
    before = snapshot()
    for value in (browser, original, replay):
        assert read(value['id'], current) is False
        assert jobs.get_task(value['id'], current)['id'] == value['id']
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


def test_native_artifacts_only_reader_does_not_gain_tasks_dto_or_history(environment, result):
    grant(environment, ['artifacts'])
    actor = token_user(environment[2]['token'])
    assert 'device_kind' not in actor and actor['capabilities'] == ['artifacts']
    before = snapshot()
    assert read(result['id'], actor, 'artifacts') is True
    for action in (lambda: jobs.get_task(result['id'], actor), lambda: jobs.task_history(result['id'], actor)):
        with pytest.raises(HTTPException) as error:
            action()
        assert error.value.status_code == 403
    assert snapshot() == before


@pytest.mark.parametrize('change', ['revoke', 'kind', 'foreign_device', 'account'])
def test_artifacts_only_reader_rechecks_actual_device_account_and_grant(environment, result, change):
    grant(environment, ['artifacts'])
    actor = token_user(environment[2]['token'])
    assert read(result['id'], actor, 'artifacts') is True
    if change == 'revoke':
        grant(environment, [])
    elif change == 'foreign_device':
        stranger, _ = account()
        device = stranger.post('/api/devices', json=dict(name='Foreign artifact reader', capabilities=['artifacts'])).json()
        actor = dict(actor, device_id=device['id'])
    else:
        with connection() as db:
            if change == 'kind':
                db.execute("UPDATE devices SET kind='mobile' WHERE id=%s", (actor['device_id'],))
            else:
                db.execute('UPDATE users SET active=false WHERE id=%s', (actor['id'],))
    with pytest.raises(HTTPException) as error:
        read(result['id'], actor, 'artifacts')
    assert error.value.status_code == 403
