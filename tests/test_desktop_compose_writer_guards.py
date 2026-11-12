"""Current result visibility never grants authority to mutate an old Compose task."""
from uuid import UUID, uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from server import jobs, proposals, task_control
from server.db import connection
from server.devices import token_user
from test_auth import account
from test_desktop_app_scopes import app_client
from test_desktop_app_tasks import environment as environment
from test_desktop_compose_pipeline import pipeline as pipeline, seeded, wait_blocked


def principal(client):
    actor = client.get('/api/me').json()['user']
    for key in ('id', 'device_id'):
        if actor.get(key):
            actor[key] = UUID(actor[key])
    return actor


@pytest.fixture
def writer(pipeline):
    owner, user, device, native, *_ = pipeline
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate', 'tasks', 'memory'],
                         'revision': owner.get(path).json()['revision']}).raise_for_status()
    client = app_client(native, user, device, 'compose')
    return owner, user, device, native, client, principal(client)


def completed(writer):
    task = seeded(writer)
    with connection() as db:
        return db.execute("UPDATE tasks SET state='completed',result='Existing Compose result' WHERE id=%s RETURNING *",
                          (task['id'],)).fetchone()


def snapshot():
    with connection() as db:
        return {table: db.execute('SELECT to_jsonb(r) row FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts', 'proposals', 'documents', 'events', 'routines')}


def old_proposal(writer, task, *, applied=False):
    owner, user, *_ = writer
    owner.put('/api/knowledge-permissions', json=dict(collection='Work', allowed=True, edit_notes=True, revision=0)).raise_for_status()
    note = owner.post('/api/documents', json=dict(title='Original note', body='Keep this body', collection='Work')).json()
    before = dict(title=note['title'], body=note['body'], kind='note', revision=note['revision'], source_task=None)
    identity = uuid4()
    with connection() as db:
        db.execute("INSERT INTO proposals(id,task_id,data_owner,author_id,document_id,document_revision,title,body,before,state) VALUES(%s,%s,%s,%s,%s,%s,'Changed note','Must not replace',%s,%s)",
                   (identity, task['id'], task['data_owner'], user['id'], note['id'], note['revision'],
                    Jsonb(before), 'applied' if applied else 'pending'))
        if applied:
            db.execute("UPDATE documents SET title='Previously applied',body='Previously applied body',revision=revision+1 WHERE id=%s", (note['id'],))
    return identity, note


@pytest.mark.parametrize('operation', ['cancel', 'dismiss', 'rerun'])
def test_owner_browser_can_read_but_cannot_control_bound_task(writer, operation):
    owner, *_ = writer
    task = seeded(writer) if operation == 'cancel' else completed(writer)
    path = '/api/tasks/' + str(task['id'])
    assert owner.get(path).status_code == 200
    before = snapshot()
    body = dict(revision=task['revision'], request_id=str(uuid4())) if operation == 'rerun' else {}
    response = owner.post(path + '/' + operation, json=body)
    assert response.status_code == 403, response.text
    assert snapshot() == before


def test_automatic_finish_cannot_apply_a_bound_text_proposal(writer):
    task = completed(writer)
    identity, note = old_proposal(writer, task)
    before = snapshot()
    proposals.finish(task)
    assert snapshot() == before, 'Pure Compose has no task-linked proposal authority'
    with connection() as db:
        assert db.execute('SELECT state FROM proposals WHERE id=%s', (identity,)).fetchone()['state'] == 'pending'
        assert db.execute('SELECT body FROM documents WHERE id=%s', (note['id'],)).fetchone()['body'] == 'Keep this body'


def control(task, operation, actor, request_id=None):
    if operation == 'cancel':
        return jobs.cancel_task(task['id'], actor)
    if operation == 'dismiss':
        return jobs.dismiss_task(task['id'], actor)
    return task_control.rerun(task['id'], task_control.Rerun(revision=task['revision'], request_id=request_id or uuid4()), actor)


@pytest.mark.parametrize('operation', ['cancel', 'dismiss', 'rerun'])
@pytest.mark.parametrize('reader', ['fresh', 'native', 'foreign'])
def test_read_or_native_identity_never_adopts_old_control_authority(writer, operation, reader):
    owner, user, device, native, client, actor = writer
    task = seeded(writer) if operation == 'cancel' else completed(writer)
    if reader == 'fresh':
        actor = principal(app_client(native, user, device, 'compose'))
    elif reader == 'native':
        actor = token_user(device['token'])
    else:
        other, _ = account()
        actor = principal(other)
    if reader != 'foreign':
        assert jobs.get_task(task['id'], actor)['id'] == task['id']
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        control(task, operation, actor)
    assert error.value.status_code == (404 if reader == 'foreign' else 403)
    assert snapshot() == before


@pytest.mark.parametrize('operation', ['cancel', 'dismiss', 'rerun'])
def test_original_session_retains_its_actual_control_authority(writer, operation):
    task = seeded(writer) if operation == 'cancel' else completed(writer)
    original = writer[-1]
    result = control(task, operation, original)
    if operation == 'cancel':
        assert result['state'] == 'cancelled'
    elif operation == 'dismiss':
        assert result == {'ok': True}
    else:
        assert result['id'] != task['id'] and result['rerun_of'] == task['id']
        with connection(original['id']) as db:
            from server.desktop_app_tasks import access
            assert access(db, result['id'], original)


# Revoke and undo exist only as native routes; the original actor keeps the Python helpers.
@pytest.mark.parametrize('channel,operation', [('browser', 'propose'), ('browser', 'apply'), ('browser', 'revoke'), ('browser', 'undo'),
                                               ('original', 'propose'), ('original', 'apply')])
