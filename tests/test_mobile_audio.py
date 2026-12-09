import native_worker
"""Mobile Audio uses explicit current grants and the existing bounded media jobs."""
from uuid import UUID, uuid4
import pytest
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_desktop_app_tasks import environment as environment, queued
from test_desktop_compose_pause import wait_blocked
from test_account_sync import share
from test_speech import wav
from test_rust_audio import native_ready
import native_worker as task_execution
from database import connection
from database import DataOwner

pytestmark = pytest.mark.usefixtures('isolated_database')


def scopes(owner, identity, areas):
    path = '/api/devices/' + identity + '/data-access'
    response = owner.put(path, json=dict(areas=areas, revision=owner.get(path).json()['revision']))
    assert response.status_code == 200, response.text


def test_audio_catalog_distinguishes_support_from_grants():
    owner, _, mobile, identity = paired_mobile()
    assert 'media' not in mobile.get('/api/mobile/catalog').json()['apps']
    assert 'media' in mobile.get('/api/mobile/catalog?client=2').json()['apps']
    scopes(owner, identity, ['tasks'])
    catalog = mobile.get('/api/mobile/catalog').json()
    assert 'media' in catalog['supported_apps'] and 'media' not in catalog['apps']
    assert mobile.get('/api/media/library').status_code == 403
    assert mobile.get('/api/media/tasks').status_code == 403
    assert mobile.post('/api/media/script', json=dict(mode='radio',text='Text',idempotency_key='absent')).status_code == 403




def test_audio_area_does_not_grant_other_file_areas(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, _, mobile, identity = paired_mobile()
    file=owner.post('/api/files',files={'file':('Private.wav',wav(),'audio/wav')}).json()
    scopes(owner, identity, ['media','tasks'])
    assert mobile.get('/api/media/library').json() == []
    assert mobile.get('/api/files/'+file['id']).status_code == 403
    assert mobile.get('/api/files/'+file['id']+'/content').status_code == 403
    scopes(owner, identity, ['media','drive'])
    assert mobile.post('/api/media/script',json=dict(mode='radio',text='No tasks grant',idempotency_key=str(uuid4()))).status_code == 403


@pytest.fixture(params=['browser', 'mobile'])
def audio_reader(request):
    from types import SimpleNamespace
    from test_desktop_compose_pause import principal

    if request.param == 'mobile':
        owner, user, client, device = paired_mobile()
        scopes(owner, device, ['media', 'tasks'])
    else:
        owner, user = account()
        client, device = owner, None
    return SimpleNamespace(owner=owner, user=user, client=client, device=device, actor=principal(client))


def audio_rows(reader, count=1, kind='radio_script', data_owner=None):
    """Persist synthetic list inputs, without invoking a producer, worker or codec."""
    identities = [uuid4() for _ in range(count)]
    with connection() as db:
        for index, identity in enumerate(identities):
            db.execute(
                """INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,idempotency_key,request_hash,
                   conversation_id,created) VALUES(%s,%s,%s,%s,'Synthetic audio input',%s,%s,%s,%s,
                   now()+%s*interval '1 second')""",
                (identity, data_owner or DataOwner(reader.user['id']), reader.user['id'], 'Audio ' + str(index),
                 kind, str(identity), '0' * 64, identity, index),
            )
    return identities




def test_audio_reader_task_wait_rechecks_exact_cookie_expiry(audio_reader):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import monotonic

    identity = audio_rows(audio_reader)[0]
    csrf = audio_reader.actor['csrf']

    def blocked(blocker, future):
        """True once the request waits on `blocker`, False when it answered without waiting."""
        deadline = monotonic() + 60
        while not future.done():
            with connection() as db:
                if db.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (blocker,)).fetchone():
                    return True
            assert monotonic() < deadline, 'The request neither waited nor answered'
            Event().wait(0.01)
        return False

    # The request must pass its session check while the cookie is valid and then wait on the task
    # row while it expires; the row is released right after the expiry, well inside the server's
    # 2 s lock timeout. Under load an attempt can reach the wait only after the expiry: it then
    # answers early without proving anything and the next attempt starts with a fresh window.
    for _ in range(30):
        with connection() as db:
            assert db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s",
                              (csrf,)).rowcount == 1
        expiry = monotonic() + 1
        with ThreadPoolExecutor(max_workers=1) as pool:
            with connection() as blocker:
                blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (identity,))
                attempt = pool.submit(audio_reader.client.get, '/api/media/tasks')
                waited = blocked(blocker.info.backend_pid, attempt)
                if waited:
                    Event().wait(max(0, expiry - monotonic()) + 0.05)
            response = attempt.result(timeout=60)
        if waited:
            break
    assert waited, 'The request never waited on the task row before its cookie expired'
    assert response.status_code == 403, response.text


