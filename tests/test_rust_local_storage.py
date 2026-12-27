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
