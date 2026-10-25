"""Live-photo pairing must stay folder- and access-bound when the gallery batches it."""
from photo_fixtures import private_owner
from uuid import uuid4

import pytest

from server.db import connection
from test_auth import account
from test_photos import configure

pytestmark = pytest.mark.usefixtures('isolated_database')


def test_live_pairs_preserve_folder_case_version_and_revocation(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user = account()
    stranger, foreign = account()
    root = configure(client, private_owner(user))
    other_root = configure(stranger, private_owner(foreign))
    nested = uuid4()
    with connection() as db:
        db.execute("INSERT INTO file_folders(id,data_owner,name,parent_id) VALUES(%s,%s,'Nested',%s)",
                   (nested, private_owner(user), root))

    def file(name, mime, folder=root, actor=user, **fields):
        identity = uuid4()
        with connection() as db:
            db.execute("""INSERT INTO files(id,family,data_owner,author_id,folder_id,name,mime,size,sha256,current,trashed,purpose,created)
              VALUES(%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s,now()+(%s * interval '1 second'))""",
              (identity, identity, private_owner(actor), actor['id'], folder, name, mime, 'a' * 64,
               fields.get('current', True), fields.get('trashed', False), fields.get('purpose', 'user'), fields.get('age', 0)))
        return str(identity)

    still = file('Ärger.v2.HEIC', 'image/heic')
    nested_still = file('Ärger.v2.HEIC', 'image/heic', folder=nested)
    ordinary = file('Plain.png', 'image/png')
    unpaired = file('Missing.jpg', 'image/jpeg')
    older = file('ÄRGER.v2.MOV', 'video/quicktime', age=-2)
    newest = file('ärger.v2.mov', 'video/quicktime', age=-1)
    nested_movie = file('Ärger.v2.MOV', 'video/quicktime', folder=nested)
    file('Ärger.v2.mov', 'video/quicktime', folder=other_root, actor=foreign)
    file('ÄRGER.v2.MOV', 'video/quicktime', current=False, age=2)
    file('Ärger.v2.mov', 'video/quicktime', trashed=True, age=3)
    file('Ärger.v2.MOV', 'video/quicktime', purpose='context', age=4)
    file('Missing.mov', 'video/mp4')

    def read_all():
        items, cursor = {}, None
        while True:
            response = client.get('/api/photos', params={'limit': 2, **({'after': cursor} if cursor else {})})
            assert response.status_code == 200, response.text
            page = response.json()
            items.update({row['id']: row for row in page['items']})
            cursor = page['next_cursor']
            if not cursor:
                return items

    items = read_all()
    assert items[still]['live_video_id'] == newest
    assert items[nested_still]['live_video_id'] == nested_movie
    assert items[ordinary]['live_video_id'] is None and items[unpaired]['live_video_id'] is None
    assert client.get('/api/photos/' + still).json()['live_video_id'] == newest
    assert stranger.get('/api/photos/' + still).status_code == 404
    with connection() as db:
        db.execute('UPDATE files SET trashed=true WHERE id=%s', (newest,))
        db.execute('UPDATE photo_libraries SET enabled=false WHERE data_owner=%s', (private_owner(foreign),))
    assert read_all()[still]['live_video_id'] == older
    with connection() as db:
        db.execute('UPDATE photo_libraries SET enabled=false WHERE data_owner=%s', (private_owner(user),))
    assert client.get('/api/photos').json()['items'] == []
    assert client.get('/api/photos/' + still).status_code == 404
