"""Places for work on documents, for the whole server (`rust/src/access.rs`): a long reading and a short opening or
copying have their own, and who finds none free stands in line instead of being refused."""
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

import paired_mcp
import tool_dispatch
from database import connection
from native_tool import reader_launcher
from native_worker import running_task
from test_chat import group, ok
from test_chat_lumen import asked, lent, person
from test_compose_pdf_jobs import create as pdf_create, ready as ready  # noqa: F401
from test_desktop_app_tasks import environment as environment  # noqa: F401
from test_rust_api import auth, rust_server as rust_server  # noqa: F401

# `rust/src/access.rs`: the two places to read a document, and the two to open or copy a file.
READING = (86249067, 86249068)
COPYING = (86249070, 86249071)
# The mark of somebody who stands in line for a place to read.
WANTED = 86249072


@pytest.fixture
def slow(ready, monkeypatch, request, tmp_path):
    """A server whose reader stays in a file that starts with SLOW until `release` is there."""
    started, release = tmp_path / 'started', tmp_path / 'release'
    started.mkdir()
    monkeypatch.setattr(sys, 'executable', str(Path(sys.prefix) / 'bin/python'))
    monkeypatch.setenv('LUMEN_READER_SANDBOX', str(reader_launcher(tmp_path / 'slow-reader.py',
        before='import time\n'
        'if os.pread(0, 4, 0) == b"SLOW":\n'
        f'    open({str(started)!r} + "/" + str(os.getpid()), "w").close()\n'
        f'    while not os.path.exists({str(release)!r}): time.sleep(.02)')))
    try:
        yield request.getfixturevalue('rust_server'), ready, started, release
    finally:
        release.touch()


def stored(owner, name, raw, mime='text/plain'):
    return ok(owner.post('/api/files', files={'file': (name, raw, mime)}))


def page(rust, owner, row, offset=0):
    return rust.get(f"/api/drive/documents/{row['id']}/content", headers=auth(owner),
                    params={'revision': 1, 'offset': offset}, timeout=30)


def checked_storage(ready):
    """A copy goes to the additional checked storage."""
    with connection() as db:
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES('data',%s) ON CONFLICT(name) DO UPDATE "
                   "SET target_id=excluded.target_id", (ready['target'],))


def copy(rust, owner, row, name):
    return rust.post(f"/api/files/{row['id']}/copy", headers=auth(owner), timeout=30,
                     json=dict(operation_id=str(uuid4()), revision=row['revision'], name=name, folder_id=None))


def until(condition, message, seconds=15):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(.02)


def free():
    with connection() as db:
        return all(db.execute('SELECT pg_try_advisory_xact_lock(%s) ok', (key,)).fetchone()['ok'] for key in READING)


def taken(db, keys=READING):
    for key in keys:
        db.execute('SELECT pg_advisory_xact_lock(%s)', (key,))


def test_two_long_readings_shut_nobody_out_of_opening_and_copying(slow):
    rust, ready, started, release = slow
    owner = ready['owner']
    scans = [stored(owner, f'Scan {n}.txt', b'SLOW scanned words %d' % n) for n in (1, 2)]
    with connection() as db:
        bound = pdf_create(ready)['id']
        bound = db.execute('SELECT input_id FROM compose_pdf_jobs WHERE task_id=%s', (bound,)).fetchone()['input_id']
    plain = stored(owner, 'Plan.txt', b'Plan of the garden')
    checked_storage(ready)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            reads = [pool.submit(page, rust, owner, row) for row in scans]
            until(lambda: len(list(started.iterdir())) == 2, 'the two long readings did not start')
            opened = rust.get(f'/api/files/{bound}/content', headers=auth(owner), timeout=20)
            assert opened.status_code == 200, opened.text
            assert opened.content == ready['raw']
            copied = copy(rust, owner, plain, 'Copy of the plan.txt')
            assert copied.status_code == 200, copied.text
        finally:
            release.touch()
        assert [read.result(30).status_code for read in reads] == [200, 200]


