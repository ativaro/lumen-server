from uuid import uuid4
import pytest
from fastapi import HTTPException
import tool_dispatch as tools
import native_worker as task_execution
from database import connection
from test_project_chat import setup,raw
from test_auth import account




def test_reader_cannot_create_result_and_invalid_purpose_has_no_side_effect(isolated_database):
    owner,user,p,note=setup();client,reader=account();root='/api/project-collections/'+p['id']
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(p['id'],reader['id']))
    for purpose in ('analysis','research'):
        request_id=str(uuid4());body=dict(request_id=request_id,revision=p['revision'],question='Research this',project_chat=True,purpose=purpose)
        assert client.post(root+'/questions',json=body).status_code==403
        with connection() as db:assert not db.execute("SELECT 1 FROM tasks WHERE actor_id=%s AND idempotency_key LIKE %s",(reader['id'],'%'+request_id)).fetchone()
        assert owner.post(root+'/questions',json={**body,'project_chat':False}).status_code==422
