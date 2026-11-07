"""Actual private native producer/worker, durable queue wire format and publication fences."""
import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from test_auth import account
from server.db import connection
from server.files import immutable_file
from server.rust_tools import _run


def native(kind, **arguments):
    return _run('document_index', {'operation': {'kind': kind, **arguments}}, mode='document-index')


def queue_schema():
    from server.worker import _dispatch_queue
    with connection() as db:
        if not db.execute("SELECT to_regclass('procrastinate_jobs') AS found").fetchone()['found']:
            db.execute(_dispatch_queue.schema_manager.get_schema())


def test_native_queue_partial_index_replay_and_opt_out(isolated_database):
    _, user = account()
    raw = ('漢字 🙂\n'*15000).encode()
    row = immutable_file(uuid4(), user['data_owner'], user, 'Real.txt', raw)
    queue_schema()
    assert native('enqueue') == {'enqueued': 1}
    assert native('enqueue') == {'enqueued': 0}
    with connection() as db:
        jobs = db.execute("SELECT * FROM procrastinate_jobs WHERE task_name='lumen.document.prepare'").fetchall()
        assert len(jobs) == 1
        assert jobs[0]['args'] == {'file_id': str(row['id']), 'offset': 0}
        assert jobs[0]['queueing_lock'] == f"document:{row['id']}:3:0"
    assert native('prepare', **jobs[0]['args']) == {'prepared': True}
    assert native('prepare', **jobs[0]['args']) == {'prepared': False}
    assert native('prepare', file_id=str(row['id']), offset=60000) == {'prepared': True}
    with connection() as db:
        payloads = db.execute('SELECT payload FROM document_sections WHERE file_id=%s ORDER BY offset_start', (row['id'],)).fetchall()
        assert ''.join(p['payload']['text'] for p in payloads).encode() == raw
        state = db.execute('SELECT * FROM document_preparations WHERE file_id=%s', (row['id'],)).fetchone()
        assert state['state'] == 'complete' and state['resume']['format'] == 'text'
        assert state['resume']['revision'] == row['revision']
        db.execute('INSERT INTO document_preferences(user_id,enabled) VALUES(%s,false)', (user['id'],))
    native('enqueue')
    with connection() as db:
        assert not db.execute('SELECT 1 FROM document_sections').fetchone()
    assert native('prepare', file_id=str(row['id'])) == {'prepared': False}


def test_native_index_renames_keep_only_the_correct_interpretation(isolated_database):
    client, user = account()
    row = immutable_file(uuid4(), user['data_owner'], user, 'Before.txt', b'Actual prepared text')
    assert native('prepare', file_id=str(row['id'])) == {'prepared': True}
    changed = client.patch('/api/files/'+str(row['id']), json={'revision': row['revision'], 'name': 'After.txt'}).json()
    queue_schema()
    assert native('enqueue') == {'enqueued': 0}
    with connection() as db:
        state = db.execute('SELECT * FROM document_preparations WHERE file_id=%s', (row['id'],)).fetchone()
        assert state['state'] == 'complete' and state['resume']['revision'] == changed['revision']
    assert client.patch('/api/files/'+str(row['id']), json={'revision': changed['revision'], 'name': 'After.pdf'}).status_code == 200
    assert native('enqueue') == {'enqueued': 1}
    assert native('prepare', file_id=str(row['id'])) == {'prepared': False}
    with connection() as db:
        state = db.execute('SELECT * FROM document_preparations WHERE file_id=%s', (row['id'],)).fetchone()
        assert state['state'] == 'failed' and state['error_code'] == 'parse_failed'
        assert not db.execute('SELECT 1 FROM document_sections').fetchone()


@pytest.mark.parametrize('change', ['digest', 'trash', 'format', 'consent', 'inactive'])
def test_native_index_publication_rechecks_actual_source_and_consent(isolated_database, tmp_path, monkeypatch, change):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep
    _, user = account()
    row = immutable_file(uuid4(), user['data_owner'], user, 'Real.txt', b'Source must remain unpublished')
    original = Path(__file__).resolve().parents[1]/'server/resource_portion_worker.py'
    started, release = tmp_path/'started', tmp_path/'release'
    worker = tmp_path/'owned-index-barrier.py'
    worker.write_text('from pathlib import Path\nimport time,runpy\n'
        'Path('+repr(str(started))+').write_text("ready")\n'
        'while not Path('+repr(str(release))+').exists(): time.sleep(.01)\n'
        'runpy.run_path('+repr(str(original))+',run_name="__main__")\n')
    monkeypatch.setenv('LUMEN_READER_PYTHON', str(Path(sys.prefix)/'bin/python'))
    monkeypatch.setenv('LUMEN_READER_WORKER', str(worker))
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(native, 'prepare', file_id=str(row['id']))
        try:
            deadline = monotonic()+8
            while not started.exists():
                assert monotonic()<deadline and not future.done()
                sleep(.01)
            with connection() as db:
                if change == 'consent':
                    db.execute('INSERT INTO document_preferences(user_id,enabled) VALUES(%s,false)', (user['id'],))
                elif change == 'inactive':
                    db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
                elif change == 'format':
                    db.execute("UPDATE files SET name='Real.pdf',revision=revision+1 WHERE id=%s", (row['id'],))
                elif change == 'digest':
                    db.execute('UPDATE files SET sha256=%s WHERE id=%s', ('f'*64, row['id']))
                else:
                    db.execute('UPDATE files SET trashed=true WHERE id=%s', (row['id'],))
        finally:
            release.write_text('release')
        assert future.result(timeout=10) == {'prepared': False}
    with connection() as db:
        assert not db.execute('SELECT 1 FROM document_sections').fetchone()


def test_native_document_cli_rejects_unsupported_input(isolated_database):
    import os
    import subprocess
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as rejected:
        native('prepare', file_id=str(uuid4()), offset=-1)
    assert rejected.value.status_code == 422
    result = subprocess.run([os.environ['LUMEN_RUST_TOOL_BINARY'], 'document-index'],
        input=json.dumps({'parent': os.getpid(), 'operation': {'kind': 'enqueue', 'sql': 'forbidden'}}),
        capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)['status'] == 422