def test_a_reading_waits_for_a_place_a_run_longer_than_a_page(slow):
    rust, ready, _, _ = slow
    owner = ready['owner']
    row = stored(owner, 'Short.txt', b'Short words')
    task = running_task(ready['user'], tools_enabled=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as db:
            taken(db)
            shown = pool.submit(page, rust, owner, row)
            time.sleep(2)
            assert not shown.done(), shown.result().text
        assert shown.result(20).json()['text'] == 'Short words'
        with connection() as db:
            taken(db)
            said = pool.submit(tool_dispatch.invoke, task, 'lumen_files_read', {'id': row['id']})
            # Longer than a page waits (6 s).
            time.sleep(8)
            assert not said.done(), said.result()
        assert said.result(30)['text'] == 'Short words'


def test_a_busy_reader_says_when_to_ask_again(slow):
    rust, ready, _, _ = slow
    row = stored(ready['owner'], 'Short.txt', b'Short words')
    with connection() as db:
        taken(db)
        refused = page(rust, ready['owner'], row)
    assert (refused.status_code, refused.headers.get('retry-after')) == (503, '1'), refused.text


def test_a_copy_of_a_page_and_of_a_run_waits_for_its_place(slow):
    rust, ready, _, _ = slow
    owner = ready['owner']
    row = stored(owner, 'Plan.txt', b'Plan of the garden')
    checked_storage(ready)
    task = running_task(ready['user'], tools_enabled=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as db:
            taken(db, COPYING)
            shown = pool.submit(copy, rust, owner, row, 'From the page.txt')
            made = pool.submit(tool_dispatch.invoke, task, 'lumen_drive_copy',
                               dict(id=row['id'], revision=row['revision'], name='From the run.txt'))
            time.sleep(3)
            assert not shown.done() and not made.done(), (shown, made)
        assert shown.result(20).status_code == 200, shown.result().text
        assert made.result(30)['name'] == 'From the run.txt'


def test_whoever_stands_in_line_holds_no_database_connection(slow):
    rust, ready, _, _ = slow
    owner = ready['owner']
    row = stored(owner, 'Short.txt', b'Short words')
    # More than the 24 connections of the server.
    with ThreadPoolExecutor(max_workers=26) as pool:
        with connection() as db:
            taken(db)
            reads = [pool.submit(page, rust, owner, row) for _ in range(26)]
            time.sleep(1)
            assert not any(read.done() for read in reads)
            assert rust.get('/api/me', headers=auth(owner), timeout=2).status_code == 200
        assert [read.result(30).status_code for read in reads] == [200] * 26


def test_a_stopped_run_frees_its_reading_place(slow):
    _, _, started, release = slow
    anna, ben = person('Anna'), person('Ben')
    chat = group(anna, ben)
    row = stored(anna.client, 'Scan.txt', b'SLOW scanned words')
    ok(anna.client.post(f'/api/chats/{chat}/messages', json=dict(
        text='Schau', reply_to=None, key=str(uuid4()), links=[dict(kind='file', id=row['id'], read=True)])))
    task = asked(ben, chat, '@Lumen was steht da?')
    [(number, _)] = lent(task, chat)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            call = pool.submit(tool_dispatch.invoke, task, 'lumen_chat_read', dict(chat=chat, number=number, item=1))
            until(lambda: list(started.iterdir()), 'the reading did not start')
            assert not free()
            with connection() as db:
                db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task['id'],))
            until(free, 'the stopped run kept its place', 8)
            with pytest.raises(Exception):
                call.result(20)
        finally:
            release.touch()


def test_a_stopped_run_frees_the_place_of_a_drive_reading(slow):
    _, ready, started, release = slow
    row = stored(ready['owner'], 'Scan.txt', b'SLOW scanned words')
    task = running_task(ready['user'], tools_enabled=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            call = pool.submit(tool_dispatch.invoke, task, 'lumen_files_read', {'id': row['id']})
            until(lambda: list(started.iterdir()), 'the reading did not start')
            assert not free()
            with connection() as db:
                db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task['id'],))
            until(free, 'the stopped run kept its place', 8)
            with pytest.raises(Exception):
                call.result(20)
        finally:
            release.touch()


