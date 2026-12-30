"""Files of the apps may stay local (docs/storage.md): tasks and recordings need no extra storage, and what is local
stays readable when extra storage comes later. Vault, backups and new Photos targets keep asking for it."""
from uuid import uuid4

from database import connection
from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import rust_server as rust_server


def keep_local(name='app_data'):
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES(%s,'local-data') "
                   "ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (name,))


def test_tasks_and_recordings_stay_local_and_go_on_to_extra_storage_later(inbox_target):
    extra, _ = inbox_target
    owner, _ = account()
    keep_local()
    made = owner.post('/api/inbox/tasks', json=dict(operation_id=str(uuid4()), title='Einkauf', body='Brot und Käse'))
    assert made.status_code == 200, made.text
    task = '/api/inbox/tasks/' + made.json()['id']
    assert owner.get(task + '/content').json()['body'] == 'Brot und Käse'
    saved = owner.post('/api/media/records', json=dict(title='Notiz', mode='meeting', text='Hallo', attachments=[]))
    assert saved.status_code == 200, saved.text
    record = '/api/media/records/' + saved.json()['id']
    assert owner.get(record).json()['text'] == 'Hallo'

    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (extra,))
    assert owner.get(task + '/content').json()['body'] == 'Brot und Käse'
    assert owner.get(record).json()['text'] == 'Hallo'
    changed = owner.put(task, json=dict(operation_id=str(uuid4()), revision=1, title='Einkauf', body='Nur Brot',
                                        due='2026-11-04'))
    assert changed.status_code == 200, changed.text
    assert owner.get(task + '/content').json()['body'] == 'Nur Brot'
    with connection() as db:
        assert db.execute('SELECT body_target FROM inbox_tasks').fetchone()['body_target'] == extra


# The number that stands for no budget: the largest one the earlier version still takes in its form (8388607 GiB).
NO_BUDGET = 8388607 << 30


def test_the_server_disk_has_no_budget_until_somebody_sets_one(isolated_database):
    owner, _ = account()

    def save(name):
        return owner.post('/api/files', files={'file': (name, name.encode(), 'text/plain')})

    def record(key, size):
        with connection() as db:
            db.execute("INSERT INTO storage_objects(target_id,key,size,sha256) VALUES('local-data',%s,%s,'0')",
                       (key, size))

    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
        row = db.execute("SELECT budget_bytes FROM storage_targets WHERE id='local-data'").fetchone()
    assert row['budget_bytes'] == NO_BUDGET
    record('held', 200 << 30)
    assert save('First.txt').status_code == 200, 'more than the former 100 GiB of the factory'
    # Together these no longer fit a bigint: whoever adds them up fails.
    record('one', 1 << 62)
    record('two', 1 << 62)
    second = save('Second.txt')
    assert second.status_code == 200, second.text
    assert owner.get('/api/vault/storage').json()['ready']
    with connection() as db:
        db.execute("DELETE FROM storage_objects WHERE key IN ('one','two')")
        db.execute("UPDATE storage_targets SET budget_bytes=%s WHERE id='local-data'", (100 << 30,))
    refused = save('Third.txt')
    assert refused.status_code == 507 and 'Speicherbudget' in refused.json()['detail'], refused.text
