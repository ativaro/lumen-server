"""Typed PDF jobs use real isolated PostgreSQL, file reservations and queue execution."""
import hashlib
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
from uuid import uuid4
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege

from server import compose_pdf_jobs as pdf
from server import storage, worker
from server.db import connection
from server.engine import cipher
from test_compose_pdf_core import document
from test_desktop_app_tasks import environment


@pytest.fixture
def ready(environment, monkeypatch, tmp_path):
    owner, user, device, native, client, actor = environment
    volume = tmp_path / 'volume'
    volume.mkdir(mode=0o700)
    (volume / '.lumen-storage').write_text('pdf-fixture')
    scratch = tmp_path / 'scratch'
    scratch.mkdir(mode=0o700)
    local = Path('/tmp') / ('lumen-pdf-local-' + uuid4().hex)
    monkeypatch.setenv('LUMEN_DATA', str(local))
    monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps(dict(pdf=dict(path=str(volume), marker='pdf-fixture'))))
    monkeypatch.setenv('LUMEN_COMPOSE_SCRATCH', str(scratch))
    target_id = uuid4().hex
    with connection() as db:
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES(%s,'PDF fixture','filesystem',%s,now(),0,0)",
                   (target_id, cipher().encrypt(json.dumps(dict(root='pdf')).encode()).decode()))
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES('app_data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (target_id,))
    assert storage.dedicated(storage.target(target_id))['id'] == target_id
    assert pdf.scratch() == scratch
    source = tmp_path / 'original.pdf'
    document(source)
    raw = source.read_bytes()
    monkeypatch.setattr(sys, 'executable', sys.executable if os.getenv('LUMEN_TEST_INSTALLED_PHOTOS') == '1' else '/usr/bin/python3')
    yield dict(user=user, device=device, client=client, actor=actor, raw=raw, original=source, target=target_id,
               scratch=scratch, native=native, owner=owner)
    assert source.read_bytes() == raw
    assert list(scratch.iterdir()) == []
    if local.exists():
        shutil.rmtree(local)


def create(ready, key=None):
    return pdf.submit(ready['raw'], dict(mode='correct'), key or uuid4().hex, ready['actor'])


def test_generic_pdf_rerun_returns_guidance_instead_of_untyped_task(ready):
    reply=ready['owner'].post('/api/translate/pdf?mode=correct',content=ready['raw'],
        headers={'Content-Type':'application/pdf','X-Lumen-Operation':uuid4().hex})
    assert reply.status_code==200,reply.text
    task=reply.json()
    with connection() as db:
        task=db.execute("UPDATE tasks SET state='failed',revision=revision+1 WHERE id=%s RETURNING *",
                        (task['id'],)).fetchone()
        before=db.execute('SELECT count(*) n FROM tasks').fetchone()['n']
    response=ready['owner'].post('/api/tasks/'+str(task['id'])+'/rerun',
        json={'revision':task['revision'],'request_id':str(uuid4())})
    assert response.status_code==409,response.text
    assert 'Lumen Compose' in response.json()['detail']
    with connection() as db:assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n']==before


def test_pdf_submission_replays_and_never_uses_text_or_audio_proofs(ready):
    key = uuid4().hex
    task = create(ready, key)
    assert task['kind'] == 'compose_pdf' and not task['tools_enabled']
    assert create(ready, key)['id'] == task['id']
    with pytest.raises(HTTPException) as conflict:
        pdf.submit(ready['raw'], dict(mode='rewrite'), key, ready['actor'])
    assert conflict.value.status_code == 409
    with connection() as db:
        proof = db.execute('SELECT * FROM compose_pdf_jobs WHERE task_id=%s', (task['id'],)).fetchone()
        assert proof['user_id'] == ready['user']['id'] and str(proof['device_id']) == ready['device']['id']
        assert proof['source']['sha256'] == hashlib.sha256(ready['raw']).hexdigest()
        assert proof['source']['storage_target'] == ready['target']
        assert db.execute('SELECT count(*) n FROM desktop_app_tasks').fetchone()['n'] == 0
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 1
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n'] == 1
    with pytest.raises(InsufficientPrivilege), connection(ready['user']['id']) as db:
        db.execute('SELECT * FROM compose_pdf_jobs')


def test_actual_queue_worker_publishes_layout_pdf_and_keeps_original(ready, monkeypatch):
    task = create(ready)
    calls = []

    def model(item, context, check):
        check()
        assert item['kind'] == 'compose_pdf' and not item['tools_enabled'] and item['_ephemeral']
        assert item['_structured_schema']['additionalProperties'] is False and context == ''
        source = json.loads(item['prompt'].split('<source_data>\n', 1)[1].split('\n</source_data>')[0])
        calls.append(source)
        return json.dumps(dict(segments=[dict(id=row['id'], parts=['Hallo'] * len(row['parts'])) for row in source]))

    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(task['id'])
    response = pdf.result(task['id'], ready['actor'])
    assert response['state'] == 'completed', response['error']
    assert response['artifact_id'] is None and response['result_url'].endswith('/result')
    assert response['layout']['reduced'] == [] and calls
    with connection() as db:
        proof = db.execute('SELECT * FROM compose_pdf_jobs WHERE task_id=%s', (task['id'],)).fetchone()
        row = db.execute('SELECT * FROM files WHERE id=%s', (proof['output_id'],)).fetchone()
        assert row['mime'] == 'application/pdf' and row['saved_from'] == proof['input_id']
        assert row['purpose'] == 'task_result'
        assert row['storage_target'] == ready['target']
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n'] == 2
        assert db.execute('SELECT count(*) n FROM storage_gc').fetchone()['n'] == 0
    with storage.Objects(storage.target(ready['target'])).open(str(row['id'])) as stored:
        output = stored.read()
    import subprocess
    result = subprocess.run(['/usr/bin/pdftotext', '-', '-'], input=output, capture_output=True, check=True)
    assert result.stdout.decode().count('Hallo') == 2
    worker.execute(task['id'])
    assert len(calls) == 1
    assert ready['owner'].get('/api/files/' + str(row['id']) + '/content').content == output
    saved = ready['owner'].post('/api/files/' + str(row['id']) + '/save')
    assert saved.status_code == 200, saved.text
    assert saved.json()['purpose'] == 'user' and saved.json()['saved_from'] == str(row['id'])
    with connection() as db:
        db.execute('UPDATE files SET size=size+1 WHERE id=%s', (row['id'],))
    assert ready['owner'].get('/api/files/' + str(row['id']) + '/content').status_code == 403


@pytest.mark.parametrize('change', ['session', 'grant', 'source', 'task', 'account'])
def test_worker_and_result_fail_closed_on_changed_origin_authority(ready, monkeypatch, change):
    task = create(ready)
    with connection() as db:
        if change == 'session':
            db.execute('DELETE FROM sessions WHERE csrf=%s', (ready['actor']['csrf'],))
        elif change == 'grant':
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (ready['device']['id'],))
        elif change == 'source':
            db.execute('UPDATE files SET sha256=%s', ('0' * 64,))
        elif change == 'task':
            db.execute("UPDATE tasks SET tools_enabled=true WHERE id=%s", (task['id'],))
        else:
            db.execute('UPDATE users SET active=false WHERE id=%s', (ready['user']['id'],))
    model = []
    monkeypatch.setattr(worker, 'respond', lambda *args: model.append(True))
    worker.execute(task['id'])
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s', (task['id'],)).fetchone()['state'] == 'cancelled'
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n'] == 1
    assert not model
    with pytest.raises(HTTPException):
        pdf.result(task['id'], ready['actor'])