def test_bound_text_has_no_task_linked_proposal_mutation(writer, channel, operation):
    owner, *_ = writer
    task = completed(writer)
    identity, _ = old_proposal(writer, task, applied=operation == 'undo')
    before = snapshot()
    if channel == 'browser':
        if operation == 'propose':
            response = owner.post('/api/tasks/' + str(task['id']) + '/proposals', json=dict(title='Rejected', body='Rejected'))
        elif operation == 'revoke':
            response = owner.delete('/api/proposals/' + str(identity))
        else:
            response = owner.post('/api/proposals/' + str(identity) + ('/approve' if operation == 'apply' else '/undo'))
        assert response.status_code == 403, response.text
    else:
        with pytest.raises(HTTPException) as error:
            if operation == 'propose':
                proposals.propose(task['id'], proposals.Proposal(title='Rejected', body='Rejected'), writer[-1])
            else:
                getattr(proposals, operation)(identity, writer[-1])
        assert error.value.status_code == 403
    assert snapshot() == before


def test_automatic_apply_is_guarded_without_borrowing_a_request_principal(writer):
    task = completed(writer)
    identity, _ = old_proposal(writer, task)
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        proposals.apply(identity, dict(id=task['actor_id']), generation=task['generation'])
    assert error.value.status_code == 403 and snapshot() == before


def test_rerun_early_replay_still_requires_original_control(writer):
    task = completed(writer)
    request_id = uuid4()
    first = control(task, 'rerun', writer[-1], request_id)
    assert control(task, 'rerun', writer[-1], request_id)['id'] == first['id']
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        control(task, 'rerun', principal(writer[0]), request_id)
    assert error.value.status_code == 403 and snapshot() == before


@pytest.mark.parametrize('operation', ['cancel', 'dismiss'])
def test_expiry_after_control_wait_rolls_back_every_task_mutation(writer, operation):
    task = seeded(writer) if operation == 'cancel' else completed(writer)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (writer[-1]['csrf'],))
    before = snapshot()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(writer[-1]['id']) as reader:
            from server.desktop_app_tasks import access
            assert access(reader, task['id'], writer[-1])
            action = pool.submit(control, task, operation, writer[-1])
            wait_blocked(reader.info.backend_pid, action)
            Event().wait(1.05)
        with pytest.raises(HTTPException) as error:
            action.result(timeout=5)
    assert error.value.status_code == 403 and snapshot() == before


def test_revocation_before_entry_guard_prevents_mutation(writer, monkeypatch):
    task = seeded(writer)
    original = jobs.get_task
    gate = 'test-before-compose-entry:' + str(task['id'])

    def before_entry(identity, user, *, transaction):
        # Delay before reader authority is held; the real reader fence prevents later revocation.
        transaction.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (gate,))
        return original(identity, user, transaction=transaction)

    monkeypatch.setattr(jobs, 'get_task', before_entry)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (gate,))
            action = pool.submit(control, task, 'cancel', writer[-1])
            wait_blocked(blocker.info.backend_pid, action)
            owner, user, device, *_ = writer
            path = '/api/devices/' + device['id'] + '/data-access'
            owner.put(path, json={'areas': ['tasks', 'memory'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
            before = snapshot()
        with pytest.raises(HTTPException) as error:
            action.result(timeout=5)
    assert error.value.status_code == 403 and snapshot() == before


@pytest.mark.parametrize('operation', ['cancel', 'rerun'])
def test_expiry_after_actual_control_event_rolls_back_outbox_and_binding(writer, monkeypatch, operation):
    task = seeded(writer) if operation == 'cancel' else completed(writer)
    module = jobs if operation == 'cancel' else task_control
    original = module.event
    published = []

    def delayed_event(db, storage, kind, payload):
        original(db, storage, kind, payload)
        published.append(kind)
        Event().wait(1.05)

    monkeypatch.setattr(module, 'event', delayed_event)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (writer[-1]['csrf'],))
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        control(task, operation, writer[-1])
    assert error.value.status_code == 403 and published == ['task.changed' if operation == 'cancel' else 'task.rerun']
    assert snapshot() == before


def test_independent_note_write_remains_available_after_read_only_result(writer):
    owner, *_ = writer
    task = completed(writer)
    assert owner.get('/api/tasks/' + str(task['id'])).json()['result'] == 'Existing Compose result'
    with connection() as db:
        count = db.execute('SELECT count(*) n FROM tasks').fetchone()['n']
    note = owner.post('/api/documents', json=dict(title='Independent save', body='Existing Compose result'))
    assert note.status_code == 200 and note.json()['body'] == 'Existing Compose result'
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == count


@pytest.mark.parametrize('native_actor', [False, True])
def test_unbound_controls_and_automatic_proposals_keep_legacy_behavior(writer, native_actor):
    owner, user, device, *_ = writer
    actor = token_user(device['token']) if native_actor else principal(owner)
    task = jobs.submit(jobs.TaskRequest(prompt='Legacy control', kind='summary', idempotency_key=str(uuid4())), actor)
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='completed',result='Legacy' WHERE id=%s RETURNING *", (task['id'],)).fetchone()
    identity, note = old_proposal(writer, task)
    proposals.finish(task)
    with connection() as db:
        assert db.execute('SELECT body FROM documents WHERE id=%s', (note['id'],)).fetchone()['body'] == 'Must not replace'
    result = control(task, 'rerun', actor)
    assert result['id'] != task['id']
    assert control(result, 'cancel', actor)['state'] == 'cancelled'
    assert control(result, 'dismiss', actor) == {'ok': True}


def test_disable_automation_never_uses_read_access_as_control(writer):
    task = completed(writer)
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        task_control.disable_automation(task['id'], task_control.AutomationRevision(revision=1), principal(writer[0]))
    assert error.value.status_code == 403 and snapshot() == before
