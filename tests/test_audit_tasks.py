from uuid import uuid4
import pytest
from server import jobs
from server.db import connection
from test_auth import account

pytestmark = pytest.mark.usefixtures('isolated_database')


def test_media_filter_precedes_task_limit():
    from test_mobile_scopes import paired_mobile
    from test_code_project_runs import grant_native
    owner, user, mobile, device_id = paired_mobile()
    grant_native(owner,device_id,['tasks'])
    text = uuid4()
    with connection() as db:
        for index in range(101):
            db.execute("""INSERT INTO tasks(id,conversation_id,data_owner,actor_id,title,prompt,kind,state,idempotency_key,request_hash,created)
                VALUES(%s,%s,%s,%s,'Fixture','Synthetic',%s,'completed',%s,'fixture',now() + %s * interval '1 second')""",
                (identity := text if index == 0 else uuid4(), identity, user['data_owner'], user['id'],
                 'assistant' if index == 0 else 'transcription', str(uuid4()), index))
    response = mobile.get('/api/tasks',params={'limit':100})
    assert response.status_code == 200,response.text
    assert [row['id'] for row in response.json()] == [str(text)]
    grant_native(owner,device_id,['tasks','media'])
    response = mobile.get('/api/tasks',params={'limit':100})
    assert response.status_code == 200,response.text
    with_media = response.json()
    assert len(with_media) == 100 and all(row['kind'] == 'transcription' for row in with_media)
    assert len(owner.get('/api/tasks',params={'limit':100}).json()) == 100