def test_cancel_during_model_never_publishes_output(ready, monkeypatch):
    task = create(ready)
    entered=[]
    def model(*args):
        entered.append(True)
        with connection() as db:
            db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task['id'],))
        return '{}'
    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(task['id'])
    assert entered
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(task['id'],)).fetchone()['state']=='cancelled'
        assert db.execute('SELECT output_id FROM compose_pdf_jobs WHERE task_id=%s', (task['id'],)).fetchone()['output_id'] is None
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n'] == 1


def test_scratch_is_explicit_and_cannot_fall_back_to_system_volume(ready, monkeypatch):
    monkeypatch.delenv('LUMEN_COMPOSE_SCRATCH')
    with pytest.raises(RuntimeError, match='separates'):
        pdf.scratch()
    monkeypatch.setenv('LUMEN_COMPOSE_SCRATCH', os.environ['LUMEN_DATA'])
    with pytest.raises(RuntimeError, match='System-Datenpartition'):
        pdf.scratch()


def upload(ready, **kwargs):
    return ready['client'].post('/api/translate/pdf?mode=correct', content=ready['raw'],
                                headers={'Content-Type': 'application/pdf', 'X-Lumen-Operation': uuid4().hex}, **kwargs)


def test_real_http_upload_read_range_cancel_and_no_unrelated_scope(ready):
    response = upload(ready)
    assert response.status_code == 200, response.text
    identity = response.json()['id']
    url = '/api/translate/pdf/' + identity
    assert ready['client'].get(url).status_code == 200
    assert [row['id'] for row in ready['client'].get('/api/translate/pdf').json()] == [identity]
    assert ready['client'].get(url + '/original').content == ready['raw']
    partial = ready['client'].get(url + '/original', headers={'Range': 'bytes=0-15'})
    assert partial.status_code == 206 and partial.content == ready['raw'][:16]
    assert ready['client'].get(url + '/result').status_code == 409
    assert ready['client'].get('/api/files').status_code == 403
    assert ready['client'].post(url + '/cancel').json()['state'] == 'cancelled'
    assert ready['client'].post(url + '/cancel').json()['state'] == 'cancelled'
    from test_auth import account
    foreign, _ = account()
    assert foreign.get('/api/translate/pdf').json() == []
    assert foreign.get(url).status_code == 404
    assert foreign.get(url + '/original').status_code == 403


