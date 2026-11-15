"""A Photos window receives one live photo grant, not the desktop's other areas."""
import hashlib
import secrets

from database import connection
from test_desktop_app_session import paired, ISSUE, EXCHANGE
from test_photo_cache import prepared


def photo_session(rust_server, device, user):
    verifier = secrets.token_urlsafe(32)
    ticket = rust_server.post(ISSUE, headers={'Authorization': 'Bearer ' + device['token']},
                             json={'app': 'photos', 'challenge': hashlib.sha256(verifier.encode()).hexdigest()})
    assert ticket.status_code == 200, ticket.text
    rust_server.cookies.clear()  # Each native window exchanges with its own empty cookie jar.
    exchanged = rust_server.post(EXCHANGE, headers={'Origin': 'http://testserver'}, json={
        'app': 'photos', 'ticket': ticket.json()['ticket'], 'verifier': verifier,
        'user_id': str(user['id']), 'device_id': device['id']})
    assert exchanged.status_code == 200, exchanged.text
    return {'Cookie': 'lumen_session=' + exchanged.cookies['lumen_session'],
            'X-Lumen-CSRF': exchanged.json()['csrf'], 'Origin': 'http://testserver'}


def test_photos_library_bytes_scope_and_revocation(rust_server):
    owner, user, device, _ = paired()
    photo, payload, _ = prepared(owner, user)
    with connection() as db:
        db.execute('UPDATE devices SET capabilities=%s WHERE id=%s', (['notes', 'photos', 'drive', 'tasks'], device['id']))
    headers = photo_session(rust_server, device, user)
    profile = rust_server.get('/api/me', headers=headers)
    assert profile.status_code == 200, profile.text
    assert profile.json()['user']['desktop_app'] == 'photos'
    capabilities = profile.json()['user']['capabilities']
    assert capabilities == ['photos']
    gallery = rust_server.get('/api/photos', headers=headers)
    assert gallery.status_code == 200, gallery.text
    assert photo['id'] in [row['id'] for row in gallery.json()['items']]
    image = rust_server.get('/api/photos/' + photo['id'] + '/thumbnail', headers=headers)
    assert image.status_code == 200 and image.content == payload
    for path in ['/api/documents', '/api/drive/browse', '/api/code-library', '/api/inbox/accounts']:
        status = rust_server.get(path, headers=headers).status_code
        assert status == 403, path
    with connection() as db:
        db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device['id'],))
    gallery_status = rust_server.get('/api/photos', headers=headers).status_code
    image_status = rust_server.get('/api/photos/' + photo['id'] + '/thumbnail', headers=headers).status_code
    assert gallery_status in (401, 403)
    assert image_status in (401, 403)


