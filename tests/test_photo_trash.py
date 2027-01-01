"""One signed deletion for Drive and the private Photos library, through the native API."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from uuid import uuid4

import pytest

from database import connection
from native_worker import collect_deleted, execute, running_task
from photo_fixtures import private_owner, shared_library
from test_auth import account
from test_photo_cache import prepared
from test_photos import upload
from test_rust_api import auth, rust_server as rust_server
from test_rust_drive_edit import discard, edit_body

TRASH = '/api/drive/trash'


def library(client):
    return next(item['id'] for item in client.get('/api/photos/settings').json()['libraries'] if item['personal'])


def preview(client, **target):
    result = client.post(TRASH, json=target)
    assert result.status_code == 200, result.text[:300]
    return result.json()


def purge(client, **target):
    review = preview(client, **target)
    result = client.post(TRASH, json=dict(target, confirmation=review['confirmation']))
    assert result.status_code == 200, result.text[:300]
    return review


def imported(db, user, file):
    identity = uuid4()
    db.execute(
        """INSERT INTO photo_imports(id,data_owner,source_id,source_path,source_device,source_inode,storage_target)
                  VALUES(%s,%s,gen_random_uuid(),'album',1,1,'local-data')""",
        (identity, user['data_owner']),
    )
    db.execute(
        """INSERT INTO photo_import_items(import_id,data_owner,position,path,size,stamp,mime,state,file_id)
                  VALUES(%s,%s,0,'private.png',1,'{}','image/png','imported',%s)""",
        (identity, user['data_owner'], file),
    )


@pytest.mark.parametrize('place', ['library', 'drive', 'locked'])
def test_cleanup_of_old_previews_labels_faces_import_and_bytes(isolated_database, place):
    from test_photo_locked import config, envelope

    owner, user = account()
    source, _, _ = prepared(owner, user)
    identity = source['id']
    with connection() as db:
        imported(db, user, identity)
        db.execute(
            "UPDATE files SET mime='image/jpeg',name=replace(name,'.webp','.jpg') WHERE saved_from=%s", (identity,)
        )
        db.execute(
            "INSERT INTO photo_labels(family,data_owner,caption) VALUES(%s,%s,'lake')", (identity, user['data_owner'])
        )
        db.execute(
            "INSERT INTO photo_analysis(file_id,data_owner,model,categories) VALUES(%s,%s,'test','[]')",
            (identity, user['data_owner']),
        )
        person = uuid4()
        db.execute("INSERT INTO photo_people(id,data_owner) VALUES(%s,%s)", (person, user['data_owner']))
        db.execute(
            """INSERT INTO photo_faces(id,data_owner,file_id,person_id,box,embedding)
                      VALUES(gen_random_uuid(),%s,%s,%s,ARRAY[0,0,1,1],array_fill(0::real,ARRAY[128]))""",
            (user['data_owner'], identity, person),
        )
        album = uuid4()
        db.execute("INSERT INTO photo_albums(id,data_owner,title) VALUES(%s,%s,'Trips')", (album, user['data_owner']))
        db.execute(
            "INSERT INTO photo_album_items(album_id,family,source_id,data_owner) VALUES(%s,%s,%s,%s)",
            (album, identity, identity, user['data_owner']),
        )
        keys = [
            row['key']
            for row in db.execute(
                "SELECT coalesce(storage_key,id::text) AS key FROM files WHERE id=%s OR saved_from=%s",
                (identity, identity),
            )
        ]
    paths = [Path(os.environ['LUMEN_DATA']) / 'files' / key for key in keys]
    assert len(paths) == 3 and all(p.is_file() for p in paths)
    if place == 'locked':
        owner.post('/api/photos/locked', json=config()).raise_for_status()
        route = '/api/photos/locked/assets/' + str(uuid4())
        owner.put(route, content=envelope(), headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
        owner.post(
            route + '/move-in', json=dict(source_id=identity, revision=source['revision'], sha256=source['sha256'])
        ).raise_for_status()
    elif place == 'drive':
        owner.patch('/api/files/' + identity, json=edit_body(source, folder_id=None, trashed=True)).raise_for_status()
        purge(owner, all=True)
    else:
        discard(owner, source)
        assert owner.post(TRASH, json={'files': [identity]}).status_code == 409
        purge(owner, library=library(owner), files=[identity])
    with connection() as db:
        for table in (
            'photo_import_items',
            'photo_album_items',
            'photo_labels',
            'photo_analysis',
            'photo_faces',
            'photo_people',
            'photos',
        ):
            assert not db.execute('SELECT 1 FROM ' + table).fetchone(), table
        assert db.execute("SELECT 1 FROM photo_albums WHERE id=%s", (album,)).fetchone()
    assert collect_deleted() == 3
    assert all(not p.exists() for p in paths)
    if place == 'locked':
        assert owner.get(route + '/content').content == envelope()


def test_history_copy_variant_ocr_and_source_rights(isolated_database):
    owner, user = account()
    source = upload(owner, private_owner(user))
    identity = source['id']
    path = '/api/photos/' + identity + '/variants'
    task = owner.post(path, json={'request_id': str(uuid4()), 'recipe': {'rotation': 1}}).json()
    execute(task['id'])
    variant = owner.get(path).json()[0]['file_id']
    copied = owner.post(
        '/api/files/' + identity + '/copy',
        json={'operation_id': str(uuid4()), 'revision': source['revision'], 'name': 'Copy.png'},
    ).json()['id']
    ocr = running_task(user, kind='photo_ocr', media_file=identity, state='completed', result='generated words')
    discard(owner, source)
    purge(owner, library=library(owner), all=True)
    assert owner.get('/api/tasks').status_code == 200
    for job in (task, ocr):
        detail = '/api/tasks/' + str(job['id'])
        shown = owner.get(detail)
        assert shown.status_code == 200, shown.text
        assert not shown.json().get('artifact_id') and 'generated words' not in shown.text
        retry = owner.post(detail + '/rerun', json={'request_id': str(uuid4()), 'revision': shown.json()['revision']})
        assert retry.status_code in (403, 404, 409, 422), retry.text
    note = owner.post(
        '/api/photos/text/' + str(ocr['id']) + '/note',
        json={'request_id': str(uuid4()), 'title': 'Note', 'text': 'Review'},
    )
    assert note.status_code == 409, note.text
    assert owner.get(path).status_code == 404
    history = owner.get('/api/photos/' + variant + '/variants').json()
    assert [(row['file_id'], row['source_id']) for row in history] == [(variant, identity)]
    assert owner.get('/api/photos/' + variant + '/preview').status_code == 200
    import tool_dispatch

    for file in (copied, variant):
        found = running_task(user, tools_enabled=True)
        name = owner.get('/api/files/' + file).json()['name']
        tool_dispatch.invoke(found, 'lumen_files_search', {'query': name})
        sources = tool_dispatch.recorded(found, 'lumen_files_search')
        assert 'file:' + file in sources and 'own:read' not in sources, sources
        assert owner.get('/api/files/' + file + '/content').status_code == 200
    with connection() as db:
        assert (
            db.execute("SELECT count(*) n FROM files WHERE saved_from=%s AND purpose='user'", (identity,)).fetchone()[
                'n'
            ]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) n FROM tasks WHERE media_file=%s AND artifact_id IS NULL", (identity,)
            ).fetchone()['n']
            >= 2
        )
        assert not db.execute("SELECT 1 FROM files WHERE purpose='task_result'").fetchone()
        assert not db.execute(
            """SELECT 1 FROM tasks WHERE media_file=%s AND
                               (prompt<>'' OR photo_recipe IS NOT NULL OR result<>'' OR error<>'')""",
            (identity,),
        ).fetchone()


def test_transcribed_recording_preserves_history(isolated_database):
    owner, user = account()
    audio = owner.post('/api/files', files={'file': ('spoken.wav', b'RIFFtest', 'audio/wav')}).json()
    job = running_task(user, kind='transcription', media_file=audio['id'], state='completed', result='transcript')
    discard(owner, audio)
    purge(owner, all=True)
    detail = '/api/tasks/' + str(job['id'])
    assert owner.get(detail).json()['result'] == 'transcript'
    assert owner.post(
        detail + '/rerun', json={'request_id': str(uuid4()), 'revision': job['revision']}
    ).status_code in (403, 404, 409, 422)
    assert collect_deleted() == 1


def test_live_companion_signature_and_simultaneous_restore(isolated_database, rust_server):
    owner, user = account()
    source = upload(owner, private_owner(user))
    movie = uuid4()
    with connection() as db:
        db.execute("UPDATE files SET name='Lake.heic',mime='image/heic',trashed=true WHERE id=%s", (source['id'],))
        db.execute(
            """INSERT INTO files(id,family,data_owner,author_id,folder_id,name,mime,size,sha256,trashed)
                   VALUES(%s,%s,%s,%s,%s,'lake.MOV','video/quicktime',1,%s,true)""",
            (movie, movie, user['data_owner'], user['id'], source['folder_id'], 'a' * 64),
        )
    target = dict(library=library(owner), files=[source['id']])
    review = preview(owner, **target)
    assert {f['id'] for f in review['files']} == {source['id'], str(movie)}
    with connection() as db:
        db.execute("UPDATE files SET trashed=false WHERE id=%s", (movie,))
    assert owner.post(TRASH, json=dict(target, confirmation=review['confirmation'])).status_code == 409
    review = preview(owner, **target)
    assert len(review['files']) == 1
    headers = auth(owner)
    with ThreadPoolExecutor(max_workers=2) as pool:
        delete = pool.submit(
            rust_server.post, TRASH, headers=headers, json=dict(target, confirmation=review['confirmation'])
        )
        restore = pool.submit(
            rust_server.patch,
            '/api/files/' + source['id'],
            headers=headers,
            json=edit_body(source, name='Lake.heic', trashed=False),
        )
        assert sorted([delete.result().status_code, restore.result().status_code]) in ([200, 409], [200, 404])
    with connection() as db:
        assert db.execute("SELECT 1 FROM files WHERE id=%s AND NOT trashed", (movie,)).fetchone()


def test_blockers_and_background_job(isolated_database):
    owner, user = account()
    source = upload(owner, private_owner(user))
    job = running_task(user, kind='photo_process', media_file=source['id'], state='queued')
    discard(owner, source)
    target = dict(library=library(owner), all=True)

    def blocked(reason):
        response = owner.post(TRASH, json=target)
        assert response.status_code == 409 and source['name'] in response.text and reason in response.text, (
            response.text
        )

    blocked('Auftrag')
    with connection() as db:
        db.execute("UPDATE tasks SET photo_background=true WHERE id=%s", (job['id'],))
    execute(job['id'])
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (job['id'],)).fetchone()['state'] == 'failed'
    job = running_task(user, kind='photo_process', media_file=source['id'], state='queued', photo_background=True)
    with connection() as db:
        db.execute(
            "INSERT INTO reader_marks(id,data_owner,author_id,file_id,page,quote,note) VALUES(gen_random_uuid(),%s,%s,%s,1,'test','private')",
            (user['data_owner'], user['id'], source['id']),
        )
    blocked('Lesemarkierung')
    with connection() as db:
        db.execute("DELETE FROM reader_marks WHERE file_id=%s", (source['id'],))
        db.execute(
            """INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash)
                      VALUES(gen_random_uuid(),%s,%s,1,'server','server','',%s,'test','test')""",
            (job['id'], user['data_owner'], source['id']),
        )
    blocked('verwendet')
    with connection() as db:
        db.execute('DELETE FROM handoffs WHERE task_id=%s', (job['id'],))
    purge(owner, **target)
    execute(job['id'])
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s', (job['id'],)).fetchone()['state'] == 'failed'
        assert not db.execute('SELECT 1 FROM photos WHERE file_id=%s', (source['id'],)).fetchone()


def test_private_scope_devices_guests_and_stale_confirmation(isolated_database, rust_server):
    from test_chat_guests import group, invite, person
    from test_mobile_scopes import paired_mobile
    from test_project_sync import paired

    owner, user, mobile, _ = paired_mobile()
    device, _ = paired(owner, ['drive', 'photos'])
    stranger, other = account()
    own = discard(owner, upload(owner, private_owner(user)))
    secret = discard(stranger, upload(stranger, private_owner(other), 'Private-name.png'))
    project = shared_library(owner, other, role='editor')
    project_file = discard(owner, upload(owner, project, 'Project-name.png'))
    project_id = next(x['id'] for x in owner.get('/api/photos/settings').json()['libraries'] if not x['personal'])
    target = dict(library=library(owner), all=True)
    review = preview(owner, **target)
    assert [f['id'] for f in review['files']] == [own['id']]
    for client, body in [
        (stranger, target),
        (owner, dict(library=library(stranger), all=True)),
        (owner, dict(library=library(owner), files=[own['id'], secret['id']])),
        (owner, dict(library=project_id, all=True)),
        (stranger, dict(library=project_id, all=True)),
    ]:
        refused = client.post(TRASH, json=body)
        assert refused.status_code in (403, 404, 409) and all(
            f['name'] not in refused.text for f in (secret, own, project_file)
        )
    anna, ben = person('Anna'), person('Ben')
    guest = invite(anna, group(anna, ben))
    for headers in [
        dict(device.headers),
        {'Cookie': auth(owner)['Cookie']},
        {'Origin': 'http://testserver', 'Authorization': 'Bearer ' + guest['key']},
    ]:
        assert rust_server.post(TRASH, headers=headers, json=target).status_code in (401, 403)
    # The person's phone is the person: it sees the same list.
    seen = rust_server.post(TRASH, headers=auth(mobile), json=target)
    assert seen.status_code == 200 and [f['id'] for f in seen.json()['files']] == [own['id']], seen.text
    discard(owner, upload(owner, private_owner(user), 'New.png'))
    assert owner.post(TRASH, json=dict(target, confirmation=review['confirmation'])).status_code == 409
    purge(owner, **target)
    assert owner.get('/api/files/' + project_file['id']).status_code == 200
    assert stranger.get('/api/files/' + secret['id']).status_code == 200


def test_desktop_contract_keeps_its_inputs_and_device_loses_source(isolated_database, rust_server, monkeypatch):
    from test_desktop_photos import photo_session, paired

    monkeypatch.setenv('LUMEN_ORIGIN', rust_server.rust_env['LUMEN_ORIGIN'])
    owner, user, device, _ = paired()
    image = upload(owner, private_owner(user))
    with connection() as db:
        db.execute('UPDATE devices SET capabilities=%s WHERE id=%s', (['photos', 'drive', 'tasks'], device['id']))
    headers = photo_session(rust_server, device, user)
    task = rust_server.post(
        '/api/photos/' + image['id'] + '/process', headers=headers, json={'request_id': str(uuid4())}
    ).json()
    execute(task['id'])
    path = '/api/tasks/' + task['id']
    assert rust_server.get(path, headers=headers).json()['state'] == 'completed'
    discard(owner, image)
    purge(owner, library=library(owner), all=True)
    with connection() as db:
        assert db.execute(
            """SELECT 1 FROM tasks t JOIN desktop_app_tasks a ON a.task_id=t.id
                           WHERE t.id=%s AND a.contract_hash=lumen_desktop_photo_contract(t)
                           AND t.media_file=%s AND artifact_id IS NULL""",
            (task['id'], image['id']),
        ).fetchone()
    assert rust_server.get('/api/tasks', headers=auth(owner)).status_code == 200
    assert rust_server.get(path, headers=auth(owner)).status_code == 200
    assert rust_server.get(path, headers=headers).status_code in (403, 404)


def test_null_library_never_means_drive_and_eligibility_is_private(isolated_database):
    owner, user = account()
    discard(owner, owner.post('/api/files', files={'file': ('drive.txt', b'Test')}).json())
    assert owner.post(TRASH, json=dict(all=True, library=None)).status_code in (400, 422)
    assert not owner.get('/api/photos/collections').json()['can_empty']
    discard(owner, upload(owner, private_owner(user)))
    assert owner.get('/api/photos/collections').json()['can_empty']
    purge(owner, library=library(owner), all=True)
    assert not owner.get('/api/photos/collections').json()['can_empty']
    assert preview(owner, all=True)['files'][0]['name'] == 'drive.txt'


def test_phone_and_drive_read_after_purge(isolated_database):
    from test_mobile_scopes import paired_mobile
    from test_photo_mobile import grants
    from test_project_sync import paired

    owner, user, phone, ticket = paired_mobile()
    grants(owner, ticket, ['photos', 'tasks', 'drive'])
    desktop, _ = paired(owner, ['drive'])
    source = upload(owner, private_owner(user))
    task = phone.post('/api/photos/' + source['id'] + '/process', json={'request_id': str(uuid4())})
    assert task.status_code == 200, task.text
    job = task.json()['id']
    execute(job)
    assert phone.get('/api/tasks/' + job).json()['state'] == 'completed'
    discard(owner, source)
    before = desktop.get('/bridge/drive/inventory').json()['cursor']
    purge(owner, library=library(owner), all=True)
    assert phone.get('/api/tasks/' + job).status_code in (403, 404)
    assert all(row['id'] != job for row in phone.get('/api/tasks').json())
    assert phone.get('/api/photos/' + source['id'] + '/thumbnail').status_code in (403, 404)

    def confirm(cursor):
        return desktop.post('/bridge/drive/changes', json={'cursor': cursor, 'files': [source['id']], 'folders': []})

    assert confirm(before).status_code == 409
    assert confirm(desktop.get('/bridge/drive/inventory').json()['cursor']).json()['files'] == [source['id']]


def test_playback_and_shared_storage_are_collected_once(isolated_database):
    owner, user = account()
    source, _, _ = prepared(owner, user)
    with connection() as db:
        key = db.execute('SELECT preview_id FROM photos WHERE file_id=%s', (source['id'],)).fetchone()['preview_id']
        video = uuid4()
        db.execute(
            """INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,purpose,saved_from,storage_key)
                      VALUES(%s,%s,%s,%s,'playback.mp4','video/mp4',42,%s,'photo_preview',%s,%s)""",
            (video, video, user['data_owner'], user['id'], 'c' * 64, source['id'], str(key)),
        )
        db.execute(
            "UPDATE photos SET metadata=jsonb_build_object('playback_id',%s::text) WHERE file_id=%s",
            (str(video), source['id']),
        )
    discard(owner, source)
    purge(owner, library=library(owner), all=True)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM files WHERE id=%s", (video,)).fetchone()
    assert collect_deleted() == 3
