"""Native conversation sources retain both device-area and original-resource access."""
from uuid import UUID, uuid4
import pytest
from test_mobile_scopes import paired_mobile
from test_auth import account
from test_photos import configure
from server.db import connection
from server.data_ownership import DataOwner

pytestmark = pytest.mark.usefixtures('isolated_database')


def grants(owner, device, areas):
    path = '/api/devices/' + device + '/data-access'
    before = owner.get(path).json()
    reply = owner.put(path, json=dict(areas=areas, revision=before['revision']))
    assert reply.status_code == 200, reply.text


def file(owner, name='Drive.txt', text=b'Selected source'):
    reply = owner.post('/api/files', files={'file': (name, text, 'text/plain')})
    assert reply.status_code == 200, reply.text
    return dict(id=reply.json()['id'], kind='file', revision=1, mode='reference')


def note(owner):
    reply = owner.post('/api/documents', json=dict(title='Selected note', body='Note content', ai_allowed=True))
    assert reply.status_code == 200, reply.text
    return dict(id=reply.json()['id'], kind='note', revision=reply.json()['revision'], mode='reference')


def ids(response):
    assert response.status_code == 200, response.text
    return {row['id'] for row in response.json()['items']}


def test_picker_and_explicit_reads_use_notes_drive_and_photos_grants_without_code(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, mobile, device = paired_mobile()
    document, ordinary = note(owner), file(owner)
    photo = file(owner, 'Photo-library-source.txt')
    folder = configure(owner, DataOwner(user['id']))
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (folder, photo['id']))
    other, _ = account()
    foreign = file(other, 'Foreign.txt')
    grants(owner, device, ['tasks'])
    assert ids(mobile.get('/api/context/sources')).isdisjoint({document['id'], ordinary['id'], photo['id']})
    for ref in (document, ordinary, photo):
        for endpoint in ('capability', 'preview'):
            assert mobile.post('/api/context/' + endpoint, json=ref).status_code == 403
    grants(owner, device, ['tasks', 'notes', 'drive'])
    selected = ids(mobile.get('/api/context/sources'))
    assert {document['id'], ordinary['id']} <= selected and photo['id'] not in selected and foreign['id'] not in selected
    assert mobile.post('/api/context/preview', json=document).json()['text'] == 'Note content'
    assert mobile.post('/api/context/preview', json=ordinary).json()['text'] == 'Selected source'
    assert mobile.post('/api/context/capability', json=photo).status_code == 403
    assert mobile.post('/api/context/capability', json=foreign).status_code == 404
    grants(owner, device, ['tasks', 'photos'])
    selected = ids(mobile.get('/api/context/sources'))
    assert photo['id'] in selected and document['id'] not in selected and ordinary['id'] not in selected
    assert mobile.post('/api/context/preview', json=photo).json()['text'] == 'Selected source'
    grants(owner, device, ['notes', 'drive', 'photos'])
    assert mobile.get('/api/context/sources').status_code == 403


def test_artifacts_are_not_granted_by_tasks_or_drive(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, _, mobile, device = paired_mobile()
    artifact = file(owner, 'Result.txt')
    task=owner.post('/api/tasks',json=dict(prompt='Create test result',idempotency_key=str(uuid4())))
    assert task.status_code==200,task.text
    with connection() as db:
        db.execute("UPDATE files SET purpose='task_result' WHERE id=%s", (artifact['id'],))
        db.execute("UPDATE tasks SET state='completed',result='Selected source',artifact_id=%s WHERE id=%s", (artifact['id'],task.json()['id']))
    grants(owner, device, ['tasks', 'drive'])
    assert artifact['id'] not in ids(mobile.get('/api/context/sources'))
    assert mobile.post('/api/context/capability', json=artifact).status_code == 403
    grants(owner, device, ['tasks', 'artifacts'])
    assert artifact['id'] in ids(mobile.get('/api/context/sources'))
    assert mobile.post('/api/context/preview', json=artifact).json()['text'] == 'Selected source'


def test_picker_rejects_old_revisions_ai_denied_notes_and_foreign_conversations(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, _, mobile, device = paired_mobile()
    document, ordinary = note(owner), file(owner)
    grants(owner, device, ['tasks', 'notes', 'drive'])
    changed = owner.patch('/api/documents/' + document['id'], json=dict(revision=document['revision'], title='Changed', body='New source'))
    assert changed.status_code == 200, changed.text
    with connection() as db:
        db.execute('UPDATE files SET version=2 WHERE id=%s', (ordinary['id'],))
    for ref in (document, ordinary):
        for endpoint in ('capability', 'preview'):
            assert mobile.post('/api/context/' + endpoint, json=ref).status_code == 409
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (document['id'],))
    assert document['id'] not in ids(mobile.get('/api/context/sources'))
    assert mobile.post('/api/context/capability', json={**document, 'revision': changed.json()['revision']}).status_code == 403
    for client, expected in ((owner, 200), (account()[0], 404)):
        response = client.post('/api/tasks', json=dict(prompt='Earlier thought', idempotency_key=str(uuid4())))
        assert response.status_code == 200, response.text
        identity = response.json()['id']
        with connection() as db:
            revision = db.execute("UPDATE tasks SET state='completed',result='Earlier answer' WHERE id=%s RETURNING context_revision", (identity,)).fetchone()['context_revision']
        ref = dict(id=identity, kind='conversation', revision=revision, mode='reference')
        assert mobile.post('/api/context/capability', json=ref).status_code == expected


def test_preview_rechecks_file_area_after_read_before_return(monkeypatch, tmp_path):
    from server import context
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, _, mobile, device = paired_mobile()
    ordinary = file(owner)
    grants(owner, device, ['tasks', 'drive'])
    original = context.read
    def reclassified(db, ref, **kwargs):
        value = original(db, ref, **kwargs)
        with connection() as editor:
            editor.execute("UPDATE files SET purpose='task_result' WHERE id=%s", (UUID(ref['id']),))
        return value
    monkeypatch.setattr(context, 'read', reclassified)
    response = mobile.post('/api/context/preview', json=ordinary)
    assert response.status_code == 403, response.text
    assert 'Selected source' not in response.text
