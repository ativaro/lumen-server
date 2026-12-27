"""The one native clock: block-trigger replay, concurrency, fences and slow sources."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import UUID, uuid4

import pytest

from code_clock import tick
from database import connection
from test_auth import account
from code_plans import node, plan
from test_code_runtime_v3 import entry
from test_code_triggers_v3 import clock_source, due, enable, test_saved
from test_projects import collection
from test_rust_mail_folders import imap_server as imap_server
import native_worker

pytestmark = pytest.mark.usefixtures('isolated_database')


def live(user, item):
    with connection(user['id']) as db:
        return db.execute('SELECT * FROM code_block_runs WHERE entry_id=%s AND NOT testing ORDER BY created',
                          (item['id'],)).fetchall()


def trigger(item):
    with connection() as db:
        return db.execute('SELECT * FROM code_block_triggers WHERE entry_id=%s', (item['id'],)).fetchone()


def scheduled(title):
    client, user = account()
    item = entry(client, plan(clock_source(), node('save_note', title)))
    test_saved(client, item)
    assert enable(client, item).status_code == 200
    return client, user, item


def test_clock_replay_of_the_same_occurrence_never_runs_twice():
    _, user, item = scheduled('Replayed clock')
    slot = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
    for _ in range(2):
        with connection() as db:
            db.execute('UPDATE code_block_triggers SET next_run=%s WHERE entry_id=%s', (slot, item['id']))
        tick(slot + timedelta(seconds=1))
        tick(slot + timedelta(seconds=2))
    runs = live(user, item)
    assert len(runs) == 1 and runs[0]['state'] == 'completed', [r['state'] for r in runs]
    assert runs[0]['value']['event']['background'] and runs[0]['value']['event']['kind'] == 'clock'
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE title='Replayed clock'").fetchone()['n'] == 1


def test_parallel_ticks_start_one_run():
    _, user, item = scheduled('Parallel clock')
    now = datetime.now(timezone.utc)
    due(item, now)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in [pool.submit(tick, now) for _ in range(4)]:
            future.result(timeout=30)
    assert len(live(user, item)) == 1


@pytest.mark.parametrize('event', ['changed', 'created'])
def test_a_note_starts_a_block_once_when_nobody_writes_in_it_any_more(event):
    client, user = account()
    paper = lambda title: client.post('/api/documents', json=dict(title=title, body='-', ai_allowed=True)).json()
    known, trigger_ = paper('Known'), dict(kind='note', event=event)
    if event == 'created':
        project = collection(client)
        path = '/api/project-collections/' + project['id'] + '/links'

        def add(row):
            added = client.post(path, json=dict(revision=project['revision'], kind='note', resource_id=row['id']))
            assert added.status_code == 200, added.text
            project.update(added.json())
        add(known)
        trigger_['project_id'] = project['id']
    source = dict(kind='file', ref=dict(kind='note', id=known['id'], revision=1, mode='reference'), trigger=trigger_)
    item = entry(client, plan(source, node('notify')))
    test_saved(client, item)
    response = enable(client, item)
    assert response.status_code == 200, response.text

    def looks():
        now = datetime.now(timezone.utc)
        due(item, now)
        tick(now, rested=False)
        return live(user, item)

    def rests(note):
        with connection() as db:
            db.execute("UPDATE events SET created=created-interval '2 minutes' WHERE kind='document.changed' AND subject=%s", (note['id'],))

    assert looks() == []
    if event == 'created':
        known = paper('New')
        add(known)
    for text in ('Half a', 'Half a sentence.'):
        saved = client.patch('/api/documents/' + known['id'], json=dict(revision=known['revision'], title=known['title'], body=text))
        assert saved.status_code == 200, saved.text
        known = saved.json()
        assert looks() == []
    rests(paper('Other'))  # written later by a transaction that began earlier: a higher number and an older time
    assert looks() == []
    rests(known)
    if event == 'created':  # and it was switched on before that
        with connection() as db:
            db.execute("UPDATE code_block_triggers SET observed=jsonb_set(observed,'{since}',to_jsonb((now()-interval '3 minutes')::text)) WHERE entry_id=%s", (item['id'],))
    for _ in range(2):
        [run] = looks()
        assert run['value']['event']['observed']['ref']['revision'] == known['revision'] == 3, run['value']['event']
    if event == 'created':
        return
    # A number is taken at the insert, the event is seen at the commit: a change that is not committed yet is not passed
    # by a later note that is already there and still too young.
    saved = client.patch('/api/documents/' + known['id'], json=dict(revision=3, title=known['title'], body='Once more.'))
    assert saved.status_code == 200, saved.text

    def all_rest():
        with connection() as db:
            db.execute("UPDATE events SET created=created-interval '5 minutes'")

    with connection() as held, held.transaction():
        held.execute("INSERT INTO events(data_owner,project_id,kind,payload) "
                     "SELECT data_owner,project_id,kind,payload FROM events WHERE kind='document.changed' "
                     "AND subject=%s ORDER BY id DESC LIMIT 1", (known['id'],))
        with connection() as db:
            db.execute("DELETE FROM events WHERE id=(SELECT max(id) FROM events WHERE kind='document.changed' AND subject=%s)",
                       (known['id'],))
        all_rest()
        paper('Later')
        assert len(looks()) == 1
    all_rest()
    assert len(looks()) == 2, 'the change never started the block'


def test_changed_saved_revision_stops_trigger_and_fences_its_running_run():
    client, user, item = scheduled('Fenced clock')
    now = datetime.now(timezone.utc)
    with connection() as db:
        # A Python edit always reconfigures the trigger; simulate a stale trigger beside a new revision.
        db.execute('UPDATE code_library SET revision=revision+1 WHERE id=%s', (item['id'],))
    due(item, now)
    tick(now)
    stopped = trigger(item)
    assert not stopped['enabled'] and stopped['next_run'] is None
    assert stopped['error'] == 'Gespeicherter Ablauf geändert. Bitte erneut testen und aktivieren.'
    assert not live(user, item)


def test_disabled_trigger_fails_the_open_background_step_visibly():
    _, user, item = scheduled('Paused clock')
    now = datetime.now(timezone.utc)
    due(item, now)
    tick(now)
    run = live(user, item)[0]
    assert run['state'] == 'running' and run['cursor'] == 1
    with connection() as db:
        db.execute('UPDATE code_block_triggers SET enabled=false WHERE entry_id=%s', (item['id'],))
    tick(now + timedelta(seconds=1))
    failed = live(user, item)[0]
    assert failed['state'] == 'failed'
    assert failed['value']['steps'][1]['error'] == 'Auslöser pausiert oder geändert. Keine weiteren Aktionen ausführen.'
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Paused clock'").fetchone()


def test_trigger_status_and_activation_are_native_contracts():
    client, user = account()
    item = entry(client, plan(clock_source(), node('notify')))
    base = '/api/code-library/' + item['id'] + '/block-trigger'
    status = client.get(base)
    assert status.status_code == 200, status.text
    row = status.json()
    assert row['max_parallel'] == 1 and row['test_run_id'] is None and row['daily_budget'] == row['model_budget']['limit']
    body = dict(revision=item['revision'], trigger_revision=row['revision'], enabled=True)
    untested = client.patch(base, json=body)
    assert untested.status_code == 409 and untested.json()['detail'] == 'Diese gespeicherte Fassung zuerst erfolgreich testen.'
    assert client.patch(base, json={**body, 'pause_runs': True}).json()['detail'] == \
        'Durchläufe pausieren und Aktivieren bleiben getrennte Aktionen.'
    assert client.patch(base, json={**body, 'trigger_revision': row['revision'] + 1}).status_code == 409
    assert client.patch(base, json={**body, 'extra': 1}).status_code == 422
    assert client.get('/api/code-library/' + str(uuid4()) + '/block-trigger').status_code == 404
    tested = test_saved(client, item)
    enabled = client.patch(base, json=body)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()['enabled'] and enabled.json()['test_run_id'] == tested['id']
    assert enabled.json()['revision'] == row['revision'] + 1 and enabled.json()['next_run']
    disabled = client.patch(base, json={**body, 'trigger_revision': row['revision'] + 1, 'enabled': False})
    assert disabled.status_code == 200 and not disabled.json()['enabled'] and disabled.json()['next_run'] is None
    other, _ = account()
    assert other.get(base).status_code == 404


def test_slow_mail_source_never_blocks_the_clock(imap_server, monkeypatch, tmp_path):
    from test_rust_mail_folders import mailbox as real_mailbox
    from test_rust_mail_body import mixed
    mixed(imap_server)
    owner, user, cfg, _ = real_mailbox(imap_server, monkeypatch, tmp_path)
    source = dict(kind='message', text='', trigger=dict(kind='message', account_id=cfg['id'], mailbox='INBOX', sender='',
                                                       sample=dict(uid=1, validity='7')))
    mail = owner.post('/api/inbox/rules', json=dict(id=str(uuid4()), name='Slow source',
                                                    plan=plan(source, node('notify')))).json()
    test_saved(owner, mail)
    assert enable(owner, mail).status_code == 200
    _, clock_user, clock = scheduled('Clock beside slow mail')
    now = datetime.now(timezone.utc)
    due(mail, now)
    due(clock, now)
    imap_server['ready'].clear()
    imap_server['blocked'] = True
    try:
        started = monotonic()
        native_worker.routine_tick(now)
        assert monotonic() - started < 3
        assert imap_server['ready'].wait(3), 'the mail read did not start beside the clock'
        assert len(live(clock_user, clock)) == 1
    finally:
        imap_server['blocked'] = False
        imap_server['release'].set()
    tick(now + timedelta(seconds=1))
    assert UUID(str(trigger(mail)['entry_id'])) == UUID(mail['id']) and trigger(mail)['enabled']
