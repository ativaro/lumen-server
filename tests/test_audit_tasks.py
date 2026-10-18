from uuid import uuid4
import pytest
from server import jobs
from server.db import connection
from test_auth import account

pytestmark = pytest.mark.usefixtures('isolated_database')


def test_media_filter_precedes_task_limit():
    _, user = account()
    text = uuid4()
    with connection() as db:
        for index in range(101):
            db.execute("""INSERT INTO tasks(id,conversation_id,workspace_id,actor_id,title,prompt,kind,state,idempotency_key,request_hash,created)
                VALUES(%s,%s,%s,%s,'Fixture','Synthetic',%s,'completed',%s,'fixture',now() + %s * interval '1 second')""",
                (identity := text if index == 0 else uuid4(), identity, user['workspace_id'], user['id'],
                 'assistant' if index == 0 else 'transcription', str(uuid4()), index))
    mobile = {**user, 'device_kind': 'mobile', 'capabilities': ['tasks']}
    rows = jobs.tasks(mobile, limit=100)
    assert [row['id'] for row in rows] == [text]
    with_media = jobs.tasks({**mobile, 'capabilities': ['tasks', 'media']}, limit=100)
    assert len(with_media) == 100 and all(row['kind'] == 'transcription' for row in with_media)
    assert len(jobs.tasks(user, limit=100)) == 100
