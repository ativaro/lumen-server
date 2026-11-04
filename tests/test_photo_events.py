"""Photo content changes are durable only with the published image/analysis."""
from uuid import uuid4

import pytest

from photo_fixtures import private_owner
from server import photo_analysis, photo_jobs
from server.db import connection
from test_auth import account
from test_photo_cache import JPEG
from test_photos import upload

pytestmark = pytest.mark.usefixtures('isolated_database')


@pytest.mark.parametrize('kind', ['preview', 'analysis'])
def test_photo_publication_events_commit_and_rollback_with_content(monkeypatch, tmp_path, kind):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user = account()
    source = upload(client, private_owner(user))
    task = dict(id=uuid4(), generation=1, media_file=source['id'], data_owner=private_owner(user), actor_id=user['id'])
    data = ({'metadata': {'width': 16, 'height': 12}, 'images': dict(thumbnail=JPEG, preview=JPEG)}
            if kind == 'preview' else {'faces': [], 'categories': [{'category': 'landscape', 'confidence': 0.8}]})
    publish = photo_jobs.publish if kind == 'preview' else photo_analysis.publish
    table = 'photos' if kind == 'preview' else 'photo_analysis'

    def changes(db):
        return db.execute("SELECT kind,payload,data_owner FROM events WHERE kind='photos.changed' ORDER BY id").fetchall()

    with connection(user['id']) as db:
        with db.transaction(force_rollback=True):
            publish(db, task, data)
            assert changes(db) == [dict(kind='photos.changed', payload={'id': source['id']}, data_owner=private_owner(user))]
        assert changes(db) == []
        assert not db.execute(f'SELECT 1 FROM {table} WHERE file_id=%s', (source['id'],)).fetchone()
        publish(db, task, data)
    with connection(user['id']) as db:
        assert len(changes(db)) == 1
        if kind == 'preview':
            data['metadata']['width'] = 17
            task['generation'] = 2
            publish(db, task, data)
            assert len(changes(db)) == 2, 'Replacing an existing preview also invalidates its content'
        else:
            publish(db, task, data)
            assert len(changes(db)) == 1, 'An already published analysis never emits a replay change'
