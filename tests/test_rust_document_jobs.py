"""Actual private native producer/worker, durable queue wire format and publication fences."""
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from test_auth import account
from database import connection
from file_fixtures import immutable_file
from native_tool import reader_launcher


def native(kind, file_id=None, offset=0):
    import native_worker
    if kind == 'enqueue':
        return {'enqueued': native_worker.document_enqueue()}
    return native_worker.document_prepare(file_id, offset)


def queue_schema():
    from native_worker import apply_schema
    with connection() as db:
        if not db.execute("SELECT to_regclass('procrastinate_jobs') AS found").fetchone()['found']:
            apply_schema(db)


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
    from native_tool import reader_launcher
    started, release = tmp_path/'started', tmp_path/'release'
    monkeypatch.setenv('LUMEN_READER_SANDBOX', str(reader_launcher(tmp_path/'owned-index-barrier.py',
        before='from pathlib import Path\nimport time\n'
        'Path('+repr(str(started))+').write_text("ready")\n'
        'while not Path('+repr(str(release))+').exists(): time.sleep(.01)')))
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


def test_native_document_step_rejects_unsupported_input(isolated_database):
    import subprocess
    import native_worker
    for step in ('document:' + str(uuid4()) + ':-1', 'document:not-a-file', 'documents:forbidden'):
        result = subprocess.run([str(native_worker.binary()), 'worker', '--once', step],
                                env=native_worker.environment(), capture_output=True, text=True, timeout=60)
        assert result.returncode != 0 and result.stdout == ''


def late_scan(tmp_path, monkeypatch, pages, late):
    """A scan whose reader says in its first `late` readings that page 2 (its only page, if it has one) ran out of
    time; the file is queued for preparation."""
    slow = min(2, pages)
    tries = tmp_path / 'tries'
    monkeypatch.setattr(sys, 'executable', str(Path(sys.prefix) / 'bin/python'))
    monkeypatch.setenv('LUMEN_READER_SANDBOX', str(reader_launcher(
        tmp_path / 'late-reader.py',
        before='import json\n'
        'if os.pread(0, 4, 0) == b"LATE":\n'
        f'    open({str(tries)!r}, "a").write("x")\n'
        f'    late = len(open({str(tries)!r}).read()) <= {late}\n'
        f'    print(json.dumps({{"info": {{"pages": {pages}}}}}))\n'
        f'    for n in range(1, {pages} + 1):\n'
        f'        print(json.dumps({{"unread": n, "late": True}} if late and n == {slow} else {{"text": f"Page {{n}}\\n", "location": {{"page": n}}, "method": "ocr"}}))\n'
        '    sys.exit(0)')))
    user = account()[1]
    queue_schema()
    return immutable_file(uuid4(), user['data_owner'], user, 'Scan.pdf', b'LATE scan', 'application/pdf')


def prepared(row):
    with connection() as db:
        state = db.execute('SELECT state,error_code FROM document_preparations WHERE file_id=%s', (row['id'],)).fetchone()
        sections = db.execute('SELECT payload FROM document_sections WHERE file_id=%s ORDER BY offset_start', (row['id'],)).fetchall()
    return state['state'], state['error_code'], [section['payload'] for section in sections]


def test_a_page_that_ran_out_of_time_is_tried_again_later(isolated_database, tmp_path, monkeypatch):
    row = late_scan(tmp_path, monkeypatch, pages=3, late=1)
    assert native('prepare', file_id=str(row['id'])) == {'prepared': False}
    assert prepared(row) == ('queued', None, [])
    # Later, not at once: the queue leaves it alone for a while.
    assert native('enqueue') == {'enqueued': 0}
    assert native('prepare', file_id=str(row['id'])) == {'prepared': True}
    state, error, [section] = prepared(row)
    assert (state, error, section['text']) == ('complete', None, 'Page 1\nPage 2\nPage 3\n')
    assert 'pages_late' not in section['coverage'] and section['coverage']['pages_unreadable'] == []


def test_a_page_that_stays_late_is_named_and_the_rest_is_read(isolated_database, tmp_path, monkeypatch):
    row = late_scan(tmp_path, monkeypatch, pages=3, late=99)
    assert [native('prepare', file_id=str(row['id']))['prepared'] for _ in range(3)] == [False, False, True]
    state, error, [section] = prepared(row)
    assert (state, error, section['text']) == ('complete', None, 'Page 1\nPage 3\n')
    assert section['coverage']['pages_unreadable'] == section['coverage']['pages_late'] == [2]


def test_a_scan_of_one_late_page_is_given_up_only_after_three_tries(isolated_database, tmp_path, monkeypatch):
    row = late_scan(tmp_path, monkeypatch, pages=1, late=99)
    for _ in range(2):
        assert native('prepare', file_id=str(row['id'])) == {'prepared': False}
        assert prepared(row)[:2] == ('queued', None)
    assert native('prepare', file_id=str(row['id'])) == {'prepared': False}
    assert prepared(row)[:2] == ('failed', 'resource_limit')