def test_long_files_that_runs_go_on_with_never_take_both_places(slow):
    rust, ready, started, release = slow
    owner = ready['owner']
    scans = [stored(owner, f'Long {n}.txt', b'SLOW scanned words %d' % n) for n in (1, 2)]
    short = stored(owner, 'Short.txt', b'Short words')
    runs = [running_task(ready['user'], tools_enabled=True) for _ in scans]
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            going_on = [pool.submit(tool_dispatch.invoke, run, 'lumen_files_read',
                                    {'id': row['id'], 'offset': 5, 'revision': 1}) for run, row in zip(runs, scans)]
            until(lambda: list(started.iterdir()), 'no reading started')
            time.sleep(1)
            assert len(list(started.iterdir())) == 1, 'two long readings hold both places'
            # Its line is its own: whoever starts anew does not stand behind the reading that goes on.
            assert page(rust, owner, short).json()['text'] == 'Short words'
        finally:
            release.touch()
        assert [read.result(30)['text'] for read in going_on] == ['scanned words 1', 'scanned words 2']


def test_a_person_who_reads_on_takes_whichever_place_is_free(slow):
    rust, ready, _, _ = slow
    owner = ready['owner']
    row = stored(owner, 'Long.txt', b'Plan of the garden')
    device = ok(owner.post('/api/devices', json=dict(name='Program', capabilities=['drive'])))
    with connection() as db:
        # Only the place a long reading of a run or of the job holds.
        taken(db, READING[:1])
        shown = page(rust, owner, row, 5)
        assert shown.status_code == 200 and shown.json()['text'] == 'of the garden', shown.text
        sent = rust.post('/bridge/drive/documents/read?format=txt&offset=5', content=b'Plan of the garden',
                         headers={'Authorization': 'Bearer ' + device['token']}, timeout=30)
        assert sent.status_code == 200 and sent.json()['text'] == 'of the garden', sent.text


def test_whoever_starts_anew_takes_the_other_place_first(slow):
    rust, ready, started, release = slow
    owner = ready['owner']
    row = stored(owner, 'Scan.txt', b'SLOW scanned words')
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            read = pool.submit(page, rust, owner, row)
            until(lambda: list(started.iterdir()), 'the reading did not start')
            with connection() as db:
                assert db.execute('SELECT pg_try_advisory_xact_lock(%s) ok', (READING[0],)).fetchone()['ok']
        finally:
            release.touch()
        assert read.result(30).status_code == 200


# A stand-in reader for a scan of SCANNED pages, half a second each, the second one blank. It starts at the page it
# is told, as the real one does, and notes each start.
SCANNED = 16
PAGES = [f'Page {n}\n' for n in range(1, SCANNED + 1) if n != 2]


@pytest.fixture
def scanning(ready, monkeypatch, request, tmp_path):
    starts = tmp_path / 'starts'
    monkeypatch.setattr(sys, 'executable', str(Path(sys.prefix) / 'bin/python'))
    monkeypatch.setenv('LUMEN_READER_SANDBOX', str(reader_launcher(tmp_path / 'paged-reader.py',
        before='import json, time\n'
        'if os.pread(0, 4, 0) == b"SLOW":\n'
        '    first = int(json.loads(sys.argv[2])["argv"][-1])\n'
        f'    open({str(starts)!r}, "a").write(str(first) + "\\n")\n'
        f'    print(json.dumps({{"info": {{"pages": {SCANNED}}}}}), flush=True)\n'
        f'    for n in range(first + 1, {SCANNED} + 1):\n'
        '        time.sleep(.5)\n'
        '        said = {"blank": n} if n == 2 else {"text": f"Page {n}\\n", "location": {"page": n}, "method": "ocr"}\n'
        '        print(json.dumps(said), flush=True)\n'
        '    sys.exit(0)')))
    rust = request.getfixturevalue('rust_server')
    yield rust, ready['owner'], lambda: [int(n) for n in starts.read_text().split()] if starts.exists() else []


def whole(reply):
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert (body['text'], body['next_offset']) == (''.join(PAGES), None), body
    assert body['coverage']['pages_without_text'] == [2], body


