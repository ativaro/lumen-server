"""Typed PDF jobs use real isolated PostgreSQL, file reservations and queue execution."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege

import object_store as storage
import native_worker as task_execution
from database import connection
from service_keys import cipher
from test_compose_pdf_core import document
from test_desktop_app_tasks import environment as environment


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
    source = tmp_path / 'original.pdf'
    document(source)
    raw = source.read_bytes()
    monkeypatch.setattr(sys, 'executable', sys.executable if os.getenv('LUMEN_TEST_INSTALLED_PHOTOS') == '1' else '/usr/bin/python3')
    # The native worker starts the PDF workshop with the same interpreter, from this checkout.
    monkeypatch.setenv('LUMEN_COMPOSE_PYTHON', sys.executable)
    monkeypatch.setenv('LUMEN_COMPOSE_PACKAGE', str(Path(__file__).resolve().parents[1]))
    yield dict(user=user, device=device, client=client, actor=actor, raw=raw, original=source, target=target_id,
               scratch=scratch, native=native, owner=owner)
    assert source.read_bytes() == raw
    assert list(scratch.iterdir()) == []
    if local.exists():
        shutil.rmtree(local)


def create(ready, key=None):
    """One PDF translation job through the native upload route, as the Compose app sends it."""
    response = ready['client'].post('/api/translate/pdf?mode=correct', content=ready['raw'],
                                    headers={'Content-Type': 'application/pdf', 'X-Lumen-Operation': key or str(uuid4())})
    assert response.status_code == 200, response.text
    return response.json()


# Restored after the R26 cleanup: these tests exercise the native owner.

def upload(ready, **kwargs):
    return ready['client'].post('/api/translate/pdf?mode=correct', content=ready['raw'],
                                headers={'Content-Type': 'application/pdf', 'X-Lumen-Operation': uuid4().hex}, **kwargs)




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



def test_cancel_during_model_never_publishes_output(ready, monkeypatch):
    task = create(ready)
    entered=[]
    def model(*args):
        entered.append(True)
        with connection() as db:
            db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task['id'],))
        return '{}'
    monkeypatch.setattr(task_execution, 'respond', model)
    task_execution.execute(task['id'])
    assert entered
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(task['id'],)).fetchone()['state']=='cancelled'
        assert db.execute('SELECT output_id FROM compose_pdf_jobs WHERE task_id=%s', (task['id'],)).fetchone()['output_id'] is None
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n'] == 1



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
    # The new sign-in replaced the producer's app session, which can no longer submit at all.
    stale = ready['client'].post('/api/translate/pdf?mode=correct', content=ready['raw'],
                                 headers={'Content-Type': 'application/pdf', 'X-Lumen-Operation': task['idempotency_key']})
    assert stale.status_code == 401
    replay = fresh.post('/api/translate/pdf?mode=correct', content=ready['raw'],
                        headers={'Content-Type': 'application/pdf', 'X-Lumen-Operation': task['idempotency_key']})
    assert replay.status_code == 403, replay.text  # The new session cannot replay the producer's job.
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 1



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
