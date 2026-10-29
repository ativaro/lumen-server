"""Paged photo status keeps task priority, import links and account isolation."""
import pytest

from photo_fixtures import private_owner
from server.db import connection
from test_auth import account
from test_photo_import import source, scan, start as start_import
from test_photos import upload, start

pytestmark = pytest.mark.usefixtures('isolated_database')


def test_page_and_detail_keep_active_task_priority_and_empty_status(source):
    client, user, _, _ = source
    photos = [upload(client, private_owner(user), f'Photo-{n}.png') for n in range(3)]
    old = start(client, photos[0]).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (old['id'],))
    newer = start(client, photos[0]).json()
    manifest = scan(source)
    imported = start_import(client, manifest)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (newer['id'],))
        db.execute("UPDATE tasks SET state='paused' WHERE id=%s", (old['id'],))
        db.execute('UPDATE photo_import_items SET file_id=%s WHERE import_id=%s AND position=0',
                   (photos[1]['id'], manifest['id']))
    stranger, other = account()
    hidden = upload(stranger, private_owner(other), 'Foreign.png')
    start(stranger, hidden).raise_for_status()
    page = client.get('/api/photos')
    page.raise_for_status()
    rows = {item['id']:item for item in page.json()['items']}
    assert set(rows) == {item['id'] for item in photos}
    assert rows[photos[0]['id']]['task'] == dict(id=old['id'], state='paused', error='')
    assert rows[photos[1]['id']]['task'] == dict(id=imported['id'], state='queued', error='')
    assert rows[photos[2]['id']]['task'] is None
    assert client.get('/api/photos/'+photos[0]['id']).json()['task'] == rows[photos[0]['id']]['task']
    assert stranger.get('/api/photos/'+photos[0]['id']).status_code == 404
