"""Local synthetic images; real durable tasks/previews, stubbed offline inference."""
from photo_fixtures import private_owner
from photo_fixtures import shared_library
from uuid import uuid4

import pytest

from server import photo_analysis

import native_worker as task_execution
from server.db import connection
from native_worker import photo_tick as tick
from test_auth import account
from test_photos import upload


RESULT = {'faces': [], 'categories': [{'category': 'landscape', 'confidence': 0.8}]}


@pytest.fixture(autouse=True)
def private_database(isolated_database, monkeypatch, tmp_path):
    from test_rust_access import rust_test_database_url
    monkeypatch.setenv("LUMEN_DATABASE_URL", rust_test_database_url())
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setattr(photo_analysis, 'ready', lambda: True)
    monkeypatch.setattr(photo_analysis, 'process', lambda *_: RESULT)


def tasks(photo=None):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE photo_background" + (' AND media_file=%s' if photo else '')
                          + ' ORDER BY created,id', (photo['id'],) if photo else ()).fetchall()


def step():
    tick()
    queued = [task for task in tasks() if task['state']=='queued']
    for task in queued:
        task_execution.execute(str(task['id']))
    return queued


def prepare(client, user, name='Photo.png'):
    photo = upload(client, private_owner(user), name)
    assert step()[0]['kind']=='photo_process'
    return photo


def test_closed_browser_backfills_more_than_ten_and_refills_after_completion(monkeypatch):
    client, user = account()
    photos = [upload(client, private_owner(user), f'Synthetic {n}.png') for n in range(12)]
    learned = []
    monkeypatch.setattr('server.memory_learner.learn', lambda task: learned.append(task['id']))
    monkeypatch.setattr('server.proposals.finish', lambda task: learned.append(task['id']))
    for _ in range(24):
        assert len(step())==1
    completed = tasks()
    assert [t['kind'] for t in completed]==['photo_process']*12+['photo_analyze']*12
    assert all(t['state']=='completed' and t['dismissed'] and not t['tools_enabled'] and t['artifact_id'] is None for t in completed)
    assert not learned and not step()
    later = upload(client, private_owner(user), 'Later.png')
    assert step()[0]['kind']=='photo_process'
    assert step()[0]['kind']=='photo_analyze'
    assert len(tasks(later))==2
    overview = client.get('/api/photos/discover').json()
    assert overview['total']==overview['analyzed']==len(photos)+1
    assert not any(overview['analysis'].values())
    assert client.get('/api/tasks', params={'include_dismissed': True}).json()==[]


def test_failure_backs_off_stops_after_three_and_manual_retry_is_real(monkeypatch):
    client, user = account()
    bad = upload(client, private_owner(user), 'Retry.png')
    good = upload(client, private_owner(user), 'Good.png')
    assert step() and step()
    def inference(task, *_):
        if str(task['media_file'])==bad['id']:
            raise RuntimeError('Synthetic local failure')
        return RESULT
    monkeypatch.setattr(photo_analysis, 'process', inference)
    assert step()[0]['kind']=='photo_analyze'
    assert client.get('/api/photos/discover').json()['analysis']['retry_waiting']==1
    assert str(step()[0]['media_file'])==good['id']
    assert not step()
    for attempt in (2, 3):
        with connection() as db:
            db.execute("UPDATE tasks SET updated=now()-interval '1 day' WHERE media_file=%s AND kind='photo_analyze'", (bad['id'],))
        assert step()
        assert len([t for t in tasks(bad) if t['kind']=='photo_analyze'])==attempt
        assert not step()
    status = client.get('/api/photos/discover').json()
    assert status['analysis']['failed']==1 and status['analyzed']==1
    retry_body = {'request_id': str(uuid4())}
    manual = client.post('/api/photos/discover/analyze/'+bad['id'], json=retry_body)
    assert manual.status_code==200, manual.text
    assert manual.json()['id']!=str(tasks(bad)[-1]['id'])
    duplicate = client.post('/api/photos/discover/analyze/'+bad['id'], json={'request_id': str(uuid4())})
    assert duplicate.json()['id']==manual.json()['id']
    assert not step()
    monkeypatch.setattr(photo_analysis, 'process', lambda *_: RESULT)
    task_execution.execute(manual.json()['id'])
    assert client.get('/api/photos/discover').json()['analyzed']==2


@pytest.mark.parametrize('gate', ['hold', 'models', 'opt_out', 'disabled', 'reader', 'locked'])
def test_analysis_respects_gates_after_preview(gate, monkeypatch):
    client, user = account()
    if gate=='reader':
        reader,person=account();target=shared_library(client,person)
        photo=upload(client,target)
        assert step()[0]['kind']=='photo_process'
    else:photo=prepare(client,user)
    if gate=='hold':
        monkeypatch.setenv('LUMEN_PHOTO_PREVIEWS', 'false')
    elif gate=='models':
        monkeypatch.setattr(photo_analysis, 'ready', lambda: False)
    else:
        with connection() as db:
            if gate=='opt_out':
                db.execute('UPDATE photo_libraries SET auto_analysis=false')
            elif gate=='disabled':
                db.execute('UPDATE photo_libraries SET enabled=false')
            elif gate=='reader':
                db.execute('UPDATE users SET active=false WHERE id=%s',(user['id'],))
            else:
                db.execute("UPDATE files SET purpose='photo_locked' WHERE id=%s", (photo['id'],))
    if gate=='reader':
        assert reader.get('/api/photos/'+photo['id']).status_code==200
        assert reader.post('/api/photos/discover/analyze/'+photo['id'],json={'request_id':str(uuid4())}).status_code==403
    assert not step() and len(tasks(photo))==1