def test_audio_reader_payload_and_write_flag_are_fresh_after_task_wait(audio_reader):
    from concurrent.futures import ThreadPoolExecutor

    _, manager = account()
    source = share(manager, audio_reader.user, 'editor')
    identity = audio_rows(audio_reader, data_owner=source)[0]
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (identity,))
            attempt = pool.submit(audio_reader.client.get, '/api/media/tasks')
            wait_blocked(blocker.info.backend_pid, attempt)
            blocker.execute("UPDATE tasks SET title='Fresh title',result='Fresh result',revision=revision+1 WHERE id=%s", (identity,))
            blocker.execute("UPDATE project_collection_members SET role='reader' WHERE user_id=%s AND project_id=%s",
                            (audio_reader.user['id'], source.project_id))
        response = attempt.result(timeout=8)
    assert response.status_code == 200, response.text
    row, = response.json()
    assert row['title'] == 'Fresh title' and row['revision'] == 2 and row['can_write'] is False
    if not audio_reader.device:
        assert row['result'] == 'Fresh result'


@pytest.mark.parametrize('change', ['kind', 'dismissed'])
def test_audio_reader_reapplies_filter_after_task_wait(audio_reader, change):
    from concurrent.futures import ThreadPoolExecutor

    identity = audio_rows(audio_reader)[0]
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (identity,))
            attempt = pool.submit(audio_reader.client.get, '/api/media/tasks')
            wait_blocked(blocker.info.backend_pid, attempt)
            query = "UPDATE tasks SET kind='assistant' WHERE id=%s" if change == 'kind' else 'UPDATE tasks SET dismissed=true WHERE id=%s'
            blocker.execute(query, (identity,))
        response = attempt.result(timeout=8)
    assert response.status_code == 200 and response.json() == [], response.text