def test_photo_upload_metadata_and_job_are_scoped(rust_server, monkeypatch):
    monkeypatch.setenv("LUMEN_ORIGIN", rust_server.rust_env["LUMEN_ORIGIN"])
    from uuid import uuid4
    from test_photos import configure, png
    from photo_fixtures import private_owner
    from native_worker import execute
    owner, user, device, _ = paired()
    folder = configure(owner, private_owner(user))
    with connection() as db:
        db.execute('UPDATE devices SET capabilities=%s WHERE id=%s', (['photos', 'drive', 'tasks', 'projects'], device['id']))
    headers = photo_session(rust_server, device, user)
    imported = rust_server.post('/api/files', headers=headers, data={'photos':'true','folder':folder},
                                files={'file':('Desktop.png',png(),'image/png')})
    assert imported.status_code == 200, imported.text
    photo = imported.json()
    content = rust_server.get('/api/files/'+photo['id']+'/content', headers=headers)
    assert content.status_code == 200 and content.content == png()
    favorite = rust_server.put('/api/files/'+photo['id']+'/favorite', headers=headers,json={'favorite':True})
    assert favorite.status_code == 200, favorite.text
    sources = rust_server.get('/api/sources',headers=headers)
    assert sources.status_code == 200, sources.text
    selectors = rust_server.get('/api/file-folders',headers=headers)
    assert selectors.status_code == 200, selectors.text
    outside = rust_server.post('/api/files', headers=headers,files={'file':('outside.txt',b'private drive','text/plain')})
    assert outside.status_code == 403, outside.text
    from test_project_collections import create
    project = create(owner, 'Photos check')
    listing = rust_server.get('/api/project-collections',headers=headers)
    assert listing.status_code == 200, listing.text
    linked = rust_server.post('/api/project-collections/'+project['id']+'/links', headers=headers,
                             json={'kind':'file','resource_id':photo['id'],'revision':project['revision']})
    assert linked.status_code == 200, linked.text
    project_detail = rust_server.get('/api/project-collections/'+project['id'],headers=headers)
    assert project_detail.status_code == 403
    ordinary = owner.post('/api/files',files={'file':('Outside.txt',b'outside Photos','text/plain')}).json()
    denied = rust_server.get('/api/files/'+ordinary['id']+'/content',headers=headers)
    assert denied.status_code == 403
    denied_link = rust_server.post('/api/project-collections/'+project['id']+'/links',headers=headers,
                                  json={'kind':'file','resource_id':ordinary['id'],'revision':linked.json()['revision']})
    assert denied_link.status_code == 403
    denied_note = rust_server.post('/api/photos/text/'+photo['id']+'/note',headers=headers,json={})
    assert denied_note.status_code == 403
    renamed = rust_server.patch('/api/files/'+photo['id'],headers=headers,
        json={'name':'Updated.png','revision':photo['revision'],'folder_id':photo['folder_id'],'trashed':False})
    assert renamed.status_code == 200, renamed.text
    key = {'request_id':str(uuid4())}
    submitted = rust_server.post('/api/photos/'+photo['id']+'/process',headers=headers,json=key)
    assert submitted.status_code == 200, submitted.text
    task = submitted.json()
    replay = rust_server.post('/api/photos/'+photo['id']+'/process',headers=headers,json=key)
    assert replay.status_code == 200 and replay.json()['id'] == task['id']
    execute(task['id'])
    detail = rust_server.get('/api/tasks/'+task['id'],headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()['state'] == 'completed', detail.text
    preview = rust_server.get('/api/photos/'+photo['id']+'/thumbnail',headers=headers)
    assert preview.status_code == 200 and preview.content.startswith(b'RIFF')
    queued = rust_server.post('/api/photos/'+photo['id']+'/process',headers=headers,json={'request_id':str(uuid4())})
    assert queued.status_code == 200, queued.text
    other_headers = photo_session(rust_server, device, user)
    foreign = rust_server.get('/api/tasks/'+task['id'],headers=other_headers)
    assert foreign.status_code == 200 and foreign.json()['state']=='completed', foreign.text
    # The second window cannot adopt the first window's idempotency key.
    foreign_replay = rust_server.post('/api/photos/'+photo['id']+'/process',headers=other_headers,json=key)
    assert foreign_replay.status_code == 403, foreign_replay.text
    with connection() as db:
        db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(device['id'],))
    execute(queued.json()['id'])
    with connection() as db:
        state = db.execute('SELECT state FROM tasks WHERE id=%s',(queued.json()['id'],)).fetchone()['state']
    assert state != 'completed'


def test_photos_reads_existing_results_only_while_the_source_is_available(rust_server, monkeypatch):
    from uuid import uuid4
    from native_worker import execute, running_task
    monkeypatch.setenv('LUMEN_ORIGIN',rust_server.rust_env['LUMEN_ORIGIN'])
    owner,user,device,_=paired()
    photo,_,_=prepared(owner,user)
    existing=owner.post('/api/photos/'+photo['id']+'/process',json={'request_id':str(uuid4())})
    assert existing.status_code==200,existing.text
    task=existing.json();execute(task['id'])
    with connection() as db:
        db.execute('UPDATE devices SET capabilities=%s WHERE id=%s',(['photos','tasks'],device['id']))
    headers=photo_session(rust_server,device,user)
    readable=rust_server.get('/api/tasks/'+task['id'],headers=headers)
    assert readable.status_code==200 and readable.json()['state']=='completed',readable.text
    other=running_task(user,kind='assistant')
    denied=rust_server.get('/api/tasks/'+str(other['id']),headers=headers)
    assert denied.status_code==403
    with connection() as db:
        db.execute('UPDATE files SET trashed=true WHERE id=%s',(photo['id'],))
    revoked=rust_server.get('/api/tasks/'+task['id'],headers=headers)
    assert revoked.status_code in (403,404)
