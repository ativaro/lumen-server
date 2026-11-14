"""Real lifecycle metadata only: no model thoughts, arguments, output or credentials."""
from uuid import uuid4
from unittest.mock import MagicMock
import json

from psycopg.types.json import Jsonb
from database import DataOwner
from database import connection
from test_auth import account


def messages(status='running',tool='m_0123456789ab_read_counter'):
    return [dict(info=dict(id='msg-one',role='assistant'),parts=[
        dict(id='private-reason',type='reasoning',text='Private reasoning'),
        dict(id='private-text',type='text',text='Private interim text'),
        dict(id='part-one',type='tool',tool=tool,state=dict(status=status,input=dict(token='Private token'),output='Private output',error='Private error',title='Private title'))])]












def test_activity_retains_local_uncertain_outcome_without_returning_tool_result(isolated_database):
    owner, user = account()
    task = owner.post('/api/tasks', json=dict(prompt='Synthetic local evidence', idempotency_key=str(uuid4()))).json()
    with connection() as db:
        db.execute("""INSERT INTO assistant_tool_calls
            (id,task_id,data_owner,actor_id,name,arguments,state,result)
            VALUES(%s,%s,%s,%s,'lumen_notes_create','{}','failed',%s)""", (
            uuid4(), task['id'], DataOwner(user['id']), user['id'],
            Jsonb({'uncertain': True, 'private_result': 'Private local content'})))
    result = owner.get('/api/tasks/' + task['id'] + '/tools')
    assert result.status_code == 200
    assert result.json()[0]['source'] == 'receipt' and result.json()[0]['uncertain'] is True
    assert 'Private local content' not in result.text and 'private_result' not in result.text