def test_long_scans_lend_their_places_and_lose_nothing(scanning):
    rust, owner, starts = scanning
    scans = [stored(owner, f'Scan {n}.pdf', b'SLOW scan %d' % n, 'application/pdf') for n in (1, 2)]
    short = stored(owner, 'Short.txt', b'Short words')
    with ThreadPoolExecutor(max_workers=2) as pool:
        reads = [pool.submit(page, rust, owner, row) for row in scans]
        until(lambda: len(starts()) == 2, 'the two long readings did not start')
        # Each scan takes eight seconds, a page waits six.
        began = time.monotonic()
        assert page(rust, owner, short).json()['text'] == 'Short words'
        assert time.monotonic() - began < 5
        for read in reads:
            whole(read.result(30))
    # One of them, or both, went on at the page it had reached.
    assert len(starts()) > 2 and sorted(starts())[:2] == [0, 0], starts()


def test_a_scan_nobody_waits_for_is_read_by_one_reader(scanning):
    rust, owner, starts = scanning
    whole(page(rust, owner, stored(owner, 'Scan.pdf', b'SLOW scan', 'application/pdf')))
    assert starts() == [0]


@pytest.mark.parametrize('who', ['program', 'run'])
def test_who_is_deep_in_a_scan_lends_the_place_before_there_is_anything_to_say(scanning, ready, who):
    rust, owner, starts = scanning
    short = stored(owner, 'Short.txt', b'Short words')
    # Neither has a bookmark: it reads from the first page and passes over everything before its offset.
    offset = len(''.join(PAGES[:-2]))
    if who == 'program':
        device = ok(owner.post('/api/devices', json=dict(name='Program', capabilities=['drive'])))

        def read():
            reply = rust.post(f'/bridge/drive/documents/read?format=pdf&offset={offset}', content=b'SLOW scan',
                              headers={'Authorization': 'Bearer ' + device['token']}, timeout=30)
            assert reply.status_code == 200, reply.text
            return reply.json()['text']
    else:
        # A run that goes on takes only the first place, also when it has lent it.
        row = stored(owner, 'Scan.pdf', b'SLOW scan', 'application/pdf')
        task = running_task(ready['user'], tools_enabled=True)

        def read():
            return tool_dispatch.invoke(task, 'lumen_files_read', dict(id=row['id'], offset=offset, revision=1))['text']
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as db:
            taken(db, READING[1:])
            said = pool.submit(read)
            until(lambda: starts(), 'the reading did not start')
            began = time.monotonic()
            assert page(rust, owner, short).json()['text'] == 'Short words'
            assert time.monotonic() - began < 5 and not said.done()
        assert said.result(30) == ''.join(PAGES[-2:])
    assert len(starts()) > 1 and starts()[1] > 0, starts()


def test_a_lent_place_that_does_not_come_back_is_busy_and_no_verdict_on_the_file(scanning):
    rust, owner, starts = scanning
    row = stored(owner, 'Scan.pdf', b'SLOW scan', 'application/pdf')
    with ThreadPoolExecutor(max_workers=1) as pool, connection() as db:
        # Whoever has to stand in line now waits on this until the database gives up on him.
        taken(db, (WANTED,))
        taken(db, READING[:1])
        read = pool.submit(page, rust, owner, row, len(''.join(PAGES[:-2])))
        until(lambda: starts(), 'the reading did not start')
        # Returns when the reading lends its place.
        taken(db, READING[1:])
        refused = read.result(30)
    assert (refused.status_code, refused.headers.get('retry-after')) == (503, '1'), refused.text


def test_who_waits_for_a_place_is_served_in_the_order_they_came(slow):
    rust, ready, _, _ = slow
    owner = ready['owner']
    rows = [stored(owner, f'Short {n}.txt', b'Short words %d' % n) for n in range(6)]
    served = []

    def shown(n):
        reply = page(rust, owner, rows[n])
        assert reply.status_code == 200, reply.text
        served.append(n)

    with ThreadPoolExecutor(max_workers=6) as pool:
        with connection() as other:
            taken(other, READING[:1])
            with connection() as db:
                taken(db, READING[1:])
                reads = []
                for n in range(6):
                    reads.append(pool.submit(shown, n))
                    time.sleep(.37)
            # One place is free now; those waiting take it one after another.
            [read.result(20) for read in reads]
    assert served == list(range(6))