@pytest.mark.parametrize('state', ['paused', 'cancelled'])
def test_manual_pause_and_cancel_are_not_replaced(state):
    client, user = account()
    photo = prepare(client, user)
    tick()
    analysis = tasks(photo)[-1]
    with connection() as db:
        db.execute('UPDATE tasks SET state=%s WHERE id=%s', (state, analysis['id']))
    tick()
    assert len(tasks(photo))==2 and tasks(photo)[-1]['state']==state
    assert client.get('/api/photos/discover').json()['analysis'][state]==1


@pytest.mark.parametrize('when', ['queued', 'inference'])
def test_opt_out_after_enqueue_and_before_publication_is_respected(when, monkeypatch):
    client, user = account()
    photo = prepare(client, user)
    tick()
    queued = tasks(photo)[-1]
    calls = []
    def opt_out(*_):
        calls.append(True)
        with connection() as db:
            db.execute('UPDATE photo_libraries SET auto_analysis=false')
        return RESULT
    monkeypatch.setattr(photo_analysis, 'process', opt_out)
    if when=='queued':
        with connection() as db:
            db.execute('UPDATE photo_libraries SET auto_analysis=false')
    task_execution.execute(str(queued['id']))
    assert tasks(photo)[-1]['state']=='failed'
    assert len(calls)==(1 if when=='inference' else 0)
    assert client.get('/api/photos/discover/photo/'+photo['id']).json()['analysis'] is None


def test_manual_replay_keeps_its_task_and_conflicting_photo_is_rejected():
    client, user = account()
    photo = prepare(client, user)
    key = {'request_id': str(uuid4())}
    endpoint = '/api/photos/discover/analyze/'
    first = client.post(endpoint+photo['id'], json=key)
    assert first.status_code==200, first.text
    task_execution.execute(first.json()['id'])
    second = client.post(endpoint+photo['id'], json={'request_id': str(uuid4())})
    assert second.status_code==200 and second.json()['id']!=first.json()['id']
    assert client.post(endpoint+photo['id'], json=key).json()['id']==first.json()['id']
    other = prepare(client, user, 'Other.png')
    active = client.post(endpoint+other['id'], json={'request_id': str(uuid4())})
    assert active.status_code==200
    assert client.post(endpoint+other['id'], json=key).status_code==409


def test_manual_retry_and_scheduler_share_one_analysis_attempt():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, user = account()
    photo = prepare(client, user)
    barrier = Barrier(2)
    def background():
        barrier.wait(timeout=5)
        tick()
    def manual():
        barrier.wait(timeout=5)
        response = client.post('/api/photos/discover/analyze/'+photo['id'], json={'request_id': str(uuid4())})
        assert response.status_code==200, response.text
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(background), pool.submit(manual)]
        for future in futures:
            future.result(timeout=15)
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE media_file=%s AND kind='photo_analyze'", (photo['id'],)).fetchone()['n']==1


def test_status_uses_worker_hold_not_api_environment_and_expires(monkeypatch):
    client, user = account()
    prepare(client, user)
    assert client.get('/api/photos/discover').json()['automatic']['paused'] is None
    with connection() as db:
        db.execute("INSERT INTO service_health(name) VALUES ('photos-producer-paused')")
    assert client.get('/api/photos/discover').json()['automatic']['paused'] is True
    monkeypatch.setenv('LUMEN_PHOTO_PREVIEWS', 'false')
    with connection() as db:
        db.execute("INSERT INTO service_health(name) VALUES ('photos-producer-enabled')")
    assert client.get('/api/photos/discover').json()['automatic']['paused'] is False
    with connection() as db:
        db.execute("UPDATE service_health SET seen=now()-interval '1 minute'")
    assert client.get('/api/photos/discover').json()['automatic']['paused'] is None


def test_fair_actor_rotation_and_global_limit(monkeypatch):
    clients = [account() for _ in range(3)]
    monkeypatch.setattr(photo_analysis, 'ready', lambda: False)
    for client, user in clients:
        prepare(client, user)
    monkeypatch.setattr(photo_analysis, 'ready', lambda: True)
    tick()
    active = [t for t in tasks() if t['state']=='queued']
    assert len(active)<=2 and len({t['actor_id'] for t in active})==len(active)
    selected = {t['actor_id'] for t in active}
    for task in active:
        task_execution.execute(str(task['id']))
    tick()
    next_actors = {t['actor_id'] for t in tasks() if t['state']=='queued'}
    assert next_actors-selected