def test_new_cookie_reads_pdf_without_replaying_or_borrowing_producer_authority(ready):
    task = create(ready)
    from test_desktop_app_scopes import app_client
    fresh = app_client(ready['native'], ready['user'], ready['device'], 'compose')
    assert fresh.get('/api/translate/pdf/' + str(task['id'])).status_code == 200
    assert fresh.get('/api/translate/pdf').json()[0]['id'] == str(task['id'])
    assert fresh.get('/api/translate/pdf/' + str(task['id']) + '/original').content == ready['raw']
    with pytest.raises(HTTPException):
        create(ready, task['idempotency_key'])
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 1


def test_browser_original_cookie_controls_pdf_task_and_completed_dismiss(ready, monkeypatch):
    actor = ready['owner'].get('/api/me').json()['user']
    task = pdf.submit(ready['raw'], dict(mode='correct'), uuid4().hex, actor)
    url = '/api/tasks/' + str(task['id'])
    assert ready['owner'].get(url).json()['can_control'] is True
    cancelled = ready['owner'].post(url + '/cancel')
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()['state'] == 'cancelled'
    assert ready['owner'].post(url + '/dismiss').status_code == 200
    second = pdf.submit(ready['raw'], dict(mode='correct'), uuid4().hex, actor)
    def model(item, context, check):
        check()
        source = json.loads(item['prompt'].split('<source_data>\n', 1)[1].split('\n</source_data>')[0])
        return json.dumps(dict(segments=source))
    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(second['id'])
    completed = ready['owner'].get('/api/tasks/' + str(second['id'])).json()
    assert completed['state'] == 'completed', completed['error']
    assert completed['can_control'] is True
    assert ready['owner'].post('/api/tasks/' + str(second['id']) + '/dismiss').status_code == 200