def test_a_waiting_copy_and_save_hold_up_no_upload(slow):
    rust, ready, _, _ = slow
    owner = ready['owner']
    row = stored(owner, 'Plan.txt', b'Plan of the garden')
    checked_storage(ready)
    job = pdf_create(ready)['id']
    with connection() as db:
        bound = db.execute('SELECT input_id FROM compose_pdf_jobs WHERE task_id=%s', (job,)).fetchone()['input_id']
    calls = [lambda: copy(rust, owner, row, 'Copy.txt'),
             lambda: rust.post(f'/api/files/{bound}/save', headers=auth(owner), timeout=30)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as other:
            taken(other, COPYING[:1])
            with connection() as db:
                taken(db, COPYING[1:])
                waiting = [pool.submit(call) for call in calls]
                time.sleep(1)
                began = time.monotonic()
                uploaded = rust.post('/api/files', headers=auth(owner), timeout=30,
                                     files={'file': ('New.txt', b'new', 'text/plain')})
                assert uploaded.status_code == 200 and time.monotonic() - began < 3, uploaded.text
                assert not any(call.done() for call in waiting)
            # One place is free: one goes after the other (a save beside a copy of the same person is told "busy").
            assert [call.result(30).status_code for call in waiting] == [200, 200]


@pytest.mark.parametrize('size,way', [('1m', 'page'), ('256m', 'program')])
def test_a_full_scratch_folder_is_named_as_missing_room_not_as_damage(ready, request, monkeypatch, size, way):
    # A private file system of this size over the scratch folder, for this server only: just 256 MiB leave room for
    # the file itself, and none for what a program then sends into it.
    wrap = ['unshare', '--user', '--map-current-user', '--keep-caps', '--mount', 'sh', '-c',
            f'mount -t tmpfs -o size={size},mode=700 none "$0" && exec "$@"', os.environ['LUMEN_COMPOSE_SCRATCH']]
    if subprocess.run([*wrap, 'true']).returncode:
        pytest.skip('needs unprivileged user namespaces')
    popen = subprocess.Popen
    monkeypatch.setattr(subprocess, 'Popen', lambda args, *rest, **kw: popen(
        [*wrap, *args] if list(args)[-1:] == ['api'] else args, *rest, **kw))
    rust, owner = request.getfixturevalue('rust_server'), ready['owner']
    rust.rust_restart()
    if way == 'page':
        reply = page(rust, owner, stored(owner, 'Short.txt', b'Short words'))
    else:
        device = ok(owner.post('/api/devices', json=dict(name='Program', capabilities=['drive'])))
        reply = rust.post('/bridge/drive/documents/read?format=txt', content=b'Words',
                          headers={'Authorization': 'Bearer ' + device['token']})
    assert reply.status_code == 503, reply.text
    assert reply.json()['detail'] == (
        'Der Verarbeitungsbereich ist nicht erreichbar oder hat zu wenig freien Speicher.')


def test_a_paired_device_waits_for_a_place_no_longer_than_a_page(slow):
    _, ready, _, _ = slow
    owner = ready['owner']
    row = stored(owner, 'Short.txt', b'Short words')
    device = ok(owner.post('/api/devices', json=dict(name='Program', capabilities=['tasks', 'artifacts', 'drive'])))
    token = paired_mcp.caller.set(paired_mcp.token_user(device['token']))
    try:
        with connection() as db:
            taken(db)
            began = time.monotonic()
            with pytest.raises(HTTPException) as refused:
                paired_mcp.lumen_server_read('lumen_files_read', {'id': str(row['id'])})
            # Its program gives up after 15 s.
            assert refused.value.status_code == 503 and time.monotonic() - began < 15, refused.value.detail
    finally:
        paired_mcp.caller.reset(token)
