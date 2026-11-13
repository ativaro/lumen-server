"""Real ordering and replay probes; only the model response is synthetic."""
from server.data_ownership import DataOwner
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from psycopg.errors import LockNotAvailable
from server import jobs, task_control
from server.db import connection
from server.task_execution import execute
from test_auth import account
from test_projects import collection, create, save
from test_task_context import task_publication_snapshot

pytestmark = pytest.mark.usefixtures('isolated_database')


@pytest.fixture(autouse=True)
def synthetic_model(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')


def note(owner, text='Original copy'):
    response = owner.post('/api/documents', json=dict(title=text, body=text, ai_allowed=True))
    response.raise_for_status()
    return dict(id=response.json()['id'], kind='note', revision=1, mode='copy')


@pytest.fixture
def project_case(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setattr('server.task_execution.respond', lambda *args: '{"action":"answer","text":"Completed"}')
    owner, user = account()
    project = collection(owner)['id']
    initiative = create(owner, project, project, 'Initiative')
    item = create(owner, project, initiative['id'], 'Analysis', 'analysis')
    response = save(owner, project, item, goal='Compare current material')
    response.raise_for_status()
    return owner, user, project, initiative, response.json()


def start(owner, project, item, key=None):
    return owner.post(f"/api/projects/{project}/items/{item['id']}/runs", json=dict(revision=item['revision'], request_id=key or str(uuid4())))


def finished(owner, task):
    execute(task['id'])
    row = owner.get('/api/tasks/' + task['id']).json()
    assert row['state'] == 'completed', row
    return row


def rerun(owner, old, key=None):
    return owner.post('/api/tasks/' + old['id'] + '/rerun', json=dict(revision=old['revision'], request_id=key or str(uuid4())))


def assert_old_free(probe, identity):
    try:
        with probe.transaction():
            assert probe.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE NOWAIT', (identity,)).fetchone()
    except LockNotAvailable:
        pytest.fail('Old task is already locked during actual source preparation')


def test_nonproject_validates_references_before_old_task(monkeypatch):
    owner, user = account()
    ref = {**note(owner), 'mode': 'reference'}
    initial = owner.post('/api/tasks', json=dict(prompt='Reference', attachments=[ref], idempotency_key=str(uuid4())))
    initial.raise_for_status()
    old = owner.post('/api/tasks/'+initial.json()['id']+'/cancel').json()
    original = task_control.validate
    calls = []

    def checked(db, refs, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            with connection() as probe:
                assert_old_free(probe, old['id'])
        return original(db, refs, **kwargs)

    monkeypatch.setattr(task_control, 'validate', checked)
    rerun(owner, old).raise_for_status()
    assert calls == [1, 1]


def test_rerun_replay_and_copies_survive_source_deletion(monkeypatch):
    owner, user = account()
    ref = note(owner)
    first = owner.post('/api/tasks', json=dict(prompt='Copy', attachments=[ref], idempotency_key=str(uuid4())))
    first.raise_for_status()
    old = owner.post('/api/tasks/'+first.json()['id']+'/cancel').json()
    owner.delete('/api/documents/'+ref['id'], params={'revision': 1}).raise_for_status()
    key = str(uuid4())
    first_rerun = rerun(owner, old, key)
    first_rerun.raise_for_status()
    before = task_publication_snapshot(user)
    again = rerun(owner, old, key)
    again.raise_for_status()
    assert again.json()['id'] == first_rerun.json()['id']
    assert again.json()['attachments'] == old['attachments']
    assert task_publication_snapshot(user) == before


@pytest.mark.parametrize('change', ['reference-revoked', 'defensive-row-revision'])
def test_actual_task_wait_rechecks_fixed_reference_and_old_revision(monkeypatch, change, record_property):
    owner, user = account()
    ref = {**note(owner), 'mode': 'reference'}
    initial = owner.post('/api/tasks', json=dict(prompt='Wait safely', attachments=[ref], idempotency_key=str(uuid4())))
    initial.raise_for_status()
    old = owner.post('/api/tasks/'+initial.json()['id']+'/cancel').json()
    ready, proceed = Event(), Event()
    original = task_control.validate
    seen = []

    def signalled(db, refs, **kwargs):
        value = original(db, refs, **kwargs)
        seen.append(db.info.backend_pid)
        ready.set()
        assert proceed.wait(8), 'Task wait setup timed out'
        return value

    monkeypatch.setattr(task_control, 'validate', signalled)
    before = task_publication_snapshot(user)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(rerun, owner, old)
        assert ready.wait(6)
        with connection() as holder:
            holder.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (old['id'],))
            proceed.set()
            deadline = monotonic()+6
            blocked = None
            while monotonic() < deadline:
                with connection() as probe:
                    blocked = probe.execute('SELECT pid FROM pg_stat_activity WHERE pid=%s AND %s=ANY(pg_blocking_pids(pid))', (seen[0], holder.info.backend_pid)).fetchone()
                if blocked:
                    break
                sleep(.02)
            assert blocked, 'Rerun must actually wait for the old task row'
            record_property('blocked_rerun_pid', seen[0])
            record_property('row_holder_pid', holder.info.backend_pid)
            if change == 'reference-revoked':
                owner.patch('/api/documents/'+ref['id'], json=dict(revision=1, title='Original copy', body='Original copy', ai_allowed=False)).raise_for_status()
            else:
                # Defensive DB mutation, not claimed as a lawful mutable task-input API.
                holder.execute('UPDATE tasks SET revision=revision+1 WHERE id=%s', (old['id'],))
            before = task_publication_snapshot(user)  # Include the authorized external document.changed event.
        response = result.result(8)
    assert response.status_code == (403 if change == 'reference-revoked' else 409), response.text
    after = task_publication_snapshot(user)
    assert after['outbox'] == before['outbox'] and after['events'] == before['events']
    assert len(after['tasks']) == len(before['tasks'])
    assert all(t['rerun_of'] is None for t in after['tasks'])


def test_canonical_request_and_replay_helper_contract(monkeypatch):
    from fastapi import HTTPException
    from server import desktop_app_tasks
    owner, user = account()
    body = jobs.NewTask(data_owner=DataOwner(user['id']), prompt='Canonical', idempotency_key=str(uuid4()))
    response = owner.post('/api/tasks', json=dict(prompt=body.prompt, idempotency_key=body.idempotency_key))
    response.raise_for_status()
    resolved, digest = jobs._request(body, user)
    assert digest == response.json()['request_hash']
    seen = []
    real_access = desktop_app_tasks.access
    def access(db, identity, actor):
        seen.append(str(identity))
        return real_access(db, identity, actor)
    monkeypatch.setattr(desktop_app_tasks, 'access', access)
    with connection(user['id']) as db:
        assert str(jobs._replay(db, resolved, user, digest)['id']) == response.json()['id']
        assert seen == [response.json()['id']]
        with pytest.raises(HTTPException) as conflict:
            jobs._replay(db, resolved, user, 'different')
        assert conflict.value.status_code == 409
        assert conflict.value.detail == 'Auftrags-ID wurde bereits anders verwendet.'
        assert seen == [response.json()['id']]
        absent = body.model_copy(update={'idempotency_key': str(uuid4())})
        assert jobs._replay(db, absent, user, digest) is None
        with pytest.raises(HTTPException):
            monkeypatch.setattr(desktop_app_tasks, 'access', lambda *args: (_ for _ in ()).throw(HTTPException(403, 'Revoked')))
            jobs._replay(db, resolved, user, digest)


@pytest.mark.parametrize('position', ['parent', 'insert', 'insert-missing', 'insert-conflict'])
def test_rare_replay_branches_keep_s1_and_missing_conflict(monkeypatch, position):
    """Private control-flow calibration, not a claim of a lawful same-key race."""
    from fastapi import HTTPException
    from server import desktop_app_tasks
    owner, user = account()
    payload = dict(prompt='Rare replay', idempotency_key=str(uuid4()))
    if position == 'parent':
        monkeypatch.setattr('server.task_execution.respond', lambda *args: '{"action":"answer","text":"Parent"}')
        parent = owner.post('/api/tasks', json=dict(prompt='Parent', idempotency_key=str(uuid4())))
        parent.raise_for_status()
        payload['parent_id'] = finished(owner, parent.json())['id']
    existing = None
    if position != 'insert-missing':
        existing = owner.post('/api/tasks', json=payload)
        existing.raise_for_status()
    if position == 'insert-conflict':
        payload['prompt'] = 'Conflict'
    before = task_publication_snapshot(user)
    replay = jobs._replay
    access = desktop_app_tasks.access
    calls, checked = [], []
    def late(db, body, actor, digest):
        calls.append(1)
        return None if len(calls) == 1 else replay(db, body, actor, digest)
    def guarded(db, identity, actor):
        checked.append(str(identity))
        return access(db, identity, actor)
    monkeypatch.setattr(jobs, '_replay', late)
    monkeypatch.setattr(desktop_app_tasks, 'access', guarded)
    class Empty:
        def fetchone(self): return None
    class NoInsert:
        def __init__(self, db): self.db = db
        def transaction(self): return self.db.transaction()
        def execute(self, query, params=None):
            if query.lstrip().startswith('INSERT INTO tasks('): return Empty()
            return self.db.execute(query, params)
    def submit():
        with connection(user['id']) as db:
            return jobs.submit(jobs.NewTask(**payload, data_owner=DataOwner(user['id'])), user,
                               transaction=db if position == 'parent' else NoInsert(db))
    if position in ('insert-missing', 'insert-conflict'):
        with pytest.raises(HTTPException) as error:
            submit()
        assert error.value.status_code == 409
        assert error.value.detail == 'Auftrags-ID wurde bereits anders verwendet.'
        assert checked == []
    else:
        assert str(submit()['id']) == existing.json()['id']
        assert checked == [existing.json()['id']]
    assert calls == [1, 1]
    assert task_publication_snapshot(user) == before