@pytest.mark.parametrize('mode', ['bad_csrf', 'bad_origin', 'wrong_type', 'missing_key', 'missing_language'])
def test_pdf_http_request_boundaries_fail_before_publication(ready, mode):
    headers = {'Content-Type': 'application/pdf', 'X-Lumen-Operation': uuid4().hex}
    path = '/api/translate/pdf?mode=correct'
    if mode == 'bad_csrf': headers['X-Lumen-CSRF'] = 'wrong'
    elif mode == 'bad_origin': headers['Origin'] = 'https://wrong.invalid'
    elif mode == 'wrong_type': headers['Content-Type'] = 'text/plain'
    elif mode == 'missing_key': headers.pop('X-Lumen-Operation')
    else: path = '/api/translate/pdf'
    result = ready['client'].post(path, headers=headers, content=ready['raw'])
    assert result.status_code in (403, 415, 422), result.text
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 0
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n'] == 0


def test_existing_global_upload_admission_rejects_before_body_read_and_releases(ready):
    consumed = []
    def body():
        consumed.append(True)
        yield ready['raw']
    with connection() as blocker:
        blocker.execute('SELECT pg_advisory_xact_lock(86249062)')
        result = ready['client'].post('/api/translate/pdf?mode=correct', content=body(),
                 headers={'Content-Type': 'application/pdf', 'X-Lumen-Operation': uuid4().hex})
        assert result.status_code == 503 and not consumed
    assert upload(ready).status_code == 200


def test_pdf_snapshots_hold_two_global_slots_until_stream_cleanup_without_ram_copy(ready, monkeypatch):
    task = create(ready)
    reads = []
    original = storage.Objects.open
    class Limited:
        def __init__(self, source): self.source = source
        def __enter__(self): return self
        def __exit__(self, *args): self.source.close()
        def read(self, size=-1):
            reads.append(size)
            assert 0 < size <= 128 * 1024
            return self.source.read(size)
    monkeypatch.setattr(storage.Objects, 'open', lambda self, key: Limited(original(self, key)))
    request = SimpleNamespace(headers={'range': 'bytes=0-0'})
    first = pdf.pdf_content(task['id'], 'original', request, ready['actor'])
    second = pdf.pdf_content(task['id'], 'original', request, ready['actor'])
    assert reads and first.headers['content-length'] == '1'
    with pytest.raises(HTTPException) as full:
        pdf.pdf_content(task['id'], 'original', request, ready['actor'])
    assert full.value.status_code == 503
    asyncio.run(first.background())
    third = pdf.pdf_content(task['id'], 'original', request, ready['actor'])
    asyncio.run(second.background())
    asyncio.run(third.background())
    assert list(ready['scratch'].iterdir()) == []


def test_pdf_slow_stream_lifetime_releases_snapshot_slot(ready, monkeypatch):
    task = create(ready)
    response = pdf.pdf_content(task['id'], 'original', SimpleNamespace(headers={}), ready['actor'])
    timeout = asyncio.timeout
    monkeypatch.setattr(asyncio, 'timeout', lambda seconds: timeout(.03 if seconds == 180 else seconds))
    async def run():
        async def receive(): await asyncio.Event().wait()
        async def send(message): await asyncio.Event().wait()
        await response({'type':'http','asgi':{'spec_version':'2.4'}}, receive, send)
    asyncio.run(run())
    assert list(ready['scratch'].iterdir()) == []
    with connection() as db:
        assert db.execute('SELECT pg_try_advisory_xact_lock(86249067) AS ok').fetchone()['ok']
        assert db.execute('SELECT pg_try_advisory_xact_lock(86249068) AS ok').fetchone()['ok']


def test_abandoned_pdf_response_releases_slots_without_waiting_for_gc(ready):
    import gc
    import weakref
    task = create(ready)
    gc.disable()
    try:
        response = pdf.pdf_content(task['id'], 'original', SimpleNamespace(headers={}), ready['actor'])
        source = weakref.ref(response.background.func.__self__)
        del response
        assert source() is None
        with connection() as db:
            assert db.execute('SELECT pg_try_advisory_xact_lock(86249067) AS ok').fetchone()['ok']
            assert db.execute('SELECT pg_try_advisory_xact_lock(86249068) AS ok').fetchone()['ok']
    finally:
        gc.enable()