def held_reader(audio_reader, change):
    """The native reader holds its session/device fences while it waits on a real task row."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    identity = audio_rows(audio_reader)[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (identity,))
            attempt = pool.submit(audio_reader.client.get, '/api/media/tasks')
            wait_blocked(blocker.info.backend_pid, attempt)
            changed = pool.submit(change)
            Event().wait(0.3)
            assert not changed.done(), 'The fence was not held by the reader transaction'
        response = attempt.result(timeout=8)
        assert response.status_code == 200 and len(response.json()) == 1, response.text
        changed.result(timeout=8)


def test_audio_reader_holds_logout_until_payload_commit(audio_reader):
    held_reader(audio_reader, lambda: audio_reader.client.post('/api/auth/logout').raise_for_status())
    assert audio_reader.client.get('/api/media/tasks').status_code == 401


@pytest.mark.parametrize('audio_reader', ['mobile'], indirect=True)
def test_audio_reader_holds_media_grant_until_payload_commit(audio_reader):
    held_reader(audio_reader, lambda: scopes(audio_reader.owner, audio_reader.device, ['tasks']))
    assert audio_reader.client.get('/api/media/tasks').status_code == 403


@pytest.mark.parametrize('mobile', [False, True])
@pytest.mark.parametrize('corrupt_kind', [False, True])
def test_audio_reader_injected_known_bound_audio_kind_is_not_ordinary(environment, mobile, corrupt_kind):
    from test_mobile_login import phone, start

    owner, user, device, native, compose, actor = environment
    task, body = queued(environment)
    client = owner
    if mobile:
        ticket, login = start(owner)
        client = phone()
        client.post('/api/auth/mobile/claim', json=login).raise_for_status()
        owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={}).raise_for_status()
        exchanged = client.post('/api/auth/mobile/exchange', json=login)
        exchanged.raise_for_status()
        client.headers['X-Lumen-CSRF'] = exchanged.json()['csrf']
        scopes(owner, client.get('/api/me').json()['user']['device_id'], ['media', 'tasks'])
    ordinary = client.post('/api/media/script', json=dict(mode='radio', text='Ordinary queued audio', idempotency_key=str(uuid4())))
    assert ordinary.status_code == 200, ordinary.text
    if corrupt_kind:
        with connection() as db:
            db.execute("UPDATE tasks SET kind='radio_script' WHERE id=%s", (task['id'],))

    def state():
        with connection() as db:
            return {table: db.execute('SELECT to_jsonb(r) row FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                    for table in ('tasks', 'desktop_app_tasks', 'desktop_app_task_inserts', 'events')}

    before = state()
    assert len(before['desktop_app_tasks']) == 1
    response = client.get('/api/media/tasks')
    if corrupt_kind:
        assert response.status_code == 403, response.text
    else:
        assert response.status_code == 200 and [row['id'] for row in response.json()] == [ordinary.json()['id']]
    assert state() == before


@pytest.mark.parametrize('count', [0, 1, 101])
def test_audio_reader_bounded_query_cost_and_order(audio_reader, count):
    identities = audio_rows(audio_reader, count)
    excluded = audio_rows(audio_reader, 2)
    with connection() as db:
        # Unselected dismissed/non-audio rows must not enter the response.
        db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (excluded[0],))
        db.execute("UPDATE tasks SET kind='assistant' WHERE id=%s", (excluded[1],))
    response = audio_reader.client.get('/api/media/tasks')
    assert response.status_code == 200, response.text
    expected = list(reversed(identities))[:100]
    assert [row['id'] for row in response.json()] == [str(identity) for identity in expected]


@pytest.mark.parametrize('audio_reader', ['mobile'], indirect=True)
@pytest.mark.parametrize('areas', [['media'], ['tasks']])
def test_audio_reader_retains_independent_mobile_grants(audio_reader, areas):
    scopes(audio_reader.owner, audio_reader.device, areas)
    assert audio_reader.client.get('/api/media/tasks').status_code == 403


def test_audio_reader_does_not_open_compose_or_bearer_route(environment):
    assert environment[4].get('/api/media/tasks').status_code == 403
    assert environment[3].get('/api/media/tasks').status_code == 401


def test_mobile_audio_records_keep_media_and_tasks_path_grants():
    owner, _, mobile, device = paired_mobile()
    scopes(owner, device, ['media', 'tasks'])
    body = {'id': str(uuid4()), 'title': 'Mobile Entwurf', 'mode': 'radio', 'text': 'Own source'}
    assert mobile.get('/api/media/records').json() == []
    created = mobile.post('/api/media/records', json=body)
    assert created.status_code in (200, 409), created.text  # 409: no app-data storage configured here
    scopes(owner, device, ['media'])
    assert mobile.get('/api/media/records').status_code == 403
    assert mobile.post('/api/media/records', json=body).status_code == 403


def test_a_script_of_the_phone_is_an_ordinary_run_and_a_job_of_its_audio_studio(monkeypatch):
    owner, _, phone, identity = paired_mobile()
    scopes(owner, identity, ['media', 'tasks', 'notes'])
    note = owner.post('/api/documents', json=dict(kind='note', title='Chosen', body='Chosen note', ai_allowed=True)).json()
    reference = dict(kind='note', id=note['id'], revision=note['revision'], mode='reference')
    # The request of the installed app (build 52): mode, text, language, minutes, key.
    queued = phone.post('/api/media/script', json=dict(mode='meeting', text='[00:00] Wort.', language='de', minutes=5,
                                                       attachments=[reference], idempotency_key=str(uuid4())))
    assert queued.status_code == 200, queued.text
    job = queued.json()
    assert job['kind'] == 'assistant' and job['tool_device_id'] == identity
    prompts = []
    monkeypatch.setattr(task_execution, 'respond', lambda row, context, *args: prompts.append(row['prompt']) or '## Zusammenfassung')
    task_execution.execute(job['id'])
    done = phone.get('/api/tasks/' + job['id']).json()
    assert done['state'] == 'completed' and done['result'] == '## Zusammenfassung', done
    assert prompts[0].startswith('Fasse die Aufnahme zusammen.') and 'Sprache: de' in prompts[0]
    assert [row['id'] for row in phone.get('/api/media/tasks').json()] == [job['id']]
